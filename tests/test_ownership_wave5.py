"""Ownership, wave 5: four gaps closed (SPEC-CAPACITY 17.8).

===  ==============================================================  ==============================================
 1   a subagent's record never moves the main session's flags         ``test_a_subagents_*`` / ``test_a_main_thread_*``
 2   ``CLAUDE_CONFIG_DIR=~/.claude`` is the default profile           ``test_*default_profile*`` / ``test_hooks_*``
 3   one notice per account ask and per thinking drop                 ``test_the_*_notice_*``
 4   the warmest follower makes the Thinking Guard hold longer        ``test_*warm*`` / ``test_*context*``
 5   the claude_swap contract scan reads every module                 (``tests/test_ops.py``)
===  ==============================================================  ==============================================

Every transcript, settings file and registry record here is written by the test into a
temporary folder; no real transcript, settings file or process is read, and no signal
is sent. Run directly::

    PY=~/.local/share/uv/tools/claude-swap/bin/python
    $PY tests/test_ownership_wave5.py
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CC_USAGE_WIDGET_NO_REVEAL", "1")  # never open Finder from a test

from cc_usage_widget import accounts as accounts_mod  # noqa: E402
from cc_usage_widget import fleet  # noqa: E402
from cc_usage_widget import hooks as hooks_mod  # noqa: E402
from cc_usage_widget import notify as notify_mod  # noqa: E402
from cc_usage_widget.contracts import (  # noqa: E402
    SETTINGS_DEFAULTS,
    VENDOR_CLAUDE,
    AccountRow,
    normalize_settings,
)

PID = 4242
SID = "0c4e9a51-7d2b-4c1e-9f00-5b6a7c8d9e01"
CWD = "/work/orbit"
T1 = "2026-12-03T10:00:00.000Z"
T2 = "2026-12-03T10:05:00.000Z"
CANARY_PARENT = "feat-canary-branch-9k3"
CANARY_CWD = f"/work/{CANARY_PARENT}/orbit-7c"


# --- record shapes (docs/OWNERSHIP.md E3, E4; tests/test_limit_latch.py) ----------------------


def refusal(*, side: bool = False) -> dict[str, Any]:
    """Claude Code's synthetic ``stored_login_refused`` record (E3)."""
    rec: dict[str, Any] = {
        "type": "assistant",
        "isApiErrorMessage": True,
        "error": "invalid_request",
        "apiError": "stored_login_refused",
        "message": {
            "role": "assistant",
            "model": "<synthetic>",
            "content": [{"type": "text", "text": "This session belongs to another account, so nothing was sent."}],
        },
        "timestamp": T1,
    }
    if side:
        rec["isSidechain"] = True
    return rec


def thinking_notice(*, side: bool = False) -> dict[str, Any]:
    """The informational system notice of a thinking drop (E4)."""
    return {
        "type": "system",
        "subtype": "informational",
        "level": "warning",
        "isMeta": False,
        "isSidechain": side,
        "content": "Claude can't use thinking from another organization in this conversation.",
        "timestamp": T1,
    }


def good_reply(*, side: bool = False, thinking: bool = False, usage: dict[str, int] | None = None) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": "Picking up where we stopped."}]
    if thinking:
        content.insert(0, {"type": "thinking", "thinking": "plan", "signature": "sig"})
    rec: dict[str, Any] = {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": content,
            "usage": usage or {"input_tokens": 120, "output_tokens": 30},
        },
        "timestamp": T2,
    }
    if side:
        rec["isSidechain"] = True
    return rec


def limit_stop(*, side: bool = False, text: str = "You've hit your limit · resets 5pm") -> dict[str, Any]:
    rec: dict[str, Any] = {
        "type": "assistant",
        "isApiErrorMessage": True,
        "error": "rate_limit",
        "message": {"role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": text}]},
        "timestamp": T1,
    }
    if side:
        rec["isSidechain"] = True
    return rec


def credits_stop(*, side: bool = False) -> dict[str, Any]:
    return limit_stop(side=side, text="Fable 5.2 now requires usage credits")


def lines(*records: dict[str, Any]) -> list[bytes]:
    return [json.dumps(rec).encode("utf-8") for rec in records]


def own(*records: dict[str, Any]) -> tuple[bool, bool]:
    return fleet._fold_ownership(lines(*records), (False, False))


def stop(*records: dict[str, Any]) -> tuple[bool, bool, Any]:
    return fleet._fold_records(lines(*records), fleet._NO_STOP)


# --- 1. sidechain records ------------------------------------------------------------------------


def test_a_subagents_refusal_does_not_set_the_account_ask() -> None:
    """A subagent refused under another account is not the person's question to answer:
    the main session did not stop, so the panel must not say it waits for an account."""
    assert own(refusal(side=True)) == (False, False)
    # Control: the same record on the main thread is an ask.
    assert own(refusal()) == (True, False)


def test_a_subagents_good_reply_does_not_clear_the_main_threads_ask() -> None:
    """The main thread still waits for the person after a subagent answers: clearing the
    ask on that reply would hide a session that cannot go on."""
    assert own(refusal(), good_reply(side=True)) == (True, False)
    assert own(refusal(), good_reply()) == (False, False)


def test_a_subagents_thinking_notice_does_not_set_the_drop() -> None:
    assert own(thinking_notice(side=True)) == (False, False)
    assert own(thinking_notice()) == (False, True)


def test_a_subagents_thinking_reply_does_not_clear_the_main_threads_drop() -> None:
    """Only the main thread's own thinking working again ends the drop."""
    assert own(thinking_notice(), good_reply(side=True, thinking=True)) == (False, True)
    assert own(thinking_notice(), good_reply(thinking=True)) == (False, False)


def test_a_subagents_limit_or_credits_stop_does_not_latch_the_main_session() -> None:
    """A subagent at a limit or out of credits did not stop the session the person drives."""
    assert stop(limit_stop(side=True))[:2] == (False, False)
    assert stop(credits_stop(side=True))[:2] == (False, False)
    # Controls: the main thread's stops latch.
    assert stop(limit_stop())[:2] == (False, True)
    assert stop(credits_stop())[:2] == (True, False)


def test_a_subagents_good_reply_does_not_release_the_main_sessions_stop() -> None:
    """A subagent's reply after the main thread stopped is not the session going on."""
    assert stop(limit_stop(), good_reply(side=True))[:2] == (False, True)
    assert stop(credits_stop(), good_reply(side=True))[:2] == (True, False)
    assert stop(limit_stop(), good_reply())[:2] == (False, False)


def test_a_main_thread_record_marked_not_sidechain_still_counts() -> None:
    """``isSidechain: false`` (what every main record carries) is the main thread."""
    rec = refusal()
    rec["isSidechain"] = False
    assert own(rec) == (True, False)
    stopped = limit_stop()
    stopped["isSidechain"] = False
    assert stop(stopped)[:2] == (False, True)


class Harness:
    """One synthetic session: a transcript in a temporary projects root, a registry
    record passed straight in (no real pid is looked at), and its own latch."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.projects = root / "projects"
        slug = re.sub(r"[^a-zA-Z0-9-]", "-", CWD)
        (self.projects / slug).mkdir(parents=True, exist_ok=True)
        self.path = self.projects / slug / f"{SID}.jsonl"
        self.latch = fleet.LimitLatch()

    def write(self, *records: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            for rec in records:
                fh.write(json.dumps(rec) + "\n")

    def run(self, *, latch: bool = True) -> tuple[dict[str, Any], dict[int, Any], dict[int, int]]:
        record = {"pid": PID, "sessionId": SID, "cwd": CWD, "kind": "interactive"}
        notices: dict[int, Any] = {}
        contexts: dict[int, int] = {}
        out = fleet.detect_session_interruptions(
            self.root / "sessions",
            [self.projects],
            records=[record],
            latch=self.latch if latch else None,
            now=time.time(),
            notices=notices,
            contexts=contexts,
        )
        return out.get(PID, {}), notices, contexts


@contextlib.contextmanager
def harness() -> Iterator[Harness]:
    with tempfile.TemporaryDirectory() as tmp:
        yield Harness(Path(tmp))


def test_the_latch_holds_a_main_ask_and_stop_through_a_subagents_reply_across_passes() -> None:
    """The latch reads only what a transcript grew by: a subagent's reply arriving on a
    later pass must not release what an earlier pass saw on the main thread."""
    with harness() as h:
        h.write(refusal(), limit_stop())
        got, notices, _ctx = h.run()
        assert got.get("hit_rate_limit") is True and notices[PID]["awaiting_account_choice"] is True
        h.write(good_reply(side=True, thinking=True))
        got, notices, _ctx = h.run()
        assert got.get("hit_rate_limit") is True, got
        assert notices.get(PID, {}).get("awaiting_account_choice") is True, notices
        h.write(good_reply())
        got, notices, _ctx = h.run()
        assert got == {} and PID not in notices, (got, notices)


ACCT_1, ORG_1 = "acct-1111-orbit", "org-1111-orbit"
ACCT_2, ORG_2 = "acct-2222-ember", "org-2222-ember"
OWNER_IDENTITIES = {1: ("pat@example.com", ORG_1, ACCT_1), 2: ("sam@example.com", ORG_2, ACCT_2)}


def owner_record(acct: str, org: str, *, side: bool = False) -> dict[str, Any]:
    """A ``session-owner`` record (E2); with *side* a subagent wrote it."""
    rec: dict[str, Any] = {"type": "session-owner", "accountUuid": acct, "organizationUuid": org, "sessionId": SID}
    if side:
        rec["isSidechain"] = True
    return rec


def _owner_of(h: Harness, tail_cache: dict[Path, tuple[bytes, int]] | None = None) -> tuple[Any, ...]:
    """What ``bswap fix-thinking`` and the panel ask: the slot owning the session (org
    level, account level), with the current login on slot 1."""
    return fleet.detect_workspace_owner(
        CWD,
        OWNER_IDENTITIES,
        current_slot=1,
        session_id=SID,
        projects_root=h.projects,
        tail_cache=tail_cache,
        allow_recent_fallback=False,
    )


def test_a_subagents_owner_record_never_names_the_sessions_owner() -> None:
    """The owner lookup feeds the switch of the global login (``bswap fix-thinking``
    restores the owner's slot): a subagent's record naming slot 2 after the main
    session's record naming slot 1 must leave slot 1 the owner, at the org level and
    the account level, by every read that finds it (SPEC-CAPACITY 17.8)."""
    side_turn = good_reply(side=True)
    side_turn["organizationUuid"] = ORG_2  # turn metadata: the third org needle
    with harness() as h:
        h.write(owner_record(ACCT_1, ORG_1), owner_record(ACCT_2, ORG_2, side=True), side_turn)
        # The bounded tail read, no cache.
        assert fleet.detect_jsonl_owner(h.path) == (ORG_1, (ACCT_1, ORG_1))
        assert _owner_of(h) == (1, False, 1, False)
        # The hint the latch leaves for the lookup (no read of the file there).
        cache: dict[Path, tuple[bytes, int]] = {}
        fleet._latched_state(h.path, h.path.stat(), (PID, SID), h.latch, cache)
        assert _owner_of(h, cache) == (1, False, 1, False), cache
        # A later pass that reads only the subagent's growth keeps the main owner too.
        h.write(owner_record(ACCT_2, ORG_2, side=True))
        cache = {}
        fleet._latched_state(h.path, h.path.stat(), (PID, SID), h.latch, cache)
        assert _owner_of(h, cache) == (1, False, 1, False), cache
        # Control: the main thread's own new owner record does move it.
        h.write(owner_record(ACCT_2, ORG_2))
        assert fleet.detect_jsonl_owner(h.path) == (ORG_2, (ACCT_2, ORG_2))
        cache = {}
        fleet._latched_state(h.path, h.path.stat(), (PID, SID), h.latch, cache)
        assert _owner_of(h, cache) == (2, True, 2, True), cache


def test_a_subagents_owner_record_at_a_long_transcripts_head_is_not_the_owner() -> None:
    """In a transcript past the 256 KiB tail the account comes from the once-read
    32 KiB head: the subagent's record there must not win over the main one either."""
    filler = {"type": "user", "message": {"role": "user", "content": "x" * 4_000}, "timestamp": T1}
    with harness() as h:
        h.write(owner_record(ACCT_1, ORG_1), owner_record(ACCT_2, ORG_2, side=True))
        h.write(*([filler] * 80))  # ~320 KiB: both owner records sit outside the tail
        assert h.path.stat().st_size > 256 * 1024
        org, acct = fleet.detect_jsonl_owner(h.path)
        assert org is None and acct == (ACCT_1, ORG_1), (org, acct)


# --- 2. the explicit default profile -----------------------------------------------------------


def test_every_spelling_of_the_default_profile_is_the_default_profile() -> None:
    """``CLAUDE_CONFIG_DIR=~/.claude`` follows the default login exactly like an unset
    one; reading it as a pinned profile hid its compaction from the switch at the boundary."""
    home = "/home/pat"
    for value in (None, "", "   ", "~/.claude", "~/.claude/", "/home/pat/.claude", "/home/pat/.claude/"):
        assert accounts_mod.is_default_profile_dir(value, home=home) is True, value
    for value in (
        "/home/pat/.claude-swap-backup/sessions/2-pat",
        "/home/pat/.claudex",
        "/home/pat/.claude/sessions",
        "/home/sam/.claude",
        "~/.claude-work",
        ".claude",
    ):
        assert accounts_mod.is_default_profile_dir(value, home=home) is False, value
    # An empty home names no folder: only the tilde spellings and blank stay default.
    assert accounts_mod.is_default_profile_dir("/.claude", home="") is False


def _older_precompact_command(widget_home: Path) -> str:
    """The PreCompact line as builds before wave 5 wrote it (a6fc90f), frozen here: it
    read the default profile only from an empty ``CLAUDE_CONFIG_DIR``."""
    q_marks = shlex.quote(str(hooks_mod.marks_file_path(widget_home)))
    q_armed = shlex.quote(str(hooks_mod.armed_file_path(widget_home)))
    return (
        "umask 077; "
        f"m={q_marks}; a={q_armed}; "
        'in=$(head -c 4096 2>/dev/null | tr "\\r\\n" "  " || true); '
        'sid=$(printf "%s" "$in" | sed -nE \'s/.*"session_id"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        'src=$(printf "%s" "$in" | sed -nE \'s/.*"trigger"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        '[ -z "$src" ] && src=$(printf "%s" "$in" | sed -nE \'s/.*"source"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); '
        '[ -z "$src" ] && src=compact; '
        'cfg=$(printf "%s" "${CLAUDE_CONFIG_DIR:-}" | tr -d \'"\\\\\\r\\n\'); '
        'ts=$(date +%s 2>/dev/null || echo 0); '
        'mkdir -p "$(dirname "$m")" 2>/dev/null || true; '
        'printf \'{"ts":%s,"event":"PreCompact","source":"%s","session_id":"%s","config_dir":"%s"}\\n\' "$ts" "$src" "$sid" "$cfg" >> "$m" 2>/dev/null || true; '
        f'tail -n 200 "$m" > "$m.tmp.$$" 2>/dev/null && mv -f "$m.tmp.$$" "$m" 2>/dev/null || rm -f "$m.tmp.$$" 2>/dev/null; '
        'p=0; '
        'case "${CLAUDE_CODE_PRINT:-}:${CLAUDE_CODE_ENTRYPOINT:-}" in 1:*|*:print|*:sdk-cli) p=1 ;; esac; '
        'if [ "$p" = 0 ]; then '
        '  pa=$(ps -o args= -p "$PPID" 2>/dev/null || true); '
        '  case " $pa " in *" -p "*|*" --print "*) p=1 ;; esac; '
        'fi; '
        'if [ "$p" = 0 ] && [ -r "$a" ]; then '
        '  if [ -z "${CLAUDE_CONFIG_DIR:-}" ]; then '
        '    if grep -q \'"armed"[[:space:]]*:[[:space:]]*true\' "$a" 2>/dev/null; then '
        '      printf "%s\\n" "Belkins: preserve key decisions, current state of the tree, and exact next step in the compaction summary so a clean handoff or resume needs no rework."; '
        '    fi; '
        '  else '
        '    slot=$(printf "%s" "$cfg" | sed -nE \'s|.*/sessions/([0-9]+)-[^/]*/*$|\\1|p\'); '
        '    if [ -n "$slot" ]; then '
        '      pw=$(tr "\\r\\n" "  " < "$a" 2>/dev/null | sed -nE \'s/.*"pinned_warn_slots"[[:space:]]*:[[:space:]]*\\[([^]]*)\\].*/\\1/p\'); '
        '      case ",$(printf "%s" "$pw" | tr -d " ")," in *",$slot,"*) '
        '        printf "Belkins: slot #%s nearing limit — finish or run /handoff\\n" "$slot" ;; '
        '      esac; '
        '    fi; '
        '  fi; '
        'fi; '
        f"exit 0 {hooks_mod.PRECOMPACT_MARKER}"
    )


_WAVE5_PRECOMPACT = 'umask 077; m=@MARKS@; a=@ARMED@; in=$(head -c 4096 2>/dev/null | tr "\\r\\n" "  " || true); sid=$(printf "%s" "$in" | sed -nE \'s/.*"session_id"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); src=$(printf "%s" "$in" | sed -nE \'s/.*"trigger"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); [ -z "$src" ] && src=$(printf "%s" "$in" | sed -nE \'s/.*"source"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); [ -z "$src" ] && src=compact; cfg=$(printf "%s" "${CLAUDE_CONFIG_DIR:-}" | tr -d \'"\\\\\\r\\n\'); case "$cfg" in *[![:space:]]*) ;; *) cfg="" ;; esac; case "$cfg" in "~/.claude"|"~/.claude/") cfg="" ;; esac; if [ -n "${HOME:-}" ]; then case "$cfg" in "$HOME/.claude"|"$HOME/.claude/") cfg="" ;; esac; fi; ts=$(date +%s 2>/dev/null || echo 0); mkdir -p "$(dirname "$m")" 2>/dev/null || true; printf \'{"ts":%s,"event":"PreCompact","source":"%s","session_id":"%s","config_dir":"%s"}\\n\' "$ts" "$src" "$sid" "$cfg" >> "$m" 2>/dev/null || true; tail -n 200 "$m" > "$m.tmp.$$" 2>/dev/null && mv -f "$m.tmp.$$" "$m" 2>/dev/null || rm -f "$m.tmp.$$" 2>/dev/null; p=0; case "${CLAUDE_CODE_PRINT:-}:${CLAUDE_CODE_ENTRYPOINT:-}" in 1:*|*:print|*:sdk-cli) p=1 ;; esac; if [ "$p" = 0 ]; then   pa=$(ps -o args= -p "$PPID" 2>/dev/null || true);   case " $pa " in *" -p "*|*" --print "*) p=1 ;; esac; fi; if [ "$p" = 0 ] && [ -r "$a" ]; then   if [ -z "$cfg" ]; then     if grep -q \'"armed"[[:space:]]*:[[:space:]]*true\' "$a" 2>/dev/null; then       printf "%s\\n" "Belkins: preserve key decisions, current state of the tree, and exact next step in the compaction summary so a clean handoff or resume needs no rework.";     fi;   else     slot=$(printf "%s" "$cfg" | sed -nE \'s|.*/sessions/([0-9]+)-[^/]*/*$|\\1|p\');     if [ -n "$slot" ]; then       pw=$(tr "\\r\\n" "  " < "$a" 2>/dev/null | sed -nE \'s/.*"pinned_warn_slots"[[:space:]]*:[[:space:]]*\\[([^]]*)\\].*/\\1/p\');       case ",$(printf "%s" "$pw" | tr -d " ")," in *",$slot,"*)         printf "Belkins: slot #%s nearing limit — finish or run /handoff\\n" "$slot" ;;       esac;     fi;   fi; fi; exit 0 # belkins-compact-hook:PreCompact'
"""The PreCompact line wave 5 wrote (ba9841b) before marks dropped the path, frozen."""

_WAVE5_SESSIONSTART = 'umask 077; m=@MARKS@; in=$(head -c 4096 2>/dev/null | tr "\\r\\n" "  " || true); sid=$(printf "%s" "$in" | sed -nE \'s/.*"session_id"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); src=$(printf "%s" "$in" | sed -nE \'s/.*"source"[[:space:]]*:[[:space:]]*"([^"]*)".*/\\1/p\' | tr -d \'"\\\\\'); [ -z "$src" ] && src=compact; cfg=$(printf "%s" "${CLAUDE_CONFIG_DIR:-}" | tr -d \'"\\\\\\r\\n\'); case "$cfg" in *[![:space:]]*) ;; *) cfg="" ;; esac; case "$cfg" in "~/.claude"|"~/.claude/") cfg="" ;; esac; if [ -n "${HOME:-}" ]; then case "$cfg" in "$HOME/.claude"|"$HOME/.claude/") cfg="" ;; esac; fi; ts=$(date +%s 2>/dev/null || echo 0); mkdir -p "$(dirname "$m")" 2>/dev/null || true; printf \'{"ts":%s,"event":"SessionStart","source":"%s","session_id":"%s","config_dir":"%s"}\\n\' "$ts" "$src" "$sid" "$cfg" >> "$m" 2>/dev/null || true; tail -n 200 "$m" > "$m.tmp.$$" 2>/dev/null && mv -f "$m.tmp.$$" "$m" 2>/dev/null || rm -f "$m.tmp.$$" 2>/dev/null; exit 0 # belkins-compact-hook:SessionStart'
"""The SessionStart line wave 5 wrote (ba9841b) before marks dropped the path, frozen."""


def _wave5_commands(widget_home: Path) -> tuple[str, str]:
    """The two lines as the wave 5 build wrote them for *widget_home*: they put a pinned
    profile's full path in the mark's ``config_dir``."""
    q_marks = shlex.quote(str(hooks_mod.marks_file_path(widget_home)))
    q_armed = shlex.quote(str(hooks_mod.armed_file_path(widget_home)))
    pre = _WAVE5_PRECOMPACT.replace("@MARKS@", q_marks).replace("@ARMED@", q_armed)
    return pre, _WAVE5_SESSIONSTART.replace("@MARKS@", q_marks)


def _run_hook(cmd: str, payload: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """The real hook line under ``/bin/sh``, under ``script``-free stdin, bounded."""
    return subprocess.run(
        ["/bin/sh", "-c", cmd], input=payload, text=True, capture_output=True, env=env, timeout=20
    )


def test_the_hook_line_writes_every_default_profile_spelling_as_the_default_profile() -> None:
    """Run the real PreCompact and SessionStart lines with each spelling of
    ``CLAUDE_CONFIG_DIR``: the mark says default profile (``""``) and qualifies for the
    compaction switch, and the armed follower gets its summary instruction."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home-pat"
        home.mkdir()
        widget = root / "widget"
        widget.mkdir()
        hooks_mod.armed_file_path(widget).write_text(
            json.dumps({"armed": True, "ts": 1.0, "from_slot": 1, "to_slot": 2, "pinned_warn_slots": []}),
            encoding="utf-8",
        )
        cmd_pre = hooks_mod.build_precompact_command(widget)
        cmd_ss = hooks_mod.build_sessionstart_command(widget)
        assert "python" not in cmd_pre.lower() and "python" not in cmd_ss.lower()
        base = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
        spellings: list[str | None] = [None, "", "~/.claude", "~/.claude/", f"{home}/.claude", f"{home}/.claude/"]
        for index, value in enumerate(spellings):
            env = dict(base)
            if value is not None:
                env["CLAUDE_CONFIG_DIR"] = value
            pre = _run_hook(cmd_pre, json.dumps({"session_id": f"s-{index}", "trigger": "auto"}), env)
            assert pre.returncode == 0, (value, pre.stderr)
            assert "compaction summary" in pre.stdout, (value, pre.stdout)
            ss = _run_hook(cmd_ss, json.dumps({"session_id": f"s-{index}", "source": "compact"}), env)
            assert ss.returncode == 0, (value, ss.stderr)
        marks = [json.loads(x) for x in hooks_mod.marks_file_path(widget).read_text(encoding="utf-8").splitlines()]
        assert len(marks) == 2 * len(spellings), marks
        for mark in marks:
            assert mark["config_dir"] == "" and mark["slot"] == "", mark
        now = float(marks[0]["ts"])
        with _home(str(home)):
            assert all(
                accounts_mod._compaction_mark_qualifies(m, now=now, platform="darwin")
                for m in marks
                if m["event"] == "PreCompact"
            )


def test_a_pinned_sessions_mark_holds_its_slot_number_and_never_its_path() -> None:
    """A pinned profile's folder carries the home folder and the account's name: the
    mark says ``pinned`` and the slot number (the leading digits of the folder's own
    name, ``<N>-<slug>``) and nothing of the path, from both hooks; the reader still
    keeps it away from the compaction switch, and the pinned advisory still fires."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home-pat"
        home.mkdir()
        widget = root / "widget"
        widget.mkdir()
        hooks_mod.armed_file_path(widget).write_text(
            json.dumps({"armed": True, "ts": 1.0, "from_slot": 1, "to_slot": 2, "pinned_warn_slots": [12]}),
            encoding="utf-8",
        )
        cmd_pre = hooks_mod.build_precompact_command(widget)
        cmd_ss = hooks_mod.build_sessionstart_command(widget)
        assert "python" not in cmd_pre.lower() and "python" not in cmd_ss.lower()
        base = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
        cases = [
            (f"{home}/.claude-swap-backup/sessions/12-orbit-7c", "12"),
            (f"{home}/.claude-swap-backup/sessions/12-orbit-7c/", "12"),
            (f"{home}/profiles/3-pat//", "3"),
            (f"{home}/.claude-work", ""),
            ("/work/orbit/x7-pat", ""),
        ]
        for index, (prof, slot) in enumerate(cases):
            env = {**base, "CLAUDE_CONFIG_DIR": prof}
            pre = _run_hook(cmd_pre, json.dumps({"session_id": f"p-{index}", "trigger": "auto"}), env)
            assert pre.returncode == 0 and "compaction summary" not in pre.stdout, (prof, pre)
            if slot == "12":
                assert "slot #12 nearing limit" in pre.stdout, pre.stdout  # the advisory still reads the path
            ss = _run_hook(cmd_ss, json.dumps({"session_id": f"p-{index}", "source": "compact"}), env)
            assert ss.returncode == 0, (prof, ss.stderr)
            got = [json.loads(x) for x in hooks_mod.marks_file_path(widget).read_text(encoding="utf-8").splitlines()]
            for mark in got[-2:]:
                assert mark["config_dir"] == "pinned" and mark["slot"] == slot, (prof, mark)
                assert mark["session_id"] == f"p-{index}", mark
        text = hooks_mod.marks_file_path(widget).read_text(encoding="utf-8")
        for needle in (str(home), "home-pat", "orbit-7c", "claude-swap-backup", "profiles", "/work/orbit", "/"):
            assert needle not in text, needle
        now = float(got[-1]["ts"])
        with _home(str(home)):
            assert not any(accounts_mod._compaction_mark_qualifies(m, now=now, platform="darwin") for m in got)


@contextlib.contextmanager
def _home(value: str) -> Iterator[None]:
    prev = os.environ.get("HOME")
    os.environ["HOME"] = value
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = prev


def test_the_mark_reader_takes_a_mark_an_older_hook_wrote_with_the_spelled_out_default() -> None:
    """An older hook wrote ``CLAUDE_CONFIG_DIR`` verbatim; its marks still come from
    followers and must still move the switch to the compaction boundary."""
    now = 1_800_000_000.0
    with _home("/home/pat"):
        for value in ("~/.claude", "~/.claude/", "/home/pat/.claude", "/home/pat/.claude/", ""):
            mark = {"ts": now, "event": "PreCompact", "source": "auto", "session_id": "s", "config_dir": value}
            assert accounts_mod._compaction_mark_qualifies(mark, now=now, platform="darwin") is True, value
        pinned = {"ts": now, "event": "PreCompact", "config_dir": "/home/pat/.claude-swap-backup/sessions/2-pat"}
        assert accounts_mod._compaction_mark_qualifies(pinned, now=now, platform="darwin") is False


def test_the_mark_reader_takes_an_older_marks_path_as_pinned_and_returns_no_path() -> None:
    """An earlier build wrote a pinned profile's full path into ``config_dir``: the reader
    reads it as a pinned session (never at the compaction switch) and what it returns
    holds no path; this build's ``pinned`` mark and a default mark read as before."""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        home = tmp / "home-pat"
        marks = tmp / accounts_mod.COMPACT_MARKS_FILENAME
        marks.write_text("", encoding="utf-8")
        src = accounts_mod.SwapAccountSource(settings={})
        src._compact_home = tmp
        with _home(str(home)):
            assert src._read_new_compact_marks() == []
            now = time.time()
            prof = f"{home}/.claude-swap-backup/sessions/2-orbit-7c"
            written = [
                {"ts": now, "event": "PreCompact", "source": "auto", "session_id": "a", "config_dir": prof},
                {"ts": now, "event": "PreCompact", "source": "auto", "session_id": "b", "config_dir": "pinned", "slot": "2"},
                {"ts": now, "event": "PreCompact", "source": "auto", "session_id": "c", "config_dir": f"{home}/.claude"},
                {"ts": now, "event": "PreCompact", "source": "auto", "session_id": "d", "config_dir": "", "slot": "/x/9"},
            ]
            with marks.open("a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(m) + "\n" for m in written))
            got = src._read_new_compact_marks()
            assert [(m["session_id"], m["config_dir"], m["slot"]) for m in got] == [
                ("a", "pinned", ""),
                ("b", "pinned", "2"),
                ("c", "", ""),
                ("d", "", ""),
            ], got
            assert str(home) not in json.dumps(got) and "orbit-7c" not in json.dumps(got)
            assert [accounts_mod._compaction_mark_qualifies(m, now=now, platform="darwin") for m in got] == [
                False,
                False,
                True,
                True,
            ]


def _install_older(s_path: Path, widget: Path) -> None:
    """``bswap hooks on`` as an earlier build ran it: the same installer, the older line."""
    current = hooks_mod.build_precompact_command
    hooks_mod.build_precompact_command = lambda home=None: _older_precompact_command(widget)  # type: ignore[assignment]
    try:
        hooks_mod.install_hooks(s_path, widget_home=widget)
    finally:
        hooks_mod.build_precompact_command = current  # type: ignore[assignment]


ORIGINAL_SETTINGS = b'{\n  "model": "opus",\n  "hooks": {\n    "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "true"}]}]\n  }\n}\n'


def test_hooks_status_reports_the_older_text_as_installed_and_older_and_on_replaces_it() -> None:
    """A Mac that ran ``bswap hooks on`` before this build keeps the older line until
    someone runs it again: status must say so, and ``on`` must put this build's line in."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        widget = root / "widget"
        s_path = root / "settings.json"
        s_path.write_bytes(ORIGINAL_SETTINGS)
        _install_older(s_path, widget)
        st = hooks_mod.hooks_status(s_path, widget_home=widget)
        assert st["installed"] is True and st["older"] is True and st["current"] is False, st
        on = hooks_mod.install_hooks(s_path, widget_home=widget)
        assert on["changed"] is True and on["older"] is False and on["current"] is True, on
        data = json.loads(s_path.read_text(encoding="utf-8"))
        commands = [h["command"] for g in data["hooks"]["PreCompact"] for h in g["hooks"]]
        assert commands == [hooks_mod.build_precompact_command(widget)], commands
        assert data["hooks"]["Stop"][0]["hooks"][0]["command"] == "true"
        # The backup is still the file from before the first install.
        assert hooks_mod.backup_settings_path(s_path).read_bytes() == ORIGINAL_SETTINGS
        # This build's line on its own is current.
        assert hooks_mod.hooks_status(s_path, widget_home=widget)["older"] is False


def test_bswap_hooks_status_says_when_the_installed_text_is_older() -> None:
    """The person learns of the older line from the command they would run, not from a
    data key: status says to run ``bswap hooks on``, and stops saying it once that ran."""
    import contextlib
    import io
    import re

    from cc_usage_widget import bswap_cli

    def status(s_path: Path) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert bswap_cli._cmd_hooks(["status"], settings_path=s_path) == 0
        return re.sub(r"\x1b\[[0-9;]*m", "", buf.getvalue())

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        widget = root / "widget"
        s_path = root / "settings.json"
        s_path.write_bytes(ORIGINAL_SETTINGS)
        _install_older(s_path, widget)
        older = hooks_mod.hooks_status(s_path, widget_home=widget)
        assert older["older"] is True
        current = dict(older, older=False, current=True)
        real = hooks_mod.hooks_status
        try:
            hooks_mod.hooks_status = lambda *a, **kw: older  # type: ignore[assignment]
            said = status(s_path)
            assert "INSTALLED" in said and "Older hook text: run `bswap hooks on`" in said, said
            hooks_mod.hooks_status = lambda *a, **kw: current  # type: ignore[assignment]
            assert "Older hook text" not in status(s_path)
        finally:
            hooks_mod.hooks_status = real  # type: ignore[assignment]


def test_hooks_off_removes_the_older_text_and_restores_the_file_byte_for_byte() -> None:
    """``off`` takes away either spelling, and an older on, a newer on, then off still
    gives back the exact bytes the person had."""
    for replace_first in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            widget = root / "widget"
            s_path = root / "settings.json"
            s_path.write_bytes(ORIGINAL_SETTINGS)
            _install_older(s_path, widget)
            if replace_first:
                hooks_mod.install_hooks(s_path, widget_home=widget)
            off = hooks_mod.uninstall_hooks(s_path, widget_home=widget)
            assert off["changed"] is True and off["installed"] is False and off["restored_exact"] is True, off
            assert s_path.read_bytes() == ORIGINAL_SETTINGS
            assert hooks_mod.HOOK_MARKER_PREFIX not in s_path.read_text(encoding="utf-8")


def test_the_wave5_hook_text_that_wrote_the_path_is_older_and_on_and_off_handle_it() -> None:
    """A Mac that ran ``bswap hooks on`` under wave 5 has lines that write a pinned
    profile's path: status says installed and older, ``on`` replaces both lines,
    ``off`` removes them, and on then off gives the person's bytes back."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        widget = root / "widget"
        widget.mkdir()
        old_pre, old_ss = _wave5_commands(widget)
        # Control: the frozen text really is the one that leaked the path.
        prof = f"{root}/home-pat/.claude-swap-backup/sessions/2-orbit-7c"
        env = {"PATH": "/usr/bin:/bin", "HOME": f"{root}/home-pat", "CLAUDE_CONFIG_DIR": prof}
        assert _run_hook(old_ss, '{"session_id":"s","source":"compact"}', env).returncode == 0
        assert prof in hooks_mod.marks_file_path(widget).read_text(encoding="utf-8")
        assert old_pre != hooks_mod.build_precompact_command(widget)
        assert old_ss != hooks_mod.build_sessionstart_command(widget)
        for then_on in (True, False):
            s_path = root / f"settings-{then_on}.json"
            s_path.write_bytes(ORIGINAL_SETTINGS)
            cur_pre, cur_ss = hooks_mod.build_precompact_command, hooks_mod.build_sessionstart_command
            hooks_mod.build_precompact_command = lambda home=None: old_pre  # type: ignore[assignment]
            hooks_mod.build_sessionstart_command = lambda home=None: old_ss  # type: ignore[assignment]
            try:
                hooks_mod.install_hooks(s_path, widget_home=widget)
            finally:
                hooks_mod.build_precompact_command = cur_pre  # type: ignore[assignment]
                hooks_mod.build_sessionstart_command = cur_ss  # type: ignore[assignment]
            st = hooks_mod.hooks_status(s_path, widget_home=widget)
            assert st["installed"] is True and st["older"] is True and st["current"] is False, st
            if then_on:
                on = hooks_mod.install_hooks(s_path, widget_home=widget)
                assert on["changed"] is True and on["current"] is True and on["older"] is False, on
                data = json.loads(s_path.read_text(encoding="utf-8"))
                got = {ev: [h["command"] for g in data["hooks"][ev] for h in g["hooks"]] for ev in ("PreCompact", "SessionStart")}
                assert got == {
                    "PreCompact": [hooks_mod.build_precompact_command(widget)],
                    "SessionStart": [hooks_mod.build_sessionstart_command(widget)],
                }, got
            off = hooks_mod.uninstall_hooks(s_path, widget_home=widget)
            assert off["changed"] is True and off["installed"] is False and off["restored_exact"] is True, off
            assert s_path.read_bytes() == ORIGINAL_SETTINGS


def test_hooks_on_then_off_restores_the_file_byte_for_byte() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        widget = root / "widget"
        s_path = root / "settings.json"
        s_path.write_bytes(ORIGINAL_SETTINGS)
        on = hooks_mod.install_hooks(s_path, widget_home=widget)
        assert on["current"] is True and on["older"] is False
        hooks_mod.uninstall_hooks(s_path, widget_home=widget)
        assert s_path.read_bytes() == ORIGINAL_SETTINGS


# --- 3. the two notices ----------------------------------------------------------------------------


def _session(**over: Any) -> fleet.SessionRow:
    base: dict[str, Any] = dict(pid=PID, cwd=CANARY_CWD, name="orbit-7c", session_id=SID, status="waiting")
    base.update(over)
    return fleet.SessionRow(**base)


def _snap(*sessions: fleet.SessionRow, **settings: Any) -> Any:
    return SimpleNamespace(sessions=tuple(sessions), settings=normalize_settings({**SETTINGS_DEFAULTS, **settings}))


class RecordingSender:
    def __init__(self) -> None:
        self.events: list[notify_mod.Event] = []

    def send(self, event: notify_mod.Event) -> bool:
        self.events.append(event)
        return True


def _notifier(root: Path, clock: list[float], **settings: Any) -> tuple[notify_mod.Notifier, RecordingSender]:
    mac = RecordingSender()
    resolved = normalize_settings({**SETTINGS_DEFAULTS, **settings})
    notifier = notify_mod.Notifier(
        settings=lambda: resolved,
        ledger_path=root / "notify_state.json",
        credentials_path=root / "notify.json",
        mac_sender=mac,
        clock=lambda: clock[0],
        dispatch=lambda work: work(),
    )
    return notifier, mac


def _kinds(events: list[notify_mod.Event]) -> list[str]:
    return [e.kind for e in events]


def test_the_settings_for_the_two_notices_exist_and_are_on_by_default() -> None:
    """Both notices are wanted by default; the keys must be declared, or a saved
    settings file would drop them."""
    assert SETTINGS_DEFAULTS["notify_session_asking"] is True
    assert SETTINGS_DEFAULTS["notify_thinking_dropped"] is True
    kept = normalize_settings({"notify_session_asking": False, "notify_thinking_dropped": False})
    assert kept["notify_session_asking"] is False and kept["notify_thinking_dropped"] is False


def test_the_asking_notice_fires_once_per_ask_and_again_for_a_new_ask() -> None:
    """A session that cannot go on until the person picks an account is worth one
    interruption; the same ask every 30 s would be noise, and a later ask is news again."""
    with tempfile.TemporaryDirectory() as tmp:
        clock = [1_000.0]
        notifier, mac = _notifier(Path(tmp), clock)
        calm = _snap(_session())
        asking = _snap(_session(awaiting_account_choice=True))
        assert _kinds(notifier.notify(calm, asking)) == ["asking"]
        clock[0] += 30.0
        # The same ask on the next pass, in a new snapshot as the worker builds one.
        nxt = _snap(_session(awaiting_account_choice=True))
        assert notifier.notify(asking, nxt) == []
        clock[0] += 60.0
        # Answered, and seen answered past the ledger's 60 s throttle: the key is released.
        assert notifier.notify(asking, calm) == []
        clock[0] += 30.0
        assert _kinds(notifier.notify(calm, asking)) == ["asking"]  # a new ask
        assert len(mac.events) == 2


def test_the_asking_notice_is_not_sent_again_after_a_restart_while_the_same_ask_stands() -> None:
    """The ledger, not the previous snapshot, makes it once: a restart sees no previous."""
    with tempfile.TemporaryDirectory() as tmp:
        clock = [1_000.0]
        notifier, _mac = _notifier(Path(tmp), clock)
        asking = _snap(_session(awaiting_account_choice=True))
        assert _kinds(notifier.notify(None, asking)) == ["asking"]
        clock[0] += 30.0
        again, _mac2 = _notifier(Path(tmp), clock)
        assert again.notify(None, asking) == []


def test_the_thinking_notice_fires_once_per_drop_and_again_for_a_new_drop() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        clock = [1_000.0]
        notifier, _mac = _notifier(Path(tmp), clock)
        calm = _snap(_session())
        dropped = _snap(_session(thinking_dropped=True))
        assert _kinds(notifier.notify(calm, dropped)) == ["thinking-dropped"]
        clock[0] += 30.0
        assert notifier.notify(dropped, _snap(_session(thinking_dropped=True))) == []
        clock[0] += 60.0
        assert notifier.notify(dropped, calm) == []  # thinking works again
        clock[0] += 30.0
        assert _kinds(notifier.notify(calm, dropped)) == ["thinking-dropped"]  # a new drop


def test_each_notice_is_silent_when_its_own_setting_is_off() -> None:
    """Each has its own switch: turning one off must not silence the other."""
    both = _session(awaiting_account_choice=True, thinking_dropped=True)
    calm = _session()
    with tempfile.TemporaryDirectory() as tmp:
        clock = [1_000.0]
        notifier, _mac = _notifier(Path(tmp), clock, notify_session_asking=False)
        got = notifier.notify(_snap(calm, notify_session_asking=False), _snap(both, notify_session_asking=False))
        assert _kinds(got) == ["thinking-dropped"], _kinds(got)
    with tempfile.TemporaryDirectory() as tmp:
        clock = [1_000.0]
        notifier, _mac = _notifier(Path(tmp), clock, notify_thinking_dropped=False)
        got = notifier.notify(_snap(calm, notify_thinking_dropped=False), _snap(both, notify_thinking_dropped=False))
        assert _kinds(got) == ["asking"], _kinds(got)
    # The pure rule reads the snapshot's settings too.
    assert notify_mod._session_notice_conditions(
        _snap(both, notify_session_asking=False, notify_thinking_dropped=False)
    ) == {}


def test_both_notices_are_silent_under_the_notifications_switch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        clock = [1_000.0]
        notifier, mac = _notifier(Path(tmp), clock, notifications_enabled=False)
        both = _snap(_session(awaiting_account_choice=True, thinking_dropped=True))
        assert notifier.notify(_snap(_session()), both) == [] and mac.events == []


def test_no_path_or_branch_reaches_a_notice() -> None:
    """A notice is read on a lock screen and may go to Telegram: the folder's own name
    only, never its path, a parent folder named after a branch, the session id or pid."""
    both = _snap(_session(awaiting_account_choice=True, thinking_dropped=True))
    events = notify_mod.detect(_snap(_session()), both)
    assert sorted(_kinds(events)) == ["asking", "thinking-dropped"]
    for event in events:
        words = " ".join((event.title, event.subtitle, event.message, event.text))
        assert "orbit-7c" in words, words  # named, as the latched notice names a session
        for secret in (CANARY_CWD, CANARY_PARENT, "/work", SID, str(PID)):
            assert secret not in words, (secret, words)


# --- 4. the warmest session -------------------------------------------------------------------------


def test_the_context_is_the_latest_main_thread_replys_input_and_cache_tokens() -> None:
    """input + cache-read + cache-creation of the latest good main-thread reply; output
    tokens are not context, a subagent's context is not the session's."""
    usage = {
        "input_tokens": 1_200,
        "cache_read_input_tokens": 250_000,
        "cache_creation_input_tokens": 48_800,
        "output_tokens": 9_999,
    }
    assert fleet._fold_context(lines(good_reply(usage=usage)), None) == 300_000
    later = {"input_tokens": 10, "cache_read_input_tokens": 320_000, "cache_creation_input_tokens": 0}
    assert fleet._fold_context(lines(good_reply(usage=usage), good_reply(usage=later)), None) == 320_010
    # A subagent's bigger context, an error and a synthetic record change nothing.
    side = good_reply(side=True, usage={"input_tokens": 900_000})
    assert fleet._fold_context(lines(good_reply(usage=usage), side, limit_stop(), refusal()), None) == 300_000
    # A reply whose usage names no context (all zero) is no reading: it neither
    # replaces a known context nor becomes one.
    empty = good_reply(usage={"input_tokens": 0, "output_tokens": 7})
    assert fleet._fold_context(lines(good_reply(usage=usage), empty), None) == 300_000
    assert fleet._fold_context(lines(empty), None) is None
    # Nothing read is None, never 0.
    assert fleet._fold_context(lines(limit_stop()), None) is None
    assert fleet._fold_context([], None) is None


def test_the_context_reaches_the_row_from_the_reads_a_pass_already_makes() -> None:
    """First sighting, growth with no reply, a new reply: the latch keeps the last known
    context, so a quiet pass still knows how warm the session is."""
    usage = {"input_tokens": 2_000, "cache_read_input_tokens": 410_000, "cache_creation_input_tokens": 8_000}
    with harness() as h:
        h.write(good_reply(usage=usage))
        _got, _n, contexts = h.run()
        assert contexts == {PID: 420_000}, contexts
        h.write({"type": "user", "message": {"role": "user", "content": "carry on"}, "timestamp": T2})
        _got, _n, contexts = h.run()
        assert contexts == {PID: 420_000}, contexts
        _got, _n, contexts = h.run()  # unchanged file: no read, same answer
        assert contexts == {PID: 420_000}, contexts
        h.write(good_reply(usage={"input_tokens": 5, "cache_read_input_tokens": 90_000}))
        _got, _n, contexts = h.run()
        assert contexts == {PID: 90_005}, contexts
        # Without a latch, the bounded tail gives the same answer.
        _got, _n, contexts = h.run(latch=False)
        assert contexts == {PID: 90_005}, contexts
    with harness() as h:
        h.write(limit_stop())
        _got, _n, contexts = h.run()
        assert contexts == {}, contexts  # not read: absent, never 0
    row = fleet._row_from_record({"pid": PID, "sessionId": SID, "cwd": CWD}, slot=1, pinned=False, context_tokens=420_000)
    assert row.context_tokens == 420_000
    assert fleet._row_from_record({"pid": PID, "sessionId": SID, "cwd": CWD}, slot=1, pinned=False).context_tokens is None


def test_a_catch_up_over_subagent_records_keeps_the_last_known_context() -> None:
    """A context does not shrink without a compaction: when more than the 16 KiB catch-up
    bound arrives at once and holds only subagent records, the latch keeps the main
    thread's 400,000 tokens (the warm hold stays 180 s, not 90 s), and the next
    main-thread reply still replaces it."""
    usage = {"input_tokens": 0, "cache_read_input_tokens": 400_000, "cache_creation_input_tokens": 0}
    with harness() as h:
        h.write(good_reply(usage=usage))
        _got, _n, contexts = h.run()
        assert contexts == {PID: 400_000}, contexts
        offset = h.path.stat().st_size
        burst = good_reply(side=True, usage={"input_tokens": 3_000})
        burst["message"]["content"] = [{"type": "text", "text": "y" * 2_000}]
        h.write(*([burst] * 12))  # ~26 KiB of subagent records, past the 16 KiB bound
        assert h.path.stat().st_size - offset > 16 * 1024
        _got, _n, contexts = h.run()
        assert contexts == {PID: 400_000}, contexts
        assert accounts_mod.warm_hold_s(90.0, tuple(contexts.values())) == 180.0
        # A later main-thread reading replaces it, smaller or not.
        h.write(*([burst] * 12), good_reply(usage={"input_tokens": 7, "cache_read_input_tokens": 60_000}))
        _got, _n, contexts = h.run()
        assert contexts == {PID: 60_007}, contexts


def test_a_fleet_pass_puts_the_context_on_the_row() -> None:
    """End to end through :func:`fleet.collect`: the registry record, its transcript,
    the row the Thinking Guard reads. No real pid is probed: liveness is answered here."""
    usage = {"input_tokens": 1_000, "cache_read_input_tokens": 333_000, "cache_creation_input_tokens": 0}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sess = root / "sessions"
        sess.mkdir()
        h = Harness(root)
        h.write(good_reply(usage=usage))
        (sess / f"{PID}.json").write_text(
            json.dumps({"pid": PID, "sessionId": SID, "cwd": CWD, "kind": "interactive"}), encoding="utf-8"
        )
        quiet = 5252
        (sess / f"{quiet}.json").write_text(
            json.dumps({"pid": quiet, "sessionId": "no-transcript", "cwd": CWD, "kind": "interactive"}),
            encoding="utf-8",
        )
        prev_env = os.environ.get(fleet.SESSIONS_DIR_ENV)
        prev_alive, prev_match = fleet._pid_alive, fleet._pid_matches_proc_start
        os.environ[fleet.SESSIONS_DIR_ENV] = str(sess)
        fleet._pid_alive = lambda pid: int(pid) in (PID, quiet)  # type: ignore[assignment]
        fleet._pid_matches_proc_start = lambda pid, start: True  # type: ignore[assignment]
        try:
            snap = fleet.collect(backup_dir=None, active_slot=1, latch=fleet.LimitLatch())
        finally:
            fleet._pid_alive, fleet._pid_matches_proc_start = prev_alive, prev_match  # type: ignore[assignment]
            if prev_env is None:
                os.environ.pop(fleet.SESSIONS_DIR_ENV, None)
            else:
                os.environ[fleet.SESSIONS_DIR_ENV] = prev_env
    by_pid = {row.pid: row for row in snap.sessions}
    assert by_pid[PID].context_tokens == 334_000, by_pid
    assert by_pid[quiet].context_tokens is None  # no transcript read: unknown


def test_the_warm_hold_rule_with_its_numbers() -> None:
    """``base × min(2, max(1, warmest / 200,000))``: a cold switch makes a follower write
    its whole context again, so a warm one is worth a longer wait, within bounds."""
    hold = accounts_mod.warm_hold_s
    assert hold(90.0, ()) == 90.0
    assert hold(90.0, (None, None)) == 90.0  # unread changes nothing
    assert hold(90.0, (0, -5, True)) == 90.0  # zero, negative and a bool are not readings
    assert hold(90.0, (150_000,)) == 90.0  # never shorter
    assert hold(90.0, (200_000,)) == 90.0
    assert hold(90.0, (300_000,)) == 135.0
    assert hold(90.0, (100_000, None, 300_000)) == 135.0  # the warmest one counts
    assert hold(90.0, (400_000,)) == 180.0
    assert hold(90.0, (1_000_000,)) == 180.0  # at most double


def _arow(slot: int, alias: str, *, is_active: bool = False, **kw: Any) -> AccountRow:
    return AccountRow(  # type: ignore[arg-type]
        slot=slot, alias=alias, email=f"{alias}@example.com", is_active=is_active, vendor=VENDOR_CLAUDE, **kw
    )


@dataclasses.dataclass
class _Policy88:
    threshold: float = 85.0
    weekly_threshold: float | None = 88.0


def _guard_source(sessions: tuple[Any, ...]) -> Any:
    src = accounts_mod.SwapAccountSource.__new__(accounts_mod.SwapAccountSource)
    src._lock = threading.Lock()
    src._settings_obj = {"belkins_fable_guard": True, "belkins_thinking_guard": True}
    src._rows_cache = (
        _arow(2, "pat", is_active=True, five_hour_pct=0.0, seven_day_pct=53.0, scoped_windows=(("Fable", 89.0),)),
        _arow(7, "sam", five_hour_pct=0.0, seven_day_pct=24.0, scoped_windows=(("Fable", 45.0),)),
    )
    src._snapshot = None
    src._sentinels = {}
    src._handoff_armed = False
    src._guard_hold_started_at = 0.0
    src._manual_hold_until = 0.0
    src._alert = None
    src._log = accounts_mod.LOGGER
    src._fleet_sessions = sessions
    return src


def _held_after(src: Any, elapsed: float) -> bool:
    """Whether the guard still holds a busy turn that has been held for *elapsed* s."""
    pol = _Policy88()
    eng = SimpleNamespace(_policy=pol)
    with tempfile.TemporaryDirectory() as sess_tmp:
        prev_env = os.environ.get("CC_USAGE_WIDGET_SESSIONS_DIR")
        prev_read, prev_mono = fleet.read_registry, time.monotonic
        clock = [10_000.0]
        try:
            os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = sess_tmp
            fleet.read_registry = lambda _d: ([{"status": "busy"}], 0)  # type: ignore[assignment]
            time.monotonic = lambda: clock[0]  # type: ignore[assignment]
            src._guard_hold_started_at = clock[0] - elapsed
            src._thinking_guard_policy(eng, pol)
            return bool(src.has_armed_handoff())
        finally:
            time.monotonic = prev_mono  # type: ignore[assignment]
            fleet.read_registry = prev_read  # type: ignore[assignment]
            if prev_env is None:
                os.environ.pop("CC_USAGE_WIDGET_SESSIONS_DIR", None)
            else:
                os.environ["CC_USAGE_WIDGET_SESSIONS_DIR"] = prev_env


def test_the_thinking_guard_holds_longer_for_a_warm_follower_and_never_shorter() -> None:
    """The 90 s hold becomes 180 s for a follower at 400k tokens, 135 s at 300k; a cold
    or unread follower keeps 90 s; a pinned session or another tool's helper, which a
    switch of the default login does not move, changes nothing."""
    warm = fleet.SessionRow(pid=11, cwd=CWD, context_tokens=400_000)
    mid = fleet.SessionRow(pid=12, cwd=CWD, context_tokens=300_000)
    cold = fleet.SessionRow(pid=13, cwd=CWD, context_tokens=50_000)
    unread = fleet.SessionRow(pid=14, cwd=CWD)
    pinned = fleet.SessionRow(pid=15, cwd=CWD, pinned=True, slot=7, context_tokens=900_000)
    helper = fleet.SessionRow(pid=16, cwd=CWD, entrypoint="sdk-ts", context_tokens=900_000)
    assert _held_after(_guard_source(()), 85.0) is True  # control: the base hold
    assert _held_after(_guard_source(()), 95.0) is False
    assert _held_after(_guard_source((warm, cold)), 175.0) is True
    assert _held_after(_guard_source((warm, cold)), 185.0) is False  # at most double
    assert _held_after(_guard_source((mid,)), 130.0) is True
    assert _held_after(_guard_source((mid,)), 140.0) is False
    assert _held_after(_guard_source((cold,)), 85.0) is True  # never shorter
    assert _held_after(_guard_source((cold,)), 95.0) is False
    assert _held_after(_guard_source((unread,)), 95.0) is False  # unread changes nothing
    assert _held_after(_guard_source((pinned, helper)), 95.0) is False


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def test_the_crossings_count_leaves_a_subagents_records_out() -> None:
    """`bswap roi` and the panel count how often a session asked for an account or lost its
    thinking. A subagent's refusal or notice is not the session's (SPEC-CAPACITY 17.8): counted,
    it would say the person was asked when they were not."""
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp) / "projects" / "orbit"
        proj.mkdir(parents=True)
        ask = {"type": "assistant", "isApiErrorMessage": True, "apiError": "stored_login_refused"}
        drop = {"type": "system", "subtype": "informational",
                "content": "Claude can't use thinking from another organization"}
        lines = [dict(ask, isSidechain=True), dict(drop, isSidechain=True), dict(ask, isSidechain=False), drop]
        (proj / "s1.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        got = fleet.count_session_crossings(Path(tmp) / "projects")
        assert got["files_scanned"] == 1, got
        assert (got["account_choice_events"], got["thinking_dropped_events"]) == (1, 1), got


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
