"""The account-choice alert and the account-dialog gate on the ``app.py`` side.

Review round of 5 Dec 2026 (SHOULD 5, SHOULD 7):

* the alert reaches every surface formatted ONCE from the adapter's structured
  verdict (``slot``, ``count``, ``episode``), never parsed back out of a
  sentence, and never carries an account's alias;
* the worker publishes that verdict on ``UiSnapshot.account_choice`` from all
  three places it publishes ``alert``, so notify can key one notification per
  switch episode;
* the panel's ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`` gate is the accounts gate,
  with no version typed here.

Nothing here touches ``~/.claude`` or spawns a process. Run directly::

    CC_USAGE_WIDGET_NO_REVEAL=1 ~/.local/share/uv/tools/claude-swap/bin/python \
        tests/test_ownership_account_choice_app.py
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import app as app_mod  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget.contracts import SETTINGS_DEFAULTS, VENDOR_CLAUDE, AccountRow  # noqa: E402

KIND = app_mod.ALERT_ACCOUNT_CHOICE


def _row(slot: int, alias: str, *, is_active: bool = False) -> AccountRow:
    return AccountRow(
        slot=slot,
        alias=alias,
        email=f"{alias}@example.com",
        is_active=is_active,
        five_hour_pct=10.0,
        seven_day_pct=20.0,
        switchable=True,
        plan_type="claude_max_20x",
        vendor=VENDOR_CLAUDE,
    )


ROWS = (_row(1, "pat", is_active=True), _row(3, "orbit-7c"))


class _Source:
    """An adapter with a structured verdict whose own sentence is deliberately
    wrong: a surface that parsed the sentence would show its numbers and name."""

    def __init__(self, choice: Any, *, autoswitch: bool = True, switch_to: str | None = None) -> None:
        self.choice = choice
        self._autoswitch = autoswitch
        self._switch_to = switch_to

    def current_alert(self) -> tuple[str, str] | None:
        if self.choice is None:
            return None
        return (KIND, "Switched to orbit-7c. 9 sessions will ask which account to use")

    def account_choice_state(self) -> Any:
        return self.choice

    def account_choice_slot(self) -> int | None:
        return None if self.choice is None else self.choice.slot

    def refresh(self, *, force: bool = False) -> None:
        del force

    def rows(self) -> tuple[AccountRow, ...]:
        return ROWS

    def active(self) -> AccountRow | None:
        return ROWS[0]

    def autoswitch_enabled(self) -> bool:
        return self._autoswitch

    def poll_armed_handoff(self) -> str | None:
        return None

    def evaluate_autoswitch(self) -> str | None:
        return self._switch_to


def _worker(accounts: Any, published: list[Any]) -> Any:
    worker = app_mod.BackgroundWorker(
        publish=published.append,
        snapshot=app_mod.UiSnapshot(settings=dict(SETTINGS_DEFAULTS)),
        accounts=accounts,
        sources=(),
    )
    worker._collect_fleet = lambda _rows, _active: fleet.FleetSnapshot()  # type: ignore[method-assign]
    return worker


def test_alert_is_formatted_from_the_structured_verdict_not_the_sentence() -> None:
    # Why: the count and the target are data. A sentence that changes wording (or,
    # as here, disagrees) must not move what people are told, and an alias is a
    # person's name on a screen someone may share.
    choice = accounts_mod.AccountChoice(slot=3, count=2, episode=1_765_000_000_000)
    kind, text = app_mod._alert_of(_Source(choice))
    assert kind == KIND
    assert text == (
        "2 sessions are asking which account to use (switched to #3) — send each a message to choose"
    ), text
    assert "orbit-7c" not in text and "9" not in text
    # The menu's re-read keeps it verbatim (idempotent on the formatter's output).
    assert app_mod._account_choice_menu_line(text) == "⚠ " + text
    single = accounts_mod.AccountChoice(slot=None, count=1, episode=1_765_000_000_001)
    assert app_mod._alert_of(_Source(single))[1] == app_mod.ACCOUNT_CHOICE_LINE


def test_an_adapter_without_structure_never_gets_an_alias_onto_a_surface() -> None:
    # Why: the fallback sanitiser used to lift "orbit-7c" out of "Switched to
    # orbit-7c." when no slot was known, putting the alias on every surface.
    class _Plain:
        def current_alert(self) -> tuple[str, str]:
            return (KIND, "Switched to orbit-7c. 2 sessions will ask which account to use")

    kind, text = app_mod._alert_of(_Plain())
    assert kind == KIND
    assert "orbit-7c" not in text, text
    assert text.startswith("2 sessions are asking"), text


def test_worker_publishes_the_structured_verdict_from_every_alert_site() -> None:
    # Why: notify keys one notification per episode on `snapshot.account_choice`;
    # a publish site that drops it falls back to a sentence digest, which merges
    # two switches that share a slot and a count.
    first = accounts_mod.AccountChoice(slot=3, count=2, episode=1_765_000_000_000)
    second = accounts_mod.AccountChoice(slot=3, count=2, episode=1_765_000_060_000)
    # 1. The UI job.
    published: list[Any] = []
    source = _Source(first, autoswitch=False)
    worker = _worker(source, published)
    worker._run_accounts_job(force=False)
    assert published and published[-1].account_choice == first, published[-1:]
    # 2. An autoswitch tick that did not switch, but the verdict changed.
    published.clear()
    source = _Source(first)
    worker = _worker(source, published)
    worker._run_autoswitch_tick()
    assert published and published[-1].account_choice == first
    source.choice = second
    worker._snapshot = published[-1]
    worker._run_autoswitch_tick()
    assert published[-1].account_choice == second, published[-1].account_choice
    # Same sentence, new episode -> a new notification.
    keys = [
        e.key
        for e in notify_mod.detect(published[0], published[-1], threshold=90.0)
        if e.key.startswith("alert:account_choice:")
    ]
    assert keys == [f"alert:account_choice:e{second.episode}"], keys
    # 3. An autoswitch tick that switched.
    published.clear()
    source = _Source(first, switch_to="orbit-7c")
    worker = _worker(source, published)
    worker._run_autoswitch_tick()
    assert published and published[-1].account_choice == first, published[-1:]


def test_panel_dialog_gate_is_the_accounts_gate() -> None:
    # Why: the engine that holds back the alert and the panel indicator must agree
    # on whether the dialog is off; the panel used to parse on its own with a
    # (2, 1, 337) typed here as a fallback.
    for text in ("Claude Code 2.1.337", "2.1.337 (Claude Code)", "2.1.336", "", "garbage", "2.2.0"):
        assert app_mod._account_dialog_off_supported(text) is accounts_mod.account_dialog_off_supported(text), text
    assert app_mod._account_dialog_off_supported("Claude Code 2.1.337") is True
    assert app_mod.ACCOUNT_DIALOG_OFF_MIN_VERSION == (2, 1, 337)
    assert app_mod._parse_version("Claude Code 2.1.340") == (2, 1, 340)
    # A failing gate refuses rather than guessing.
    real = app_mod._accounts_dialog_off_supported

    def _boom(_text: Any) -> bool:
        raise RuntimeError("accounts unavailable")

    app_mod._accounts_dialog_off_supported = _boom  # type: ignore[assignment]
    try:
        assert app_mod._account_dialog_off_supported("2.1.400") is False
    finally:
        app_mod._accounts_dialog_off_supported = real  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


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
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
