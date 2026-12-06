# Session Ownership & Account-Rotation — Phase 0 Findings (`docs/OWNERSHIP.md`)

**Baseline commit:** `7a5db7b` (Mac Control Room + Worktrees + `SPEC-CAPACITY.md` §15)
**Delta audited from:** `1790d62` → `7a5db7b` (98 files changed, +73,212 / -4,733 lines)
**Privacy guarantee:** Zero PII. No emails, OAuth tokens, raw UUIDs, account aliases, host usernames, workspace paths, or transcript message contents appear anywhere in this document. All findings below are derived from read-only local inspection of tool versions, JSON key schemas, static notice strings, `claude-swap` package source, and the installed Claude Code binary.

---

## Executive Summary (Key Surprises vs. Pre-Phase-0 Assumptions)

1. **E8 — `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG` IS ALREADY SHIPPED in Claude Code `2.1.337`.** Both ownership-dialog gates (`tengu_serene_hammock` and `tengu_snuggly_meadow`) short-circuit to `false` when `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG` is truthy. It is no longer unshipped — Wave 2 can wire an explicit opt-in toggle cleanly (still keeping default-off so users keep Anthropic's cross-account guard unless they opt out).
2. **E3 — `stored_login_refused` is a machine-readable JSONL enum, NOT just prose.** Real transcript tails record `"This session belongs to another account, so nothing was sent..."` on `type: "assistant"` with `isApiErrorMessage: true`, `error: "invalid_request"`, **`apiError: "stored_login_refused"`**, `message.model: "<synthetic>"`. **Do NOT match bare `"nothing was sent"`** — that substring produced 69 false positives inside `type: "user"` prompts in the local corpus.
3. **E4 — Thinking-dropped notice has a completely different JSONL shape from E3.** `"Claude can't use thinking from another organization"` appears on `type: "system"`, `subtype: "informational"`, `level: "warning"`, `isMeta: false`, `isSidechain: false`, `content: <str>`.
4. **E2 — `session-owner` carries BOTH `accountUuid` and `organizationUuid`, AND `sequence.json` already stores `uuid` (`accountUuid`).** Today `cc_usage_widget/fleet.py` (`_org_of_line` & `account_identities`) only parses `organizationUuid`, which cannot distinguish two accounts inside the same organization. Wave 2 (`F4`) can upgrade attribution to check `accountUuid` first (falling back to `organizationUuid`).
5. **E7 — `~/.claude/settings.json` hooks DO fire inside `cswap run N` sessions AND under `claude -p`.** `claude-swap 1.4.0` symlinks `settings.json` into every `<backup>/sessions/<N>-<slug>/` profile directory by default (`SHARED_ITEMS`). `sessions/` is **not** symlinked (each profile owns its own `sessions/<pid>.json`), while `projects/` **is** symlinked to `~/.claude/projects`.

---

## Phase 0 Experiments (E1–E8)

### E1 — Installed Versions, Shim Status & Live Session Registry

| Component | Observed Value |
|---|---|
| Claude Code CLI (`claude --version`) | `2.1.337 (Claude Code)` (binary ~412 MB) |
| `claude-swap` / `cswap` (`cswap --version`) | `1.4.0` |
| `bswap shim status` | `NOT INSTALLED` (`not prepended to PATH`) |
| `sequence.json` account count & schema keys | 10 accounts; top keys: `accounts`, `activeAccountNumber`, `lastUpdated`, `sequence`; per-account keys: `added`, `alias` (optional), `disabled` (optional), `email`, `organizationName`, `organizationUuid`, `uuid` |
| Default registry (`~/.claude/sessions/*.json`) | 14 files (snapshot 1: `busy: 5, shell: 6, idle: 1, waiting: 1`; snapshot 2: `busy: 7, shell: 6, idle: 1`); `kind: "interactive"` (14/14); `entrypoint`: `"cli"` (13), `"sdk-cli"` (1) |
| Pinned registries (`~/.claude-swap-backup/sessions/*/sessions/*.json`) | 3 profile dirs; 5 session files total (all `status: "idle"`, `kind: "interactive"`, `entrypoint: "sdk-cli"`) |

**Session registry JSON key schema** (keys & types observed across both default and `cswap` profile registries):

```text
asksForConvertedSkills: bool      name: str                  procStart: str
cwd: str                          nameSince: int             sessionId: str
entrypoint: str ("cli"|"sdk-cli") nameSource: str            startedAt: int
formerNames: list (optional)      peerFeatures: list         status: str ("busy"|"idle"|"shell"|"waiting")
kind: str ("interactive")         peerProtocol: int          statusUpdatedAt: int
messagingSocketPath: str          pid: int                   updatedAt: int
waitingFor: str (optional)        pidDomain: str             version: str
```

> **Note for F1 / F4:** Notice `status: "shell"` (6 live entries) and `status: "waiting"` (with optional `waitingFor: str`) alongside `"busy"` and `"idle"`. Counting only `status == "busy"` misses `idle`, `shell`, and `waiting` interactive followers!

---

### E2 — `session-owner` & Account/Org Attribution in `~/.claude/projects/**/*.jsonl`

Bounded head (32 KiB) + tail (16 KiB) scan across all **5,760** local `.jsonl` transcripts:

- **`session-owner` rows found:** `2,985` rows across `1,596` files.
- **Exact JSON key shapes observed on disk:**
  1. Newer format (`1,605` rows):
     ```json
     {"type": "session-owner", "accountUuid": "<str>", "organizationUuid": "<str>", "sessionId": "<str>", "via": "login"}
     ```
  2. Earlier format (`1,380` rows):
     ```json
     {"type": "session-owner", "accountUuid": "<str>", "organizationUuid": "<str>", "sessionId": "<str>"}
     ```
- **Additional fields / sibling record types confirmed in Claude Code `2.1.337` binary:**
  - `session-owner` may also carry optional `restricted` (array/truthy) and `via` (`"login"` | `"console"`).
  - Sibling JSONL record types in `2.1.337`: `type: "hybrid-organization"` (`organizationUuid`, `sessionId`), `type: "isolation-latch"`, `type: "history-suppression"`, `type: "credential_org"`.
- **Account vs. Organization attribution:**
  - `accountUuid` identifies the individual user account (matches `sequence.json` → `accounts[slot].uuid`).
  - `organizationUuid` identifies the organization (matches `sequence.json` → `accounts[slot].organizationUuid`).
  - **Gap in current `fleet.py`:** `account_identities()` (L1383–1415) only extracts `(email, organizationUuid)` and `_org_of_line()` (L383–396) only extracts `organizationUuid`. Wave 2 (`F4`) should read `accountUuid` from `session-owner` and match against `sequence.json`'s `uuid` field first, falling back to `organizationUuid` when `accountUuid` is absent or unmatched.

---

### E3 & E4 — Ownership Refusal & Thinking-Dropped Notices in JSONL Tails + Registry Status

#### E3 — Ownership Mismatch / Stored-Login Refusal (`ASKING` / `stored_login_refused`)

- **Static strings confirmed in Claude Code `2.1.337` binary:**
  - JSONL refusal message (`session_owner`):
    `"This session belongs to another account, so nothing was sent. Send a message to choose which account to use."`
  - TUI hold banner (`sessionOwnerHold() === true`):
    `"This session belongs to another account. Send a message to see your options."`
  - Keychain-unreadable variant (`sign_in_unread` / `sessionOwnerHold() === "unsettled"`):
    `"Nothing was sent: can't read the Mac keychain. Run security unlock-keychain in another terminal, then send again."`
- **Empirical JSONL hits in 16 KiB tails across 5,760 files:** `9` hits (8 with `isSidechain: true`, 1 with `isSidechain: false`).
- **Exact JSONL structure (all 9 hits identical in schema):**
  ```json
  {
    "type": "assistant",
    "isApiErrorMessage": true,
    "isSidechain": false,
    "error": "invalid_request",
    "apiError": "stored_login_refused",
    "failedResponseHadNoToolCall": true,
    "message": {
      "type": "message",
      "role": "assistant",
      "model": "<synthetic>",
      "stop_reason": "stop_sequence",
      "content": [{"type": "text", "text": "<static notice string>"}]
    },
    "sessionId": "<str>",
    "timestamp": "<iso8601>"
  }
  ```
- **Critical detector rule for Wave 2 (`fleet.py` / `F4`):**
  - Match **structured JSON fields**: `rec.get("type") == "assistant"` AND `rec.get("isApiErrorMessage") is True` AND (`rec.get("apiError") == "stored_login_refused"` OR exact prefix `"this session belongs to another account"` in synthetic error text).
  - **NEVER** match bare `"nothing was sent"` across arbitrary lines — it matched **69 times** in `type: "user"` prompt records and **52 times** in tails where users/assistants merely discussed the message.
  - Check `isSidechain`: subagent/sidechain refusals (`isSidechain: true`, 8 of 9 hits) should not be conflated with main-thread refusal unless explicitly intended (or track whether the latest main-thread record after the refusal is a successful response, using the same stop/release latch pattern in `fleet.py` L799–931!).

#### E4 — Thinking Dropped Across Organizations (`THINKING`)

- **Static strings confirmed in Claude Code `2.1.337` binary:**
  - Primary notice (`gCr`): `"Claude can't use thinking from another organization"`
  - Companion hint (`$hc`): `"resume signed in to that organization to use it again"`
- **Empirical JSONL hits in 16 KiB tails across 5,760 files:** `1` hit.
- **Exact JSONL structure:**
  ```json
  {
    "type": "system",
    "subtype": "informational",
    "level": "warning",
    "isMeta": false,
    "isSidechain": false,
    "content": "<static notice string>",
    "sessionId": "<str>",
    "timestamp": "<iso8601>"
  }
  ```
- **Detector rule for Wave 2 (`fleet.py` / `F4`):**
  - Match `rec.get("type") == "system"` AND `rec.get("subtype") == "informational"` AND `rec.get("level") == "warning"` AND `"can't use thinking from another organization"` (normalized apostrophe) in `rec.get("content", "")`.
  - Release rule: clear when a subsequent non-error assistant turn completes cleanly on the matching org (or when the session exits).

#### Registry `status` & `waitingFor` Behavior

- Confirmed in `2.1.337` binary:
  - Registry writer emits `status` (`"busy"`, `"idle"`, `"shell"`, `"waiting"`) and optional `waitingFor: string` (when `status === "waiting"`, `working: false`).
  - `waitingFor` is populated dynamically from active prompt/dialog state (`kind: "awaiting_user", awaiting: waitingFor`). It is **not** guaranteed to carry a single static literal for the ownership dialog across all builds, so Wave 2 should treat `waitingFor` as a supplementary hint and rely on the structured `apiError: "stored_login_refused"` JSONL record + `owner_slot != slot` mismatch as the primary ownership-hold detector.

---

### E5 — Parent / Copy Linkage Fields After "Copy to ... and continue"

- **Interactive ownership dialog choices confirmed in Claude Code `2.1.337`:**
  1. `label: "Change login"`, `value: "login"`
  2. `label: "Copy to <account> and continue"`, `value: "copy"`
  3. `label: "Continue, and don't ask again for <org> → <account>"`, `value: "remember"`
- **Empirical copy/fork linkage fields found in local `~/.claude/projects/**/*.jsonl`:**
  - `forkedFrom`: `{"messageUuid": "<str>", "sessionId": "<str>"}` — observed on `type: "system"` (`5` rows) and `type: "attachment"` (`1` row). Confirmed in `2.1.337` binary helper `e.forkedFrom.sessionId`.
  - `parentSessionId`: `<str>` — observed on `type: "fork-context-ref"` (`2` rows).
- **Binary env marker:** `CLAUDE_CODE_SESSION_BEGAN_AS_COPY=1` is used internally when spawning/resuming a copied session so print mode does not replay the prior session's last turn or deferred tool call.
- **Implication for Wave 2 (`F4` / `F7`):** When a user chooses `"Copy to ... and continue"`, the new session gets a new `sessionId` and a new `session-owner` row for the destination account, linked back via `forkedFrom.sessionId` (or `fork-context-ref.parentSessionId`).

---

### E6 — `claude-swap 1.4.0` Keychain Cache Latency & `cswap run` Profile Architecture

Audited directly from installed `claude_swap` (`1.4.0`) package (`session.py`, `macos_keychain.py`, `switcher.py`):

1. **macOS Keychain cache latency (~30s):**
   - `claude_swap/switcher.py` (L9574–9588): explicitly documents that after switching the default login on macOS Keychain backend, an already-running default-profile Claude Code session clears its cached OAuth token on a `401` or when the **macOS Keychain cache TTL (~30 seconds)** expires (`"session can take up to ~30 seconds to pick up the new account"`).
   - `claude_swap/macos_keychain.py` uses the macOS `/usr/bin/security` binary directly (same stable creator/reader binary avoids Keychain ACL prompts; healthy calls complete in `< 100 ms`; wrapped with `KeychainTimeout` / `KeychainError`).
2. **`cswap run NUM` profile isolation (`claude_swap/session.py`):**
   - Sets `CLAUDE_CONFIG_DIR` to `~/.claude-swap-backup/sessions/<num>-<email-slug>/`.
   - Claude Code hashes the raw, NFC-normalized `CLAUDE_CONFIG_DIR` string into a dedicated macOS Keychain service name, giving each pinned slot its own isolated Keychain item independent of the default `~/.claude` login.
   - **Shared vs. isolated entries (`session.py` L116–138):**
     - `SHARED_ITEMS` (symlinked to `~/.claude/*` unless `--no-share`): `settings.json`, `keybindings.json`, `CLAUDE.md`, `skills`, `commands`, `agents`, `rules`.
     - `HISTORY_ITEMS` (symlinked to `~/.claude/*` unless `--no-share-history`): `projects`, `history.jsonl`.
     - **Isolated per profile (real files/dirs, NOT symlinked):** `.claude.json` (only top-level `mcpServers` is mirrored via `_sync_mcp_servers`), `sessions/` (holds `<pid>.json` for live pinned sessions), `ide/`, `state/`, `cache/`, `plugins/`, `telemetry/`.
   - **Important edge case:** If `cswap run N` targets the *currently active default slot*, `cswap run` falls back to the unisolated default `~/.claude` profile (which is why `bswap_cli.py` L6358–6412 tries to isolate launches — and why F1 must never move the default login when ANY live default-profile follower exists).

---

### E7 — Hook Firing Inside `cswap run N` Profiles & Under `claude -p`

1. **Inside `cswap run N` sessions (`CLAUDE_CONFIG_DIR` in `~/.claude-swap-backup/sessions/<N>-<slug>/`):**
   - **Verified on disk across all 3 existing session profile directories:**
     `settings.json` is a **symlink → `~/.claude/settings.json`**.
   - **Consequence:** Any hook registered in `~/.claude/settings.json` (`SessionStart`, `UserPromptSubmit`, `Stop`, `StopFailure`, `Notification`, etc.) **IS inherited and DOES fire inside `cswap run N` sessions** (unless the user explicitly launches `cswap run --no-share`, which removes `SHARED_ITEMS` links).
   - **Caveat for hook authors (`F8`):** Because the same `~/.claude/settings.json` hook script runs in BOTH default-profile sessions and `cswap run` pinned sessions, any Belkins hook script **MUST** inspect `CLAUDE_CONFIG_DIR` to distinguish a pinned profile (`~/.claude-swap-backup/sessions/...`) from a default-profile follower (unset or `~/.claude`).
2. **Under `claude -p` (`--print` / non-interactive mode):**
   - Confirmed via `claude --help` (`2.1.337`): `claude -p` loads user settings and **DOES run hooks** from `~/.claude/settings.json` by default (`--include-hook-events` emits their lifecycle events in `stream-json` mode).
   - Hooks are skipped **only** when `--bare` (or `disableAllHooks` / restricted `--setting-sources`) is explicitly passed.
   - **Caveat for `F8` hooks:** Hook scripts must be fast, non-blocking, fail-open (exit `0`), and never print noisy stdout/stderr that could pollute `claude -p` scripted pipelines (or detect non-interactive/print invocations and stay silent).

---

### E8 — `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG` Status in Claude Code `2.1.337`

- **Status: SHIPPED** in installed Claude Code `2.1.337` (`6` occurrences in binary).
- **Verified gating logic in `2.1.337`:**
  ```js
  function oms() {
    if (env.CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG || isSubprocessMode() || isDisabled()) return false;
    return featureFlag("tengu_serene_hammock", false);
  }
  function $Ai() {
    if (env.CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG || isSubprocessMode() || isDisabled()) return false;
    return featureFlag("tengu_snuggly_meadow", false);
  }
  ```
- Also present in Claude Code's internal env-passthrough/allowlist set (`wRi`) alongside `CLAUDE_CODE_STOP_ON_UNUSABLE_PROFILE` and `CLAUDE_CODE_KEEP_LAUNCH_SIGN_IN`.
- **Behavioral effect & safety guidance for Wave 2 (`F8` / `F9`):**
  - Setting `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` suppresses the interactive ownership mismatch dialog (`tengu_serene_hammock` / `tengu_snuggly_meadow`).
  - **It does NOT solve cross-organization thinking invalidation (E4)** — switching organizations mid-session still drops extended thinking blocks on Anthropic's API.
  - Therefore: keep `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG` strictly **opt-in** (default OFF), document the cross-org thinking caveat clearly, and never force-set it globally without user consent.

---

## Repo Delta Audit (`1790d62` → `7a5db7b`) & Wave 2 Anchors (`F4–F9`)

Between `1790d62` and `HEAD` (`7a5db7b`), the repo gained Mac Control Room (`control.py`, `procs.py`, `capacity.py`, `capacity_stop.py`), Worktrees (`worktrees.py`, `worktrees_job.py`, `worktrees_trash.py`), Antigravity (`antigravity.py`), Fleet Reset Radar (`resets.py`), Limit Latch (`fleet.py`), Scoped Fallback Autoswitch (`accounts.py`), and `SPEC-CAPACITY.md` §15.

> **Important naming note:** Section 15 lives in **`SPEC-CAPACITY.md`** (lines 1390–1533), NOT `SPEC.md` (which ends at §6, line 394).

### Exact Anchors for Wave 2 Workers (`F4–F9`)

> **Done; kept as the worker brief it was.** The line numbers below are of `7a5db7b`. Wave 2 shipped the `SessionRow` fields as `owner_account_slot`, `awaiting_account_choice` (the E3 ownership ask) and `thinking_dropped` (E4) in `cc_usage_widget/fleet.py`; no `waiting_for`, `ownership_asking` or `owner_account_uuid` field was added. `SPEC-CAPACITY.md` §13.1 records that `waitingFor` read `input needed` in 14 of 14 waiting samples.

#### 1. `cc_usage_widget/fleet.py` (1,696 lines) — Primary target for **F4**
- **`SessionRow` (L73–131):** Already has `pid`, `cwd`, `name`, `status`, `started_at`, `slot`, `pinned`, `mapped_slot`, `mapped_email`, `owner_slot` (L101), `org_shifted`, `latched_credits` (L109), `hit_rate_limit` (L112), `limit_since` (L128–131), `session_id`, `status_since`, `entrypoint`, `proc_start`.
  - Add new fields with defaults (e.g., `waiting_for: str = ""`, `ownership_asking: bool = False`, `thinking_dropped: bool = False`, `owner_account_uuid: str = ""` — note: never expose raw UUID in UI/logs/JSONL exports; resolve straight to `owner_slot`!).
  - **CRITICAL invariant (L1668–1681):** `collect()` updates rows via `dataclasses.replace(row, ...)` — never rebuild `SessionRow` field-by-field or `status_since`/`entrypoint`/`proc_start` get dropped!
- **`_OWNER_NEEDLES` & `_org_of_line` (L378–396) + `detect_workspace_owner_slot` (L435–540):**
  - `_OWNER_NEEDLES = (b'"credential_org"', b'"session-owner"', b'"organizationUuid"')`.
  - Upgrade to also extract `accountUuid` from `session-owner` lines and match against `sequence.json` `uuid` before falling back to `organizationUuid`.
- **`read_registry` (L543–587):** Validates live PIDs (`_pid_alive` + `_pid_matches_proc_start`) and filters `kind == "interactive"`. Preserves full dict (`waitingFor` is already passed through in `record`!).
- **Interruption / notice scanner (`_LATCH_CREDIT_SIGNATURES` L594–600, `_RATE_LIMIT_SIGNATURES` L602–606, `_match_interruption_signatures` L724–739, `_classify_record` L799–876, `LimitLatch` L1019–1079, `detect_session_interruptions` L1182–1283):**
  - Already reads bounded 16 KiB tails (`_INTERRUPTION_TAIL_BYTES = 16 * 1024`) with incremental `LimitLatch` catchup and stop/release folding.
  - Extend `_classify_record` / `_fold_records` to detect:
    - **E3 (`ownership_asking`):** `type == "assistant"` + `isApiErrorMessage is True` + (`apiError == "stored_login_refused"` or `"this session belongs to another account"` in synthetic message text).
    - **E4 (`thinking_dropped`):** `type == "system"` + `subtype == "informational"` + `level == "warning"` + `"can't use thinking from another organization"` in `content`.
- **`account_identities` (L1383–1415):** Reads `<backup_dir>/sequence.json`. Can add a companion helper (e.g. `account_uuids(backup_dir) -> dict[int, str]`) without breaking the existing `dict[int, tuple[str, str]]` return type of `account_identities()`!
- **`collect()` (L1547–1696):** Scans default `~/.claude/sessions` + all pinned `<backup>/sessions/*/sessions`, populates `FleetSnapshot(sessions, mappings, notes, pinned_scanned)`.

#### 2. `cc_usage_widget/accounts.py` (5,965 lines) — Primary target for **F5** (ownership-aware autoswitch / follower guard)
- **Quota & Fable helpers:** `fleet_exhausted_scoped_models` (L554–654), `harvest_best_slot` (L657–768), `row_has_fable_quota` (L429–435), `row_lacks_fable_quota` (L438–462).
- **Autoswitch entry point:** `AccountsSource.evaluate_autoswitch()` (L4501–4726) with `_resolve_scoped_fallback()` (L4727–4947) and `_thinking_guard_policy()` (called at L4614).
- **Switching methods:** `switch_to()` (L3696–3763), `switch_best()` (L3839–3917), `_switch_best_harvest()` (L3918–4069).
- **EWMA Fable burn ETA:** `fable_burn_rate_pct_per_min()` (L5198–5216), `fable_burn_eta_minutes()` (L5217–5250), `fable_guard_status()` (L5251+).
- **Manual hold & CLI switch marker:** `record_cli_switch_marker()` (L319–341), `_consume_cli_switch_marker()` (L2655+).

#### 3. `cc_usage_widget/contracts.py` (3,760+ lines) — Settings & Snapshot Contracts
- **`SETTINGS_DEFAULTS` (L2925–3015)** and **`normalize_settings()` (L3284–3335):** Add new ownership/rotation settings here with strict clamping/boolean coercion (note: Phase 1 worker is adding `pinned_admission_max_pct` and `pinned_admission_min_eta_min`).
- **`AccountRow` (L2275+):** Immutable dataclass for quota rows; `merge_quota_rows()` (L2884).

#### 4. `cc_usage_widget/notify.py` (2,750 lines) — Primary target for **F6** (ownership & thinking-dropped alerts)
- **Existing fleet session condition pattern:** `_latched_session_conditions()` (L1239–1277) — uses `SCOPE_FLEET`, `SEVERITY_WARN`, ledger key `f"latched:{pid}:{sid}"`, `_session_dir_name(cwd)` (basename only — zero full paths!).
- **Condition aggregation & rearming:** `rearms()` (L1570–1580), `detect()` (L1583–1630), `retained_keys()` (L1633–1684), `observed_scopes()` (L1687–1720).
- **Privacy rule:** Never put emails, full paths, or transcript text into `Event.title`, `Event.subtitle`, `Event.message`, or ledger keys. Use `_session_dir_name(cwd)` and slot numbers/safe aliases only.

#### 5. `cc_usage_widget/bswap_cli.py` (11,740 lines) — Primary target for **F7 / F8 / F9**
- **`_resume_command()` (L3895–3902):** Currently emits `cd <cwd> && claude --resume <sid>` (being upgraded in Phase 1 F2 to emit `bswap claude <owner_slot> -- --resume <sid>` when owner is known).
- **`_slot_is_healthy_for_session()` (L4092–4129):** Health gate for session launch.
- **`_cmd_doctor()` (L5001–5762):** System diagnostics; good home for shim, hooks, `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG`, and ownership drift checks (`_collect_doctor_v12_diagnostics` L4534–4708, `_print_capacity_doctor_section` L10988–11027).
- **`_cmd_claude_session()` (L6181–6417):** Launches isolated Claude sessions (being updated by Phase 1 F1/F2/F3 — coordinate before merging!).
- **`_cmd_shim()` (L6423–6544):** Installs/removes `claude` & `codex` shims in `SHIMS_DIR` (`<WIDGET_DIR>/shims`). Notice L6481–6488 already guards against recursion (`BSWAP_SHIM_ACTIVE=1` or `CLAUDE_CONFIG_DIR` set) and passes through subcommands (`auth|login|logout|mcp|update|--version|-v|--help|-h|doctor`).
- **`_cmd_status()` (L11112–11221)** and **`_dispatch_command()` (L11601–11718):** CLI command dispatch table for adding `bswap handoff`, `bswap hooks`, `bswap restore`, etc.

#### 6. `SPEC-CAPACITY.md` §15 (L1390–1533)
- Covers the current widget wave already decided on `7a5db7b`:
  - §15.2–15.5: Worktree tiers (`safe`, `yours`, `local`, `work`), widened regenerable list, tiered Trash moves, background size walker.
  - §15.6: Ending an idle session (`cc_usage_widget/session_end.py`, 900 s idle guard, SIGTERM once).
  - §15.7: Memory wall (`WALL_NEAR = 0.80`, `WALL_AT = 0.90`), `system_big`, `ControlRoom.savers`.
- Any Wave 2 ownership features touching `SessionRow`, `ControlRoom`, or `bswap_cli.py` must preserve all §15 contracts (no main-thread I/O, `replace()` on `SessionRow`, zero raw paths/PII in persisted caches or notifications).

---

## As Built Since Phase 0: Waves 5 and 6 (`SPEC-CAPACITY.md` §17.8, §17.10, §18.4, §18.7)

The findings above are kept as they were found. These are the ownership rules the code follows after waves 5 and 6; where §17.8 or §18.4 and their as-built records (§17.10, §18.7) differ, the as-built record is what the code does.

- **Sidechain records (E3, E4).** A transcript record with `isSidechain: true` (a subagent's) neither sets nor clears `awaiting_account_choice`, `thinking_dropped` or the limit and credits latches of the main session. The rule covers every reader: the flags, the latches, the owner lookup behind `bswap fix-thinking`, and the crossings count. No separate flag is kept. On the build Mac no main transcript among the newest 40 held a sidechain record (4,753 such records sat in the subagents' own files), so the rule guards older layouts. On a catch-up read past 16 KiB of unread growth (256 KiB while a stop is held) the flags are reset and read again from the tail, as before.
- **The compaction mark and the default profile (E7).** `CLAUDE_CONFIG_DIR` unset, empty, `~/.claude` or `~/.claude/` all mean the default profile, in the PreCompact hook line and in the mark reader alike. A compaction mark never holds a path: `config_dir` is empty for the default profile and the word `pinned` otherwise, with the profile's slot number in `slot`. Marks an earlier build wrote are scrubbed as they are read. `bswap hooks status` knows the earlier hook text as installed and older and says how to replace it; `bswap hooks on` replaces it, `bswap hooks off` removes either spelling, and the byte-identical round trip holds.
- **Two notices (E3, E4).** Each has its own setting, on by default under the notifications switch (`notify_session_asking`, `notify_thinking_dropped`): a live session asks which account to use (one notice per ask), and a live session lost its thinking (one per drop). They name the session by its folder's name, as the stopped-session notice does, and carry no path. Their ledger keys are `asking:<pid>:<session>` and `thinking-dropped:<pid>:<session>`, through the ledger's 60 s throttle.
- **The warm hold (Thinking Guard).** `SessionRow.context_tokens` (the latest main-thread assistant usage's input, cache-read and cache-creation tokens) lets the Thinking Guard hold longer for a follower with a large context, since a switch makes it read all of that again: `accounts.warm_hold_s` grows the hold from 200,000 tokens of context to at most twice its length, not under a fast Fable burn. It never shortens a hold, an unread context changes nothing, and a catch-up read that finds no usage record keeps the last known context.
- **Copy linkage (E5).** The field Claude Code writes for a copied session is `forkedFrom`, on the records the copy carries over. The panel reads it from a transcript's first 32 KiB, once per file, and shows the parent's name as `Copied from`; a transcript whose first such record lies past that bound shows no parent (one of five copied transcripts on the build Mac). A parent's name that is a path reads `another session` (§19.6).
- **`bswap handoff`'s note.** It takes the session's own note from the git folder, then the session's own note from the home handoff folder, then the newest note in the git folder whose name carries no session id. A note named for another session is never taken, and a note with no id is called out before the question when more than one live session shares the checkout. A relative `--note` is made absolute once, so the preview and the successor read the same file. An ambiguous prefix or name is refused with the candidates. A matched session whose folder is gone is refused and nothing is started; the successor never starts in the caller's folder instead.
- **No launch record (E6).** §18.4 planned a 0600 record of each pinned launch (`{pid, slot, start}`) so a pinned session's slot would be known before its registry record exists. It is not kept: nothing read it, and two launches at once lost one. A session is a row once its registry record exists, and that record names its profile.
- **Tested range.** The tested range of claude-swap now ends at 1.5: wave 6 took it to 1.4, and on 6 December 2026 the whole suite, the contract test of every `claude_swap` import included, passed against 1.5.0.
