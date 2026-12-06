"""The worktrees contract: what the menu, the CLI and the worker are written against (SPEC 14.9).

The engine (:mod:`cc_usage_widget.worktrees`) and the move (:mod:`cc_usage_widget.worktrees_trash`)
are built before the lanes that draw them. A rename, a reordered tuple or a changed default here
breaks those lanes with no failing test of their own, so every name, field, default and literal
they code against is written out below as a literal and compared.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_worktrees_contract.py
"""

from __future__ import annotations

import dataclasses
import inspect
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder or the Trash from a test

from cc_usage_widget import worktrees, worktrees_trash  # noqa: E402


def test_the_shared_tuples_and_numbers_are_the_spec_literals() -> None:
    assert worktrees.WORKTREE_STATES == (
        "in_use", "leased", "locked", "recent", "changes", "only_here", "unmerged", "merged", "gone", "unknown")
    assert worktrees.WORKTREE_MAKERS == ("claude_code", "codex", "app", "unknown")
    assert worktrees.TRASH_REFUSALS == (
        "gone", "changed", "not_a_worktree", "maker", "locked", "leased", "status_unreadable", "changes",
        "not_merged", "ignored_files", "nested", "in_use", "live_session", "recent", "other_volume", "panel_blind",
        "tier_changed")
    assert worktrees.LEASE_SECONDS == 86400.0  # 17.6: 24 hours after the folder was made
    assert worktrees.EVIDENCE_LIVE_SESSION == "made in a live session of this repository"
    assert worktrees.WORKTREE_TIERS == ("safe", "yours", "local", "work")
    assert worktrees.JUDGED_STATES == ("merged", "unmerged", "changes", "only_here")
    assert worktrees.REGENERABLE_NAMES == (
        "dist", "build", ".vercel", ".astro", ".nuxt", ".output", ".svelte-kit", ".cache", ".parcel-cache", ".vite",
        ".swc", ".eslintcache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".gradle", ".dart_tool",
        "Pods", ".wrangler", ".expo", "storybook-static", ".nyc_output", ".ipynb_checkpoints", ".venv", "venv",
        "target", ".temp")
    assert worktrees.REGENERABLE_SUFFIXES == (".egg-info",)
    assert (worktrees.LOCAL_NAMES_SHOWN, worktrees.LOCAL_NAME_CHARS) == (3, 32)
    assert (worktrees.SIZE_STEP_SECONDS, worktrees.SIZE_PERIOD_SECONDS, worktrees.SIZE_RECHECK_SECONDS) == (
        2.0, 10.0, 86400.0)
    assert worktrees.RECENT_SECONDS == 7200.0
    assert worktrees.TRASH_RULES == (
        "registered", "maker", "unlocked", "status_clean", "merged", "ignored_caches", "not_nested",
        "no_process", "untouched", "same_volume")
    assert worktrees.CACHE_NAMES == (
        "node_modules", ".next", ".turbo", "coverage", "playwright-report", "test-results", ".pnpm-store",
        ".DS_Store", "next-env.d.ts", "__pycache__")
    assert worktrees.CACHE_SUFFIXES == (".tsbuildinfo",)
    assert worktrees.GIT_FLAGS == ("--no-optional-locks", "-c", "core.fsmonitor=false")
    assert (worktrees.GIT_TIMEOUT_SECONDS, worktrees.SLICE_SECONDS) == (10.0, 2.0)
    assert (worktrees.ROOT_WALK_DEPTH, worktrees.ROOT_WALK_SECONDS) == (4, 3600.0)


def test_the_published_types_keep_their_fields_and_defaults() -> None:
    def shape(cls: type) -> list[tuple[str, Any]]:
        assert cls.__dataclass_params__.frozen, cls  # type: ignore[attr-defined]
        return [(f.name, f.default) for f in dataclasses.fields(cls)]

    none = dataclasses.MISSING
    assert shape(worktrees.Worktree) == [
        ("token", none), ("repo", none), ("name", none), ("maker", none), ("state", none), ("evidence", none),
        ("changes", None), ("ahead", None), ("age_seconds", None), ("size_min", None), ("size_partial", False),
        ("offered", False), ("refusal", ""), ("tier", ""), ("on_branch", None), ("local_count", 0),
        ("local_names", ()), ("created", None)]
    assert shape(worktrees.TrashedWorktree) == [("token", none), ("repo", none), ("name", none), ("moved_at", none)]
    snapshot = [(f.name, f.default if f.default is not none else f.default_factory)
                for f in dataclasses.fields(worktrees.WorktreeSnapshot)]
    assert snapshot == [("read_at", none), ("ok", True), ("repos", 0), ("sources", ()), ("items", ()),
                        ("trashed", ()), ("partial", False), ("notes", ()), ("repos_holding", 0),
                        ("sizes_left", 0), ("moving", None), ("moving_tier", ""),
                        ("last_batch", ()), ("last_batch_tier", ""), ("aside", None), ("counts_why", ())], snapshot
    # SPEC 18.2: the .ccd-trash line; every field required, so no surface can build one that
    # says nothing about whether its figure is still moving.
    assert shape(worktrees.Aside) == [("count", none), ("size_min", none), ("partial", none)]
    assert worktrees.ASIDE_PREFIX == ".ccd-trash"
    assert shape(worktrees.WorktreeVerdict) == [
        ("token", none), ("repo", ""), ("name", ""), ("offered", False), ("refusal", ""), ("checks", ()),
        ("tier", ""), ("on_branch", None), ("local_count", 0), ("local_names", ())]
    assert shape(worktrees_trash.TrashResult) == [
        ("outcome", none), ("token", none), ("repo", ""), ("name", ""),
        ("refusal", ""), ("message", ""), ("tier", "")]


def test_the_engine_and_the_move_keep_their_signatures() -> None:
    def params(func: Any) -> list[str]:
        return [str(p) for p in inspect.signature(func).parameters.values()]

    engine = worktrees.WorktreeEngine
    discover = inspect.signature(engine.discover).parameters
    assert list(discover) == ["self", "session_dirs", "process_dirs", "app_listed", "app_leased"], list(discover)
    assert [discover[n].kind for n in ("app_listed", "app_leased")] == [inspect.Parameter.KEYWORD_ONLY] * 2
    assert [p.split(":")[0] for p in params(engine.read_slice)] == ["self", "budget_seconds"]
    assert [p.split(":")[0] for p in params(engine.judge)] == ["self", "token"]
    assert [p.split(":")[0] for p in params(engine.path_of)] == ["self", "token"]
    kinds = {name: p.kind for name, p in inspect.signature(worktrees_trash.trash).parameters.items()}
    assert list(kinds) == ["token", "engine", "allow", "trasher", "log", "expect_created"], kinds
    assert all(kinds[n] is inspect.Parameter.KEYWORD_ONLY
               for n in ("engine", "allow", "trasher", "log", "expect_created")), kinds
    # No stamp is a group's move, unchanged; a single folder's Move passes its row's (SPEC 18.2).
    assert inspect.signature(worktrees_trash.trash).parameters["expect_created"].default is worktrees_trash.NO_STAMP
    # No allow is the rule of 14.5 (all ten rules), unchanged for the real-Trash harnesses.
    assert inspect.signature(worktrees_trash.trash).parameters["allow"].default is None
    kinds = {name: p.kind for name, p in inspect.signature(worktrees_trash.put_back).parameters.items()}
    assert list(kinds) == ["token", "engine", "mover", "log"], kinds
    assert inspect.signature(worktrees_trash.trash).parameters["trasher"].default is None
    assert inspect.signature(worktrees_trash.put_back).parameters["mover"].default is None


def test_the_names_the_worker_and_the_registry_code_against() -> None:
    """``set_session_dirs`` and the ``app_registry`` seam are what the worker lane calls (round 2
    review, S8 and C22); ``read_app_registry`` is the reader the engine uses by default."""
    init = inspect.signature(worktrees.WorktreeEngine.__init__).parameters
    assert init["app_registry"].kind is inspect.Parameter.KEYWORD_ONLY and init["app_registry"].default is None
    assert list(init)[-1] == "app_registry", list(init)
    assert [n for n in init][:2] == ["self", "runner"], list(init)
    defaults = {n: p.default for n, p in init.items() if n not in ("self", "app_registry")}
    assert defaults["walk_entry_budget"] == 200_000 and defaults["git_timeout"] == 10.0, defaults
    assert list(inspect.signature(worktrees.WorktreeEngine.set_session_dirs).parameters) == ["self", "dirs"]
    assert inspect.signature(worktrees.WorktreeEngine.set_session_dirs).return_annotation in (None, "None")
    reader = inspect.signature(worktrees.read_app_registry).parameters
    assert list(reader) == ["path"] and reader["path"].default is None, reader
    assert worktrees.APP_REGISTRY_PATH == "~/Library/Application Support/Claude/git-worktrees.json"


def test_one_token_pattern_checks_every_token_token_for_gives() -> None:
    """The engine's size file, the worker's command payloads and the command line check a token's
    shape before anything is read. Three copies of the pattern could drift from ``token_for`` and
    refuse every real token in one place only; so there is one, ``worktrees.TOKEN_RE``, and it takes
    what ``token_for`` gives: ``wt:`` and ten hex characters."""
    token = worktrees.token_for("/work/orbit/.git/worktrees/lane-a")
    assert re.fullmatch(r"wt:[0-9a-f]{10}", token) and worktrees.TOKEN_RE.fullmatch(token), token
    for bad in ("wt:0123456789a", "wt:012345678", "wt:ABCDEF0123", "/work/orbit", "wt:01234 6789"):
        assert worktrees.TOKEN_RE.fullmatch(bad) is None, bad
    root = Path(worktrees.__file__).resolve().parent
    for name in ("app.py", "bswap_cli.py", "worktrees_job.py", "worktrees_trash.py"):
        source = (root / name).read_text(encoding="utf-8")
        assert "wt:[0-9a-f]" not in source, f"{name} keeps its own copy of the token pattern"


def test_the_move_keeps_its_outcomes_and_put_back_refusals() -> None:
    m = worktrees_trash
    assert (m.OUTCOME_MOVED, m.OUTCOME_REFUSED, m.OUTCOME_SUPPRESSED, m.OUTCOME_FAILED) == (
        "moved", "refused", "suppressed", "failed")
    assert m.PUT_BACK_REFUSALS == ("not_in_trash", "trash_item_gone", "registration_gone", "place_taken")
    assert m.NO_REVEAL_ENV == "CC_USAGE_WIDGET_NO_REVEAL"
    result = m.TrashResult("refused", "wt:0123456789", "orbit", "lane-a", refusal="maker")
    assert m.log_line(result) == "worktrees · orbit · lane-a · refused · maker"
    assert m.log_line(m.TrashResult("moved", "wt:0123456789", "orbit", "lane-a")) == "worktrees · orbit · lane-a · moved"
    assert m.log_line(m.TrashResult("moved", "wt:0123456789", "orbit", "lane-a", tier="yours")) == (
        "worktrees · orbit · lane-a · yours · moved")


def test_the_evidence_phrases_are_the_spec_words() -> None:
    w = worktrees
    assert (w.EVIDENCE_SESSION, w.EVIDENCE_PROCESS) == ("a session works here", "a process works here")
    assert w.EVIDENCE_LEASED == "the app keeps it for a session"
    assert w.EVIDENCE_LOCKED == "locked"
    assert w.evidence_recent(34 * 60) == "changed 34 min ago"
    assert w.evidence_changes(3) == "3 uncommitted or untracked"
    assert w.evidence_only_here(2) == "2 commits on no branch: only this folder holds them"
    assert w.evidence_unmerged(5) == "5 commits not in main"
    assert w.EVIDENCE_MERGED == "clean, merged into main (as of the last fetch)"
    assert w.EVIDENCE_GONE == "git still lists it; the folder is gone"
    assert w.EVIDENCE_UNKNOWN == "could not be read"


def test_the_real_effectors_are_not_public_names() -> None:
    """A caller cannot reach the Trash or a rename except through :func:`trash` and
    :func:`put_back`, which hold the test switch."""
    public = sorted(n for n, v in vars(worktrees_trash).items()
                    if not n.startswith("_") and inspect.isfunction(v) and v.__module__ == worktrees_trash.__name__)
    # ``allowed_tiers`` and ``stamp_ok`` only read a tier list or a stamp (shared with
    # ``worktrees_job.trash_ask``): they move nothing.
    assert public == ["allowed_tiers", "log_line", "put_back", "refusal_sentence", "stamp_ok", "trash"], public
    source = Path(worktrees_trash.__file__).read_text(encoding="utf-8")
    assert source.count("trashItemAtURL_resultingItemURL_error_(") == 1
    assert "prune" not in re.sub(r'""".*?"""|#.*', "", source, flags=re.S), "no prune in the code"
    engine_source = Path(worktrees.__file__).read_text(encoding="utf-8")
    for verb in ("prune", "remove", "repair", "rmtree", "os.rename", "unlink", "trashItemAtURL"):
        assert verb not in re.sub(r'""".*?"""|#.*', "", engine_source, flags=re.S), verb


def test_the_modules_import_bare_with_warnings_as_errors() -> None:
    """The CLI runs on a bare interpreter: both modules import with ``rumps`` and
    ``claude_swap`` masked, under ``-W error``, and without loading PyObjC."""
    code = (
        "import sys\n"
        "sys.modules['claude_swap'] = None\n"
        "sys.modules['rumps'] = None\n"
        "from cc_usage_widget import worktrees, worktrees_trash\n"
        "print('ok', worktrees.WORKTREE_STATES[0], 'Foundation' in sys.modules, 'objc' in sys.modules)\n"
    )
    done = subprocess.run([sys.executable, "-W", "error", "-c", code], cwd=str(Path(__file__).resolve().parents[1]),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "ok in_use False False", (done.stdout, done.stderr)


# ---------------------------------------------------------------------------


def _tests() -> list[tuple[str, Any]]:
    items = [(name, obj) for name, obj in globals().items() if name.startswith("test_") and callable(obj)]
    return sorted(items, key=lambda pair: pair[1].__code__.co_firstlineno)


def _uncollected_tests(collected: list[tuple[str, Any]]) -> list[str]:
    """Test names in the SOURCE that never reached ``globals()``."""
    try:
        source = Path(__file__).read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - the file is right there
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
        print(
            f"ERROR: {len(orphans)} test(s) are defined in this file but were never "
            f"collected — they sit below the `if __name__` guard: " + ", ".join(orphans)
        )
    return 1 if (failures or orphans) else 0


if __name__ == "__main__":
    raise SystemExit(main())
