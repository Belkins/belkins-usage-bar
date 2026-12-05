"""Wave 4b: a sessions folder that cannot be listed is not "no sessions".

``fleet.read_registry`` feeds every hold that keeps the default login from moving
under live followers: the compaction switch (``accounts._compaction_followers_hold``),
``bswap claude``'s rotation under followers (``bswap_cli._rotation_under_followers_refusal``)
and the panel's Restore (``fleet.followers_by_owner`` over ``fleet.unreadable_records``
of ``fleet.collect``'s notes). Each of them treats an unreadable record as a live
follower. Before 4b the folder was listed with ``Path.glob``, which swallows a
listing error and yields nothing, so a folder that exists but cannot be opened read
as an empty fleet and every one of those holds let the login move.

===  ==============================================================  ==============================================================
 #   invariant                                                        test
===  ==============================================================  ==============================================================
 1   an unlistable folder is ONE unreadable record                    :func:`test_an_unlistable_sessions_folder_is_one_unreadable_record`
 2   any listing error counts, also one raised mid-listing             :func:`test_a_listing_error_counts_as_one_unreadable_record`
 3   a missing folder is still no sessions and no unreadable record    :func:`test_a_missing_sessions_folder_still_reads_as_no_sessions`
 4   the compaction switch holds on an unlistable folder               :func:`test_the_compaction_switch_holds_on_an_unlistable_sessions_folder`
 5   bswap's rotation under followers refuses on it                    :func:`test_the_default_login_rotation_refuses_on_an_unlistable_sessions_folder`
 6   the panel's Restore sees a follower it could not read             :func:`test_the_panel_restore_counts_an_unlistable_sessions_folder`
===  ==============================================================  ==============================================================

Must run standalone without ``app.py`` or ``rumps``::

    CC_USAGE_WIDGET_NO_REVEAL=1 python3 tests/test_fleet_registry_4b.py
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import bswap_cli  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402

import test_ownership_phase2 as p2  # noqa: E402


def _record(directory: Path, stem: str, **fields: Any) -> None:
    """One live interactive registry record (this test's own pid, so it is alive)."""
    record = {"pid": os.getpid(), "kind": "interactive", "cwd": "/work/orbit", "sessionId": f"s-{stem}"}
    record.update(fields)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{stem}.json").write_text(json.dumps(record), encoding="utf-8")


@contextlib.contextmanager
def _mode(path: Path, mode: int) -> Iterator[None]:
    """*path* at *mode* for the block, its old mode back after (the temporary
    folder must stay removable, and a later step must see it readable again)."""
    old = path.stat().st_mode & 0o7777
    os.chmod(path, mode)
    try:
        yield
    finally:
        os.chmod(path, old)


def _require_permissions_bite(path: Path) -> None:
    """A process that can read anything (root) cannot run these tests: say so loudly
    rather than pass on a folder that was never actually unlistable."""
    try:
        with os.scandir(path):
            pass
    except PermissionError:
        return
    raise AssertionError(f"mode {oct(path.stat().st_mode & 0o777)} did not stop listing; run as an ordinary user")


@contextlib.contextmanager
def _scandir_as(fake: Any) -> Iterator[None]:
    """``os.scandir`` replaced for the block only; ``TemporaryDirectory`` cleanup uses
    it too, so it is put back before any folder is removed."""
    real = os.scandir
    os.scandir = fake  # type: ignore[assignment]
    try:
        yield
    finally:
        os.scandir = real  # type: ignore[assignment]


def _read(directory: Path) -> tuple[tuple[dict[str, Any], ...], int]:
    """``read_registry``, with an escaped listing error turned into this test's own
    failure: the holds catch an exception, but ``fleet.collect`` and the thinking
    guard call it bare, so it must answer, not raise."""
    try:
        return fleet.read_registry(directory)
    except OSError as exc:  # pragma: no cover - the failure being guarded
        raise AssertionError(f"read_registry raised {exc!r} instead of counting it") from None


# ---------------------------------------------------------------------------
# 1-3. read_registry itself
# ---------------------------------------------------------------------------


def test_an_unlistable_sessions_folder_is_one_unreadable_record() -> None:
    # Why: a folder we could not open may hold any number of live followers. Read
    # as "no sessions" it lets the compaction switch, the rotation and Restore move
    # the default login under sessions we simply failed to see.
    with tempfile.TemporaryDirectory() as tmp:
        sessions = Path(tmp) / "sessions"
        _record(sessions, "orbit-7c", status="busy")
        records, unreadable = _read(sessions)
        assert len(records) == 1 and unreadable == 0, (records, unreadable)
        # No permission at all, and write+search without read: neither can be listed.
        for mode in (0o000, 0o300):
            with _mode(sessions, mode):
                _require_permissions_bite(sessions)
                records, unreadable = _read(sessions)
            assert records == () and unreadable == 1, (oct(mode), records, unreadable)
        # A parent that cannot be searched hides an existing folder the same way:
        # it is not a Mac where Claude Code never ran.
        with _mode(Path(tmp), 0o600):
            _require_permissions_bite(sessions)
            records, unreadable = _read(sessions)
        assert records == () and unreadable == 1, ("unsearchable parent", records, unreadable)
        # Mended -> the record is read again and nothing is counted unreadable.
        records, unreadable = _read(sessions)
        assert len(records) == 1 and unreadable == 0, (records, unreadable)


def test_a_listing_error_counts_as_one_unreadable_record() -> None:
    # Why: permissions are one cause; an I/O error from the disk, or a folder moved
    # away while it is being listed, is the same unknown and must hold the same way.
    with tempfile.TemporaryDirectory() as tmp:
        sessions = Path(tmp) / "sessions"
        _record(sessions, "orbit-7c", status="busy")

        def _eio(_path: Any) -> Any:
            raise OSError(errno.EIO, "Input/output error")

        with _scandir_as(_eio):
            records, unreadable = _read(sessions)
        assert records == () and unreadable == 1, ("error on open", records, unreadable)

        real = os.scandir

        class _BreaksMidway:
            """Yields the first entry, then fails, as a folder going away does."""

            def __init__(self, path: Any) -> None:
                self._inner = real(path)

            def __enter__(self) -> "_BreaksMidway":
                return self

            def __exit__(self, *exc: Any) -> None:
                self._inner.close()

            def __iter__(self) -> Iterator[Any]:
                yield next(iter(self._inner))
                raise OSError(errno.EIO, "Input/output error")

        with _scandir_as(_BreaksMidway):
            records, unreadable = _read(sessions)
        assert records == () and unreadable == 1, ("error mid-listing", records, unreadable)


def test_a_missing_sessions_folder_still_reads_as_no_sessions() -> None:
    # Why: a Mac where Claude Code never ran has no sessions folder and no
    # followers. Counting that as unreadable would hold every switch forever.
    with tempfile.TemporaryDirectory() as tmp:
        assert _read(Path(tmp) / "sessions") == ((), 0)
        # A file where the folder would be is not a registry either.
        (Path(tmp) / "plain").write_text("x", encoding="utf-8")
        assert _read(Path(tmp) / "plain") == ((), 0)
        # An empty, listable folder is no sessions too.
        (Path(tmp) / "empty").mkdir()
        assert _read(Path(tmp) / "empty") == ((), 0)


# ---------------------------------------------------------------------------
# 4-6. the holds that read it
# ---------------------------------------------------------------------------


def test_the_compaction_switch_holds_on_an_unlistable_sessions_folder() -> None:
    # Why: a cross-org move of the default login at a follower's compaction drops
    # the thinking of every OTHER default-profile session mid-turn (E4). Followers
    # we cannot see are such sessions until proven otherwise.
    with p2._sandbox() as root:
        sessions = root / "sessions"
        (root / p2.accounts_mod.COMPACT_MARKS_FILENAME).write_text("", encoding="utf-8")
        p2._registry(root, "compacting", sessionId=p2.SID, status="busy", statusUpdatedAt=p2._now_ms())
        src, switcher = p2._compaction_source(root)
        assert src._maybe_switch_at_compaction() is None
        with _mode(sessions, 0o000):
            _require_permissions_bite(sessions)
            assert src._compaction_followers_hold([p2._mark()], wall_now=time.time()), "no hold reason"
            p2._append_mark(root)
            assert src._maybe_switch_at_compaction() is None
            assert switcher.switched_to == [], switcher.switched_to
        # Control: the same follower alone, readable, switches at its boundary.
        p2._append_mark(root)
        assert src._maybe_switch_at_compaction() == "ana"
        assert switcher.switched_to == ["2"], switcher.switched_to


def test_the_default_login_rotation_refuses_on_an_unlistable_sessions_folder() -> None:
    # Why: ``bswap claude`` moves the default login only when every live follower is
    # known not to be asked which account to use. A folder it could not list says
    # nothing about the followers, so the rotation must refuse, as bswap_cli's
    # rotation does with what read_registry hands it (records, unreadable).
    dialog_off = (True, "99.0.0")
    with tempfile.TemporaryDirectory() as tmp:
        sessions = Path(tmp) / "sessions"
        _record(sessions, "orbit-7c", status="idle")
        with _mode(sessions, 0o000):
            _require_permissions_bite(sessions)
            records, unreadable = _read(sessions)
        followers_present = len(records) > 0 or unreadable > 0
        assert followers_present, (records, unreadable)
        refusal = bswap_cli._rotation_under_followers_refusal(
            records, unreadable=unreadable, registry_read=True, dialog_off=dialog_off
        )
        assert refusal is not None and "could not be read" in refusal, refusal
        phrase = bswap_cli._live_followers_phrase(len(records), unreadable, True)
        assert "1 unreadable session record(s), counted as followers" in phrase, phrase
    with tempfile.TemporaryDirectory() as tmp:
        # Control: no folder at all -> no followers, nothing to refuse for.
        records, unreadable = _read(Path(tmp) / "sessions")
        assert len(records) == 0 and unreadable == 0, (records, unreadable)


def test_the_panel_restore_counts_an_unlistable_sessions_folder() -> None:
    # Why: Restore to #N is safe only when followers_by_owner is exactly {N: count};
    # an unknown follower under None must block it. The panel sees only the pass's
    # notes, so collect must write the unreadable note for an unlistable folder.
    with tempfile.TemporaryDirectory() as tmp:
        sessions = Path(tmp) / "sessions"
        _record(sessions, "orbit-7c", status="idle")
        with p2._env(CC_USAGE_WIDGET_SESSIONS_DIR=str(sessions)), _mode(sessions, 0o000):
            _require_permissions_bite(sessions)
            snapshot = fleet.collect(backup_dir=None, active_slot=1)
        assert snapshot.sessions == (), snapshot.sessions
        assert any(note.startswith("1 session record unreadable") for note in snapshot.notes), snapshot.notes
        missing = fleet.unreadable_records(snapshot.notes)
        assert missing == 1, (missing, snapshot.notes)
        assert fleet.followers_by_owner(snapshot.sessions, unreadable=missing) == {None: 1}


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Tests declared in this file but never collected (see test_regressions)."""
    source = Path(__file__).read_text(encoding="utf-8")
    declared = re.findall(r"^def (test_\w+)", source, re.MULTILINE)
    found = {name for name, _ in collected}
    return [name for name in declared if name not in found]


def _tests() -> list[tuple[str, Any]]:
    return [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]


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
        print(f"ERROR: {len(orphans)} test(s) never collected: " + ", ".join(orphans))
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
