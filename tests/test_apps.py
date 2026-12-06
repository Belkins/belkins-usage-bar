"""Quit and Restart for the big apps (SPEC-CAPACITY 16.3): the engine in ``cc_usage_widget/apps.py``.

What each test holds, and why it matters:

* an app that hosts a live Claude Code or Codex session is never offered, whether the session
  is in the registry or only in the process table: quitting it would end someone's work;
* only groups of 1 GiB or more are offered, the largest first, each with its whole identity;
* a terminal, Finder, any part of macOS, this panel, and an app whose identity was not read
  are never offered, and the row says why;
* when the session hosts could not be read nothing is offered (unknown is not "none");
* two candidate apps for one group are told apart by ancestry, never guessed;
* the six-hour line is one point a minute, the highest of the minute, 360 at most, and an
  unread footprint adds no point;
* quit and restart check the identity again before anything is sent: a pid now held by
  another process, a changed launch time, a session that started inside it since, and an app
  never offered are refused; under the test switch with no seam nothing is sent;
* restart opens again only after the exit, and opens nothing when the app is still there;
* a quit is polite: the module holds no force quit and no signal;
* no path reaches an offer, a result or a log line.

Nothing here touches a real app: the running apps are literals, the terminator, the opener
and the waiter are recorders, and the pids are invented.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_apps.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_usage_widget import apps  # noqa: E402
from cc_usage_widget.capacity import KIND_AI, KIND_APP, KIND_VM, CapacitySnapshot, ProcLine, ToolGroup  # noqa: E402
from cc_usage_widget.procs import StaticTable  # noqa: E402

GIB = 1024**3
MIB = 1024**2
CANARY = "APPS_CANARY_9X4_do_not_leak"
HOME = f"/home/pat/{CANARY}"
LAUNCHED = 1_764_900_000.25


def _app(name: str, bundle_id: str, pid: int, *, launched: Any = LAUNCHED, path: str | None = None,
         regular: bool = True) -> apps.RunningApp:
    return apps.RunningApp(bundle_id=bundle_id, pid=pid, launched_at=launched, name=name,
                           bundle_path=path if path is not None else f"{HOME}/Applications/{name}.app", regular=regular)


ATLAS = _app("Atlas", "com.example.atlas", 700)
GRAVITY = _app("Antigravity", "com.example.antigravity", 710)
DOCKER = _app("Docker Desktop", "com.example.dockerdesktop", 720)
EDITOR = _app("Quill", "com.example.quill", 730)


def _group(key: str, footprint: int, *, label: str = "", kind: str = KIND_APP, procs: int = 5, top: int = 0) -> ToolGroup:
    return ToolGroup(key=key, label=label or key.split(":", 1)[-1], kind=kind, procs=procs, footprint=footprint,
                     top=ProcLine(pid=top, start_us=1, label="x") if top else None)


def _snap(*groups: ToolGroup, others: tuple[ToolGroup, ...] = ()) -> CapacitySnapshot:
    tools = tuple(g for g in groups if not g.key.startswith("app:"))
    rest = tuple(g for g in groups if g.key.startswith("app:")) + others
    return CapacitySnapshot(sampled_at=LAUNCHED, tools=tools, other_apps=rest)


class _Recorder:
    def __init__(self, answer: Any = True) -> None:
        self.calls: list[Any] = []
        self.answer = answer

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _by_key(offers: tuple[apps.AppOffer, ...]) -> dict[str, apps.AppOffer]:
    return {offer.key: offer for offer in offers}


# ---------------------------------------------------------------------------
# which apps are offered
# ---------------------------------------------------------------------------


def test_an_app_that_hosts_a_session_is_never_offered() -> None:
    """Quill runs a shell that runs Claude Code; Atlas runs a shell that runs the Codex CLI.
    Quitting either would end a live session with its unsaved turn, so neither is offered,
    and a session the registry knows (by pid alone) protects its app too."""
    table = StaticTable({
        730: dict(ppid=1, path=f"{HOME}/Applications/Quill.app/Contents/MacOS/Quill"),
        731: dict(ppid=730, path="/bin/zsh"),
        732: dict(ppid=731, path=f"{HOME}/.local/share/claude/versions/2.1.300"),
        700: dict(ppid=1, path=f"{HOME}/Applications/Atlas.app/Contents/MacOS/Atlas"),
        701: dict(ppid=700, path="/bin/zsh"),
        702: dict(ppid=701, path="/opt/tools/bin/codex"),
        740: dict(ppid=1, path=f"{HOME}/Applications/Lumen.app/Contents/MacOS/Lumen"),
        741: dict(ppid=740, path="/bin/zsh"),
        742: dict(ppid=741, path="/opt/tools/bin/node", argv=["node", "/opt/tools/lib/cli.js"]),
    })
    lumen = _app("Lumen", "com.example.lumen", 740)
    hosts = apps.session_hosts(table)
    assert hosts is not None and {730, 731, 700, 701, 740, 741} <= hosts, hosts
    snap = _snap(_group("app:Quill", 3 * GIB), _group("app:Atlas", 2 * GIB), _group("app:Lumen", 2 * GIB))
    offered = _by_key(apps.offers(snap, hosts, (EDITOR, ATLAS, lumen)))
    for key in ("app:Quill", "app:Atlas", "app:Lumen"):
        assert not offered[key].can_quit and not offered[key].can_restart, offered[key]
        assert offered[key].note == "A Claude Code or Codex session runs inside it.", offered[key]
    # A session only the registry knows (its process path unread) still protects its app.
    bare = StaticTable({730: dict(ppid=1), 735: dict(ppid=730)})
    assert apps.session_hosts(bare) == frozenset(), "no root is guessed from nothing"
    assert 730 in (apps.session_hosts(bare, (735,)) or ()), "the registry's pid is a root"


def test_a_parent_the_table_cannot_read_is_asked_of_the_fallback() -> None:
    """Every Terminal session runs under ``login``, a process of root's whose parent the
    kernel's table does not give (measured 5 December 2026: all 13 live chains stopped there).
    Without a second reader the app above it would look like it hosts nothing. A fixture table
    never starts ``ps``: a test must not read this Mac."""
    table = StaticTable({
        730: dict(ppid=1, path=f"{HOME}/Applications/Quill.app/Contents/MacOS/Quill"),
        731: dict(ppid=735, path="/bin/zsh"),
        732: dict(ppid=731, path=f"{HOME}/.local/share/claude/versions/2.1.300"),
    })
    assert apps.session_hosts(table) is None, "the table alone cannot read the chain up to launchd"
    hosts = apps.session_hosts(table, fallback={735: 730}.get)
    assert hosts is not None and {731, 735, 730} <= hosts, hosts
    saved = apps._ps_parents
    apps._ps_parents = lambda: (_ for _ in ()).throw(AssertionError("ps ran for a fixture table"))  # type: ignore[assignment]
    try:
        apps.session_hosts(table)
    finally:
        apps._ps_parents = saved  # type: ignore[assignment]


def test_an_ancestry_not_read_up_to_launchd_makes_the_hosts_unknown_and_quits_nothing() -> None:
    """The wave-5 second reading (F6): a live session under a helper under an editor; the table
    gives the session's parent (the helper) but neither the table nor the fallback gives the
    helper's. A chain that stops there reads as "the helper hosts it, the editor does not", and
    Quit ended the editor with the session in it. Now an ancestry that is not read all the way
    up to launchd (pid 1) makes the hosts unknown: nothing is offered (the row says not read),
    and the fresh check before Quit or Restart sends nothing."""
    table = StaticTable({
        730: dict(ppid=1, path=f"{HOME}/Applications/Quill.app/Contents/MacOS/Quill"),
        732: dict(ppid=731, path=f"{HOME}/.local/share/claude/versions/2.1.300"),
    })
    no_parent = {}.get  # the helper (731) is in neither reader
    assert apps.session_hosts(table, fallback=no_parent) is None
    snap = _snap(_group("app:Quill", 3 * GIB))
    offer = apps.offers(snap, apps.session_hosts(table, fallback=no_parent), (EDITOR,))[0]
    assert (offer.can_quit, offer.can_restart, offer.note) == (
        False, False, "The panel could not read which apps hold a session, so it offers none."), offer
    assert apps.short_note(offer.note) == "sessions not read"
    for verb in ("quit", "restart"):
        terminator, opener = _Recorder(), _Recorder()
        extra = {"opener": opener, "waiter": lambda _a, _t: True} if verb == "restart" else {}
        result = getattr(apps, verb)(EDITOR.identity, running_apps=(EDITOR,), terminator=terminator,
                                     hosts=lambda: apps.session_hosts(table, fallback=no_parent), **extra)
        assert not result.ok and terminator.calls == [] and opener.calls == [], (verb, result)
    # Every other way a link breaks before launchd is the same unknown: a parent read that
    # raises, a loop, a process its own parent, a chain past 64 links.
    loop = StaticTable({730: dict(ppid=1), 731: dict(ppid=733), 733: dict(ppid=731),
                        732: dict(ppid=731, path=f"{HOME}/.local/share/claude/versions/2.1.300")})
    assert apps.session_hosts(loop) is None, "a loop is no chain to launchd"
    own = StaticTable({731: dict(ppid=731), 732: dict(ppid=731, path=f"{HOME}/.local/share/claude/versions/2.1.300")})
    assert apps.session_hosts(own) is None, "a process its own parent is no chain to launchd"
    zero = StaticTable({730: dict(ppid=0), 732: dict(ppid=730, path=f"{HOME}/.local/share/claude/versions/2.1.300")})
    assert apps.session_hosts(zero) is None, "only launchd (pid 1) ends a chain; a parent of 0 is no answer"
    deep = StaticTable({**{n: dict(ppid=n - 1) for n in range(1001, 1080)}, 1000: dict(ppid=1),
                        1080: dict(ppid=1079, path=f"{HOME}/.local/share/claude/versions/2.1.300")})
    assert apps.session_hosts(deep) is None, "79 links: past the 64 the walk reads"
    shallow = StaticTable({**{n: dict(ppid=n - 1) for n in range(1001, 1060)}, 1000: dict(ppid=1),
                           1060: dict(ppid=1059, path=f"{HOME}/.local/share/claude/versions/2.1.300")})
    assert apps.session_hosts(shallow) == frozenset(range(1000, 1060)), "60 links are read whole"

    class _Raising(StaticTable):
        def info(self, pid: int) -> Any:
            if pid == 731:
                raise OSError("unreadable")
            return super().info(pid)

    broken = _Raising({730: dict(ppid=1), 731: dict(ppid=730),
                       732: dict(ppid=731, path=f"{HOME}/.local/share/claude/versions/2.1.300")})
    assert apps.session_hosts(broken) is None, "a parent read that raises is unread"


def test_a_registry_session_that_has_ended_does_not_blind_every_app() -> None:
    """A registry row can name a session whose process has ended since it was written: no
    reader knows the pid at all. It hosts nothing, so it is passed over, and the hosts stay
    known. A pid the table lists whose parent cannot be read is not that case (the test
    above): it is running, and its chain is unknown."""
    table = StaticTable({
        730: dict(ppid=1, path=f"{HOME}/Applications/Quill.app/Contents/MacOS/Quill"),
        731: dict(ppid=730, path="/bin/zsh"),
        732: dict(ppid=731, path=f"{HOME}/.local/share/claude/versions/2.1.300"),
    })
    assert apps.session_hosts(table, (99001,), fallback={}.get) == frozenset({730, 731})
    assert apps.session_hosts(table, (99001,), fallback={99001: 730}.get) == frozenset({730, 731})

    class _Listed(StaticTable):
        """Lists 99001 among its pids but cannot read it: running, and not readable."""

        def info(self, pid: int) -> Any:
            return None if pid == 99001 else super().info(pid)

    listed = _Listed({730: dict(ppid=1), 99001: dict(ppid=730)})
    assert apps.session_hosts(listed, (99001,), fallback={}.get) is None, "listed and running: unknown"


def test_an_idle_codex_engine_inside_an_app_is_not_a_session() -> None:
    """The Codex binary inside an app bundle is that app's own engine. Idle (no process of its
    own), it is no session, so the app can still be offered."""
    table = StaticTable({
        710: dict(ppid=1, path=f"{HOME}/Applications/Antigravity.app/Contents/MacOS/Antigravity"),
        711: dict(ppid=710, path=f"{HOME}/Applications/Antigravity.app/Contents/Resources/codex"),
    })
    assert apps.session_hosts(table) == frozenset()
    snap = _snap(_group("antigravity", 4 * GIB, kind=KIND_AI, label="Antigravity"))
    offer = apps.offers(snap, apps.session_hosts(table), (GRAVITY,))[0]
    assert offer.can_quit and offer.note == "", offer


def test_an_app_whose_codex_is_working_hosts_a_session_and_is_not_offered() -> None:
    """Seen live on 5 December 2026: ChatGPT's codex ran a second codex, which ran zsh, Python
    and MCP servers. Quitting ChatGPT then would end that Codex task, so ChatGPT hosts a
    session; the same engine with nothing under it does not (the test above)."""
    chat = _app("ChatGPT", "com.example.chatgpt", 760)
    table = StaticTable({
        760: dict(ppid=1, path=f"{HOME}/Applications/ChatGPT.app/Contents/MacOS/ChatGPT"),
        761: dict(ppid=760, path=f"{HOME}/Applications/ChatGPT.app/Contents/Resources/codex"),
        762: dict(ppid=761, path=f"{HOME}/Applications/ChatGPT.app/Contents/Resources/codex"),
        763: dict(ppid=762, path="/bin/zsh"),
    })
    hosts = apps.session_hosts(table)
    assert hosts is not None and 760 in hosts, hosts
    snap = _snap(_group("chatgpt_codex", 7 * GIB, kind=KIND_AI, label="ChatGPT / Codex", top=761))
    offer = apps.offers(snap, hosts, (chat,))[0]
    assert (offer.can_quit, offer.can_restart) == (False, False), offer
    assert offer.note == "A Claude Code or Codex session runs inside it.", offer


def test_only_groups_of_a_gibibyte_or_more_are_offered_largest_first() -> None:
    """A row the person can act on is worth the space only for an app that holds a lot: from
    1 GiB. The largest comes first, and each offer carries the whole identity the actions
    check again."""
    small = _app("Pico", "com.example.pico", 750)
    snap = _snap(_group("app:Pico", GIB - 1), _group("app:Atlas", 2 * GIB),
                 _group("antigravity", 5 * GIB, kind=KIND_AI, label="Antigravity"), _group("app:Quill", GIB))
    offers = apps.offers(snap, frozenset(), (small, ATLAS, GRAVITY, EDITOR))
    assert [offer.key for offer in offers] == ["antigravity", "app:Atlas", "app:Quill"], offers
    first = offers[0]
    assert (first.title, first.bundle_id, first.pid, first.launched_at) == (
        "Antigravity", "com.example.antigravity", 710, LAUNCHED), first
    assert first.identity == ("com.example.antigravity", 710, LAUNCHED)
    assert (first.footprint, first.procs, first.can_quit, first.can_restart) == (5 * GIB, 5, True, True)


def test_the_system_a_terminal_the_panel_and_an_unread_identity_are_never_offered() -> None:
    """Finder and the Dock keep the desktop alive; a terminal ends every shell in it; the panel
    quitting itself from its own row would end the tool; an app whose launch time was not read
    cannot be checked again before the quit, so it is never offered either."""
    finder = _app("Finder", "com.apple.finder", 760)
    system = _app("Mail", "com.example.mail", 761, path="/System/Applications/Mail.app")
    term = _app("Term", "com.googlecode.iterm2", 762)
    panel = _app("Panel", "com.example.panel", 763)
    unread = _app("Atlas", "com.example.atlas", 764, launched=None)
    no_id = _app("Quill", "", 765)
    snap = _snap(*(_group(f"app:{name}", 2 * GIB) for name in ("Finder", "Mail", "Term", "Panel", "Atlas", "Quill")))
    got = _by_key(apps.offers(snap, frozenset(), (finder, system, term, panel, unread, no_id), panel_pid=763))
    assert got["app:Finder"].note == "It is part of macOS."
    assert got["app:Mail"].note == "It is part of macOS."
    assert got["app:Term"].note == "It is a terminal: quit it yourself once its sessions are done."
    assert got["app:Panel"].note == "That is this panel."
    assert got["app:Atlas"].note == "The panel could not read which app it is."
    assert got["app:Quill"].note == "The panel could not read which app it is."
    assert not any(offer.can_quit or offer.can_restart for offer in got.values()), got
    assert all(offer.pid == 0 and offer.bundle_id == "" for offer in got.values()), "no identity to send"


def test_when_the_session_hosts_were_not_read_nothing_is_offered() -> None:
    """Unknown is not "no session": with the process table unread, an app that hosts a
    session cannot be told from one that does not, so none is offered."""
    snap = _snap(_group("app:Atlas", 3 * GIB))
    offer = apps.offers(snap, None, (ATLAS,))[0]
    assert not offer.can_quit and offer.note == "The panel could not read which apps hold a session, so it offers none."
    assert apps.session_hosts(None) is None
    unlisted = apps.offers(snap, frozenset(), None)[0]
    assert not unlisted.can_quit and unlisted.note == "The panel could not read which app it is.", unlisted


def test_two_candidate_apps_are_told_apart_by_ancestry_and_never_guessed() -> None:
    """ChatGPT and Codex are one Capacity group. The one that is an ancestor of the group's
    largest process is the one offered; when neither is, neither is guessed."""
    chat = _app("ChatGPT", "com.example.chat", 770)
    codex = _app("Codex", "com.example.codex", 780)
    group = _group("chatgpt_codex", 8 * GIB, kind=KIND_AI, label="ChatGPT / Codex", top=785)
    parents = {785: 781, 781: 780, 780: 1}
    offer = apps.offers(_snap(group), frozenset(), (chat, codex), parent_of=parents.get)[0]
    assert (offer.title, offer.pid, offer.can_quit) == ("Codex", 780, True), offer
    lost = apps.offers(_snap(group), frozenset(), (chat, codex), parent_of={785: 1}.get)[0]
    assert not lost.can_quit and lost.note == "More than one running app could be it, so the panel does not guess."


def test_the_container_vm_is_its_desktop_app_and_one_app_is_offered_on_one_row() -> None:
    """The container VM's process is a system service; its app is Docker Desktop, whose bundle
    is "Docker Desktop.app". The same app's own row then says where it is offered, so one app
    never gets two Quit buttons."""
    vm = _group("container_vm", 5 * GIB, kind=KIND_VM, label="Container VM")
    own = _group("app:Docker Desktop", 2 * GIB)
    got = _by_key(apps.offers(_snap(vm, own), frozenset(), (DOCKER,)))
    assert got["container_vm"].can_quit and got["container_vm"].title == "Docker Desktop", got
    assert not got["app:Docker Desktop"].can_quit and got["app:Docker Desktop"].note == "Its app is offered on another row."


def test_another_users_process_and_a_command_are_never_offered() -> None:
    other = ToolGroup(key="resident:900", label="postgres", kind="resident", procs=1, footprint=3 * GIB)
    gemini = _group("gemini_cli", 2 * GIB, kind=KIND_AI, label="Gemini CLI")
    got = _by_key(apps.offers(_snap(gemini, others=(other,)), frozenset(), (ATLAS,)))
    assert got["resident:900"].note == "It belongs to another user or to the system." and not got["resident:900"].can_quit
    assert got["gemini_cli"].note == "It is not an app the panel can quit." and not got["gemini_cli"].can_quit


def test_no_path_reaches_an_offer() -> None:
    snap = _snap(_group("app:Atlas", 3 * GIB))
    offers = apps.offers(snap, frozenset(), (ATLAS,))
    assert CANARY not in repr(offers) and "/" not in offers[0].title, offers
    sly = _app("Evil/Name", "com.example.evil", 790, path=f"{HOME}/Evil.app")
    named = apps.offers(_snap(_group("app:Evil", 2 * GIB)), frozenset(), (sly,))[0]
    assert "/" not in named.title, named


# ---------------------------------------------------------------------------
# the six-hour line
# ---------------------------------------------------------------------------


def test_the_history_keeps_the_highest_point_of_each_minute_for_six_hours() -> None:
    """A minute's line point is its peak, so a spike between two passes is not lost; six hours
    is 360 points and no more, in memory; an unread footprint is a gap, never a zero."""
    history = apps.AppHistory()
    base = 1_764_900_000 - 1_764_900_000 % 60
    history.record(_snap(_group("app:Atlas", 2 * GIB)), base + 5)
    history.record(_snap(_group("app:Atlas", 3 * GIB)), base + 20)
    history.record(_snap(_group("app:Atlas", 1 * GIB)), base + 50)
    assert history.snapshot()["app:Atlas"] == ((float(base), 3 * GIB),)
    for minute in range(1, 400):
        history.record(_snap(_group("app:Atlas", (minute % 7 + 1) * GIB)), base + minute * 60 + 1)
    points = history.snapshot()["app:Atlas"]
    assert len(points) == 360, len(points)
    assert points[-1][0] == float(base + 399 * 60) and points[0][0] == float(base + 40 * 60), (points[0], points[-1])
    unread = ToolGroup(key="app:Quill", label="Quill", footprint=None)  # type: ignore[arg-type]
    history.record(_snap(unread), base + 400 * 60)
    assert "app:Quill" not in history.snapshot(), "an unread footprint adds no point"
    later = base + 400 * 60 + 7 * 3600
    history.record(_snap(), later)
    assert history.snapshot() == {}, "a group gone for six hours is dropped"
    offer = apps.offers(_snap(_group("app:Atlas", 2 * GIB)), frozenset(), (ATLAS,),
                        history={"app:Atlas": ((1.0, 5), (2.0, 6))})[0]
    assert offer.history == ((1.0, 5), (2.0, 6))


# ---------------------------------------------------------------------------
# quit
# ---------------------------------------------------------------------------


def test_quit_sends_one_polite_quit_to_the_same_app_and_logs_one_line() -> None:
    term, lines = _Recorder(True), []
    result = apps.quit(ATLAS.identity, running_apps=(ATLAS, EDITOR), terminator=term, log=lines.append,
                       hosts=frozenset())
    assert result.outcome == "sent" and result.quit_sent and result.title == "Atlas", result
    assert term.calls == [(ATLAS,)], term.calls
    assert lines == ["app quit: sent Atlas"], lines
    assert result.message == "Asked to quit. It may ask to save first."


def test_quit_checks_the_identity_again_before_anything_is_sent() -> None:
    """The row was drawn a minute ago. Since then the app may have quit, restarted with a new
    process, been reopened with the same pid but a new launch time, or had a session started
    inside it: each is refused and nothing reaches the terminator."""
    cases = [
        ((EDITOR,), frozenset(), "gone"),
        ((_app("Atlas", "com.example.atlas", 701),), frozenset(), "changed"),
        ((_app("Atlas", "com.example.atlas", 700, launched=LAUNCHED + 30),), frozenset(), "changed"),
        ((_app("Other", "com.example.other", 700),), frozenset(), "changed"),
        ((ATLAS,), frozenset({700}), "hosts_session"),
        ((_app("Atlas", "com.example.atlas", 700, path="/System/Applications/Atlas.app"),), frozenset(), "not_offered"),
    ]
    for listed, hosts, code in cases:
        term, lines = _Recorder(True), []
        result = apps.quit(ATLAS.identity, running_apps=listed, terminator=term, log=lines.append, hosts=hosts)
        assert (result.outcome, result.refusal) == ("refused", code), (code, result)
        assert term.calls == [], (code, term.calls)
        assert len(lines) == 1 and lines[0].startswith(f"app quit: refused ({code})"), lines
    for bad in (None, ("com.example.atlas", 700), ("com.example.atlas", True, LAUNCHED), ("a b", 700, LAUNCHED),
                ("com.example.atlas", 1, LAUNCHED), ("com.example.atlas", 700, 0), ["com.example.atlas", 700, LAUNCHED]):
        term = _Recorder(True)
        result = apps.quit(bad, running_apps=(ATLAS,), terminator=term, hosts=frozenset())
        assert (result.outcome, result.refusal, term.calls) == ("refused", "not_offered", []), (bad, result)


def test_quit_fails_closed_when_it_cannot_look_again() -> None:
    term = _Recorder(True)
    for listed in (None, lambda: None, _Recorder(OSError(CANARY))):
        result = apps.quit(ATLAS.identity, running_apps=listed, terminator=term, hosts=frozenset())
        assert result.outcome == "failed" and CANARY not in result.message, result
    result = apps.quit(ATLAS.identity, running_apps=(ATLAS,), terminator=term, hosts=lambda: None)
    assert result.outcome == "failed" and "which apps hold a session" in result.message, result
    assert term.calls == []
    for answer in (False, None, OSError(CANARY)):
        result = apps.quit(ATLAS.identity, running_apps=(ATLAS,), terminator=_Recorder(answer), hosts=frozenset())
        assert result.outcome == "failed" and CANARY not in result.message, (answer, result)


def test_under_the_test_switch_with_no_terminator_nothing_is_sent() -> None:
    """Every test file sets the switch, and a fixture's pid may be a real process: with no
    terminator given, the real one must not run."""
    assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL")
    real = _Recorder(True)
    saved = apps._appkit_terminate
    apps._appkit_terminate = real  # type: ignore[assignment]
    try:
        result = apps.quit(ATLAS.identity, running_apps=(ATLAS,), hosts=frozenset())
        again = apps.restart(ATLAS.identity, running_apps=(ATLAS,), hosts=frozenset(), waiter=_Recorder(True))
    finally:
        apps._appkit_terminate = saved  # type: ignore[assignment]
    assert result.outcome == "suppressed" and again.outcome == "suppressed", (result, again)
    assert real.calls == [], real.calls


def test_the_module_holds_no_force_quit_and_no_signal() -> None:
    """A quit is the app's own Quit: it may ask to save, or say no. A force quit loses unsaved
    work in a browser holding 35 GB of someone's tabs, so the code must not hold one at all."""
    source = Path(apps.__file__).read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    for word in ("forceTerminate", "os.kill", "SIGKILL", "SIGTERM", "killpg", "import signal", "pkill", "killall"):
        assert word not in code, word


# ---------------------------------------------------------------------------
# restart
# ---------------------------------------------------------------------------


def test_restart_opens_again_only_after_the_app_has_quit() -> None:
    order: list[str] = []
    term = lambda app: order.append(f"quit {app.pid}") or True  # noqa: E731
    waits: list[float] = []

    def waiter(app: apps.RunningApp, seconds: float) -> bool:
        waits.append(seconds)
        order.append("waited")
        return True

    opener = lambda bundle: order.append(f"open {bundle}") or True  # noqa: E731
    lines: list[str] = []
    result = apps.restart(ATLAS.identity, running_apps=(ATLAS,), terminator=term, opener=opener, waiter=waiter,
                          log=lines.append, hosts=frozenset())
    assert order == ["quit 700", "waited", "open com.example.atlas"], order
    assert waits == [60.0], "the wait is bounded at one minute (16.3)"
    assert result.outcome == "sent" and result.reopened and lines == ["app restart: sent Atlas"], (result, lines)


def test_restart_opens_nothing_when_the_app_is_still_there() -> None:
    """The app may be asking to save: opening it again then would put a second launch on top
    of a dialog the person has not answered yet."""
    opener, lines = _Recorder(True), []
    result = apps.restart(ATLAS.identity, running_apps=(ATLAS,), terminator=_Recorder(True), opener=opener,
                          waiter=_Recorder(False), log=lines.append, hosts=frozenset())
    assert opener.calls == [] and result.outcome == "failed" and result.quit_sent, (opener.calls, result)
    assert "may be asking to save" in result.message and "Nothing was opened" in result.message, result
    refused_quit = _Recorder(False)
    waiter = _Recorder(True)
    result = apps.restart(ATLAS.identity, running_apps=(ATLAS,), terminator=refused_quit, opener=opener,
                          waiter=waiter, hosts=frozenset())
    assert result.outcome == "failed" and waiter.calls == [] and opener.calls == [], result
    result = apps.restart(ATLAS.identity, running_apps=(ATLAS,), terminator=_Recorder(True),
                          opener=_Recorder(False), waiter=_Recorder(True), hosts=frozenset())
    assert result.outcome == "failed" and "open it yourself" in result.message, result


def test_restart_under_the_test_switch_opens_nothing_without_an_opener() -> None:
    real = _Recorder(True)
    saved = apps._open_by_bundle_id
    apps._open_by_bundle_id = real  # type: ignore[assignment]
    try:
        result = apps.restart(ATLAS.identity, running_apps=(ATLAS,), terminator=_Recorder(True),
                              waiter=_Recorder(True), hosts=frozenset())
    finally:
        apps._open_by_bundle_id = saved  # type: ignore[assignment]
    assert real.calls == [] and not result.reopened, (real.calls, result)


def test_the_default_wait_reads_the_process_table_and_keeps_its_bound() -> None:
    """The command line has no run loop, so AppKit's list never moves there: the wait reads the
    kernel's table. A pid taken by a newer process counts as ended; the bound is kept."""
    clock = [0.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    starts = iter([5, 5, 5, None])
    assert apps._wait_for_exit(ATLAS, 60.0, sleep=sleep, clock=lambda: clock[0], start_of=lambda _pid: next(starts))
    starts = iter([5, 9])
    assert apps._wait_for_exit(ATLAS, 60.0, sleep=sleep, clock=lambda: clock[0], start_of=lambda _pid: next(starts))
    clock[0], sleeps[:] = 0.0, []
    assert not apps._wait_for_exit(ATLAS, 60.0, sleep=sleep, clock=lambda: clock[0], start_of=lambda _pid: 5)
    assert 60.0 <= clock[0] <= 60.5, clock


# ---------------------------------------------------------------------------
# the words
# ---------------------------------------------------------------------------


def test_the_sheets_say_what_stops_and_promise_no_windows() -> None:
    gravity = apps.offers(_snap(_group("antigravity", 3_865_470_566, kind=KIND_AI, label="Antigravity", procs=23)),
                          frozenset(), (GRAVITY,))[0]
    title, body, button = apps.sheet(gravity, "quit")
    assert (title, button) == ("Quit Antigravity?", "Quit"), title
    assert "3.6 GB over 23 processes" in body and "agents stop" in body and "may ask to save" in body, body
    vm = apps.offers(_snap(_group("container_vm", 5 * GIB, kind=KIND_VM, label="Container VM")), frozenset(), (DOCKER,))[0]
    _t, body, _b = apps.sheet(vm, "restart")
    assert "containers stop" in body and "restart policy" in body, body
    assert "opened again" in body and "its own setting" in body and "within a minute" in body, body
    plain = apps.AppOffer("app:Atlas", "Atlas", "com.example.atlas", 700, LAUNCHED, None, 3, True, True, "")
    _t, body, _b = apps.sheet(plain, "quit")
    assert "not read" in body and " 0 " not in body and "0 MB" not in body, body
    assert "Its windows close." in body


# ---------------------------------------------------------------------------
# review fixes (wave 4, lane fixa)
# ---------------------------------------------------------------------------


CHAT = _app("ChatGPT", "com.example.chatgpt", 760)


def _chat_table(app_bytes: tuple[int, int]) -> StaticTable:
    """ChatGPT (760) with one child, plus a standalone Codex CLI tree (790, 791) that Capacity
    also counts as ``chatgpt_codex`` but that is no descendant of the app, and one child of the
    app (762) whose usage cannot be read."""
    own, child = app_bytes
    return StaticTable({
        760: dict(ppid=1, footprint=own, path=f"{HOME}/Applications/ChatGPT.app/Contents/MacOS/ChatGPT"),
        761: dict(ppid=760, footprint=child),
        762: dict(ppid=760),
        790: dict(ppid=1, footprint=GIB, path="/opt/tools/bin/codex"),
        791: dict(ppid=790, footprint=GIB),
        720: dict(ppid=1, footprint=100 * MIB, path=f"{HOME}/Applications/Docker Desktop.app/Contents/MacOS/Docker"),
    })


def test_an_offers_figure_is_what_its_quit_reaches() -> None:
    """Capacity's ChatGPT / Codex group also counts every standalone Codex CLI tree, which
    quitting ChatGPT never touches. The sheet says "It holds X" and the person decides on X, so
    X is the app's own tree: its pid and every descendant. A descendant whose usage cannot be
    read adds nothing and is not counted. An app tree under 1 GiB is not offered, although its
    group is above the floor. The container VM is launched by launchd for Docker Desktop, no
    descendant of it, so its row keeps the group's figure."""
    group = _group("chatgpt_codex", 8 * GIB, kind=KIND_AI, label="ChatGPT / Codex", procs=40, top=790)
    big = apps.offers(_snap(group), frozenset(), (CHAT,), table=_chat_table((4 * GIB, 2 * GIB)))
    assert len(big) == 1 and (big[0].footprint, big[0].procs) == (6 * GIB, 2), big
    assert big[0].can_quit and big[0].title == "ChatGPT", big[0]
    _t, body, _b = apps.sheet(big[0], "quit")
    assert "6.0 GB over 2 processes" in body, body
    small = apps.offers(_snap(group), frozenset(), (CHAT,), table=_chat_table((300 * MIB, 200 * MIB)))
    assert small == (), "an app holding 500 MiB of its group's 8 GiB is not a big app"
    assert apps.offers(_snap(group), frozenset(), (CHAT,))[0].footprint == 8 * GIB, "no table: the group's figure"
    # The container VM's figure is what Docker owns (SPEC-CAPACITY 17.7, tests/test_apps_vm.py),
    # never the group's: here Docker's own tree is 100 MiB, so there is no big app to offer.
    vm = _group("container_vm", 5 * GIB, kind=KIND_VM, label="Container VM", procs=11)
    assert apps.offers(_snap(vm), frozenset(), (DOCKER,), table=_chat_table((GIB, GIB))) == ()


def test_an_app_whose_tree_cannot_be_read_is_not_offered() -> None:
    """Unknown is not zero and not the group's figure: with the table's pids unreadable, or
    not one process of the app's tree readable, the app has no figure to show or to judge."""

    class NoPids(StaticTable):
        def pids(self) -> Any:
            raise OSError(CANARY)

    group = _group("chatgpt_codex", 8 * GIB, kind=KIND_AI, label="ChatGPT / Codex")
    assert apps.offers(_snap(group), frozenset(), (CHAT,), table=NoPids({760: dict(ppid=1, footprint=6 * GIB)})) == ()
    unread = StaticTable({760: dict(ppid=1), 761: dict(ppid=760)})
    assert apps.offers(_snap(group), frozenset(), (CHAT,), table=unread) == ()


def test_restart_checks_the_identity_again_before_anything_is_sent() -> None:
    """Restart both sends a quit and opens the app again, so the fresh check binds it as it
    binds quit: an app gone, its pid changed, its launch time changed, a session started inside
    it, one never offered, and hosts that could not be read each end with the right answer, and
    nothing is quit, waited on or opened."""
    cases = [
        ((EDITOR,), frozenset(), "refused", "gone"),
        ((_app("Atlas", "com.example.atlas", 701),), frozenset(), "refused", "changed"),
        ((_app("Atlas", "com.example.atlas", 700, launched=LAUNCHED + 30),), frozenset(), "refused", "changed"),
        ((ATLAS,), frozenset({700}), "refused", "hosts_session"),
        ((_app("Atlas", "com.example.atlas", 700, path="/System/Applications/Atlas.app"),), frozenset(), "refused",
         "not_offered"),
        ((ATLAS,), lambda: None, "failed", ""),
    ]
    for listed, hosts, outcome, code in cases:
        term, waiter, opener, lines = _Recorder(True), _Recorder(True), _Recorder(True), []
        result = apps.restart(ATLAS.identity, running_apps=listed, terminator=term, opener=opener, waiter=waiter,
                              log=lines.append, hosts=hosts)
        assert (result.outcome, result.refusal) == (outcome, code), (code, result)
        assert (term.calls, waiter.calls, opener.calls) == ([], [], []), (code, term.calls, waiter.calls, opener.calls)
        assert not result.quit_sent and not result.reopened, result
        assert len(lines) == 1 and lines[0].startswith(f"app restart: {outcome}"), lines
    unread = apps.restart(ATLAS.identity, running_apps=(ATLAS,), terminator=_Recorder(True), hosts=lambda: None,
                          waiter=_Recorder(True), opener=_Recorder(True))
    assert "which apps hold a session" in unread.message, unread


def test_the_listing_reads_nothing_under_the_test_switch() -> None:
    """Every worker test that gives no reader of its own relies on this: with the switch set,
    the running apps are not listed through AppKit at all, so a test never reads this Mac."""
    assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL")
    touched: list[str] = []

    class _Fake:
        def __getattr__(self, name: str) -> Any:
            touched.append(name)
            return self

        def __call__(self, *args: Any, **kwargs: Any) -> Any:
            touched.append("call")
            return self

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *exc: Any) -> bool:
            return False

        def __iter__(self) -> Any:
            return iter(())

    saved = {name: sys.modules.get(name) for name in ("AppKit", "objc")}
    sys.modules["AppKit"] = _Fake()  # type: ignore[assignment]
    sys.modules["objc"] = _Fake()  # type: ignore[assignment]
    try:
        got = apps.list_running_apps(table=StaticTable({}))
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    assert got is None, got
    assert touched == [], f"AppKit was asked for {touched[:3]}"


def test_one_bundle_id_rule_and_one_identity_parse() -> None:
    """The engine, the worker's payload check and the opener share one rule. A bundle id with a
    trailing newline would pass a ``match`` with ``$``; a launch time of infinity is no time."""
    assert apps.valid_bundle_id("com.example.atlas") and apps.valid_bundle_id("dev.warp.Warp-Stable")
    for bad in ("com.example.atlas\n", "com.example atlas", "", ".com.example", "com/example", None, 7, "a" * 256):
        assert not apps.valid_bundle_id(bad), repr(bad)
    assert apps.as_identity(("com.example.atlas", 700, 1_764_900_000)) == ("com.example.atlas", 700, 1_764_900_000.0)
    for bad in (("com.example.atlas\n", 700, LAUNCHED), ("com.example.atlas", 700, float("inf")),
                ("com.example.atlas", 700, float("nan")), ("com.example.atlas", 700, True),
                ("com.example.atlas", 700.0, LAUNCHED), ("com.example.atlas", 700, -1.0)):
        assert apps.as_identity(bad) is None, bad
        term = _Recorder(True)
        result = apps.quit(bad, running_apps=(ATLAS,), terminator=term, hosts=frozenset())
        assert (result.refusal, term.calls) == ("not_offered", []), (bad, result)
    ran: list[Any] = []
    saved = apps.subprocess.run
    apps.subprocess.run = lambda *a, **k: ran.append(a) or SimpleNamespace(returncode=0)  # type: ignore[assignment]
    try:
        assert apps._open_by_bundle_id("com.example.atlas\n") is False
    finally:
        apps.subprocess.run = saved  # type: ignore[assignment]
    assert ran == [], "the opener never runs open for a malformed id"


def test_no_terminal_the_spec_names_is_ever_offered() -> None:
    """Quitting a terminal ends every shell in it, and a session in one need not descend from
    the app (iTerm's server is launchd's child), so ancestry cannot protect it: each terminal
    SPEC 16.5 names is refused by its bundle id, from an ordinary folder, with no session read."""
    terminals = {
        "Terminal": "com.apple.Terminal",
        "iTerm2": "com.googlecode.iterm2",
        "Warp": "dev.warp.Warp-Stable",
        "WarpPreview": "dev.warp.Warp",
        "Ghostty": "com.mitchellh.ghostty",
        "kitty": "net.kovidgoyal.kitty",
        "Alacritty": "org.alacritty",
        "WezTerm": "com.github.wez.wezterm",
    }
    for pid, (name, bundle_id) in enumerate(sorted(terminals.items()), start=800):
        term = _app(name, bundle_id, pid)
        offer = apps.offers(_snap(_group(f"app:{name}", 2 * GIB)), frozenset(), (term,))[0]
        assert not offer.can_quit and offer.note == "It is a terminal: quit it yourself once its sessions are done.", (
            name, offer)
        result = apps.quit(term.identity, running_apps=(term,), terminator=_Recorder(True), hosts=frozenset())
        assert result.refusal == "not_offered", (name, result)


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    source = Path(__file__).read_text(encoding="utf-8")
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
        print(f"ERROR: {len(orphans)} test(s) are defined in this file but were never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
