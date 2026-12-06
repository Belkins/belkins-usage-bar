"""Live Codex sessions that can be proven (``SPEC-CAPACITY.md`` 19.4).

13.9 left single Codex sessions out of the room: a count of Codex processes says nothing about
which account a process works for or which thread it runs, and a guess would put one person's
work under another's name. This module draws a row only for a process whose own open files
prove it.

The join, read-only through the process table (:mod:`cc_usage_widget.procs`):

* every Codex command-line process of this user: one Capacity recognises as such
  (:func:`capacity.codex_work` is ``cli``: the binary, or a runtime running its script,
  outside an app bundle), or the same binary inside an app's bundle when the app did not
  start it (:func:`_session_process`). A runtime (node, bun, deno, python) counts only when
  the script it runs is Codex's own: ``node -e codex`` is not the Codex CLI;
* its start, its folder, its ``CODEX_HOME`` (the one environment value read here; read and
  unset means the default home, ``~/.codex``; an environment that could not be read is no
  row, :meth:`procs.ProcTable.env_lookup`) and the paths of its open files
  (:func:`procs.open_paths`);
* proven when exactly ONE open file is a rollout file under that home's ``sessions`` folder,
  named as Codex names them: ``sessions/YYYY/MM/DD/rollout-<YYYY-MM-DDTHH-MM-SS>-<uuid>.jsonl``.
  The thread id is that file name's own uuid;
* and only while the pid is still the process that was read: its info is read once more
  after its argv, home, open files and folder, and a start that moved (another process took
  the pid) is no row, the identity rule Stop uses.

Measured on the Mac this was built for (5 December 2026): the engine inside the ChatGPT app
held 4 and 15 rollout files open at once, one per thread it serves, which is why an app's
engine is never a row here, and why two open rollouts are no row: neither can be told to be
the one the person is working in. A command-line run (``codex exec``), seen that evening, held
exactly its one rollout open. On that Mac the command line is a script that runs the binary
inside the ChatGPT app's bundle, the very program the app's engine runs, so the path alone
does not tell the two apart: who started the process does (:func:`_session_process`). The
first build looked only outside app bundles and proved no session there.

What is not proven is not a row: no rollout open, two or more, a file list that could not be
read, a home that could not be read, a rollout whose name does not parse. Such a process stays
in the count of the vendor line (:mod:`cc_usage_widget.vendors`), whose tip says how many of
its processes are proven sessions.

Privacy: no path, no thread title, no prompt and no environment value leaves this module. A
row carries the folder's name (:func:`capacity.place_for`), the alias the panel's own Codex
registry gives the home, and the first thirteen characters of the thread id. The paths read are
compared and dropped. Standard library only; importable with ``claude_swap`` and ``rumps``
masked.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Mapping

from .capacity import TREE_MAX, age_words, codex_work, fmt_size, place_for

CODEX_HOME_KEY = "CODEX_HOME"
CODEX_GROUP_KEY = "chatgpt_codex"
DASH = "—"
THREAD_CHARS = 13
"""How much of the thread id a row shows (SPEC-CAPACITY 19.4, E6 of the wave 7 join): the first
8 characters and the 4 after them, with their dash. Thread ids are UUIDv7, whose first 8 are a
clock that two threads started within about 65 s share; the next 4 tell them apart. Never the
whole id."""

_ROLLOUT_PREFIX = "rollout-"
_ROLLOUT_NAME = re.compile(
    r"^rollout-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}-"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$"
)
"""A rollout as Codex writes it while a thread runs (read from the names in a Codex home's
``sessions`` folder on 5 December 2026). Finished ones are compressed to ``.jsonl.zst`` and
a few carry a second id after an underscore: either counts as a rollout open, so it can
spoil a proof, and neither proves one, since its id is not the thread's own name."""


@dataclass(frozen=True)
class CodexSession:
    """One proven Codex session as every surface draws it."""

    pid: int
    start_us: int
    """With :attr:`pid`, the process's identity."""
    place: str
    """The folder's own name (:func:`capacity.place_for`), never its path."""
    account: str
    """The alias the panel's Codex registry gives this home; ``""`` when it names none."""
    thread: str
    """The first :data:`THREAD_CHARS` characters of the thread id."""
    footprint: int | None
    """The process and its children, in bytes; ``None`` when its own memory could not be read."""
    running_for: float | None
    """Seconds since it started; ``None`` when the start could not be read."""
    text: str
    """The row as drawn: ``orbit-7c · pat · thread 019a2b3c-7d21 · 1.2 GB · 2 h``; always
    :attr:`names` + ``" · "`` + :attr:`figure`."""
    tip: str
    names: str = ""
    """The words a narrow menu may cut: place, account (or a dash) and the thread."""
    figure: str = ""
    """The words a narrow menu keeps whole: the memory and the age (a dash for each unread)."""


def default_home() -> str:
    """Where Codex keeps its home when ``CODEX_HOME`` is not set."""
    return os.path.join(os.path.expanduser("~"), ".codex")


def _forms(path: str) -> frozenset[str]:
    """*path* as written and with its links resolved: the kernel names an open file by its
    real path, while a ``CODEX_HOME`` or a registry entry may go through a link."""
    norm = os.path.normpath(path)
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        real = norm
    return frozenset((norm, real))


def _rollouts(paths: tuple[str, ...], home: str) -> list[str]:
    """The open files that are rollouts under *home*'s ``sessions`` folder."""
    prefixes = tuple(form.rstrip("/") + "/sessions/" for form in _forms(home))
    return [path for path in paths
            if path.startswith(prefixes) and os.path.basename(path).startswith(_ROLLOUT_PREFIX)]


_RUNTIME = re.compile(r"^(node|bun|deno|[Pp]ython[0-9.]*)$")
"""The runtimes a Codex command line runs under (X4 of the wave 7 fix round). Any other
executable is a session only when it is the codex binary itself."""

_CODEX_SCRIPTS = frozenset({"codex", "codex.js", "codex.mjs", "codex.cjs"})
"""The last part of the script a runtime must run to be the Codex CLI."""

_INLINE_LONG = frozenset({"--eval", "--print", "--command"})
_INLINE_SHORT = re.compile(r"^-[A-Za-z]*[cemp]$")
"""Options whose value is code or a module, not a script: ``node -e``, ``node -p``,
``python -c``, ``python -m``. A runtime started with one runs no script of Codex's."""


def _runs_codex_script(argv: Any) -> bool:
    """Whether a runtime's first argument that is not an option is Codex's own script: a path
    whose last part is in :data:`_CODEX_SCRIPTS`. Inline code before it proves nothing, and
    the word codex anywhere else in the arguments proves nothing either."""
    for word in tuple(argv)[1:]:
        word = str(word)
        if word == "--":
            continue
        if word.startswith("-"):
            if word.split("=", 1)[0] in _INLINE_LONG or _INLINE_SHORT.match(word):
                return False
            continue
        return os.path.basename(word) in _CODEX_SCRIPTS
    return False


def _bundle_root(path: str) -> str:
    """The outermost app bundle *path* lies in (``/Applications/ChatGPT.app``), or ``""``."""
    cut = path.find(".app/")
    return path[: cut + len(".app")] if cut > 0 else ""


def _session_process(argv: Any, path: str, parent_path: str | None) -> bool:
    """Whether this Codex process may be a session of its own (SPEC-CAPACITY 19.4).

    Capacity's command line is one (a ``chatgpt_codex`` root whose work is ``cli``, SPEC 16.5).
    So is the same program where an app ships it inside its bundle, when the app did not start
    it: on the build Mac the ``codex`` command is a script that runs
    ``ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex``, the binary
    the app's own engine runs. What tells them apart is who started them. The app's engine is
    the child of a process inside that same bundle; a command-line run is the child of the
    shell, terminal or tool that ran it. *parent_path* is the parent's executable: one that
    could not be read proves nothing, so such a process is no session.

    The engine's rule is asked by its public name (:func:`capacity.codex_work`), never copied.
    Where the executable is not the codex binary it must be a runtime running Codex's own
    script (:func:`_runs_codex_script`): ``node -e codex`` holding a rollout is not the CLI."""
    work = codex_work(tuple(argv), path)
    if not work:
        return False
    if os.path.basename(path) != "codex":
        return work == "cli" and bool(_RUNTIME.match(os.path.basename(path))) and _runs_codex_script(argv)
    if work == "cli":
        return True
    if work != "engine" or not parent_path:
        return False
    root = _bundle_root(path)
    return bool(root) and not (parent_path == root or parent_path.startswith(root + "/"))


def _maybe_codex(path: str) -> bool:
    """Cheap first look before the argv is read: the codex binary, or a runtime that may run it
    (:data:`_RUNTIME`, the same list :func:`_session_process` holds a runtime to). Inside an
    app bundle too: an app can ship the command line there."""
    base = os.path.basename(path)
    return "codex" in base.lower() or bool(_RUNTIME.match(base))


def _group_running(snapshot: Any) -> bool:
    for group in tuple(getattr(snapshot, "tools", ()) or ()):
        if str(getattr(group, "key", "") or "") == CODEX_GROUP_KEY:
            procs = getattr(group, "procs", 0)
            return isinstance(procs, int) and procs > 0
    return False


def _tree_footprint(table: Any, pid: int, children: Mapping[int, list[int]],
                    infos: Mapping[int, Any], me: int) -> int | None:
    """The memory of *pid* and its descendants, known only when every member that still exists
    was read (X11 of the wave 7 fix round): ``None`` when *pid*'s own could not be read, when a
    member that still runs could not be (another user's, whose memory this user cannot read,
    or one the read refused), or when the tree has more than :data:`capacity.TREE_MAX`
    members, whose sum so far is not the tree's. A member that ended between the list and its
    read (its info gone, or another start on its pid) is simply not counted."""
    usage = table.usage(pid)
    if usage is None:
        return None
    total = int(usage.footprint)
    stack = list(children.get(pid, ()))
    seen = {pid}
    while stack:
        kid = stack.pop()
        if kid in seen:
            continue
        seen.add(kid)
        if len(seen) > TREE_MAX:
            return None
        listed = infos.get(kid)
        mine = listed is not None and listed.uid == me and listed.ruid == me
        kid_usage = table.usage(kid) if mine else None
        if kid_usage is not None:
            total += int(kid_usage.footprint)
        else:
            again = table.info(kid)
            if listed is not None and again is not None and again.start_us == listed.start_us:
                return None  # it still runs and was not read: the figure is unknown
        stack.extend(children.get(kid, ()))
    return total


LOGIN_CHANGED = "changed"
LOGIN_UNDATED = "undated"
"""Why a session on the default home whose home the registry names is drawn with no account
(X19 of the wave 7 fix round): its login changed after the process started, or could not be
dated against its start."""


def _age(running_for: float) -> str:
    """The engine's words for an age, and ``<1 min`` under a minute (X17 of the wave 7 fix
    round): a session four seconds old drew ``0 min``, which reads as nothing running."""
    return "<1 min" if running_for < 60 else age_words(running_for)


def _words(place: str, account: str, named_default: bool, thread: str,
           footprint: int | None, running_for: float | None,
           login: str = "") -> tuple[str, str, str, str]:
    """``(text, tip, names, figure)``. A native submenu row is (names, figure): when it is too
    wide the names are cut first and the figure is kept whole (E5 of the wave 7 join)."""
    size = DASH if footprint is None else fmt_size(footprint)
    age = DASH if running_for is None else _age(running_for)
    names = " · ".join((place, account or DASH, f"thread {thread}"))
    figure = " · ".join((size, age))
    text = f"{names} · {figure}"
    if account:
        who = f"signed in as {account}"
    elif login == LOGIN_CHANGED:
        who = ("on the default Codex home, whose account is not known: the default Codex login "
               "changed after it started")
    elif login == LOGIN_UNDATED:
        who = ("on the default Codex home, whose account is not known: the default Codex login "
               "could not be dated")
    elif named_default:
        who = "on the default Codex home, whose account the panel's registry does not name"
    else:
        who = "on a Codex home the panel's registry does not name"
    memory = ("its memory, with its children's, was not read" if footprint is None
              else f"it holds {size} with its children")
    running = "its start was not read" if running_for is None else f"it has run for {age}"
    tip = (f"A Codex session in {place}, {who}, on thread {thread}: proven by the one session "
           f"file it holds open; {memory}, and {running}.")
    return text, tip, names, figure


def read(table: Any, capacity: Any, accounts: Mapping[str, str] | None, *, now: float,
         home: str | None = None, uid: int | None = None,
         default_login_at: float | None = None) -> tuple[CodexSession, ...]:
    """The proven Codex sessions of this user, oldest first. Never raises.

    *table* is a :class:`procs.ProcTable`; *capacity* the Capacity reading the caller judged
    current, else ``None``: with no current reading, or one that holds no running Codex
    process, nothing is read and nothing is claimed (the file lists are read only while Codex
    runs). *accounts* maps a Codex home's path to the alias the panel's registry gives it
    (:func:`codex_accounts.home_aliases`); a home it does not name gets ``""``. *home* is the
    default home (:func:`default_home` when ``None``), *uid* this user (the process's own).

    *default_login_at* is when the default home's login last changed
    (:func:`codex_accounts.default_login_changed_at`). A Codex switch rewrites that login, so
    the alias the registry gives the default home names a session there only when this time
    is known and is not after the process's start; otherwise its account is ``""`` and its
    tip says why (X19 of the wave 7 fix round). A home of its own (``CODEX_HOME``) keeps its
    alias: that login is the home's.

    Two processes that prove the same rollout (a launcher and the binary it runs, should both
    hold it) are one session: the row is the earlier one's, whose memory holds the other's."""
    return read_checked(table, capacity, accounts, now=now, home=home, uid=uid,
                        default_login_at=default_login_at)[0]


def read_checked(table: Any, capacity: Any, accounts: Mapping[str, str] | None, *, now: float,
                 home: str | None = None, uid: int | None = None,
                 default_login_at: float | None = None) -> tuple[tuple[CodexSession, ...], str]:
    """``(rows, error)``: :func:`read`'s rows, and the type name of the error that ended the
    read, ``""`` when none. Never raises: a reader of the room never breaks the pass, but a
    failure inside it is no longer silent (X18 of the wave 7 fix round), so the worker can log
    one line per failing streak. The type's name only, never its message, which can quote a
    path."""
    try:
        return _read(table, capacity, accounts, now=now, home=home, uid=uid,
                     default_login_at=default_login_at), ""
    except Exception as exc:  # noqa: BLE001 - a reader of the room never breaks the pass
        return (), type(exc).__name__


def _same(table: Any, pid: int, start_us: int) -> bool:
    """Whether *pid* is still the process that started at *start_us* (the identity rule Stop
    uses): another process can take a pid between two reads of it."""
    again = table.info(pid)
    return again is not None and again.start_us == start_us


def _read(table: Any, capacity: Any, accounts: Mapping[str, str] | None, *, now: float,
          home: str | None, uid: int | None, default_login_at: float | None) -> tuple[CodexSession, ...]:
    if table is None or capacity is None or getattr(capacity, "ok", True) is not True:
        return ()
    if not _group_running(capacity):
        return ()
    me = os.getuid() if uid is None else int(uid)
    base_home = default_home() if home is None else str(home)
    aliases: dict[str, str] = {}
    for key, alias in dict(accounts or {}).items():
        for form in _forms(str(key)):
            aliases[form] = str(alias or "")
    lister = getattr(table, "open_paths", None)
    env_lookup = getattr(table, "env_lookup", None)
    infos = {}
    children: dict[int, list[int]] = {}
    for pid in tuple(table.pids()):
        info = table.info(pid)
        if info is None:
            continue
        infos[pid] = info
        children.setdefault(info.ppid, []).append(pid)

    proven: dict[str, list[tuple[int, int, str, str, bool, str | None]]] = {}
    for pid, info in infos.items():
        if info.uid != me or info.ruid != me:
            continue
        path = table.path(pid) or ""
        if not _maybe_codex(path):
            continue
        argv = table.argv(pid)
        if argv is None or not _session_process(argv, path, table.path(info.ppid)):
            continue  # an argv that cannot be read cannot be recognised, nor its home read
        if env_lookup is None:
            continue  # a table that cannot tell "not set" from "not read" places no home
        was_read, value = env_lookup(pid, CODEX_HOME_KEY)
        if not was_read:
            continue  # an environment that was not read is no home, never the default one
        if value is None:
            codex_home, named_default = base_home, True
        elif value and os.path.isabs(value):
            codex_home, named_default = value, False
        else:
            continue  # empty or relative: a home that cannot be placed is not read
        if not named_default and _forms(codex_home) & _forms(base_home):
            named_default = True  # CODEX_HOME set to the default home is the default home
        if lister is None:
            continue
        opened = lister(pid)
        if opened is None:
            continue  # unreadable: never "holds no rollout"
        found = _rollouts(tuple(opened), codex_home)
        if len(found) != 1:
            continue
        match = _ROLLOUT_NAME.match(os.path.basename(found[0]))
        if match is None:
            continue
        cwd = table.cwd(pid)
        account = ""
        for form in _forms(codex_home):
            if form in aliases:
                account = aliases[form]
                break
        proven.setdefault(found[0], []).append(
            (info.start_us, pid, match.group(1)[:THREAD_CHARS], account, named_default, cwd))

    rows: list[CodexSession] = []
    for claims in proven.values():
        claim, footprint = None, None
        for candidate in sorted(claims, key=lambda item: item[:2]):
            footprint = _tree_footprint(table, candidate[1], children, infos, me)
            # Read once more after its argv, home, open files, folder and memory: another
            # process can take a pid between two reads, and its folder would be drawn under the
            # first one's start. Not the process that was read is no row (the identity rule
            # Stop uses); the next process proving the same rollout may stand instead.
            if _same(table, candidate[1], candidate[0]):
                claim = candidate
                break
        if claim is None:
            continue
        start_us, pid, thread, account, named_default, cwd = claim
        running_for = (max(0.0, float(now) - start_us / 1_000_000) if start_us > 0 else None)
        login = ""
        if named_default and account:
            if default_login_at is None or start_us <= 0:
                account, login = "", LOGIN_UNDATED
            elif float(default_login_at) > start_us / 1_000_000:
                account, login = "", LOGIN_CHANGED
        place = place_for(cwd)
        text, tip, names, figure = _words(place, account, named_default, thread, footprint, running_for, login)
        rows.append(CodexSession(pid=pid, start_us=start_us, place=place, account=account, thread=thread,
                                 footprint=footprint, running_for=running_for, text=text, tip=tip,
                                 names=names, figure=figure))
    rows.sort(key=lambda row: (row.start_us, row.pid))
    return tuple(rows)
