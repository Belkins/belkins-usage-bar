"""Quit or Restart for the apps that hold the most memory (``SPEC-CAPACITY.md`` section 16.3).

On the Mac this was built for, the apps, not the sessions, hold the memory: Dia 35.4 GB in 82
processes, ChatGPT / Codex 7.9 GB, the container VM 4.5 GB (measured 5 December 2026). This
module turns the Capacity reading's heavy groups into offers a person can act on, and holds the
only two actions: a polite quit, and a quit followed by an open.

What every caller may rely on:

* **Which apps.** A group of the reading's ``tools`` or ``other_apps`` with a footprint of
  1 GiB or more is matched to one running macOS app (a bundle with a regular activation
  policy) by the name of its bundle. An app is never offered when it hosts a live Claude Code
  or Codex session (an app process is an ancestor of a session root), when it is a terminal,
  Finder, the Dock or any other part of macOS, when it is this panel, or when its identity
  (bundle id, process id, launch time) could not be read. A group that is not offered still
  gets an :class:`AppOffer`, with ``can_quit`` false and a ``note`` that says why: the
  Memory page draws that note as the row's tooltip. Given the process table, an offer's
  figure is the app's own tree (what its quit reaches), the container VM's its group's.
* **The identity** is ``(bundle_id, pid, launched_at)``. :func:`quit` and :func:`restart`
  list the running apps again at the moment they act and refuse unless all three agree, so
  a row drawn a minute ago whose app has since restarted (same name, new process) is never
  sent anything.
* **A quit is polite**: ``NSRunningApplication.terminate``. The app may ask to save, or say
  no. There is no force quit here, by design and by test.
* **A restart** quits, waits up to :data:`RESTART_WAIT_SECONDS` for the process to end, and
  only then opens the app again by its bundle id. If it has not ended, nothing is opened and
  the person is told it may be asking to save.
* **The test switch.** With no terminator (or opener) given and ``CC_USAGE_WIDGET_NO_REVEAL``
  set in this process's environment, nothing is sent and nothing is opened.
* **Privacy.** No path, command line, working directory or environment value reaches an
  offer, a result, a sentence or a log line. An app is named by its own name; the bundle path
  is read only to match it and never kept.

Standard library only at import. AppKit is loaded inside the default seams, on first use.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

NO_REVEAL_ENV = "CC_USAGE_WIDGET_NO_REVEAL"

GIB = 1024**3
OFFER_FLOOR = GIB
"""A group is considered from 1 GiB of footprint (16.3)."""

RESTART_WAIT_SECONDS = 60.0
"""How long a restart waits for the app to end before it gives up and opens nothing (16.3)."""

HISTORY_SECONDS = 6 * 3600
HISTORY_STEP_SECONDS = 60
"""One point a minute, the highest footprint of that minute, for six hours: 360 points."""

OUTCOME_SENT = "sent"
"""The quit was asked for (and, for a restart, the app ended and was opened again)."""
OUTCOME_REFUSED = "refused"
"""Nothing was sent; ``refusal`` says why."""
OUTCOME_SUPPRESSED = "suppressed"
"""Everything was allowed, and this is a test run with no seam given: nothing was sent."""
OUTCOME_FAILED = "failed"
"""The system did not take the request, or a restart could not finish; ``message`` says which."""
OUTCOMES = (OUTCOME_SENT, OUTCOME_REFUSED, OUTCOME_SUPPRESSED, OUTCOME_FAILED)

REFUSAL_GONE = "gone"
REFUSAL_CHANGED = "changed"
REFUSAL_HOSTS_SESSION = "hosts_session"
REFUSAL_NOT_OFFERED = "not_offered"
REFUSALS = ("", REFUSAL_GONE, REFUSAL_CHANGED, REFUSAL_HOSTS_SESSION, REFUSAL_NOT_OFFERED)

NOTE_NOT_AN_APP = "It is not an app the panel can quit."
NOTE_AMBIGUOUS = "More than one running app could be it, so the panel does not guess."
NOTE_UNREAD = "The panel could not read which app it is."
NOTE_SYSTEM = "It is part of macOS."
NOTE_TERMINAL = "It is a terminal: quit it yourself once its sessions are done."
NOTE_PANEL = "That is this panel."
NOTE_HOSTS = "A Claude Code or Codex session runs inside it."
NOTE_SESSIONS_UNREAD = "The panel could not read which apps hold a session, so it offers none."
NOTE_OTHER_USER = "It belongs to another user or to the system."
NOTE_OTHER_ROW = "Its app is offered on another row."

SHORT_NOTES = {
    NOTE_NOT_AN_APP: "not an app",
    NOTE_AMBIGUOUS: "app not certain",
    NOTE_UNREAD: "not read",
    NOTE_SYSTEM: "part of macOS",
    NOTE_TERMINAL: "a terminal",
    NOTE_PANEL: "this panel",
    NOTE_HOSTS: "session inside",
    NOTE_SESSIONS_UNREAD: "sessions not read",
    NOTE_OTHER_USER: "not yours",
    NOTE_OTHER_ROW: "on another row",
}
"""Each note's words for the place a row's buttons would be; the note itself is the tooltip."""


def short_note(note: str) -> str:
    """The few words drawn where a row's Quit and Restart would be; ``not offered`` for a note
    with no short form."""
    return SHORT_NOTES.get(" ".join(str(note or "").split()), "not offered")

_SENTENCES = {
    REFUSAL_GONE: "It has already quit.",
    REFUSAL_CHANGED: "It has restarted since the row was drawn, so nothing was sent.",
    REFUSAL_HOSTS_SESSION: "A Claude Code or Codex session runs inside it now, so nothing was sent.",
    REFUSAL_NOT_OFFERED: "The panel does not quit this app.",
}
_MSG_SENT_QUIT = "Asked to quit. It may ask to save first."
_MSG_SENT_RESTART = "It quit and was opened again."
_MSG_SUPPRESSED = "Nothing was sent: this is a test run."
_MSG_NOT_CHECKED = "The panel could not list the running apps again, so nothing was sent."
_MSG_HOSTS_UNREAD = "The panel could not check which apps hold a session, so nothing was sent."
_MSG_NOT_TAKEN = "macOS did not take the request; the app may have just quit."
_MSG_BROKE_OFF = "The panel could not finish, so nothing more was sent."
_MSG_STILL_OPEN = (
    "It was asked to quit and is still open after 60 seconds: it may be asking to save. "
    "Nothing was opened again."
)
_MSG_NOT_REOPENED = "It quit, but could not be opened again: open it yourself."
_MSG_REOPEN_SUPPRESSED = "It quit. Nothing was opened again: this is a test run."
"""Fixed text on purpose: an exception's own message can carry a path (trap 2.9)."""

# -- which running app a group is ------------------------------------------------------------

_KEY_BUNDLES: Mapping[str, tuple[str, ...]] = {
    "antigravity": ("Antigravity",),
    "chatgpt_codex": ("ChatGPT", "Codex"),
    "claude_desktop": ("Claude",),
    "cursor": ("Cursor",),
    "local_models": ("Ollama", "LM Studio"),
    "container_vm": ("Docker", "Docker Desktop", "OrbStack"),
}
"""The bundle names (``<name>.app``) each tool key of :data:`capacity.TOOL_META` can be. The
container VM's own process is a system service with no app; its app is Docker Desktop or
OrbStack, whose bundle is ``Docker Desktop.app`` (measured: ``capacity._TOOL_PATHS`` looks for
``Docker.app``, so both are listed). ``app:<name>`` is the bundle ``<name>.app`` itself."""

_SYSTEM_BUNDLE_IDS = frozenset(
    {
        "com.apple.finder",
        "com.apple.dock",
        "com.apple.loginwindow",
        "com.apple.systemuiserver",
        "com.apple.controlcenter",
        "com.apple.notificationcenterui",
        "com.apple.WindowManager",
        "com.apple.Spotlight",
        "com.apple.systempreferences",
        "com.apple.SystemSettings",
    }
)
_SYSTEM_PREFIXES = ("/System/", "/Library/Apple/", "/usr/", "/bin/", "/sbin/")

_TERMINAL_BUNDLE_IDS = frozenset(
    {
        "com.apple.Terminal",
        "com.googlecode.iterm2",
        "dev.warp.Warp-Stable",
        "dev.warp.Warp",
        "com.mitchellh.ghostty",
        "net.kovidgoyal.kitty",
        "org.alacritty",
        "com.github.wez.wezterm",
    }
)
"""Never offered, whatever the ancestry says: a terminal's server can be a child of launchd
(iTerm's), so a session in it need not have the app as an ancestor, and quitting a terminal
ends every shell in it."""

_BUNDLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,254}")


def valid_bundle_id(text: Any) -> bool:
    """Whether *text* has the shape bundle ids have: letters, digits, dots and dashes, at most
    255, never a leading dot or dash. Whole-string (``fullmatch``): ``$`` alone would let a
    trailing newline through. The one pattern for the engine, the worker's payload check and
    the opener, so they cannot drift apart."""
    return isinstance(text, str) and _BUNDLE_ID.fullmatch(text) is not None


def as_identity(value: Any) -> tuple[str, int, float] | None:
    """``(bundle_id, pid, launched_at)`` when *value* is exactly one app's identity, else
    ``None``: a tuple of three, a valid bundle id, a plain int pid above 1 (a bool or a float is
    not a pid) and a plain int or float launch time that is positive and finite. The one parse
    for :func:`quit`, :func:`restart` and the worker's ``app_quit``/``app_restart`` payload."""
    if not isinstance(value, tuple) or len(value) != 3:
        return None
    bundle_id, pid, launched = value
    if not valid_bundle_id(bundle_id):
        return None
    if type(pid) is not int or pid <= 1:
        return None
    if type(launched) not in (int, float) or not (0 < float(launched) < float("inf")):
        return None
    return bundle_id, pid, float(launched)


@dataclass(frozen=True)
class RunningApp:
    """One running app as the seam lists it. ``bundle_path`` is read to match and is never
    copied into an offer, a result or a line."""

    bundle_id: str
    pid: int
    launched_at: float | None
    """Seconds since the epoch, or ``None`` when it could not be read."""
    name: str
    bundle_path: str
    regular: bool = True
    """A regular activation policy: an app with a Dock icon and windows."""

    @property
    def identity(self) -> tuple[str, int, float | None]:
        return (self.bundle_id, self.pid, self.launched_at)


@dataclass(frozen=True)
class AppOffer:
    """One heavy group, and whether the panel offers Quit and Restart for it."""

    key: str
    """The Capacity group's key (``app:Dia``, ``chatgpt_codex``, ``container_vm``): the
    Memory page's holder row with the same key gets the buttons."""
    title: str
    """The app's own name; the group's label when no app was matched."""
    bundle_id: str
    pid: int
    launched_at: float | None
    footprint: int | None
    """In bytes, what the app's quit reaches: its own tree when :func:`offers` was given the
    process table (the container VM: its whole group), else the group's footprint as the
    reading has it; ``None`` when not read."""
    procs: int
    can_quit: bool
    can_restart: bool
    note: str
    """Why it is not offered, in plain words; ``""`` when it is."""
    history: tuple[tuple[float, int], ...] = ()
    """``(minute start, highest footprint of that minute)``, oldest first, at most six hours."""
    figure_note: str = ""
    """One sentence when :attr:`footprint` leaves out what could not be tied to the app
    (:data:`FIGURE_NOTE_VM_UNTOLD`); ``""`` when the figure is whole. SPEC-CAPACITY 17.7."""

    @property
    def identity(self) -> tuple[str, int, float | None]:
        return (self.bundle_id, self.pid, self.launched_at)


@dataclass(frozen=True)
class AppResult:
    """What one action did. Safe to log and to print: the app's name, no path."""

    outcome: str
    title: str = ""
    refusal: str = ""
    message: str = ""
    quit_sent: bool = False
    """Whether a quit request left: for a restart that failed after it, the app may be gone."""
    reopened: bool = False

    @property
    def ok(self) -> bool:
        return self.outcome == OUTCOME_SENT


def refusal_sentence(code: str) -> str:
    return _SENTENCES.get(code, "The panel does not quit this app.")


def log_line(verb: str, result: AppResult) -> str:
    """``app quit: refused (changed) Dia``: the action, the outcome, the refusal, the title."""
    outcome = result.outcome if result.outcome in OUTCOMES else "?"
    refusal = result.refusal if result.refusal in REFUSALS else "?"
    line = f"app {verb}: {outcome}" + (f" ({refusal})" if refusal else "")
    title = _clean_title(result.title)
    return f"{line} {title}" if title else line


def _clean_title(text: Any) -> str:
    """An app's name, on one line, with no slash (a name is never a path), at most 48 chars."""
    words = " ".join(str(text or "").replace("/", " ").split())
    return words if len(words) <= 48 else words[:47].rstrip() + "…"


def _bundle_stem(path: str) -> str:
    """``Dia`` for ``/Applications/Dia.app``; ``""`` for anything that is not a bundle."""
    base = os.path.basename(str(path or "").rstrip("/"))
    return base[:-4] if base.endswith(".app") else ""


def _names_for(key: str) -> tuple[str, ...]:
    if key.startswith("app:"):
        return (key[4:],)
    return _KEY_BUNDLES.get(key, ())


def _is_system(app: RunningApp) -> bool:
    if app.bundle_id in _SYSTEM_BUNDLE_IDS:
        return True
    return any(str(app.bundle_path or "").startswith(prefix) for prefix in _SYSTEM_PREFIXES)


def _identity_ok(app: RunningApp) -> bool:
    launched = app.launched_at
    return (
        valid_bundle_id(app.bundle_id)
        and type(app.pid) is int
        and app.pid > 1
        and isinstance(launched, (int, float))
        and not isinstance(launched, bool)
        and launched == launched
        and launched > 0
    )


def never_offered(app: RunningApp, hosts: frozenset[int] | None, *, panel_pid: int | None = None) -> str:
    """The note that keeps *app* from being offered, or ``""``. In this order: its identity
    is unread; it is this panel; it is part of macOS; it is a terminal; the hosts could not be
    read; it hosts a live session. Used by :func:`offers` and again, fresh, by the actions."""
    own = os.getpid() if panel_pid is None else panel_pid
    if not _identity_ok(app):
        return NOTE_UNREAD
    if app.pid == own:
        return NOTE_PANEL
    if not app.regular or _is_system(app):
        return NOTE_SYSTEM
    if app.bundle_id in _TERMINAL_BUNDLE_IDS:
        return NOTE_TERMINAL
    if hosts is None:
        return NOTE_SESSIONS_UNREAD
    if app.pid in hosts:
        return NOTE_HOSTS
    return ""


def _match(group: Any, apps: Sequence[RunningApp], parent_of: Callable[[int], int | None] | None) -> tuple[RunningApp | None, str]:
    """The one running app *group* is, or ``(None, note)``. Several candidates (ChatGPT and
    Codex both open) are told apart by which one is an ancestor of the group's largest member;
    when none is, nothing is guessed."""
    names = _names_for(str(getattr(group, "key", "") or ""))
    if not names:
        return None, NOTE_NOT_AN_APP
    found = [app for app in apps if _bundle_stem(app.bundle_path) in names and app.regular]
    if not found:
        return None, NOTE_NOT_AN_APP
    if len(found) == 1:
        return found[0], ""
    top = getattr(getattr(group, "top", None), "pid", None)
    if parent_of is not None and type(top) is int:
        chain = set(_ancestors(top, parent_of)) | {top}
        inside = [app for app in found if app.pid in chain]
        if len(inside) == 1:
            return inside[0], ""
    return None, NOTE_AMBIGUOUS


_KEEPS_GROUP_FIGURE = frozenset({"container_vm"})
"""Groups whose app's quit reaches more than the app's own tree: the container VM is started by
launchd for Docker Desktop (measured 5 December 2026: one ``com.apple.Virtualization.VirtualMachine``
beside ``com.docker.virtualization`` and three ``com.docker.backend``), and quitting Docker
Desktop stops it. Their figure is :func:`_owned_usage`, never the whole group: the group also
holds every other runtime's VM (colima, lima, a bare qemu), which that quit never touches
(SPEC-CAPACITY 17.7)."""

_VM_SERVICE = "com.apple.Virtualization.VirtualMachine"
"""macOS's own VM process, run for whichever app asked for it, from ``/System``: its executable
says nothing about its owner. The process macOS holds responsible for it does."""

FIGURE_NOTE_VM_UNTOLD = "Its VM is not counted: the panel could not tell which app runs it."
""":attr:`AppOffer.figure_note` when a VM's owner could not be read, or the app's bundle is not
known: the figure is then what the app is known to own, and says so."""


def _owned_usage(table: Any, app: "RunningApp", children: Mapping[int, Sequence[int]],
                 responsible_of: Callable[[int], int | None] | None) -> tuple[int | None, int, str]:
    """``(footprint, procs, note)`` of what a container app owns (SPEC-CAPACITY 17.7): its own
    tree, every process whose executable lies inside its bundle (Docker's launchd-started
    backend) with that process's tree, and each macOS VM service whose responsible process lies
    inside its bundle. Nothing else of the group: a colima, lima or Homebrew qemu VM is another
    runtime's. *note* is :data:`FIGURE_NOTE_VM_UNTOLD` when a VM service's owner could not be
    read, or the bundle is not known; then the figure is what is known to be the app's.
    Paths are read to decide and never kept. The executable is compared, never run."""
    # The OUTERMOST bundle: Docker's app is ``Docker.app/Contents/MacOS/Docker Desktop.app``,
    # a child of the backend in ``Docker.app/Contents/MacOS/`` (measured 5 December 2026).
    spelled = str(app.bundle_path or "").rstrip("/") + "/"
    cut = spelled.find(".app/")
    roots = [app.pid]
    untold = cut < 0
    if not untold:
        inside = spelled[: cut + 5]
        try:
            pids = tuple(table.pids())
        except Exception:  # noqa: BLE001 - the caller read them a moment ago; unknown now
            pids = ()
            untold = True
        for pid in pids:
            try:
                path = str(table.path(pid) or "")
            except Exception:  # noqa: BLE001 - one unreadable process is not the app's
                continue
            if path.startswith(inside):
                roots.append(pid)
            elif _VM_SERVICE in path:
                try:
                    owner = responsible_of(pid) if responsible_of is not None else None
                    owner_path = str(table.path(owner) or "") if type(owner) is int else ""
                except Exception:  # noqa: BLE001
                    owner_path = ""
                if not owner_path:
                    untold = True
                elif owner_path.startswith(inside):
                    roots.append(pid)
    total, counted = 0, 0
    seen: set[int] = set()
    for root in roots:
        stack = [root]
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            stack.extend(children.get(pid, ()))
            try:
                use = table.usage(pid)
            except Exception:  # noqa: BLE001 - one unreadable process adds nothing
                use = None
            size = getattr(use, "footprint", None)
            if type(size) is int and size >= 0:
                total += size
                counted += 1
    note = FIGURE_NOTE_VM_UNTOLD if untold else ""
    return (total, counted, note) if counted else (None, 0, note)


def _children_of(table: Any) -> dict[int, list[int]] | None:
    """``{parent pid: [child pids]}`` from one walk of *table*, or ``None`` when its pids could
    not be listed. A process whose parent cannot be read is left out: it adds to no tree."""
    try:
        pids = tuple(table.pids())
    except Exception:  # noqa: BLE001 - an unreadable table is unknown, not empty
        return None
    out: dict[int, list[int]] = {}
    for pid in pids:
        try:
            info = table.info(pid)
        except Exception:  # noqa: BLE001
            continue
        if info is not None and type(pid) is int and int(info.ppid) != pid:
            out.setdefault(int(info.ppid), []).append(pid)
    return out


def _tree_usage(table: Any, root: int, children: Mapping[int, Sequence[int]]) -> tuple[int | None, int]:
    """``(footprint, procs)`` of *root* and every descendant: what its quit reaches. Summed from
    ``table.usage(pid).footprint``; a process whose usage cannot be read adds nothing and is not
    counted. ``(None, 0)`` when not one of them could be read: unknown, never zero."""
    total, counted = 0, 0
    seen: set[int] = set()
    stack = [root]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        stack.extend(children.get(pid, ()))
        try:
            use = table.usage(pid)
        except Exception:  # noqa: BLE001 - one unreadable process adds nothing
            use = None
        size = getattr(use, "footprint", None)
        if type(size) is int and size >= 0:
            total += size
            counted += 1
    return (total, counted) if counted else (None, 0)


def _any_candidate(capacity: Any, running_apps: Sequence[RunningApp] | None) -> bool:
    """Whether :func:`offers` could judge any app of *capacity*: a group of
    :data:`OFFER_FLOOR` or more whose bundle names a running regular app. The worker reads the
    session hosts (a walk of every process, often a ``ps`` call) only when this is true."""
    if capacity is None or not bool(getattr(capacity, "ok", True)) or not running_apps:
        return False
    groups = (*tuple(getattr(capacity, "tools", ()) or ()), *tuple(getattr(capacity, "other_apps", ()) or ()))
    stems = {_bundle_stem(app.bundle_path) for app in running_apps if isinstance(app, RunningApp) and app.regular}
    for group in groups:
        footprint = getattr(group, "footprint", None)
        if isinstance(footprint, bool) or not isinstance(footprint, int) or footprint < OFFER_FLOOR:
            continue
        if any(name in stems for name in _names_for(str(getattr(group, "key", "") or ""))):
            return True
    return False


def _ancestors(pid: int, parent_of: Callable[[int], int | None]) -> list[int]:
    """The parents of *pid*, nearest first, up to launchd (never included), at most 64."""
    out: list[int] = []
    current = pid
    for _ in range(64):
        try:
            parent = parent_of(current)
        except Exception:  # noqa: BLE001 - an unreadable parent ends the chain
            break
        if type(parent) is not int or parent <= 1 or parent == current or parent in out:
            break
        out.append(parent)
        current = parent
    return out


def offers(
    capacity: Any,
    sessions: Iterable[int] | None,
    running_apps: Sequence[RunningApp] | None,
    *,
    history: Mapping[str, Sequence[tuple[float, int]]] | None = None,
    parent_of: Callable[[int], int | None] | None = None,
    panel_pid: int | None = None,
    table: Any = None,
    responsible_of: Callable[[int], int | None] | None = None,
) -> tuple[AppOffer, ...]:
    """Every heavy group of *capacity* as an :class:`AppOffer`, the largest first.

    *sessions* is the set of process ids that host a live Claude Code or Codex session (the
    ancestors of every session root, :func:`session_hosts`), or ``None`` when it could not be
    read: then nothing is offered, since an app that hosts a session cannot be told apart.
    *running_apps* is the seam's list (``None``: not read, nothing is offered). *history* maps
    a group's key to its points (:class:`AppHistory`). *parent_of* tells apart two candidate
    apps for one group. An app matched by two groups (the container VM and Docker Desktop's
    own row) is offered on the first, tools before other apps.

    *table* is the process table the hosts were read with. Given, a matched app's figure is
    its own tree (its pid and every descendant), since that is what its quit reaches: the
    ChatGPT / Codex group also counts every standalone Codex CLI, which quitting ChatGPT never
    touches. :data:`OFFER_FLOOR` judges that figure, and an app whose tree could not be read is
    left out. A container app's figure is what it owns (:func:`_owned_usage`, SPEC 17.7): its
    tree, the helpers inside its bundle, and the macOS VM service *responsible_of* ties to it
    (default :func:`procs.responsible_pid` beside the real table; a fixture table gets none, so
    its VM services are untold). With no table, every offer carries its group's figure."""
    if capacity is None or not bool(getattr(capacity, "ok", True)):
        return ()
    if responsible_of is None and table is not None:
        from . import procs

        if procs.reads_live_processes(table):
            responsible_of = procs.responsible_pid
    groups = [*tuple(getattr(capacity, "tools", ()) or ()), *tuple(getattr(capacity, "other_apps", ()) or ())]
    hosts = None if sessions is None else frozenset(int(pid) for pid in sessions if type(pid) is int)
    apps = tuple(app for app in (running_apps or ()) if isinstance(app, RunningApp))
    seen: set[int] = set()
    out: list[AppOffer] = []
    children: dict[int, list[int]] | None = None
    walked = False
    for group in groups:
        key = str(getattr(group, "key", "") or "")
        footprint = getattr(group, "footprint", None)
        if isinstance(footprint, bool) or not isinstance(footprint, int):
            footprint = None
        if not key or footprint is None or footprint < OFFER_FLOOR:
            continue
        procs = getattr(group, "procs", 0)
        points = tuple((history or {}).get(key, ()) or ())
        label = _clean_title(getattr(group, "label", "") or key)
        if key.startswith("resident:"):
            out.append(AppOffer(key, label, "", 0, None, footprint, int(procs or 0), False, False,
                                NOTE_OTHER_USER, points))
            continue
        app, note = (None, NOTE_UNREAD) if running_apps is None else _match(group, apps, parent_of)
        figure_note = ""
        if app is not None and table is not None:
            if not walked:
                children, walked = _children_of(table), True
            if children is None:
                continue  # the table's pids were not read: the app's figure is unknown
            if key in _KEEPS_GROUP_FIGURE:
                footprint, procs, figure_note = _owned_usage(table, app, children, responsible_of)
            else:
                footprint, procs = _tree_usage(table, app.pid, children)
            if footprint is None or footprint < OFFER_FLOOR:
                continue
        if app is not None:
            note = never_offered(app, hosts, panel_pid=panel_pid)
            if not note and app.pid in seen:
                note = NOTE_OTHER_ROW
        offered = app is not None and not note
        if offered:
            seen.add(app.pid)  # type: ignore[union-attr]
        out.append(
            AppOffer(
                key=key,
                title=_clean_title(app.name) if app is not None and app.name else label,
                bundle_id=app.bundle_id if offered else "",
                pid=app.pid if offered else 0,
                launched_at=app.launched_at if offered else None,
                footprint=footprint,
                procs=int(procs or 0),
                can_quit=offered,
                can_restart=offered,
                note=note,
                history=points,
                figure_note=figure_note,
            )
        )
    out.sort(key=lambda offer: -(offer.footprint or 0))
    return tuple(out)


# -- the six-hour line -----------------------------------------------------------------------


class AppHistory:
    """One point a minute per group key, the highest footprint of that minute, for six hours.
    Kept by the worker, in memory only. A footprint that was not read adds no point: a gap is
    drawn as a gap, never as zero."""

    def __init__(self) -> None:
        self._points: dict[str, dict[int, int]] = {}

    def record(self, capacity: Any, now: float) -> None:
        if capacity is None or not bool(getattr(capacity, "ok", True)):
            return
        minute = int(now // HISTORY_STEP_SECONDS) * HISTORY_STEP_SECONDS
        groups = (*tuple(getattr(capacity, "tools", ()) or ()), *tuple(getattr(capacity, "other_apps", ()) or ()))
        for group in groups:
            key = str(getattr(group, "key", "") or "")
            footprint = getattr(group, "footprint", None)
            if not key or key.startswith("resident:") or isinstance(footprint, bool) or not isinstance(footprint, int):
                continue
            series = self._points.setdefault(key, {})
            if footprint > series.get(minute, -1):
                series[minute] = footprint
        oldest = minute - HISTORY_SECONDS + HISTORY_STEP_SECONDS
        for key in list(self._points):
            series = self._points[key]
            for stamp in [stamp for stamp in series if stamp < oldest]:
                del series[stamp]
            if not series:
                del self._points[key]

    def snapshot(self) -> dict[str, tuple[tuple[float, int], ...]]:
        return {key: tuple((float(stamp), size) for stamp, size in sorted(series.items()))
                for key, series in self._points.items()}


# -- which apps host a session ---------------------------------------------------------------


def _is_session_root(path: str, argv: Sequence[str] | None) -> bool:
    """A Claude Code CLI or a Codex CLI: by the executable, or by the script a runtime runs.
    The codex binary inside an app bundle is that app's own engine: it is a session only while
    it runs processes of its own (:func:`_is_app_codex`, judged in :func:`session_hosts`)."""
    base = os.path.basename(path or "")
    if base == "claude" or "/claude/versions/" in (path or ""):
        return True
    if base == "codex" and ".app/" not in (path or ""):
        return True
    if base in ("node", "bun") and argv:
        script = next((part for part in list(argv)[1:4] if part and not part.startswith("-")), "")
        return os.path.basename(script) in ("codex", "codex.js", "claude", "cli.js") and ".app/" not in script
    return False


def _is_app_codex(path: str) -> bool:
    """The codex binary inside an app bundle (ChatGPT's Codex). Idle, it runs nothing; working
    on a task it runs its agent, shells, tools and MCP servers as its children. Seen live on
    5 December 2026: ChatGPT's codex ran a second codex with zsh, Python, node and 19 railway
    processes under it while the old rule offered ChatGPT for Quit."""
    return os.path.basename(path or "") == "codex" and ".app/" in (path or "")


def _ps_parents() -> Callable[[int], int | None]:
    """``parent_of(pid)`` from one ``ps -A -o pid=,ppid=`` call, made on first use. The
    kernel's table does not give the parent of a process of root's: ``login``, which every
    Terminal session runs under, is one (measured 5 December 2026: all 13 live sessions' chains
    stopped at it, so Terminal was never seen as their ancestor). ``ps`` reads it."""
    cache: dict[int, int] = {}
    state = {"read": False}

    def parent_of(pid: int) -> int | None:
        if not state["read"]:
            state["read"] = True
            try:
                done = subprocess.run(["/bin/ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True,
                                      timeout=3, check=False)
                for line in done.stdout.splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                        cache[int(parts[0])] = int(parts[1])
            except Exception:  # noqa: BLE001 - no fallback, the chain ends where the table's does
                pass
        return cache.get(int(pid))

    return parent_of


def session_hosts(table: Any, sessions: Iterable[Any] = (), *,
                  fallback: Callable[[int], int | None] | None = None) -> frozenset[int] | None:
    """Every process id that is an ancestor of a live session root, or ``None`` when the
    process table could not be read, or any root's ancestry could not be read all the way up
    to launchd (:func:`_ancestry_to_launchd`): a host missing from the set would be offered
    for Quit with the session inside it. A registry pid that no reader knows at all has ended
    and is passed over. The roots are the registry's sessions (*sessions*: rows
    with a ``pid``, or pids) and every Claude Code or Codex CLI process in *table*. Read-only:
    the executable path, and the command line only of a runtime (``node``), never kept. A
    parent the table cannot give is asked of *fallback*; with the live table and no fallback
    given, that is one ``ps`` call (:func:`_ps_parents`), never for a fixture table."""
    if table is None:
        return None
    if fallback is None:
        from . import procs

        if procs.reads_live_processes(table):
            fallback = _ps_parents()
    try:
        pids = tuple(table.pids())
    except Exception:  # noqa: BLE001 - an unreadable table is unknown, not empty
        return None
    roots: set[int] = set()
    for row in sessions or ():
        pid = row if type(row) is int else getattr(row, "pid", None)
        if type(pid) is int and pid > 1:
            roots.add(pid)
    engines: list[int] = []
    for pid in pids:
        try:
            path = table.path(pid) or ""
            argv = table.argv(pid) if os.path.basename(path) in ("node", "bun") else None
        except Exception:  # noqa: BLE001 - one unreadable process is skipped
            continue
        if _is_session_root(path, argv):
            roots.add(int(pid))
        elif _is_app_codex(path):
            engines.append(int(pid))
    if engines:
        # An app's Codex that runs a process of its own is working on a task: a session.
        busy: set[int] = set()
        for pid in pids:
            try:
                info = table.info(pid)
            except Exception:  # noqa: BLE001
                continue
            if info is not None:
                busy.add(int(info.ppid))
        roots.update(pid for pid in engines if pid in busy)

    def parent_of(pid: int) -> int | None:
        info = table.info(pid)
        if info is not None:
            return int(info.ppid)
        return fallback(pid) if fallback is not None else None

    listed = set(pids)
    hosts: set[int] = set()
    for root in roots:
        chain = _ancestry_to_launchd(root, parent_of)
        if chain is None:
            if root not in listed and _parent_or_none(root, parent_of) is None:
                continue  # a registry session that has ended: no reader knows the pid, it hosts nothing
            return None
        hosts.update(chain)
    return frozenset(hosts)


def _parent_or_none(pid: int, parent_of: Callable[[int], int | None]) -> int | None:
    try:
        parent = parent_of(pid)
    except Exception:  # noqa: BLE001 - unreadable
        return None
    return parent if type(parent) is int else None


def _ancestry_to_launchd(pid: int, parent_of: Callable[[int], int | None]) -> list[int] | None:
    """The parents of *pid*, nearest first, up to launchd (pid 1, never included), or ``None``
    when the chain cannot be read that far: a parent no reader gives, a read that raises, a
    pid 0 or a negative one, a process its own parent, a loop, or more than 64 links (the
    wave-5 second reading, F6). A chain that stops early would say "the helper hosts the
    session, the editor above it does not", and the editor would be offered for Quit."""
    out: list[int] = []
    current = pid
    for _ in range(64):
        parent = _parent_or_none(current, parent_of)
        if parent == 1:
            return out
        if parent is None or parent <= 0 or parent == current or parent in out or parent == pid:
            return None
        out.append(parent)
        current = parent
    return None


def table_parent_of(table: Any) -> Callable[[int], int | None] | None:
    if table is None:
        return None

    def parent_of(pid: int) -> int | None:
        info = table.info(pid)
        return None if info is None else int(info.ppid)

    return parent_of


# -- the default seams (AppKit, loaded on first use) ------------------------------------------


def list_running_apps(*, table: Any = None) -> tuple[RunningApp, ...] | None:
    """The regular running apps of this login, or ``None`` when they could not be listed (no
    AppKit, or under the test switch: a test never reads this Mac's apps). Read inside an
    autorelease pool, since the worker thread has none of its own. A launch time AppKit does
    not know (Docker Desktop has none, measured) is the process's start from the kernel, read
    from *table* (the caller's kept table; ``None`` opens one for this call)."""
    if os.environ.get(NO_REVEAL_ENV):
        return None
    try:
        import AppKit  # type: ignore[import-not-found]
        import objc  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        return None
    if table is None:
        try:
            from . import procs

            table = procs.default_table()
        except Exception:  # noqa: BLE001
            table = None
    out: list[RunningApp] = []
    try:
        with objc.autorelease_pool():
            for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
                if app.activationPolicy() != AppKit.NSApplicationActivationPolicyRegular:
                    continue
                pid = int(app.processIdentifier())
                date = app.launchDate()
                launched: float | None = None if date is None else float(date.timeIntervalSince1970())
                if launched is None and table is not None:
                    info = table.info(pid)
                    launched = None if info is None or not info.start_us else info.start_us / 1_000_000.0
                url = app.bundleURL()
                out.append(
                    RunningApp(
                        bundle_id=str(app.bundleIdentifier() or ""),
                        pid=pid,
                        launched_at=launched,
                        name=str(app.localizedName() or ""),
                        bundle_path=str(url.path() if url is not None else ""),
                        regular=True,
                    )
                )
    except Exception:  # noqa: BLE001 - a failed listing is unknown, not empty
        return None
    return tuple(out)


def _appkit_terminate(app: RunningApp) -> bool:
    """``NSRunningApplication.terminate`` for the process *app* names, after checking once
    more, inside AppKit, that the process is still that bundle. Polite only."""
    import AppKit  # type: ignore[import-not-found]
    import objc  # type: ignore[import-not-found]

    with objc.autorelease_pool():
        running = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(app.pid))
        if running is None or str(running.bundleIdentifier() or "") != app.bundle_id:
            return False
        return bool(running.terminate())


def _open_by_bundle_id(bundle_id: str) -> bool:
    """Open an app by its bundle id with ``/usr/bin/open -b``: one argument, a checked id."""
    if not valid_bundle_id(bundle_id):
        return False
    done = subprocess.run(["/usr/bin/open", "-b", bundle_id], capture_output=True, timeout=20, check=False)
    return done.returncode == 0


def _start_reader() -> Callable[[int], int | None]:
    """``start_of(pid)`` over one live process table, opened once for the whole wait."""
    from . import procs

    table = procs.default_table()

    def start_of(pid: int) -> int | None:
        info = None if table is None else table.info(pid)
        return None if info is None else int(info.start_us)

    return start_of


def _wait_for_exit(app: RunningApp, timeout: float, *, sleep: Callable[[float], None] = time.sleep,
                   clock: Callable[[], float] = time.monotonic,
                   start_of: Callable[[int], int | None] | None = None) -> bool:
    """Whether the process *app* names ended within *timeout* seconds: gone from the kernel's
    table, or its pid now held by a process that started later. Read from the process table,
    not from AppKit, whose lists move only with a main run loop (the command line has none)."""
    if start_of is None:
        start_of = _start_reader()
    first = start_of(app.pid)
    if first is None:
        return True
    deadline = clock() + max(0.0, float(timeout))
    while True:
        now_start = start_of(app.pid)
        if now_start is None or now_start != first:
            return True
        if clock() >= deadline:
            return False
        sleep(0.5)


# -- the actions -----------------------------------------------------------------------------

Terminator = Callable[[RunningApp], bool]
"""``terminator(app)``: ask *app* to quit; ``True`` when the request was taken."""
Opener = Callable[[str], bool]
"""``opener(bundle_id)``: open the app; ``True`` when it was opened."""
Waiter = Callable[[RunningApp, float], bool]
"""``waiter(app, seconds)``: ``True`` once the app's process has ended, ``False`` at the bound."""


def _same_launch(a: float | None, b: float) -> bool:
    return isinstance(a, (int, float)) and not isinstance(a, bool) and abs(float(a) - b) < 0.001


def _read(source: Any) -> Any:
    return source() if callable(source) else source


def _judge(identity: Any, running_apps: Any, hosts: Any, panel_pid: int | None) -> tuple[RunningApp | None, AppResult | None]:
    """The fresh check before anything is sent: the app is still there, it is still the same
    process with the same launch time, it is offerable, and it hosts no session now."""
    ident = as_identity(identity)
    if ident is None:
        return None, AppResult(OUTCOME_REFUSED, refusal=REFUSAL_NOT_OFFERED,
                               message=refusal_sentence(REFUSAL_NOT_OFFERED))
    bundle_id, pid, launched = ident
    try:
        listed = _read(running_apps)
    except Exception:  # noqa: BLE001
        listed = None
    if listed is None:
        return None, AppResult(OUTCOME_FAILED, message=_MSG_NOT_CHECKED)
    apps = [app for app in listed if isinstance(app, RunningApp)]
    by_pid = [app for app in apps if app.pid == pid]
    if not by_pid:
        same = [app for app in apps if app.bundle_id == bundle_id]
        title = _clean_title(same[0].name) if same else ""
        code = REFUSAL_CHANGED if same else REFUSAL_GONE
        return None, AppResult(OUTCOME_REFUSED, title=title, refusal=code, message=refusal_sentence(code))
    app = by_pid[0]
    title = _clean_title(app.name)
    if app.bundle_id != bundle_id or not _same_launch(app.launched_at, launched):
        return None, AppResult(OUTCOME_REFUSED, title=title, refusal=REFUSAL_CHANGED,
                               message=refusal_sentence(REFUSAL_CHANGED))
    try:
        fresh_hosts = _read(hosts)
        hosts_set = None if fresh_hosts is None else frozenset(fresh_hosts)
    except Exception:  # noqa: BLE001
        hosts_set = None
    note = never_offered(app, frozenset() if hosts_set is None else hosts_set, panel_pid=panel_pid)
    if note == NOTE_HOSTS:
        return None, AppResult(OUTCOME_REFUSED, title=title, refusal=REFUSAL_HOSTS_SESSION,
                               message=refusal_sentence(REFUSAL_HOSTS_SESSION))
    if note:
        return None, AppResult(OUTCOME_REFUSED, title=title, refusal=REFUSAL_NOT_OFFERED,
                               message=refusal_sentence(REFUSAL_NOT_OFFERED))
    if hosts_set is None:
        return None, AppResult(OUTCOME_FAILED, title=title, message=_MSG_HOSTS_UNREAD)
    return app, None


def _live_hosts() -> frozenset[int] | None:
    from . import procs

    return session_hosts(procs.default_table())


def _terminator_or_none(terminator: Terminator | None) -> Terminator | None:
    if terminator is not None:
        return terminator
    if os.environ.get(NO_REVEAL_ENV):
        return None
    return _appkit_terminate


def _opener_or_none(opener: Opener | None) -> Opener | None:
    if opener is not None:
        return opener
    if os.environ.get(NO_REVEAL_ENV):
        return None
    return _open_by_bundle_id


def _ask_to_quit(app: RunningApp, use: Terminator) -> AppResult | None:
    """Send the polite quit; ``None`` when it was taken, else the failed result."""
    title = _clean_title(app.name)
    try:
        taken = use(app)
    except Exception:  # noqa: BLE001 - a broken seam must not escape into the worker
        return AppResult(OUTCOME_FAILED, title=title, message=_MSG_BROKE_OFF)
    if taken is not True:
        return AppResult(OUTCOME_FAILED, title=title, message=_MSG_NOT_TAKEN)
    return None


def _logged(verb: str, result: AppResult, log: Callable[[str], Any] | None) -> AppResult:
    if log is not None:
        try:
            log(log_line(verb, result))
        except Exception:  # noqa: BLE001 - a log that fails must not undo the answer
            pass
    return result


def quit(  # noqa: A001 - the contract's name (16.3)
    offer_identity: Any,
    *,
    running_apps: Any,
    terminator: Terminator | None = None,
    log: Callable[[str], Any] | None = None,
    hosts: Any = None,
    panel_pid: int | None = None,
) -> AppResult:
    """Ask one app to quit, politely, after a fresh check of its identity.

    *offer_identity* is ``(bundle_id, pid, launched_at)`` from the offer the person chose.
    *running_apps* is the running apps listed now, or a callable that lists them (called once,
    here). *hosts* is the set of process ids that host a session now, or a callable giving it;
    ``None`` reads the live process table. Refused when the app is gone, has another process
    or launch time, hosts a session, or is never offered. Never raises; one log line."""
    if hosts is None:
        hosts = _live_hosts
    app, refused = _judge(offer_identity, running_apps, hosts, panel_pid)
    if refused is not None:
        return _logged("quit", refused, log)
    assert app is not None
    title = _clean_title(app.name)
    use = _terminator_or_none(terminator)
    if use is None:
        return _logged("quit", AppResult(OUTCOME_SUPPRESSED, title=title, message=_MSG_SUPPRESSED), log)
    failed = _ask_to_quit(app, use)
    if failed is not None:
        return _logged("quit", failed, log)
    return _logged("quit", AppResult(OUTCOME_SENT, title=title, message=_MSG_SENT_QUIT, quit_sent=True), log)


def restart(
    offer_identity: Any,
    *,
    running_apps: Any,
    terminator: Terminator | None = None,
    opener: Opener | None = None,
    waiter: Waiter | None = None,
    log: Callable[[str], Any] | None = None,
    hosts: Any = None,
    panel_pid: int | None = None,
    wait_seconds: float = RESTART_WAIT_SECONDS,
) -> AppResult:
    """Quit one app as :func:`quit` does, wait up to *wait_seconds* for its process to end,
    and only then open it again by its bundle id. Not ended by then: nothing is opened, and
    the result says it may be asking to save. Blocks for up to the wait: call it off the
    AppKit thread and off the worker's loop. Never raises; one log line."""
    if hosts is None:
        hosts = _live_hosts
    app, refused = _judge(offer_identity, running_apps, hosts, panel_pid)
    if refused is not None:
        return _logged("restart", refused, log)
    assert app is not None
    title = _clean_title(app.name)
    use = _terminator_or_none(terminator)
    if use is None:
        return _logged("restart", AppResult(OUTCOME_SUPPRESSED, title=title, message=_MSG_SUPPRESSED), log)
    failed = _ask_to_quit(app, use)
    if failed is not None:
        return _logged("restart", failed, log)
    try:
        ended = (waiter or _wait_for_exit)(app, float(wait_seconds))
    except Exception:  # noqa: BLE001
        ended = False
    if ended is not True:
        return _logged("restart", AppResult(OUTCOME_FAILED, title=title, message=_MSG_STILL_OPEN, quit_sent=True), log)
    open_with = _opener_or_none(opener)
    if open_with is None:
        return _logged("restart", AppResult(OUTCOME_SENT, title=title, message=_MSG_REOPEN_SUPPRESSED,
                                            quit_sent=True), log)
    try:
        opened = open_with(app.bundle_id)
    except Exception:  # noqa: BLE001
        opened = False
    if opened is not True:
        return _logged("restart", AppResult(OUTCOME_FAILED, title=title, message=_MSG_NOT_REOPENED, quit_sent=True), log)
    return _logged("restart", AppResult(OUTCOME_SENT, title=title, message=_MSG_SENT_RESTART, quit_sent=True,
                                        reopened=True), log)


# -- the words in front of it (the sheet, the command line): one spelling for both -----------


def _memory(offer: Any) -> str:
    from .capacity import fmt_size

    footprint = getattr(offer, "footprint", None)
    if isinstance(footprint, bool) or not isinstance(footprint, int):
        return "Its memory was not read."
    procs = getattr(offer, "procs", 0)
    over = f" over {procs} processes" if type(procs) is int and procs > 1 else ""
    note = str(getattr(offer, "figure_note", "") or "")
    return f"It holds {fmt_size(footprint)}{over}." + (f" {note}" if note else "")


def _what_stops(offer: Any) -> str:
    key = str(getattr(offer, "key", "") or "")
    if key == "antigravity":
        return "Its windows close and its agents stop."
    if key == "container_vm":
        return ("Its containers stop. They start again afterwards only if their restart policy "
                "says so.")
    if key == "chatgpt_codex":
        return "Its windows close and any task it is running stops."
    return "Its windows close."


def sheet(offer: Any, kind: str) -> tuple[str, str, str]:
    """``(title, body, button)`` for quitting (*kind* ``quit``) or restarting one app: its
    name, its memory, what stops with it, that it may ask to save, and for a restart that it
    is opened again while whether its windows come back is the app's own setting. Built from
    the offer alone: nothing read, no path."""
    name = _clean_title(getattr(offer, "title", "")) or "this app"
    first = f"{name}: {_memory(offer)} {_what_stops(offer)}"
    if kind == "restart":
        says = (f"Restart asks {name} to quit, as its own Quit does, and forces nothing: it may ask to save "
                "first, or say no. Once it has quit, it is opened again. Whether it reopens its windows is "
                "its own setting. If it has not quit within a minute, nothing is opened.")
        return f"Restart {name}?", f"{first}\n\n{says}", "Restart"
    says = (f"Quit asks {name} to quit, as its own Quit does, and forces nothing: it may ask to save "
            "first, or say no.")
    return f"Quit {name}?", f"{first}\n\n{says}", "Quit"
