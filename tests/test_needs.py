"""What needs the person (``SPEC-CAPACITY.md`` 17.1) and the quota half going stale (17.3).

One answer to "which session needs me", made once in :mod:`cc_usage_widget.needs` and printed
by every surface in its own words. What each test defends, and why it matters:

===  =========================================================================  ===================================================================
 1   every kind has its literal words, in the order every surface lists          :func:`test_every_kind_has_its_words_and_the_surfaces_order`
 2   asking wins over every other state: the session cannot go on without a pick :func:`test_asking_wins_over_waiting_credits_and_a_limit`
 3   a limit is open only when the account can serve it, by admission's own rule :func:`test_a_limit_is_open_only_when_admission_admits_the_account`
 4   unknown is never open: no owner, unread usage, a noted account              :func:`test_the_three_unknowns_are_blocked_and_never_open`
 5   the longest wait first, an unread stamp last, then the name                 :func:`test_the_order_is_the_longest_wait_first_then_the_name`
 6   the count leaves the blocked out; each sentence form, the empty one too     :func:`test_each_sentence_form_and_the_count_leaves_blocked_out`
 7   the limit rule has one spelling: the CLI's lines read the same functions    :func:`test_the_command_line_reads_the_one_limit_rule_byte_for_byte`
 8   no path, branch or session id reaches words, tip, sentence or JSON          :func:`test_a_canary_path_branch_and_session_id_reach_nothing`
 9   the JSON is an allow-list, key by key                                       :func:`test_the_json_is_an_allow_list_key_by_key`
10   the worker publishes the answer, keeps it while unchanged, None on failure  :func:`test_the_worker_publishes_keeps_and_drops_the_answer`
11   a stale usage reading is not a yes, worded like the machine's               :func:`test_a_stale_quota_is_unknown_never_yes`
12   the badge counts Capacity only while it is on and current                   :func:`test_the_title_badge_counts_capacity_only_while_on_and_current`
13   bswap capacity prints the sentence, sessions lists the items, JSON keys     :func:`test_bswap_capacity_prints_and_serialises_the_answer`
14   the native menus print the sentence above the session rows                  :func:`test_the_native_menus_print_the_sentence_above_the_rows`
===  =========================================================================  ===================================================================

Fixtures are literals with synthetic names (``orbit-7c``, ``/work/orbit``, ``pat@example.com``).
No live process is read or signalled, and no account is switched.

Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_needs.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test
os.environ.setdefault("CC_USAGE_WIDGET_HOME", tempfile.mkdtemp(prefix="needs-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import bswap_cli, capacity, control, fleet, needs  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine, Runaway  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, AccountRow, normalize_settings  # noqa: E402

GIB = 1024**3
NOW = time.mktime((2026, 12, 5, 15, 0, 0, 0, 0, -1))
"""A fixed local afternoon: ``21:30`` and ``23:00`` are later today, ``21:30`` the sooner."""
CANARY = "NEEDS_CANARY_8K4_do_not_leak"


def _sid(n: int) -> str:
    return f"{n:08x}-bbbb-4000-8000-{n:012x}"


def _row(pid: int, *, status: str = "idle", slot: int | None = 1, since: float | None = None, **over: Any) -> fleet.SessionRow:
    base: dict[str, Any] = dict(
        pid=pid, cwd=f"/work/orbit-{pid}", name=f"orbit-{pid}", status=status, slot=slot, session_id=_sid(pid),
        status_since=NOW - 60 if since is None else since, entrypoint="cli", proc_start=float(int(NOW - 3600)),
    )
    base.update(over)
    return fleet.SessionRow(**base)


def _acct(slot: int, alias: str, **over: Any) -> AccountRow:
    base: dict[str, Any] = dict(slot=slot, alias=alias, email=f"{alias}@example.com", is_active=slot == 1,
                                five_hour_pct=20.0, seven_day_pct=10.0, usage_age_seconds=30.0)
    base.update(over)
    return AccountRow(**base)


ACCOUNTS = (
    _acct(1, "main"),
    _acct(2, "studio", seven_day_pct=99.0, seven_day_resets_at="23:00"),
    _acct(4, "dock", five_hour_pct=99.0, five_hour_resets_at="21:30"),
)


def _room(rows: tuple[Any, ...], accounts: tuple[AccountRow, ...] = ACCOUNTS) -> control.ControlRoom:
    aliases = {row.slot: row.alias for row in accounts}
    return control.build(rows, None, None, control.QuotaGate(), account_of=lambda slot: aliases.get(slot, ""),
                         now=NOW, settings={"capacity_enabled": False})


def _answer(rows: tuple[Any, ...], accounts: tuple[AccountRow, ...] = ACCOUNTS, **kw: Any) -> needs.NeedsYou:
    return needs.build(_room(rows, accounts), rows, accounts, now=NOW, **kw)


def _kinds(answer: needs.NeedsYou) -> list[tuple[str, str]]:
    return [(item.kind, item.name) for item in answer.items]


def test_a_waits_words_say_how_long_and_a_blocks_words_say_until_when() -> None:
    """The right cell showed a wait's length before this answer existed, and which session has
    waited longest is what the person scans the column for: an item keeps it. A stop its account
    cannot lift yet says until when where the clock fits; a weekday and a time do not, so that
    row keeps the word and its tip keeps the clock. Ten characters at most, and never a guess."""
    weekly = ACCOUNTS[:1] + (_acct(2, "studio", seven_day_pct=99.0, seven_day_resets_at="Thu 20:25"),)
    rows = (
        _row(21, status="waiting", since=NOW - 1000),
        _row(22, status="waiting", status_since=None),
        _row(23, hit_rate_limit=True, slot=2, limit_since=NOW - 200),
    )
    by_name = {item.name: item for item in _answer(rows).items}
    assert by_name["orbit-21"].words == "15m+", by_name["orbit-21"]
    assert by_name["orbit-22"].words == "waiting", "an unread start is the plain word, never a time"
    assert by_name["orbit-23"].words == "till 23:00", by_name["orbit-23"]
    long_label = {item.name: item for item in _answer(rows, weekly).items}["orbit-23"]
    assert long_label.words == "blocked" and "Thu 20:25" in long_label.tip, long_label
    for answer in (_answer(rows), _answer(rows, weekly)):
        assert all(len(item.words) <= 10 for item in answer.items), [item.words for item in answer.items]


# ---------------------------------------------------------------------------
# the model
# ---------------------------------------------------------------------------


def test_every_kind_has_its_words_and_the_surfaces_order() -> None:
    """A row's right cell draws ``words`` (54 pt at the caption size: ten characters at
    most), and every surface lists the kinds in one order. A working or idle session needs
    nobody and is no item; a helper never is a row."""
    assert needs.KINDS == ("asking", "waiting", "open", "credits", "blocked")
    assert needs.NOW_KINDS == ("asking", "waiting", "open", "credits")
    assert needs.NEEDS_SCHEMA == "bswap.needs/1"
    assert dict(needs.WORDS) == {"asking": "account?", "waiting": "waiting", "open": "can go on",
                                 "credits": "no credits", "blocked": "blocked"}
    assert all(len(words) <= 10 for words in needs.WORDS.values())
    rows = (
        _row(10, status="idle"),
        _row(11, status="busy"),
        _row(12, status="waiting"),
        _row(13, latched_credits=True, limit_since=NOW - 300),
        _row(14, hit_rate_limit=True, slot=2, limit_since=NOW - 200),
        _row(15, hit_rate_limit=True, slot=1, limit_since=NOW - 100),
        _row(16, status="waiting", awaiting_account_choice=True),
        _row(17, status="waiting", entrypoint="sdk-cli"),
    )
    answer = _answer(rows)
    assert _kinds(answer) == [("asking", "orbit-16"), ("waiting", "orbit-12"), ("open", "orbit-15"),
                              ("credits", "orbit-13"), ("blocked", "orbit-14")], _kinds(answer)
    # The waiting one says how long (it began 60 s ago) and the blocked one until when.
    assert [item.words for item in answer.items] == ["account?", "<5m", "can go on", "no credits", "till 23:00"]
    assert (answer.count, answer.blocked) == (4, 1), answer
    assert answer.items[2].account == "main" and answer.items[4].account == "studio", answer.items
    assert answer.items[4].until == "23:00" and answer.items[4].why == "", answer.items[4]
    assert all(item.until == "" for item in answer.items[:4]), "until is filled for blocked only"
    assert answer.items[3].since == NOW - 300, "a credits stop starts at the stop record's own time"
    assert answer.items[1].since == NOW - 60, "a wait starts at the state's stamp"
    assert all(item.tip.endswith(".") and "\n" not in item.tip for item in answer.items)


def test_asking_wins_over_waiting_credits_and_a_limit() -> None:
    """The session cannot go on until the person picks an account, whatever else it says."""
    for over in ({"status": "waiting"}, {"latched_credits": True}, {"hit_rate_limit": True}):
        answer = _answer((_row(20, awaiting_account_choice=True, **over),))
        assert _kinds(answer) == [("asking", "orbit-20")], (over, _kinds(answer))
        assert answer.count == 1 and answer.items[0].words == "account?"


def test_a_limit_is_open_only_when_admission_admits_the_account() -> None:
    """Rule 4: the account is the transcript's own (``owner_account_slot``) before the slot
    it runs on, and it is open only when pinned admission admits it: studio's weekly window
    at 99 % is over the 85 % ceiling, dock's five-hour one at 99 % over its 92 %. The clock
    is that account's full window, verbatim."""
    answer = _answer((
        _row(30, hit_rate_limit=True, slot=2, owner_account_slot=1),  # runs on studio, belongs to main
        _row(31, hit_rate_limit=True, slot=1, owner_account_slot=2),
        _row(32, hit_rate_limit=True, slot=4),
    ))
    by_name = {item.name: item for item in answer.items}
    assert (by_name["orbit-30"].kind, by_name["orbit-30"].account) == ("open", "main"), by_name["orbit-30"]
    assert (by_name["orbit-31"].kind, by_name["orbit-31"].account, by_name["orbit-31"].until) == ("blocked", "studio", "23:00")
    assert (by_name["orbit-32"].kind, by_name["orbit-32"].until) == ("blocked", "21:30"), by_name["orbit-32"]
    assert "23:00" in by_name["orbit-31"].tip and "7d" in by_name["orbit-31"].tip, by_name["orbit-31"].tip
    # The setting moves the ceiling, as it does for `bswap claude N`: at 99.5 % studio admits.
    loose = _answer((_row(31, hit_rate_limit=True, slot=1, owner_account_slot=2),),
                    settings={"pinned_admission_max_pct": 99.5})
    assert _kinds(loose) == [("open", "orbit-31")], _kinds(loose)


def test_the_three_unknowns_are_blocked_and_never_open() -> None:
    """Rule 5. An account nobody knows, one whose usage was not read (no figure, or a read old
    enough to be marked stale) and one carrying a note all look admissible on their last-good
    figures; calling them open would send the person to resume on a dead or full login."""
    accounts = ACCOUNTS + (
        _acct(5, "blank", five_hour_pct=None, seven_day_pct=None),
        _acct(6, "old", usage_age_seconds=10_000.0),
        _acct(7, "noted"),
    )
    rows = (
        _row(40, hit_rate_limit=True, slot=9),  # slot 9 is in no roster
        _row(41, hit_rate_limit=True, slot=5),
        _row(42, hit_rate_limit=True, slot=6),
        _row(43, hit_rate_limit=True, slot=7),
        _row(44, hit_rate_limit=True, slot=None),
    )
    answer = _answer(rows, accounts, notes={7: "re-login needed"})
    got = {item.name: (item.kind, item.why, item.until) for item in answer.items}
    assert got == {
        "orbit-40": ("blocked", "owner_unknown", ""),
        "orbit-41": ("blocked", "usage_unread", ""),
        "orbit-42": ("blocked", "usage_unread", ""),
        "orbit-43": ("blocked", "noted", ""),
        "orbit-44": ("blocked", "owner_unknown", ""),
    }, got
    assert answer.count == 0 and answer.blocked == 5
    assert answer.sentence == "Nothing needs you now · 5 blocked", answer.sentence
    # The same rows with the note gone and fresh usage: open, so it was the unknown that held them.
    fresh = ACCOUNTS + (_acct(5, "blank"), _acct(6, "old"), _acct(7, "noted"))
    assert [i.kind for i in _answer(rows[1:4], fresh).items] == ["open", "open", "open"]


def test_an_ordinary_six_minute_old_reading_does_not_block_a_stopped_session() -> None:
    """The account runtime reads usage about every five minutes, so a figure is up to six
    minutes old in ordinary running and the menu's five-minute mark is set for part of every
    cycle. A stopped session judged by that mark turned from can go on to blocked and back
    every few minutes. The answers' own floor is fifteen minutes: under it a reading with room
    is open, over it the account's usage is unread and the session is blocked."""
    row = (_row(45, hit_rate_limit=True, slot=6),)
    for age, want in ((30.0, "open"), (310.0, "open"), (360.0, "open"), (890.0, "open"), (910.0, "blocked")):
        accounts = ACCOUNTS + (_acct(6, "side", usage_age_seconds=age),)
        (item,) = _answer(row, accounts).items
        assert item.kind == want and (item.why == "usage_unread") == (want == "blocked"), (age, item)


def test_a_stopped_sessions_answer_is_about_its_own_account_never_the_organisations() -> None:
    """17.1 rule 4: the account is the transcript's own (``owner_account_slot``), else the slot
    the session runs on. A row's words mean that typing continue in THAT session works, and it
    spends its own account: with no recorded owning account, a session on main (99 % of its
    five hours, over admission's 92 %) whose organisation's representative is studio-fresh (5 %)
    is blocked on main until main's clock, never open on the other account's room."""
    accounts = (_acct(1, "main", five_hour_pct=99.0, five_hour_resets_at="21:30"),
                _acct(2, "spare", five_hour_pct=5.0, seven_day_pct=5.0))
    (item,) = _answer((_row(33, hit_rate_limit=True, slot=1, owner_slot=2, limit_since=NOW - 100),), accounts).items
    assert (item.kind, item.account, item.until) == ("blocked", "main", "21:30"), item
    # Control: when the transcript names spare as its own account, spare is whose room it is.
    (own,) = _answer((_row(34, hit_rate_limit=True, slot=1, owner_slot=1, owner_account_slot=2,
                           limit_since=NOW - 100),), accounts).items
    assert (own.kind, own.account) == ("open", "spare"), own


def test_handoff_keeps_the_organisations_owner_for_its_recovery_commands() -> None:
    """``bswap handoff`` resolves a stopped session's owner through the organisation's owner slot
    when the transcript names no account, and prints its recovery commands for that slot, as it
    did before the needs answer stopped reading that slot: the session runs on slot 9, its
    organisation's owner is slot 7, and the command resumes on 7."""
    import contextlib
    import io

    import test_ownership_phase3 as p3
    from cc_usage_widget import accounts as accounts_mod
    from cc_usage_widget.state import SettingsStore

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        now = 1_800_000_000.0
        rows = [p3._row(7, "owner-7", is_active=True, five_hour_pct=100.0, seven_day_pct=92.0,
                        five_hour_resets_at=p3._iso(now + 3600)),
                p3._row(9, "fresh-9", is_active=False, five_hour_pct=10.0, seven_day_pct=12.0)]
        sess = SimpleNamespace(pid=5151, cwd=str(td_p), name="latched-work", status="idle", slot=9, pinned=False,
                               owner_slot=7, owner_account_slot=None, org_shifted=True, latched_credits=True,
                               hit_rate_limit=False, session_id="sess-latched-98")
        store = SettingsStore(path=td_p / "settings.json")
        store.load()
        with p3._patch_attrs([
            (bswap_cli, "_backup_dir", lambda: td_p),
            (bswap_cli, "_now_ts", lambda: now),
            (bswap_cli, "_widget_settings_store", lambda: store),
            (accounts_mod, "create_account_source", lambda: p3._FakeAccountSource(rows)),
            (fleet, "account_identities", lambda bdir: {7: ("a7@x", "org-7"), 9: ("a9@x", "org-9")}),
            (fleet, "collect", lambda **kw: fleet.FleetSnapshot(sessions=(sess,))),
        ]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = bswap_cli._cmd_handoff(["sess-latched-98"])
    out = p3._plain(buf.getvalue())
    assert rc == 0 and "bswap claude 7 -- --resume sess-latched-98" in out, out


def test_a_stop_after_the_last_reading_is_not_open_until_a_reading_after_it() -> None:
    """Rule 5, unknown is never open. (a) One window alone is a read: which windows an account
    has is its plan's shape (the build Mac's active account reports a seven-day and a scoped
    window and no five-hour one), so an account with one figure and a fresh read can be open; a
    rule asking for both would block every session stopped on such an account for good. Only
    no figure at all, or a stale read, is ``usage_unread``. (b) A session stopped at a limit one second ago on an account whose
    figures were read 30 s ago: the stop is newer evidence than the figures, so the item stays
    blocked with ``usage_unread`` until a reading taken after the stop arrives. The stop's time
    is the fleet row's ``limit_since``; with no such time the rule is as before (open)."""
    half = ACCOUNTS[:1] + (_acct(2, "studio", five_hour_pct=3.0, seven_day_pct=None),)
    (item,) = _answer((_row(35, hit_rate_limit=True, slot=2, limit_since=NOW - 100),), half).items
    assert (item.kind, item.why) == ("open", ""), item
    week_only = ACCOUNTS[:1] + (_acct(2, "studio", five_hour_pct=None, seven_day_pct=3.0),)
    (item,) = _answer((_row(35, hit_rate_limit=True, slot=2, limit_since=NOW - 100),), week_only).items
    assert (item.kind, item.why) == ("open", ""), item
    none = ACCOUNTS[:1] + (_acct(2, "studio", five_hour_pct=None, seven_day_pct=None),)
    (item,) = _answer((_row(35, hit_rate_limit=True, slot=2, limit_since=NOW - 100),), none).items
    assert (item.kind, item.why, item.until) == ("blocked", "usage_unread", ""), item
    low = ACCOUNTS[:1] + (_acct(2, "studio", five_hour_pct=3.0, seven_day_pct=4.0, usage_age_seconds=30.0),)
    (after,) = _answer((_row(36, hit_rate_limit=True, slot=2, limit_since=NOW - 1),), low).items
    assert (after.kind, after.why) == ("blocked", "usage_unread"), after
    assert after.tip == ("orbit-36 stopped at a usage limit, and studio's usage was not read since the stop, "
                         "so it is not called open."), after.tip
    assert len(after.words) <= 10 and after.words == "blocked", after.words
    # The reading's time counts from when the account rows were published, not from now.
    (late,) = _answer((_row(37, hit_rate_limit=True, slot=2, limit_since=NOW - 60),), low,
                      accounts_at=NOW - 40).items
    assert (late.kind, late.why) == ("blocked", "usage_unread"), "read at NOW-70, before the stop at NOW-60"
    # Controls: a reading taken after the stop, and a stop whose time is not known, are open.
    (fresh,) = _answer((_row(38, hit_rate_limit=True, slot=2, limit_since=NOW - 31),), low).items
    assert fresh.kind == "open", fresh
    (untimed,) = _answer((_row(39, hit_rate_limit=True, slot=2, limit_since=None),), low).items
    assert untimed.kind == "open", untimed
    # A stop with a known time and a reading whose time is not known is not open either.
    ageless = ACCOUNTS[:1] + (_acct(2, "studio", five_hour_pct=3.0, seven_day_pct=4.0, usage_age_seconds=None),)
    (blind,) = _answer((_row(38, hit_rate_limit=True, slot=2, limit_since=NOW - 31),), ageless).items
    assert (blind.kind, blind.why) == ("blocked", "usage_unread"), blind


def test_the_order_is_the_longest_wait_first_then_the_name() -> None:
    """Rule 6: by kind, then the longest wait first (the oldest stamp), an unread stamp last,
    then the name, so two refreshes never shuffle rows that did not change."""
    rows = (
        _row(50, status="waiting", since=NOW - 60, name="beta"),
        _row(51, status="waiting", since=NOW - 900, name="gamma"),
        _row(52, status="waiting", since=None, name="alpha", status_since=None),
        _row(53, status="waiting", since=NOW - 60, name="alpha"),
    )
    answer = _answer(rows)
    assert [item.name for item in answer.items] == ["gamma", "alpha", "beta", "alpha"], _kinds(answer)
    assert answer.items[-1].since is None and answer.items[-1].pid == 52


def test_each_sentence_form_and_the_count_leaves_blocked_out() -> None:
    """Rule 7, word for word. The count is what the badge shows: blocked sessions are told
    apart, after a dot, with the soonest clock that is known."""
    full = _answer((
        _row(60, status="waiting", awaiting_account_choice=True),
        _row(61, status="waiting"), _row(62, status="waiting"),
        _row(63, hit_rate_limit=True, slot=1),
        _row(64, latched_credits=True),
        _row(65, hit_rate_limit=True, slot=2),
        _row(66, hit_rate_limit=True, slot=4),
    ))
    assert full.sentence == ("5 need you: 1 asks for an account, 2 waiting, 1 can continue, 1 out of credits"
                             " · 2 blocked until 21:30"), full.sentence
    assert (full.count, full.blocked) == (5, 2)
    one = _answer((_row(67, status="waiting"),))
    assert one.sentence == "1 needs you: 1 waiting" and one.count == 1, one.sentence
    two = _answer((_row(68, status="waiting", awaiting_account_choice=True), _row(69, status="waiting"),
                   _row(70, status="waiting")))
    assert two.sentence == "3 need you: 1 asks for an account, 2 waiting", two.sentence
    clockless = _answer((_row(71, status="waiting"), _row(72, hit_rate_limit=True, slot=9)))
    assert clockless.sentence == "1 needs you: 1 waiting · 1 blocked", clockless.sentence
    only = _answer((_row(73, hit_rate_limit=True, slot=2),))
    assert only.sentence == "Nothing needs you now · 1 blocked until 23:00", only.sentence
    assert only.count == 0 and only.blocked == 1
    calm = _answer((_row(74, status="busy"), _row(75, status="idle")))
    assert (calm.sentence, calm.count, calm.blocked, calm.items) == ("", 0, 0, ()), calm
    assert needs.build(None, (), (), now=NOW).sentence == ""


# ---------------------------------------------------------------------------
# one spelling of the limit rule
# ---------------------------------------------------------------------------


def _cli_row(**k: Any) -> AccountRow:
    base: dict[str, Any] = dict(slot=3, alias="orbit", email="pat@example.com", is_active=False)
    base.update(k)
    return AccountRow(**base)


RESET_CASES = {
    # Literals printed by the command line before the rule moved into needs.py (a6fc90f), at NOW_CLI, TZ=UTC.
    "fable_full": (_cli_row(scoped_windows=(("Fable", 90.0),), scoped_resets_at=(("Fable", "2026-11-18T20:00:00+00:00"),),
                            seven_day_pct=40.0, seven_day_resets_at="2026-11-20T08:00:00+00:00"),
                   "Fable resets in 8h 53m", ("Fable", "2026-11-18T20:00:00+00:00")),
    "seven": (_cli_row(scoped_windows=(("Fable", 10.0),), seven_day_pct=50.0, seven_day_resets_at="2026-11-20T08:00:00+00:00",
                       five_hour_resets_at="2026-11-18T09:00:00+00:00"),
              "7d resets in 1d 20h", ("7d", "2026-11-20T08:00:00+00:00")),
    "seven_expired": (_cli_row(seven_day_pct=99.0, seven_day_resets_at="2026-11-01T08:00:00+00:00",
                               expired_windows=("seven_day",), five_hour_resets_at="2026-11-18T09:00:00+00:00"),
                      "5h resets 2026-11-18T09:00:00+00:00", ("5h", "2026-11-18T09:00:00+00:00")),
    "fallback": (_cli_row(scoped_resets_at=(("Fable", "2026-11-19T10:00:00+00:00"),),
                          seven_day_resets_at="2026-11-01T08:00:00+00:00", expired_windows=("seven_day",)),
                 "resets in 22h 53m", ("", "2026-11-19T10:00:00+00:00")),
    "nothing": (_cli_row(), "reset time unknown", ("", "")),
}
NOW_CLI = 1_795_000_000.0


def test_the_command_line_reads_the_one_limit_rule_byte_for_byte() -> None:
    """``bswap sessions`` and ``bswap handoff`` print "resume on owner after reset" with a
    countdown; the panel says open or blocked until a clock. Both read :func:`needs.reset_clock`,
    :func:`needs.limit_slot` and :func:`needs.limit_owner`, so a second spelling cannot drift:
    the command line's words are unchanged, and replacing the shared rule moves the command line."""
    saved_now = bswap_cli._now_ts
    bswap_cli._now_ts = lambda: NOW_CLI  # type: ignore[assignment]
    try:
        for name, (row, printed, clock) in RESET_CASES.items():
            assert needs.reset_clock(row, max_pct=85.0) == clock, (name, needs.reset_clock(row))
            assert bswap_cli._owner_reset_display(row, max_pct=85.0) == printed, (name, bswap_cli._owner_reset_display(row))
        assert bswap_cli._owner_reset_display(None) == "reset time unknown"
        saved_clock = needs.reset_clock
        needs.reset_clock = lambda row, max_pct=85.0: ("7d", "Planted 01:00")  # type: ignore[assignment]
        try:
            assert bswap_cli._owner_reset_display(RESET_CASES["nothing"][0]) == "7d resets Planted 01:00"
        finally:
            needs.reset_clock = saved_clock  # type: ignore[assignment]
    finally:
        bswap_cli._now_ts = saved_now  # type: ignore[assignment]
    # The account a stopped session spends (17.1 rule 4): the transcript's own account, else the
    # slot it runs on. bswap handoff's recovery commands keep the organisation's owner in between.
    assert needs.limit_slot(SimpleNamespace(owner_account_slot=2, owner_slot=3, slot=4)) == 2
    assert needs.limit_slot(SimpleNamespace(owner_account_slot=None, owner_slot=3, slot=4)) == 4
    assert needs.limit_slot(SimpleNamespace(owner_account_slot=None, owner_slot=None, slot=4)) == 4
    assert needs.limit_slot(SimpleNamespace(owner_account_slot=2, owner_slot=3, slot=4), org_owner=True) == 2
    assert needs.limit_slot(SimpleNamespace(owner_account_slot=None, owner_slot=3, slot=4), org_owner=True) == 3
    assert needs.limit_slot(SimpleNamespace(owner_account_slot=None, owner_slot=None, slot=4), org_owner=True) == 4
    assert needs.limit_slot(None) is None and needs.limit_slot(None, org_owner=True) is None
    # handoff's "is the owner spent" is the shared rule's rejection, exactly admission's own.
    ctx = SimpleNamespace(sentinels={}, row_list=list(ACCOUNTS), fable_guard=False, pin_max_pct=85.0,
                          pin_min_eta=45.0, src=None, scoped_fallback_active=False)
    for row in ACCOUNTS:
        shared = bswap_cli._AdmissionContext.limit_owner(ctx, row)  # type: ignore[arg-type]
        direct = bswap_cli._AdmissionContext.admission_reason(ctx, row)  # type: ignore[arg-type]
        assert shared.rejection == direct, (row.alias, shared, direct)
    assert [bswap_cli._AdmissionContext.limit_owner(ctx, row).rejection is None for row in ACCOUNTS] == [True, False, False]  # type: ignore[arg-type]
    saved_owner = needs.limit_owner
    needs.limit_owner = lambda row, **_k: needs.LimitOwner(slot=None, rejection="planted")  # type: ignore[assignment]
    try:
        assert bswap_cli._AdmissionContext.limit_owner(ctx, ACCOUNTS[0]).rejection == "planted"  # type: ignore[arg-type]
    finally:
        needs.limit_owner = saved_owner  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# privacy and JSON
# ---------------------------------------------------------------------------


def test_the_admission_defaults_are_the_accounts_constants_not_copies() -> None:
    """A stopped session is called open only when pinned admission would admit its account, and
    the command line prints the reset it waits for against the same ceiling. A typed copy of 85 %
    or 45 minutes in needs.py or bswap_cli.py would keep the old figure when the accounts default
    moves, and the panel and ``bswap`` would disagree. Each default is the accounts module's own
    object, not an equal number."""
    import inspect

    from cc_usage_widget import accounts

    ceiling, eta = accounts.DEFAULT_PINNED_ADMISSION_MAX_PCT, accounts.DEFAULT_PINNED_ADMISSION_MIN_ETA_MIN
    assert needs.DEFAULT_MAX_PCT is ceiling and needs.DEFAULT_MIN_ETA_MIN is eta
    for func in (bswap_cli._owner_reset_display, bswap_cli._print_latched_recovery_options):
        assert inspect.signature(func).parameters["max_pct"].default is ceiling, func.__name__
    for func in (needs.reset_clock, needs.limit_owner):
        assert inspect.signature(func).parameters["max_pct"].default is ceiling, func.__name__
    assert inspect.signature(needs.limit_owner).parameters["min_eta_min"].default is eta
    # The settings' own defaults say the same figures (the settings file is the person's).
    assert (SETTINGS_DEFAULTS["pinned_admission_max_pct"], SETTINGS_DEFAULTS["pinned_admission_min_eta_min"]) == (
        ceiling, eta)


def test_a_canary_path_branch_and_session_id_reach_nothing() -> None:
    """A row's place is a folder's short name and its name is what the rows draw; the folder
    above, the branch and the session id never reach a word, a tip, the sentence or JSON."""
    rows = tuple(
        SimpleNamespace(pid=80 + n, cwd=f"/clients/{CANARY}/orbit-7c", name="", status=status,
                        session_id=f"{CANARY}-{n}", branch=f"feature/{CANARY}", slot=slot, entrypoint="cli",
                        status_since=NOW - 60, proc_start=float(int(NOW - 3600)), hit_rate_limit=limit,
                        latched_credits=False, limit_since=None, awaiting_account_choice=ask,
                        owner_account_slot=None, owner_slot=None, mapped_slot=None, pinned=False, org_shifted=False)
        for n, (status, slot, limit, ask) in enumerate((("waiting", 1, False, True), ("waiting", 1, False, False),
                                                        ("idle", 1, True, False), ("idle", 2, True, False),
                                                        ("idle", 9, True, False)))
    )
    answer = _answer(rows)
    assert len(answer.items) == 5, _kinds(answer)
    blob = json.dumps(needs.to_json(answer)) + answer.sentence
    blob += "".join(item.words + item.tip + item.name + item.place for item in answer.items)
    assert CANARY not in blob, blob
    assert "/" not in blob.replace("/1", ""), blob
    assert all(item.place == "orbit-7c" for item in answer.items), answer.items


def test_the_json_is_an_allow_list_key_by_key() -> None:
    """Agents read these keys; ``asdict`` would carry the pid and the tip with it."""
    answer = _answer((_row(90, status="waiting"), _row(91, hit_rate_limit=True, slot=2)))
    doc = needs.to_json(answer)
    assert list(doc) == ["schema", "count", "blocked", "sentence", "items"], list(doc)
    assert doc["schema"] == "bswap.needs/1" and (doc["count"], doc["blocked"]) == (1, 1)
    assert [list(item) for item in doc["items"]] == [["kind", "name", "place", "account", "since", "until", "why"]] * 2
    assert doc["items"][1] == {"kind": "blocked", "name": "orbit-91", "place": "orbit-91", "account": "studio",
                               "since": None, "until": "23:00", "why": ""}, doc["items"][1]
    assert needs.to_json(None) == {"schema": "bswap.needs/1", "count": 0, "blocked": 0, "sentence": "", "items": []}


# ---------------------------------------------------------------------------
# the worker, the quota half, the badge
# ---------------------------------------------------------------------------


def _worker(rows: tuple[Any, ...], accounts: tuple[AccountRow, ...] = ACCOUNTS, **snap: Any) -> tuple[Any, list[Any]]:
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS)), accounts=accounts,
                                    active=accounts[0], sessions=rows, **snap),
        sources=(),
    )
    worker._control_clock_fn = lambda: NOW
    return worker, published


def test_the_worker_publishes_keeps_and_drops_the_answer() -> None:
    """The answer rides on the publish built after the room; while nothing it draws changed
    the published object is kept (no menu rebuilds for nothing), a change swaps it, and a
    build that raises is one log line by type and publishes ``None``, never the old answer."""
    rows = (_row(100, status="waiting"), _row(101, hit_rate_limit=True, slot=2))
    worker, published = _worker(rows)
    worker._publish(worker._snapshot)
    first = published[-1].needs
    assert isinstance(first, needs.NeedsYou) and first.sentence == "1 needs you: 1 waiting · 1 blocked until 23:00"
    assert published[-1].vendors == (), "no other tool is in use here"
    worker._publish(worker._snapshot)
    assert published[-1].needs is first, "an unchanged answer is the same object"
    # studio's week resets: the stopped session can continue, and the answer is swapped.
    fresh = (ACCOUNTS[0], _acct(2, "studio", seven_day_pct=5.0), ACCOUNTS[2])
    worker._snapshot = replace(worker._snapshot, accounts=fresh)
    worker._publish(worker._snapshot)
    assert published[-1].needs is not first and published[-1].needs.sentence == "2 need you: 1 waiting, 1 can continue"
    lines: list[str] = []
    saved_log, saved_build = app_mod._log, needs.build
    app_mod._log = lambda message: lines.append(str(message))  # type: ignore[assignment]
    needs.build = lambda *a, **k: (_ for _ in ()).throw(ValueError(f"/work/{CANARY}"))  # type: ignore[assignment]
    try:
        for _ in range(3):
            worker._publish(worker._snapshot)
    finally:
        app_mod._log, needs.build = saved_log, saved_build  # type: ignore[assignment]
    assert published[-1].needs is None and published[-1].control is not None, "never a stale answer"
    failed = [line for line in lines if "needs" in line]
    assert failed == ["needs build failed: ValueError"], lines
    worker._publish(worker._snapshot)
    assert isinstance(published[-1].needs, needs.NeedsYou), "the next good build publishes again"


def test_the_worker_passes_the_notes_and_the_bypassed_scoped_windows() -> None:
    """The worker builds the answer from the snapshot's own parts. A note on an account (a dead
    login, a re-login needed) means its usage figures prove nothing: a session stopped on it is
    blocked with why ``noted``, never open, or the person would resume on a dead login. While the
    engine bypasses a scoped window fleet-wide (``scoped_fallback_models``) admission reads 5h
    and 7d alone, as ``bswap claude N`` does: a session whose account is full only on that
    window can continue. The controls are the same workers without the note and without the
    bypass, so each assertion is about what the worker passed on."""
    stopped = (_row(130, hit_rate_limit=True, slot=1, limit_since=NOW - 120),)

    def published(accounts: tuple[AccountRow, ...] = ACCOUNTS, **snap: Any) -> needs.NeedItem:
        worker, out = _worker(stopped, accounts, **snap)
        worker._publish(worker._snapshot)
        answer = out[-1].needs
        assert isinstance(answer, needs.NeedsYou) and len(answer.items) == 1, answer
        return answer.items[0]

    assert published().kind == "open", "control: main has room, so without a note it can continue"
    noted = published(account_notes={1: "re-login needed"})
    assert (noted.kind, noted.why) == ("blocked", "noted"), noted
    scoped = (_acct(1, "main", scoped_windows=(("Fable", 95.0),)),) + ACCOUNTS[1:]
    held = published(scoped)
    assert held.kind == "blocked", f"control: Fable at 95 % is over the 85 % ceiling while it binds: {held}"
    bypassed = published(scoped, scoped_fallback_models=("fable",))
    assert bypassed.kind == "open", bypassed


def test_the_worker_ages_the_readings_from_when_the_accounts_were_read() -> None:
    """The worker passes the snapshot's ``accounts_at``: main's figures were 30 s old when the
    rows were read 40 s ago, so they were taken 70 s ago, before a stop 60 s ago, and cannot say
    it cleared. The control is the same rows read just now: taken 30 s ago, after the stop."""
    stopped = (_row(131, hit_rate_limit=True, slot=1, limit_since=NOW - 60),)

    def item(accounts_at: float) -> needs.NeedItem:
        worker, out = _worker(stopped, accounts_at=accounts_at)
        worker._publish(worker._snapshot)
        (only,) = out[-1].needs.items
        return only

    assert (item(NOW - 40).kind, item(NOW - 40).why) == ("blocked", "usage_unread"), item(NOW - 40)
    assert item(NOW).kind == "open", item(NOW)


def test_the_tick_publishes_when_only_the_answer_or_a_vendor_count_moved() -> None:
    """A publish is a full menu rebuild. The tick publishes when time moved what the room draws
    and also when only the needs answer or the vendor lines would draw something else while the
    room did not (``_answer_moved``): otherwise a session that can no longer continue would stay
    "can continue" until some other job published. It stays quiet when nothing moved, and when
    only a vendor line's memory figure moved: memory rides with the next publish. Each case is
    one tick on a pinned clock with the room's display key checked unchanged, so the publish (or
    its absence) is the answer's alone."""
    from cc_usage_widget.capacity import ToolGroup

    rows = (_row(150, hit_rate_limit=True, slot=5, limit_since=NOW - 120),)  # stopped on spare, not the default
    codex = ToolGroup(key="chatgpt_codex", label="ChatGPT / Codex", procs=4, footprint=2 * GIB)
    reading = replace(_cap(tools=(codex,)), sampled_at=NOW)
    worker, published = _worker(rows, ACCOUNTS + (_acct(5, "spare"),), capacity=reading)
    worker._capacity_read_at = NOW
    worker._publish(worker._snapshot)
    first = published[-1]
    assert [it.kind for it in first.needs.items] == ["open"] and [v.key for v in first.vendors] == ["codex"], first

    def tick(**change: Any) -> bool:
        """One tick of the worker's loop with its clock key forced stale (time "moved"), over
        the published snapshot with *change* applied and not published."""
        worker._snapshot = replace(published[-1], **change)
        fresh = worker._try_build_control(worker._snapshot, NOW)
        assert control.display_key(fresh) == control.display_key(worker._snapshot.control), change
        worker._control_clock = ("moved",)
        count = len(published)
        ticked = worker._control_tick()
        assert ticked is (len(published) == count + 1), (ticked, len(published) - count)
        return ticked

    assert tick() is False, "nothing moved: no publish"
    # Memory alone, by enough to change the line's words (2.0 GB to 2.4 GB): still no publish.
    wobble = replace(reading, tools=(replace(codex, footprint=int(2.4 * GIB)),))
    moved = worker._build_vendors(replace(published[-1], capacity=wobble), NOW)
    assert [v.text for v in moved] != [v.text for v in first.vendors], moved
    assert tick(capacity=wobble) is False, "only Codex's memory moved: it rides with the next publish"
    assert tick(capacity=replace(reading, tools=(replace(codex, procs=5),))) is True, "a vendor count moved"
    assert [v.count for v in published[-1].vendors] == [5], published[-1].vendors
    assert tick(account_notes={5: "re-login needed"}) is True, "the answer moved: open is now blocked"
    assert [(it.kind, it.why) for it in published[-1].needs.items] == [("blocked", "noted")], published[-1].needs


def test_a_stale_quota_is_unknown_never_yes() -> None:
    """17.3: a usage read that is really old is not a yes. Old means older than three accounts
    refresh intervals AND older than fifteen minutes. The account runtime reads usage about
    every five minutes on its own, so a figure up to six minutes old is ordinary running: with
    the three one-minute passes alone (180 s) the live answer turned to unknown for part of
    every cycle, 15 times in 66 minutes on 5 December 2026. A slower refresh moves the line."""
    cap = SimpleNamespace(ok=True, stale=False, sampled_at=NOW, headroom=4, state="calm", machine=None, pressure_recent="")
    settings = normalize_settings(dict(SETTINGS_DEFAULTS))
    gate = control.QuotaGate(default_alias="main", default_has_room=True, rooms=(2, 3), usage_age=170.0)
    for ordinary in (0.0, 60.0, 190.0, 300.0, 360.0, 890.0):
        fresh = control.start_another(cap, replace(gate, usage_age=ordinary), now=NOW, settings=settings, read_at=NOW)
        assert (fresh.verdict, fresh.quota, fresh.reasons) == ("yes", "yes", ()), (ordinary, fresh)
    old = control.start_another(cap, replace(gate, usage_age=910.0), now=NOW, settings=settings, read_at=NOW)
    assert (old.verdict, old.quota, old.reasons) == ("unknown", "unknown", ("quota_stale",)), old
    assert old.sentence == "Start another: by memory alone, yes, room for 4 · accounts reading is old", old.sentence
    slow = control.start_another(cap, replace(gate, usage_age=910.0), now=NOW,
                                 settings={**settings, "ui_interval_seconds": 600}, read_at=NOW)
    assert slow.verdict == "yes", slow
    slow_old = control.start_another(cap, replace(gate, usage_age=1810.0), now=NOW,
                                     settings={**settings, "ui_interval_seconds": 600}, read_at=NOW)
    assert slow_old.reasons == ("quota_stale",), slow_old
    unknown = control.start_another(cap, replace(gate, usage_age=None), now=NOW, settings=settings, read_at=NOW)
    assert unknown.verdict == "yes", "an age that is not known changes nothing"
    off = control.start_another(None, replace(gate, usage_age=910.0), now=NOW,
                                settings={**settings, "capacity_enabled": False})
    assert off.sentence == "Start another: unknown, Capacity is off · accounts reading is old", off.sentence
    # The worker's gate carries the default login's age at the moment the room is built.
    worker, _published = _worker((), accounts=(_acct(1, "main", usage_age_seconds=40.0),) + ACCOUNTS[1:],
                                 accounts_at=NOW - 100)
    assert worker._quota_gate(worker._snapshot, NOW).usage_age == 140.0
    assert worker._ui_interval() == 60.0 and control.accounts_interval({"ui_interval_seconds": 1}) == 15.0


class _FailingAccounts:
    """An accounts source whose refresh raises every time: claude-swap's store unreadable."""

    def refresh(self, force: bool = False) -> None:
        raise OSError("usage store unreadable")


def test_a_failed_accounts_refresh_never_makes_the_old_figures_look_fresh() -> None:
    """17.3: the quota half's age counts from the last refresh that SUCCEEDED. A refresh that
    raises keeps the last rows (their figures are still the last ones read), so it must keep
    their time too: stamping the failure's time on them would turn a 905 s old reading into a
    5 s old one and the stale verdict back into yes, and a failure every minute would keep it
    yes forever. Three failures in a row: the age only grows, the gate says ``quota_stale``.
    The menu still tells a failed first read from a first read under way (``none found``,
    not ``loading…``), since that line reads the error, not the time."""
    wall = time.time()
    clock = {"now": wall}
    rows = (_acct(1, "main", usage_age_seconds=5.0),) + ACCOUNTS[1:]
    published: list[Any] = []
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS)), accounts=rows,
                                    active=rows[0], accounts_at=wall - 900.0),
        accounts=_FailingAccounts(),  # type: ignore[arg-type]
        sources=(),
    )
    worker._control_clock_fn = lambda: clock["now"]
    cap = SimpleNamespace(ok=True, stale=False, sampled_at=wall, headroom=4, state="calm", machine=None,
                          pressure_recent="")
    settings = normalize_settings(dict(SETTINGS_DEFAULTS))
    ages: list[float] = []
    for step in range(3):
        clock["now"] = wall + 60.0 * step
        worker._run_accounts_job(force=False)
        snap = published[-1]
        assert snap.accounts == rows and snap.accounts_error, "the last rows are kept and the failure is told"
        assert snap.accounts_at == wall - 900.0, ("the figures' time is the last success's", snap.accounts_at - wall)
        gate = worker._quota_gate(snap, clock["now"])
        ages.append(gate.usage_age)
        verdict = control.start_another(cap, gate, now=clock["now"], settings=settings, read_at=clock["now"])
        assert (verdict.quota, verdict.reasons) == ("unknown", ("quota_stale",)), (step, gate.usage_age, verdict)
    assert ages == [905.0, 965.0, 1025.0], ages
    # The first read failing: no rows, no time of a success, and the line says none were found.
    out: list[Any] = []
    first = app_mod.BackgroundWorker(publish=out.append, snapshot=app_mod.UiSnapshot(settings=settings),
                                     accounts=_FailingAccounts(), sources=())  # type: ignore[arg-type]
    first._run_accounts_job(force=False)
    assert out[-1].accounts_at == 0.0 and out[-1].accounts_error, out[-1]
    app = app_mod.CCUsageWidgetApp()
    try:
        titles = _titles(app._account_items(out[-1]))
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)
    assert "none found" in " ".join(titles) and "loading" not in " ".join(titles), titles


def _cap(**over: Any) -> CapacitySnapshot:
    machine = Machine(ram_total=16 * GIB, wanted=12 * GIB, available=6 * GIB, pressure="normal")
    base = CapacitySnapshot(sampled_at=time.time(), ok=True, machine=machine, headroom=4, state=capacity.STATE_CALM)
    return replace(base, **over)


def test_the_title_badge_counts_capacity_only_while_on_and_current() -> None:
    """17.3: one for a critical state, one for a listed runaway, one for the panel over its
    own cap. Nothing while Capacity is off or its reading old: an old alarm in the bar is a
    false one. A calm Mac adds nothing, so the golden titles stay byte for byte."""
    import test_regressions as reg

    runaway = Runaway(pid=7, start_us=1, label="node vitest", owner="detached", rule=capacity.RULE_FAST)
    app = app_mod.CCUsageWidgetApp()
    try:
        app._worker._capacity_read_at = time.time()
        base = reg._ux_quiet_claude_snapshot()
        merged = replace(base, settings=normalize_settings({**SETTINGS_DEFAULTS, **dict(base.settings),
                                                            "title_merge_alerts": True}))
        calm = app.render_title(replace(merged, capacity=_cap()))
        assert calm == app.render_title(merged) and "⚠" not in calm, calm
        assert app.render_title(replace(base, capacity=_cap())) == app.render_title(base)
        crit = app.render_title(replace(merged, capacity=_cap(state=capacity.STATE_CRITICAL)))
        assert crit.endswith("⚠1"), crit
        assert app.render_title(replace(merged, capacity=_cap(runaways=(runaway,)))).endswith("⚠1")
        assert app.render_title(replace(merged, capacity=_cap(self_over_cap=True))).endswith("⚠1")
        all_three = replace(merged, capacity=_cap(state=capacity.STATE_CRITICAL, runaways=(runaway,), self_over_cap=True))
        assert app.render_title(all_three).endswith("⚠3"), app.render_title(all_three)
        tokens = app.title_tokens(all_three)
        assert tokens[-1] == [("⚠3", "crit")], tokens[-1]
        # The unmerged default: the bare glyph, in the critical tone.
        bare = replace(base, capacity=_cap(state=capacity.STATE_CRITICAL))
        assert app.title_tokens(bare)[-1] == [("⚠", "crit")], app.title_tokens(bare)
        # Off, or old: nothing.
        off = replace(all_three, settings={**all_three.settings, "capacity_enabled": False})
        assert app.render_title(off) == app.render_title(merged), app.render_title(off)
        app._worker._capacity_read_at = time.time() - 3600
        old = replace(all_three, capacity=_cap(state=capacity.STATE_CRITICAL, runaways=(runaway,), self_over_cap=True,
                                               sampled_at=time.time() - 3600))
        assert app.render_title(old) == app.render_title(merged), app.render_title(old)
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# surfaces
# ---------------------------------------------------------------------------


def test_bswap_capacity_prints_and_serialises_the_answer() -> None:
    """The command line reads no account usage, so a stopped session is blocked with its
    usage unread, never open; the sentence sits under the start-another sentence, ``sessions``
    lists the items, and ``--json`` carries ``needs`` and ``vendors`` right after ``control``."""
    import test_capacity_cli as base

    rows = (
        fleet.SessionRow(pid=100, cwd=f"/clients/{CANARY}/orbit-7c", name="orbit-7c", status="waiting",
                         session_id=f"{CANARY}-a", entrypoint="cli", slot=1),
        fleet.SessionRow(pid=200, cwd="/work/lumen", name="lumen", status="", session_id=f"{CANARY}-b",
                         entrypoint="cli", slot=1, hit_rate_limit=True),
    )
    with base._isolated(fleet_rows=rows):
        rc, out, _err = base._run(["capacity"])
        rc2, sessions_out, _ = base._run(["capacity", "sessions"])
        rc3, js, _ = base._run(["capacity", "--json"])
    assert rc == rc2 == rc3 == 0
    plain = [line.strip() for line in base._plain(out).splitlines() if line.strip()]
    start = next(i for i, line in enumerate(plain) if line.startswith("Start another:"))
    assert plain[start + 1] == "1 needs you: 1 waiting · 1 blocked", plain[start:start + 3]
    text = base._plain(sessions_out)
    assert "Needs you" in text and "account?" not in text and re.search(r"lumen\s+blocked", text), text
    doc = json.loads(js)
    keys = list(doc)
    assert keys[keys.index("control") + 1: keys.index("control") + 3] == ["needs", "vendors"], keys
    assert doc["needs"]["sentence"] == "1 needs you: 1 waiting · 1 blocked"
    assert [item["why"] for item in doc["needs"]["items"]] == ["", "usage_unread"], doc["needs"]
    assert doc["vendors"]["schema"] == "bswap.vendors/1"
    assert CANARY not in out + sessions_out + json.dumps(doc["needs"]) + json.dumps(doc["vendors"])


def _titles(items: list[Any]) -> list[str]:
    return [str(getattr(item, "title", "")).strip() for item in items if item is not None]


def test_the_native_menus_print_the_sentence_above_the_rows() -> None:
    """Glance, Classic and the tail's Mac submenu print the sentence once above the session
    rows, in the model's words; nothing when it is empty."""
    rows = (_row(110, status="waiting", name="orbit-7c"), _row(111, status="busy", name="lumen"))
    app = app_mod.CCUsageWidgetApp()
    try:
        room = _room(rows)
        answer = needs.build(room, rows, ACCOUNTS, now=NOW)
        snap = app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS)), accounts=ACCOUNTS,
                                  active=ACCOUNTS[0], sessions=rows, control=room, needs=answer)
        titles = _titles(app._session_items(snap))
        assert "1 needs you: 1 waiting" in titles, titles
        at = titles.index("1 needs you: 1 waiting")
        # Under the start-another sentence (wrapped onto two lines here), above the rows.
        assert any(t.startswith("Start another:") for t in titles[:at]), titles
        assert any("orbit-7c" in t for t in titles[at + 1:]), titles
        mac = _titles(app._capacity_items(snap, widget=True))
        assert mac.count("1 needs you: 1 waiting") == 1, mac
        calm_rows = (_row(112, status="busy", name="lumen"),)
        empty = replace(snap, needs=needs.build(_room(calm_rows), calm_rows, ACCOUNTS, now=NOW))
        assert empty.needs.sentence == ""
        assert not any("need" in t for t in _titles(app._session_items(empty))), _titles(app._session_items(empty))
        none = replace(snap, needs=None)
        assert not any("need" in t for t in _titles(app._session_items(none)))
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


def test_both_native_menus_read_the_count_through_the_widgets_own_reader() -> None:
    """The widget draws the warn tone only for a whole-number count above zero
    (:func:`themes.needs_count`); the native menus read the same reader, so the three surfaces
    cannot disagree. A count that is a string, a bool or a fraction draws the sentence plain in
    the session list and in the Mac submenu, and nothing raises; a real count warns in both."""
    rows = (_row(120, status="waiting", name="orbit-7c"), _row(121, status="busy", name="lumen"))
    room = _room(rows)
    answer = needs.build(room, rows, ACCOUNTS, now=NOW)
    assert answer.count == 1 and answer.sentence == "1 needs you: 1 waiting", answer
    seen: list[tuple[str, str]] = []
    saved = app_mod._capacity_tint
    app_mod._capacity_tint = lambda item, role: seen.append((str(getattr(item, "title", "")).strip(), role))  # type: ignore[assignment]
    app = app_mod.CCUsageWidgetApp()
    try:
        for count, want in ((1, "warn_text"), ("3", "label"), (True, "label"), (1.5, "label"), ("many", "label")):
            snap = app_mod.UiSnapshot(settings=normalize_settings(dict(SETTINGS_DEFAULTS)), accounts=ACCOUNTS,
                                      active=ACCOUNTS[0], sessions=rows, control=room,
                                      needs=replace(answer, count=count))
            for menu in (lambda s: app._session_items(s), lambda s: app._capacity_items(s, widget=True)):
                seen.clear()
                menu(snap)
                roles = [role for title, role in seen if title == answer.sentence]
                assert roles == [want], (count, want, seen)
    finally:
        app_mod._capacity_tint = saved  # type: ignore[assignment]
        app._running = False
        app._worker.stop(timeout=2.0)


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
