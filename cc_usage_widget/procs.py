"""The process table and the host's memory, read in-process (stdlib only, macOS).

Capacity (``SPEC-CAPACITY.md``) needs four things about every process the user
owns: who its parent is, how much memory it has claimed, how much CPU time it
has used, and what it is. This module reads them straight from ``libproc`` and
``sysctl`` through ``ctypes``. One pass over about 600 processes takes 4-5 ms
(measured 2026-12-04), against 100-134 ms for the two ``ps`` calls it replaces,
and it starts no child process, so it is safe on the worker's periodic path
(SPEC 2.1 idle-CPU budget).

Three rules every caller relies on:

* **Memory is footprint, never RSS.** ``ps`` RSS leaves out compressed and
  swapped pages: on 2026-12-04 this panel read 172-233 MB there and 9,015 MB
  of footprint. :class:`ProcUsage` carries both so a caller can show how much
  of a process is compressed. A footprint counts a compressed page at its size
  *before* compression, so it is a claim on memory, not RAM in use.
* **A pid is not an identity.** :attr:`ProcInfo.start_us` (microseconds since
  the epoch) goes with every pid; two readings are the same process only when
  both match.
* **The short name is not the tool.** :attr:`ProcInfo.comm` is the kernel's
  16-character name. For the Claude Code CLI it is the version file's name
  (``2.1.336``), not ``claude``. Recognise tools by :meth:`ProcTable.argv`
  and :meth:`ProcTable.path`.

Privacy: :meth:`ProcTable.argv` is cut at ``argc`` and never returns the
environment. :meth:`ProcTable.env_value` returns the value of ONE named
variable (Capacity asks only for ``XPC_SERVICE_NAME``). Nothing here logs or
stores an argv, a working directory or an environment value.

Off macOS, or when ``libproc`` cannot be loaded, :func:`default_table` returns
``None``: the feature is unavailable and says so, rather than raising.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import re
import struct
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence

NODEV = 0xFFFFFFFF
"""``proc_bsdinfo.e_tdev`` of a process with no controlling terminal."""

THERMAL_STATES = ("nominal", "fair", "serious", "critical")
"""``NSProcessInfoThermalState`` in order: the fallback's own words, never shown."""

THERMAL_LEVELS = ("nominal", "moderate", "heavy", "trapping", "sleeping")
"""The values 0 to 4 of the notify key :data:`THERMAL_PRESSURE_KEY`, in order: the words
:attr:`HostSample.thermal` carries, with ``unknown`` when nothing could be read."""

THERMAL_PRESSURE_KEY = b"com.apple.system.thermalpressurelevel"
"""The level macOS publishes. On 4 December 2026 ``NSProcessInfo.thermalState`` read
``fair`` while this key read 2 (heavy) in 48 of 48 samples over 23 minutes of load
(SPEC-CAPACITY 13.10), so the key comes first and ``NSProcessInfo`` is the fallback."""

_PROCESS_INFO_TO_LEVEL = {"nominal": "nominal", "fair": "moderate", "serious": "heavy", "critical": "trapping"}

PRESSURE_NORMAL = 1
PRESSURE_WARNING = 2
PRESSURE_CRITICAL = 4
"""``kern.memorystatus_vm_pressure_level``; ``0`` here means it could not be read."""

_PROC_PIDLISTFDS = 1
_PROC_PIDTBSDINFO = 3
_PROC_PIDVNODEPATHINFO = 9
_PROC_PIDFDVNODEPATHINFO = 2
_PROX_FDTYPE_VNODE = 1
_FDINFO_SIZE = 8
"""``struct proc_fdinfo``: ``int32 proc_fd``, ``uint32 proc_fdtype``."""
_VNODE_FDINFOWITHPATH_SIZE = 1200
"""``struct vnode_fdinfowithpath``: a 24-byte ``proc_fileinfo``, a 152-byte ``vnode_info``,
then the path (``MAXPATHLEN``)."""
_FD_PATH_OFFSET = 176
OPEN_PATHS_MAX = 4096
"""The most descriptors :func:`open_paths` reads. A process holding more gives ``None``: a
list cut short could leave out the very file a caller counts (SPEC-CAPACITY 19.4 proves a
session by exactly one open rollout, and a second one beyond the cut would go unseen)."""
_BSDINFO_SIZE = 136
_VNODEPATHINFO_SIZE = 2352
_CWD_PATH_OFFSET = 152
_MAXPATHLEN = 1024
_RUSAGE_INFO_V2 = 2
_CTL_KERN = 1
_KERN_PROCARGS2 = 49
_HOST_VM_INFO64 = 4
_HOST_CPU_LOAD_INFO = 3
_CPU_STATE_IDLE = 2


@dataclass(frozen=True)
class ProcInfo:
    """Who a process is, from ``proc_pidinfo(PROC_PIDTBSDINFO)``."""

    pid: int
    ppid: int
    uid: int
    """Effective uid."""
    ruid: int
    """Real uid. "Mine" means both this and :attr:`uid` are the user's."""
    start_us: int
    """Start time in microseconds since the epoch; with :attr:`pid`, the identity."""
    tdev: int = NODEV
    """Controlling terminal device, or :data:`NODEV`."""
    comm: str = ""
    """The kernel's short name. Never use it to recognise a tool."""

    @property
    def has_tty(self) -> bool:
        return self.tdev not in (NODEV, 0)


@dataclass(frozen=True)
class ProcUsage:
    """What a process has claimed, from ``proc_pid_rusage(RUSAGE_INFO_V2)``."""

    footprint: int
    """``ri_phys_footprint`` in bytes: the Memory column of Activity Monitor."""
    resident: int
    """``ri_resident_size`` in bytes: what ``ps`` calls RSS."""
    cpu_ns: int
    """User plus system CPU time in nanoseconds, cumulative since the process started."""


@dataclass(frozen=True)
class HostSample:
    """The machine at one moment. Sizes are bytes; tick counters are cumulative."""

    ram_total: int
    free: int
    """Free pages including speculative ones (``vm_stat`` prints the two apart)."""
    purgeable: int
    inactive: int
    file_backed: int
    """Pages backed by a file: what can be handed out without compressing anything."""
    compressor_occupied: int
    """RAM the compressor itself occupies."""
    compressor_stored: int
    """Size, before compression, of what the compressor holds."""
    swap_used: int
    swap_total: int
    pressure: int = 0
    """:data:`PRESSURE_NORMAL`, :data:`PRESSURE_WARNING`, :data:`PRESSURE_CRITICAL`, or 0."""
    load1: float = 0.0
    load5: float = 0.0
    load15: float = 0.0
    ncpu: int = 1
    cpu_idle_ticks: int = 0
    cpu_total_ticks: int = 0
    thermal: str = "unknown"
    """One of :data:`THERMAL_LEVELS`, or ``unknown`` when neither source could be read."""
    disk_free: int = 0
    disk_total: int = 0
    wall_used: int | None = None
    """Compressor segments in use (``vm.compressor.segment.total``); ``None`` when unread."""
    wall_limit: int | None = None
    """The most segments macOS allows (``vm.compressor.segment.limit``); ``None`` when unread
    or zero. At the limit macOS ends processes to make room (SPEC-CAPACITY 15.1, 15.7)."""


WALL_USED_KEY = "vm.compressor.segment.total"
WALL_LIMIT_KEY = "vm.compressor.segment.limit"

SYSCTL_STR_MAX = 64
"""The buffer of :meth:`LibprocTable._sysctl_str`, in bytes: the names it reads are a word."""


def read_wall(sysctl_int: "Callable[[str], int | None]") -> tuple[int | None, int | None]:
    """``(used, limit)`` of the compressor's segments, or ``(None, None)``.

    The pair is all or nothing: a Mac that lacks either counter, or answers zero for the
    limit, gives two ``None`` and the panel then claims nothing about the wall. A zero
    read as a real limit would turn any use into a share above 100%, and a missing count
    read as zero would say "empty" about a store that was never read (the honesty rule).
    *sysctl_int* is the table's own reader (``LibprocTable._sysctl_int``); it never raises."""
    try:
        used = sysctl_int(WALL_USED_KEY)
        limit = sysctl_int(WALL_LIMIT_KEY)
    except Exception:
        return None, None
    if used is None or limit is None or limit <= 0 or used < 0:
        return None, None
    return int(used), int(limit)


class ProcTable(Protocol):
    """The seam Capacity reads through. Every method answers ``None`` (or an
    empty sequence) for a process that is gone or cannot be read; none raises."""

    def pids(self) -> Sequence[int]: ...

    def info(self, pid: int) -> ProcInfo | None: ...

    def usage(self, pid: int) -> ProcUsage | None: ...

    def cwd(self, pid: int) -> str | None: ...

    def argv(self, pid: int) -> tuple[str, ...] | None: ...

    def env_value(self, pid: int, key: str) -> str | None: ...

    def env_lookup(self, pid: int, key: str) -> tuple[bool, str | None]:
        """``(read, value)``: ``(False, None)`` when the environment could not be read,
        ``(True, None)`` when it was read and *key* is not set. :meth:`env_value` answers
        ``None`` for both, which is right for a caller that only wants a set value and wrong
        for one that reads "not set" as a default (X5 of the wave 7 fix round)."""
        ...

    def path(self, pid: int) -> str | None: ...

    def host(self) -> HostSample | None: ...

    def open_paths(self, pid: int) -> tuple[str, ...] | None: ...


class _RUsageV2(ctypes.Structure):
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "ri_user_time",
            "ri_system_time",
            "ri_pkg_idle_wkups",
            "ri_interrupt_wkups",
            "ri_pageins",
            "ri_wired_size",
            "ri_resident_size",
            "ri_phys_footprint",
            "ri_proc_start_abstime",
            "ri_proc_exit_abstime",
            "ri_child_user_time",
            "ri_child_system_time",
            "ri_child_pkg_idle_wkups",
            "ri_child_interrupt_wkups",
            "ri_child_pageins",
            "ri_child_elapsed_abstime",
            "ri_diskio_bytesread",
            "ri_diskio_byteswritten",
        )
    ]


class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


class _VMStatistics64(ctypes.Structure):
    """``struct vm_statistics64``. Later SDKs append fields; this prefix is stable
    and every field read here was checked against ``vm_stat`` on 2026-12-04."""

    _fields_ = [
        ("free_count", ctypes.c_uint32),
        ("active_count", ctypes.c_uint32),
        ("inactive_count", ctypes.c_uint32),
        ("wire_count", ctypes.c_uint32),
        ("zero_fill_count", ctypes.c_uint64),
        ("reactivations", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("pageouts", ctypes.c_uint64),
        ("faults", ctypes.c_uint64),
        ("cow_faults", ctypes.c_uint64),
        ("lookups", ctypes.c_uint64),
        ("hits", ctypes.c_uint64),
        ("purges", ctypes.c_uint64),
        ("purgeable_count", ctypes.c_uint32),
        ("speculative_count", ctypes.c_uint32),
        ("decompressions", ctypes.c_uint64),
        ("compressions", ctypes.c_uint64),
        ("swapins", ctypes.c_uint64),
        ("swapouts", ctypes.c_uint64),
        ("compressor_page_count", ctypes.c_uint32),
        ("throttled_count", ctypes.c_uint32),
        ("external_page_count", ctypes.c_uint32),
        ("internal_page_count", ctypes.c_uint32),
        ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
    ]


class _CPULoad(ctypes.Structure):
    _fields_ = [("ticks", ctypes.c_uint32 * 4)]


class _SwapUsage(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_uint64),
        ("avail", ctypes.c_uint64),
        ("used", ctypes.c_uint64),
        ("pagesize", ctypes.c_uint32),
        ("encrypted", ctypes.c_uint32),
    ]


def _cstr(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


def _declare_pidfdinfo(lib: Any) -> None:
    """Give ``proc_pidinfo`` and ``proc_pidfdinfo`` their C signatures on *lib*."""
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidinfo.restype = ctypes.c_int
    lib.proc_pidfdinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidfdinfo.restype = ctypes.c_int


def _open_paths_with(lib: Any, pid: int) -> tuple[str, ...] | None:
    """The paths of *pid*'s open vnode descriptors through *lib*, or ``None`` (:func:`open_paths`)."""
    try:
        want = (OPEN_PATHS_MAX + 1) * _FDINFO_SIZE
        buf = ctypes.create_string_buffer(want)
        ctypes.set_errno(0)
        got = int(lib.proc_pidinfo(int(pid), _PROC_PIDLISTFDS, 0, buf, want))
        if got < 0 or (got == 0 and ctypes.get_errno() != 0):
            return None  # gone, not ours, or not readable: never an empty list
        if got >= want or got % _FDINFO_SIZE:
            return None  # more than the bound, or a list that is not whole
        raw = buf.raw[:got]
        paths: list[str] = []
        info = ctypes.create_string_buffer(_VNODE_FDINFOWITHPATH_SIZE)
        for index in range(got // _FDINFO_SIZE):
            fd, kind = struct.unpack_from("iI", raw, index * _FDINFO_SIZE)
            if kind != _PROX_FDTYPE_VNODE:
                continue  # a socket, a pipe, a kqueue: no path to read
            ctypes.set_errno(0)
            size = int(lib.proc_pidfdinfo(int(pid), fd, _PROC_PIDFDVNODEPATHINFO, info, _VNODE_FDINFOWITHPATH_SIZE))
            if size != _VNODE_FDINFOWITHPATH_SIZE:
                if ctypes.get_errno() == errno.EBADF:
                    continue  # closed between the list and this read: it is not open now
                return None  # gone or refused part way: the list would not be whole
            path = _cstr(info.raw[_FD_PATH_OFFSET : _FD_PATH_OFFSET + _MAXPATHLEN])
            if path:
                paths.append(path)
        return tuple(paths)
    except Exception:
        return None


_OPEN_PATHS_LIB: Any = None


def open_paths(pid: int) -> tuple[str, ...] | None:
    """The paths of the files *pid* holds open, read-only through libproc (SPEC-CAPACITY 19.4).

    ``proc_pidinfo(PROC_PIDLISTFDS)`` lists the descriptors, and each vnode descriptor's path
    comes from ``proc_pidfdinfo(PROC_PIDFDVNODEPATHINFO)``; sockets, pipes and the like are
    left out. At most :data:`OPEN_PATHS_MAX` descriptors are read.

    ``None`` means the list could not be read whole: a process that is gone or not this
    user's, a refusal part way, more descriptors than the bound, or a platform without
    libproc. ``()`` means the list was read and holds no path. The two are never confused:
    a list that could not be read, taken as empty, would say "holds no session file" about a
    process nobody looked at. A descriptor closed between the list and its own read is
    skipped, since it is no longer open. Never raises. A path read here is for the caller to
    compare and drop: it is never logged, stored or shown."""
    global _OPEN_PATHS_LIB
    try:
        if _OPEN_PATHS_LIB is None:
            if sys.platform != "darwin":
                return None
            lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            _declare_pidfdinfo(lib)
            _OPEN_PATHS_LIB = lib
    except Exception:
        return None
    return _open_paths_with(_OPEN_PATHS_LIB, pid)


class LibprocTable:
    """The live table. Construct it once and keep it; it holds only library
    handles and three constants (page size, RAM, the mach timebase).

    *thermal* is how the heat level is read (:class:`ThermalReader` by default);
    tests pass their own."""

    def __init__(self, *, thermal: "Callable[[], str] | None" = None) -> None:
        self._thermal = thermal if thermal is not None else _thermal_state
        if sys.platform != "darwin":
            raise OSError("libproc is macOS only")
        self._libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
        try:
            self._proc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        except OSError:
            self._proc = self._libc
        self._proc.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._proc.proc_listallpids.restype = ctypes.c_int
        self._proc.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        self._proc.proc_pidinfo.restype = ctypes.c_int
        _declare_pidfdinfo(self._proc)
        self._proc.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        self._proc.proc_pid_rusage.restype = ctypes.c_int
        self._proc.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        self._proc.proc_pidpath.restype = ctypes.c_int
        self._libc.mach_host_self.restype = ctypes.c_uint32
        self._libc.host_statistics64.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        self._libc.host_statistics64.restype = ctypes.c_int
        self._libc.host_statistics.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        self._libc.host_statistics.restype = ctypes.c_int
        timebase = _Timebase()
        self._libc.mach_timebase_info(ctypes.byref(timebase))
        self._tick_ns = (timebase.numer / timebase.denom) if timebase.denom else 1.0
        self._host = self._libc.mach_host_self()
        self._page = self._sysctl_int("hw.pagesize") or 16384
        self._ram = self._sysctl_int("hw.memsize") or 0
        self._ncpu = os.cpu_count() or 1

    # -- small sysctl helpers -------------------------------------------------

    def _sysctl_int(self, name: str) -> int | None:
        value = ctypes.c_uint64(0)
        size = ctypes.c_size_t(ctypes.sizeof(value))
        if self._libc.sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
            return None
        return int(value.value) if size.value == 8 else int(value.value & 0xFFFFFFFF)

    def _sysctl_str(self, name: str) -> str | None:
        """A short text sysctl (``hw.perflevel0.name``), or ``None`` when unread. The buffer is
        :data:`SYSCTL_STR_MAX` bytes: a longer value fails the call (ENOMEM) and reads as
        unread, so nothing here can grow with what the kernel answers."""
        buf = ctypes.create_string_buffer(SYSCTL_STR_MAX)
        size = ctypes.c_size_t(SYSCTL_STR_MAX)
        try:
            if self._libc.sysctlbyname(name.encode(), buf, ctypes.byref(size), None, 0) != 0:
                return None
            raw = buf.raw[: min(size.value, SYSCTL_STR_MAX)].split(b"\0", 1)[0]
            return raw.decode("utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            return None

    def _procargs(self, pid: int) -> tuple[int, list[bytes]] | None:
        """``(argc, strings)`` from ``KERN_PROCARGS2``: argv first, then the environment."""
        mib = (ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, int(pid))
        size = ctypes.c_size_t(0)
        if self._libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value < 8:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if self._libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0 or size.value < 8:
            return None
        raw = buf.raw[: size.value]
        argc = struct.unpack_from("i", raw, 0)[0]
        _exe, _sep, rest = raw[4:].partition(b"\0")
        return max(int(argc), 0), rest.lstrip(b"\0").split(b"\0")

    # -- ProcTable ------------------------------------------------------------

    def pids(self) -> Sequence[int]:
        try:
            count = self._proc.proc_listallpids(None, 0)
            if count <= 0:
                return ()
            buf = (ctypes.c_int * (count + 256))()
            count = self._proc.proc_listallpids(buf, ctypes.sizeof(buf))
            return tuple(buf[i] for i in range(max(count, 0)) if buf[i] > 0)
        except Exception:
            return ()

    def info(self, pid: int) -> ProcInfo | None:
        try:
            buf = ctypes.create_string_buffer(_BSDINFO_SIZE)
            if self._proc.proc_pidinfo(int(pid), _PROC_PIDTBSDINFO, 0, buf, _BSDINFO_SIZE) != _BSDINFO_SIZE:
                return None
            raw = buf.raw
            ppid, uid = struct.unpack_from("II", raw, 16)
            ruid = struct.unpack_from("I", raw, 28)[0]
            tdev = struct.unpack_from("I", raw, 108)[0]
            sec, usec = struct.unpack_from("QQ", raw, 120)
            return ProcInfo(
                pid=int(pid),
                ppid=int(ppid),
                uid=int(uid),
                ruid=int(ruid),
                start_us=int(sec) * 1_000_000 + int(usec),
                tdev=int(tdev),
                comm=_cstr(raw[48:64]),
            )
        except Exception:
            return None

    def usage(self, pid: int) -> ProcUsage | None:
        try:
            buf = _RUsageV2()
            if self._proc.proc_pid_rusage(int(pid), _RUSAGE_INFO_V2, ctypes.byref(buf)) != 0:
                return None
            return ProcUsage(
                footprint=int(buf.ri_phys_footprint),
                resident=int(buf.ri_resident_size),
                cpu_ns=int((buf.ri_user_time + buf.ri_system_time) * self._tick_ns),
            )
        except Exception:
            return None

    def cwd(self, pid: int) -> str | None:
        try:
            buf = ctypes.create_string_buffer(_VNODEPATHINFO_SIZE)
            if self._proc.proc_pidinfo(int(pid), _PROC_PIDVNODEPATHINFO, 0, buf, _VNODEPATHINFO_SIZE) <= 0:
                return None
            return _cstr(buf.raw[_CWD_PATH_OFFSET : _CWD_PATH_OFFSET + _MAXPATHLEN]) or None
        except Exception:
            return None

    def argv(self, pid: int) -> tuple[str, ...] | None:
        try:
            parsed = self._procargs(pid)
            if parsed is None:
                return None
            argc, strings = parsed
            return tuple(part.decode("utf-8", "replace") for part in strings[:argc])
        except Exception:
            return None

    def env_value(self, pid: int, key: str) -> str | None:
        try:
            parsed = self._procargs(pid)
            if parsed is None:
                return None
            argc, strings = parsed
            prefix = key.encode() + b"="
            for part in strings[argc:]:
                if part.startswith(prefix):
                    return part[len(prefix) :].decode("utf-8", "replace")
            return None
        except Exception:
            return None

    def env_lookup(self, pid: int, key: str) -> tuple[bool, str | None]:
        """``(False, None)`` when ``KERN_PROCARGS2`` refused or failed (another user's
        process, one that ended) or gave no environment at all, ``(True, None)`` when the
        environment was read and *key* is not in it, ``(True, value)`` when it is.

        No environment at all is not read: measured on this Mac on 5 December 2026, a child
        started as ``/bin/sleep`` with one variable came back with its argv and not a single
        ``KEY=value`` (the kernel withholds the environment of a platform binary), while the
        same variable given to a Python child was read. A process started with an empty
        environment is then not read either, which only leaves a figure unknown."""
        try:
            parsed = self._procargs(pid)
            if parsed is None:
                return False, None
            argc, strings = parsed
            env = [part for part in strings[argc:] if b"=" in part]
            if not env:
                return False, None
            prefix = key.encode() + b"="
            for part in env:
                if part.startswith(prefix):
                    return True, part[len(prefix) :].decode("utf-8", "replace")
            return True, None
        except Exception:
            return False, None

    def path(self, pid: int) -> str | None:
        try:
            buf = ctypes.create_string_buffer(4096)
            length = self._proc.proc_pidpath(int(pid), buf, 4096)
            return buf.raw[:length].decode("utf-8", "replace") if length > 0 else None
        except Exception:
            return None

    def open_paths(self, pid: int) -> tuple[str, ...] | None:
        """:func:`open_paths` through this table's library handle."""
        return _open_paths_with(self._proc, pid)

    def host(self) -> HostSample | None:
        try:
            vm = _VMStatistics64()
            count = ctypes.c_uint32(ctypes.sizeof(_VMStatistics64) // 4)
            if self._libc.host_statistics64(self._host, _HOST_VM_INFO64, ctypes.byref(vm), ctypes.byref(count)) != 0:
                return None
            page = self._page
            cpu = _CPULoad()
            cpu_count = ctypes.c_uint32(4)
            idle = total = 0
            if self._libc.host_statistics(self._host, _HOST_CPU_LOAD_INFO, ctypes.byref(cpu), ctypes.byref(cpu_count)) == 0:
                ticks = [int(t) for t in cpu.ticks]
                idle, total = ticks[_CPU_STATE_IDLE], sum(ticks)
            swap = _SwapUsage()
            swap_size = ctypes.c_size_t(ctypes.sizeof(_SwapUsage))
            swap_ok = self._libc.sysctlbyname(b"vm.swapusage", ctypes.byref(swap), ctypes.byref(swap_size), None, 0) == 0
            try:
                load1, load5, load15 = os.getloadavg()
            except OSError:
                load1 = load5 = load15 = 0.0
            disk_free = disk_total = 0
            for mount in ("/System/Volumes/Data", "/"):
                try:
                    st = os.statvfs(mount)
                except OSError:
                    continue
                disk_free, disk_total = st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize
                break
            wall_used, wall_limit = read_wall(self._sysctl_int)
            return HostSample(
                ram_total=self._ram,
                free=int(vm.free_count) * page,
                purgeable=int(vm.purgeable_count) * page,
                inactive=int(vm.inactive_count) * page,
                file_backed=int(vm.external_page_count) * page,
                compressor_occupied=int(vm.compressor_page_count) * page,
                compressor_stored=int(vm.total_uncompressed_pages_in_compressor) * page,
                swap_used=int(swap.used) if swap_ok else 0,
                swap_total=int(swap.total) if swap_ok else 0,
                pressure=int(self._sysctl_int("kern.memorystatus_vm_pressure_level") or 0),
                load1=float(load1),
                load5=float(load5),
                load15=float(load15),
                ncpu=self._ncpu,
                cpu_idle_ticks=idle,
                cpu_total_ticks=total,
                thermal=self._thermal(),
                disk_free=int(disk_free),
                disk_total=int(disk_total),
                wall_used=wall_used,
                wall_limit=wall_limit,
            )
        except Exception:
            return None


def _process_info_state() -> str:
    """``NSProcessInfo.thermalState`` through PyObjC when it is importable (the
    menu-bar app always has it; a bare CLI interpreter may not), in its own words."""
    try:
        from Foundation import NSProcessInfo

        index = int(NSProcessInfo.processInfo().thermalState())
    except Exception:
        return "unknown"
    return THERMAL_STATES[index] if 0 <= index < len(THERMAL_STATES) else "unknown"


class NotifyLevel:
    """The state of one notify key, read through ``ctypes`` from libSystem.

    It registers once (``notify_register_check``) and reads the state on each call
    (``notify_get_state``). A key that cannot be registered or read answers ``None``;
    nothing raises. A failed registration is not retried: the fallback takes over for
    the life of the process rather than a failing call being repeated every pass."""

    def __init__(self, name: bytes = THERMAL_PRESSURE_KEY) -> None:
        self._name = name
        self._lib: Any = None
        self._token: int | None = None
        self._failed = False

    def __call__(self) -> int | None:
        try:
            if self._token is None:
                if self._failed:
                    return None
                self._failed = True
                if sys.platform != "darwin":
                    return None
                lib = ctypes.CDLL(ctypes.util.find_library("c") or None)
                lib.notify_register_check.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
                lib.notify_register_check.restype = ctypes.c_uint32
                lib.notify_get_state.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint64)]
                lib.notify_get_state.restype = ctypes.c_uint32
                token = ctypes.c_int(0)
                if lib.notify_register_check(self._name, ctypes.byref(token)) != 0:
                    return None
                self._lib, self._token, self._failed = lib, int(token.value), False
            state = ctypes.c_uint64(0)
            if self._lib.notify_get_state(self._token, ctypes.byref(state)) != 0:
                return None
            return int(state.value)
        except Exception:
            return None


class ThermalReader:
    """The heat level as one of :data:`THERMAL_LEVELS`, or ``unknown``. Never raises.

    *level* answers the notify key's value (0 to 4) or ``None``; *fallback* answers
    ``NSProcessInfo``'s word, mapped nominal, fair as moderate, serious as heavy,
    critical as trapping. A value outside 0 to 4 is not a level this module knows,
    and is treated as unread."""

    def __init__(
        self,
        level: "Callable[[], int | None] | None" = None,
        fallback: "Callable[[], str] | None" = None,
    ) -> None:
        self._level = level if level is not None else NotifyLevel()
        self._fallback = fallback if fallback is not None else _process_info_state

    def __call__(self) -> str:
        try:
            value = self._level()
        except Exception:
            value = None
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(THERMAL_LEVELS):
            return THERMAL_LEVELS[value]
        try:
            word = str(self._fallback())
        except Exception:
            return "unknown"
        return _PROCESS_INFO_TO_LEVEL.get(word, "unknown")


_DEFAULT_THERMAL: ThermalReader | None = None


def _thermal_state() -> str:
    """The level through one reader per process, so the key is registered once."""
    global _DEFAULT_THERMAL
    if _DEFAULT_THERMAL is None:
        _DEFAULT_THERMAL = ThermalReader()
    return _DEFAULT_THERMAL()


PS_FOREIGN_ARGV = ("/bin/ps", "-axo", "pid=,uid=,rss=,comm=")
"""The one ``ps`` call Capacity makes, for what libproc cannot read: other users' processes."""

TOP_SYSTEM_BIG_ARGV = ("/usr/bin/top", "-l", "1", "-o", "mem", "-n", "30", "-stats", "pid,mem,cmprs,command")
"""The one ``top`` call Capacity makes (SPEC-CAPACITY 15.7): the 30 largest processes of
anyone by footprint, with their compressed part. Measured on the Mac it was built for
(5 December 2026, about 800 processes, two calls): 1.86 and 2.06 s of wall time, 1.68 and
1.90 s of CPU (almost all of it system time), so it runs at most every 300 s and never inside
a pass."""


def run_ps(argv: Sequence[str], timeout: float) -> str:
    """Run *argv* and return its output; raise on a failure or after *timeout* seconds.

    Through the fleet's fork-free spawn (``fleet._spawn_run``): a ``fork`` in the
    long-lived AppKit process sets off libmalloc's fork hook. Only the worker calls
    this, never the UI thread."""
    from .fleet import _spawn_run

    done = _spawn_run(list(argv), capture_output=True, text=True, timeout=float(timeout))
    if done.returncode != 0:
        raise OSError(f"exit {done.returncode}")
    return str(done.stdout or "")


LAUNCHCTL = "/bin/launchctl"
"""Spawned by its absolute path, as an argv list, never through a shell (SPEC-CAPACITY 17.5)."""


def launchd_argvs(uid: int) -> tuple[tuple[str, ...], ...]:
    """The read-only questions :func:`launchd_job_pids` asks, in order: this user's GUI domain,
    this user's domain and the system domain. ``print`` changes nothing. Measured on the Mac
    this was built for (5 December 2026, as the user, no privileges): each of the three and
    ``list`` exits 0 in 5 to 6 ms."""
    return (
        (LAUNCHCTL, "print", f"gui/{int(uid)}"),
        (LAUNCHCTL, "print", f"user/{int(uid)}"),
        (LAUNCHCTL, "print", "system"),
    )


LAUNCHCTL_LIST_ARGV = (LAUNCHCTL, "list")
"""What answers for the GUI domain when its ``print`` does not: the caller's own jobs."""

_PID_COLUMN = re.compile(r"^-?[0-9]+$")
_STATUS_COLUMN = re.compile(r"^(?:-|-?[0-9]+|\([a-z]+\))$")
"""A job row's status: a dash, an exit code or signal (``0``, ``142``, ``-9``), or a note in
parentheses (``(pe)``, ``(jt)``). Every shape seen in the 1,600 rows of the three ``print``
answers and ``list`` read on 5 December 2026."""


def _job_row_pid(line: str) -> int | None:
    """The pid column of one job row, ``0`` for a job not running (``0`` or ``-``), or ``None``
    when *line* is not a row: exactly three columns, the pid or a dash, the status, the label.
    The label is checked for presence only and dropped here (trap 2.9). A row cut short (a pid
    alone, no label) is no row: read as one, it would make a broken answer look like a list."""
    parts = line.split()
    if len(parts) != 3:
        return None
    first, status, _label = parts
    if not _STATUS_COLUMN.match(status):
        return None
    if first == "-":
        return 0
    if not _PID_COLUMN.match(first):
        return None
    return int(first)


def parse_launchctl_print(text: Any) -> frozenset[int] | None:
    """The pids of the running jobs in one ``launchctl print <domain>`` answer, or ``None``
    when it is not one.

    Only the domain's own ``services`` block is read: one line per job, ``<pid> <status>
    <label>``, with pid 0 for a job not running. The ``unmanaged processes`` block lists
    processes launchd merely tracks (an app's helpers), which are not jobs, and is never
    read. A block missing, a line in it that is not a whole row (:func:`_job_row_pid`), or a
    block with no row at all makes the whole answer unread: a guess would be read as "not a
    job", and every real domain lists many jobs (measured 5 December 2026: 500, 88 and 424
    rows). The label is split off and dropped here; nothing but pids leaves this function
    (trap 2.9)."""
    if not isinstance(text, str):
        return None
    lines = text.split("\n")
    try:
        start = lines.index("\tservices = {")
    except ValueError:
        return None
    pids: set[int] = set()
    rows = 0
    for line in lines[start + 1:]:
        if line == "\t}":
            return frozenset(pids) if rows else None
        if not line.strip():
            continue
        pid = _job_row_pid(line)
        if pid is None:
            return None
        rows += 1
        if pid > 1:
            pids.add(pid)
    return None  # the block never closed: a cut answer


def parse_launchctl_list(text: Any) -> frozenset[int] | None:
    """The pids of ``launchctl list`` (``PID Status Label``, ``-`` for a job not running), or
    ``None`` when the answer is not one: no header, a line that is not a whole row
    (:func:`_job_row_pid`), or no row at all (measured 5 December 2026: 588 rows; an answer of
    the header alone is a read that went wrong, never "no jobs"). Labels are dropped here."""
    if not isinstance(text, str):
        return None
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines or lines[0].split() != ["PID", "Status", "Label"]:
        return None
    pids: set[int] = set()
    for line in lines[1:]:
        pid = _job_row_pid(line)
        if pid is None:
            return None
        if pid > 1:
            pids.add(pid)
    return frozenset(pids) if len(lines) > 1 else None


def launchd_job_pids(
    runner: "Callable[[Sequence[str], float], str] | None" = None,
    *,
    uid: int | None = None,
    timeout: float = 2.0,
) -> frozenset[int] | None:
    """The pids launchd reports for its jobs in this user's domains and the system domain
    (SPEC-CAPACITY 17.5), or ``None`` when that could not be read.

    *runner* is ``runner(argv, timeout) -> output`` and raises on a failure (default
    :func:`run_ps`, the fork-free spawn). The three ``print`` calls of :func:`launchd_argvs`
    share one bound of *timeout* seconds; for the GUI domain ``launchctl list`` is asked when
    its ``print`` does not answer. Any domain that cannot be read, an answer that cannot be
    parsed or holds no job row, or the bound passing makes the whole list unread: a pid missing
    from a list that was only partly read would be taken for "not a job". Never raises. Pids only: no label is
    stored, logged or returned."""
    run = runner if runner is not None else run_ps
    who = os.getuid() if uid is None else int(uid)
    deadline = time.monotonic() + max(0.0, float(timeout))
    found: set[int] = set()
    for n, argv in enumerate(launchd_argvs(who)):
        answers = [argv] if n else [argv, LAUNCHCTL_LIST_ARGV]
        got: frozenset[int] | None = None
        for ask in answers:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                output = run(list(ask), left)
            except Exception:  # noqa: BLE001 - a failed read is unread, never "no jobs"
                continue
            if time.monotonic() > deadline:
                return None
            got = parse_launchctl_list(output) if ask == LAUNCHCTL_LIST_ARGV else parse_launchctl_print(output)
            if got is not None:
                break
        if got is None:
            return None
        found |= got
    return frozenset(found)


def responsible_pid(pid: int) -> int | None:
    """The process macOS holds responsible for *pid* (``responsibility_get_pid_responsible_for_pid``
    in libSystem, the figure Activity Monitor groups by), or ``None`` when it cannot be read.
    Read-only. Measured on 5 December 2026: Apple's ``com.apple.Virtualization.VirtualMachine``
    service, a child of launchd, answered Docker's ``com.docker.backend``, which lies inside
    ``Docker.app``; that is how the container VM is told to be Docker's (SPEC-CAPACITY 17.7)."""
    global _RESPONSIBLE
    try:
        if _RESPONSIBLE is None:
            if sys.platform != "darwin":
                return None
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            func = lib.responsibility_get_pid_responsible_for_pid
            func.argtypes = [ctypes.c_int]
            func.restype = ctypes.c_int
            _RESPONSIBLE = func
        answer = int(_RESPONSIBLE(int(pid)))
    except Exception:  # noqa: BLE001 - not there, or not readable: unknown
        return None
    return answer if answer > 1 else None


_RESPONSIBLE: Any = None


class StaticTable:
    """A table built from plain data: test fixtures, and replaying a saved sample.

    ``procs`` maps a pid to a mapping with any of the keys ``ppid``, ``uid``,
    ``ruid``, ``start_us``, ``tdev``, ``comm``, ``footprint``, ``resident``,
    ``cpu_ns``, ``cwd``, ``argv``, ``env`` (a mapping), ``path`` and ``open`` (the paths of
    its open files, a sequence). A key left out takes the value a process that could not
    be read would give: no ``open`` key is a list that could not be read (``None``), and an
    empty sequence is a list read with nothing in it.
    """

    def __init__(self, procs: Mapping[int, Mapping[str, Any]], host: HostSample | None = None) -> None:
        self._procs = {int(pid): dict(row) for pid, row in procs.items()}
        self._host = host

    def pids(self) -> Sequence[int]:
        return tuple(self._procs)

    def info(self, pid: int) -> ProcInfo | None:
        row = self._procs.get(int(pid))
        if row is None:
            return None
        uid = int(row.get("uid", os.getuid()))
        return ProcInfo(
            pid=int(pid),
            ppid=int(row.get("ppid", 1)),
            uid=uid,
            ruid=int(row.get("ruid", uid)),
            start_us=int(row.get("start_us", 0)),
            tdev=int(row.get("tdev", NODEV)),
            comm=str(row.get("comm", "")),
        )

    def usage(self, pid: int) -> ProcUsage | None:
        row = self._procs.get(int(pid))
        if row is None or "footprint" not in row:
            return None
        return ProcUsage(
            footprint=int(row["footprint"]),
            resident=int(row.get("resident", row["footprint"])),
            cpu_ns=int(row.get("cpu_ns", 0)),
        )

    def cwd(self, pid: int) -> str | None:
        row = self._procs.get(int(pid))
        return None if row is None else row.get("cwd")

    def argv(self, pid: int) -> tuple[str, ...] | None:
        row = self._procs.get(int(pid))
        if row is None or row.get("argv") is None:
            return None
        return tuple(str(part) for part in row["argv"])

    def env_value(self, pid: int, key: str) -> str | None:
        row = self._procs.get(int(pid))
        if row is None:
            return None
        env = row.get("env")
        return None if env is None else env.get(key)

    def env_lookup(self, pid: int, key: str) -> tuple[bool, str | None]:
        """A row whose ``env`` is missing or ``None`` is an environment that was not read."""
        row = self._procs.get(int(pid))
        env = None if row is None else row.get("env")
        if env is None:
            return False, None
        return True, env.get(key)

    def path(self, pid: int) -> str | None:
        row = self._procs.get(int(pid))
        return None if row is None else row.get("path")

    def open_paths(self, pid: int) -> tuple[str, ...] | None:
        row = self._procs.get(int(pid))
        if row is None or row.get("open") is None:
            return None
        return tuple(str(part) for part in row["open"])

    def host(self) -> HostSample | None:
        return self._host


def default_table() -> ProcTable | None:
    """The live table, or ``None`` where it cannot exist (not macOS, no libproc)."""
    try:
        return LibprocTable()
    except Exception:
        return None


def reads_live_processes(table: object) -> bool:
    """Whether *table* reads this Mac's real process table (the libproc table).

    The one rule for "may the machine itself be asked": other users' heavy processes are read
    with ``ps`` only beside such a table. A fixture or a replay (:class:`StaticTable`, any
    wrapper) and ``None`` say no, so a reading over test data never reaches the machine.
    The Capacity monitor, ``collect_once`` and the CLI all ask this, never a class name."""
    return isinstance(table, LibprocTable)
