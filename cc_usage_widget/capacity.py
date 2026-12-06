"""Capacity: how full this Mac is, who holds it, and how many more sessions fit.

The design record is ``SPEC-CAPACITY.md``. This module is the engine: pure over
a :class:`~cc_usage_widget.procs.ProcTable`, the fleet's session rows and its
own previous pass. It touches no file, and the only processes it starts are the
one ``ps`` call a minute of :class:`ForeignScan` (SPEC-CAPACITY 13.10) and the one
``top`` call in five minutes of :class:`SystemBigScan`, on its own thread (15.7),
when the live panel gives them a runner.

What every caller may rely on (the contract the menu, the CLI and the worker
are written against):

* :class:`CapacitySnapshot` and the dataclasses it holds are frozen and
  swapped whole, like every other field of ``UiSnapshot``.
* Every memory figure is a *footprint* (SPEC trap 2.1): what a process has
  claimed, with compressed pages counted at their size before compression. It
  is never presented as "RAM in use".
* A process is shown as a **label** (the runtime and the script it runs, such
  as ``node vitest``) and a **place** (a folder's own name). No argv, no
  working directory and no environment value leaves this module (trap 2.9).
* A figure that could not be read is a note, never a guess (``fleet.py``'s
  honesty rule). ``ok=False`` means the pass failed; the notes say why.

Formatting lives here too (:func:`fmt_size`, :func:`headroom_token`) so the
menu, the CLI and the notifications print the same number the same way.
Sizes are binary: 1 GB is 1,024 MB, as Activity Monitor prints them.
"""

from __future__ import annotations

import os
import re
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping, Sequence

from .procs import (
    PRESSURE_CRITICAL,
    PRESSURE_NORMAL,
    PRESSURE_WARNING,
    PS_FOREIGN_ARGV,
    TOP_SYSTEM_BIG_ARGV,
    HostSample,
    ProcInfo,
    ProcTable,
    ProcUsage,
    default_table,
    launchd_job_pids,
    reads_live_processes,
    responsible_pid,
    run_ps,
)

GIB = 1024**3
MIB = 1024**2

STATE_CALM = "calm"
STATE_FEW_LEFT = "few_left"
STATE_SWAPPING = "swapping"
STATE_CRITICAL = "critical"
STATE_HEAT = "heat"
STATE_CPU = "cpu"
STATE_WALL = "wall"
"""Compressed memory is near the most macOS allows (SPEC-CAPACITY 15.7): a soft state from
:data:`WALL_NEAR`. At :data:`WALL_AT` the state is :data:`STATE_CRITICAL` instead."""

STATE_PRECEDENCE: tuple[str, ...] = (
    STATE_CRITICAL,
    STATE_SWAPPING,
    STATE_WALL,
    STATE_HEAT,
    STATE_CPU,
    STATE_FEW_LEFT,
)
"""When several states hold, the one shown is the first of these (SPEC 3.2).

The wall comes after swapping and before heat (SPEC-CAPACITY 15.7): the answer of 13.4 is
``no`` while the Mac swaps and only ``tight`` near the wall, so the state shown first is the
one with the harder answer; and of the tight states the wall is the one tied to macOS ending
processes, so it is shown before heat, CPU and few left."""

STATE_SEVERITY: Mapping[str, str] = {
    STATE_CALM: "ok",
    STATE_FEW_LEFT: "warn",
    STATE_SWAPPING: "warn",
    STATE_HEAT: "warn",
    STATE_CPU: "warn",
    STATE_WALL: "warn",
    STATE_CRITICAL: "crit",
}
"""``ok`` / ``warn`` / ``crit``: the three buckets ``render.severity`` already colours."""

STATE_WORDS: Mapping[str, str] = {
    STATE_CALM: "calm",
    STATE_FEW_LEFT: "few left",
    STATE_SWAPPING: "swapping",
    STATE_CRITICAL: "memory critical",
    STATE_HEAT: "running hot",
    STATE_CPU: "CPU saturated",
    STATE_WALL: "near the memory limit",
}

WALL_NEAR = 0.80
"""From this share of the compressor's limit the soft state :data:`STATE_WALL` holds."""
WALL_AT = 0.90
"""From this share the state is critical. On 4 December 2026 the Mac read 93.5 to 94.4% at
its peak, the evening macOS ended 4,259 processes when that store ran out (SPEC-CAPACITY 15.1)."""


def wall_share(machine: "Machine | None") -> float | None:
    """How full the compressor's store is, from 0 to 1, or ``None`` when either counter is
    unread (the panel then claims nothing). A reading above the limit is 1: the store is
    full, and no share above it means more."""
    if machine is None:
        return None
    used, limit = machine.wall_used, machine.wall_limit
    if used is None or limit is None or limit <= 0 or used < 0:
        return None
    return min(1.0, used / limit)


def wall_pct(share: float) -> int:
    """The share as a whole percent, rounded DOWN: 89.6% is drawn 89, never 90, so the
    figure a person reads never crosses a line the state has not crossed."""
    return int(share * 100)

RULE_FAST = "fast"
RULE_STUCK = "stuck"
RULE_SLOW = "slow"

DEFAULT_PER_SESSION = 550 * MIB
"""What one Claude Code session costs when none is running to measure (SPEC E6)."""

OTHER_APP_FLOOR = GIB
"""An app outside the AI tools is listed once its tree holds this much."""

HEAT_RAISE_LEVELS = frozenset({"heavy", "trapping", "sleeping"})
"""Thermal pressure that raises the heat state once held for 60 s (SPEC-CAPACITY 13.10)."""
HEAT_CLEAR_LEVELS = frozenset({"nominal", "moderate"})
"""Thermal pressure that clears it once held for 120 s. ``unknown`` does neither."""
HEAT_CRIT_LEVELS = frozenset({"trapping", "sleeping"})
"""The levels at which macOS is already slowing the Mac down: drawn in the critical tone."""


def heat_tone(level: str) -> str:
    """The tone of a heat level wherever it is drawn: ``crit`` for trapping and sleeping,
    ``warn`` for any other level that raises the heat state, nothing otherwise (``unknown``
    included). Read from the levels above, so the next vocabulary change is made once."""
    word = str(level or "")
    if word in HEAT_CRIT_LEVELS:
        return "crit"
    return "warn" if word in HEAT_RAISE_LEVELS else ""

KIND_AI = "ai"
KIND_VM = "vm"
KIND_APP = "app"
KIND_RESIDENT = "resident"
"""Another user's process, read by ``ps``: its size is resident, not a footprint."""

FOREIGN_FLOOR = GIB
"""Another user's process is listed once its resident size is this much."""
FOREIGN_INTERVAL_SECONDS = 60.0
FOREIGN_TIMEOUT_SECONDS = 2.0
NOTE_FOREIGN_UNREAD = "other users' processes could not be listed"
_SIGNED = re.compile(r"^-?\d+$")


@dataclass(frozen=True)
class ProcLine:
    """One process as the menu may show it. ``label`` is never a full argv."""

    pid: int
    start_us: int
    label: str
    footprint: int = 0
    cpu_pct: float = 0.0
    owner: str = ""
    """The session or tool it belongs to, or ``""``."""


@dataclass(frozen=True)
class SessionLoad:
    """What one live Claude Code session weighs: its whole process tree."""

    pid: int
    start_us: int
    name: str
    """The fleet's name for it (``orbit-7c``), else the folder's own name."""
    status: str = ""
    """``busy`` / ``idle`` / ``waiting`` / ``shell``, verbatim from the fleet; ``""`` when unreported."""
    headless: bool = False
    """A ``claude -p`` run: counted in memory, not a seat."""
    footprint: int = 0
    resident: int = 0
    cpu_pct: float = 0.0
    procs: int = 1
    children: tuple[ProcLine, ...] = ()
    """The three largest children, labels only (usually MCP servers and test runners)."""
    growth_mb_min: float | None = None
    """``None`` until there are enough samples to rate it."""
    kids: tuple[tuple[str, int | None, float | None, bool], ...] = ()
    """Every direct child of the root as ``(label, footprint, started_after, has_tty)``
    (SPEC-CAPACITY 19.1): the label by :func:`label_for`, the footprint of the child with its
    own subtree (``None`` when a member's usage could not be read), the seconds after the
    root's start it began (``None`` when either start is unread). Filled in the pass the engine
    already makes; :mod:`cc_usage_widget.mcp` reads its servers from here."""


@dataclass(frozen=True)
class ToolGroup:
    """One AI tool, the container VM, or another heavy app: the footprint of its whole tree."""

    key: str
    """Stable machine key: ``antigravity``, ``chatgpt_codex``, ``claude_desktop``, ``cursor``,
    ``gemini_cli``, ``local_models``, ``container_vm``, or ``app:<name>`` for another heavy app."""
    label: str
    kind: str = KIND_AI
    procs: int = 0
    footprint: int = 0
    resident: int = 0
    cpu_pct: float = 0.0
    top: ProcLine | None = None
    """Its largest member."""
    products: tuple[str, ...] = ()
    """The container VM group only (``container_vm``): the container products its members
    belong to, sorted, each once (labels of :data:`VM_PRODUCTS`); ``""`` among them for a member
    whose product could not be told. The group holds every runtime's VM (Docker Desktop,
    OrbStack, Colima, a bare QEMU, any app's macOS VM), so its figure is one product's VM only
    when this is one label (X9 of the wave 7 fix round). ``()`` for every other group."""


@dataclass(frozen=True)
class Runaway:
    """A process that is growing without end, or burning at a large size (SPEC 4.6)."""

    pid: int
    start_us: int
    label: str
    owner: str
    """A session's name, a tool's label, or ``detached``."""
    rule: str
    """:data:`RULE_FAST`, :data:`RULE_STUCK` or :data:`RULE_SLOW`."""
    footprint: int = 0
    growth_mb_min: float = 0.0
    cpu_pct: float = 0.0


LEFTOVER_PROVEN = "proven"
LEFTOVER_LIKELY = "likely"
LEFTOVER_BIG = "big"
LEFTOVER_LISTED = "listed"
LEFTOVER_CLASSES = (LEFTOVER_PROVEN, LEFTOVER_LIKELY, LEFTOVER_BIG, LEFTOVER_LISTED)
"""The stoppable classes of SPEC 4.5, in the order of its table: a process gets the FIRST one
that fits. *Never* is not a class a snapshot carries: a process in the never row is not listed
at all. Rows are shown in :func:`leftover_sort_key` order, which is another order."""

LEFTOVER_ATTENTION = frozenset({LEFTOVER_PROVEN, LEFTOVER_BIG, LEFTOVER_LIKELY})
"""The classes worth a person's attention by themselves: they raise the alert strip and block.
A *listed* one (detached, small, origin unproven) only appears in the full list."""

LEFTOVER_WORDS: Mapping[str, str] = {
    LEFTOVER_PROVEN: "left behind",
    LEFTOVER_BIG: "big",
    LEFTOVER_LIKELY: "likely left behind",
    LEFTOVER_LISTED: "detached",
}
"""One or two words per class, the same in the menu, the sheets and the CLI."""

BIG_LEFTOVER_FLOOR = GIB
"""A launchd-parented dev-tool tree this large is flagged on its first pass (SPEC 4.5)."""

LIKELY_MIN_AGE_SECONDS = 600.0
"""A *likely* leftover is at least this old: a build that has just started is not one."""

STOP_GRACE_SECONDS = 5.0
"""How long a stopped process gets before "Force stop" is offered for it (SPEC 4.10)."""

STOP_STATE_NONE = ""
STOP_STATE_STOPPING = "stopping"
"""A Stop was sent less than :data:`STOP_GRACE_SECONDS` ago: the row offers nothing."""
STOP_STATE_STILL_RUNNING = "still_running"
"""A Stop was sent at least :data:`STOP_GRACE_SECONDS` ago and it is still alive: the row
offers "Force stop"."""

HEADROOM_WINDOW_SECONDS = 180.0
"""The figure shown is the lowest reading of the last three minutes, so it falls at once and
rises only after three minutes of room. Measured on 4 Dec 2026 over 20 minutes of ten-second
passes: the raw figure changed on 80 of 119 passes and ran from 2 to 11, all from the memory
the system can hand out; the lowest of the last 180 s changed 8 times, stayed between 2 and 4,
and never showed more room than a reading had."""

FOLDER_EXISTS = "exists"
FOLDER_GONE = "gone"
FOLDER_UNKNOWN = "unknown"


def folder_state(path: str | None, *, stat: Callable[[str], Any] = os.stat) -> str:
    """Whether a process's folder is still there: :data:`FOLDER_EXISTS`, :data:`FOLDER_GONE`
    or :data:`FOLDER_UNKNOWN`.

    Only "no such file" and "not a directory" mean gone. A panel run by launchd may be refused
    a look inside ``~/Desktop`` or ``~/Documents`` on a Mac that has not granted it, and
    ``os.path.isdir`` answers ``False`` for that too, which would turn every process working
    there into a "folder deleted" leftover. Refused, unreadable or empty is *unknown*, and
    unknown is never evidence. No shell is involved (trap 2.6)."""
    if not path:
        return FOLDER_UNKNOWN
    try:
        stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return FOLDER_GONE
    except OSError:
        return FOLDER_UNKNOWN
    return FOLDER_EXISTS


def leftover_sort_key(leftover: "Leftover") -> tuple[int, int, int]:
    """The order a person is shown leftovers in: the proven first, then the likely and the big
    together, then the merely listed; the largest tree first within each."""
    rank = 0 if leftover.klass == LEFTOVER_PROVEN else (2 if leftover.klass == LEFTOVER_LISTED else 1)
    return (rank, -int(leftover.footprint), int(leftover.pid))

REFUSAL_GONE = "gone"
REFUSAL_CHANGED = "changed"
REFUSAL_NOT_MINE = "not_mine"
REFUSAL_PID1 = "pid1"
REFUSAL_PANEL = "panel"
REFUSAL_SESSION_ROOT = "session_root"
REFUSAL_LAUNCHD_JOB = "launchd_job"
REFUSAL_TERMINAL = "terminal"
REFUSAL_SHARED_DAEMON = "shared_daemon"
REFUSAL_APP_MAIN = "app_main"
REFUSAL_HAS_PARENT = "has_parent"
REFUSAL_NOT_DEV_TOOL = "not_dev_tool"
REFUSAL_ORIGIN_UNREAD = "origin_unread"
REFUSAL_IN_USE_BELOW = "in_use_below"
REFUSALS = (
    REFUSAL_GONE,
    REFUSAL_CHANGED,
    REFUSAL_NOT_MINE,
    REFUSAL_PID1,
    REFUSAL_PANEL,
    REFUSAL_SESSION_ROOT,
    REFUSAL_LAUNCHD_JOB,
    REFUSAL_TERMINAL,
    REFUSAL_SHARED_DAEMON,
    REFUSAL_APP_MAIN,
    REFUSAL_HAS_PARENT,
    REFUSAL_NOT_DEV_TOOL,
    REFUSAL_ORIGIN_UNREAD,
    REFUSAL_IN_USE_BELOW,
)
"""Why a process may not be stopped, as stable machine codes, in the order they are checked.
``gone``: no such process. ``changed``: the pid now belongs to another process (trap 2.2).
``not_mine``: another user's. ``panel``: this panel, an ancestor of it or a descendant.
``session_root``: a live Claude Code session. ``launchd_job``: a job, or anything carrying a
job's label. ``terminal``: it holds a controlling terminal. ``shared_daemon``: built to outlive
its starter and to be shared (the list in SPEC 4.5). ``app_main``: an app bundle's own
executable. ``has_parent``: its parent is alive, so it is nobody's leftover. ``not_dev_tool``:
not a developer runtime or build tool. ``origin_unread``: a child of launchd whose environment
gave no answer after three reads, and launchd's own list of its jobs could not be read either,
so nobody can say whether it is a job (SPEC 17.5); a pid that list names is ``launchd_job``,
decided at the same step. ``in_use_below``: something in its tree is still in use
(a live Claude Code session, a process on a terminal, a shared daemon), so the tree is not a
leftover and a force stop, which ends the whole tree, must never reach it. The sentence a
person reads for each belongs to :mod:`cc_usage_widget.capacity_stop`."""


@dataclass(frozen=True)
class Leftover:
    """A developer process nobody is waiting for any more, with why the panel thinks so
    (SPEC 4.5). ``label`` and ``evidence`` are the only words about it: never an argv,
    a path or an environment value (trap 2.9)."""

    pid: int
    start_us: int
    label: str
    klass: str
    """One of :data:`LEFTOVER_CLASSES`."""
    evidence: str
    """One short phrase a person can read beside the label: ``its session ended 14:02``,
    ``folder deleted``, ``detached, 72 h``, ``origin unknown``."""
    footprint: int = 0
    """Its whole tree."""
    procs: int = 1
    age_seconds: float = 0.0
    session: str = ""
    """The name of the session it came from, when the panel saw it there."""
    stop_state: str = STOP_STATE_NONE
    """:data:`STOP_STATE_NONE`, :data:`STOP_STATE_STOPPING` or :data:`STOP_STATE_STILL_RUNNING`."""
    heavy: bool = False
    """Its tree holds :data:`BIG_LEFTOVER_FLOOR` or more, held once reached while it keeps 90%
    of that. What the big class and the notification both key on, so a tree at the line
    neither changes class nor notifies again with every pass."""

    @property
    def token(self) -> str:
        """``<pid>.<start in microseconds>``: what ``bswap capacity stop`` takes (SPEC 4.10)."""
        return f"{self.pid}.{self.start_us}"


@dataclass(frozen=True)
class Verdict:
    """What the engine says about one identity at the moment it is asked: the re-read every
    action makes before it does anything (trap 2.2, SPEC 4.10)."""

    pid: int
    start_us: int
    stoppable: bool = False
    klass: str = ""
    """One of :data:`LEFTOVER_CLASSES` when ``stoppable``."""
    refusal: str = ""
    """One of :data:`REFUSALS` when not ``stoppable``."""
    label: str = ""
    evidence: str = ""
    members: tuple[tuple[int, int], ...] = ()
    """Its tree as ``(pid, start_us)`` pairs, the root first and every child after its parent."""
    footprint: int = 0


@dataclass(frozen=True)
class Machine:
    """The host, display-ready. Sizes are bytes."""

    ram_total: int
    wanted: int
    """The footprints of all the user's processes added up: what they have claimed."""
    available: int
    """Free, purgeable and file-backed pages: what can be handed out without compressing anything."""
    swap_used: int = 0
    swap_total: int = 0
    swap_growth_10min: int = 0
    compressor_occupied: int = 0
    compressor_stored: int = 0
    pressure: str = "unknown"
    """``normal`` / ``warning`` / ``critical`` / ``unknown``."""
    cpu_busy_pct: float | None = None
    """``None`` on the first pass: it takes two to rate."""
    load1: float = 0.0
    load5: float = 0.0
    ncpu: int = 1
    thermal: str = "unknown"
    disk_free: int = 0
    disk_total: int = 0
    wall_used: int | None = None
    """Compressor segments in use; ``None`` on a Mac that lacks the counter (SPEC-CAPACITY 15.7)."""
    wall_limit: int | None = None
    """The most segments macOS allows before it ends processes; ``None`` when unread or zero."""
    load15: float | None = None
    """The 15-minute load average; ``None`` when unread (SPEC-CAPACITY 19.5). The host sample
    writes 0.0 for all three averages when ``getloadavg`` fails, so three zeros read as unread:
    a running Mac never averages exactly zero over fifteen minutes."""
    core_kinds: tuple[tuple[str, int], ...] = ()
    """The Mac's kinds of core, fastest first, each ``(name, logical cores)`` under the Mac's OWN
    name (``hw.perflevelN.name`` and ``.logicalcpu``): the build Mac calls its two levels Super and
    Performance, so no name is assumed. ``()`` when unread, when the Mac has one kind, or when any
    level's name or count could not be read whole (SPEC-CAPACITY 19.5 as joined): never a half."""


@dataclass(frozen=True)
class SystemProc:
    """A process of root or of another user holding 1 GB or more, which libproc cannot read
    (SPEC-CAPACITY 15.7). Read by ``top``: its name is the kernel's short name (at most 16
    characters), never a command line. Sizes are bytes."""

    name: str
    footprint: int
    """``top``'s MEM column: the footprint, compressed pages counted at their size before."""
    compressed: int
    """``top``'s CMPRS column: the part of it the compressor holds."""
    pid: int = 0


@dataclass(frozen=True)
class CapacitySnapshot:
    """One pass, as every reader sees it."""

    sampled_at: float
    ok: bool = True
    """``False``: the pass failed and the figures below are absent or old; ``notes`` says why."""
    machine: Machine | None = None
    headroom: int | None = None
    """``N``: how many more sessions fit without swapping harder. ``None`` when unknown."""
    per_session: int = DEFAULT_PER_SESSION
    state: str = STATE_CALM
    states: tuple[str, ...] = ()
    """Every state that holds, in :data:`STATE_PRECEDENCE` order; ``state`` is the first."""
    reason: str = ""
    """One sentence a person can read next to the number."""
    sessions: tuple[SessionLoad, ...] = ()
    tools: tuple[ToolGroup, ...] = ()
    other_apps: tuple[ToolGroup, ...] = ()
    top_cpu: tuple[ProcLine, ...] = ()
    runaways: tuple[Runaway, ...] = ()
    self_footprint: int = 0
    """The panel process's own footprint: the one figure the self check, the doctor and
    ``--json`` all read. Zero when no process was named as the panel (a CLI with none running)."""
    self_over_cap: bool = False
    """The panel has stayed above ``capacity_self_cap_mb`` for three passes (SPEC 4.9)."""
    notes: tuple[str, ...] = ()
    stale: bool = False
    leftovers: tuple[Leftover, ...] = ()
    """Stoppable leftovers in :func:`leftover_sort_key` order, the largest first within a class."""
    headroom_now: int | None = None
    """This pass's own reading. ``headroom`` is the lowest reading of the last
    :data:`HEADROOM_WINDOW_SECONDS`, so the figure a person sees does not jump with every
    gigabyte the system moves; the states are stepped on this one, as before."""
    pressure_recent: str = ""
    """The worst kernel memory pressure level of the last :data:`HEADROOM_WINDOW_SECONDS`
    (``normal``, ``warning`` or ``critical``; empty when no pass in the window read one).
    The level dips to normal for half a minute at a time on a loaded Mac, so an answer read
    from this pass's level alone would flip with it (SPEC 13.4)."""
    system_big: tuple[SystemProc, ...] = ()
    """Processes of root and of other users holding 1 GB or more, the largest first, from
    the last ``top`` call (at most one in :data:`SYSTEM_BIG_INTERVAL_SECONDS`). Empty until the
    first call, and when none holds that much."""
    dev_counts: tuple[tuple[str, int, int], ...] = ()
    """``(label, count, footprint)`` over this user's processes that :func:`is_dev_tool` calls
    developer tools and whose usage this pass read, the largest footprint first, at most
    :data:`DEV_COUNTS_MAX` labels (SPEC-CAPACITY 19.2). Labels only: the tuning counters read it."""

    @property
    def severity(self) -> str:
        return STATE_SEVERITY.get(self.state, "ok")

    def display_key(self) -> tuple[Any, ...]:
        """What a person can see, rounded: the worker publishes only when this changes (SPEC 4.2)."""
        machine = self.machine
        return (
            self.ok,
            self.state,
            self.headroom,
            None if machine is None else _step(machine.wanted, GIB // 2),
            None if machine is None else _step(machine.swap_used, GIB),
            None if machine is None else machine.pressure,
            self.pressure_recent,
            None if machine is None else machine.thermal,
            tuple((s.pid, s.start_us, s.status, _step(s.footprint, 50 * MIB)) for s in self.sessions),
            tuple((t.key, _step(t.footprint, GIB // 10)) for t in self.tools[:3]),
            tuple((t.key, _step(t.footprint, GIB // 2)) for t in self.other_apps[:3]),
            tuple((r.pid, r.start_us, r.rule) for r in self.runaways),
            self.self_over_cap,
            self.notes,
            # A leftover row is seen too: its class, its stop state ("stopping" turning into
            # "still running" after five seconds) and its size. Its age in the evidence is not:
            # a minute's tick alone is no reason to rebuild the menu.
            tuple((l.pid, l.start_us, l.klass, l.stop_state, _step(l.footprint, GIB // 10)) for l in self.leftovers),
            None if wall_share(machine) is None else _step(wall_pct(wall_share(machine) or 0.0), 5),
            tuple((p.name, _step(p.footprint, GIB // 2)) for p in self.system_big[:3]),
        )

    def urgent_key(self) -> tuple[Any, ...]:
        """What must reach the screen and the notifier at once: whether there is a reading, the
        state, the alarms. Everything else in :meth:`display_key` is a figure, and on a working
        Mac some figure moves on nearly every pass, so the worker lets figures ride with the
        next repaint instead of rebuilding the whole menu for each (SPEC 4.2, trap 2.8)."""
        return (
            self.ok,
            self.stale,
            self.state,
            self.states,
            tuple((r.pid, r.start_us, r.rule) for r in self.runaways),
            self.self_over_cap,
            self.notes,
            tuple(
                (l.pid, l.start_us, l.klass, l.stop_state)
                for l in self.leftovers
                if l.klass in LEFTOVER_ATTENTION
            ),
        )


def _step(value: int, step: int) -> int:
    return int(round(value / step)) if step else int(value)


# ---------------------------------------------------------------------------
# Formatting shared by the menu, the CLI and the notifications
# ---------------------------------------------------------------------------


def fmt_size(nbytes: int | float) -> str:
    """``525 MB`` under a gigabyte, ``8.8 GB`` from there on. Binary units."""
    value = float(nbytes)
    if value >= GIB:
        return f"{value / GIB:.1f} GB"
    return f"{value / MIB:.0f} MB"


def fmt_gb(nbytes: int | float) -> str:
    return f"{float(nbytes) / GIB:.1f} GB"


def headroom_token(snapshot: "CapacitySnapshot | None") -> str:
    """The short figure: ``+4``, or ``mem!`` in the critical state where no number means anything."""
    if snapshot is None or not snapshot.ok or snapshot.headroom is None:
        return ""
    if snapshot.state == STATE_CRITICAL:
        return "mem!"
    return f"+{snapshot.headroom}"


_RUNTIMES = re.compile(r"^(node|[Pp]ython[0-9.]*|bun|deno|tsx|npm|npx|pnpm|yarn|uv|uvx|ruby|java)$")
_LAUNCHERS = re.compile(r"^(npm|npx|pnpm|yarn|bun|uv|uvx)$")
_WORKTREE = re.compile(r"/\.claude/worktrees/([^/]+)")

# What a label may show (trap 2.9). An argv is free text: inline code, the value of an option,
# a URL with a token in its query, a title a process wrote over its own ``argv[0]``. So a word
# reaches a label only when it has the shape of a program, a script or a module name.
_ARGV0_WORD = re.compile(r"^-?[A-Za-z0-9_@][A-Za-z0-9_.@+-]{0,39}$")
_FILE_NAME = re.compile(r"^[A-Za-z0-9_@][A-Za-z0-9_ .@+()-]{0,47}$")
_WORD = re.compile(r"^[A-Za-z0-9_@][A-Za-z0-9_.@+-]{0,39}$")
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,39}$")
_SCRIPT_EXT = re.compile(r"\.(js|mjs|cjs|jsx|ts|mts|cts|tsx|py|pyz|rb|jar|sh|pl|php)$")
_PATHISH = re.compile(r"^[A-Za-z0-9_@.~+/-]+$")
"""A word that can be a path on this machine or a bare name. A URL, ``user:password@host``,
``key=value`` and anything with a query has a character outside this set and is free text:
the last segment of ``https://host/hook/<token>`` is a token, not a script."""
_LAUNCHER_VERBS = frozenset({"run", "exec", "x", "dlx"})
"""After one of these a launcher's next word is still its own grammar (``npm run dev``,
``uv run python``). After a package name it is the PACKAGE's argument (``npx mcp-remote
<url or key>``): free text, never shown."""
_PATHISH_SPACED = re.compile(r"^(/|\./|\.\./|~/)[A-Za-z0-9_@.~+/ -]+$")
"""The same, with spaces allowed, for a word that IS a path (it starts with ``/``, ``./``,
``../`` or ``~/``): folders such as ``Application Support`` are ordinary on a Mac. A phrase
with spaces that is not a path stays free text."""
_INLINE_LONG = frozenset({"--eval", "--print", "--command"})
_INLINE_SHORT = re.compile(r"^-[A-Za-z]*[cep]$")
"""Inline code: ``-c`` / ``-e`` / ``-p`` and any cluster of short flags ending in one
(``python3 -Ic``, ``node -pe``). What follows such a flag is code and then that code's own
arguments, which are free text: the label ends at the flag. Erring this way costs a word now
and then (``uv run -p 3.12 x.py`` shows as ``uv run -p``); erring the other way showed the
argument after the code, which is where a token goes (found in review)."""
_BARE_FLAGS = frozenset(
    {
        "--", "-y", "--yes", "-u", "-B", "-E", "-I", "-O", "-OO", "-q", "-s", "-S", "-v",
        "--silent", "--quiet", "--watch", "--inspect", "--inspect-brk", "--frozen", "--locked",
        "--offline", "--isolated",
    }
)  # fmt: skip
"""Options known to take no value. After any other option without an ``=``, the next word may
be that option's value, and is shown only if it has a script's extension."""
_BARE_FLAG_PREFIXES = ("--no-", "--experimental-", "--enable-", "--disable-", "--trace-", "--harmony")


def _program_name(argv0: str, path: str) -> str:
    """The program's own name. ``argv[0]`` wins when it is one plain word (``claude``, whose
    image file is named for its version: trap 2.5), else the image's file name, which a process
    cannot rewrite; an ``argv[0]`` with spaces counts only as an absolute path (an app's helper)."""
    first = os.path.basename(argv0) if argv0 else ""
    image = os.path.basename(path) if path else ""
    if first and _ARGV0_WORD.match(first):
        return first
    if image and _FILE_NAME.match(image):
        return image
    if first and argv0.startswith("/") and _FILE_NAME.match(first):
        return first
    return ""


def _script_words(name: str, parts: Sequence[str]) -> list[str]:
    """What a runtime runs, as one word (two after a launcher's own verb: ``npm run dev``),
    read by the runtime's own grammar and never by position alone. Inline code shows as its
    flag only; a URL or anything else that is not a path or a bare name ends the label."""
    launcher = bool(_LAUNCHERS.match(name))
    words: list[str] = []
    value_next = False  # the previous word was an option that may take this one as its value
    for index, part in enumerate(parts[1:9], start=1):
        if not part:
            continue
        if part in _INLINE_LONG or _INLINE_SHORT.match(part):
            words.append(part)
            break
        if part == "-m":
            module = parts[index + 1] if index + 1 < len(parts) else ""
            words.append(f"-m {module}" if _MODULE.match(module or "") else "-m")
            break
        if part.startswith("-"):
            value_next = not ("=" in part or part in _BARE_FLAGS or part.startswith(_BARE_FLAG_PREFIXES))
            continue
        base = os.path.basename(part)
        shown = bool((_PATHISH.match(part) or _PATHISH_SPACED.match(part)) and _WORD.match(base))
        if value_next:
            value_next = False
            if not (shown and _SCRIPT_EXT.search(base)):
                continue  # most likely the option's value: not ours to show
        elif not shown:
            break  # free text where a script would be
        words.append(base)
        if not (launcher and len(words) == 1 and base in _LAUNCHER_VERBS):
            break
    return words


_VITEST_TITLE = re.compile(r"node \(vitest( [0-9]+)?\)")
"""The title vitest writes over its own ``argv[0]`` (``process.title``): ``node (vitest)`` for the
runner and ``node (vitest N)`` for its Nth forked worker. The title erases the rest of the argv,
so without this both read as plain ``node`` and the test workers could not be counted
(SPEC-CAPACITY 19.2, E3 of the wave 7 join). Matched whole: nothing else of the argv is read."""


def label_for(argv: Sequence[str] | None, path: str | None) -> str:
    """The program, and for a runtime what it runs (``node vitest``, ``python3 -c``). Never the
    text of an argument: an argv can hold a secret, and a label goes to a menu row, a
    notification and ``--json`` (trap 2.9; ``test_a_label_never_carries_the_text_of_an_argument``)."""
    parts = [part if isinstance(part, str) else "" for part in (argv or ())]
    name = _program_name(parts[0] if parts else "", path or "")
    if name == "node" and parts:
        title = _VITEST_TITLE.fullmatch(parts[0])
        if title:
            return "node vitest worker" if title.group(1) else "node vitest"
    if name and _RUNTIMES.match(name):
        name = " ".join([name, *_script_words(name, parts)])
    return (name or "?")[:48]


def place_for(cwd: str | None) -> str:
    """A worktree's name, else the folder's own name. Never the path."""
    if not cwd:
        return "unknown folder"
    match = _WORKTREE.search(cwd)
    return match.group(1) if match else (os.path.basename(cwd.rstrip("/")) or "/")


def is_claude_code(argv: Sequence[str] | None, path: str | None) -> bool:
    """Recognise the CLI by ``argv[0]`` or its executable path, never by the short name (trap 2.5)."""
    parts = list(argv or ())
    if parts and os.path.basename(parts[0]) == "claude":
        return True
    return "/claude/versions/" in (path or "")


_DEV_TOOLS = re.compile(
    r"^(node|bun|deno|tsx|npm|npx|pnpm|yarn|uv|uvx|[Pp]ython[0-9.]*|ruby|java|go|gopls|cargo|rustc|"
    r"rust-analyzer|esbuild|tsc|tsgo|tsserver|vitest|jest|playwright|gradle|mvn|dotnet|php|perl|clang|"
    r"swift|swift-frontend|make|ninja|cmake)$"
)


def is_dev_tool(argv: Sequence[str] | None, path: str | None) -> bool:
    """A developer runtime or build tool: what a leftover or a stuck runaway can be (SPEC 4.5, 4.6).

    Read from ``argv[0]`` and the executable path, never from the kernel's short name, which
    for the Claude Code CLI is a version number (trap 2.5). The CLI itself counts.
    """
    if is_claude_code(argv, path):
        return True
    parts = list(argv or ())
    names = (os.path.basename(parts[0]) if parts and parts[0] else "", os.path.basename(path or ""))
    return any(name and _DEV_TOOLS.match(name) for name in names)


# ---------------------------------------------------------------------------
# The engine. SPEC 3.2 (states), 4.3 (attribution), 4.6 (runaways), 4.9 (self check).
# ---------------------------------------------------------------------------

DEV_COUNTS_MAX = 40
"""How many labels :attr:`CapacitySnapshot.dev_counts` keeps: a bound on what a pass hands on,
not a limit a working Mac reaches (it runs a dozen developer-tool labels at once)."""

CORE_LEVELS_KEY = "hw.nperflevels"
"""How many kinds of core the Mac has; each kind ``N`` is then read from ``hw.perflevelN.name`` and
``hw.perflevelN.logicalcpu``, once per engine: the hardware does not change. Level 0 is the fastest."""

CORE_LEVELS_MAX = 8
"""More levels than this is not an answer a Mac gives: read as unread rather than asked level by level."""

CORE_NAME_MAX = 24
"""The longest name of a kind of core kept (letters only): a longer or odd one empties the field."""

PANEL_KEY = "panel"
"""The group of this panel's own processes. Counted in what the Mac holds, never a tool row:
the self check (SPEC 4.9) watches it."""

RUNAWAY_FLOOR = 512 * MIB
"""Only processes above this size get a footprint ring (SPEC 4.6)."""

RUNAWAY_PERSIST_SECONDS = 300.0
"""A fast climb is listed, and so notified, only when the process is still above the floor this
long after the rule first fired. Nearly every build climbs like a runaway and then ends: on the
rule's first day (4 December 2026) the panel notified 58 times, 46 of them for a process under a
minute old, and of the 34 an independent recorder also saw, 26 were last seen within five minutes
of their start, none between five and seven, and 8 lived on (SPEC 4.6). Whether it stays is what
told the two apart."""

_TOOL_PATHS: tuple[tuple[str, str, str, str], ...] = (
    ("antigravity", "Antigravity", KIND_AI, r"/Antigravity\.app/"),
    ("chatgpt_codex", "ChatGPT / Codex", KIND_AI, r"/ChatGPT\.app/|/Codex\.app/|(^|/)codex$"),
    ("claude_desktop", "Claude desktop app", KIND_AI, r"/Claude\.app/"),
    ("cursor", "Cursor", KIND_AI, r"/Cursor\.app/"),
    ("local_models", "Local models", KIND_AI, r"(^|/)ollama$|/Ollama\.app/|/LM Studio\.app/"),
    (
        "container_vm",
        "Container VM",
        KIND_VM,
        r"com\.apple\.Virtualization\.VirtualMachine|/Docker\.app/|/OrbStack\.app/|(^|/)(colima|limactl)$|qemu-system",
    ),
)
_TOOL_PATTERNS = tuple((key, re.compile(pattern)) for key, _label, _kind, pattern in _TOOL_PATHS)

_ARGV_TOOLS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("chatgpt_codex", re.compile(r"^codex(\.[cm]?js)?$")),
    ("gemini_cli", re.compile(r"^gemini(\.js)?$")),
)
"""Tools that are a command rather than an app: recognised by ``argv[0]``, the executable, or
the script a runtime runs (``node .../bin/gemini``). Each such process is a tool root."""

TOOL_META: Mapping[str, tuple[str, str]] = {
    **{key: (label, kind) for key, label, kind, _pattern in _TOOL_PATHS},
    "gemini_cli": ("Gemini CLI", KIND_AI),
}
"""Every tool key the engine can produce, with its label and kind."""

_JOB_LABELS: tuple[tuple[str, str], ...] = (
    ("com.cc-usage-widget", PANEL_KEY),
    ("com.openai.", "chatgpt_codex"),
)
"""launchd job-label prefixes and the group that owns them (SPEC 4.3, E9)."""

_APP_BUNDLE = re.compile(r"/([^/]+)\.app/")
_MAIN_EXE_TAIL = re.compile(r"^Contents/MacOS/[^/]+$")


def _is_main_executable(path: str) -> bool:
    """The outermost bundle's own executable (``X.app/Contents/MacOS/X``), not a helper inside it."""
    index = path.find(".app/")
    return index >= 0 and bool(_MAIN_EXE_TAIL.match(path[index + 5 :]))


def _is_app_main(path: str) -> bool:
    """An app's own executable, the thing a person quits from the app itself (SPEC 12.3).

    Not an interpreter's stub inside a framework. A framework build of Python (Homebrew's,
    python.org's) runs every script as
    ``…/Python.framework/Versions/3.x/Resources/Python.app/Contents/MacOS/Python``: that is a
    developer tool like any other python, and "It is an app: quit it from the app" would be
    the wrong thing to say about a script it left behind."""
    return _is_main_executable(path) and ".framework/" not in path


def _job_label(value: str | None) -> str:
    """``XPC_SERVICE_NAME`` has three answers (trap 2.3): a job label, ``0`` or
    ``application.…`` (an interactive descendant), or nothing. Only the first is a label."""
    if not value or value == "0" or value.startswith("application."):
        return ""
    return value


ORIGIN_INTERACTIVE = "interactive"
ORIGIN_JOB = "job"
ORIGIN_UNKNOWN = "unknown"

ORIGIN_READS = 3
ORIGIN_RETRY_SECONDS = 0.05
"""No answer to "where did it come from" is believed only after this many reads, this far
apart: once per process, a tenth of a second in all, on the worker thread."""


def _origin(value: str | None) -> str:
    """The three answers of ``XPC_SERVICE_NAME`` as a word (trap 2.3, E11). No answer, or an
    empty one, is *unknown*, and unknown is never read as interactive: of 254 launchd-parented
    processes on the evidence Mac, 218 gave no value."""
    if _job_label(value):
        return ORIGIN_JOB
    if value == "0" or (value or "").startswith("application."):
        return ORIGIN_INTERACTIVE
    return ORIGIN_UNKNOWN


_SHARED_DAEMONS = frozenset(
    name.lower()
    for name in (
        "GradleDaemon", "KotlinCompileDaemon", "bazel", "bazel-real", "buck", "buckd", "buck2",
        "watchman", "sccache", "tmux", "screen", "caffeinate", "ollama", "docker", "dockerd",
        "containerd", "com.docker.backend", "colima", "limactl", "lima", "OrbStack",
    )
)  # fmt: skip
_SHARED_PREFIXES = ("qemu-system-",)


def _is_shared_daemon(argv: Sequence[str], path: str) -> bool:
    """A daemon built to outlive the command that started it and to be shared (SPEC 4.5, E10):
    a Gradle daemon started from a terminal is launchd-parented, 4 GB, and somebody's next
    build is waiting for it. Matched on the program's name, the image's name and each word of
    the argv (a path word by its last part, a class name by its last dotted part, so
    ``org.gradle.launcher.daemon.bootstrap.GradleDaemon`` is a Gradle daemon). The argv is read
    here to decide and is never stored. A false match only refuses, which is the safe side."""
    words = [path, *(word for word in list(argv)[:96] if word and not word.startswith("-"))]
    for word in words:
        base = os.path.basename(word.rstrip("/")).lower()
        if not base:
            continue
        for name in (base, base.rsplit(".", 1)[-1]):
            if name in _SHARED_DAEMONS or name.startswith(_SHARED_PREFIXES):
                return True
    return False


class _Facts:
    """What the engine derives from one process's argv and path, kept per ``(pid, start_us)``
    so the argv is read once per process and never stored (trap 2.9): only the label and a
    few flags survive. ``path`` is kept to notice an ``exec`` (same pid and start time, new image)."""

    __slots__ = (
        "path", "label", "claude", "headless", "root_key", "tool_key", "app", "dev", "job", "job_read",
        "origin", "shared", "origin_reads",
    )  # fmt: skip

    def __init__(self, argv: Sequence[str], path: str) -> None:
        self.path = path
        self.label = label_for(argv, path)
        self.claude = is_claude_code(argv, path)
        self.headless = any(part in ("-p", "--print") for part in argv)
        self.dev = is_dev_tool(argv, path)
        self.shared = _is_shared_daemon(argv, path)
        self.origin = ORIGIN_UNKNOWN
        self.origin_reads = 0
        self.tool_key = next((key for key, pattern in _TOOL_PATTERNS if pattern.search(path)), "")
        self.app = ""
        if ".app/" in path:
            bundle = _APP_BUNDLE.search(path)
            self.app = bundle.group(1) if bundle else ""
        root = ""
        if not self.claude:
            names = [os.path.basename(argv[0]) if argv and argv[0] else "", os.path.basename(path)]
            if names[0] and _RUNTIMES.match(names[0]):
                script = next((part for part in argv[1:4] if part and not part.startswith("-")), "")
                names.append(os.path.basename(script))
            for key, pattern in _ARGV_TOOLS:
                if any(name and pattern.match(name) for name in names):
                    root = key
                    break
            if not root and self.tool_key and (_is_main_executable(path) or ".app/" not in path):
                root = self.tool_key
        self.root_key = root
        self.job = ""
        self.job_read = False


class _Since:
    """When a condition began to hold without a break, on the engine's clock."""

    __slots__ = ("at",)

    def __init__(self) -> None:
        self.at: float | None = None

    def held(self, now: float, cond: bool, window: float, cold: bool = False) -> bool:
        """``True`` once ``cond`` has held for ``window`` seconds. ``cold`` (the engine's first
        pass, which has no history) takes the reading as having held for the window. A clock
        that steps back restarts the count rather than reading as a long hold."""
        if not cond:
            self.at = None
            return False
        if self.at is None or self.at > now:
            self.at = now - window if cold else now
        return now - self.at >= window


class _Latch:
    """A state with a window to be raised and a looser one to clear (trap 2.10)."""

    __slots__ = ("on", "up", "down")

    def __init__(self) -> None:
        self.on = False
        self.up = _Since()
        self.down = _Since()

    def step(
        self,
        now: float,
        raise_cond: bool,
        raise_window: float,
        clear_cond: bool,
        clear_window: float,
        cold: bool = False,
    ) -> bool:
        if self.on:
            if self.down.held(now, clear_cond, clear_window):
                self.on, self.down.at = False, None
        elif self.up.held(now, raise_cond, raise_window, cold):
            self.on, self.up.at = True, None
        return self.on


class _Track:
    """The bounded memory of one large process (SPEC 4.6): a fine ring for the last three
    minutes, a coarse one (one sample per five minutes) for the last two hours, the start of
    its current hot streak, and the rule that raised it, once, with the moment it did."""

    __slots__ = ("fine", "coarse", "hot", "rule", "since")

    def __init__(self) -> None:
        self.fine: deque[tuple[float, int, float | None]] = deque(maxlen=64)
        self.coarse: deque[tuple[float, int]] = deque(maxlen=40)
        self.hot = _Since()
        self.rule = ""
        self.since = 0.0


def _keep_anchor(ring: deque, cutoff: float) -> None:
    """Drop old samples but keep the newest one at or before ``cutoff``, so a window always
    has a reading at its far edge once the engine has been running that long."""
    while len(ring) >= 2 and ring[1][0] <= cutoff:
        ring.popleft()


def _anchor(ring: deque, cutoff: float) -> Any:
    """The newest sample at or before ``cutoff``, or ``None`` when the ring is younger."""
    found = None
    for item in ring:
        if item[0] <= cutoff:
            found = item
        else:
            break
    return found


BIG_LEFTOVER_HOLD = 0.9
"""Once big, a tree stays big while it holds this share of :data:`BIG_LEFTOVER_FLOOR`, so a
tree at the line does not change class (and raise and drop its alert) with every pass."""

_LINEAGE_CAP = 8192
"""A hard ceiling on the lineage memory, beside its pruning: never reached by a working Mac
(a session tree is tens of processes), there so that nothing it holds can grow without end."""

_AGENT_WORKTREE = re.compile(r"/\.claude/worktrees/[^/]")
_TRASHED = re.compile(r"(^|/)\.ccd-trash[^/]*(/|$)")


class _Lineage:
    """Which session's tree a live process was seen in (SPEC 12.2): the root's identity, the
    session's name, the time of the pass that found the root gone, and whether the process
    left the tree while its root was still alive (detached on purpose, never proven)."""

    __slots__ = ("root", "name", "ended_at", "detached")

    def __init__(self, root: tuple[int, int]) -> None:
        self.root = root
        self.name = ""
        self.ended_at: float | None = None
        self.detached = False


def _ancestors(pid: int, infos: Mapping[int, ProcInfo]) -> list[int]:
    """Parent, grandparent and so on, stopping before launchd (pid 1) and pid 0, at a pid that
    cannot be read, at a loop, or after 64 hops."""
    out: list[int] = []
    seen = {pid}
    current = infos[pid].ppid if pid in infos else 0
    while current > 1 and current in infos and current not in seen and len(out) < 64:
        out.append(current)
        seen.add(current)
        current = infos[current].ppid
    return out


def _kids_of(infos: Mapping[int, ProcInfo], uid: int) -> dict[int, list[int]]:
    """Children by parent, the user's own processes only: what a force stop may signal."""
    kids: dict[int, list[int]] = {}
    for pid, info in infos.items():
        if info.uid == uid and info.ruid == uid and info.ppid != pid:
            kids.setdefault(info.ppid, []).append(pid)
    return kids


TREE_MAX = 4096
"""The most members a walk of one process tree takes. A walk that would take more gives no
footprint (:meth:`CapacityEngine._direct_kids`): the sum so far is not the tree's."""


def _tree(
    root: int, infos: Mapping[int, ProcInfo], kids: Mapping[int, list[int]], limit: int = TREE_MAX
) -> list[tuple[int, int]]:
    """A process and its descendants as identities, the root first and every child after its
    parent (breadth first), at most *limit*."""
    members = [(root, infos[root].start_us)]
    seen = {root}
    queue: deque[int] = deque([root])
    while queue and len(members) < limit:
        for child in sorted(kids.get(queue.popleft(), ())):
            if child in seen or len(members) >= limit:
                continue
            seen.add(child)
            members.append((child, infos[child].start_us))
            queue.append(child)
    return members


def _read_core_kinds(
    sysctl_int: "Callable[[str], int | None] | None",
    sysctl_str: "Callable[[str], str | None] | None",
) -> tuple[tuple[str, int], ...]:
    """``((name, logical cores), ...)`` fastest first, or ``()`` (see :attr:`Machine.core_kinds`).

    A name is kept only when it is 1 to :data:`CORE_NAME_MAX` letters, a count only when it is a
    positive int; one level that fails either, or a reader that raises, gives ``()``."""
    if sysctl_int is None or sysctl_str is None:
        return ()
    try:
        levels = sysctl_int(CORE_LEVELS_KEY)
        if not isinstance(levels, int) or isinstance(levels, bool) or not 2 <= levels <= CORE_LEVELS_MAX:
            return ()
        kinds: list[tuple[str, int]] = []
        for level in range(levels):
            name = sysctl_str(f"hw.perflevel{level}.name")
            count = sysctl_int(f"hw.perflevel{level}.logicalcpu")
            if not isinstance(name, str) or not (1 <= len(name) <= CORE_NAME_MAX and name.isalpha()):
                return ()
            if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
                return ()
            kinds.append((name, count))
    except Exception:
        return ()
    return tuple(kinds)


def _load15(host: HostSample) -> float | None:
    """The 15-minute load, or ``None`` when the host sample could not read the averages: the
    sample writes 0.0 for all three when ``getloadavg`` fails (``procs.LibprocTable.host``), and
    a figure that was not read is never drawn as zero."""
    if host.load1 == 0.0 and host.load5 == 0.0 and host.load15 == 0.0:
        return None
    return float(host.load15)


def _dev_counts(rows: Mapping[int, "_Row"], facts: Mapping[int, "_Facts"]) -> tuple[tuple[str, int, int], ...]:
    """``(label, count, footprint)`` of the developer-tool processes this pass read, by the
    engine's own rule (:func:`is_dev_tool`), the largest footprint first, at most
    :data:`DEV_COUNTS_MAX`. Labels only (SPEC-CAPACITY 19.2)."""
    by_label: dict[str, list[int]] = {}
    for pid, row in rows.items():
        fact = facts[pid]
        if not fact.dev:
            continue
        cell = by_label.setdefault(fact.label, [0, 0])
        cell[0] += 1
        cell[1] += row.usage.footprint
    ranked = sorted(by_label.items(), key=lambda item: (-item[1][1], item[0]))
    return tuple((label, count, footprint) for label, (count, footprint) in ranked[:DEV_COUNTS_MAX])


def _age_words(seconds: float) -> str:
    """``N min`` under an hour, ``N h`` under 100 hours, ``N d`` from there (SPEC 12.2)."""
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < 100 * 3600:
        return f"{int(seconds // 3600)} h"
    return f"{int(seconds // 86400)} d"


def age_words(seconds: float) -> str:
    """How long something has run, in the engine's own words (:func:`_age_words`): a public
    name so that another module draws an age as the engine does and never keeps a copy of the
    rule (X18 of the wave 7 fix round)."""
    return _age_words(seconds)


def codex_work(argv: Sequence[str], path: str) -> str:
    """What a process is to Codex by the engine's own rule (SPEC 16.5): ``"cli"`` for the Codex
    command line (the binary, or a runtime running its script, outside an app bundle),
    ``"engine"`` for the codex binary inside an app's bundle, ``""`` for anything that is not a
    Codex root. The rule :meth:`CapacityEngine._agent_work` applies to a ``chatgpt_codex`` root,
    under a public name (X18 of the wave 7 fix round): :mod:`cc_usage_widget.codex_sessions`
    asks here rather than keep a second copy that could drift. The argv is read to decide and
    never kept."""
    fact = _Facts(tuple(argv), str(path or ""))
    if fact.root_key != "chatgpt_codex":
        return ""
    return CapacityEngine._agent_work(fact)


VM_PRODUCTS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("Docker Desktop", re.compile(r"/Docker\.app/")),
    ("OrbStack", re.compile(r"/OrbStack\.app/")),
    ("Colima / Lima", re.compile(r"(^|/)(colima|limactl)$")),
    ("QEMU", re.compile(r"qemu-system")),
)
"""The container products the container VM group can hold, by the executable's path (the
group's own patterns, :data:`_TOOL_PATHS`). Colima runs Lima's ``limactl``, so both are one
product. A member takes the product of the outermost process above it in the group that has
one (Lima's ``qemu-system`` is Colima's VM). macOS's own VM service runs for whichever app asked
for it, so its product is that of the process macOS holds responsible for it
(:func:`procs.responsible_pid`)."""

VM_SERVICE = "com.apple.Virtualization.VirtualMachine"
"""macOS's VM process, from ``/System``: its path says nothing of which app it runs for."""


def vm_product(path: str | None) -> str:
    """The container product whose executable *path* is (:data:`VM_PRODUCTS`), or ``""``."""
    for label, pattern in VM_PRODUCTS:
        if pattern.search(path or ""):
            return label
    return ""


def _folder_evidence(cwd: str | None, stat: Callable[[str], Any]) -> str:
    """Why a process's folder says nobody is waiting for it, or ``""``. Gone is
    :func:`folder_state`'s answer, so a folder the panel may not look into is not gone. The
    working directory is read to decide and never kept or shown (trap 2.9)."""
    if not cwd:
        return ""
    if folder_state(cwd, stat=stat) == FOLDER_GONE:
        return "folder deleted"
    if _AGENT_WORKTREE.search(cwd):
        return "in an agent worktree"
    if _TRASHED.search(cwd):
        return "in a trashed folder"
    return ""


@dataclass
class _Row:
    info: ProcInfo
    usage: ProcUsage
    cpu_pct: float = 0.0
    rated: bool = False
    """``True`` once the process has two passes of CPU time behind it."""


_PRESSURE_WORDS = {PRESSURE_CRITICAL: "critical", PRESSURE_WARNING: "warning", PRESSURE_NORMAL: "normal"}
_PRESSURE_RANK = {"normal": 0, "warning": 1, "critical": 2}


class CapacityEngine:
    """One pass at a time, remembering between passes only what the windows need.

    Everything it keeps is bounded and pruned on the pass a process disappears (task: this
    panel had a memory leak, SPEC E2): CPU times and derived facts per live process, footprint
    rings per live process above :data:`RUNAWAY_FLOOR`, a short ring per live session, two
    time-bounded host rings, and a fixed set of latches. For leftovers (SPEC 12.2): the session
    each live process was seen under (pruned when it exits, capped at :data:`_LINEAGE_CAP`), the
    big trees of the last pass, the stops of live identities, the roots of the last pass, and
    the headroom readings of the last :data:`HEADROOM_WINDOW_SECONDS` (at most 512).

    *folder_stat* is how a leftover's folder is looked at (:func:`folder_state`); tests pass a
    fake so that no real folder is read.
    """

    def __init__(
        self,
        table: ProcTable,
        *,
        clock: Callable[[], float] = time.time,
        self_pid: int | None = None,
        folder_stat: Callable[[str], Any] = os.stat,
        sleep: Callable[[float], None] = time.sleep,
        foreign: "ForeignScan | None" = None,
        system_big: "SystemBigScan | None" = None,
        launchd_jobs: "Callable[[], frozenset[int] | None] | None" = None,
        sysctl_int: "Callable[[str], int | None] | None" = None,
        sysctl_str: "Callable[[str], str | None] | None" = None,
        responsible: "Callable[[int], int | None] | None" = None,
    ) -> None:
        self._table = table
        # Which process macOS holds responsible for its VM service: the one way to tell whose
        # VM it is (X9 of the wave 7 fix round). Beside the real table the real reader; over a
        # fixture or a replay none unless a test gives one, and then that VM's product is not
        # known, never guessed.
        if responsible is None and reads_live_processes(table):
            responsible = responsible_pid
        self._responsible = responsible
        self._vm_owners: dict[tuple[int, int], str] = {}
        # The kinds of core (SPEC-CAPACITY 19.5) through the readers the live table already has
        # for sysctl; a fixture or a replay reads none unless a test gives them, so a figure
        # from test data never comes from this Mac.
        if reads_live_processes(table):
            if sysctl_int is None:
                sysctl_int = getattr(table, "_sysctl_int", None)
            if sysctl_str is None:
                sysctl_str = getattr(table, "_sysctl_str", None)
        self._sysctl_int = sysctl_int
        self._sysctl_str = sysctl_str
        self._core_kinds_read: tuple[tuple[str, int], ...] | None = None
        self._foreign = foreign
        self._system_big = system_big
        # launchd's list of its jobs' pids (SPEC 17.5): asked at most once per pass or per
        # judge, and only for a launchd-parented candidate whose origin is still unknown.
        # Beside the real process table the real reader is the engine's own default, so the
        # check cannot be left out by a caller: the command line's stop built its engine
        # without one, and a process the list refused could still be stopped by its token
        # (the wave-5 review). ``None`` stays what it was only over a fixture or a replay,
        # where launchd is never asked unless a reader is given.
        if launchd_jobs is None and reads_live_processes(table):
            launchd_jobs = launchd_job_pids
        self._launchd_jobs = launchd_jobs
        self._launchd_answer: frozenset[int] | None = None
        self._launchd_asked = False
        self._clock = clock
        self._self_pid = os.getpid() if self_pid is None else int(self_pid)
        self._folder_stat = folder_stat
        self._sleep = sleep
        self._lineage: dict[tuple[int, int], _Lineage] = {}
        self._roots: frozenset[tuple[int, int]] = frozenset()
        self._big: set[tuple[int, int]] = set()
        self._readings: deque[tuple[float, int]] = deque(maxlen=512)
        self._pressures: deque[tuple[float, str]] = deque(maxlen=512)
        self._prev_cpu: dict[tuple[int, int], int] = {}
        self._prev_at: float | None = None
        self._prev_ticks: tuple[int, int] | None = None
        self._facts: dict[tuple[int, int], _Facts] = {}
        self._tracks: dict[tuple[int, int], _Track] = {}
        self._session_rings: dict[tuple[int, int], deque[tuple[float, int]]] = {}
        self._swap_ring: deque[tuple[float, int]] = deque(maxlen=256)
        self._tick_ring: deque[tuple[float, int, int]] = deque(maxlen=256)
        self._latches = {name: _Latch() for name in STATE_PRECEDENCE}
        # Critical has two causes with one state: kernel pressure (the latch above) and the
        # compressor's store at :data:`WALL_AT` of its limit (this one, SPEC-CAPACITY 15.7).
        self._wall_critical = _Latch()
        self._warn_low = _Since()
        self._normal = _Since()
        self._passes = 0
        self._over_cap_passes = 0
        self._over_cap = False
        self._stopped: dict[tuple[int, int], float] = {}

    # -- one pass ----------------------------------------------------------------

    def sample(
        self,
        sessions: Sequence[Any] = (),
        settings: Mapping[str, Any] | None = None,
    ) -> CapacitySnapshot:
        """Read the table once and say what it shows.

        ``sessions`` are the fleet's rows (anything with ``pid``, ``name``, ``status`` and
        ``cwd``); the engine does not look for sessions a second time, but it does add a
        Claude Code root the fleet did not list, so memory is never silently missing.
        """
        cfg = dict(settings or {})
        now = float(self._clock())
        self._launchd_asked = False  # launchd's list is this pass's, asked at most once in it
        host = self._table.host()
        uid = os.getuid()
        rows: dict[int, _Row] = {}
        # Every process that could be read, anyone's: what "still alive" is judged on, so a
        # process whose usage could not be read this pass is not taken for one that ended.
        infos: dict[int, ProcInfo] = {}
        for pid in self._table.pids():
            info = self._table.info(pid)
            if info is None:
                continue
            infos[pid] = info
            if info.uid != uid or info.ruid != uid:
                continue
            usage = self._table.usage(pid)
            if usage is None:
                continue
            rows[pid] = _Row(info, usage)
        if host is None or not rows:
            return CapacitySnapshot(sampled_at=now, ok=False, notes=("the process table could not be read",))
        cold = self._passes == 0
        self._passes += 1

        self._rate_cpu(rows, now)
        facts = self._refresh_facts(rows)

        # Session roots: the fleet's rows, then any outer Claude Code process it did not list.
        # A claude under another claude (a helper, a `claude -p` child) is the outer one's.
        fleet_by_pid = {int(getattr(s, "pid", 0) or 0): s for s in sessions}
        roots: list[int] = [pid for pid in fleet_by_pid if pid in rows]
        for pid in sorted(p for p, f in facts.items() if f.claude):
            parent, hops, inner = rows[pid].info.ppid, 0, False
            while parent > 1 and hops < 64:
                if (parent in facts and facts[parent].claude) or parent in fleet_by_pid:
                    inner = True
                    break
                parent = rows[parent].info.ppid if parent in rows else 0
                hops += 1
            if not inner and pid not in fleet_by_pid:
                roots.append(pid)

        group_of, top_of = self._attribute(rows, facts, roots)

        names: dict[str, str] = {}
        # What a leftover's evidence calls its session: the fleet's name, else the folder's own
        # name, else nothing (``its session ended``). Never a path (trap 2.9).
        session_names: dict[int, str] = {}
        for root in roots:
            fleet_row = fleet_by_pid.get(root)
            fleet_name = str(getattr(fleet_row, "name", "") or "")
            root_cwd = None if fleet_name else self._table.cwd(root)
            names[f"s:{root}"] = fleet_name or place_for(root_cwd)
            session_names[root] = fleet_name or (place_for(root_cwd) if root_cwd else "")

        def owner_name(pid: int) -> str:
            group = group_of.get(pid, "")
            if group.startswith("s:"):
                return names.get(group, "")
            if group == PANEL_KEY:
                return "this panel"
            if group.startswith("app:"):
                return group[4:]
            if group:
                return TOOL_META[group][0]
            return ""

        def line(pid: int, owner: str = "") -> ProcLine:
            row = rows[pid]
            return ProcLine(
                pid=pid,
                start_us=row.info.start_us,
                label=facts[pid].label,
                footprint=row.usage.footprint,
                cpu_pct=round(row.cpu_pct, 1),
                owner=owner,
            )

        members: dict[str, list[int]] = {}
        for pid in rows:
            group = group_of.get(pid, "")
            if group:
                members.setdefault(group, []).append(pid)

        # Children by parent, built once from the table this pass read: a session's direct
        # children below and the leftovers' trees further down both use it (SPEC-CAPACITY 19.1:
        # no second walk of the process table).
        kids = _kids_of(infos, uid)
        # Children by parent of every process read, anyone's: a session's direct child is
        # summed over its whole subtree, and a member this user cannot read makes that figure
        # unknown rather than leaving it out (X11 of the wave 7 fix round).
        everyone: dict[int, list[int]] = {}
        for pid, info in infos.items():
            if info.ppid != pid:
                everyone.setdefault(info.ppid, []).append(pid)

        # Sessions, with a growth rate once there are enough samples.
        loads: list[SessionLoad] = []
        live_sessions: set[tuple[int, int]] = set()
        for root in roots:
            pids = members.get(f"s:{root}", [])
            if not pids:
                continue
            name = names[f"s:{root}"]
            footprint = sum(rows[pid].usage.footprint for pid in pids)
            ident = (root, rows[root].info.start_us)
            live_sessions.add(ident)
            ring = self._session_rings.get(ident)
            if ring is None:
                ring = self._session_rings[ident] = deque(maxlen=64)
            ring.append((now, footprint))
            children = sorted((pid for pid in pids if pid != root), key=lambda p: -rows[p].usage.footprint)[:3]
            fleet_row = fleet_by_pid.get(root)
            loads.append(
                SessionLoad(
                    pid=root,
                    start_us=ident[1],
                    name=name,
                    status=str(getattr(fleet_row, "status", "") or ""),
                    headless=facts[root].headless,
                    footprint=footprint,
                    resident=sum(rows[pid].usage.resident for pid in pids),
                    cpu_pct=round(sum(rows[pid].cpu_pct for pid in pids), 1),
                    procs=len(pids),
                    children=tuple(line(pid, name) for pid in children),
                    growth_mb_min=self._ring_rate(ring, now),
                    kids=self._direct_kids(root, rows, infos, facts, kids, everyone),
                )
            )
        self._session_rings = {k: v for k, v in self._session_rings.items() if k in live_sessions}
        loads.sort(key=lambda s: -s.footprint)

        # Tools and other heavy apps, by whole tree.
        tools: list[ToolGroup] = []
        others: list[ToolGroup] = []
        for group, pids in members.items():
            if group.startswith("s:") or group == PANEL_KEY:
                continue  # a seat is listed with the sessions; the panel is never a row (E2)
            footprint = sum(rows[p].usage.footprint for p in pids)
            if group.startswith("app:"):
                label, kind = group[4:], KIND_APP
            else:
                label, kind = TOOL_META[group]
            top = max(pids, key=lambda p: rows[p].usage.footprint)
            tool = ToolGroup(
                key=group,
                label=label,
                kind=kind,
                procs=len(pids),
                footprint=footprint,
                resident=sum(rows[p].usage.resident for p in pids),
                cpu_pct=round(sum(rows[p].cpu_pct for p in pids), 1),
                top=line(top, label),
                products=self._vm_products(pids, rows, facts) if group == "container_vm" else (),
            )
            if kind == KIND_APP:
                if footprint >= OTHER_APP_FLOOR:
                    others.append(tool)
            else:
                tools.append(tool)
        notes: list[str] = []
        if self._foreign is not None:
            # Other users' heavy processes ride with the apps for display only; they are
            # read after every footprint figure below has its inputs, and none adds them.
            foreign_rows, foreign_note = self._foreign.read(now)
            others.extend(foreign_rows)
            if foreign_note:
                notes.append(foreign_note)
        system_big: tuple[SystemProc, ...] = ()
        if self._system_big is not None:
            # Read from the last ``top`` call, which runs on its own thread at most every
            # 300 s: this pass never waits for it. The user's own processes that this pass
            # read are left out, so a process is never listed twice.
            system_big, big_note = self._system_big.read(now, frozenset(rows))
            if big_note:
                notes.append(big_note)
        tools.sort(key=lambda g: -g.footprint)
        others.sort(key=lambda g: -g.footprint)

        busiest = sorted(rows, key=lambda p: -rows[p].cpu_pct)[:5]
        top_cpu = tuple(line(pid, owner_name(pid)) for pid in busiest if rows[pid].cpu_pct >= 1.0)

        def runaway_owner(pid: int) -> str:
            name = owner_name(pid)
            if name:
                return name
            top = top_of.get(pid, pid)
            return "detached" if rows[top].info.ppid == 1 else "unattributed"

        runaways = self._track_runaways(rows, facts, group_of, runaway_owner, now)

        # The headroom figure (SPEC 3.2).
        seats = [s.footprint for s in loads if not s.headless]
        per_session = int(statistics.median(seats)) if seats else DEFAULT_PER_SESSION
        available = host.free + host.purgeable + host.file_backed
        reserve = int(cfg.get("capacity_reserve_gb", 4)) * GIB
        headroom = max(0, int((available - reserve) // max(per_session, 1)))
        notify_left = int(cfg.get("capacity_notify_left", 2))
        pressure = _PRESSURE_WORDS.get(host.pressure, "unknown")
        cpu_busy = self._rate_host_cpu(host)
        growth, idle5, idle_pass = self._host_rings(host, now)
        wall_used, wall_limit = host.wall_used, host.wall_limit
        if wall_used is None or wall_limit is None or wall_limit <= 0:
            wall_used = wall_limit = None  # all or nothing: the panel claims nothing (15.7)
        machine = Machine(
            ram_total=host.ram_total,
            wanted=sum(row.usage.footprint for row in rows.values()),
            available=available,
            swap_used=host.swap_used,
            swap_total=host.swap_total,
            swap_growth_10min=growth,
            compressor_occupied=host.compressor_occupied,
            compressor_stored=host.compressor_stored,
            pressure=pressure,
            cpu_busy_pct=cpu_busy,
            load1=host.load1,
            load5=host.load5,
            ncpu=host.ncpu,
            thermal=host.thermal,
            disk_free=host.disk_free,
            disk_total=host.disk_total,
            wall_used=wall_used,
            wall_limit=wall_limit,
            load15=_load15(host),
            core_kinds=self._core_kinds(),
        )
        share = wall_share(machine)
        states = self._step_states(now, cold, headroom, notify_left, pressure, host, growth, idle5, idle_pass, share)
        state = states[0] if states else STATE_CALM
        # The figure shown (SPEC 12.7) is the lowest reading of the last 180 s, this one included;
        # the states above stepped on this pass's own reading, and the sentence uses the figure shown.
        shown = self._remember_reading(now, headroom)
        pressure_recent = self._remember_pressure(now, machine.pressure)
        reason = _reason(state, machine, shown, per_session, idle5, wall_critical=self._wall_critical.on)

        # Leftovers (SPEC 4.5, 12.2, 12.3). Lineage first: who was in which session's tree.
        alive = {pid: info.start_us for pid, info in infos.items()}
        self._roots = frozenset((root, rows[root].info.start_us) for root in roots)
        self._remember_lineage(rows, infos, roots, session_names, alive, now)
        self._stopped = {ident: at for ident, at in self._stopped.items() if alive.get(ident[0]) == ident[1]}
        big_now: set[tuple[int, int]] = set()
        leftovers: list[Leftover] = []
        for pid, row in rows.items():
            fact = facts[pid]
            if row.info.ppid != 1 or not fact.dev:
                continue  # the never row refuses it (has_parent, not_dev_tool): no reads spent on it
            if self._refusal(pid, row.info, infos, fact, self._roots, uid):
                continue
            ident = (pid, row.info.start_us)
            members = _tree(pid, infos, kids)
            # A member whose usage could not be read this pass has no row and so no fact here:
            # it is read now, or a session under the tree would go unseen for that pass.
            if self._in_use_below(
                members, infos, lambda member: facts.get(member) or self._fact_for(member, infos[member]), self._roots
            ):
                continue  # a live session, a terminal or a shared daemon under it: not a leftover
            footprint = sum(rows[member].usage.footprint for member, _start in members if member in rows)
            klass, evidence, session, heavy = self._classify(ident, row.info, fact, footprint, now, alive, big_now)
            stopped_at = self._stopped.get(ident)
            if stopped_at is None:
                stop_state = STOP_STATE_NONE
            elif now - stopped_at >= STOP_GRACE_SECONDS:
                stop_state = STOP_STATE_STILL_RUNNING
            else:
                stop_state = STOP_STATE_STOPPING
            leftovers.append(
                Leftover(
                    pid=pid,
                    start_us=row.info.start_us,
                    label=fact.label,
                    klass=klass,
                    evidence=evidence,
                    footprint=footprint,
                    procs=len(members),
                    age_seconds=max(0.0, now - row.info.start_us / 1e6),
                    session=session,
                    stop_state=stop_state,
                    heavy=heavy,
                )
            )
        self._big = big_now
        leftovers.sort(key=leftover_sort_key)

        # The self check (SPEC 4.9): three passes over the cap to trip, one under to clear.
        own = rows.get(self._self_pid)
        self_footprint = own.usage.footprint if own is not None else 0
        if own is not None:
            cap = int(cfg.get("capacity_self_cap_mb", 1024)) * MIB
            if self_footprint > cap:
                self._over_cap_passes += 1
                if self._over_cap_passes >= 3:
                    self._over_cap = True
            else:
                self._over_cap_passes = 0
                self._over_cap = False

        return CapacitySnapshot(
            sampled_at=now,
            ok=True,
            machine=machine,
            headroom=shown,
            per_session=per_session,
            state=state,
            states=states,
            reason=reason,
            sessions=tuple(loads),
            tools=tuple(tools),
            other_apps=tuple(others),
            top_cpu=top_cpu,
            runaways=tuple(runaways),
            self_footprint=self_footprint,
            self_over_cap=self._over_cap,
            notes=tuple(notes),
            leftovers=tuple(leftovers),
            headroom_now=headroom,
            pressure_recent=pressure_recent,
            system_big=system_big,
            dev_counts=_dev_counts(rows, facts),
        )

    def _direct_kids(
        self,
        root: int,
        rows: Mapping[int, _Row],
        infos: Mapping[int, ProcInfo],
        facts: Mapping[int, _Facts],
        kids: Mapping[int, list[int]],
        everyone: Mapping[int, list[int]] | None = None,
    ) -> tuple[tuple[str, int | None, float | None, bool], ...]:
        """Every direct child of one session root (SPEC-CAPACITY 19.1), oldest first, from the
        children maps this pass built, never a second walk of the table. A child whose usage
        was not read is still listed, by a label read once for it, with its footprint ``None``:
        an unread figure is not zero.

        A child's footprint is its whole subtree's (*everyone*: every process read, anyone's),
        and it is known only when every member that still exists was read (X11 of the wave 7
        fix round): a member whose usage was not read while it still runs (another user's, or
        one the read refused) makes it ``None``, and so does a subtree larger than
        :data:`TREE_MAX`, whose sum so far is not the tree's. A member that ended between the
        list and its read (its info gone, or another start on its pid) is simply not counted."""
        tree_kids = kids if everyone is None else everyone
        root_start = rows[root].info.start_us
        out: list[tuple[str, int | None, float | None, bool]] = []
        for child in sorted(kids.get(root, ()), key=lambda pid: (infos[pid].start_us, pid)):
            info = infos[child]
            fact = facts.get(child) or self._fact_for(child, info)
            subtree = _tree(child, infos, tree_kids, limit=TREE_MAX + 1)
            footprint: int | None = 0 if len(subtree) <= TREE_MAX else None
            for member, start in subtree if footprint is not None else ():
                if member in rows:
                    footprint += rows[member].usage.footprint  # type: ignore[operator]
                    continue
                again = self._table.info(member)
                if again is not None and again.start_us == start:
                    footprint = None  # it still runs and was not read: the figure is unknown
                    break
            started_after = (
                round((info.start_us - root_start) / 1e6, 1) if info.start_us > 0 and root_start > 0 else None
            )
            out.append((fact.label, footprint, started_after, info.has_tty))
        return tuple(out)

    def _vm_products(
        self, pids: Sequence[int], rows: Mapping[int, _Row], facts: Mapping[int, _Facts]
    ) -> tuple[str, ...]:
        """The container products the container VM group's members belong to
        (:attr:`ToolGroup.products`): each member takes the product of the outermost process
        above it, inside the group, whose path names one; macOS's VM service takes that of the
        process responsible for it, read once per identity. ``""`` for a member with none."""
        group = set(pids)
        owners: dict[tuple[int, int], str] = {}
        found: set[str] = set()
        for pid in pids:
            label = ""
            current, hops = pid, 0
            while current in group and hops < 64:
                fact = facts[current]
                own = vm_product(fact.path)
                if not own and VM_SERVICE in fact.path:
                    ident = (current, rows[current].info.start_us)
                    own = owners.get(ident) or self._vm_owners.get(ident) or self._vm_owner(current)
                    if own:
                        owners[ident] = own
                if own:
                    label = own  # the outermost one wins: Lima's qemu is Colima's VM
                parent = rows[current].info.ppid
                if parent == current:
                    break
                current, hops = parent, hops + 1
            found.add(label)
        self._vm_owners = owners
        return tuple(sorted(found))

    def _vm_owner(self, pid: int) -> str:
        """The product of the process macOS holds responsible for VM service *pid*, or ``""``
        when it could not be read or names no container product (another app's VM)."""
        if self._responsible is None:
            return ""
        try:
            owner = self._responsible(pid)
        except Exception:  # noqa: BLE001 - an unread owner is an unknown product
            return ""
        if type(owner) is not int or owner <= 1 or owner == pid:
            return ""
        return vm_product(self._table.path(owner))

    def _core_kinds(self) -> tuple[tuple[str, int], ...]:
        """The Mac's kinds of core, read once (the hardware does not change); see
        :attr:`Machine.core_kinds`. Any level not read whole empties the field: a half would be
        drawn as if it were the whole Mac."""
        if self._core_kinds_read is None:
            self._core_kinds_read = _read_core_kinds(self._sysctl_int, self._sysctl_str)
        return self._core_kinds_read

    # -- leftovers, and the re-read before an action (SPEC 4.5, 4.10) ----------------

    def judge(self, pid: int, start_us: int) -> Verdict:
        """Read one identity again, now, and say whether it may be stopped and why.

        Every action calls this after the person has answered and before any signal (trap
        2.2): the table is read fresh, never taken from the pass that drew the row. What only
        memory can tell (who was in which session's tree, the latch of a big tree, which roots
        the last pass took from the fleet) comes from the engine; it is read, never changed
        here. With no pass behind it (the CLI) nothing is proven, and an outer Claude Code
        process is still recognised as a session's root."""
        pid, start_us = int(pid), int(start_us)
        self._launchd_asked = False  # the fresh check reads launchd's list again, once
        infos: dict[int, ProcInfo] = {}
        for other in self._table.pids():
            info = self._table.info(other)
            if info is not None:
                infos[other] = info
        info = infos.get(pid)
        if info is None:
            return Verdict(pid, start_us, refusal=REFUSAL_GONE)
        if info.start_us != start_us:
            return Verdict(pid, start_us, refusal=REFUSAL_CHANGED)
        uid = os.getuid()
        fact = self._fact_for(pid, info)
        code = self._refusal(pid, info, infos, fact, self._roots, uid)
        if code:
            return Verdict(pid, start_us, refusal=code, label=fact.label)
        members = _tree(pid, infos, _kids_of(infos, uid))
        if self._in_use_below(members, infos, lambda member: self._fact_for(member, infos[member]), self._roots):
            return Verdict(pid, start_us, refusal=REFUSAL_IN_USE_BELOW, label=fact.label)
        footprint = 0
        for member, _start in members:
            usage = self._table.usage(member)
            footprint += usage.footprint if usage is not None else 0
        alive = {other: other_info.start_us for other, other_info in infos.items()}
        now = float(self._clock())
        klass, evidence, _session, _heavy = self._classify((pid, start_us), info, fact, footprint, now, alive, None)
        return Verdict(
            pid,
            start_us,
            stoppable=True,
            klass=klass,
            label=fact.label,
            evidence=evidence,
            members=tuple(members),
            footprint=footprint,
        )

    def identity(self, pid: int) -> int | None:
        """The start time, in microseconds, of the process that holds *pid* now; ``None``
        when there is none. What a force stop compares for each member before it signals."""
        info = self._table.info(int(pid))
        return None if info is None else info.start_us

    def note_stop(self, pid: int, start_us: int) -> None:
        """Remember that this identity was sent a Stop, so that a pass
        :data:`STOP_GRACE_SECONDS` later can say it is still running. Pruned on the first pass
        that no longer finds the identity."""
        self._stopped[(int(pid), int(start_us))] = float(self._clock())

    def _fact_for(self, pid: int, info: ProcInfo) -> _Facts:
        """The facts of the last pass for this identity when its image is unchanged, else a
        fresh read. A fresh one is not stored: only a pass adds to the engine's memory."""
        path = self._table.path(pid) or ""
        fact = self._facts.get((pid, info.start_us))
        if fact is not None and fact.path == path:
            return fact
        return _Facts(self._table.argv(pid) or (), path)

    def _read_origin(self, pid: int, fact: _Facts, *, again: bool = False) -> str:
        """``XPC_SERVICE_NAME``, the one environment value Capacity reads (trap 2.9), read once
        per identity: a process's environment is the one it was born with, so a job label or an
        interactive answer cannot change. Callers ask only for a launchd-parented process.

        No answer is not the same as "no label": the read itself can fail for a moment, and a
        launchd job cached as *unknown* would from then on be offered as a leftover. So where
        the never row is deciding (*again*), no answer is read twice more,
        :data:`ORIGIN_RETRY_SECONDS` apart, and all three reads are finished before this call
        answers: no list, no signal and no notification ever rests on one failed read (a
        retry left for a later pass did, since a command judges and signals in the same
        instant). A job label or an interactive answer is final and is never read again.
        Attribution, which asks about every launchd-parented tree's top, reads once."""
        if not fact.job_read:
            self._origin_read(pid, fact)
        while again and fact.origin == ORIGIN_UNKNOWN and fact.origin_reads < ORIGIN_READS:
            self._sleep(ORIGIN_RETRY_SECONDS)
            self._origin_read(pid, fact)
        return fact.origin

    def _origin_read(self, pid: int, fact: _Facts) -> None:
        value = self._table.env_value(pid, "XPC_SERVICE_NAME")
        fact.job = _job_label(value)
        fact.origin = _origin(value)
        fact.job_read = True
        fact.origin_reads += 1

    @staticmethod
    def _agent_work(fact: "_Facts") -> str:
        """``"cli"`` for a Codex or Gemini command-line session (the binary, or a runtime running
        its script, outside an app bundle), ``"engine"`` for the codex or gemini binary inside an
        app bundle, ``""`` otherwise. The leftover rules follow app Quit's (SPEC 16.5): a CLI is a
        session wherever it sits; an app's engine only while it runs a process of its own. Found
        by Codex on 5 Dec 2026 and confirmed by a fixture run of this engine: a detached Codex run
        got a Stop pill whose Force stop would have ended live Codex work."""
        if fact.root_key not in ("chatgpt_codex", "gemini_cli"):
            return ""
        path = fact.path or ""
        if ".app/" in path:
            return "engine" if os.path.basename(path) in ("codex", "gemini") else ""
        return "cli"

    def _refusal(
        self,
        pid: int,
        info: ProcInfo,
        infos: Mapping[int, ProcInfo],
        fact: _Facts,
        roots: frozenset[tuple[int, int]],
        uid: int,
    ) -> str:
        """The never row (SPEC 12.3) after ``gone`` and ``changed``, which the caller has
        settled by reading *info* for the identity: the first code that holds, in the order of
        :data:`REFUSALS`, or ``""``. It wins over every class."""
        start_us = info.start_us
        if info.uid != uid or info.ruid != uid:
            return REFUSAL_NOT_MINE
        if pid <= 1:
            return REFUSAL_PID1
        if self._is_panel(pid, infos):
            return REFUSAL_PANEL
        if (pid, start_us) in roots or (fact.claude and not self._claude_above(pid, infos, roots)):
            return REFUSAL_SESSION_ROOT
        work = self._agent_work(fact)
        if work == "cli" or (work == "engine" and any(i.ppid == pid for i in infos.values())):
            return REFUSAL_SESSION_ROOT
        if info.ppid == 1 and self._read_origin(pid, fact, again=True) == ORIGIN_JOB:
            return REFUSAL_LAUNCHD_JOB
        if info.has_tty:
            return REFUSAL_TERMINAL
        if fact.shared:
            return REFUSAL_SHARED_DAEMON
        if _is_app_main(fact.path):
            return REFUSAL_APP_MAIN
        if info.ppid != 1:
            return REFUSAL_HAS_PARENT
        if not fact.dev:
            return REFUSAL_NOT_DEV_TOOL
        if fact.origin == ORIGIN_UNKNOWN and self._launchd_jobs is not None:
            # Three reads gave no answer (``_read_origin`` above): launchd itself is asked.
            jobs = self._launchd_list()
            if jobs is None:
                return REFUSAL_ORIGIN_UNREAD  # unknown is never offered
            if pid in jobs:
                return REFUSAL_LAUNCHD_JOB
        return ""

    def _launchd_list(self) -> frozenset[int] | None:
        """launchd's pids of its jobs, asked at most once per pass (and once per judge): the
        first candidate that needs it asks, the others read the same answer. ``None`` when it
        could not be read, or the reader broke. Pids only."""
        if not self._launchd_asked:
            self._launchd_asked = True
            try:
                answer = self._launchd_jobs() if self._launchd_jobs is not None else None
            except Exception:  # noqa: BLE001 - a broken reader is an unread list, never a crash
                answer = None
            if isinstance(answer, frozenset) and all(type(p) is int for p in answer):
                self._launchd_answer = answer
            else:
                self._launchd_answer = None
        return self._launchd_answer

    @staticmethod
    def _in_use_below(
        members: Sequence[tuple[int, int]],
        infos: Mapping[int, ProcInfo],
        fact_of: Callable[[int], "_Facts | None"],
        roots: frozenset[tuple[int, int]],
    ) -> bool:
        """Whether anything under a leftover's root is still in use (SPEC 12.3, the last row).

        A force stop ends the whole tree, so the never row has to hold for the tree and not
        only for its top: a detached runner with ``claude -p`` workers under it passed every
        check on the root, was big by the size of those workers, and its Force stop would have
        ended live sessions. A member counts as in use when it is a session's root (one the
        fleet named, or any Claude Code process: under a root that is not one, it is a session
        or a session's helper), when it holds a controlling terminal, or when it is a shared
        daemon. An app's own executable does NOT count: a test runner's headless browsers are
        exactly what a leftover tree is made of (E9). *members* lists the root first; the
        root itself has been through the never row already."""
        tree = {pid for pid, _start in members}
        for member, start_us in members[1:]:
            info = infos.get(member)
            if info is None:
                continue
            if (member, start_us) in roots or info.has_tty:
                return True
            fact = fact_of(member)
            if fact is not None and (fact.claude or fact.shared):
                return True
            # Live Codex or Gemini work (SPEC 16.5): a CLI session, or an app's engine running a
            # process of its own (one of the tree's members has it as its parent).
            work = CapacityEngine._agent_work(fact) if fact is not None else ""
            if work == "cli" or (work == "engine" and any(
                    (other := infos.get(pid)) is not None and other.ppid == member for pid in tree if pid != member)):
                return True
        return False

    def _is_panel(self, pid: int, infos: Mapping[int, ProcInfo]) -> bool:
        """This panel, an ancestor of it or a descendant of it. A panel pid of 1 or below (a CLI
        with none running passes 0) names no panel: :func:`_ancestors` never lists launchd or
        pid 0, so everything descending from launchd is not taken for the panel's."""
        me = self._self_pid
        return pid == me or pid in _ancestors(me, infos) or me in _ancestors(pid, infos)

    def _claude_above(self, pid: int, infos: Mapping[int, ProcInfo], roots: frozenset[tuple[int, int]]) -> bool:
        """Whether a Claude Code process or a session root sits above *pid*: a claude under
        another claude is the outer one's helper, not a session of its own."""
        for above in _ancestors(pid, infos):
            above_info = infos[above]
            if (above, above_info.start_us) in roots or self._fact_for(above, above_info).claude:
                return True
        return False

    def _classify(
        self,
        ident: tuple[int, int],
        info: ProcInfo,
        fact: _Facts,
        footprint: int,
        now: float,
        alive: Mapping[int, int],
        big_now: set[tuple[int, int]] | None,
    ) -> tuple[str, str, str, bool]:
        """``(class, evidence, session, heavy)`` for a process that passed the never row (SPEC
        12.2): the first class that fits, in the order of :data:`LEFTOVER_CLASSES`. *heavy* is
        the 1 GB line with its hold, for every class: *big_now*, when given, collects the trees
        that are heavy this pass (the latch); ``judge`` passes none."""
        age = max(0.0, now - info.start_us / 1e6)
        heavy = footprint >= BIG_LEFTOVER_FLOOR or (
            ident in self._big and footprint >= BIG_LEFTOVER_FLOOR * BIG_LEFTOVER_HOLD
        )
        if heavy and big_now is not None:
            big_now.add(ident)
        entry = self._lineage.get(ident)
        detached = False
        if entry is not None:
            ended_at, detached = entry.ended_at, entry.detached
            if ended_at is None and not detached:
                # No pass has looked since it left the tree (only ``judge`` gets here).
                if alive.get(entry.root[0]) == entry.root[1]:
                    detached = True
                else:
                    ended_at = now
            if ended_at is not None:  # an entry is ended or detached, never both
                at = time.strftime("%H:%M", time.localtime(ended_at))
                if entry.name:
                    return LEFTOVER_PROVEN, f"left by {entry.name}, which ended {at}", entry.name, heavy
                return LEFTOVER_PROVEN, f"its session ended {at}", "", heavy
        origin = fact.origin
        big = heavy and origin in (ORIGIN_INTERACTIVE, ORIGIN_UNKNOWN)
        if origin == ORIGIN_INTERACTIVE and age >= LIKELY_MIN_AGE_SECONDS:
            why = _folder_evidence(self._table.cwd(ident[0]), self._folder_stat)
            if why:
                return LEFTOVER_LIKELY, why, "", heavy
        session = ""
        if entry is not None and detached:
            session = entry.name
            evidence = f"detached from {entry.name}, {_age_words(age)}" if entry.name else f"detached, {_age_words(age)}"
        elif origin == ORIGIN_INTERACTIVE:
            evidence = f"detached, {_age_words(age)}"
        else:
            evidence = "origin unknown"
        return (LEFTOVER_BIG if big else LEFTOVER_LISTED), evidence, session, heavy

    def _remember_lineage(
        self,
        rows: Mapping[int, _Row],
        infos: Mapping[int, ProcInfo],
        roots: Sequence[int],
        session_names: Mapping[int, str],
        alive: Mapping[int, int],
        now: float,
    ) -> None:
        """For every process inside a session root's tree, that session's identity and name
        (SPEC 12.2). An entry lives exactly as long as its process: it is dropped on the first
        pass that no longer finds the identity, so pid churn cannot grow it. On each pass an
        entry whose root is gone is marked ended at this pass's time; one whose process became
        launchd-parented while the root was still alive is marked detached, for good."""
        root_set = set(roots)
        session_of: dict[int, int] = {}

        def find(pid: int) -> int:
            chain: list[int] = []
            found = 0
            current = pid
            while current in infos and len(chain) < 64:
                if current in session_of:
                    found = session_of[current]
                    break
                if current in root_set:
                    found = current
                    break
                chain.append(current)
                current = infos[current].ppid
            for member in chain:
                session_of[member] = found
            return found

        lineage = self._lineage
        for pid, row in rows.items():
            if pid in root_set:
                continue
            root = find(pid)
            if not root:
                continue
            ident = (pid, row.info.start_us)
            root_ident = (root, infos[root].start_us)
            entry = lineage.get(ident)
            if entry is None or entry.root != root_ident:
                if entry is None and len(lineage) >= _LINEAGE_CAP:
                    continue
                entry = lineage[ident] = _Lineage(root_ident)
            entry.name = session_names.get(root, "")
        kept: dict[tuple[int, int], _Lineage] = {}
        for ident, entry in lineage.items():
            if alive.get(ident[0]) != ident[1]:
                continue  # the process exited: forget it
            kept[ident] = entry
            if entry.ended_at is not None or entry.detached:
                continue
            if alive.get(entry.root[0]) != entry.root[1]:
                entry.ended_at = now
            elif infos[ident[0]].ppid == 1:
                entry.detached = True
        self._lineage = kept

    def _remember_reading(self, now: float, reading: int) -> int:
        """Add this pass's reading and return the lowest of the last
        :data:`HEADROOM_WINDOW_SECONDS`, by time: a reading exactly that old has left the
        window, so with a long interval the figure is the reading itself. A clock that steps
        back starts the window over. Bounded by count as well as by time."""
        ring = self._readings
        if ring and ring[-1][0] > now:
            ring.clear()
        ring.append((now, reading))
        while ring[0][0] <= now - HEADROOM_WINDOW_SECONDS:
            ring.popleft()
        return min(value for _at, value in ring)

    def _remember_pressure(self, now: float, level: str) -> str:
        """Add this pass's kernel pressure level and return the worst of the last
        :data:`HEADROOM_WINDOW_SECONDS`, by time, exactly as :meth:`_remember_reading` keeps
        the lowest headroom: a level that old has left the window. A level that could not be
        read is not kept, and with none in the window the answer is empty. Bounded by count
        as well as by time."""
        ring = self._pressures
        if ring and ring[-1][0] > now:
            ring.clear()
        if level in _PRESSURE_RANK:
            ring.append((now, level))
        while ring and ring[0][0] <= now - HEADROOM_WINDOW_SECONDS:
            ring.popleft()
        return max((kept for _at, kept in ring), key=_PRESSURE_RANK.__getitem__, default="")

    # -- what a process is ---------------------------------------------------------

    def _refresh_facts(self, rows: dict[int, _Row]) -> dict[int, _Facts]:
        """Facts for every live process, read once per identity and pruned to the live set.
        The path is re-read each pass (cheap) so an ``exec`` is noticed."""
        kept: dict[tuple[int, int], _Facts] = {}
        out: dict[int, _Facts] = {}
        for pid, row in rows.items():
            ident = (pid, row.info.start_us)
            path = self._table.path(pid) or ""
            fact = self._facts.get(ident)
            if fact is None or fact.path != path:
                fact = _Facts(self._table.argv(pid) or (), path)
            kept[ident] = fact
            out[pid] = fact
        self._facts = kept
        return out

    def _attribute(
        self, rows: dict[int, _Row], facts: dict[int, _Facts], roots: Sequence[int]
    ) -> tuple[dict[int, str], dict[int, int]]:
        """Each process's group, tree first (SPEC 4.3, trap 2.5, E8).

        In order: the nearest ancestor (or the process itself) that is a tool root — a
        session root, this panel, a ``codex`` or ``gemini`` process, an AI tool's main
        executable; then the job label of the tree's top, read only when that top is
        launchd-parented; then the nearest member whose path is an AI tool's; then the
        nearest app bundle. An ordinary app is never a root, so a browser a tool started
        stays the tool's. Returns ``(group by pid, top of its tree by pid)``.
        """
        strong: dict[int, str] = {pid: f.root_key for pid, f in facts.items() if f.root_key}
        for root in roots:
            strong[root] = f"s:{root}"
        if self._self_pid in rows:
            strong[self._self_pid] = PANEL_KEY

        def nearest(pid: int, pick: Callable[[int], Any], memo: dict[int, Any]) -> Any:
            chain: list[int] = []
            seen: set[int] = set()
            value = None
            current = pid
            while current in rows and current not in seen and len(chain) < 64:
                if current in memo:
                    value = memo[current]
                    break
                picked = pick(current)
                if picked is not None:
                    value = memo[current] = picked
                    break
                seen.add(current)
                chain.append(current)
                current = rows[current].info.ppid
            for member in chain:
                memo[member] = value
            return value

        strong_memo: dict[int, Any] = {}
        top_memo: dict[int, Any] = {}
        tool_memo: dict[int, Any] = {}
        app_memo: dict[int, Any] = {}
        group_of: dict[int, str] = {}
        top_of: dict[int, int] = {}
        for pid in rows:
            top = nearest(pid, lambda p: p if rows[p].info.ppid not in rows or rows[p].info.ppid == p else None, top_memo)
            top_of[pid] = pid if top is None else top
            group = nearest(pid, strong.get, strong_memo)
            if not group:
                group = self._label_group(top_of[pid], rows, facts)
            if not group:
                group = nearest(pid, lambda p: facts[p].tool_key or None, tool_memo)
            if not group:
                app = nearest(pid, lambda p: facts[p].app or None, app_memo)
                group = f"app:{app}" if app else ""
            if group:
                group_of[pid] = group
        return group_of, top_of

    def _label_group(self, top: int, rows: dict[int, _Row], facts: dict[int, _Facts]) -> str:
        """The group a launchd job label names. ``XPC_SERVICE_NAME`` is read only for a
        launchd-parented process, only that one key, once per identity (trap 2.9)."""
        if rows[top].info.ppid != 1:
            return ""
        fact = facts[top]
        self._read_origin(top, fact)
        for prefix, group in _JOB_LABELS:
            if fact.job.startswith(prefix):
                return group
        return ""

    # -- runaways (SPEC 4.6) ---------------------------------------------------------

    def _track_runaways(
        self,
        rows: dict[int, _Row],
        facts: dict[int, _Facts],
        group_of: Mapping[int, str],
        owner_of: Callable[[int], str],
        now: float,
    ) -> list[Runaway]:
        """Fast: grew 1 GB or more inside 60 s over at least three samples at 80 % CPU or more.
        Stuck: launchd parent, a dev tool, 2 GB or more, 80 % CPU or more for 2 minutes.
        Slow: 300 MB an hour or more for two consecutive hours above 1 GB. Raised once per
        ``(pid, start_us)`` and listed while the process lives above the floor.

        A fast climb alone is not listed yet: a build climbs the same way and ends. It is listed
        once the process has stayed above the floor for :data:`RUNAWAY_PERSIST_SECONDS` after the
        rule first fired; a climb that turns stuck or slow before that is listed as that, at once
        (those two rules carry their own holds). Once listed, an alarm keeps its name."""
        kept: dict[tuple[int, int], _Track] = {}
        out: list[Runaway] = []
        for pid, row in rows.items():
            footprint = row.usage.footprint
            if footprint <= RUNAWAY_FLOOR or group_of.get(pid) == PANEL_KEY:
                continue
            ident = (pid, row.info.start_us)
            track = self._tracks.get(ident) or _Track()
            kept[ident] = track
            cpu = row.cpu_pct if row.rated else None
            if track.fine and track.fine[-1][0] > now:  # the clock stepped back: start over
                track = kept[ident] = _Track()
            track.fine.append((now, footprint, cpu))
            while track.fine and track.fine[0][0] < now - 180:
                track.fine.popleft()
            if not track.coarse or now - track.coarse[-1][0] >= 300:
                track.coarse.append((now, footprint))
            _keep_anchor(track.coarse, now - 7200)

            window = [sample for sample in track.fine if sample[0] >= now - 60]
            rate = 0.0
            if len(window) >= 2 and window[-1][0] > window[0][0]:
                rate = (window[-1][1] - window[0][1]) / MIB / ((window[-1][0] - window[0][0]) / 60.0)
            fired = ""
            if len(window) >= 3:
                grew = window[-1][1] - min(sample[1] for sample in window[:-1])
                rated = [sample[2] for sample in window if sample[2] is not None]
                if grew >= GIB and len(rated) >= 2 and sum(rated) / len(rated) >= 80.0:
                    fired = RULE_FAST
            hot = row.info.ppid == 1 and facts[pid].dev and footprint >= 2 * GIB and cpu is not None and cpu >= 80.0
            if track.hot.held(now, hot, 120.0) and not fired:
                fired = RULE_STUCK
            slow_rate = None
            if footprint > GIB:
                hour = _anchor(track.coarse, now - 3600)
                two = _anchor(track.coarse, now - 7200)
                if hour is not None and two is not None and hour[0] > two[0]:
                    first = (hour[1] - two[1]) / MIB / ((hour[0] - two[0]) / 3600.0)
                    second = (footprint - hour[1]) / MIB / ((now - hour[0]) / 3600.0)
                    if first >= 300.0 and second >= 300.0:
                        slow_rate = second / 60.0
                        fired = fired or RULE_SLOW
            if fired and not track.rule:
                track.rule = fired
                track.since = now
            elif (
                fired in (RULE_STUCK, RULE_SLOW)
                and track.rule == RULE_FAST
                and now - track.since < RUNAWAY_PERSIST_SECONDS
            ):
                # A climb that has since proven itself another way is listed as that, at once.
                track.rule = fired
            if track.rule and (track.rule != RULE_FAST or now - track.since >= RUNAWAY_PERSIST_SECONDS):
                out.append(
                    Runaway(
                        pid=pid,
                        start_us=ident[1],
                        label=facts[pid].label,
                        owner=owner_of(pid),
                        rule=track.rule,
                        footprint=footprint,
                        growth_mb_min=round(slow_rate if track.rule == RULE_SLOW and slow_rate else rate, 1),
                        cpu_pct=round(row.cpu_pct, 1),
                    )
                )
        self._tracks = kept
        out.sort(key=lambda r: -r.footprint)
        return out

    @staticmethod
    def _ring_rate(ring: deque[tuple[float, int]], now: float) -> float | None:
        """MB a minute over the last five minutes; ``None`` until three samples span a minute."""
        window = [sample for sample in ring if now - 300 <= sample[0] <= now]
        if len(window) < 3 or window[-1][0] - window[0][0] < 60:
            return None
        return round((window[-1][1] - window[0][1]) / MIB / ((window[-1][0] - window[0][0]) / 60.0), 1)

    # -- the host and its states (SPEC 3.2) ---------------------------------------------

    def _host_rings(self, host: HostSample, now: float) -> tuple[int, float | None, float | None]:
        """``(swap growth in 10 min, idle share over 5 min, idle share since the last pass)``.

        Swap growth is the largest rise inside the last ten minutes (a rise and a fall back
        still count as growth). The 5-minute idle share is ``None`` until the ring reaches
        back five minutes: it is never guessed from a shorter span."""
        for ring in (self._swap_ring, self._tick_ring):
            if ring and ring[-1][0] > now:
                ring.clear()
        if self._tick_ring and host.cpu_total_ticks < self._tick_ring[-1][2]:
            self._tick_ring.clear()  # the counters wrapped
        self._swap_ring.append((now, host.swap_used))
        self._tick_ring.append((now, host.cpu_idle_ticks, host.cpu_total_ticks))
        _keep_anchor(self._swap_ring, now - 600)
        _keep_anchor(self._tick_ring, now - 300)

        growth, low = 0, None
        for at, used in self._swap_ring:
            if at < now - 600:
                continue
            low = used if low is None else min(low, used)
            growth = max(growth, used - low)

        def idle_since(sample: Any) -> float | None:
            if sample is None:
                return None
            span = host.cpu_total_ticks - sample[2]
            return None if span <= 0 else (host.cpu_idle_ticks - sample[1]) / span

        idle5 = idle_since(_anchor(self._tick_ring, now - 300))
        idle_pass = idle_since(self._tick_ring[-2]) if len(self._tick_ring) >= 2 else None
        return growth, idle5, idle_pass

    def _swap_flat_for_10min(self, now: float, growth: int) -> bool:
        reaches_back = bool(self._swap_ring) and self._swap_ring[0][0] <= now - 600
        return reaches_back and growth < SWAP_FLAT_TOLERANCE

    def _step_states(
        self,
        now: float,
        cold: bool,
        headroom: int,
        notify_left: int,
        pressure: str,
        host: HostSample,
        growth: int,
        idle5: float | None,
        idle_pass: float | None,
        share: float | None = None,
    ) -> tuple[str, ...]:
        """Every window of the SPEC 3.2 table. ``cold`` is the engine's first pass: with no
        history, a state one reading can show is reported as that reading says (the CLI's
        one-shot read and the contract rely on it); growth and idle shares need two.

        The wall (SPEC-CAPACITY 15.7) takes the windows the engine already uses for the same
        kind of reading: at :data:`WALL_AT` for 30 s it is critical and clears after two
        minutes below, as pressure does; from :data:`WALL_NEAR` for a minute it is the soft
        ``wall`` and clears after two minutes below, as heat and few left do. A share that
        moves around a line therefore raises once and clears once. A share that cannot be
        read raises nothing, and counts as below: the panel claims nothing it cannot read,
        and still waits the clear window, so one unread pass does not drop the state."""
        few = self._latches[STATE_FEW_LEFT].step(
            now, headroom <= notify_left, 60.0, headroom >= notify_left + 2, 120.0, cold
        )
        warn_low = self._warn_low.held(now, pressure == "warning" and headroom <= notify_left, 300.0, cold)
        normal = self._normal.held(now, pressure == "normal", 120.0)
        swapping = self._latches[STATE_SWAPPING].step(
            now, growth >= GIB or warn_low, 0.0, self._swap_flat_for_10min(now, growth) and normal, 0.0
        )
        critical = self._latches[STATE_CRITICAL].step(
            now, pressure == "critical", 30.0, pressure in ("normal", "warning"), 120.0, cold
        )
        at_wall = self._wall_critical.step(
            now, share is not None and share >= WALL_AT, 30.0, share is None or share < WALL_AT, 120.0, cold
        )
        near_wall = self._latches[STATE_WALL].step(
            now, share is not None and share >= WALL_NEAR, 60.0, share is None or share < WALL_NEAR, 120.0, cold
        )
        heat = self._latches[STATE_HEAT].step(
            now, host.thermal in HEAT_RAISE_LEVELS, 60.0, host.thermal in HEAT_CLEAR_LEVELS, 120.0, cold
        )
        saturated = host.load5 >= 1.5 * max(host.ncpu, 1) and idle5 is not None and idle5 < 0.10
        cpu = self._latches[STATE_CPU].step(
            now, saturated, 0.0, idle_pass is not None and idle_pass >= 0.25, 120.0
        )
        holding = {
            STATE_CRITICAL: critical or at_wall,
            STATE_SWAPPING: swapping,
            STATE_WALL: near_wall,
            STATE_HEAT: heat,
            STATE_CPU: cpu,
            STATE_FEW_LEFT: few,
        }
        return tuple(name for name in STATE_PRECEDENCE if holding[name])

    def _rate_cpu(self, rows: dict[int, _Row], now: float) -> None:
        elapsed = None if self._prev_at is None else now - self._prev_at
        current: dict[tuple[int, int], int] = {}
        for pid, row in rows.items():
            key = (pid, row.info.start_us)
            current[key] = row.usage.cpu_ns
            before = self._prev_cpu.get(key)
            if before is not None and elapsed and elapsed > 0:
                row.cpu_pct = max(0.0, (row.usage.cpu_ns - before) / 1e9 / elapsed * 100.0)
                row.rated = True
        self._prev_cpu, self._prev_at = current, now

    def _rate_host_cpu(self, host: HostSample) -> float | None:
        ticks = (host.cpu_idle_ticks, host.cpu_total_ticks)
        before, self._prev_ticks = self._prev_ticks, ticks
        if before is None or ticks[1] <= before[1]:
            return None
        return round(100.0 * (1.0 - (ticks[0] - before[0]) / (ticks[1] - before[1])), 1)


SWAP_FLAT_TOLERANCE = 256 * MIB
"""Swap that rose by less than this inside ten minutes counts as flat: swap moves by a few
megabytes as pages go in and out, and the "swapping" state must be able to clear."""


class ForeignScan:
    """Heavy processes of other users, which libproc cannot read (216 of 685 on the Mac
    this was built for, the window server among them; SPEC-CAPACITY 13.10).

    One call of *runner* a minute at most, bounded at 2 s, on whichever thread runs the
    engine (the worker; never the UI thread). Each process of another user whose resident
    size is 1 GB or more becomes a row among the other heavy apps, named by
    :func:`label_for` of the executable's own file name and marked ``resident`` in its
    label. Its size is carried where the renderers show one, and kind
    :data:`KIND_RESIDENT` says it is not a footprint: no figure computed from footprints
    (headroom, wanted memory, the per-session figure) ever adds it. A call that fails,
    runs over its bound or prints anything it cannot parse leaves no row and one note.

    *runner* is ``runner(argv, timeout) -> output`` and raises on failure."""

    def __init__(
        self,
        runner: Callable[[Sequence[str], float], str],
        *,
        uid: int | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runner = runner
        self._uid = os.getuid() if uid is None else int(uid)
        self._monotonic = monotonic
        self._at: float | None = None
        self._rows: tuple[ToolGroup, ...] = ()
        self._note = ""

    def read(self, now: float) -> tuple[tuple[ToolGroup, ...], str]:
        """``(rows, note)``: the last minute's answer, or a fresh call when it is older."""
        if self._at is not None and 0.0 <= now - self._at < FOREIGN_INTERVAL_SECONDS:
            return self._rows, self._note
        self._at = now
        started = self._monotonic()
        try:
            output = self._runner(PS_FOREIGN_ARGV, FOREIGN_TIMEOUT_SECONDS)
            rows = None if self._monotonic() - started > FOREIGN_TIMEOUT_SECONDS else self._parse(output)
        except Exception:
            rows = None
        if rows is None:
            self._rows, self._note = (), NOTE_FOREIGN_UNREAD
        else:
            self._rows, self._note = rows, ""
        return self._rows, self._note

    def _parse(self, output: Any) -> tuple[ToolGroup, ...] | None:
        """Rows from ``pid uid rss(KiB) comm`` lines, or ``None`` when any line is not one."""
        if not isinstance(output, str):
            return None
        rows: list[ToolGroup] = []
        lines = [line for line in output.splitlines() if line.strip()]
        if not lines:
            return None
        for line in lines:
            parts = line.split(None, 3)
            # ``nobody`` prints its uid as -2 (seen on this Mac, 4 December 2026).
            if len(parts) != 4 or not (parts[0].isdigit() and _SIGNED.match(parts[1]) and parts[2].isdigit()):
                return None
            pid, uid, rss_kib = (int(part) for part in parts[:3])
            if uid == self._uid:
                continue  # libproc reads the user's own processes: listed once, by footprint
            resident = rss_kib * 1024
            if resident < FOREIGN_FLOOR:
                continue
            name = os.path.basename(parts[3].strip().rstrip("/"))
            label = f"{label_for(None, name)} (resident)"
            rows.append(
                ToolGroup(
                    key=f"resident:{pid}",
                    label=label,
                    kind=KIND_RESIDENT,
                    procs=1,
                    footprint=resident,
                    resident=resident,
                )
            )
        rows.sort(key=lambda g: -g.resident)
        return tuple(rows)


SYSTEM_BIG_FLOOR = GIB
"""A process of root or another user is listed in ``system_big`` once ``top`` reads this much."""
SYSTEM_BIG_INTERVAL_SECONDS = 300.0
"""At most one ``top`` call in this long: one call cost 1.7 to 1.9 s of CPU on the Mac it was built for (SPEC-CAPACITY 15.10)."""
SYSTEM_BIG_TIMEOUT_SECONDS = 10.0
NOTE_SYSTEM_BIG_UNREAD = "the largest processes of other users could not be listed"
_TOP_SIZE = re.compile(r"^(\d+(?:\.\d+)?)([BKMGT]?)[+-]?$")
_TOP_UNITS = {"": 1, "B": 1, "K": 1024, "M": MIB, "G": GIB, "T": 1024 * GIB}


def parse_top_size(word: str) -> int | None:
    """Bytes from one of ``top``'s size words (``3789M``, ``0B``, ``12K+``, ``1.5G-``), or
    ``None`` for a word that is not one. ``top`` marks a figure that grew or shrank since
    its last sample with a trailing ``+`` or ``-``; the mark is not part of the size."""
    match = _TOP_SIZE.match(word.strip())
    if match is None:
        return None
    return int(float(match.group(1)) * _TOP_UNITS[match.group(2)])


def parse_top(output: Any) -> tuple[SystemProc, ...] | None:
    """Every row of ``top -stats pid,mem,cmprs,command`` output, the largest first, or ``None``
    when the output has no header line or any row below it is not one (a call that printed
    something else is a failed call, never an empty Mac). The command is the kernel's short
    name, at most 16 characters, and is shown only through :func:`label_for`."""
    if not isinstance(output, str):
        return None
    lines = output.splitlines()
    start = next((i for i, line in enumerate(lines) if line.split()[:4] == ["PID", "MEM", "CMPRS", "COMMAND"]), None)
    if start is None:
        return None
    rows: list[SystemProc] = []
    for line in lines[start + 1 :]:
        if not line.strip():
            continue
        parts = line.split(None, 3)
        if len(parts) != 4 or not parts[0].isdigit():
            return None
        footprint, compressed = parse_top_size(parts[1]), parse_top_size(parts[2])
        if footprint is None or compressed is None:
            return None
        name = label_for(None, os.path.basename(parts[3].strip().rstrip("/")))
        rows.append(SystemProc(name=name, footprint=footprint, compressed=compressed, pid=int(parts[0])))
    rows.sort(key=lambda r: -r.footprint)
    return tuple(rows)


class SystemBigScan:
    """The processes of root and other users holding 1 GB or more (SPEC-CAPACITY 15.7).

    One call of *runner* (``runner(argv, timeout) -> output``, raises on failure) at most
    every :data:`SYSTEM_BIG_INTERVAL_SECONDS`, bounded at :data:`SYSTEM_BIG_TIMEOUT_SECONDS`,
    started by *start* (a daemon thread by default) so that no pass waits for it and the UI
    thread never runs it. :meth:`read` answers at once with the last call's rows.

    A call that fails, runs over its bound or prints what :func:`parse_top` refuses leaves
    the last list in place for one more interval (a busy Mac can miss one call), and the
    second such call in a row empties it with a note: a list older than that would be a
    guess. *first_read* is the read on which the first call starts: the panel passes 2, so
    the panel's launch pass, which already reads every process, does not also start
    ``top``; the command line passes 1 and waits for the answer with :meth:`wait`."""

    def __init__(
        self,
        runner: Callable[[Sequence[str], float], str],
        *,
        monotonic: Callable[[], float] = time.monotonic,
        start: Callable[[Callable[[], None]], None] | None = None,
        first_read: int = 2,
    ) -> None:
        self._runner = runner
        self._monotonic = monotonic
        self._start = start if start is not None else _start_daemon
        self._first_read = int(first_read)
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._done.set()
        self._reads = 0
        self._at: float | None = None
        self._running = False
        self._rows: tuple[SystemProc, ...] = ()
        self._misses = 0

    def read(self, now: float, skip: frozenset[int] | set[int] = frozenset()) -> tuple[tuple[SystemProc, ...], str]:
        """``(rows, note)``: rows of 1 GB or more whose pid is not in *skip* (the user's own
        processes the pass read), and a note once the list was emptied by failed calls.
        Starts a call when one is due; never waits for it."""
        with self._lock:
            self._reads += 1
            due = (
                not self._running
                and self._reads >= self._first_read
                and (self._at is None or not 0.0 <= now - self._at < SYSTEM_BIG_INTERVAL_SECONDS)
            )
            if due:
                self._at, self._running = now, True
                self._done.clear()
        if due:
            try:
                self._start(self._call)
            except Exception:
                self._finish(None)
        with self._lock:
            # Taken after the start: a call that already ended (the command line's) is seen
            # now, and one still running on its thread leaves the last call's rows.
            rows, misses = self._rows, self._misses
        kept = tuple(row for row in rows if row.footprint >= SYSTEM_BIG_FLOOR and row.pid not in skip)
        return kept, (NOTE_SYSTEM_BIG_UNREAD if misses >= 2 else "")

    def wait(self, timeout: float) -> bool:
        """Wait up to *timeout* seconds for a running call to end (the command line only)."""
        return self._done.wait(timeout)

    def _call(self) -> None:
        started = self._monotonic()
        try:
            output = self._runner(TOP_SYSTEM_BIG_ARGV, SYSTEM_BIG_TIMEOUT_SECONDS)
            rows = None if self._monotonic() - started > SYSTEM_BIG_TIMEOUT_SECONDS else parse_top(output)
        except Exception:
            rows = None
        self._finish(rows)

    def _finish(self, rows: tuple[SystemProc, ...] | None) -> None:
        with self._lock:
            if rows is None:
                self._misses += 1
                if self._misses >= 2:
                    self._rows = ()
            else:
                self._rows, self._misses = rows, 0
            self._running = False
            self._done.set()


def _start_daemon(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="capacity-top", daemon=True).start()


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _wall_sentence(machine: Machine, *, reached: bool = False) -> str:
    """What the wall's share says, in plain words. ``reached``: the critical state is held by
    the wall's clear window while the share now reads below :data:`WALL_AT`."""
    share = wall_share(machine)
    limit = "macOS ends processes at the limit"
    if reached:
        now = "it could not be read now" if share is None else f"it is at {wall_pct(share)}% now"
        return (
            f"Compressed memory reached {wall_pct(WALL_AT)}% of what macOS allows within the last "
            f"2 minutes and {now}; {limit}."
        )
    if share is None:
        return f"Compressed memory could not be read; {limit}."
    return f"Compressed memory is at {wall_pct(share)}% of what macOS allows; {limit}."


def _reason(
    state: str,
    machine: Machine,
    headroom: int,
    per_session: int,
    idle5: float | None,
    *,
    wall_critical: bool = False,
) -> str:
    """One plain sentence for the state shown, from figures that were read (never a guess).

    ``wall_critical``: the critical state is held by the wall (SPEC-CAPACITY 15.7). Its
    sentence wins over the pressure one: it says how near macOS is to ending processes."""
    swap = f"{fmt_gb(machine.swap_used)} in swap"
    room = f"room for {_plural(headroom, 'more session')} of about {fmt_size(per_session)}"
    if state == STATE_CRITICAL:
        if wall_critical:
            share = wall_share(machine)
            return _wall_sentence(machine, reached=share is None or share < WALL_AT)
        if machine.pressure == "critical":
            return f"Memory pressure is critical; {swap}."
        return f"Memory pressure was critical within the last 2 minutes; {swap}."
    if state == STATE_SWAPPING:
        if machine.swap_growth_10min >= GIB:
            return f"Swap grew {fmt_size(machine.swap_growth_10min)} in the last 10 minutes; {swap}."
        return f"Memory pressure has read warning with {room}; {swap}."
    if state == STATE_WALL:
        return _wall_sentence(machine)
    if state == STATE_HEAT:
        if machine.thermal in HEAT_RAISE_LEVELS:
            return f"The Mac is running hot: thermal pressure is {machine.thermal}."
        return f"The Mac was running hot within the last 2 minutes: thermal pressure is {machine.thermal} now."
    if state == STATE_CPU:
        idle = "" if idle5 is None else f", {idle5 * 100:.0f}% idle"
        return f"CPU is saturated: 5-minute load {machine.load5:.0f} on {_plural(machine.ncpu, 'core')}{idle}."
    if state == STATE_FEW_LEFT:
        return f"Only {room} before memory has to be compressed."
    if machine.swap_used >= GIB:
        return f"{fmt_gb(machine.swap_used)} already in swap; {room}."
    return f"There is {room}."


class CapacityMonitor:
    """The engine, paced for the worker, as ``AntigravityMonitor`` wraps its collector.

    :meth:`refresh` returns the SAME object as last time while nothing a person can
    see has changed, so the worker's identity check (``snap is not self._snapshot.capacity``)
    is the publish-on-change rule of SPEC 4.2. A pass that fails keeps the previous figures,
    marked ``stale`` and ``ok=False`` with the failure's note (SPEC 3.3): no zeros are drawn.
    It is safe to call from more than one thread; passes run one at a time.

    :meth:`latest` is the newest pass that was answered, published or not: what a reader that
    measures (tuning, the MCP cost, the Codex rows) takes, since the display key leaves out
    what they read (X10 of the wave 7 fix round).
    """

    def __init__(
        self,
        *,
        settings: Callable[[], Mapping[str, Any]],
        log: Callable[[str], None] | None = None,
        table: ProcTable | None = None,
        clock: Callable[[], float] = time.time,
        foreign_runner: Callable[[Sequence[str], float], str] | None = None,
        system_big_runner: Callable[[Sequence[str], float], str] | None = None,
        launchd_jobs: Callable[[], frozenset[int] | None] | None = None,
    ) -> None:
        self._settings = settings
        self._log = log
        self._table = table if table is not None else default_table()
        self._clock = clock
        # Other users' heavy processes are read with ``ps`` beside the real process table only
        # (``reads_live_processes``); a fixture or a replay does so only when given a runner.
        runner = foreign_runner if foreign_runner is not None else (
            run_ps if reads_live_processes(self._table) else None)
        foreign = ForeignScan(runner) if runner is not None else None
        # ``top`` for root's and other users' largest processes follows the same rule, on its
        # own thread at most every 300 s, starting with the second pass (SPEC-CAPACITY 15.7).
        big_runner = system_big_runner if system_big_runner is not None else (
            run_ps if reads_live_processes(self._table) else None)
        system_big = SystemBigScan(big_runner) if big_runner is not None else None
        # launchd's list of its jobs follows the same rule (SPEC 17.5): the real table asks the
        # real launchd; a fixture asks only the reader it is given.
        jobs = launchd_jobs if launchd_jobs is not None else (
            launchd_job_pids if reads_live_processes(self._table) else None)
        self._engine = (
            CapacityEngine(self._table, clock=clock, foreign=foreign, system_big=system_big, launchd_jobs=jobs)
            if self._table is not None
            else None
        )
        self._last: CapacitySnapshot | None = None
        self._latest: CapacitySnapshot | None = None
        self._last_published_at = 0.0
        self._lock = threading.Lock()
        self._diag: deque[str] = deque(maxlen=40)

    def refresh(self, sessions: Sequence[Any] = (), *, force: bool = False) -> CapacitySnapshot | None:
        with self._lock:
            if self._engine is None:
                if self._last is None:
                    self._last = CapacitySnapshot(
                        sampled_at=float(self._clock()),
                        ok=False,
                        notes=("process readings are not available on this system",),
                    )
                return self._last
            started = time.perf_counter()
            snap = self._engine.sample(sessions, self._settings())
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if snap.ok:
                self._latest = snap
            now = float(self._clock())
            previous = self._last
            if not snap.ok and previous is not None and previous.machine is not None:
                snap = replace(previous, ok=False, stale=True, notes=snap.notes)
            published = not (
                not force
                and previous is not None
                and snap.display_key() == previous.display_key()
                and now - self._last_published_at < 60.0
            )
            self._diag.append(
                f"{time.strftime('%H:%M:%S', time.localtime(now))} ok={snap.ok} {elapsed_ms:.1f} ms "
                f"N={snap.headroom} state={snap.state} runaways={len(snap.runaways)} "
                f"self={fmt_size(snap.self_footprint)} published={published}"
                + (f" note={snap.notes[0]}" if snap.notes else "")
            )
            if not published:
                return previous
            self._last, self._last_published_at = snap, now
            return snap

    def latest(self) -> CapacitySnapshot | None:
        """The newest sample a pass answered, whatever its display key; ``None`` before the
        first. :meth:`refresh` returns the previous object while nothing a person can see has
        changed, and the display key leaves out the developer-tool counts and each session's
        children: a reader that measures them takes this one, or it would read a pass that is
        minutes old (X10 of the wave 7 fix round). A failed pass does not replace it."""
        with self._lock:
            return self._latest

    def diagnostics(self) -> tuple[str, ...]:
        """The last passes, one line each: timing, the figure, the state. No argv, no folder."""
        with self._lock:
            return tuple(self._diag)

    def judge(self, pid: int, start_us: int) -> Verdict:
        """:meth:`CapacityEngine.judge`, with the engine's memory of which session a process
        came from. A monitor with no table refuses everything as gone."""
        with self._lock:
            if self._engine is None:
                return Verdict(int(pid), int(start_us), refusal=REFUSAL_GONE)
            return self._engine.judge(pid, start_us)

    def identity(self, pid: int) -> int | None:
        with self._lock:
            return None if self._engine is None else self._engine.identity(pid)

    def note_stop(self, pid: int, start_us: int) -> None:
        with self._lock:
            if self._engine is not None:
                self._engine.note_stop(pid, start_us)


def collect_once(
    sessions: Sequence[Any] = (),
    settings: Mapping[str, Any] | None = None,
    *,
    table: ProcTable | None = None,
    cpu_window: float = 0.5,
    sleep: Callable[[float], None] = time.sleep,
    self_pid: int | None = None,
    passes: int = 2,
    foreign_runner: Callable[[Sequence[str], float], str] | None = None,
    system_big_runner: Callable[[Sequence[str], float], str] | None = None,
    launchd_jobs: Callable[[], frozenset[int] | None] | None = None,
) -> CapacitySnapshot:
    """One snapshot for a process that has no previous pass (the CLI): two passes
    ``cpu_window`` seconds apart, so CPU shares are real rather than empty.

    *self_pid* names the panel's process. ``None`` means this process, which is right only
    inside the panel; a CLI passes the running panel's pid, or ``0`` when none runs, so that
    it is not itself taken for the panel (pulled out of the session it was started from, its
    own size reported as the panel's). ``passes=1`` is the quick form for a view that prints no
    CPU share (the doctor): no wait, and the CPU figures stay unread rather than guessed.

    Neither form can raise a runaway: every rule needs minutes of history, which only the
    running panel has. Other users' heavy processes are listed with *foreign_runner*, called
    once; without one, with :func:`~cc_usage_widget.procs.run_ps` when *table* is the real
    process table (``reads_live_processes``), and not at all over a fixture.

    Root's and other users' largest processes (``system_big``) are read only with
    *system_big_runner* and only in the two-pass form: one ``top`` call, started with the
    first pass on its own thread and waited for (at most its 10 s bound) before the second,
    so the half-second CPU window is not added to its cost. There is no default: a command
    that wants the list passes the runner."""
    source = table if table is not None else default_table()
    if source is None:
        return CapacitySnapshot(
            sampled_at=time.time(),
            ok=False,
            notes=("process readings are not available on this system",),
        )
    runner = foreign_runner if foreign_runner is not None else (
        run_ps if reads_live_processes(source) else None)
    big = SystemBigScan(system_big_runner, first_read=1) if system_big_runner is not None and passes >= 2 else None
    jobs = launchd_jobs if launchd_jobs is not None else (
        launchd_job_pids if reads_live_processes(source) else None)
    engine = CapacityEngine(
        source,
        self_pid=self_pid,
        foreign=ForeignScan(runner) if runner is not None else None,
        system_big=big,
        launchd_jobs=jobs,
    )
    first = engine.sample(sessions, settings)
    if passes < 2:
        return first
    if cpu_window > 0:
        sleep(cpu_window)
    if big is not None:
        big.wait(SYSTEM_BIG_TIMEOUT_SECONDS + 1.0)
    # The first pass exists to rate the CPU. Its headroom reading is half a second old, not
    # history: the figure a command prints is its last reading, and only the running panel
    # has three minutes to take the lowest of (SPEC 12.7).
    engine._readings.clear()
    return engine.sample(sessions, settings)
