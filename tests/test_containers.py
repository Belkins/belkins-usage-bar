"""The containers inside the VM, read on demand (``cc_usage_widget.containers``, SPEC-CAPACITY 19.3).

What these tests hold, and why each matters:

* the call is the one the design names: the tool by its absolute path, an argv list (never a
  shell), ``stats --no-stream`` with the name as JSON and the memory use, and the 4 s bound;
* the answer is parsed strictly: rows with their sizes; an answer that is not the expected
  lines is a failed read, never a VM with fewer containers;
* every failure says so: a missing tool, a failed call, a call past its bound and an answer of
  another shape each give ``ok`` false, no rows, no total and a note. A timed-out read reported
  as ok would draw an empty VM;
* advice only when the containers use less than half of what the VM holds: at 49 percent the
  sentence is there, at 51 percent it is not. A wrong sentence would send a person to lower a
  limit their containers need;
* a container's name is kept only for the submenu: a name with a newline or control
  characters is made harmless, and no name reaches the log line, a note or a row's ``repr``;
* the VM's figure for the advice is one container product's VM or nothing (X9): the Capacity
  group holds every runtime's VM, and their sum compared with one daemon's containers would
  advise lowering a limit nobody measured.

The fixture's names are invented. No real tool is run.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_containers.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Sequence

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import containers  # noqa: E402
from cc_usage_widget.containers import ContainerRead, ContainerRow  # noqa: E402

TOOL = "/opt/stand-in/bin/docker"
MIB = 1024**2
GIB = 1024**3

# The shape measured on 5 December 2026 (Docker Desktop), names invented.
FIXTURE = '"orbit-7c-db"\t53.55MiB / 7.65GiB\n"pat-cache"\t719.5MiB / 7.65GiB\n'


class Runner:
    """Records each call and answers with *output*, or raises *error*."""

    def __init__(self, output: str = FIXTURE, error: BaseException | None = None) -> None:
        self.output, self.error = output, error
        self.calls: list[tuple[list[str], float]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> str:
        self.calls.append((list(argv), timeout))
        if self.error is not None:
            raise self.error
        return self.output


def _read(runner: Runner, **kw: Any) -> ContainerRead:
    kw.setdefault("docker", TOOL)
    kw.setdefault("now", 1796428800.0)
    return containers.read(runner, **kw)


def test_the_call_is_bounded_and_never_a_shell() -> None:
    """One call: the tool by its absolute path, an argv list, one sample (``--no-stream``), the
    name as JSON so no character of it can split a line, and the 4 s bound. A shell string
    would let a name or a path be read as a command."""
    runner = Runner()
    _read(runner)
    assert runner.calls == [
        ([TOOL, "stats", "--no-stream", "--format", "{{json .Name}}\t{{.MemUsage}}"], 4.0)
    ], runner.calls


def test_the_answer_is_parsed_into_rows_and_a_total() -> None:
    """Each line is a row (name, bytes, limit) in the tool's binary units; the total is their
    sum. Measured output had MiB and GiB; decimal units are read as decimal."""
    got = _read(Runner())
    assert got.ok and got.note == "", got
    assert got.rows == (
        ContainerRow("orbit-7c-db", int(53.55 * MIB), int(7.65 * GIB)),
        ContainerRow("pat-cache", int(719.5 * MIB), int(7.65 * GIB)),
    ), got.rows
    assert got.used_bytes == int(53.55 * MIB) + int(719.5 * MIB)
    assert containers.parse('"a"\t1.5kB / 2GB\n"b"\t0B / 0B\n') == (
        ContainerRow("a", 1500, 2_000_000_000),
        ContainerRow("b", 0, 0),
    )


def test_no_container_running_is_an_empty_list_that_was_read() -> None:
    """With no container the tool prints nothing: that is a read with no rows and 0 in use,
    which is true, unlike a failure."""
    got = _read(Runner(output=""))
    assert got.ok and got.rows == () and got.used_bytes == 0, got


def test_advice_below_half_and_not_above() -> None:
    """At 49 percent of what the VM holds the containers leave more than half unused: the
    sentence says both figures. At 51 percent, or with the VM's size unknown, there is none."""
    vm = 10 * GIB
    low = Runner(output=f'"orbit-7c-db"\t{0.49 * 10 * 1024:.1f}MiB / 7.65GiB\n')
    got = _read(low, vm_bytes=vm)
    assert got.advice == (
        "The VM holds 10.0 GB and its containers use 4.9 GB: its memory limit can be lowered in the app's own settings"
    ), got.advice
    high = Runner(output=f'"orbit-7c-db"\t{0.51 * 10 * 1024:.1f}MiB / 7.65GiB\n')
    assert _read(high, vm_bytes=vm).advice == ""
    assert _read(low).advice == "" and _read(low).vm_bytes is None, "advice from an unknown VM size"


def test_each_failure_is_a_failed_read_with_a_note() -> None:
    """A missing tool, a call that fails, one past its bound and one that prints something else:
    each is ``ok`` false, no rows and no total, so the row says the containers could not be
    listed instead of drawing an empty VM."""
    cases = [
        (Runner(), {"docker": ""}, "the container tool was not found"),
        (Runner(), {"docker": "docker"}, "the container tool was not found"),
        (Runner(error=FileNotFoundError(2, "gone")), {}, "the container tool was not found"),
        (Runner(error=OSError("exit 1")), {}, "the container tool failed"),
        (Runner(error=subprocess.TimeoutExpired(TOOL, 4.0)), {}, "the container tool did not answer in 4 s"),
        (Runner(output="CONTAINER ID   NAME   MEM USAGE / LIMIT\n"), {}, "the container tool printed something else"),
        (Runner(output=FIXTURE + "Error response from daemon\n"), {}, "the container tool printed something else"),
        (Runner(output='"a"\t12 parsecs / 7.65GiB\n'), {}, "the container tool printed something else"),
    ]
    for runner, kw, note in cases:
        got = _read(runner, vm_bytes=10 * GIB, **kw)
        assert (got.ok, got.rows, got.used_bytes, got.advice, got.note) == (False, (), None, "", note), (note, got)
    assert not Runner().calls


CANARY_PATH = "/work/orbit/.docker/run/zq7canary.sock"
CANARY_WORD = "Zq7canaryTool"


def test_a_failed_reads_note_is_one_of_the_modules_own_sentences() -> None:
    """E4 of the wave 7 join: the view prints the note in a tooltip, and a tool's own error
    text holds a socket address or a path (``Cannot connect to the Docker daemon at
    unix:///...``). So the note is always one of the fixed sentences this module writes: no
    part of the tool's output, of an exception's message, or of an exception's type name (a
    tool or a library can name its own exception class) reaches a field of the read, its log
    line or its repr."""
    odd_type = type(CANARY_WORD + "Error", (OSError,), {})
    failures = [
        Runner(error=OSError(f"Cannot connect to the Docker daemon at unix://{CANARY_PATH}")),
        Runner(error=subprocess.CalledProcessError(1, [TOOL, "stats"], output=CANARY_PATH, stderr=CANARY_PATH)),
        Runner(error=subprocess.TimeoutExpired([TOOL, CANARY_PATH], 4.0, output=CANARY_PATH)),
        Runner(error=FileNotFoundError(2, "No such file", CANARY_PATH)),
        Runner(error=PermissionError(13, "Permission denied", CANARY_PATH)),
        Runner(error=RuntimeError(CANARY_PATH)),
        Runner(error=odd_type(CANARY_PATH)),
        Runner(output=f"error during connect: {CANARY_PATH}: no such file\n"),
        Runner(output=f'"a"\t1MiB / 2GiB\n{CANARY_PATH}\n'),
    ]
    for runner in failures:
        got = _read(runner, vm_bytes=10 * GIB)
        assert not got.ok and got.note in containers.NOTES, (runner.error, got.note)
        blob = repr(got) + containers.log_line(got) + "".join(str(value) for value in vars(got).values())
        for canary in (CANARY_PATH, "zq7canary", CANARY_WORD):
            assert canary not in blob, (runner.error, blob)
    control = repr(ContainerRead(1.0, False, (), None, None, "", CANARY_PATH))
    assert CANARY_PATH in control, "the check can fail"
    assert containers.NOTES == frozenset({
        "the container tool was not found",
        "the container tool did not answer in 4 s",
        "the container tool failed",
        "the container tool printed something else",
    }), containers.NOTES


def test_a_hostile_name_is_made_harmless() -> None:
    """A container's name is whatever its creator wrote. A newline cannot split the answer
    (the name comes as JSON), and control characters, a line separator and an escape sequence
    are replaced before the name is kept, so a submenu row cannot be rewritten by it."""
    output = '"evil\\nline\\u001b[31mred\\u2028x\\u0007"\t1MiB / 2GiB\n' + '"' + "n" * 100 + '"\t1MiB / 2GiB\n'
    got = _read(Runner(output=output))
    assert got.ok and len(got.rows) == 2, got
    name = got.rows[0].name
    assert name == "evil?line?[31mred?x?", repr(name)
    assert all(ch.isprintable() for ch in name)
    assert got.rows[1].name == "n" * 64


def test_no_name_reaches_a_log_line_a_note_or_a_repr() -> None:
    """Names are shown in the submenu only (19.3): the line the worker logs counts rows and
    sizes, and a row or read that reaches a log by accident carries no name either."""
    got = _read(Runner(), vm_bytes=4 * GIB)
    line = containers.log_line(got)
    assert line == "containers: 2 read, 773 MB in use, advice given", line
    for text in (line, got.note, repr(got), repr(got.rows[0])):
        assert "orbit" not in text and "pat-cache" not in text, text
    failed = _read(Runner(error=OSError('Error: No such container: "orbit-7c-db"')))
    assert "orbit" not in containers.log_line(failed) and "orbit" not in failed.note, failed


def test_the_tool_is_found_by_absolute_path_once() -> None:
    """The panel runs under launchd with a PATH that holds no container tool: it is looked for
    at the paths Docker Desktop and OrbStack install to, and the answer is kept."""
    assert containers.DOCKER_CANDIDATES[-2] == "/Applications/Docker.app/Contents/Resources/bin/docker"
    assert all(os.path.isabs(path) for path in containers.DOCKER_CANDIDATES)
    saved = list(containers._FOUND)
    try:
        containers._FOUND.clear()
        assert containers.find_docker(("/nonexistent/a/docker", sys.executable)) == sys.executable
        assert containers.find_docker(("/nonexistent/b/docker",)) == sys.executable, "looked for again"
    finally:
        containers._FOUND[:] = saved


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


VM_SERVICE_PATH = ("/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/"
                   "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine")
DOCKER_BACKEND = "/Applications/Docker.app/Contents/MacOS/com.docker.backend"


def _snapshot(rows: dict[int, dict[str, Any]], responsible: dict[int, int | None] | None) -> Any:
    """One real Capacity pass over a fixture table. *responsible* stands in for macOS's answer
    to "which process is this VM service run for" (``None``: no reader at all)."""
    from cc_usage_widget import capacity, procs

    uid = os.getuid()
    table_rows = {1: {"ppid": 0, "uid": 0, "comm": "launchd", "path": "/sbin/launchd"}}
    for pid, row in rows.items():
        table_rows[pid] = {"uid": uid, "start_us": 5_000_000 + pid, "argv": [row["path"]], **row}
    host = procs.HostSample(
        ram_total=48 * GIB, free=GIB, purgeable=GIB, inactive=12 * GIB, file_backed=5 * GIB,
        compressor_occupied=GIB, compressor_stored=2 * GIB, swap_used=0, swap_total=GIB,
        pressure=procs.PRESSURE_NORMAL, load1=1.0, load5=1.0, load15=1.0, ncpu=8, cpu_idle_ticks=500,
        cpu_total_ticks=1000, thermal="nominal", disk_free=600 * GIB, disk_total=1800 * GIB)
    reader = None if responsible is None else (lambda pid: responsible.get(pid))
    engine = capacity.CapacityEngine(procs.StaticTable(table_rows, host), clock=lambda: 1_000_000.0,
                                     self_pid=1, folder_stat=lambda _p: None, responsible=reader)
    snap = engine.sample()
    assert snap.ok, snap.notes
    return snap


def _vm_group(snap: Any) -> Any:
    return next(g for g in snap.tools if g.key == "container_vm")


def test_x9_the_vm_figure_is_one_products_or_none() -> None:
    """X9: the Capacity group "Container VM" holds every runtime's VM: Docker Desktop's,
    OrbStack's, Colima's, a bare QEMU, another app's macOS VM. Compared with one daemon's
    containers, the sum of several VMs advised lowering a limit nobody measured (the reviewer's
    fixture: 2 GiB of containers beside an 8 GiB group). The figure is given only when this
    reading shows the group's processes belong to ONE container product; else None, and no
    advice. Each case is a real engine pass over a fixture table."""
    docker = {
        700: {"ppid": 1, "path": VM_SERVICE_PATH, "footprint": 6 * GIB},
        801: {"ppid": 1, "path": DOCKER_BACKEND, "footprint": 200 * MIB},
        802: {"ppid": 801, "path": "/Applications/Docker.app/Contents/MacOS/com.docker.virtualization",
              "footprint": 100 * MIB},
    }
    snap = _snapshot(docker, {700: 801})
    assert _vm_group(snap).products == ("Docker Desktop",), _vm_group(snap).products
    assert containers.vm_bytes_for(snap) == 6 * GIB + 300 * MIB
    used = '"orbit-7c-db"\t1GiB / 7.65GiB\n'
    assert _read(Runner(used), vm_bytes=containers.vm_bytes_for(snap)).advice, "one product: advice stands"

    colima = {
        900: {"ppid": 1, "path": "/opt/homebrew/bin/limactl", "footprint": 60 * MIB},
        901: {"ppid": 900, "path": "/opt/homebrew/bin/qemu-system-aarch64", "footprint": 2 * GIB},
    }
    alone = _snapshot(colima, {})
    assert _vm_group(alone).products == ("Colima / Lima",), "Lima's qemu is Colima's VM, not a second product"
    assert containers.vm_bytes_for(alone) == 2 * GIB + 60 * MIB

    both = _snapshot({**docker, **colima}, {700: 801})
    assert _vm_group(both).products == ("Colima / Lima", "Docker Desktop")
    assert containers.vm_bytes_for(both) is None, "two products: the sum is no one VM's"
    assert _read(Runner(used), vm_bytes=containers.vm_bytes_for(both)).advice == "", "no advice"

    untold = _snapshot(docker, {700: None})
    assert "" in _vm_group(untold).products and containers.vm_bytes_for(untold) is None, "an unread owner"
    no_reader = _snapshot(docker, None)
    assert containers.vm_bytes_for(no_reader) is None, "no reader: the VM's owner is not known"
    utm = {**docker, 950: {"ppid": 1, "path": "/Applications/UTM.app/Contents/MacOS/UTM", "footprint": GIB},
           951: {"ppid": 1, "path": VM_SERVICE_PATH, "footprint": 8 * GIB}}
    other_app = _snapshot(utm, {700: 801, 951: 950})
    assert containers.vm_bytes_for(other_app) is None, "another app's macOS VM is no container product's"
    qemu = _snapshot({901: {"ppid": 1, "path": "/opt/homebrew/bin/qemu-system-aarch64", "footprint": 2 * GIB}}, {})
    assert _vm_group(qemu).products == ("QEMU",) and containers.vm_bytes_for(qemu) is None, \
        "a bare QEMU holds no container the tool lists"
    from dataclasses import replace

    assert containers.vm_bytes_for(replace(snap, ok=False, stale=True)) is None, "a stale reading is not this one"
    assert containers.vm_bytes_for(None) is None


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(found: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
    declared = re.findall(r"^def (test_\w+)\(", source, flags=re.MULTILINE)
    names = {name for name, _ in found}
    return [name for name in declared if name not in names]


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
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
