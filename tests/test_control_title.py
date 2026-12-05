"""The control room's figure in the menu-bar title (SPEC-CAPACITY 13.6).

What each test holds, and why it matters:

* with the default settings the title is byte for byte what it was, whatever
  the room says: a person who never asked for the figure must not see the bar
  change (the switch is off by default and must survive normalisation);
* switched on, ``+N`` sits after the Antigravity chip, quiet for ``yes``, in the
  warning tone for ``tight`` and the critical tone for ``no``; ``mem!`` in the
  critical state, where no number means anything;
* nothing at all while the machine half is unknown: Capacity off, a failed
  reading, a reading older than three intervals, or no room at all. A stale
  ``+4`` in the bar tells a person there is room when nobody knows;
* the slimming of a long title never rewrites or drops it;
* the compact title (``title_view`` compact) carries the same token as its last
  group when the switch is on, and is byte for byte what it was when it is off; its
  bound grows by exactly the token and its space (19 characters at most).

Fixtures are literals (synthetic names, @example.com never needed); no live
process is read and nothing is signalled.

Run standalone:
    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python tests/test_control_title.py
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import capacity, control  # noqa: E402
from cc_usage_widget.capacity import CapacitySnapshot, Machine  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, normalize_settings  # noqa: E402

GIB = 1024**3
MIB = 1024**2
NOW = 1_795_000_000.0


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


def _room(verdict: str, number: int | None, reasons: tuple[str, ...] = ()) -> control.ControlRoom:
    """A room built from literals: only its start-another answer matters to the title."""
    return control.ControlRoom(
        built_at=NOW,
        start=control.StartAnother(verdict=verdict, number=number, reasons=reasons,
                                   sentence=f"Start another: {verdict}"),
    )


def _cap(**over: Any) -> CapacitySnapshot:
    machine = Machine(ram_total=16 * GIB, wanted=12 * GIB, available=6 * GIB, swap_used=2 * GIB,
                      swap_total=3 * GIB, pressure="normal", cpu_busy_pct=20.0, load1=2.0, load5=2.0,
                      ncpu=8, thermal="nominal", disk_free=100 * GIB, disk_total=400 * GIB)
    base = CapacitySnapshot(sampled_at=NOW, ok=True, machine=machine, headroom=4, per_session=550 * MIB,
                            state=capacity.STATE_CALM)
    return replace(base, **over)


def _quiet(**settings: Any) -> Any:
    import test_regressions as reg

    snap = reg._ux_quiet_claude_snapshot()
    return replace(snap, settings=normalize_settings({**SETTINGS_DEFAULTS, **dict(snap.settings), **settings}))


@contextmanager
def _app() -> Iterator[Any]:
    app = app_mod.CCUsageWidgetApp()
    try:
        yield app
    finally:
        app._running = False
        app._worker.stop(timeout=2.0)


VERDICTS = {
    "yes": (_room("yes", 4), [("+4", "dim")]),
    "tight": (_room("tight", 3, ("pressure_warning",)), [("+3", "warn")]),
    "no": (_room("no", 0, ("no_headroom",)), [("+0", "crit")]),
    "no, swapping": (_room("no", 2, ("swapping",)), [("+2", "crit")]),
    "critical": (_room("no", 0, ("memory_critical",)), [("mem!", "crit")]),
}


# ---------------------------------------------------------------------------
# the default
# ---------------------------------------------------------------------------


def test_the_switch_is_off_by_default_and_survives_normalisation() -> None:
    """``normalize_settings`` drops a key it does not know: without the default the
    switch could never be turned on, and with a True default every bar would change."""
    assert SETTINGS_DEFAULTS["title_show_capacity"] is False
    assert normalize_settings({})["title_show_capacity"] is False
    assert normalize_settings({"title_show_capacity": True})["title_show_capacity"] is True
    assert ("title_show_capacity" in dict(app_mod._TITLE_TOGGLES)), app_mod._TITLE_TOGGLES


def test_default_settings_leave_the_title_byte_for_byte_whatever_the_room_says() -> None:
    """The golden quiet title, with a room of every verdict and a live Capacity
    reading: nothing is added, not even a space."""
    with _app() as app:
        base = _quiet()
        want = app.render_title(base)
        want_tokens = app.title_tokens(base)
        for name, (room, _token) in VERDICTS.items():
            snap = replace(base, control=room, capacity=_cap())
            assert app.render_title(snap) == want, (name, app.render_title(snap), want)
            assert app.title_tokens(snap) == want_tokens, name


# ---------------------------------------------------------------------------
# switched on
# ---------------------------------------------------------------------------


def test_each_verdict_has_its_token_and_tone_after_the_antigravity_chip() -> None:
    """``+N`` quiet for yes, warning for tight, critical for no, ``mem!`` in the
    critical state; always the last group, so it sits after the ✦ chip."""
    with _app() as app:
        app._title_antigravity_token = lambda _snap: [("✦G4", "good")]  # type: ignore[method-assign]
        for name, (room, token) in VERDICTS.items():
            snap = replace(_quiet(title_show_capacity=True, title_show_antigravity=True), control=room)
            parts = app.title_tokens(snap)
            assert parts[-1] == token, (name, parts)
            assert parts[-2] == [("✦G4", "good")], (name, parts)
            assert app.render_title(snap).endswith(token[0][0]), (name, app.render_title(snap))


def test_a_room_from_the_model_shows_its_headroom_and_hides_it_once_the_reading_is_old() -> None:
    """End to end through :func:`control.build`: a calm reading with room on the
    quota side is ``+4``; the same reading 31 s later on a 10 s interval (more than
    three intervals) is not current and the title says nothing, although the
    snapshot still carries the old reading with its headroom of 4."""
    cap = _cap()
    quota = control.QuotaGate(default_alias="main", default_has_room=True, rooms=(2, 2))
    settings = {"capacity_enabled": True, "capacity_interval_seconds": 10}
    fresh = control.build((), cap, None, quota, account_of=lambda _s: "", now=NOW + 5, settings=settings)
    old = control.build((), cap, None, quota, account_of=lambda _s: "", now=NOW + 31, settings=settings)
    assert fresh.start.verdict == "yes" and old.start.reasons[:1] == ("machine_stale",), (fresh.start, old.start)
    with _app() as app:
        base = _quiet(title_show_capacity=True)
        assert app.title_tokens(replace(base, capacity=cap, control=fresh))[-1] == [("+4", "dim")]
        stale = replace(base, capacity=cap, control=old)
        assert app.title_tokens(stale) == app.title_tokens(base), app.title_tokens(stale)
        assert not re.search(r"\+\d", app.render_title(stale)), app.render_title(stale)


def test_nothing_at_all_while_the_machine_half_is_unknown() -> None:
    """Capacity off, a failed reading, a stale one, or no room: no token, and no
    figure from the snapshot's own Capacity reading either (it can be the very
    reading that went old). A room that carries a number beside an unknown machine
    reason is still unknown: the reason decides, not the number."""
    with _app() as app:
        base = _quiet(title_show_capacity=True)
        want = app.title_tokens(base)
        rooms = [None] + [_room("unknown", None, (r,)) for r in ("capacity_off", "machine_unknown", "machine_stale")]
        rooms.append(_room("unknown", 4, ("machine_stale",)))
        for room in rooms:
            snap = replace(base, control=room, capacity=_cap())
            assert app.title_tokens(snap) == want, (room, app.title_tokens(snap))


def test_an_unknown_quota_half_keeps_the_machine_figure_quiet() -> None:
    """The figure is the machine's: with the machine read and only the accounts
    unknown it still shows, in the quiet tone (quota has its own ``0/M`` suffix)."""
    with _app() as app:
        snap = replace(_quiet(title_show_capacity=True), control=_room("unknown", 5, ("quota_unknown",)))
        assert app.title_tokens(snap)[-1] == [("+5", "dim")], app.title_tokens(snap)


def test_the_figure_takes_the_machine_halfs_tone_not_the_joint_verdicts() -> None:
    """The figure is the machine's. When every account is full the joint verdict is no,
    but memory has room for four: painting ``+4`` red would say the opposite of what the
    number means (quota has its own ``0/M`` suffix). The tone is the machine half's."""
    def room(verdict: str, machine: str, number: int, reasons: tuple[str, ...]) -> control.ControlRoom:
        return control.ControlRoom(built_at=NOW, start=control.StartAnother(
            verdict=verdict, number=number, reasons=reasons, sentence="Start another: x", machine=machine, quota="no"))

    with _app() as app:
        base = _quiet(title_show_capacity=True)
        for machine, number, reasons, want in (
            ("yes", 4, ("quota_full",), [("+4", "dim")]),
            ("tight", 3, ("quota_full", "pressure_warning"), [("+3", "warn")]),
            ("no", 0, ("quota_full", "no_headroom"), [("+0", "crit")]),
        ):
            snap = replace(base, control=room("no", machine, number, reasons))
            assert app.title_tokens(snap)[-1] == want, (machine, app.title_tokens(snap))


def test_the_figure_reads_the_models_tone_and_no_tone_is_dim() -> None:
    """The figure's tone is :func:`control.figure_tone`, the one every surface reads (review
    C14), not a mapping of the title's own; a tone of nothing is the quiet ``dim`` the figure
    has always had."""
    real = control.figure_tone
    with _app() as app:
        snap = replace(_quiet(title_show_capacity=True), control=_room("yes", 4))
        try:
            for tone, want in (("crit", "crit"), ("warn", "warn"), ("", "dim")):
                control.figure_tone = lambda _start, t=tone: t  # type: ignore[assignment]
                assert app.title_tokens(snap)[-1] == [("+4", want)], (tone, app.title_tokens(snap))
        finally:
            control.figure_tone = real  # type: ignore[assignment]


def test_the_slimming_of_a_long_title_never_rewrites_or_drops_it() -> None:
    """A running app slims a title over 16 characters (a name cut to four, the
    cost dropped past 18). The token is the one thing a person turned on to see:
    it stays whole and last. The control: the same title IS slimmed."""
    with _app() as app:
        app._title_antigravity_token = lambda _snap: [("✦G4", "good")]  # type: ignore[method-assign]
        settings = dict(title_show_capacity=True, title_show_antigravity=True, title_show_seven_day_pct=True,
                        title_show_next_unlock=False)
        import test_regressions as reg

        # An alias longer than four characters: the slimming cuts it to "pat-".
        longer = reg._ux_row(1, "pat-orbit", five=7.0, seven=3.0, active=True, five_reset="14:50",
                             seven_reset="Sep 30 16:00")
        for name, (room, token) in VERDICTS.items():
            quiet = _quiet(**settings)
            snap = replace(quiet, control=room, active=longer, accounts=(longer, *quiet.accounts[1:]))
            app._running = False
            full = app.title_tokens(snap)
            app._running = True
            slim = app.title_tokens(snap)
            app._running = False
            assert len(app_mod.render.join_title_tokens(full)) > 18, full
            assert slim != full, ("control: this title must be slimmed", slim)
            assert slim[-1] == token, (name, slim)
            assert sum(1 for group in slim if group == token) == 1, (name, slim)


# ---------------------------------------------------------------------------
# the compact title (title_view compact): the one title_show_* switch it honours
# ---------------------------------------------------------------------------


def _compact_goldens(**settings: Any) -> list[tuple[str, Any, str]]:
    """``(name, snapshot, golden)``: the compact titles ``test_regressions`` pins (roadmap
    item 16), plus one at its full width (12 characters of figures and the alert glyph)."""
    import test_design as design
    import test_regressions as reg

    from cc_usage_widget.contracts import ALERT_ALL_EXHAUSTED

    compact = reg._fleet_settings(title_compact=True, **settings)
    claude = reg._fleet_rows((1, "vlad", 100.0, None))[0]
    codex = replace(reg._scanned_codex_row(), seven_day_pct=100.0)
    both = app_mod.UiSnapshot(settings=compact, accounts=(claude,), active=claude, quota_rows=(codex,))
    full = design.credit_snapshot(title_compact=True, **settings)
    capped = replace(full.accounts[0], five_hour_pct=100.0)
    at_bound = replace(full, active=capped, accounts=(capped, *full.accounts[1:]),
                       alert=(ALERT_ALL_EXHAUSTED, "all accounts exhausted"))
    return [
        ("both", both, "V·C 100/100"),
        ("claude only", app_mod.UiSnapshot(settings=compact, accounts=(claude,), active=claude), "V 100"),
        ("codex only", app_mod.UiSnapshot(settings=compact, quota_rows=(codex,)), "C 100"),
        ("noted", replace(both, account_notes={1: "re-login required"}), "V·C ⚠/100"),
        ("alerted", replace(both, alert=(ALERT_ALL_EXHAUSTED, "all accounts exhausted")), "V·C 100/100 ⛔"),
        ("at its bound", at_bound, "M·C 100/100↺ ⛔"),
    ]


def test_the_compact_title_with_the_switch_off_is_byte_for_byte_what_it_was() -> None:
    """The owner of the Mac this was built on keeps the compact title. With the switch off
    (the default, and explicitly) no room of any verdict adds a character, and the title
    keeps its bound: 12 characters of figures, plus 2 for the alert glyph."""
    with _app() as app:
        for switch in ({}, {"title_show_capacity": False}):
            for name, snap, golden in _compact_goldens(**switch):
                assert app.render_title(snap) == golden, (name, app.render_title(snap))
                assert len(golden) <= 12 + 2, (name, golden)
                want = app._compact_tokens(snap)
                for verdict, (room, _token) in VERDICTS.items():
                    with_room = replace(snap, control=room, capacity=_cap())
                    assert app.render_title(with_room) == golden, (name, verdict, app.render_title(with_room))
                    assert app._compact_tokens(with_room) == want, (name, verdict)


def test_the_compact_title_carries_the_token_last_for_each_verdict() -> None:
    """Switched on, the compact title carries the full title's token as its last group,
    after one space: ``+N`` in the machine half's tone, ``mem!`` when memory is critical.
    It comes after the alert glyph, so nothing before it moves."""
    with _app() as app:
        for name, snap, golden in _compact_goldens(title_show_capacity=True):
            for verdict, (room, token) in VERDICTS.items():
                with_room = replace(snap, control=room)
                parts = app.title_tokens(with_room)
                assert parts[-1] == token, (name, verdict, parts)
                assert app.render_title(with_room) == golden + " " + token[0][0], (name, verdict, app.render_title(with_room))
        both = _compact_goldens(title_show_capacity=True)[0][1]
        assert app.render_title(replace(both, control=_room("tight", 3, ("pressure_warning",)))) == "V·C 100/100 +3"
        assert app.render_title(replace(both, control=_room("no", 0, ("memory_critical",)))) == "V·C 100/100 mem!"


def test_the_compact_title_shows_nothing_while_the_machine_half_is_unknown_or_old() -> None:
    """No room, Capacity off, a failed reading, a reading not yet taken, and a reading
    older than three intervals: the compact title is its golden, with no space added."""
    cap = _cap()
    quota = control.QuotaGate(default_alias="main", default_has_room=True, rooms=(2, 2))
    settings = {"capacity_enabled": True, "capacity_interval_seconds": 10}
    old = control.build((), cap, None, quota, account_of=lambda _s: "", now=NOW + 31, settings=settings)
    unread = control.build((), None, None, quota, account_of=lambda _s: "", now=NOW, settings=settings)
    fresh = control.build((), cap, None, quota, account_of=lambda _s: "", now=NOW + 5, settings=settings)
    assert old.start.reasons[:1] == ("machine_stale",) and unread.start.reasons[:1] == ("machine_unknown",)
    rooms = [None, old, unread] + [_room("unknown", None, (r,)) for r in ("capacity_off", "machine_unknown", "machine_stale")]
    with _app() as app:
        for name, snap, golden in _compact_goldens(title_show_capacity=True):
            for room in rooms:
                with_room = replace(snap, control=room, capacity=cap)
                assert app.render_title(with_room) == golden, (name, room, app.render_title(with_room))
            # The control: the same reading while young does show.
            assert app.render_title(replace(snap, control=fresh, capacity=cap)) == golden + " +4", name


def test_a_compact_title_at_its_bound_grows_by_exactly_the_token_and_its_space() -> None:
    """With the switch on the bound is 12 + 2 + 1 + 4 = 19 characters for a token of at
    most four (``mem!``, ``+12``): the figures' 12, the alert glyph's 2, one space and the
    token. A title already at 14 grows by exactly the token and its space, never more."""
    with _app() as app:
        at_bound = [snap for name, snap, _golden in _compact_goldens(title_show_capacity=True) if name == "at its bound"][0]
        assert len(app.render_title(at_bound)) == 14, app.render_title(at_bound)
        for verdict, (room, token) in VERDICTS.items():
            title = app.render_title(replace(at_bound, control=room))
            assert len(title) == 14 + 1 + len(token[0][0]), (verdict, title)
            assert len(title) <= 19, (verdict, title)
        assert app.render_title(replace(at_bound, control=_room("no", 0, ("memory_critical",)))) == "M·C 100/100↺ ⛔ mem!"


def test_switching_the_figure_leaves_a_compact_title_compact() -> None:
    """Every other title switch turns a compact title into the standard one, because the compact
    title draws none of those parts. It does draw this one, so switching it must not take the
    owner's title away (the Mac this was built on runs the compact title)."""
    compact = normalize_settings({**SETTINGS_DEFAULTS, "title_compact": True, "title_view": "compact"})
    with _app() as app:
        sent: list[tuple[str, Any]] = []
        app._worker.submit = lambda name, payload=None: sent.append((name, payload))  # type: ignore[method-assign]
        app.rebuild_menu = lambda snap: None  # type: ignore[method-assign]
        app._is_menu_tracking = lambda: True  # type: ignore[method-assign]

        def settings_sent() -> list[Any]:
            return [payload for name, payload in sent if name == app_mod._CMD_SET_SETTING]

        def reset() -> None:
            with app._lock:
                app._snapshot = replace(app._snapshot, settings=dict(compact))
            sent.clear()

        for flip in (lambda: app._make_setting_toggle("title_show_capacity")(None),
                     lambda: app._set_setting_from_theme("title_show_capacity", True)):
            reset()
            flip()
            assert settings_sent() == [("title_show_capacity", True)], sent
            now = app.snapshot().settings
            assert now["title_compact"] is True and now["title_view"] == "compact" and now["title_show_capacity"] is True, now
        # The control: a switch the compact title does not draw still turns it standard.
        for flip in (lambda: app._make_setting_toggle("title_show_cost")(None),
                     lambda: app._set_setting_from_theme("title_show_cost", True)):
            reset()
            flip()
            assert ("title_compact", False) in settings_sent() and ("title_view", "standard") in settings_sent(), sent


def _tests() -> list[tuple[str, Any]]:
    items = [
        (name, obj)
        for name, obj in globals().items()
        if name.startswith("test_") and callable(obj)
    ]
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
