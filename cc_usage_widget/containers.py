"""The containers inside the container VM, read on demand (SPEC-CAPACITY 19.3).

The Memory page's container row shows what the VM holds as one figure. When the person opens
it, the worker asks the container tool's own command line, once, what each container uses:
``docker stats --no-stream`` with a format of the name and the memory use over the limit. The
call is bounded (an absolute path found once, an argv list, never a shell, 4 s), and its answer
is parsed strictly: anything that is not the expected lines is a failed read, never an empty VM.

Measured on this Mac on 5 December 2026 (Docker Desktop, two containers running): the call takes
about 2 s and prints one line per container, ``"<name>"\\t53.55MiB / 7.65GiB``; the limit a
container without its own limit shows is the VM's memory.

A container's name is the one name this module keeps. It is shown in the submenu only: it never
reaches a log line (:func:`log_line` counts rows), a note, ``room.json`` or the ``repr`` of a row.
It is asked for as JSON so that no character of it can split a line, and every control or
format character left in it is replaced before it is kept.

The advice is one sentence, only when the containers use less than half of what the VM holds.
The panel never changes the VM (SPEC-CAPACITY 16.4): the words say where the limit is set.

Standard library only: the CLI imports it on a bare interpreter.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple, Sequence

from .capacity import fmt_size

TIMEOUT_SECONDS = 4.0
"""The call's bound. Measured: about 2 s with two containers."""

DOCKER_CANDIDATES = (
    "/usr/local/bin/docker",
    "/opt/homebrew/bin/docker",
    os.path.expanduser("~/.docker/bin/docker"),
    os.path.expanduser("~/.orbstack/bin/docker"),
    "/Applications/Docker.app/Contents/Resources/bin/docker",
    "/Applications/OrbStack.app/Contents/MacOS/xbin/docker",
)
"""Where Docker Desktop and OrbStack put the tool, in order. The panel runs under launchd with a
PATH that holds none of them, so the tool is looked for here, by absolute path, once."""

FORMAT = "{{json .Name}}\t{{.MemUsage}}"
"""The name as a JSON string (a newline in it cannot start a new line), a tab, then
``<use> / <limit>``."""

ADVICE_SHARE = 0.5
"""Advice is given when the containers use less than this share of what the VM holds."""

NAME_MAX = 64
"""A name is cut here: it is a submenu row, not a document."""

OUTPUT_MAX_CHARS = 256 * 1024
"""An answer longer than this is not the list of a Mac's containers: a failed read."""

NOTE_MISSING = "the container tool was not found"
NOTE_TIMEOUT = "the container tool did not answer in 4 s"
NOTE_FAILED = "the container tool failed"
NOTE_OTHER = "the container tool printed something else"
NOTES = frozenset({NOTE_MISSING, NOTE_TIMEOUT, NOTE_FAILED, NOTE_OTHER})
"""Every note a failed read can carry: sentences this module writes itself (E4 of the wave 7
join). The view prints the note in a tooltip, and a tool's own error text can hold a path or a
socket address, so no part of the tool's output, of an exception's message or of its type's
name is ever a note."""

_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(B|[kKMGT]i?B)")
_UNITS = {
    "B": 1,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
    "kB": 1000,
    "KB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
}


class ContainerRow(NamedTuple):
    """``(name, bytes, limit)``: a container's own name as its tool prints it, made harmless,
    the memory it uses and its limit, in bytes."""

    name: str
    bytes: int
    limit: int

    def __repr__(self) -> str:  # a row that reaches a log by accident carries no name
        return f"ContainerRow(name=<{len(self.name)} chars>, bytes={self.bytes}, limit={self.limit})"


@dataclass(frozen=True)
class ContainerRead:
    """One read. While ``ok`` is false ``rows`` is empty, ``used_bytes`` is ``None`` and
    ``note`` says why, always one of :data:`NOTES`."""

    read_at: float
    ok: bool
    rows: tuple[ContainerRow, ...]
    vm_bytes: int | None
    """What the VM holds, as the caller measured it; ``None`` when not known (then no advice)."""
    used_bytes: int | None
    advice: str
    note: str


_FOUND: list[str | None] = []
"""The tool's path, looked for once per process (``[]`` until then)."""


def find_docker(candidates: Sequence[str] = DOCKER_CANDIDATES) -> str | None:
    """The first candidate that is an executable file, looked for once and kept."""
    if _FOUND:
        return _FOUND[0]
    found = next((path for path in candidates if os.path.isfile(path) and os.access(path, os.X_OK)), None)
    _FOUND.append(found)
    return found


def _harmless(name: str) -> str:
    """*name* with every control, format, separator-line or surrogate character replaced by
    ``?``, trimmed and cut at :data:`NAME_MAX`; ``?`` when nothing is left."""
    clean = "".join("?" if unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in ("Zl", "Zp") else ch for ch in name)
    clean = clean.strip()[:NAME_MAX]
    return clean or "?"


def _size(word: str) -> int | None:
    match = _SIZE.fullmatch(word.strip())
    if match is None:
        return None
    return int(float(match.group(1)) * _UNITS[match.group(2)])


def parse(output: Any) -> tuple[ContainerRow, ...] | None:
    """Every row of the answer, or ``None`` when any non-empty line is not one: a call that
    printed something else is a failed read, never a VM with fewer containers."""
    if not isinstance(output, str) or len(output) > OUTPUT_MAX_CHARS:
        return None
    rows: list[ContainerRow] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        quoted, sep, usage = line.partition("\t")
        if not sep:
            return None
        try:
            name = json.loads(quoted)
        except ValueError:
            return None
        if not isinstance(name, str):
            return None
        used_word, slash, limit_word = usage.partition(" / ")
        if not slash:
            return None
        used, limit = _size(used_word), _size(limit_word)
        if used is None or limit is None:
            return None
        rows.append(ContainerRow(_harmless(name), used, limit))
    return tuple(rows)


def _advice(vm_bytes: int | None, used: int) -> str:
    if vm_bytes is None or vm_bytes <= 0 or not used < vm_bytes * ADVICE_SHARE:
        return ""
    return (
        f"The VM holds {fmt_size(vm_bytes)} and its containers use {fmt_size(used)}: "
        "its memory limit can be lowered in the app's own settings"
    )


CONTAINER_PRODUCTS = frozenset({"Docker Desktop", "OrbStack", "Colima / Lima"})
"""The products whose VM the container tool's ``docker stats`` lists the containers of (labels
of :data:`capacity.VM_PRODUCTS`). A bare QEMU VM holds no container the tool can list."""


def vm_bytes_for(capacity: Any) -> int | None:
    """What ONE container product's VM holds in this Capacity reading, for the advice; ``None``
    when that cannot be said (X9 of the wave 7 fix round).

    The reading's container VM group (``container_vm``) holds every runtime's VM: Docker
    Desktop's, OrbStack's, Colima's, a bare QEMU, another app's macOS VM. Compared with one
    daemon's containers, a figure for several of them would advise lowering a limit nobody
    measured. So the figure is given only when the reading is current (``ok``) and the group's
    members belong to exactly one product of :data:`CONTAINER_PRODUCTS`
    (:attr:`capacity.ToolGroup.products`); a member whose product could not be told, a second
    product, or a figure that was not read gives ``None``, and with ``None`` there is no
    advice. Both the panel and the command line ask here."""
    if capacity is None or getattr(capacity, "ok", False) is not True:
        return None
    groups = tuple(getattr(capacity, "tools", ()) or ()) + tuple(getattr(capacity, "other_apps", ()) or ())
    found = [group for group in groups if getattr(group, "key", "") == "container_vm"]
    if len(found) != 1:
        return None
    products = tuple(getattr(found[0], "products", ()) or ())
    if len(products) != 1 or products[0] not in CONTAINER_PRODUCTS:
        return None
    value = getattr(found[0], "footprint", None)
    return value if type(value) is int and value > 0 else None


def _default_runner(argv: Sequence[str], timeout: float) -> str:
    from .procs import run_ps

    return run_ps(argv, timeout)


def read(
    runner: Callable[[Sequence[str], float], str] | None = None,
    *,
    vm_bytes: int | None = None,
    timeout: float = TIMEOUT_SECONDS,
    now: float | None = None,
    docker: str | None = None,
) -> ContainerRead:
    """One bounded read. Never raises. *runner* takes ``(argv, timeout)`` and returns the
    output, raising ``subprocess.TimeoutExpired`` past *timeout* and ``OSError`` on a failure
    (the default is ``procs.run_ps``, the fork-free spawn). *docker* is the tool's path, found
    with :func:`find_docker` when not given. *vm_bytes* is what the VM holds, for the advice."""
    at = time.time() if now is None else float(now)
    vm = vm_bytes if isinstance(vm_bytes, int) and not isinstance(vm_bytes, bool) and vm_bytes > 0 else None
    tool = docker if docker is not None else find_docker()
    if not tool or not os.path.isabs(tool):
        return ContainerRead(at, False, (), vm, None, "", NOTE_MISSING)
    run = runner or _default_runner
    try:
        output = run([tool, "stats", "--no-stream", "--format", FORMAT], float(timeout))
    except subprocess.TimeoutExpired:
        return ContainerRead(at, False, (), vm, None, "", NOTE_TIMEOUT)
    except FileNotFoundError:
        return ContainerRead(at, False, (), vm, None, "", NOTE_MISSING)
    except Exception:  # noqa: BLE001 - any failure of the call is a failed read
        # Nothing of the exception: its message can quote a path, a socket or a container's
        # name, and a tool or library can name its own exception class.
        return ContainerRead(at, False, (), vm, None, "", NOTE_FAILED)
    rows = parse(output)
    if rows is None:
        return ContainerRead(at, False, (), vm, None, "", NOTE_OTHER)
    used = sum(row.bytes for row in rows)
    return ContainerRead(at, True, rows, vm, used, _advice(vm, used), "")


def log_line(result: ContainerRead) -> str:
    """The one line the worker logs for a read: counts and sizes, never a name."""
    if not result.ok:
        return f"containers: not read: {result.note}"
    used = fmt_size(result.used_bytes or 0)
    return f"containers: {len(result.rows)} read, {used} in use" + (", advice given" if result.advice else "")
