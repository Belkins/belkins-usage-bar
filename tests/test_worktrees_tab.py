"""Worktrees in the Mac tab and the native menus (SPEC-CAPACITY 14.3, 14.5, 14.7, 14.8).

What these tests hold, and why each matters:

* the view leads with what could be lost (only here, then changes, then unmerged), each with
  its count and its oldest age, then Can go, then In the Trash, then the rest on one quiet line:
  on this Mac 220 worktrees held work and none could go (red team K4), so a view that led with
  space to free would hide the risk and invite loosening the rule;
* sizes say "at least X in these folders, released when you empty the Trash, possibly less",
  never "frees", and a figure that was not read is said in words, never drawn as zero; a failed
  read, no snapshot and an empty list each say so;
* an offered row's Move asks and then sends exactly its token, and a no sends nothing; the
  button over every offered row sends exactly the offered tokens and never a kept one; Put back
  sends its token; a row of a group's submenu reveals its folder through the worker and asks
  nothing: the worker judges each folder again, but only for the tokens it is given;
* the sheets name each repository and folder, why they qualify, that nothing is deleted and the
  two costs (the branch stays reserved; Put back only while the panel runs and nothing prunes),
  and nothing else of the row;
* the bar under Card A switches Sessions and Worktrees with its own state, draws only while a
  snapshot exists, keeps the Sessions side as it was, and every state fits 760 pt with the
  143 pt every tab shows; a very long folder name cannot widen the menu; the default title and
  the menus without a snapshot are unchanged.

Fixtures are literals with invented names (orbit-7c, agent-3f2c): no real repository, no path.
Nothing here moves anything: the worker's ``submit`` is a recorder and the sheet is injected.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees_tab.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from contextlib import contextmanager
from dataclasses import fields, make_dataclass, replace
from pathlib import Path
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import card_base  # noqa: E402
from cc_usage_widget import themes  # noqa: E402
from cc_usage_widget.app import UiSnapshot  # noqa: E402
from cc_usage_widget.themes import belkins as belkins_theme  # noqa: E402
from cc_usage_widget.worktrees import TrashedWorktree, Worktree, WorktreeSnapshot  # noqa: E402

import test_capacity_ui as base  # noqa: E402
import test_control_tab as ctab  # noqa: E402

MIB = 1024**2
GIB = 1024**3
NOW = base.NOW
READ_AT = NOW - 120.0
CANARY = "ZQ9-wtcanary"

MERGED = "clean, merged into main (as of the last fetch)"

# ---------------------------------------------------------------------------
# fixtures: literals, invented names, no path anywhere
# ---------------------------------------------------------------------------


def _wt(n: int, state: str, evidence: str, *, repo: str = "", name: str = "", maker: str = "claude_code",
        **over: Any) -> Worktree:
    return Worktree(token=f"wt:{n:010x}", repo=repo or f"orbit-{n % 5}", name=name or f"agent-{n:04x}",
                    maker=maker, state=state, evidence=evidence, **over)


ONLY = _wt(1, "only_here", "2 commits on no branch: only this folder holds them", age_seconds=12 * 86400.0,
           tier="work")
CHANGES = _wt(2, "changes", "3 uncommitted or untracked", age_seconds=40 * 86400.0, tier="work", size_min=40 * MIB)
CHANGES2 = _wt(3, "changes", "1 uncommitted or untracked", age_seconds=2 * 3600.0 + 60, tier="work")
UNMERGED = _wt(4, "unmerged", "5 commits not in main", age_seconds=90 * 86400.0)
GO1 = _wt(5, "merged", MERGED, repo="orbit-7c", name="agent-3f2c", offered=True, size_min=300 * MIB, tier="safe")
GO2 = _wt(6, "merged", MERGED, repo="vega-ui", name="agent-91aa", offered=True, size_min=2 * GIB,
          size_partial=True, tier="safe")
KEPT = _wt(7, "merged", MERGED, refusal="ignored_files", tier="local", local_names=(".env", "shots"),
           local_count=2, size_min=50 * MIB)
OTHER = _wt(8, "merged", MERGED, maker="unknown", tier="yours", size_min=70 * MIB)
GONE = _wt(9, "gone", "git still lists it; the folder is gone")
INUSE = _wt(10, "in_use", "a session works here")
TRASHED = TrashedWorktree("wt:00000000aa", "orbit-7c", "agent-0bad", READ_AT - 600.0)


def _snap_wt(*items: Worktree, trashed: tuple[TrashedWorktree, ...] = (), partial: bool = False,
             notes: tuple[str, ...] = (), repos: int = 3, ok: bool = True) -> WorktreeSnapshot:
    return WorktreeSnapshot(read_at=READ_AT, ok=ok, repos=repos, sources=("sessions", "processes", "codex"),
                            items=tuple(items), trashed=trashed, partial=partial, notes=notes)


MIXED = _snap_wt(UNMERGED, CHANGES, ONLY, CHANGES2, GO1, GO2, KEPT, OTHER, GONE, INUSE, trashed=(TRASHED,))


def test_the_header_says_how_many_repositories_hold_them_and_a_row_with_no_verdict_says_so() -> None:
    """On the real Mac 85 repositories were searched and far fewer hold a worktree: the header
    says so. And a merged, agent-made row the read has not judged yet is "not checked yet",
    never a reason left empty."""
    view = themes.worktrees_view(replace(MIXED, repos=85, repos_holding=23))
    assert view is not None and view.header.startswith("10 worktrees in 23 of 85 repositories · read "), view.header
    unjudged = replace(GO1, offered=False, refusal="", size_min=None)
    view = themes.worktrees_view(_snap_wt(unjudged, partial=True, notes=("1 not judged yet",)))
    assert view is not None and view.rest is not None, view
    assert view.rest.what == "Also: 1 merged, kept (not checked yet)", view.rest.what


def test_a_complete_read_that_offers_nothing_says_why() -> None:
    """On the Mac this was built on a full read listed 295 worktrees and offered none. Someone
    who came for a "move to the Trash" button must be told why there is none: in words, on
    the tab and in the native menus, from one text. Not while the read is partial (nobody has
    judged yet), not for an empty list, and not when something is offered."""
    real = _real_numbers()
    view = themes.worktrees_view(real)
    assert view is not None and view.offered == () and view.offered_none == themes.WT_NONE_CAN_GO, view.offered_none
    assert view.offered_none.startswith("None can go to the Trash now. That takes a clean, merged folder made by Claude Code")
    assert view.offered_none in view.tooltip
    assert themes.worktrees_view(MIXED).offered_none == "", "something is offered"
    assert themes.worktrees_view(replace(real, partial=True)).offered_none == "", "a partial read has not judged yet"
    assert themes.worktrees_view(_snap_wt()).offered_none == "", "an empty list offers nothing to explain"
    assert themes.worktrees_view(_snap_wt(ok=False, notes=("git did not answer",))).offered_none == ""
    # The widget (SPEC-CAPACITY 15.8) says it on the overview's disk card: no row of the real
    # numbers carries a tier, so none can go, and the card says so instead of drawing a button.
    drawn = _texts(_mac(_ui(real, "quiet"), "overview"))
    assert "No worktree can go without a look" in drawn, drawn
    assert not any(t.startswith("Move ") for t in drawn), drawn


def _real_numbers() -> WorktreeSnapshot:
    """The dry run of 4 Dec 2026 (.research/probes/worktrees-dry-run.txt) as literals: 281
    worktrees in 85 repositories, nothing offered."""
    counts = (("unmerged", 184), ("changes", 33), ("merged", 19), ("gone", 18), ("recent", 11), ("unknown", 8),
              ("in_use", 4), ("only_here", 3), ("locked", 1))
    words = {"unmerged": "4 commits not in main", "changes": "2 uncommitted or untracked", "merged": MERGED,
             "gone": "git still lists it; the folder is gone", "recent": "changed 34 min ago",
             "unknown": "could not be read", "in_use": "a process works here",
             "only_here": "2 commits on no branch: only this folder holds them", "locked": "locked"}
    items: list[Worktree] = []
    n = 1000
    for state, count in counts:
        for i in range(count):
            n += 1
            age = None if state in ("gone", "unknown", "in_use", "locked") else float(3 * 3600 + i * 7200)
            # The dry run's merged rows: two made by Claude Code (one kept for its ignored files),
            # the rest by hand or by another tool, which the engine never judges.
            maker = ("claude_code" if i < 2 else "unknown") if state == "merged" else (
                "unknown" if i % 2 else "claude_code")
            items.append(_wt(n, state, words[state], maker=maker, age_seconds=age,
                             refusal="ignored_files" if state == "merged" and i == 0 else ""))
    return WorktreeSnapshot(read_at=READ_AT, repos=85, sources=("sessions", "processes", "codex", "root"),
                            items=tuple(items))


def _twelve() -> WorktreeSnapshot:
    offered = tuple(_wt(200 + i, "merged", MERGED, offered=True, size_min=(i + 1) * 100 * MIB) for i in range(12))
    return _snap_wt(ONLY, CHANGES, UNMERGED, *offered, KEPT, GONE, trashed=(TRASHED,))


def _partial() -> WorktreeSnapshot:
    unread = tuple(_wt(300 + i, "unknown", "not read yet") for i in range(40))
    return _snap_wt(UNMERGED, CHANGES, *unread, partial=True, notes=("40 not read yet",), repos=12)


def _states() -> dict[str, WorktreeSnapshot]:
    return {
        "empty": _snap_wt(repos=4),
        "real": _real_numbers(),
        "twelve": _twelve(),
        "partial": _partial(),
        "failed": WorktreeSnapshot(read_at=READ_AT, ok=False, notes=("not searched yet",)),
        "mixed": MIXED,
    }


_SNAP_CLS: Any = None


def _with(snapshot: Any, wt: WorktreeSnapshot | None) -> Any:
    """*snapshot* carrying ``worktrees``. Until the worker lane adds the field to UiSnapshot a
    subclass carries it; once the field is there, ``replace`` does."""
    global _SNAP_CLS
    if "worktrees" in {f.name for f in fields(UiSnapshot)}:
        return replace(snapshot, worktrees=wt)
    if _SNAP_CLS is None:
        _SNAP_CLS = make_dataclass("_WtSnapshot", [("worktrees", Any, None)], bases=(UiSnapshot,), frozen=True,
                                   slots=True, eq=False)
    return _SNAP_CLS(**{f.name: getattr(snapshot, f.name) for f in fields(UiSnapshot)}, worktrees=wt)


def _ui(wt: WorktreeSnapshot | None, state: str = "eleven", **settings: Any) -> Any:
    snap = ctab._states()[state]
    if settings:
        snap = replace(snap, settings={**snap.settings, **settings})
    return _with(snap, wt)


class _Calls:
    def __init__(self) -> None:
        self.trash: list[tuple[str, ...]] = []
        self.back: list[str] = []
        self.reveal: list[str] = []

    def actions(self) -> themes.ThemeActions:
        return themes.ThemeActions(
            worktree_trash=lambda rows: self.trash.append(tuple(r.token for r in rows)),
            worktree_put_back=lambda item: self.back.append(item.token),
            worktree_reveal=lambda row: self.reveal.append(row.token),
        )


class _plus:
    """*base* with the actions the wiring lane adds (``worktree_trash_tier`` and the rest) as
    plain attributes: the widget calls them by name with ``getattr``, so a recording stand-in
    proves what a button sends before the app has the handler."""

    def __init__(self, base: Any, **extra: Any) -> None:
        self._base = base
        self.__dict__.update(extra)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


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
def _tab(page: str) -> Iterator[None]:
    with base._belkins_sandbox():
        belkins_theme.set_mac_page(page)
        try:
            yield
        finally:
            belkins_theme.set_mac_page("overview")


def _mac(snap: Any, page: str, actions: themes.ThemeActions | None = None) -> list[Any]:
    with _tab(page):
        blocks = belkins_theme.build(snap, NOW, actions or themes.ThemeActions())
        return ctab._mac(blocks, page)


def _key(blocks: list[Any], key: str) -> Any:
    hits = [b for b in blocks if b.key == key or b.key.split("@")[0] == key]  # page heads: mac-back@<page>
    assert len(hits) == 1, (key, [b.key for b in blocks])
    return hits[0]


def _texts(blocks: list[Any]) -> list[str]:
    with base._belkins_sandbox():
        return [d["text"] for d in base._paint(blocks)]


def _walk(items: Any) -> list[Any]:
    out: list[Any] = []
    for item in items:
        if item is None or not hasattr(item, "title"):
            continue
        out.append(item)
        try:
            out += _walk(list(item.values()))
        except Exception:
            pass
    return out


def _find(items: Any, prefix: str) -> list[Any]:
    return [i for i in _walk(items) if str(i.title).strip().startswith(prefix)]


# ---------------------------------------------------------------------------
# 1. the text model
# ---------------------------------------------------------------------------


def test_the_view_leads_with_what_could_be_lost_in_the_spec_order() -> None:
    """Only here, then changes, then unmerged, each with its count and its oldest age; then Can
    go with the size words; then In the Trash; then the rest on one line with the commonest
    reason a merged one is kept."""
    view = themes.worktrees_view(MIXED)
    assert view is not None and view.ok
    assert [(g.key, g.title, g.count, g.oldest) for g in view.lost] == [
        ("only_here", "Only here", 1, "oldest 12 d"),
        ("changes", "Changes", 2, "oldest 40 d"),
        ("unmerged", "Unmerged", 1, "oldest 90 d"),
    ], view.lost
    assert [r.token for r in view.lost[1].rows] == [CHANGES.token, CHANGES2.token], "the oldest leads its group"
    assert [r.token for r in view.offered] == [GO1.token, GO2.token]
    assert view.offered_title == "Can go to the Trash · 2"
    assert view.size_line == ("at least 2.3 GB (partial) in these folders, released when you empty the Trash, "
                              "possibly less"), view.size_line
    assert view.trashed_title == "In the Trash, can be put back · 1"
    assert view.rest is not None
    assert view.rest.what == ("Also: 1 in use · 2 merged, kept (mostly: ignored files that are not caches) · "
                              "1 folder gone"), view.rest.what
    assert view.header.startswith("10 worktrees in 3 repositories · read "), view.header
    assert view.scope == "Only repositories reached from sessions, running processes and Codex's folder are counted."
    assert view.button == "Move 2 to Trash"
    tip = view.tooltip.split("\n")
    order = [next(i for i, t in enumerate(tip) if t.startswith(w)) for w in
             ("Only here", "Changes", "Unmerged", "Can go", "In the Trash", "Also")]
    assert order == sorted(order), tip


def test_sizes_use_the_words_of_14_7_and_never_a_zero_or_frees() -> None:
    one = themes.wt_size_line((GO1,))
    assert one == "at least 300 MB in this folder, released when you empty the Trash, possibly less", one
    unread = replace(GO1, size_min=None)
    assert themes.wt_size_line((unread,)) == "size not read yet"
    assert themes.wt_size(unread) == "size not read"
    assert themes.wt_size_line((GO1, unread)).startswith("at least 300 MB (partial) in these folders")
    assert themes.wt_size(GO2) == "at least 2.0 GB (partial)"
    for state in _states().values():
        view = themes.worktrees_view(state)
        words = " ".join([view.header, view.size_line, view.tooltip, view.offered_title])
        assert "free" not in words.lower() and "reclaim" not in words.lower(), words


def test_none_a_failed_read_a_partial_read_and_an_empty_list_each_say_so() -> None:
    assert themes.worktrees_view(None) is None
    failed = themes.worktrees_view(_states()["failed"])
    assert not failed.ok and failed.count is None and failed.header == "Worktrees not read: not searched yet"
    assert not failed.lost and not failed.offered and failed.rest is None
    empty = themes.worktrees_view(_states()["empty"])
    assert empty.count == 0 and empty.header.startswith("No worktree found in 4 repositories · read ")
    assert empty.lost_none == "nothing found that could be lost" and empty.rest is None
    partial = themes.worktrees_view(_states()["partial"])
    assert partial.partial and partial.header.startswith("42 worktrees so far in 12 repositories · read "), \
        partial.header
    assert partial.notes == ("40 not read yet",)
    assert partial.rest is not None and "40 not read yet" in partial.rest.what, partial.rest
    assert "could not be read" not in partial.rest.what, "a read under way is not a failed read"
    nothing = themes.worktrees_view(_snap_wt(KEPT, partial=True))
    assert nothing.lost_none == "nothing found so far that could be lost"
    assert themes.worktrees_view(_snap_wt(partial=True)).header.startswith("None found so far in 3 repositories")


def test_an_unread_age_is_said_and_never_taken_for_new() -> None:
    no_age = replace(UNMERGED, age_seconds=None)
    assert themes.worktrees_view(_snap_wt(no_age)).lost[0].oldest == "age not read"
    mixed = themes.worktrees_view(_snap_wt(no_age, replace(UNMERGED, token="wt:00000000ee", age_seconds=7200.0)))
    assert mixed.lost[0].oldest == "oldest seen 2 h", mixed.lost[0].oldest
    assert [themes.wt_age(s) for s in (59.0, 1800.0, 7200.0, 47 * 3600.0, 3 * 86400.0)] == [
        "1 min", "30 min", "2 h", "47 h", "3 d"]


def test_the_real_numbers_read_in_order_with_nothing_offered() -> None:
    view = themes.worktrees_view(_real_numbers())
    assert view.count == 281 and view.header.startswith("281 worktrees in 85 repositories")
    assert [(g.key, g.count) for g in view.lost] == [("only_here", 3), ("changes", 33), ("unmerged", 184)]
    assert not view.offered and view.button == "" and view.size_line == ""
    assert view.rest.what == ("Also: 4 in use · 1 locked · 11 recent · 19 merged, kept (mostly: not made by "
                              "Claude Code) · 18 folder gone · 8 could not be read"), view.rest.what


# ---------------------------------------------------------------------------
# 2. the sheets
# ---------------------------------------------------------------------------


def _says_the_costs(message: str) -> None:
    assert "Nothing is deleted" in message, message
    assert "stays reserved" in message and "until git's record of the folder is pruned" in message, message
    assert "Put back works only while this panel keeps running and nothing prunes that record" in message


def test_the_sheets_name_each_folder_why_it_qualifies_and_the_two_costs() -> None:
    title, message, ok = themes.worktree_trash_sheet(GO1)
    assert title == "Move orbit-7c · agent-3f2c to the Trash?" and ok == "Move to Trash", (title, ok)
    assert "agent-3f2c" in message and "orbit-7c" in message
    for why in ("clean", "merged into the default branch as last fetched", "made by Claude Code",
                "unchanged for two hours", "only caches among its ignored files"):
        assert why in message, why
    assert "At least 300 MB in this folder, released when you empty the Trash, possibly less." in message
    _says_the_costs(message)
    title, message, ok = themes.worktree_trash_all_sheet((GO1, GO2))
    assert title == "Move 2 worktrees to the Trash?" and ok == "Move 2 to Trash", (title, ok)
    assert "2 worktree folders in 2 repositories:" in message, message
    assert "• orbit-7c · agent-3f2c: at least 300 MB" in message and "• vega-ui · agent-91aa: at least 2.0 GB" in message
    assert "They qualify because each is clean" in message
    _says_the_costs(message)
    title, message, ok = themes.worktree_put_back_sheet(TRASHED)
    assert title == "Put back orbit-7c · agent-0bad?" and ok == "Put back", title
    assert "old place is free" in message and "git still lists it" in message, message


def test_no_other_field_of_a_row_reaches_a_sheet() -> None:
    """A canary in the token, the evidence, the refusal and the maker reaches no sheet: the
    sheet is built from the two names and the size alone."""
    row = replace(GO1, token=f"wt:{CANARY}", evidence=f"merged {CANARY}", refusal=CANARY, maker=CANARY)
    item = replace(TRASHED, token=f"wt:{CANARY}")
    for sheet in (themes.worktree_trash_sheet(row), themes.worktree_trash_all_sheet((row, GO2)),
                  themes.worktree_put_back_sheet(item)):
        assert not any(CANARY in part for part in sheet), sheet
        assert "/" not in sheet[1], "a path-like text reached a sheet"


# ---------------------------------------------------------------------------
# 3. the bar and the Mac tab
# ---------------------------------------------------------------------------


def test_without_a_snapshot_the_overview_has_no_disk_card_and_the_page_says_not_read() -> None:
    """No worktrees snapshot (the worker publishes none yet): the overview draws no disk card and
    no count on its Worktrees pill, and the page says the worktrees were not read; never a zero."""
    plain = _ui(None, "quiet")
    overview = _mac(plain, "overview")
    keys = [b.key for b in overview]
    assert not any(k.startswith("mac-disk") for k in keys), keys
    pills = _texts([_key(overview, "mac-pages")])
    assert "Worktrees" in pills and not any(re.fullmatch(r"Worktrees \d+", t) for t in pills), pills
    page = _texts(_mac(plain, "worktrees"))
    assert "Worktrees not read" in page and not any(re.match(r"0 worktree", t) for t in page), page


def test_the_pages_row_labels_fit_their_pills_at_their_longest() -> None:
    """Three equal pills: a label that does not fit would be cut, and a cut count misleads. Each
    label is drawn whole, a four-digit count included."""
    many = _snap_wt(*(_wt(5000 + i, "merged", MERGED) for i in range(1024)))
    row = _key(_mac(_ui(many, "quiet"), "overview"), "mac-pages")
    drawn = ctab._fitted([row])
    assert drawn == ["Sessions 3", "Worktrees 1024", "Memory"], drawn


def test_the_worktrees_page_draws_the_groups_in_tier_order_and_the_trash() -> None:
    """Can go first with its one button, then made by you or Codex, local files, work, and the
    rows that stay; the In the Trash card under them with Put back on each row."""
    mac = _mac(_ui(MIXED), "worktrees")
    keys = [b.key for b in mac]
    order = [keys.index(k) for k in ("mac-back@worktrees", "mac-wt-head", "mac-wt-group-wt:safe", "mac-wt-move-safe",
                                     "mac-wt-group-wt:yours", "mac-wt-group-wt:local", "mac-wt-group-wt:work",
                                     "mac-wt-group-wt:stay", "belkins-wt-trash-head", "belkins-wt-trash-0")]
    assert order == sorted(order), keys
    texts = _texts([_key(mac, "mac-wt-group-wt:safe")])
    assert {"Can go", "2", "at least 2.3 GB"} <= set(texts), texts
    assert "Move 2 to the Trash…" in _texts([_key(mac, "mac-wt-move-safe")])
    assert "Put back" in _texts([_key(mac, "belkins-wt-trash-0")])
    assert "10 worktrees · at least 2.4 GB" in _texts([_key(mac, "mac-wt-head")])


def test_an_open_group_reveals_its_rows_and_a_work_row_moves_alone() -> None:
    """Hold work opens to its rows, largest first (an unsized row last): a click on a row shows
    its folder, its own Move… asks for that one folder only; a gone folder shows nothing."""
    calls = _Calls()
    trash_one: list[str] = []
    acts = _plus(calls.actions(), worktree_trash_one=lambda row: trash_one.append(row.token))
    mac = _mac(_ui(MIXED), "wt:work", acts)
    rows = [b for b in mac if re.fullmatch(r"mac-group-row-\d+", b.key or "")]
    assert [_texts([b])[2] for b in rows] == ["orbit-2", "orbit-1", "orbit-3"], [_texts([b]) for b in rows]
    rows[0].on_click_x(belkins_theme.X0 + 20.0)
    rows[0].on_click_x(belkins_theme.X1 - 8.0)
    assert calls.reveal == [CHANGES.token] and trash_one == [CHANGES.token] and calls.trash == []
    assert not any((b.key or "").startswith("mac-group-move") for b in mac), "a group button on Hold work"
    stay = _mac(_ui(MIXED), "wt:stay", acts)
    gone = [b for b in stay if (b.key or "").startswith("mac-group-row-") and "folder is gone" in " ".join(_texts([b]))]
    assert len(gone) == 1 and gone[0].action is None, [(b.key, _texts([b])) for b in stay]


def test_the_safe_button_sends_exactly_its_groups_rows_and_put_back_asks_first() -> None:
    """The safe group's one button hands the action exactly the rows of that tier in the snapshot
    that drew it (largest first); Put back still asks through the app and sends its token."""
    sent: list[tuple[str, tuple[str, ...]]] = []
    acts = _plus(themes.ThemeActions(), worktree_trash_tier=lambda tier, rows: sent.append(
        (tier, tuple(r.token for r in rows))))
    _key(_mac(_ui(MIXED), "worktrees", acts), "mac-wt-move-safe").action()
    assert sent == [("safe", (GO2.token, GO1.token))], sent
    snap = _ui(MIXED)
    for answer in (True, False):
        with _app(answer) as (app, submitted, asked):
            mac = _mac(snap, "worktrees", app._theme_actions(snap))
            _key(mac, "belkins-wt-trash-0").action()
            assert [a[0] for a in asked] == ["Put back orbit-7c · agent-0bad?"], asked
            assert submitted == ([("worktree_put_back", TRASHED.token)] if answer else []), submitted


def test_the_handlers_send_only_offered_tokens_and_a_no_logs_one_line() -> None:
    logged: list[str] = []
    real_log = app_mod._log
    app_mod._log = lambda line: logged.append(line)  # type: ignore[assignment]
    try:
        with _app(True) as (app, submitted, asked):
            assert app._on_worktree_trash((KEPT, UNMERGED, GO1, GO1, OTHER)) is True
            assert submitted == [("worktree_trash", (GO1.token,))], submitted
            assert asked[0][0] == "Move orbit-7c · agent-3f2c to the Trash?"
            del submitted[:]
            assert app._on_worktree_trash((KEPT, UNMERGED)) is False and submitted == []
        with _app(False) as (app, submitted, asked):
            del logged[:]
            assert app._on_worktree_trash((GO1, GO2)) is False and submitted == []
            assert app._on_worktree_put_back(TRASHED) is False and submitted == []
            assert len(logged) == 2 and all(len(line) < 120 for line in logged), logged
            assert "/" not in " ".join(logged)
            app._on_worktree_reveal(GONE)
            app._on_worktree_reveal(UNMERGED)
            assert submitted == [("worktree_reveal", UNMERGED.token)] and len(asked) == 2, (submitted, asked)
    finally:
        app_mod._log = real_log  # type: ignore[assignment]


def test_the_default_confirm_answers_no_under_the_test_switch() -> None:
    assert os.environ.get("CC_USAGE_WIDGET_NO_REVEAL")
    submitted: list[Any] = []
    app = app_mod.CCUsageWidgetApp()
    real_submit = app._worker.submit
    app._worker.submit = lambda name, payload=None: submitted.append((name, payload))  # type: ignore[method-assign]
    try:
        assert app._on_worktree_trash((GO1,)) is False
        assert app._on_worktree_put_back(TRASHED) is False
        assert submitted == []
    finally:
        app._worker.submit = real_submit  # type: ignore[method-assign]
        app._running = False
        app._worker.stop(timeout=2.0)


def test_a_theme_click_waits_for_the_menu_to_close() -> None:
    asked: list[Any] = []
    app = app_mod.CCUsageWidgetApp(confirm=lambda *a: asked.append(a) or False)
    try:
        acts = app._theme_actions(_ui(MIXED))
        acts.worktree_trash((GO1,))
        acts.worktree_put_back(TRASHED)
        assert asked == []
        pending = getattr(app, "_after_menu_pending", [])
        assert len(pending) == 2, pending
        for timer in list(pending):
            timer.callback(timer)
        assert [a[0] for a in asked] == ["Move orbit-7c · agent-3f2c to the Trash?", "Put back orbit-7c · agent-0bad?"]
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


def test_a_long_group_shows_what_fits_and_its_button_covers_every_row() -> None:
    """Thirty safe folders: the page draws at most twelve, largest first, and ``Show N more``
    lists the rest in a native submenu; the button still names all thirty."""
    many = _snap_wt(*(_wt(200 + i, "merged", MERGED, tier="safe", size_min=(i + 1) * MIB) for i in range(30)))
    sent: list[int] = []
    acts = _plus(themes.ThemeActions(), worktree_trash_tier=lambda tier, rows: sent.append(len(rows)))
    mac = _mac(_ui(many, "quiet"), "wt:safe", acts)
    rows = [b for b in mac if re.fullmatch(r"mac-group-row-\d+", b.key or "")]
    assert 1 <= len(rows) <= 12, len(rows)
    assert "at least 30 MB" in _texts([rows[0]]), _texts([rows[0]])  # SPEC 14.7: a size is a floor
    more = _key(mac, "mac-group-more")
    assert _texts([more]) == [f"Show {30 - len(rows)} more"], _texts([more])
    assert len(more.submenu_rows) == 30 - len(rows)
    _key(mac, "mac-group-move-safe").action()
    assert sent == [30], sent


def test_every_state_fits_760pt_with_the_143pt_every_tab_shows() -> None:
    """Every page the widget builds, under every worktrees state and every Mac state."""
    for name, wt in _states().items():
        for state in ("quiet", "eleven", "critical", "nine", "off", "failed", "no_room"):
            for page in belkins_theme.MAC_PAGES:
                mac = _mac(_ui(wt, state), page)
                total = sum(b.height for b in mac) + 143.0
                assert total <= 760.0, (name, state, page, total)
                keys = [b.key for b in mac]
                assert len(keys) == len(set(keys)), (name, state, page, keys)


def test_no_group_is_ever_folded_off_the_worktrees_page() -> None:
    """Every group with a row keeps its line on the page, whatever the Mac's state: work that
    could be lost is never hidden to make room."""
    for name, wt in _states().items():
        groups = themes.worktree_tiers(wt) or ()
        keys = [b.key for b in _mac(_ui(wt, "critical"), "worktrees")]
        for g in groups:
            assert f"mac-wt-group-{g.page}" in keys, (name, g.page, keys)


def test_a_very_long_folder_name_cannot_widen_the_menu() -> None:
    long_row = replace(GO1, name="agent-" + "W" * 200, repo="orbit-" + "M" * 120)
    long_un = replace(UNMERGED, name="agent-" + "W" * 200)
    snap = _ui(_snap_wt(long_un, long_row, trashed=(replace(TRASHED, name="x" * 300),)))
    mac = _mac(snap, "worktrees")
    with base._belkins_sandbox():
        drawn = base._paint(mac)
    assert drawn and not [d for d in drawn if d["x1"] > card_base.W - 10 or d["x0"] < 0], \
        [d for d in drawn if d["x1"] > card_base.W - 10][:3]
    assert len(themes.worktree_trash_sheet(long_row)[0]) <= 70
    # A group's own submenu (its rows) may take 400 pt: it is a window of its own. Every other
    # title keeps the main menu's 270 pt.
    groups = ("Only here", "Changes", "Unmerged", "Also")
    with _app(False) as (app, _sub, _asked):
        for detail in (False, True):
            rows: list[str] = []
            for item in _walk(app._capacity_items(snap, detail=detail)):
                if str(item.title).strip().startswith(groups):
                    rows += [str(c.title) for c in item.values()]
            titles = [t for t in base._titles(app._capacity_items(snap, detail=detail)) if t not in rows]
            wide = [(t, base._menu_width(t)) for t in titles if base._menu_width(t) > card_base.MENU_TITLE_W + 0.5]
            assert not wide, wide
            assert rows and all(base._menu_width(t) <= 400.5 for t in rows), rows
            assert any(t.endswith("  5 commits not in main · 90 d") for t in rows), "the figure was cut"


# ---------------------------------------------------------------------------
# 4. the native menus
# ---------------------------------------------------------------------------


def test_the_native_menus_carry_one_worktrees_submenu_with_the_same_groups_and_actions() -> None:
    snap = _ui(MIXED, "eleven")
    for detail in (False, True):
        with _app(True) as (app, submitted, asked):
            items = app._capacity_items(snap, detail=detail)
            parent = _find(items, "Worktrees")
            assert len(parent) == 1, [str(i.title) for i in _walk(items)][:40]
            titles = [str(i.title).strip() for i in _walk(list(parent[0].values()))]
            order = [next(i for i, t in enumerate(titles) if t.startswith(w)) for w in
                     ("Only here 1 · oldest 12 d", "Changes 2 · oldest 40 d", "Unmerged 1 · oldest 90 d",
                      "Can go to the Trash · 2", "In the Trash, can be put back · 1", "Also")]
            assert order == sorted(order), titles
            reveal = _find(items, "orbit-2 · agent-0002  3 uncommitted")
            assert len(reveal) == 1 and reveal[0].callback is not None
            reveal[0].callback(reveal[0])
            one = _find(items, "Move vega-ui · agent-91aa")
            assert len(one) == 1
            one[0].callback(one[0])
            every = _find(items, "Move all 2 to the Trash")
            assert len(every) == 1
            every[0].callback(every[0])
            back = _find(items, "Put back orbit-7c · agent-0bad")
            assert len(back) == 1
            back[0].callback(back[0])
            assert submitted == [("worktree_reveal", CHANGES.token), ("worktree_trash", (GO2.token,)),
                                 ("worktree_trash", (GO1.token, GO2.token)),
                                 ("worktree_put_back", TRASHED.token)], (detail, submitted)
            assert len(asked) == 3


def test_no_snapshot_no_worktrees_anywhere() -> None:
    with _app(False) as (app, _sub, _asked):
        snap = _ui(None, "eleven")
        assert not _find(app._capacity_items(snap), "Worktrees")
        assert not _find(app._capacity_items(snap, detail=True), "Worktrees")
        assert not [r for r in themes.tail_rows(replace(snap, settings={**snap.settings, "menu_theme": "apple"}))
                    if r and r.get("id") == "capacity" and r.get("tooltip") == "Worktrees on this Mac"]
        off = _with(base._snapshot(None), MIXED)
        assert _find(app._capacity_items(off, detail=True), "Worktrees"), "Capacity off hid the worktrees"
        assert [r for r in themes.tail_rows(replace(off, settings={**off.settings, "menu_theme": "apple"}))
                if r and r.get("id") == "capacity"]


def test_the_belkins_menu_attaches_show_more_as_a_native_submenu() -> None:
    """``Show N more`` carries the rest of a group as a native submenu whose rows reveal, each
    the folder of its own row: a callback bound late (every child revealing the last row) or a
    child built from a row on the page would show the wrong folder in Finder."""
    rows = tuple(_wt(200 + i, "merged", MERGED, tier="safe", size_min=(i + 1) * MIB) for i in range(30))
    many = _snap_wt(*rows)
    snap = _ui(many, "eleven", menu_theme="belkins")
    with _app(True) as (app, submitted, _asked):
        with base._belkins_sandbox():
            belkins_theme.set_mac_page("wt:safe")
            # The Mac tab is built when it is shown (SPEC-CAPACITY 19.5): show it, as the person does.
            belkins_theme.set_active_tab("mac")
            try:
                items = app._rebuild_themed(snap, "belkins")
            finally:
                belkins_theme.set_mac_page("overview")
        assert items is not None
        parents = [i for i in items if i is not None and hasattr(i, "values") and len(list(i.values()))]
        children = [c for p in parents for c in p.values() if str(c.title).startswith("orbit-")]
        # The page draws the largest rows that fit; the others, largest first, are the submenu's.
        drawn = [b for b in _mac(snap, "wt:safe") if re.fullmatch(r"mac-group-row-\d+", b.key or "")]
        rest = sorted(rows, key=lambda r: -int(r.size_min))[len(drawn):]
        assert drawn and len(children) == len(rest) == 30 - len(drawn), ([str(c.title) for c in children], len(rest))
        for child, row in zip(children, rest):
            assert row.name in str(child.title), (str(child.title), row.name)
            child.callback(child)
        assert submitted == [("worktree_reveal", r.token) for r in rest], submitted


def test_the_default_title_is_unchanged_by_worktrees() -> None:
    import test_regressions as reg

    with _app(False) as (app, _sub, _asked):
        for start in (reg._ux_quiet_claude_snapshot(), base._snapshot(None)):
            want = app.render_title(start)
            for wt in _states().values():
                assert app.render_title(_with(start, wt)) == want


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def test_a_folder_kept_by_the_live_session_rule_names_that_reason() -> None:
    """SPEC-CAPACITY 17.6: a merged folder kept because a live session of its repository made
    it says so on the quiet line, in the view's own short words, never as the bare code."""
    leased = _wt(41, "merged", MERGED, refusal="live_session")
    view = themes.worktrees_view(_snap_wt(leased, INUSE))
    assert view is not None and view.rest is not None
    assert view.rest.what == "Also: 1 in use · 1 merged, kept (made in a live session)", view.rest.what
    assert "live_session" not in view.rest.what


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
