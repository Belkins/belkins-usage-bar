"""Wave 3's wiring: the tier moves, their sheets, the native Mac submenu and the queue read
(SPEC-CAPACITY 15.2, 15.4, 15.6, 15.7; widget-words "Wiring").

What these tests hold, and why each matters:

* a tier's move sends exactly the rows of that tier, each once, in a ``TrashAsk`` that allows
  that tier alone: a row of another tier that rode along can neither be named nor moved, and
  the worker's ``tier_changed`` refusal only protects the tiers the ask names;
* ``work`` goes one folder at a time, after a sheet that says what only that folder holds; an
  empty or unknown tier, and a kept row, are refused before anything is asked;
* a "no" sends nothing and writes one short line with no path; the Stop of a batch asks nothing
  (it moves nothing) and sends the job's ``trash_stop``;
* the sheets say the widget's words, from the rows alone: no path, no branch name, no other
  field, and an ignored file's name only on a single folder's sheet (15.2);
* the tail's Mac submenu says what the tab says: the answer, the memory line and the wall from
  80%, the heavy checks, idle sessions with End… only where ``can_end``, the tier groups with
  count and size (a row click shows its folder), the safe group's Move (Stop while a batch
  runs) and the low-memory notice switch; an unread figure is a word, never a zero;
* the worker reads the queue once per Capacity pass into ``UiSnapshot.queue`` and rebuilds the
  menu for it only when what it says moved.

Nothing here moves, signals or ends anything: the worker's ``submit`` is a recorder, the sheet
is injected, and the queue reader is a script. Fixtures are invented (orbit-1, agent-0007).

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_widget_wiring.py
"""

from __future__ import annotations

import os
import re
import sys
import time
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.control import StartAnother  # noqa: E402
from cc_usage_widget.heavy_queue import QueueLane, QueueState  # noqa: E402
from cc_usage_widget.worktrees import Worktree, WorktreeSnapshot  # noqa: E402
from cc_usage_widget.worktrees_job import TrashAsk  # noqa: E402

import test_capacity_ui as base  # noqa: E402
import test_control_tab as ctab  # noqa: E402

MIB = 1024**2
GIB = 1024**3
NOW = base.NOW
CANARY = "ZQ9-wirecanary"
MERGED = "clean, merged into main (as of the last fetch)"
SID = "5e550001-0000-4000-8000-00000000000a"


def _wt(n: int, tier: str, *, state: str = "merged", evidence: str = MERGED, **over: Any) -> Worktree:
    maker = "codex" if tier == "yours" else "claude_code"
    fields = dict(token=f"wt:{n:010x}", repo=f"orbit-{n % 3}", name=f"agent-{n:04x}", maker=maker, state=state,
                  evidence=evidence, tier=tier, on_branch=True, created=1_764_000_000.0 + n)
    fields.update(over)
    return Worktree(**fields)


S1 = _wt(1, "safe", size_min=300 * MIB, offered=True)
S2 = _wt(2, "safe", size_min=2 * GIB, size_partial=True, offered=True)
Y1 = _wt(3, "yours", state="unmerged", evidence="5 commits not in main")
Y2 = _wt(4, "yours", size_min=100 * MIB)
L1 = _wt(5, "local", size_min=64 * MIB, local_count=4, local_names=(".env", "shots", CANARY))
L2 = _wt(6, "local", local_count=1, local_names=(".secrets",))
W1 = _wt(7, "work", state="changes", evidence="3 uncommitted or untracked", changes=3)
W2 = _wt(8, "work", state="only_here", evidence="2 commits on no branch: only this folder holds them", changes=0,
         on_branch=False, ahead=2)
K1 = _wt(9, "", state="in_use", evidence="a session works here")
EVERY = (S1, Y1, S2, L1, W1, Y2, K1, W2, L2)


def _snap_wt(*items: Worktree, moving: tuple[int, int] | None = None, moving_tier: str | None = None) -> Any:
    """A worktree snapshot; with *moving_tier* it also carries the batch's group, as the job
    publishes it (``WorktreeSnapshot.moving_tier``, SPEC 15.4)."""
    snap = WorktreeSnapshot(read_at=NOW - 60.0, repos=3, sources=("sessions",), items=tuple(items), moving=moving)
    if moving_tier is None:
        return snap
    return replace(snap, moving_tier=moving_tier)


def _costs(message: str, n: int) -> None:
    lead = "Its branch stays" if n == 1 else "Each branch stays"
    assert (f"Two costs. {lead} reserved (it cannot be checked out in another folder) until git's record of the "
            "folder is pruned. Put back works only while this panel keeps running and nothing prunes that record."
            in message), message


@contextmanager
def _app(answer: bool) -> Iterator[tuple[Any, list[tuple[Any, Any]], list[tuple[str, str, str]]]]:
    """An app whose sheet answers *answer*, whose worker only records and whose after-menu
    deferral runs at once."""
    asked: list[tuple[str, str, str]] = []
    submitted: list[tuple[Any, Any]] = []

    def confirm(title: str, message: str, ok: str = "OK") -> bool:
        asked.append((title, message, ok))
        return answer

    app = app_mod.CCUsageWidgetApp(confirm=confirm)
    real_submit = app._worker.submit
    app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
    app._after_menu = lambda fn: fn()  # type: ignore[method-assign]
    try:
        yield app, submitted, asked
    finally:
        app._worker.submit = real_submit  # type: ignore[method-assign]
        app._running = False
        app._worker.stop(timeout=2.0)


@contextmanager
def _logged() -> Iterator[list[str]]:
    lines: list[str] = []
    real = app_mod._log
    app_mod._log = lambda line: lines.append(line)  # type: ignore[assignment]
    try:
        yield lines
    finally:
        app_mod._log = real  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 1. the handlers
# ---------------------------------------------------------------------------


def test_a_tier_move_sends_exactly_that_tiers_rows_and_allows_that_tier_alone() -> None:
    """The rows a group drew can carry others (a page of every row, a stale list): only the
    rows whose own tier is the group's are named and sent, each once, and the ask allows that
    tier alone, so the worker refuses any folder whose tier moved since."""
    with _app(True) as (app, submitted, asked):
        assert app._on_worktree_trash_tier("safe", (S1, Y1, S2, S1, K1, W1, L1)) is True
        assert app._on_worktree_trash_tier("yours", EVERY) is True
        assert app._on_worktree_trash_tier("local", EVERY) is True
        assert submitted == [
            ("worktree_trash", TrashAsk((S1.token, S2.token), allow=("safe",))),
            ("worktree_trash", TrashAsk((Y1.token, Y2.token), allow=("yours",))),
            ("worktree_trash", TrashAsk((L1.token, L2.token), allow=("local",))),
        ], submitted
        assert [a[0] for a in asked] == ["Move 2 worktrees to the Trash?"] * 3, asked
        # The worker reads what was sent with its own reader, and keeps the tier.
        for _name, ask in submitted:
            assert app_mod._worktree_trash_ask(ask) == ask, ask


def test_work_goes_one_folder_at_a_time_and_an_unknown_tier_is_refused() -> None:
    """A folder that holds work goes alone, after a sheet about it; two at once are refused
    before anything is asked. An empty, unknown or kept tier offers nothing to move."""
    with _app(True) as (app, submitted, asked):
        assert app._on_worktree_trash_tier("work", (W1, W2)) is False
        for tier in ("", "kept", "SAFE", None):
            assert app._on_worktree_trash_tier(tier, EVERY) is False, tier  # type: ignore[arg-type]
        assert app._on_worktree_trash_tier("safe", (Y1, K1, W1)) is False, "no row of the tier"
        assert submitted == [] and asked == [], (submitted, asked)
        assert app._on_worktree_trash_tier("work", (W1, S1)) is True
        # One folder's Move carries the stamp of the row that was drawn (SPEC 18.2).
        assert submitted == [("worktree_trash", TrashAsk((W1.token,), allow=("work",),
                                                         expect_created=1_764_000_007.0))], submitted
        assert asked[0][0] == "Move orbit-1 · agent-0007 to the Trash?", asked
        assert "It holds 3 uncommitted or untracked files." in asked[0][1], asked[0][1]
    # The worker's own reading drops work from a batch, so a batch that slipped through moves none.
    assert app_mod._worktree_trash_ask(TrashAsk((W1.token, W2.token), allow=("work",))) is None


def test_one_row_goes_with_its_own_tier_and_a_kept_row_is_refused() -> None:
    with _app(True) as (app, submitted, asked):
        assert app._on_worktree_trash_one(L1) is True
        assert app._on_worktree_trash_one(W2) is True
        assert app._on_worktree_trash_one(S1) is True
        assert app._on_worktree_trash_one(K1) is False and app._on_worktree_trash_one(None) is False
        assert submitted == [("worktree_trash", TrashAsk((L1.token,), allow=("local",), expect_created=1_764_000_005.0)),
                             ("worktree_trash", TrashAsk((W2.token,), allow=("work",), expect_created=1_764_000_008.0)),
                             ("worktree_trash", TrashAsk((S1.token,), allow=("safe",), expect_created=1_764_000_001.0))
                             ], submitted
        assert [a[0] for a in asked] == ["Move orbit-2 · agent-0005 to the Trash?",
                                         "Move orbit-2 · agent-0008 to the Trash?",
                                         "Move orbit-1 · agent-0001 to the Trash?"], asked
        assert "It holds 2 commits on no branch." in asked[1][1], asked[1][1]
        # A row whose creation time was not read sends None, which the move refuses as changed:
        # never the group's unstamped ask, which would move whatever now holds the token.
        assert app._on_worktree_trash_one(replace(W1, created=None)) is True
        assert submitted[-1] == ("worktree_trash", TrashAsk((W1.token,), allow=("work",), expect_created=None))
        for _name, ask in submitted:
            assert app_mod._worktree_trash_ask(ask) == ask, ask  # the worker's reader keeps the stamp


def test_a_row_with_a_token_of_another_shape_is_never_named_or_sent() -> None:
    """The handler's own guard on what reaches the worker: a row of the right tier whose token
    is not the ``wt:`` and ten hex digits :func:`worktrees.token_for` gives (a path, an upper
    case token, one too long) is neither named on the sheet nor sent; the rest of the batch is."""
    bad = (replace(S1, token="wt:/work/orbit/agent-0001", name="agent-bad1"),
           replace(S2, token="wt:00000000AB", name="agent-bad2"),
           replace(S1, token="wt:00000000010", name="agent-bad3"))
    with _app(True) as (app, submitted, asked):
        assert app._on_worktree_trash_tier("safe", (*bad, S1)) is True
        assert submitted == [("worktree_trash", TrashAsk((S1.token,), allow=("safe",), expect_created=S1.created))], submitted
        assert asked[0][0] == "Move orbit-1 · agent-0001 to the Trash?", asked
        assert "agent-bad" not in "\n".join(asked[0]), asked
        assert app._on_worktree_trash_tier("safe", bad) is False
        assert app._on_worktree_trash_one(bad[0]) is False
        assert len(submitted) == 1 and len(asked) == 1, (submitted, asked)


def test_a_no_sends_nothing_and_writes_one_short_line() -> None:
    with _logged() as lines, _app(False) as (app, submitted, asked):
        assert app._on_worktree_trash_tier("safe", EVERY) is False
        assert app._on_worktree_trash_one(W1) is False
        assert submitted == [] and len(asked) == 2, (submitted, asked)
        declined = [line for line in lines if "declined" in line]
        assert len(declined) == 2 and all(len(line) < 120 and "/" not in line for line in declined), declined


def test_the_stop_asks_nothing_and_sends_the_jobs_stop() -> None:
    """A Stop moves nothing and every folder already moved keeps its Put back, so it asks
    nothing; the worker reads its payload as the stop it is."""
    with _app(True) as (app, submitted, asked):
        assert app._on_worktree_trash_stop() is True
        assert submitted == [("worktree_trash_stop", None)] and asked == [], (submitted, asked)
    assert app_mod._worktree_tokens("worktree_trash_stop", None) == ()
    assert app_mod._worktree_tokens("worktree_trash_stop", (S1.token,)) is None


def test_the_theme_actions_carry_the_three_new_names() -> None:
    """The widget lane codes against these names. The two that ask wait for the menu to close
    (a sheet over an open menu); the stop runs at once, so the page keeps the menu open."""
    default = themes.ThemeActions()
    assert default.worktree_trash_tier("safe", (S1,)) is None
    assert default.worktree_trash_one(S1) is None and default.worktree_trash_stop() is None
    asked: list[Any] = []
    submitted: list[Any] = []
    app = app_mod.CCUsageWidgetApp(confirm=lambda *a: asked.append(a) or True)
    real_submit = app._worker.submit
    app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
    try:
        acts = app._theme_actions(base._snapshot(None))
        acts.worktree_trash_tier("safe", [S1, Y1])
        acts.worktree_trash_one(W1)
        acts.worktree_trash_stop()
        assert asked == [] and submitted == [("worktree_trash_stop", None)], (asked, submitted)
        pending = list(getattr(app, "_after_menu_pending", []))
        assert len(pending) == 2, pending
        for timer in pending:
            timer.callback(timer)
        assert [a[0] for a in asked] == ["Move orbit-1 · agent-0001 to the Trash?",
                                         "Move orbit-1 · agent-0007 to the Trash?"], asked
        assert submitted[1:] == [("worktree_trash", TrashAsk((S1.token,), allow=("safe",), expect_created=S1.created)),
                                 ("worktree_trash", TrashAsk((W1.token,), allow=("work",), expect_created=W1.created))
                                 ], submitted
    finally:
        app._worker.submit = real_submit  # type: ignore[method-assign]
        app._running = False
        app._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# 2. the sheets
# ---------------------------------------------------------------------------


def test_the_group_sheets_say_the_widget_words() -> None:
    title, message, ok = themes.worktree_trash_tier_sheet("safe", (S1, S2))
    assert (title, ok) == ("Move 2 worktrees to the Trash?", "Move 2 to Trash"), (title, ok)
    paras = message.split("\n\n")
    assert paras[:2] == [
        "They are clean and on a branch, so git keeps every commit. What goes is the folders: at least 2.3 GB, "
        "mostly caches and build output.",
        "Each folder is checked again before it moves; one that changed is kept.",
    ], paras
    _costs(message, 2)
    _title, message, _ok = themes.worktree_trash_tier_sheet("yours", (Y1, Y2))
    assert message.split("\n\n")[0] == "These 2 were made by hand or by Codex, not by Claude Code.", message
    assert "at least 100 MB, mostly caches and build output." in message, "the unsized row is left out of the sum"
    _title, message, _ok = themes.worktree_trash_tier_sheet("local", (L1, L2))
    assert message.split("\n\n")[0] == (
        "Each holds ignored files that are not caches (for example .env or screenshots). Those files exist only "
        "in these folders and go to the Trash with them."), message
    assert "mostly caches" not in message, "a local folder's ignored files are not all caches"
    for tier in ("work", "", "kept"):
        try:
            themes.worktree_trash_tier_sheet(tier, (W1,))
        except ValueError:
            continue
        raise AssertionError(f"a group sheet for {tier!r}")


def test_an_unread_size_is_said_and_never_a_zero() -> None:
    _title, message, _ok = themes.worktree_trash_tier_sheet("yours", (Y1,))
    assert ("It is clean and on a branch, so git keeps every commit. What goes is the folder, mostly caches and "
            "build output; its size is not read yet.") in message, message
    assert "0 B" not in message and " 0 " not in message


def test_the_one_folder_sheets_say_what_that_folder_holds() -> None:
    title, message, ok = themes.worktree_trash_one_sheet(W1)
    assert (title, ok) == ("Move orbit-1 · agent-0007 to the Trash?", "Move to Trash"), (title, ok)
    assert message.split("\n\n")[:2] == [
        "It holds 3 uncommitted or untracked files.",
        "They exist only in this folder and go to the Trash with it. Put back restores them until the Trash is "
        "emptied.",
    ], message
    _costs(message, 1)
    assert themes.worktree_trash_one_sheet(W2)[1].startswith("It holds 2 commits on no branch.")
    assert "could not be read" not in message, "W1's branch was read: on a branch"
    # A dirty folder is work before git is asked about its branch (15.2 line c before d). When that
    # read failed, the sheet must say so: "no commits of its own" was never read.
    _title, unread, _ok = themes.worktree_trash_one_sheet(replace(W1, on_branch=None))
    assert ("Whether its commits are on a branch could not be read: it may also hold commits only this folder "
            "keeps.") in unread.split("\n\n"), unread
    _costs(unread, 1)
    one = replace(W1, changes=1)
    assert themes.worktree_trash_one_sheet(one)[1].startswith("It holds 1 uncommitted or untracked file.")
    _title, message, _ok = themes.worktree_trash_one_sheet(L1)
    assert message.startswith(f"It holds ignored files that are not caches: .env, shots, {CANARY} and 1 more. "
                              "Those files exist only in this folder and go to the Trash with it."), message
    assert "What goes is the folder: at least 64 MB." in message and "mostly caches" not in message, message
    assert themes.worktree_trash_one_sheet(L2)[1].startswith("It holds ignored files that are not caches: .secrets.")
    assert themes.worktree_trash_one_sheet(S1)[0] == "Move orbit-1 · agent-0001 to the Trash?"
    try:
        themes.worktree_trash_one_sheet(K1)
    except ValueError:
        pass
    else:
        raise AssertionError("a sheet for a kept row")


def test_no_path_branch_or_other_field_reaches_a_sheet() -> None:
    """A canary in the token, the evidence, the refusal and the maker, and a path, a branch and
    a working folder on the row, reach no sheet: a sheet is built from the names, the counts
    and the sizes. An ignored file's name reaches a single folder's sheet and no group's."""
    extra = dict(path=f"/work/orbit/{CANARY}", branch=f"feat/{CANARY}", cwd=f"/work/{CANARY}")

    def dirty(row: Worktree) -> SimpleNamespace:
        fields = {k: getattr(row, k) for k in row.__dataclass_fields__}
        fields.update(token=f"wt:{CANARY}", evidence=f"x {CANARY}", refusal=CANARY, maker=CANARY, **extra)
        return SimpleNamespace(**fields)

    rows = [dirty(r) for r in (S1, S2, Y1, Y2, W1, W2)]
    local = dirty(replace(L1, local_names=(".env", "media/shots")))
    sheets = [themes.worktree_trash_tier_sheet("safe", rows[:2]), themes.worktree_trash_tier_sheet("yours", rows[2:4]),
              themes.worktree_trash_tier_sheet("local", (dirty(L1), dirty(L2))),
              *(themes.worktree_trash_one_sheet(r) for r in rows), themes.worktree_trash_one_sheet(local)]
    for sheet in sheets:
        text = "\n".join(sheet)
        assert CANARY not in text, sheet
        assert "/" not in text, ("a path-like text reached a sheet", sheet)
    assert CANARY in themes.worktree_trash_one_sheet(L1)[1], "the single folder's sheet names its files"


def test_the_older_sheets_keep_working() -> None:
    assert themes.worktree_trash_sheet(S1)[0] == "Move orbit-1 · agent-0001 to the Trash?"
    assert themes.worktree_trash_all_sheet((S1, S2))[2] == "Move 2 to Trash"
    assert "Nothing is deleted" in themes.worktree_trash_all_sheet((S1, S2))[1]


# ---------------------------------------------------------------------------
# 3. the tail's Mac submenu
# ---------------------------------------------------------------------------

FULL = StartAnother("no", None, ("memory_wall",),
                    "Start another: no, compressed memory is at 93% of what macOS allows, and macOS ends processes "
                    "at the limit", machine="no", quota="yes")
IDLE_CAN = replace(ctab._line(301, "pat-notes", "idle", mb=820, since=NOW - 4 * 3600), can_end=True)
IDLE_YOUNG = replace(ctab._line(302, "kite-cli", "idle", mb=640, since=NOW - 300), end_note="idle for under 15 minutes")
WORKING = ctab._line(303, "orbit-7c", "working", mb=1430, usd=11.8)
QUEUE = QueueState(True, False, "", (QueueLane("mem", None, 1, 2, (SID,)), QueueLane("cpu", None, 0, 0, ())), NOW)


def _full_snap(**wt_over: Any) -> Any:
    cap = base._cap(machine=base._machine(wall_used=93, wall_limit=100))
    room = ctab._room((WORKING, IDLE_CAN, IDLE_YOUNG), FULL)
    return replace(ctab._snap(cap, room), worktrees=_snap_wt(*EVERY, **wt_over), queue=QUEUE)


def _flat(items: Any) -> list[Any]:
    out: list[Any] = []
    for item in items:
        if item is None or not hasattr(item, "title"):
            continue
        out.append(item)
        try:
            out += _flat(list(item.values()))
        except Exception:
            pass
    return out


def _one(items: Any, prefix: str) -> Any:
    hits = [i for i in _flat(items) if str(i.title).strip().startswith(prefix)]
    assert len(hits) == 1, (prefix, [str(i.title) for i in _flat(items)])
    return hits[0]


def test_the_tail_mac_submenu_says_what_the_tab_says_in_order() -> None:
    snap = _full_snap()
    with _app(True) as (app, submitted, asked):
        items = app._capacity_items(snap, widget=True)
        top = [str(i.title).strip() for i in items if i is not None]
        # The headline and the model's sentence lead, as in every layout (SPEC 3.1, 13.7); the
        # widget's answer words are not said a second time under them.
        assert top[0].startswith("+4 · ") and top[1].startswith("Start another: no, compressed memory"), top[:4]
        assert "Full" not in top, top
        wall = next(k for k, t in enumerate(top) if t.startswith("Compressed memory"))
        assert f"{top[wall]} {top[wall + 1]}" == "Compressed memory 93% of what macOS allows", top[wall:wall + 2]
        want = ["Memory 12.0 of 16.0 GB · Swap 2.0 GB", top[wall],
                "Heavy checks  1 running, 2 waiting", "Idle sessions  2", "Can go  2", "at least 2.3 GB",
                "Move 2 to the Trash…", "Made by you or Codex  2", "at least 100 MB", "Hold local files  2",
                "at least 64 MB", "Hold work  2", "size not read", "Notify me when memory runs low"]
        at = [next((k for k, t in enumerate(top) if t == w), -1) for w in want]
        assert -1 not in at and at == sorted(at), list(zip(want, at))
        assert not [t for t in top if t.startswith("Move") and "Trash" in t and t != "Move 2 to the Trash…"], top
        # The sentence is said once.
        assert sum(1 for t in top if t.startswith("Start another")) == 1, top
        # End… only where the model offers it.
        ends = [t for t in top if t.startswith("End ")]
        assert ends == ["End pat-notes…"], ends
        titles = [str(i.title) for i in _flat(items)]
        assert not [t for t in titles if CANARY in t or ".env" in t or "shots" in t], "a local file's name in a menu"
        notify = _one(items, "Notify me when memory runs low")
        assert notify.state == 1


def test_every_action_in_the_submenu_asks_on_the_tabs_handlers() -> None:
    snap = _full_snap()
    with _app(True) as (app, submitted, asked):
        items = app._capacity_items(snap, widget=True)
        move = _one(items, "Move 2 to the Trash…")
        move.callback(move)
        end = _one(items, "End pat-notes…")
        end.callback(end)
        group = _one(items, "Hold work")
        row = next(c for c in _flat(group.values()) if str(c.title).startswith("orbit-1 · agent-0007"))
        row.callback(row)
        assert submitted == [("worktree_trash", TrashAsk((S2.token, S1.token), allow=("safe",))),
                             ("session_end", (IDLE_CAN.pid, IDLE_CAN.start_us)),
                             ("worktree_reveal", W1.token)], submitted
        assert [a[0] for a in asked] == ["Move 2 worktrees to the Trash?", "End pat-notes?"], asked
        notify = _one(items, "Notify me when memory runs low")
        notify.callback(notify)
        assert submitted[-1] == ("set_setting", ("capacity_notifications_enabled", False)), submitted[-1]


def test_a_running_batch_shows_its_progress_and_a_stop_that_asks_nothing() -> None:
    snap = _full_snap(moving=(4, 10))
    with _app(True) as (app, submitted, asked):
        items = app._capacity_items(snap, widget=True)
        top = [str(i.title).strip() for i in items if i is not None]
        assert "Moving 4 of 10" in top and "Move 2 to the Trash…" not in top, top
        stop = _one(items, "Stop")
        stop.callback(stop)
        assert submitted == [("worktree_trash_stop", None)] and asked == [], (submitted, asked)


def test_nothing_read_is_said_in_words_never_as_zero() -> None:
    snap = replace(base._snapshot(None), worktrees=_snap_wt(Y1, W1))
    with _app(False) as (app, _submitted, _asked):
        top = [str(i.title).strip() for i in app._capacity_items(snap, widget=True) if i is not None]
        assert top[:2] == ["Not read yet", "Memory not read"], top
        assert top[top.index("Made by you or Codex  1") + 1] == "size not read", top
        assert not [t for t in top if "0 B" in t], top
        assert not [t for t in top if t.startswith("Heavy checks")], "no reading, no line"


def _answer_head(app: Any, start: StartAnother) -> str:
    """The large words the native submenu leads with when it draws the answer itself."""
    snap = replace(ctab._snap(base._cap(), ctab._room((WORKING,), start)), worktrees=None)
    return str(app._mac_widget_items(snap, answer=True)[0].title).strip()


def test_the_submenu_answer_is_the_tabs_answer_for_every_verdict() -> None:
    """The Mac submenu and the Mac tab answer "can I start another" from one model
    (themes.mac_answer): a second copy in the app once said "Room for 3 more" in the menu while
    the tab said "Not now" for the same snapshot (the quota full, memory free), and wrote the
    tight case with another separator. Each verdict is checked against the words the tab draws,
    and the two that differed are written out."""
    cases = (
        StartAnother("yes", 5, machine="yes"),
        StartAnother("yes", None, machine="yes"),
        StartAnother("tight", 2, machine="tight"),
        StartAnother("no", 3, ("quota_full",), machine="yes", quota="no"),
        StartAnother("no", None, ("memory_wall",), machine="no", quota="yes"),
        StartAnother("unknown", None, machine="unknown"),
    )
    with _app(False) as (app, _submitted, _asked):
        for start in cases:
            room = ctab._room((WORKING,), start)
            assert _answer_head(app, start) == themes.mac_answer(room, base._cap()).words, start
        assert _answer_head(app, cases[3]) == "Not now", "the quota's no was drawn as room on the machine"
        assert _answer_head(app, cases[2]) == "Tight, room for 2"


def test_the_tier_groups_say_the_tabs_words_in_the_tabs_order() -> None:
    """Each group's title, plain line, rows and size come from themes.worktree_tiers, the model
    the Mac tab draws: a copy of the titles and lines in the app had already drifted from the
    tab's (the safe and work lines said other things), and its rows came in the snapshot's
    order where the tab lists them largest first (SPEC-CAPACITY 15.8). The kept rows have no
    group here."""
    snap = _full_snap()
    tiers = {g.tier: g for g in themes.worktree_tiers(snap.worktrees)}
    with _app(False) as (app, _submitted, _asked):
        lead = app._mac_widget_items(snap)
        for tier in ("safe", "yours", "local", "work"):
            group = tiers[tier]
            parent = _one(lead, f"{themes.WT_TIER_TITLES[tier]}  ")
            assert str(parent.title).strip() == f"{group.title}  {group.count}", parent.title
            children = [c for c in parent.values() if hasattr(c, "title")]
            assert str(children[0].title) == app_mod._capacity_title(themes.WT_TIER_LINES[tier]), (tier, children[0].title)
            names = [str(c.title).split("  ")[0].strip() for c in children[1:]]
            assert names == [app_mod._themes.wt_name(r) for r in group.rows], (tier, names)
        titles = [str(i.title).strip() for i in lead if i is not None]
        assert not [t for t in titles if t.startswith("Stay")], "a kept row has no group in the submenu"
        safe = [str(c.title) for c in _one(lead, "Can go").values() if hasattr(c, "title")][1:]
        assert safe[0].startswith("orbit-2 · agent-0002") and safe[1].startswith("orbit-1 · agent-0001"), \
            ("2 GB before 300 MB", safe)


def test_the_progress_and_stop_sit_under_the_group_that_moves() -> None:
    """While a batch of the yours group moves, its progress and Stop sit under that group, and
    the safe group's move is dimmed (one batch at a time): drawn under Can go, they named the
    wrong group as moving. A batch whose group is not said is shown on Can go, as the widget
    shows it; one whose group has no row left still shows its Stop, after the last group."""
    with _app(True) as (app, submitted, _asked):
        def top_of(**over: Any) -> tuple[list[str], list[Any]]:
            snap = replace(_full_snap(), worktrees=_snap_wt(*EVERY, moving=(1, 2), **over))
            lead = app._mac_widget_items(snap)
            return [str(i.title).strip() for i in lead if i is not None], lead

        top, lead = top_of(moving_tier="yours")
        at = top.index("Moving 1 of 2")
        assert top[at - 2:at] == ["Made by you or Codex  2", "at least 100 MB"] and top[at + 1] == "Stop", top
        move = _one(lead, "Move 2 to the Trash…")
        assert move.callback is None, "a second batch was offered while one runs"
        assert top.index("Move 2 to the Trash…") < top.index("Made by you or Codex  2"), top

        top, _lead = top_of(moving_tier="")
        at = top.index("Moving 1 of 2")
        assert top[at - 2:at] == ["Can go  2", "at least 2.3 GB"], top
        assert "Move 2 to the Trash…" not in top, top

        snap = replace(_full_snap(), worktrees=_snap_wt(S1, Y1, moving=(2, 2), moving_tier="local"))
        top = [str(i.title).strip() for i in app._mac_widget_items(snap) if i is not None]
        assert "Moving 2 of 2" in top and "Stop" in top, ("a batch whose group emptied lost its Stop", top)
        at = top.index("Moving 2 of 2")
        assert top[at - 2:at] == ["Made by you or Codex  1", "size not read"] and top[at + 1] == "Stop", top
        assert top.count("Stop") == 1, top
        stop = _one(app._mac_widget_items(snap), "Stop")
        stop.callback(stop)
        assert submitted == [("worktree_trash_stop", None)], submitted


def test_the_wall_line_shows_only_from_80_percent() -> None:
    with _app(False) as (app, _submitted, _asked):
        for used, shown in ((79, False), (80, True), (95, True)):
            cap = base._cap(machine=base._machine(wall_used=used, wall_limit=100))
            top = [str(i.title).strip() for i in app._capacity_items(ctab._snap(cap, None), widget=True)
                   if i is not None]
            assert any(t.startswith("Compressed memory") for t in top) is shown, (used, top)


def test_a_very_long_name_cannot_widen_the_submenu() -> None:
    """A native title wider than 270 pt widens the whole menu past the cards (review appkit-1):
    every title the widget lead adds keeps it, a tier's own rows keep the 400 pt of a group's
    submenu, and a long folder's name is what is cut, never its figure."""
    from cc_usage_widget import card_base

    long_row = replace(S1, repo="orbit-" + "M" * 120, name="agent-" + "W" * 200)
    long_idle = replace(IDLE_CAN, name="pat-" + "N" * 150, place="pat-" + "N" * 150)
    room = ctab._room((long_idle, IDLE_YOUNG), FULL)
    cap = base._cap(machine=base._machine(wall_used=95, wall_limit=100))
    snap = replace(ctab._snap(cap, room), worktrees=_snap_wt(long_row, S2, Y1, L1, W1), queue=QUEUE)
    with _app(False) as (app, _submitted, _asked):
        lead = app._mac_widget_items(snap)
        groups = [i for i in lead if i is not None and str(i.title).startswith(("Can go", "Made by", "Hold"))]
        rows = [str(c.title) for g in groups for c in g.values() if hasattr(c, "title")]
        own = [str(i.title) for i in lead if i is not None]
        wide = [(t, base._menu_width(t)) for t in own if base._menu_width(t) > card_base.MENU_TITLE_W + 0.5]
        assert not wide, wide
        assert rows and all(base._menu_width(t) <= 400.5 for t in rows), rows
        assert any(t.endswith("at least 300 MB") and "…" in t for t in rows), rows


def test_the_tail_row_opens_the_widget_submenu() -> None:
    snap = _full_snap()
    with _app(False) as (app, _submitted, _asked):
        item = app._card_tail_item(snap, {"id": "capacity", "title": "Mac", "submenu": True})
        titles = [str(c.title).strip() for c in item.values() if hasattr(c, "title")]
        assert titles[0].startswith("+4 · ") and "Notify me when memory runs low" in titles, titles[:6]
        assert "Memory 12.0 of 16.0 GB · Swap 2.0 GB" in titles, titles


# ---------------------------------------------------------------------------
# 4. the worker's queue read
# ---------------------------------------------------------------------------


class _Monitor:
    def __init__(self, snap: Any) -> None:
        self.snap = snap

    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        return self.snap


def _q(running: int, waiting: int, at: float) -> QueueState:
    return QueueState(True, False, "", (QueueLane("mem", None, running, waiting, ()),), at)


def test_the_worker_reads_the_queue_once_per_pass_and_publishes_only_a_change() -> None:
    """Read on the worker with each Capacity pass, carried by the publish Capacity makes; a
    reading that differs only in its time is stored, not published (a publish is a full menu
    rebuild); one that says something new is published; Capacity off reads nothing and clears it."""
    published: list[Any] = []
    cap = base._cap()
    worker = app_mod.BackgroundWorker(publish=published.append,
                                      snapshot=app_mod.UiSnapshot(settings=base._snapshot(None).settings),
                                      sources=(), capacity=_Monitor(cap))
    t = time.time()
    readings = [_q(1, 0, t - 3.0), _q(1, 0, t - 2.0), _q(1, 2, t - 1.0)]
    calls: list[int] = []

    def reader() -> QueueState:
        calls.append(1)
        return readings[min(len(calls), len(readings)) - 1]

    worker._queue_reader = reader
    try:
        worker._run_capacity_job()
        assert len(published) == 1 and published[-1].queue is readings[0] and published[-1].capacity is cap
        worker._run_capacity_job()
        assert len(published) == 1, "a reading that moved only in time rebuilt the menu"
        assert worker._snapshot.queue is readings[1]
        worker._run_capacity_job()
        assert len(published) == 2 and published[-1].queue is readings[2], published
        assert len(calls) == 3
        worker._queue_reader = lambda: (_ for _ in ()).throw(OSError("boom"))
        with _logged() as lines:
            worker._run_capacity_job()
        assert worker._snapshot.queue is readings[2] and lines == ["heavy queue read failed: OSError"], lines
        worker._queue_reader = reader
        worker._snapshot = replace(worker._snapshot, settings={**worker._snapshot.settings, "capacity_enabled": False})
        worker._run_capacity_job()
        assert len(calls) == 3 and published[-1].queue is None and published[-1].capacity is None
    finally:
        worker.stop(timeout=2.0)


class _Failing:
    def refresh(self, sessions: Any = (), *, force: bool = False) -> Any:
        raise RuntimeError("boom")


def test_a_queue_reading_older_than_three_capacity_intervals_is_dropped_not_left_standing() -> None:
    """The queue is read only with a Capacity pass that succeeds. While passes keep failing (or
    no monitor is wired) the last reading would stand for ever: a stale "1 running" with no
    age shown. One younger than three intervals (10 s each by default, so 30 s) stays, since a
    single failed pass is no reason to blank it; an older one is dropped and published as
    ``None``, which every surface draws as "not read". So is a reading stamped in the future
    (the clock moved back), whose age is not known; and a reader that raises keeps a reading
    only while it is young."""
    published: list[Any] = []
    for monitor in (_Failing(), None):
        worker = app_mod.BackgroundWorker(publish=published.append,
                                          snapshot=app_mod.UiSnapshot(settings=base._snapshot(None).settings),
                                          sources=(), capacity=monitor)
        try:
            with _logged():
                for age, kept in ((25.0, True), (-120.0, False), (35.0, False)):
                    reading = _q(1, 0, time.time() - age)
                    worker._snapshot = replace(worker._snapshot, queue=reading)
                    published.clear()
                    worker._run_capacity_job()
                    assert (worker._snapshot.queue is reading) is kept, (monitor, age, worker._snapshot.queue)
                    if kept:
                        assert published == [], "a young reading was published again"
                    else:
                        assert len(published) == 1 and published[-1].queue is None, (monitor, age, published)
        finally:
            worker.stop(timeout=2.0)
    # A longer interval keeps a reading longer: three of them, read from the settings.
    worker = app_mod.BackgroundWorker(publish=published.append,
                                      snapshot=app_mod.UiSnapshot(settings={**base._snapshot(None).settings,
                                                                            "capacity_interval_seconds": 30}),
                                      sources=(), capacity=_Failing())
    try:
        with _logged():
            reading = _q(1, 0, time.time() - 60.0)
            worker._snapshot = replace(worker._snapshot, queue=reading)
            worker._run_capacity_job()
            assert worker._snapshot.queue is reading, "60 s is under three 30-second intervals"
    finally:
        worker.stop(timeout=2.0)
    # The reader raises on a pass that succeeds: an old reading goes too.
    worker = app_mod.BackgroundWorker(publish=published.append,
                                      snapshot=app_mod.UiSnapshot(settings=base._snapshot(None).settings),
                                      sources=(), capacity=_Monitor(base._cap()))
    worker._queue_reader = lambda: (_ for _ in ()).throw(OSError("boom"))
    try:
        with _logged():
            worker._run_capacity_job()
            worker._snapshot = replace(worker._snapshot, queue=_q(1, 0, time.time() - 35.0))
            published.clear()
            worker._run_capacity_job()
        assert worker._snapshot.queue is None and published and published[-1].queue is None, published
    finally:
        worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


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
