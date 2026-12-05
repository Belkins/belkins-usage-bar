"""Race-free, macOS-safe live wake signaling between ``bswap`` CLI and the running panel.

Protocol
--------
1. **Sender** (:func:`notify_widget_wake`): atomically writes a small, secret-free
   ``.widget_wake.json`` payload (mode ``0o600``) into ``WIDGET_HOME`` describing
   which scopes changed, then probes ``WIDGET_HOME/widget.lock`` with a
   non-blocking ``fcntl.flock(LOCK_EX | LOCK_NB)``.
   - If the lock can be acquired, no widget holds it (stale lockfile): unlock
     immediately and NEVER send ``SIGUSR1`` (macOS default disposition for
     ``SIGUSR1`` terminates a process!).
   - If the lock fails with ``EWOULDBLOCK``, a live process provably holds
     ``widget.lock``. After sanity-checking the PID (and optionally verifying
     its command line on macOS via :func:`contracts.spawn_run`), deliver
     ``SIGUSR1``.
2. **Receiver** (:class:`WakeSignalListener`): installs a no-op ``SIGUSR1``
   handler plus CPython's C-level ``signal.set_wakeup_fd`` onto a non-blocking
   self-pipe, paired with a daemon listener thread parked in ``select.select``
   (0% idle CPU). Because CPython writes the signal byte at C-level even while
   AppKit's ``NSApplication.run()`` holds the main thread, wake latency is
   sub-millisecond instead of waiting for a 1 s UI timer.

Privacy invariant: ``.widget_wake.json`` contains ONLY ``seq``, ``ts``, and
validated scope names from :data:`VALID_WAKE_SCOPES` — never credentials,
tokens, emails, paths, or account names.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import select
import signal
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Final

from . import contracts

__all__ = [
    "VALID_WAKE_SCOPES",
    "WAKE_FILE_NAME",
    "WakeSignalListener",
    "notify_widget_wake",
    "read_wake_scopes",
    "wake_file_path",
]

WAKE_FILE_NAME: Final[str] = ".widget_wake.json"
"""Atomic wake-trigger sidecar inside ``WIDGET_HOME`` (mode ``0o600``, zero PII)."""

VALID_WAKE_SCOPES: Final[frozenset[str]] = frozenset(
    {"accounts", "codex", "antigravity", "capacity", "settings", "game", "update", "all"}
)
"""Recognised invalidation scopes accepted by :func:`notify_widget_wake`."""

_FILE_MODE: Final[int] = 0o600


def _resolve_home(widget_home: Path | str | None = None) -> Path:
    if widget_home is not None:
        return Path(widget_home)
    return Path(contracts.WIDGET_HOME)


def wake_file_path(widget_home: Path | None = None) -> Path:
    """Return the path to ``.widget_wake.json`` under *widget_home* (or ``WIDGET_HOME``)."""
    return _resolve_home(widget_home) / WAKE_FILE_NAME


def _normalize_scopes(scopes: Iterable[str] | str) -> tuple[str, ...]:
    """Filter and canonicalise *scopes* to a sorted non-empty tuple of valid names."""
    if isinstance(scopes, str):
        raw_items: Iterable[Any] = (scopes,)
    else:
        raw_items = scopes
    clean: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str):
            continue
        name = item.strip().lower()
        if name in VALID_WAKE_SCOPES:
            clean.add(name)
    if not clean:
        return ("all",)
    return tuple(sorted(clean))


def _read_existing_seq(path: Path) -> int:
    """Best-effort read of the current ``seq`` integer in *path* (0 on miss)."""
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return 0
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            val = int(raw.get("seq", 0) or 0)
            return val if val > 0 else 0
    except Exception:
        return 0
    return 0


def _atomic_write_wake_file(target: Path, scopes: tuple[str, ...]) -> bool:
    """Atomically write ``.widget_wake.json`` at mode ``0o600``."""
    tmp_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        prev_seq = _read_existing_seq(target)
        now_ns = time.time_ns()
        seq = now_ns if now_ns > prev_seq else prev_seq + 1
        payload = (
            json.dumps(
                {
                    "seq": seq,
                    "ts": time.time(),
                    "scopes": list(scopes),
                },
                sort_keys=True,
            ).encode("utf-8")
            + b"\n"
        )
        fd, tmp_name = tempfile.mkstemp(
            prefix=f"{WAKE_FILE_NAME}.",
            suffix=".tmp",
            dir=str(target.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, _FILE_MODE)
        except OSError:  # pragma: no cover - filesystems without fchmod
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, _FILE_MODE)
        except OSError:  # pragma: no cover - filesystems without chmod
            pass
        os.replace(tmp_path, target)
        tmp_path = None
        return True
    except OSError:
        return False
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _pid_matches_widget_cmdline(pid: int) -> bool:
    """Confirm *pid* on macOS is a Python / ``cc_usage_widget`` process."""
    if sys.platform != "darwin":
        return True
    try:
        proc = contracts.spawn_run(
            ["/bin/ps", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except Exception:
        # ``flock`` already proved a live process holds ``widget.lock``; if
        # ``ps`` itself cannot spawn in a constrained environment, fall back to
        # the lock proof rather than silently dropping live wakes.
        return True
    if proc.returncode != 0:
        return False
    cmdline = (proc.stdout or "").strip().lower()
    if not cmdline:
        return False
    return ("cc_usage_widget" in cmdline) or ("python" in cmdline)


def notify_widget_wake(
    scopes: Iterable[str] = ("all",),
    *,
    widget_home: Path | None = None,
    verify_cmdline: bool = True,
) -> bool:
    """Persist wake *scopes* and deliver ``SIGUSR1`` to a live widget holding ``widget.lock``.

    Safe to call when the widget is stopped, uninstalled, or left a stale
    lockfile behind: returns ``False`` and never raises.
    """
    try:
        home = _resolve_home(widget_home)
        normalized = _normalize_scopes(scopes)
        _atomic_write_wake_file(wake_file_path(home), normalized)

        sigusr1 = getattr(signal, "SIGUSR1", None)
        if sigusr1 is None:
            return False

        lock_path = home / "widget.lock"
        open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(lock_path), open_flags)
        except OSError:
            return False

        pid: int | None = None
        try:
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    return False
            except OSError:
                return False

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    return False
                # Lock is actively held by a live widget process.
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    raw = os.read(fd, 64).decode("utf-8", errors="ignore").strip()
                    token = raw.splitlines()[0].strip() if raw else ""
                    parsed = int(token)
                    if parsed > 1 and parsed != os.getpid():
                        pid = parsed
                except (OSError, ValueError):
                    return False
            else:
                # Stale unlocked lockfile — release immediately and never signal.
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                return False
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

        if pid is None:
            return False
        if verify_cmdline and not _pid_matches_widget_cmdline(pid):
            return False
        try:
            os.kill(pid, sigusr1)
        except OSError:
            return False
        return True
    except Exception:
        return False


def read_wake_scopes(
    *,
    widget_home: Path | None = None,
    last_seq: int = 0,
) -> tuple[int, tuple[str, ...]]:
    """Read ``.widget_wake.json`` if its ``seq`` is newer than *last_seq*.

    Returns ``(seq, scopes)`` when a newer valid wake payload is present, else
    ``(last_seq, ())``. Refuses symlinks and never raises.
    """
    target = wake_file_path(widget_home)
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        info = target.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return last_seq, ()
        fd = os.open(str(target), open_flags)
        try:
            finfo = os.fstat(fd)
            if not stat.S_ISREG(finfo.st_mode):
                return last_seq, ()
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                raw = json.loads(handle.read())
        finally:
            if fd >= 0:
                os.close(fd)
    except Exception:
        return last_seq, ()

    if not isinstance(raw, dict):
        return last_seq, ()
    try:
        seq = int(raw.get("seq", 0) or 0)
    except (TypeError, ValueError):
        return last_seq, ()
    if seq <= last_seq:
        return last_seq, ()
    raw_scopes = raw.get("scopes")
    if not isinstance(raw_scopes, (list, tuple)):
        scopes: tuple[str, ...] = ("all",)
    else:
        scopes = _normalize_scopes(raw_scopes)
    return seq, scopes


def _noop_sigusr1(_signum: int, _frame: Any) -> None:
    """No-op handler so ``SIGUSR1`` is caught and written to ``set_wakeup_fd``."""


def _close_fd_quietly(fd: int | None) -> None:
    if fd is None or fd < 0:
        return
    try:
        os.close(fd)
    except OSError:
        pass


class WakeSignalListener:
    """Self-pipe ``SIGUSR1`` listener for instant, zero-CPU-idle wake delivery.

    Must be started from the main thread (Python restricts signal handler and
    ``set_wakeup_fd`` registration to the main thread). Restores the prior
    ``SIGUSR1`` handler and wakeup fd cleanly on :meth:`stop`.
    """

    def __init__(
        self,
        on_wake: Callable[[tuple[str, ...]], None],
        *,
        widget_home: Path | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self._on_wake = on_wake
        self._widget_home = widget_home
        self._log = log
        self._lock = threading.Lock()
        self._running = False
        self._last_seq = 0
        self._wake_r: int | None = None
        self._wake_w: int | None = None
        self._stop_r: int | None = None
        self._stop_w: int | None = None
        self._prev_wakeup_fd: int = -1
        self._prev_handler: Any = None
        self._sigusr1: int | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def _emit_log(self, msg: str) -> None:
        if self._log is not None:
            try:
                self._log(msg)
            except Exception:
                pass

    def start(self) -> bool:
        """Install ``SIGUSR1`` + ``set_wakeup_fd`` and start the listener thread."""
        with self._lock:
            if self._running:
                return True
            sigusr1 = getattr(signal, "SIGUSR1", None)
            if sigusr1 is None:
                return False
            if threading.current_thread() is not threading.main_thread():
                self._emit_log("wake listener requires main thread; skipping")
                return False

            wake_r = wake_w = stop_r = stop_w = None
            prev_handler: Any = None
            prev_wakeup_fd = -1
            handler_installed = False
            wakeup_installed = False
            try:
                wake_r, wake_w = os.pipe()
                stop_r, stop_w = os.pipe()
                for fd in (wake_r, wake_w, stop_r, stop_w):
                    os.set_blocking(fd, False)

                prev_handler = signal.getsignal(sigusr1)
                signal.signal(sigusr1, _noop_sigusr1)
                handler_installed = True

                prev_wakeup_fd = signal.set_wakeup_fd(wake_w, warn_on_full_buffer=False)
                wakeup_installed = True
            except Exception as exc:
                if wakeup_installed:
                    try:
                        signal.set_wakeup_fd(prev_wakeup_fd)
                    except Exception:
                        pass
                if handler_installed:
                    try:
                        signal.signal(
                            sigusr1,
                            prev_handler if prev_handler is not None else signal.SIG_DFL,
                        )
                    except Exception:
                        pass
                for fd in (wake_r, wake_w, stop_r, stop_w):
                    _close_fd_quietly(fd)
                self._emit_log(f"could not start wake listener: {exc!r}")
                return False

            self._wake_r = wake_r
            self._wake_w = wake_w
            self._stop_r = stop_r
            self._stop_w = stop_w
            self._prev_handler = prev_handler
            self._prev_wakeup_fd = prev_wakeup_fd
            self._sigusr1 = int(sigusr1)
            self._running = True

            ready = threading.Event()
            thread = threading.Thread(
                target=self._run_loop,
                args=(wake_r, stop_r, int(sigusr1), prev_wakeup_fd, ready),
                name="cc-usage-wake",
                daemon=True,
            )
            self._thread = thread
            thread.start()

        ready.wait(timeout=1.0)
        return True

    def _drain_fd(self, fd: int) -> bytes:
        chunks: list[bytes] = []
        while True:
            try:
                chunk = os.read(fd, 256)
            except BlockingIOError:
                break
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)

    def _run_loop(
        self,
        wake_r: int,
        stop_r: int,
        sigusr1_num: int,
        prev_wakeup_fd: int,
        ready: threading.Event,
    ) -> None:
        ready.set()
        while True:
            try:
                readable, _, _ = select.select([wake_r, stop_r], [], [])
            except InterruptedError:
                continue
            except (OSError, ValueError):
                break

            if stop_r in readable:
                self._drain_fd(stop_r)
                break

            if wake_r in readable:
                raw = self._drain_fd(wake_r)
                if not raw:
                    break
                got_usr1 = False
                other_bytes = bytearray()
                for byte in raw:
                    if byte == sigusr1_num:
                        got_usr1 = True
                    else:
                        other_bytes.append(byte)
                if other_bytes and prev_wakeup_fd >= 0:
                    try:
                        os.write(prev_wakeup_fd, bytes(other_bytes))
                    except OSError:
                        pass
                if got_usr1:
                    self._dispatch_wake()

    def _dispatch_wake(self) -> None:
        seq, scopes = read_wake_scopes(
            widget_home=self._widget_home,
            last_seq=self._last_seq,
        )
        if scopes:
            self._last_seq = seq
            effective = scopes
        else:
            effective = ("all",)
        try:
            self._on_wake(effective)
        except Exception as exc:
            self._emit_log(f"wake callback failed: {exc!r}")

    def stop(self) -> None:
        """Stop the listener thread and restore prior signal handler and wakeup fd."""
        with self._lock:
            if not self._running:
                return
            self._running = False
            wake_r, wake_w = self._wake_r, self._wake_w
            stop_r, stop_w = self._stop_r, self._stop_w
            prev_wakeup_fd = self._prev_wakeup_fd
            prev_handler = self._prev_handler
            sigusr1 = self._sigusr1
            thread = self._thread
            self._wake_r = self._wake_w = self._stop_r = self._stop_w = None
            self._prev_wakeup_fd = -1
            self._prev_handler = None
            self._sigusr1 = None
            self._thread = None

        # Unhook CPython's wakeup fd BEFORE closing wake_w so a late signal
        # can never write to a closed or reused descriptor.
        if threading.current_thread() is threading.main_thread():
            try:
                signal.set_wakeup_fd(prev_wakeup_fd)
            except (ValueError, OSError):
                pass
            if sigusr1 is not None:
                try:
                    signal.signal(
                        sigusr1,
                        prev_handler if prev_handler is not None else signal.SIG_DFL,
                    )
                except (ValueError, OSError):
                    pass

        if stop_w is not None and stop_w >= 0:
            try:
                os.write(stop_w, b"\x01")
            except OSError:
                pass

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        for fd in (wake_r, wake_w, stop_r, stop_w):
            _close_fd_quietly(fd)

    def __enter__(self) -> WakeSignalListener:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()
