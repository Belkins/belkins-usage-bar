"""Apps, SPEC-CAPACITY 17.7: the figure beside a container app's Quit counts what that app owns.

Capacity's ``container_vm`` group holds every VM on the Mac: macOS's own Virtualization service
(which Docker Desktop and OrbStack both run), Docker's helpers, and any other runtime's VM, a
Homebrew colima or lima with its qemu among them. Quitting Docker Desktop stops Docker's VM and
nothing else, so a sheet that said "It holds 9 GB" while 3 GB of it was colima's would have the
person quit Docker for memory the quit never frees. The figure is:

* the app's own tree, every process whose executable lies inside its (outermost) bundle with
  that process's tree, and each macOS VM service whose responsible process lies inside it;
* never another runtime's VM (colima, lima, a bare qemu), whatever the group holds;
* when a VM service's owner cannot be read, what is known to be the app's, and the offer and
  its sheet say so.

Measured on 5 December 2026 on the Mac this was built for: Docker Desktop is
``Docker.app/Contents/MacOS/Docker Desktop.app``, a child of ``com.docker.backend`` (whose own
parent is launchd), and macOS named that backend as responsible for its
``com.apple.Virtualization.VirtualMachine``; the owned figure was 4.53 GiB over 11 processes,
the group's too, as no other runtime ran. Fixtures below are synthetic: invented pids, sizes,
bundle ids, and paths under ``/Applications`` and ``/opt/homebrew`` only.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_apps_vm.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never quit or open an app from a test

from cc_usage_widget import apps  # noqa: E402
from cc_usage_widget.capacity import KIND_VM, CapacitySnapshot, ToolGroup  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
VM_SERVICE = ("/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/"
              "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine")
DOCKER_APP = "/Applications/Docker.app/Contents/MacOS/Docker Desktop.app"
DOCKER = apps.RunningApp("com.example.docker", 720, 1_700_000_000.0, "Docker Desktop", DOCKER_APP)
ORB = apps.RunningApp("com.example.orbstack", 820, 1_700_000_000.0, "OrbStack", "/Applications/OrbStack.app")

# Docker: backend 700 (launchd's child, in the outer bundle) -> 710 virtualization, 720 the app;
# macOS's VM service 750 (launchd's child) that macOS holds 700 responsible for.
_DOCKER_ROWS: dict[int, dict[str, Any]] = {
    700: dict(ppid=1, footprint=300 * MIB, path="/Applications/Docker.app/Contents/MacOS/com.docker.backend"),
    710: dict(ppid=700, footprint=100 * MIB, path="/Applications/Docker.app/Contents/MacOS/com.docker.virtualization"),
    720: dict(ppid=700, footprint=200 * MIB, path=f"{DOCKER_APP}/Contents/MacOS/Docker Desktop"),
    750: dict(ppid=1, footprint=4 * GIB, path=VM_SERVICE),
}
# A Homebrew colima with its qemu, and a bare qemu: other runtimes' VMs in the same group.
_COLIMA_ROWS: dict[int, dict[str, Any]] = {
    900: dict(ppid=1, footprint=60 * MIB, path="/opt/homebrew/bin/colima"),
    901: dict(ppid=900, footprint=3 * GIB, path="/opt/homebrew/bin/qemu-system-aarch64"),
    950: dict(ppid=1, footprint=2 * GIB, path="/opt/homebrew/bin/qemu-system-x86_64"),
}
# OrbStack: helper 810 inside its bundle runs macOS's VM service 850; lima's limactl 860 runs
# another VM service 870 of its own.
_ORB_ROWS: dict[int, dict[str, Any]] = {
    820: dict(ppid=1, footprint=150 * MIB, path="/Applications/OrbStack.app/Contents/MacOS/OrbStack"),
    810: dict(ppid=1, footprint=250 * MIB, path="/Applications/OrbStack.app/Contents/MacOS/OrbStack Helper"),
    850: dict(ppid=1, footprint=3 * GIB, path=VM_SERVICE),
    860: dict(ppid=1, footprint=40 * MIB, path="/opt/homebrew/bin/limactl"),
    870: dict(ppid=1, footprint=5 * GIB, path=VM_SERVICE),
}
RESPONSIBLE = {750: 700, 850: 810, 870: 860}


def _vm_group(rows: dict[int, dict[str, Any]]) -> CapacitySnapshot:
    total = sum(int(row["footprint"]) for row in rows.values())
    group = ToolGroup(key="container_vm", label="Container VM", kind=KIND_VM, procs=len(rows), footprint=total)
    return CapacitySnapshot(sampled_at=1_700_000_000.0, tools=(group,))


def _offer(rows: dict[int, dict[str, Any]], running: tuple[apps.RunningApp, ...], **kw: Any) -> apps.AppOffer:
    got = apps.offers(_vm_group(rows), frozenset(), running, table=StaticTable(rows), **kw)
    assert len(got) == 1, got
    return got[0]


def test_docker_owns_its_backend_its_app_and_the_vm_macos_ties_to_it() -> None:
    """Docker's quit stops the backend launchd started, the app under it and the VM service
    macOS holds that backend responsible for: all of it, and the figure is whole."""
    offer = _offer(_DOCKER_ROWS, (DOCKER,), responsible_of=RESPONSIBLE.get)
    assert (offer.footprint, offer.procs, offer.figure_note) == (300 * MIB + 100 * MIB + 200 * MIB + 4 * GIB, 4, ""), offer
    assert offer.can_quit and offer.title == "Docker Desktop", offer


def test_another_runtimes_vm_beside_docker_is_not_in_its_figure() -> None:
    """A Homebrew colima, its qemu and a bare qemu sit in the same Capacity group (5 GiB more),
    and Docker's quit reaches none of them: the figure leaves them out."""
    rows = {**_DOCKER_ROWS, **_COLIMA_ROWS}
    offer = _offer(rows, (DOCKER,), responsible_of={**RESPONSIBLE, 901: 900, 950: 1}.get)
    assert (offer.footprint, offer.procs) == (300 * MIB + 100 * MIB + 200 * MIB + 4 * GIB, 4), offer
    _title, body, _button = apps.sheet(offer, "quit")
    assert "It holds 4.6 GB over 4 processes." in body, body


def test_orbstack_owns_its_helper_and_its_vm_but_not_limas() -> None:
    """OrbStack's helper inside its bundle runs one VM service; lima's limactl runs another.
    Both are macOS's own service from ``/System``: only the responsible process tells them apart."""
    offer = _offer(_ORB_ROWS, (ORB,), responsible_of=RESPONSIBLE.get)
    assert (offer.footprint, offer.procs, offer.figure_note) == (150 * MIB + 250 * MIB + 3 * GIB, 3, ""), offer


def test_a_vm_whose_owner_cannot_be_told_is_left_out_and_the_row_says_so() -> None:
    """With no way to read who runs a VM service (no reader, a reader that fails, an owner whose
    path cannot be read), the figure is what is known to be Docker's, and the offer and its
    sheet say the VM is not counted: a guess either way would be a figure nobody measured."""
    gone_owner = {750: 4242}.get
    for name, reader in (("no reader", None), ("raises", lambda _p: (_ for _ in ()).throw(OSError("x"))),
                         ("owner unread", gone_owner)):
        rows = {**_DOCKER_ROWS, 600: dict(ppid=1, footprint=900 * MIB, path="/Applications/Docker.app/x/y")}
        offer = _offer(rows, (DOCKER,), responsible_of=reader)
        assert offer.footprint == 300 * MIB + 100 * MIB + 200 * MIB + 900 * MIB, (name, offer)
        assert offer.figure_note == apps.FIGURE_NOTE_VM_UNTOLD, (name, offer)
        _title, body, _button = apps.sheet(offer, "quit")
        assert "not counted" in body and "could not tell which app runs it" in body, (name, body)


def test_a_fixture_table_gets_no_responsibility_reader_and_the_real_one_does() -> None:
    """The real reader asks macOS about real pids: beside a fixture it is never used (a fixture
    pid may be a real process's), so a fixture's VM service is untold unless a test gives one."""
    from cc_usage_widget import procs

    asked: list[int] = []
    real = procs.responsible_pid
    procs.responsible_pid = lambda pid: asked.append(pid) or RESPONSIBLE.get(pid)  # type: ignore[assignment]
    try:
        rows = {**_DOCKER_ROWS, 600: dict(ppid=1, footprint=900 * MIB, path="/Applications/Docker.app/x/y")}
        offer = _offer(rows, (DOCKER,))
    finally:
        procs.responsible_pid = real  # type: ignore[assignment]
    assert asked == [], f"the real reader was asked about fixture pids: {asked}"
    assert (offer.footprint, offer.figure_note) == (1500 * MIB, apps.FIGURE_NOTE_VM_UNTOLD), offer


def test_an_unknown_bundle_is_the_apps_own_tree_and_says_so() -> None:
    """Without a bundle path nothing can be tied to the app by place: its own tree only, said."""
    bare = apps.RunningApp("com.example.docker", 720, 1_700_000_000.0, "Docker Desktop", "")
    rows = {**_DOCKER_ROWS, 721: dict(ppid=720, footprint=GIB, path="/opt/x")}
    got = apps.offers(_vm_group(rows), frozenset(), (bare,), table=StaticTable(rows), responsible_of=RESPONSIBLE.get)
    # a bundle-less app matches no group by name: nothing is offered, and nothing guessed
    assert got and not got[0].can_quit, got
    figure, procs, note = apps._owned_usage(StaticTable(rows), bare, {720: [721], 700: [710, 720]},  # noqa: SLF001
                                            RESPONSIBLE.get)
    assert (figure, procs, note) == (200 * MIB + GIB, 2, apps.FIGURE_NOTE_VM_UNTOLD)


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
        print("ERROR: tests never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
