"""Worktrees, the move: :mod:`cc_usage_widget.worktrees_trash` (``SPEC-CAPACITY.md`` section 14.5).

What each test defends, and why it matters to the person who clicked "Move to the Trash":

* the verdict is taken at the moment of the move, so a change made after the sheet was drawn
  (a touched file, a new commit, a lock, a process that started inside) keeps that folder and
  names it, and only that folder;
* one folder per call, through the injected trasher; a test run with none moves nothing;
* git's registration is never pruned: another worktree whose folder is missing is still
  registered after a move, and a folder put back works at once;
* Put back checks that the Trash still holds it, the registration is still there, and the old
  place is free;
* no result, sentence or log line names a path, even when the trasher's error does.

SAFETY. Every repository is a throwaway one made by ``test_worktrees._Repo`` under a temporary
folder. The trasher is a recorder that renames into that folder's own ``Trash``. The module's
real trasher and mover are replaced at import by recorders that raise, so even a regression in
the guard reaches neither the real Trash nor a real rename.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder or the Trash from a test

from test_worktrees import _cleanup, _git, _item, _later, _Repo, _set_mtime, _Table, _token  # noqa: E402

from cc_usage_widget import worktrees, worktrees_trash  # noqa: E402
from cc_usage_widget.worktrees_trash import put_back, trash  # noqa: E402

_REAL_CALLS: list[tuple[str, ...]] = []


def _refuse_real(*args: str) -> str:
    _REAL_CALLS.append(tuple(args))
    raise OSError("a test reached a real effector")


_RENAME_EXCLUSIVE = worktrees_trash._rename_exclusive
"""The real mover, kept before the swap: tested only between two folders a test made in its own
temporary folder, never on the Trash."""

worktrees_trash._ns_trash = _refuse_real  # type: ignore[assignment]
worktrees_trash._rename_exclusive = _refuse_real  # type: ignore[assignment]


class _Trasher:
    """Renames into the fixture's own Trash folder and records each call."""

    def __init__(self, trash_dir: Path) -> None:
        self.trash_dir = trash_dir
        self.calls: list[str] = []

    def __call__(self, path: str) -> str:
        self.calls.append(path)
        landed = self.trash_dir / f"{Path(path).name} {len(self.calls)}"
        os.rename(path, landed)
        return str(landed)


def _offered_pair() -> tuple[_Repo, Path, Path, Any]:
    repo = _Repo()
    a = repo.add(".claude/worktrees/lane-a")
    b = repo.add(".claude/worktrees/lane-b")
    eng = repo.engine(table=_Table())
    snapshot = eng.read_slice(100.0)
    assert _item(snapshot, "lane-a").offered and _item(snapshot, "lane-b").offered, snapshot
    return repo, a, b, eng


def test_a_move_takes_a_fresh_verdict_and_moves_that_one_folder() -> None:
    repo, a, b, eng = _offered_pair()
    trasher = _Trasher(repo.trash)
    lines: list[str] = []
    result = trash(_token(a), engine=eng, trasher=trasher, log=lines.append)
    assert (result.outcome, result.repo, result.name, result.refusal) == ("moved", "orbit", "lane-a", ""), result
    assert result.ok and trasher.calls == [str(a)], trasher.calls
    assert not a.exists() and b.exists()
    assert lines == ["worktrees · orbit · lane-a · safe · moved"], lines
    snapshot = eng.read_slice(100.0)
    assert [t.name for t in snapshot.trashed] == ["lane-a"] and [w.name for w in snapshot.items] == ["lane-b"], snapshot
    assert snapshot.trashed[0].token == result.token, snapshot.trashed


def test_a_test_run_with_no_trasher_moves_nothing() -> None:
    """The real Trash is unreachable from any test: no trasher and the switch set is
    ``suppressed``, and the module's own effector is never called."""
    repo, a, _b, eng = _offered_pair()
    before = len(_REAL_CALLS)
    result = trash(_token(a), engine=eng)
    assert (result.outcome, result.ok) == ("suppressed", False), result
    assert a.exists() and len(_REAL_CALLS) == before, _REAL_CALLS


def test_anything_not_offered_is_refused_with_the_verdicts_code() -> None:
    repo = _Repo()
    hand = repo.add(".worktrees/hand")
    eng = repo.engine()
    trasher = _Trasher(repo.trash)
    lines: list[str] = []
    made_by_hand = trash(_token(hand), engine=eng, trasher=trasher, log=lines.append)
    unknown = trash("wt:0000000000", engine=eng, trasher=trasher)
    assert (made_by_hand.outcome, made_by_hand.refusal) == ("refused", "maker"), made_by_hand
    assert made_by_hand.message == worktrees_trash.refusal_sentence("maker") and made_by_hand.message
    assert (unknown.outcome, unknown.refusal) == ("refused", "gone"), unknown
    assert trasher.calls == [] and hand.exists()
    assert lines == ["worktrees · orbit · hand · yours · refused · maker"], lines  # the tier rides along (15.4)


def _race(change: Any, code: str) -> None:
    """Offered when the sheet was drawn; *change* happens; the move keeps that folder, says
    why, and the other folder is still offered."""
    repo, a, b, eng = _offered_pair()
    change(repo, a, eng)
    trasher = _Trasher(repo.trash)
    result = trash(_token(a), engine=eng, trasher=trasher)
    assert (result.outcome, result.refusal, result.name) == ("refused", code, "lane-a"), result
    assert trasher.calls == [] and a.exists()
    assert eng.judge(_token(b)).offered, eng.judge(_token(b)).checks


def test_a_file_touched_after_the_offer_keeps_that_folder() -> None:
    _race(lambda repo, a, eng: _set_mtime(a / "README.md", _later() - 30), "recent")


def test_a_commit_made_after_the_offer_keeps_that_folder() -> None:
    def change(repo: _Repo, a: Path, eng: Any) -> None:
        (a / "README.md").write_text("new work\n")
        _git(a, "commit", "-q", "-am", "new work")  # fresh, but the engine's clock runs 3 h ahead

    _race(change, "not_merged")


def test_a_lock_taken_after_the_offer_keeps_that_folder() -> None:
    _race(lambda repo, a, eng: _git(repo.main, "worktree", "lock", str(a)), "locked")


def test_a_process_that_starts_inside_after_the_offer_keeps_that_folder() -> None:
    _race(lambda repo, a, eng: eng._table.add(515151, str(a / "node_modules")), "in_use")


def _drawn_work_row(repo: _Repo, rel: str) -> tuple[Path, Any, Any]:
    """A folder holding an unsaved draft (``work``), and its row as the list drew it."""
    folder = repo.add(rel)
    (folder / "draft.txt").write_text("unsaved idea\n")
    eng = repo.engine()
    snapshot = eng.read_slice(100.0)
    while snapshot.partial:
        snapshot = eng.read_slice(100.0)
    row = _item(snapshot, folder.name)
    assert row.tier == "work" and isinstance(row.created, float), row
    return folder, row, eng


def test_a_folder_made_in_place_of_the_drawn_one_is_refused_as_changed() -> None:
    """The token hashes git's admin folder, and git reuses ``worktrees/<name>`` for the next
    worktree of that name. Removed and made again somewhere else after the list was drawn, a
    new folder holds the same token and passes every fresh rule as work. The person agreed to
    the folder they saw: its stamp (when it was made) no longer matches, so nothing moves."""
    repo = _Repo()
    drawn, row, eng = _drawn_work_row(repo, ".claude/worktrees/lane-a")
    _git(repo.main, "worktree", "remove", "--force", str(drawn))
    time.sleep(0.05)
    other = repo.add(".worktrees/lane-a")
    (other / "notes.txt").write_text("someone else's work\n")
    eng.discover([], [str(repo.main)])
    assert _token(other) == row.token, "the fixture must reuse the token"
    assert eng.judge(row.token).tier == "work", "the replacement passes every fresh rule as work"
    trasher = _Trasher(repo.trash)
    lines: list[str] = []
    result = trash(row.token, engine=eng, allow=("work",), trasher=trasher, log=lines.append,
                   expect_created=row.created)
    assert (result.outcome, result.refusal) == ("refused", "changed"), result
    assert trasher.calls == [] and other.exists(), trasher.calls
    assert lines == ["worktrees · orbit · lane-a · work · refused · changed"], lines
    # The replacement's own stamp, read now, moves it: the check tells folders apart, it does
    # not refuse every single move.
    fresh = trash(row.token, engine=eng, allow=("work",), trasher=trasher, expect_created=eng.created_of(row.token))
    assert fresh.outcome == "moved" and trasher.calls == [str(other)], (fresh, trasher.calls)


def test_the_drawn_folder_moves_with_its_own_stamp_and_an_unread_stamp_refuses() -> None:
    """The control: the folder that was drawn, unchanged, moves with its stamp. A stamp that
    was not read (``None``), or a time the engine cannot read now, is unknown: refused as
    changed, never taken as "the same folder"."""
    repo = _Repo()
    folder, row, eng = _drawn_work_row(repo, ".claude/worktrees/lane-b")
    trasher = _Trasher(repo.trash)
    for stamp in (None, row.created + 1.0, float("nan"), True, "1764000000"):
        result = trash(row.token, engine=eng, allow=("work",), trasher=trasher, expect_created=stamp)
        assert (result.outcome, result.refusal) == ("refused", "changed"), (stamp, result)
    real = eng.created_of
    eng.created_of = lambda token: None  # type: ignore[method-assign]
    blind = trash(row.token, engine=eng, allow=("work",), trasher=trasher, expect_created=row.created)
    assert (blind.outcome, blind.refusal) == ("refused", "changed"), blind
    eng.created_of = real  # type: ignore[method-assign]
    assert trasher.calls == [] and folder.exists()
    moved = trash(row.token, engine=eng, allow=("work",), trasher=trasher, expect_created=row.created)
    assert moved.outcome == "moved" and trasher.calls == [str(folder)], (moved, trasher.calls)


def test_a_verdict_for_another_folder_is_not_trusted() -> None:
    class _Engine:
        def names_of(self, token: str) -> tuple[str, str]:
            return "orbit", "lane-a"

        def judge(self, token: str) -> worktrees.WorktreeVerdict:
            return worktrees.WorktreeVerdict("wt:ffffffffff", "orbit", "lane-z", offered=True)

        def path_of(self, token: str) -> str:
            raise AssertionError("never asked for a path")

    calls: list[str] = []
    result = trash("wt:aaaaaaaaaa", engine=_Engine(), trasher=calls.append)  # type: ignore[arg-type]
    assert result.outcome == "failed" and calls == [], result


def test_a_trasher_that_raises_fails_and_names_no_path() -> None:
    repo, a, _b, eng = _offered_pair()

    def trasher(path: str) -> str:
        raise OSError(f"cannot move {path}")

    lines: list[str] = []
    result = trash(_token(a), engine=eng, trasher=trasher, log=lines.append)
    assert result.outcome == "failed" and a.exists(), result
    text = repr(result) + "".join(lines)
    assert str(a) not in text and str(repo.top) not in text, text
    assert eng.read_slice(100.0).trashed == (), "a failed move is not remembered as moved"


def test_nothing_is_pruned_after_a_move() -> None:
    """A prune drops every worktree of the repository whose folder is missing, and with a
    detached one its last anchor (SPEC 14.5, red team K3)."""
    repo = _Repo()
    a = repo.add(".claude/worktrees/lane-a", branch="lane-a")
    gone = repo.add(".claude/worktrees/lane-g", detach=True)
    gone_admin = (gone / ".git").read_text().split(":", 1)[1].strip()
    a_admin = (a / ".git").read_text().split(":", 1)[1].strip()
    shutil.rmtree(gone)
    eng = repo.engine()
    result = trash(_token(a), engine=eng, trasher=_Trasher(repo.trash))
    assert result.outcome == "moved", result
    assert os.path.isdir(gone_admin) and os.path.isdir(a_admin), "a registration was removed"
    listed = _git(repo.main, "worktree", "list", "--porcelain")
    assert listed.count("worktree ") == 3, listed
    assert _git(repo.main, "branch", "--list", "lane-a").strip(), "the branch was touched"


def test_put_back_restores_a_worktree_that_works_at_once() -> None:
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    assert trash(token, engine=eng, trasher=_Trasher(repo.trash)).outcome == "moved"
    lines: list[str] = []
    result = put_back(token, engine=eng, mover=os.rename, log=lines.append)
    assert (result.outcome, result.name) == ("moved", "lane-a") and a.is_dir(), result
    done = subprocess.run(["git", "status", "--porcelain"], cwd=str(a), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout == "", (done.returncode, done.stdout, done.stderr)
    assert (a / "node_modules" / "pkg" / "index.js").exists(), "the ignored files came back with it"
    snapshot = eng.read_slice(100.0)
    assert snapshot.trashed == () and _item(snapshot, "lane-a").state != "gone", snapshot
    assert lines == ["worktrees · orbit · lane-a · moved"], lines  # Put back takes no verdict: no tier


def test_put_back_refuses_a_place_that_is_taken() -> None:
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    trash(token, engine=eng, trasher=_Trasher(repo.trash))
    a.mkdir()
    moves: list[tuple[str, str]] = []
    result = put_back(token, engine=eng, mover=lambda s, d: moves.append((s, d)))
    assert (result.outcome, result.refusal) == ("refused", "place_taken") and moves == [], result


def test_put_back_refuses_once_the_registration_is_gone() -> None:
    """After a prune the folder would come back as no worktree at all (measured, SPEC 14.1)."""
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    admin = (a / ".git").read_text().split(":", 1)[1].strip()
    trash(token, engine=eng, trasher=_Trasher(repo.trash))
    shutil.rmtree(admin)  # what `git worktree prune` does, in this throwaway repository
    moves: list[tuple[str, str]] = []
    result = put_back(token, engine=eng, mover=lambda s, d: moves.append((s, d)))
    assert (result.outcome, result.refusal) == ("refused", "registration_gone") and moves == [], result


def test_put_back_refuses_a_registration_that_now_names_another_place() -> None:
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    admin = Path((a / ".git").read_text().split(":", 1)[1].strip())
    trash(token, engine=eng, trasher=_Trasher(repo.trash))
    (admin / "gitdir").write_text(f"{repo.top / 'elsewhere' / 'lane-a'}/.git\n")
    moves: list[tuple[str, str]] = []
    result = put_back(token, engine=eng, mover=lambda s, d: moves.append((s, d)))
    assert (result.outcome, result.refusal) == ("refused", "registration_gone") and moves == [], result


def test_put_back_refuses_what_it_did_not_move_or_the_trash_lost() -> None:
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    never = put_back(token, engine=eng, mover=os.rename)
    assert (never.outcome, never.refusal) == ("refused", "not_in_trash"), never
    trasher = _Trasher(repo.trash)
    trash(token, engine=eng, trasher=trasher)
    landed = repo.trash / "lane-a 1"
    shutil.rmtree(landed)  # the Trash was emptied
    lost = put_back(token, engine=eng, mover=os.rename)
    assert (lost.outcome, lost.refusal) == ("refused", "trash_item_gone"), lost
    eng.discover([], [str(repo.main)])
    assert eng.read_slice(100.0).trashed == (), "forgotten once the Trash no longer holds it"


def test_put_back_in_a_test_run_with_no_mover_moves_nothing() -> None:
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    trash(token, engine=eng, trasher=_Trasher(repo.trash))
    before = len(_REAL_CALLS)
    result = put_back(token, engine=eng)
    assert result.outcome == "suppressed" and not a.exists() and len(_REAL_CALLS) == before, result


def test_put_back_refuses_another_item_at_the_place_its_folder_landed() -> None:
    """The Trash was emptied and another folder of the same name trashed before the panel
    looked again: it lands at the remembered place. Moving it into the worktree's old place
    would put an unrelated folder there, so the landed item's identity is compared."""
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    trash(token, engine=eng, trasher=_Trasher(repo.trash))
    landed = repo.trash / "lane-a 1"
    other = repo.top / "other"
    other.mkdir()  # made while ours still exists, so it cannot reuse its inode
    (other / "notes.txt").write_text("someone else's\n")
    shutil.rmtree(landed)  # the Trash was emptied
    os.rename(other, landed)  # and another item of the same name landed there
    assert eng.put_back_check(token) == "trash_item_gone"
    moves: list[tuple[str, str]] = []
    result = put_back(token, engine=eng, mover=lambda s, d: moves.append((s, d)))
    assert (result.outcome, result.refusal) == ("refused", "trash_item_gone") and moves == [], result
    assert (landed / "notes.txt").exists() and not a.exists()


def test_put_back_refuses_a_registration_whose_target_is_not_a_git_file() -> None:
    """Git's record names ``<worktree>/.git``. One that names something else is not a
    registration the engine reads as this worktree, and Put back reads it with the engine's own
    reader, so the two cannot disagree."""
    repo, a, _b, eng = _offered_pair()
    token = _token(a)
    admin = Path((a / ".git").read_text().split(":", 1)[1].strip())
    trash(token, engine=eng, trasher=_Trasher(repo.trash))
    assert eng.put_back_check(token) == "", "the control: a good registration may go back"
    (admin / "gitdir").write_text(f"{a}/notgit\n")
    moves: list[tuple[str, str]] = []
    result = put_back(token, engine=eng, mover=lambda s, d: moves.append((s, d)))
    assert (result.outcome, result.refusal) == ("refused", "registration_gone") and moves == [], result
    assert eng.put_back_check(token) == "registration_gone"
    assert eng.put_back_check("wt:0000000000") == "not_in_trash"


def test_the_real_mover_moves_to_a_free_place_and_never_replaces_one() -> None:
    """``renamex_np(RENAME_EXCL)``: a plain rename would replace an empty folder that appeared
    at the old place after the check. Run only between folders this test made."""
    top = Path(tempfile.mkdtemp(prefix="wt-excl-")).resolve()
    try:
        source = top / "from"
        source.mkdir()
        (source / "work.txt").write_text("kept\n")
        _RENAME_EXCLUSIVE(str(source), str(top / "to"))
        assert not source.exists() and (top / "to" / "work.txt").read_text() == "kept\n"
        for taken in ("empty", "full"):
            source = top / f"from-{taken}"
            source.mkdir()
            (source / "work.txt").write_text("kept\n")
            destination = top / f"to-{taken}"
            destination.mkdir()
            if taken == "full":
                (destination / "other.txt").write_text("theirs\n")
            try:
                _RENAME_EXCLUSIVE(str(source), str(destination))
            except OSError:
                pass
            else:
                raise AssertionError(f"the mover replaced an existing {taken} folder")
            assert (source / "work.txt").read_text() == "kept\n" and destination.is_dir(), taken
            assert sorted(p.name for p in destination.iterdir()) == ([] if taken == "empty" else ["other.txt"])
    finally:
        shutil.rmtree(top, ignore_errors=True)


def test_every_refusal_has_its_own_sentence() -> None:
    codes = (*worktrees.TRASH_REFUSALS, *worktrees_trash.PUT_BACK_REFUSALS)
    sentences = [worktrees_trash.refusal_sentence(code) for code in codes]
    fallback = worktrees_trash.refusal_sentence("no-such-code")
    assert all(s and s != fallback for s in sentences), [c for c, s in zip(codes, sentences) if s == fallback]
    assert len(set(sentences)) == len(sentences), "two refusals read the same"


# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    """Every test, or those whose name holds one of the comma-separated words in
    ``WORKTREE_TESTS`` (for planting bugs one group at a time; the suite runs them all)."""
    words = [w for w in os.environ.get("WORKTREE_TESTS", "").split(",") if w]
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)
             and (not words or any(w in name for w in words))]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Test names in the SOURCE that never reached ``globals()``."""
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
        return []
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
    found = {name for name, _ in collected}
    if os.environ.get("WORKTREE_TESTS"):
        return [name for name in declared if name not in found and name not in globals()]
    return [name for name in declared if name not in found]


def main() -> int:
    failures: list[str] = []
    tests = _tests()
    try:
        for name, func in tests:
            began = time.monotonic()
            try:
                func()
            except Exception:
                failures.append(name)
                print(f"FAIL  {name}")
                print(traceback.format_exc().rstrip())
            else:
                print(f"pass  {name}  ({time.monotonic() - began:.1f} s)")
    finally:
        _cleanup()
    total = len(tests)
    print(f"\n{total - len(failures)} passed, {len(failures)} failed, out of {total}")
    if failures:
        print("failed: " + ", ".join(failures))
    if _REAL_CALLS:
        print(f"ERROR: a real effector was reached {len(_REAL_CALLS)} time(s)")
    orphans = _uncollected_tests(tests)
    if orphans:
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans or _REAL_CALLS) else 0


if __name__ == "__main__":
    raise SystemExit(main())
