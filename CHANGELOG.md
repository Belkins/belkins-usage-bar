# Changelog

## 2026-12-07 — Belkins Usage Panel v1.7.0: One-Command `bswap setup`, a Capped Hold on Blind Switches & Codex Rotation Rules

- **This release:** it publishes work of 7 December that had not been on GitHub: a one-command `bswap setup` that shows its plan before it asks, a hold that keeps the default Claude login in place for at most two hours while the usage API answers `429` and live sessions would be moved, and rules for the optional Codex auto-rotation. An independent review read that work before the release; what it found that had to change first is fixed here (last bullet), and the bullets below say what the final code does. Teammates get it at their next `bswap update`; the update does not change Codex auto-switch, which stays off unless it was turned on.
- **One-command guided onboarding (`bswap setup`, `hooks.py`, `bswap_cli.py`):** added `bswap setup` (registered in CLI dispatch, `--help`, shell completions, and the TUI `PANEL & TOOLS` menu) with `--apply`/`--yes`, `--dry-run`, `--json` (no ANSI codes; addresses and home paths scrubbed from step details; a dry run unless `--apply` is given; exit `1` when a step fails; a failed runtime upgrade is recorded as skipped and does not count), `--strategy <weekly-first|consume-first|best|priority-consume-first>`, `--with-memory-gate`/`--no-memory-gate` (the latter only skips the install; a gate already installed stays), `--with-codex-auto`/`--no-codex-auto`, opt-in `--with-dialog-off`/`--no-dialog-off` (enforced against Claude Code `>= 2.1.337` with history-sharing & cross-org thinking caveat), and `--skip-runtime-update`. In a terminal, a plain `bswap setup` prints the planned changes and then asks `Apply N recommended setup change(s) now? [Y/n]`, then, each with `[y/N]`, whether to turn on Codex auto-switch and whether to upgrade the account runtime. It idempotently configures CLI shims, compaction hooks, the `PreToolUse` (`Agent|Task|Workflow`) memory gate hook, the `/handoff` skill (preserving custom user files via SHA-256), the `weekly-first` strategy (replacing the strategy that was set, unless `--strategy` names another) + `belkins_fable_guard`, removes `cachedExtraUsageDisabledReason` from `~/.claude.json` whenever the key is present (a symlinked file is left alone), upgrades a claude-swap older than `1.5.0` with `uv tool upgrade claude-swap` (or pipx) on `--apply` unless `--skip-runtime-update`, or after a yes in a terminal, changes `codex_autoswitch_enabled` only on `--with-codex-auto`/`--no-codex-auto` or a yes, gives read-only Codex memory-gate trust guidance, slot/alias-only re-login reminders, a live panel wake on every applying run (`accounts`, `codex`, `settings`), and a Before → After readiness summary. Every run, the dry run included, runs `claude --version` and reads the accounts through claude-swap.
- **Memory gate & readiness helpers (`hooks.py`, `bswap hooks`, `bswap doctor`):** added zero-subprocess `memory_gate_status` (fail-soft: an error reads as not installed), `install_memory_gate` and `uninstall_memory_gate` (same symlink-following, bounded-lock, 3-read CAS, `0o600` backup-first protocol as `install_hooks`; on an unparseable file, a held lock, a link to a missing file or a file that keeps changing they refuse with an error and write nothing to `settings.json`; they keep user & compaction hooks, except that any `PreToolUse` entry whose command names `agent_memory_gate.py` is treated as Belkins' own gate; uninstall restores the original bytes when nothing else in `settings.json` changed since install), strictly read-only `codex_gate_status` (inspects `~/.codex/hooks.json` and `~/.codex/config.toml` `[hooks.state]` without ever writing trust hashes per SPEC-CAPACITY 20), and zero-PII `setup_readiness`, which scores six recommended protections and reports Codex auto-switch apart, under `optional`. Extended `bswap hooks [on|off|status]` with `--with-memory-gate` (`bswap hooks off --with-memory-gate` removes the gate and the compaction hooks together) and memory-gate status output; added `setup_readiness` to `bswap doctor --json` and a concise `Run 'bswap setup' to enable N recommended protections` hint to `bswap doctor`. The hook code keeps `settings.json.belkins.bak`, `settings.json.belkins-gate.bak` and a lock file `.settings.json.belkins.lock` beside `~/.claude/settings.json`.
- **`active-stale` follower protection & coalesced notices (`accounts.py`, `app.py`, `notify.py`):** while `/api/oauth/usage` keeps answering HTTP `429` for the active account (its reading more than 300 s old, no trusted reading at or over its switch line) and live followers that `account_dialog_off` does not protect exist, the engine's `active-stale` failover is held and the default login stays where it is (`active_stale_hold_under_followers`, default `True`), for at most two hours from when the reading went blind. A real local rate-limit hit in a live session wakes the switch past the hold at once, and again whenever 300 s have passed since the last wake while that session stays limited and the hold applies; a stop written before the panel saw the active account become active does not count against it (on the account found active at the panel's start it wakes the switch once and is not repeated). Coalesces simultaneous asking or thinking-drop events (`>= 2` sessions) into one notification per kind (asking, thinking dropped) while preserving single-session behavior.
- **Codex multi-account auto-rotation parity (`codex_accounts.py`, UI/Dashboard):** when `codex_autoswitch_enabled` is on (off by default), rotation starts at `codex_autoswitch_threshold_pct` (new, default `85`, `50` to `100`) and at once at the hard limit (`>= 99 %`, a critical seat or a login that needs signing in again); perishable soonest-reset and banked reset-credit selection, disabled/401/re-login skip, a candidate below the threshold with 10 % hysteresis and a live default-`CODEX_HOME` session guard (all three skipped at the hard limit), and a 120 s cooldown that always applies, paired with a `CdxAuto` toggle in the panel and a `Codex Auto (optional)` badge on the dashboard.
- **Fixed after review (`accounts.py`, `app.py`, `codex_accounts.py`, `bswap_cli.py`, `hooks.py`, `dashboard.py`, `themes/belkins.py`, tests):** (1) The hold had no time limit, and a session that stayed limited woke the switch only once (`accounts.py`, `app.py`): it now ends two hours after the reading went blind (`_ACTIVE_STALE_HOLD_MAX_S = 7200`, logged once as `active-stale hold on … ended after N min (cap); normal failover resumes`), and the worker wakes the switch again whenever 300 s (`_LIMIT_HIT_REWAKE_S`) have passed since the last wake while a session that stopped at a limit on that account stays limited and the hold applies. A stop is placed by its own time: one written before the panel saw the active account become active does not count against it, whoever moved the login (the job, the engine's own tick, a manual switch; another tool's switch counts from the panel's next pass); on the account found active at the panel's start it wakes the switch once and is not repeated. The two hours start afresh when the engine is stopped or rebuilt (auto-switch turned off and on, a settings change); an alias holding an `@` is logged as `#<slot>`. (2) `bswap setup` asked `[Y/n]` before it showed anything, and Enter applied everything (`bswap_cli.py`): it now prints the plan first, asks the recommended changes on their own, and asks Codex auto-switch and the runtime upgrade apart, where Enter means no; the closing line `Run … to apply N planned change(s)` names a command that carries this run's own `--strategy`, `--no-memory-gate`, `--skip-runtime-update`, Codex and dialog flags, so it applies the rows it counts and undoes none of this run's choices (a step that failed in the same run is tried again by it). (3) `bswap setup --apply`, the menu's `Apply recommended setup` and Enter turned on Codex auto-switch, and readiness was counted four ways (`hooks.py`, `bswap_cli.py`, `app.py`, `themes/belkins.py`, `dashboard.py`): Codex auto-switch is now optional and changes only on a flag or a yes, the recommended set is six, and `bswap doctor`, `bswap setup`, the menu, the panel's Settings and the dashboard show the one score of `setup_readiness`, whose shim item wants both the `claude` and the `codex` shim. (4) The live Codex session guard compared a session's raw account alias with the active seat's trimmed one, so an alias with an `@`, a `/` or more than 48 characters let a rotation replace `~/.codex/auth.json` under a running session (`codex_accounts.py`): it now matches either form, through one trimming helper shared with `_safe_codex_alias`. (5) Tests that returned when claude-swap was missing printed `pass` (`tests/test_track1_seamless_rotation.py`, `tests/test_track2_setup_cli.py`): they now report a counted skip; a new `tests/test_v170_hold_and_rotation.py` and new cases in `tests/test_track2_setup_cli.py` and `tests/test_track3_ui_calm.py` catch the review's planted bugs and new ones for these fixes, including a run of the installed memory-gate command that proves the gate script ran.

## 2026-12-07 — Belkins Usage Panel v1.6.3: Telegram Commands Off by Default, and README Corrections

- **This release:** one default changes, and the README is corrected in the places listed below, where it said something else than the code does. The differences were found while every feature of v1.6.2 was listed against the code.
- **Telegram commands are off by default (`contracts.py`, `tests/test_belkins_upgrades.py`):** `telegram_commands_enabled` now defaults to off, which is what the README and its privacy section said. From v1.1.0 to v1.6.2 the code had it on, so the bot took `/status`, `/best`, `/switch` and `/codex` from your own chat as soon as Telegram was set up and its notifications were on. A new install now takes no command until that switch is on, and a new test fails if a default install with Telegram on makes a `getUpdates` request. **An install that already saved the setting is not changed by this release:** the panel writes every setting into `settings.json` on its first run and at each change, so an install that first ran, or changed a setting, under v1.1.0 to v1.6.2 has the old default saved as on, and a saved value is kept. (A `settings.json` from v1.0.x that was never changed since holds no value for it, and now reads off.) If Telegram is set up on your Mac and you do not use the commands, switch `Telegram commands (/status, /best)` off under Settings ▸ Notifications (in the Belkins layout, switch on `Tail` under Settings ▸ Engine & Updates first), or set `"telegram_commands_enabled": false` in `settings.json`.
- **README corrected to say what the code does (`README.md`):** the use-it-or-lose-it reminder is on by default and fires from 35% unused (the README said off, and 40%); the slim hero is the default, `34pt` high (the README said `38pt`), and its switch is under Engine & Updates; the header icons are Game, Sprite, Bolt (the default), Crown, Bars and none; the theme picker has six choices, with Glance; the Belkins layout draws five tabs, with Mac (a second sentence still counted seven without it); the account runtime is tested through claude-swap 1.5.0; and the Belkins Settings tab has no switch for Telegram commands: it is under Settings ▸ Notifications, which the other layouts have and the Belkins layout adds with `Tail` on. Until Telegram is set up, Settings shows a line saying to run `notify setup` in place of the two Telegram switches (the README said a greyed-out switch).
- **The sentence about ten sessions (on main since 7 December, first released here):** README (the Idle CPU row) and SPEC-CAPACITY 20 said the panel's log named ten sessions at every turn of its answer "that day", 6 December. That held when it was written and checked that afternoon; the day went on, and of its 95 turns one, at 21:42:31 UTC, names eleven sessions. v1.6.2 was published the night after with the sentence unchanged. Both now bound it by the last CPU reading (16:11:56 UTC), where the later of the two CPU figures ends: up to then every turn of that day names ten. The figures themselves are unchanged.

## 2026-12-07 — Belkins Usage Panel v1.6.2: the Record After a Second Check, and the 24-Hour Audit

- **This release:** no new behaviour. Three readers who had not written it went through v1.6.1: every statement its docs added, the code and tests of its fix, and the owner's list row by row; a fourth went through the corrections. One sentence the panel says is reworded, the worktree hold's tests are tightened, the record is corrected, and the 24-hour audit of the start-another answer is in (SPEC-CAPACITY 20).

- **The sentence at the move (`worktrees_trash.py`):** the move and `bswap worktrees why` say `made in a live session of this repository, or of a folder that holds the repository or this folder`. v1.6.1 said `or of a folder above it`, which did not say above what.
- **Tests (`tests/test_worktrees_lease.py`):** the walk's short list is tested with one and with two other processes in it and not only empty; a session folder typed in another case, an accented name in another case, and two marks whose order composition changes, are each one folder. 24 planted bugs, each caught by its own test.
- **The record corrected (SPEC-CAPACITY 17.11, 19.9, 20; README):** the worktree hold is counted with the parts, since no marker or journal of a session is read and a session in an unrelated folder is still not seen; with the audit in, the owner's list reads 42 done, 5 done except one part, 5 closed by a decision and none open. The census read 151 worktrees in 16 of 84 repositories. The audit's 28-second stretch is two readings of the load recorder, not the panel's interval. The rebuild test fails when both of two windows of 200 rebuilds leave more than 64 KB, not one. The CPU figure names its readings: 4.0% of one core over 46 minutes of v1.6.0 (v1.6.1 printed the 3.8% of the first 25) and 2.3% from its start over three and a half hours of v1.6.1.
- **The 24-hour audit of the start-another answer (SPEC-CAPACITY 20):** over the 24 hours from 01:10 UTC on 6 December a job joined the panel's log of the answer's turns with the Mac's load recorder. It read 2,880 samples of the recorder, with no gap of more than two minutes. The answer was `yes` at the kernel's normal level in 1,980 samples and `yes` while the kernel signalled a warning or worse in 5 samples of 4 stretches, the longest 28 seconds from its first reading to its last. Measured from the reading or turn before a stretch to the reading or turn after it, none can have lasted more than about 74 seconds, so none reached two minutes. The answer turned 97 times in the 24 hours, 5 of them the unknown of a restart of the panel, and stood at `yes` for 68.9%, `tight` for 18.3%, `no` for 12.8% of the time. The recorder read the kernel's critical level in none of its samples, so the audit says nothing about it. Five builds of the panel ran in those 24 hours, and none changed the rule that gives the answer. A reader who had not seen the job derived the same counts, stretches, turns and shares from the two records.

## 2026-12-06 — Belkins Usage Panel v1.6.1: a Session That Holds the Repository Keeps Its Worktrees Too

- **This release:** one fix, found by going through the owner's list item by item after v1.6.0 (SPEC-CAPACITY 17.11, 20), and what four checks on a real screen and three real Codex turns showed.

- **The worktree hold reads a session above the repository (`worktrees.py`, `worktrees_trash.py`, SPEC-CAPACITY 17.11):** the 24-hour hold of v1.6.0 read only sessions whose folder lies in the repository. A session started in a folder that holds the repository (a folder of several products, the home folder) makes worktrees with `git -C` and was not seen. A session now counts also when its own folder holds the repository's git folder or the worktree itself, in the session registry and in the process table alike, with the same start rule. A folder beside the repository, or another repository that does not hold this one, still says nothing. The sentence at the move and in `bswap worktrees why` reads `It was made in a live session of this repository, or of a folder above it, less than 24 hours ago, and that session may still need it.`
- **Two hardenings in the same rule:** a list of processes that comes back without the panel's own process is a walk that failed, so a session of unknown repository and start, as rule 8 already read it; and the composed and decomposed spelling of one folder name fold to one, since APFS takes both for the same folder.
- **Docs:** the README's memory row carries the hour-long runs of the December builds in place of the first 25 minutes, and its Idle CPU row the panel's average CPU with Capacity on.
- **Seen on a real screen (6 December 2026, SPEC-CAPACITY 20):** on the live menu, driven by real clicks, a Stop click on a leftover, the Quit and Restart pills of the container row and End on a throwaway idle session each brought up their sheet, and each sheet was cancelled by its own Cancel button and logged as declined. A `Show N more` row opened its rows when pointed at; a group row of the Worktrees page shows its tooltip there and opens its own page on a click.
- **The Codex gate and Codex's trust (README, `tools/agent_memory_gate.py`):** Codex 0.173 runs a hook entry only with a trust record of its own (`[hooks.state]` in `~/.codex/config.toml`). With the gate's entry added and not yet reviewed, three real `codex exec` turns ran one PreToolUse hook per command, as before, and did not start the gate. The docs now say so; the entry is still added by hand and reviewed in Codex.
- **Checked:** 11 new tests in `tests/test_worktrees_lease.py` and 16 planted bugs, one per route, each caught by its own test; one independent review and a second read by a model of another family.

## 2026-12-06 — Belkins Usage Panel v1.6.0: What Needs You, the Facts of a Session, What the Helpers Cost

- **This release:** every entry below down to v1.5.0: wave 5 (the needs-you answer, the other AI tools' lines, four safety rules), wave 6 (the facts of a session row, every worktree's move, a gate for Codex, `bswap room --for`, and the stale-accounts floor found in the live log) and wave 7 (what the MCP servers cost, which tuning would help, the containers inside the VM, live Codex sessions, the panel's own cost). The tested range of claude-swap now ends at 1.5: the whole suite, the contract test of every `claude_swap` import included, passed against 1.5.0 in a throwaway environment (123 modules, 2,464 tests, 0 failed). The panel version is 1.6.0.

## 2026-12-06 — Wave 7: What the MCP Servers Cost, Which Tuning Would Help, Live Codex Sessions, and the Panel's Own Cost

- **What each session's MCP servers cost (`mcp.py`, `capacity.py`, `attribution.py`, SPEC-CAPACITY 19.1, 19.9):** the engine's pass keeps every direct child of a session's root (`SessionLoad.kids`), and `mcp.build` publishes `UiSnapshot.mcp` (schema `bswap.mcp/1`): one line per kind of server with its sessions, its memory and its calls, and one sentence (`MCP servers: 5 in 3 sessions hold 408 MB`). A server is a direct child of a live session root that is not a shell, not Claude Code and not `caffeinate`, `git` or `rg`, and that carries `mcp` in its label or runs for the whole life of the session; there is no terminal condition, since every stdio server shares its session's terminal. The label is the only name kept, and no file of Claude Code's configuration is read. Calls are counted from the names of tool-use blocks only (`mcp__<server>__<tool>`), a subagent's toward its parent session, and a server part is kept only when it is 1 to 64 letters, digits, dots, underscores and hyphens. A kind is tied to its calls only when a server's name is a whole word of its label, so most kinds have no call figure. The figure that needs no tie is per session: `McpCost.idle_sessions` and `idle_footprint`, the sessions that made no MCP call since yesterday and what their servers hold, unknown until today and yesterday were both counted whole (for two days after an upgrade, a rebuild or the off switch). `bswap doctor` gives a finding, never an action: when at least three sessions run servers and at least half of them are idle, or when a tied kind runs in three or more sessions and was called in fewer than half; it says the server can be switched off per project in Claude Code's own settings. A subtree's footprint is known only when every member still running was read and the walk stayed within 4,096 members. `McpKind` carries `names` and `figure`, so a row too wide loses part of its names and keeps its figure.
- **Which tuning would help (`tuning.py`, `heavy_queue.py`, `capacity.py`, SPEC-CAPACITY 19.2, 19.9):** daily counters in `tuning.json` (mode 0600, 35 days, counts and sums only) from `CapacitySnapshot.dev_counts` and the heavy-check queue's own record of runs, read-only: test workers at once and their memory, typecheck starts and overlaps, heavy processes outside the queue while it was on, and the queue's totals. A finding (`forked_workers`, `repeated_typechecks`, `queue_bypass`) needs three measured days and says its numbers (`Test workers: up to 8 at once, 9.6 GB (seen on 2 of 3 days)`); the floors are four workers at once and three overlapping typecheck starts. `label_for` reads vitest's own process titles (`node vitest`, `node vitest worker`), and `tsgo` is a developer tool. The readers take the monitor's newest answered sample (`CapacityMonitor.latest()`). A file that is there and cannot be read as its own is never saved over (`TuningUnread`). The queue's record is read in pieces of 256 KB and only within the window; measured on a synthetic pair of full files, 356 ms and 15.8 MB before, 21 ms and 1.1 MB after. Nothing here changes a repository or a setting.
- **The containers inside the VM (`containers.py`, `app.py`, `card_base.py`, `themes/`, SPEC-CAPACITY 19.3, 19.9):** the Memory page's container row gains a submenu filled by one bounded `docker stats --no-stream` call (argv list, 4 s limit, no shell), run on the worker at most once a minute and never while Capacity is critical. It is asked for only when the Memory page opens (the page chosen, the Mac tab shown with that page, or the menu opened with both showing), never on a timer, since a read can wake a VM the app had put to sleep; the answer fills the open submenu in place. The lines are `Containers not read yet`, each container with its memory and limit, the advice, `read HH:MM` and `Open <app>`. Advice (`The VM holds 4.5 GB and its containers use 1.1 GB: its memory limit can be lowered in the app's own settings`) is given only when the VM figure belongs to exactly one container product (`ToolGroup.products`, `containers.vm_bytes_for`). A container's name is shown in the submenu and by `bswap capacity containers` only: no log line, no file. `app_open` opens only the container row's own app, and only while it runs. The panel never changes the VM.
- **Live Codex sessions that can be proven (`codex_sessions.py`, `procs.py`, `vendors.py`, `codex_accounts.py`, SPEC-CAPACITY 19.4, 19.9):** a Codex process is a session row when exactly one of its open files (`procs.open_paths`) is a rollout file under its `CODEX_HOME`'s sessions folder. That covers Capacity's command line and the binary inside an app's bundle when the app did not start it; a runtime counts only when its script is Codex's own. The process is read once more after its files and memory and must still be the same one, and an environment that was not read is no row. A row shows the place, the alias, 13 characters of the thread id, the memory and the age (`orbit-7c · pat · thread 019aec3b-7d21 · 320 MB · 2 h`); a session on the default home is named only when the default login's file is not newer than its start. The rows are the submenu of the `ChatGPT / Codex` line (`VendorLine.rows`); a process that cannot be proven stays only in the line's count. No action is offered on a Codex row.
- **The panel's own cost (`themes/belkins.py`, `card_base.py`, `app.py`, `capacity.py`, `bswap_cli.py`, SPEC-CAPACITY 19.5, 19.9):** only the shown tab's blocks are built (`belkins.TabBlocks`), and a tab clicked in the open menu has its items inserted there; a hidden tab's count in the bar still comes from the snapshot. The title-fit gate is stamped before the early returns of the icon-only and compact paths, and `_SEEN_FAILURES` and `_DRAW_ERRORS` hold at most 256 entries each. `Machine.load15` and `Machine.core_kinds` (the Mac's own names for its kinds of core, fastest first) reach the CPU row and its tooltip and `bswap capacity`. `bswap doctor` compares the panel's footprint with `capacity_self_budget_mb` (default 150, held to 32 to 8192) on one line, and a footprint above it is an issue. A test fails when both of two windows of 200 rebuilds leave more than 64 KB behind, run four ways (the default tab, the Mac tab's Memory page, its Sessions page, and a tab switched to in a menu).
- **Privacy and bookkeeping (`control.py`, `app.py`, `bswap_cli.py`, SPEC-CAPACITY 19.6, 19.9):** a session's name passes `control.safe_name` where the worker keeps the fleet rows and where each `bswap` command gets its rows: a name that holds a path separator or starts with `~` is replaced by the session's place, and a copied session's parent that is a path reads `another session`. Two processes that share one session id put its spend, tokens and model on the row whose process started last; the other row carries `shared` (`SessionLine.spend_with`, JSON `spend_with`). The `/handoff` skill names its git-folder note with the session id. A worker under the test switch does no machine read and writes no file of this wave. A test fails when the two copies of `SPEC.md` and `SPEC-CODEX.md` (root and `docs/`) differ. The per-row compressed share is not built.
- **The command line (`bswap_cli.py`, SPEC-CAPACITY 19.7, 19.9):** `bswap capacity mcp [--json]`, `bswap capacity tuning [--json] [--compare DAYS]` (1 to 35 days, in the model's words `better`, `worse`, `no change`, `too few days`; exit 1 when the counters could not be read), `bswap capacity containers [--json]` (nothing is read while this Mac's memory is critical, exit 1), the doctor's MCP finding and budget line, and `bswap capacity --json` gains `mcp` after `vendors`.
- **Checked (SPEC-CAPACITY 19.9):** suite 123 modules / 2,464 tests and the CI mirror 123 / 2,456, 0 failed, on a frozen copy of 8a4bc18, which left no file behind in its tree. 373 planted bugs, each caught by its own test's assertion: 142 in the six lanes, 99 in the join's lanes, 120 in the fix round and 12 by the integrator (4 at the join, 5 for the command line inside an app's bundle, 3 for the kept aliases). A tuning finding needs three days of counters and the idle MCP figure two whole days, so neither has been drawn from real data yet. The panel installs no entry for Codex in `~/.codex/hooks.json`.

## 2026-12-05 — Wave 6: The Facts of a Session, Every Worktree's Move, a Gate for Codex, the Command Line

- **The facts of a session row (`control.py`, `fleet.py`, `attribution.py`, `app.py`, SPEC-CAPACITY 18.1, 18.7):** `SessionLine` gains `model`, `context_tokens`, `growth`, `children`, `workflow_usd`, `parent`, `facts` and `workflow_unpriced`. The facts are printed in this order, only the ones that were read: `Process ID`, `Running for`, `Model`, `Context`, `Memory` (with its growth as a rate, `600 MB, +8 MB a minute`), `Largest children`, `Tokens today`, `Spend today`, `Workflow runs` (`2 · $3.75`, with a plus when run tokens have no price) and `Copied from`. The parent is read from `forkedFrom` in a copied transcript's first 32 KiB, once per file; a transcript whose first such record lies past that bound shows no parent. The sessions heading reads `Sessions · 12 · average 610 MB · largest 1.9 GB` when every row's memory was read, with the figures on a caption line when the row is too narrow. `bswap capacity --json` gives each session `pid`, `model`, `tokens`, `context_tokens`, `growth_per_min` and `parent`.
- **Open folder (`app.py`, `themes/`, SPEC-CAPACITY 18.1, 18.5, 18.7):** a session row is the parent of a submenu with its facts, `Open folder`, the pin choices and `End…` when it may be ended. Open folder reveals the folder only when the registry row for that process has the same session id and the same start as the drawn row; otherwise the menu says `Could not show the folder of <name>:` with one of four endings (the session has ended; its process is another session now; its folder is not known; the sessions could not be read again). The path is never drawn, logged or put in JSON. A row stopped at a limit says in its tooltip that typing `continue` in it resumes it once its account has room.
- **The Machine rows (`themes/__init__.py`, `app.py`, SPEC-CAPACITY 18.1, 18.7):** the native menus' Swap row adds its growth over ten minutes (`more in 10 min`) and a `Compressor` row shows the compressor's size, both from the one shared view (`themes.capacity_view`); the Compressor row is drawn only when its size was read. A row whose figure does not fit continues on a second line and keeps its label whole. The per-row compressed share was not built (19.6).
- **Worktrees (`worktrees.py`, `worktrees_job.py`, `worktrees_trash.py`, `bswap_cli.py`, `themes/`, SPEC-CAPACITY 18.2, 18.7):** a group's `Show N more` submenu gives each `work` row its `Move…` (asked first). When no folder may go, the overview's disk card says why from the engine's counts (`Nothing can go: changes (12), in use (3) and 4 more`; `Nothing can go so far:` while the read is partial). Folders an earlier tool moved aside into `.ccd-trash` folders are listed read-only as one line (`Moved aside earlier: 3 folders, 1.2 GB`; `at least` always on the command line and only while partial in the panel); a folder there that git still registers is an ordinary row and is left out of the line, nothing offers to delete them, and no name of theirs is drawn. Their sizes are kept in `worktree_sizes.json` as `aside:<mark>` records, a hash of the folder's device, inode and modification time. A finished walk that met a listing it could not read gives no size. `Worktree.created` is the time the worktree's own git folder was made, and a single Move carries the drawn row's stamp (`expect_created`): the move is refused as `changed` when the folder now registered under that token was made at another time or either time cannot be read. `bswap worktrees --group safe|yours|local|work|kept` filters the list; `bswap worktrees why <token>` prints a size measured now (`du` of that one folder, at most 10 s, `not measured` when it does not finish) beside the last walk's `at least` figure.
- **Settings (`themes/belkins.py`, `app.py`, `contracts.py`, SPEC-CAPACITY 18.2, 18.7):** one row of four segments on the Engine page: `Capacity` (`capacity_enabled`), `Asks` (`notify_session_asking`), `Think` (`notify_thinking_dropped`) and the worktree folder, which opens the system's folder picker and shows the folder's name, never its path. `worktree_root` is stored exactly as the picker gave it and read exactly as stored; only a value written by hand that starts with `~` is expanded. The settings toggle takes only keys that `settings.json` keeps.
- **Codex waits for memory (`tools/agent_memory_gate.py`, SPEC-CAPACITY 18.3, 18.7):** a second entry point, `agent_memory_gate.py --codex`, for Codex's own PreToolUse hooks. It holds `Bash` and `spawn_agent` (matcher `Bash|spawn_agent`) under the rules of 16.2 (never a deny, no permission decision, silent on any error, the same off switch and log), and after a wait that ran to its bound the same Codex session goes on at once for `AMG_CODEX_COOLDOWN_S` seconds (default 600). A cooldown file is named by a hash of the session id, and a Codex log line adds `"client": "codex"`. No read of the answer starts once the bound has passed, for either client: for Claude Code a Mac that frees during the last re-read before the bound now reads `still full after N s`. The entry point was tested with payloads of the shape Codex 0.173's hooks send; it has not run under a live Codex turn, and the panel installs no entry in `~/.codex/hooks.json`.
- **`bswap room --for` (`room.py`, `bswap_cli.py`, SPEC-CAPACITY 18.3, 18.7):** `--for session|heavy|fanout:N` (N from 1 to 64), through `room.answer_for`. `room.json`'s queue object is `{running, waiting, free}`, `null` when the queue is not installed or is off; `free` is `null` on every Mac today because the queue's folders do not say a lane's size. So `heavy` answers: no queue, the session's answer; not read, unknown (`heavy_unread`); a check waiting, no (`heavy_full`); checks running, unknown (`heavy_unsized`); idle, the session's answer. `fanout:N` is yes when the headroom is at least N and tight when it is at least one.
- **The command line (`bswap_cli.py`, SPEC-CAPACITY 18.4, 18.7):** with `NO_COLOR` set, or stdout not a terminal, no command prints colour codes. `bswap sessions` prints a dash for a status that was not reported and the name a session was copied from. `bswap shim on|off` wakes the panel, which reads the ownership probe again. `bswap doctor` names the earlier SwiftBar capacity plugin's file when it is still installed and says to remove it from SwiftBar's plugin folder (JSON `swiftbar_plugin: {installed, file}`, no path), and counts sessions that moved account, ask for an account or lost their thinking as issues. `bswap handoff` refuses an ambiguous prefix or name with the candidates; takes the session's own note from the git folder, then its own note from the home handoff folder, then the newest note in the git folder with no session id in its name, and never a note named for another session; makes a relative `--note` absolute once; and refuses, starting nothing, when the matched session's folder is gone. `bswap capacity` carries yes, tight and no from a fresh `room.json`. The TUI's Capacity screen refreshes every 10 s. The launch record of 18.4 is not kept: nothing read it. The tested range of claude-swap ends at 1.4.
- **After the install, the stale-accounts floor (`control.py`, `needs.py`, SPEC-CAPACITY 18.7 "After the install: 17.3 corrected"):** wave 5 called the default login's usage old after three of the panel's own one-minute passes, but the account runtime reads about every five minutes, so the live log showed the answer turning to unknown (`quota_stale`) 15 times in the 66 minutes after wave 5 was installed. The quota half is now old only past three refresh intervals and past `QUOTA_STALE_FLOOR_SECONDS` (fifteen minutes), and the same floor decides whether a stopped session's account was read, so such an item no longer turns from can go on to blocked and back. Five planted bugs fail the two tests.
- **Checked (SPEC-CAPACITY 18.7):** suite 116 modules / 2,283 tests and the CI mirror 116 / 2,275, 0 failed, on a frozen copy of 45ad551. 271 planted bugs, each caught by its own test's assertion: 153 in the lanes, 17 at the join, 90 in the fix round and 11 after it. The first whole-suite run of the wave found one older test red since the build (the tooltip test of the control room's cells); the join had run a picked list of 48 modules, and a join now runs every module.

## 2026-12-05 — Wave 5: What Needs You, the Other AI Tools in the Room, and Four Safety Rules

- **The needs-you answer (`needs.py`, `control.py`, `app.py`, `bswap_cli.py`, SPEC-CAPACITY 17.1, 17.10):** one `NeedsYou` per control room (schema `bswap.needs/1`), published as `UiSnapshot.needs`. Its kinds, in the order every surface lists them, are `asking`, `waiting`, `open`, `credits` and `blocked`; the count and the badge count the first four. A session stopped at a limit is about its `owner_account_slot`, else its own slot, and is `open` only when that account can serve it now by pinned admission with the settings' ceiling and the Fable Guard (`needs.limit_owner`, `LimitOwner.serves_now`); `bswap handoff`'s successor pool follows the same rule. Unknown is never open: an owner not known, a usage reading that is missing, stale or older than the stop, or a note gives `blocked` (`owner_unknown`, `usage_unread`, `noted`). A row's words are `account?`, the wait's length (`15m+`, or `waiting`), `can go on`, `no credits` and `till 23:00` (or `blocked`), each measured against the 54 pt cell by a test. The sentence reads `3 need you: 1 asks for an account, 2 waiting`, with ` · 1 blocked until 23:00` when some are blocked, or `Nothing needs you now · ...`. The native menus print it above the session rows, `bswap capacity` under the start-another sentence, `bswap capacity sessions` lists the items, and `bswap capacity --json` gains `needs` and `vendors` after `control`. A session that asks for an account is not offered End. The command line reads no usage, so there a session stopped at a limit is always blocked (`usage_unread`); the panel knows a Fable burn time for the active account only, so an owner on another account can read open in the panel where `bswap handoff` calls it spent.
- **The other AI tools (`vendors.py`, SPEC-CAPACITY 17.2, 17.10):** one line each for `ChatGPT / Codex` (the processes of its Capacity group, which holds the ChatGPT app too) and `Antigravity` (its own count of conversations), only while the tool is in use (`ChatGPT / Codex · 4 processes · 2.0 GB · — today`). A count of processes is never called sessions, a part that was not read is a dash, and Antigravity has no spend part. `vendors.to_json` returns `{"schema", "lines"}` (schema `bswap.vendors/1`).
- **Stale quota and the attention badge (`control.py`, `app.py`, SPEC-CAPACITY 17.3, 17.10):** `QuotaGate.usage_age` is the default login's own age plus the time since the accounts were last read with success, so the quota half goes stale (`quota_stale`, ` · accounts reading is old`) through any number of failed refreshes. The title's attention badge counts Capacity while it is on and its reading current: one for a critical state, one for a listed runaway, one when the panel is over its own cap; the merged title adds it to N and the plain title raises the bare warning sign. (The staleness line moved after the install: see wave 6.)
- **Drawn (`themes/belkins.py`, `themes/__init__.py`, SPEC-CAPACITY 17.4, 17.10):** the overview carries the needs sentence under the answer card and a click opens the Sessions page. The Mac tab carries the count after its label (`Mac 3`, `99+` past 99); the Claude and Codex tabs carry none. A session with an item is drawn under `Waiting for you` with the item's words. Past the quiet, background and working rows, the fold order is the rows that can be ended (smallest first), then the rows that wait (blocked first, an ask last, the shortest wait first), and the `+N more` line is the parent of a submenu with every folded row, an End row with its End. The overview folds `Holding most` into a tooltip as its fourth step. Beside a holder whose Quit reaches less than the row's figure, the tooltip, the pill and the accessibility words say what the quit frees (`Quit frees about 4.6 GB of it`).
- **Leftovers and launchd (`procs.py`, `capacity.py`, `capacity_stop.py`, SPEC-CAPACITY 17.5, 17.10):** `procs.launchd_job_pids` asks `launchctl print` for `gui/<uid>`, `user/<uid>` and `system` under one 2.0 s limit (measured 0.005 to 0.006 s each), with `launchctl list` standing in for the gui domain, read-only and without a shell. A listed pid is refused as `launchd_job`; when the list could not be read the candidate is refused as `origin_unread`. An answer with no whole job row makes that domain unread. The reader is the engine's own default, so the command line's stop has it too, and plain Stop reads the root's start again right before its signal and refuses as `changed`.
- **Worktrees made in a live session (`worktrees.py`, SPEC-CAPACITY 17.6, 17.10):** a worktree under 24 hours old is kept (`live_session`, `made in a live session of this repository`) when the session registry or the process table shows a Claude Code session of its repository that started before it was made, or whose start is not known. A process, a folder or a scan that cannot be read counts as a session of unknown repository and start. The rule decides only where no other rule keeps the folder; one scan of the process table is shared among a slice's verdicts for at most 5 s, and the move's own verdict scans afresh.
- **The container VM's figure (`apps.py`, `procs.py`, SPEC-CAPACITY 17.7, 17.10):** a macOS Virtualization VM is tied to its app through the process macOS holds responsible for it (`procs.responsible_pid`); when that cannot be told the figure is the app's own tree and the row, the sheet and `bswap apps` say `Its VM is not counted: the panel could not tell which app runs it.` Measured on the build Mac: Docker's own tree 0.26 GiB in 4 processes, what it owns 4.53 GiB in 11. An app is offered for Quit only when every session root's ancestry was read up to launchd. Trap 2.6 has its fixture: a folder name and an argv with `$(...)` and backticks reach no shell.
- **Ownership (`fleet.py`, `accounts.py`, `hooks.py`, `notify.py`, `contracts.py`, SPEC-CAPACITY 17.8, 17.10):** a sidechain record (a subagent's) neither sets nor clears the main session's flags and latches, in every reader. A compaction mark never holds a path (`config_dir` is empty for the default profile and `pinned` otherwise), and marks an earlier build wrote are scrubbed as they are read; `bswap hooks status` says when the installed hook text is older. Two notices, each with its own setting and on by default under the notifications switch: a live session asks which account to use, and a live session lost its thinking (keys `asking:<pid>:<session>` and `thinking-dropped:<pid>:<session>`, no path). The Thinking Guard holds longer for a follower with a large context (`accounts.warm_hold_s`: from 200,000 tokens, at most twice as long, never under a fast Fable burn). The `claude_swap` contract test reads every module that imports it.
- **Checked (SPEC-CAPACITY 17.10):** suite 110 modules / 2,150 tests and the CI mirror 110 / 2,143, 0 failed, on a frozen copy of 8d00c93. 227 planted bugs, each caught by its own test: 108 in the lanes, 13 at the join and the first fixes, 22 and 82 in the two fix rounds, 2 after. Live in the owner's bar since 21:52 UTC on 5 December; the needs line read `2 need you: 2 waiting` from live data.

## 2026-12-05 — Belkins Usage Panel v1.5.0: The Mac Tab as a Widget, a Memory Gate for New Agents, Quit and Restart for the Big Apps

- **This release:** every entry below down to v1.4.1: wave 3 (the Mac tab as a widget, End for idle sessions, the memory wall, worktree tiers and sizes), wave 4 (`room.json`, `bswap room`, the agent memory gate, Quit and Restart for the big apps), the ownership review fixes with wave 4b, the leftover Stop rule for Codex and Gemini, and the session ownership work. The panel version is 1.5.0.

## 2026-12-05 — Leftover Stop: A Tree Holding Live Codex or Gemini Work Is Never Offered

- **The never rule for leftovers (`capacity.py`, SPEC-CAPACITY 16.8):** the never row of section 12.3 knew Claude Code, terminals and shared daemons only, so a detached Codex run could get a Stop pill whose Force stop would have ended live Codex work. The leftover rules now follow app Quit's (16.5). A Codex or Gemini command-line session (the binary, or a runtime running its script, outside an app bundle) is a session wherever it sits in a tree: at the root the tree is refused as `session_root`, below it as `in_use_below`. The codex or gemini binary inside an app bundle counts only while it runs a process of its own, so an idle app engine does not take a tree out.
- **Tests:** `tests/test_capacity_leftovers.py` gains the fixture cases for both places in a tree and for the in-bundle engine.

## 2026-12-05 — Ownership Review Fixes and Wave 4b: An Unreadable Record Holds Every Switch

- **One restore rule, no guessed owners (`fleet.py`, `themes/belkins.py`):** `fleet.followers_by_owner` is the one rule behind `[Restore #N]` and `bswap fix-thinking`; a follower's owner is no longer taken from the newest other transcript in its folder, and each unreadable registry record counts as a follower of unknown owner, so it blocks the restore. The Claude view shows the 5h/7d fallback only while the engine is in it.
- **The compaction switch and the account-choice alert (`accounts.py`, `notify.py`, `app.py`):** the compaction-boundary switch waits while any other registry record is waiting at a prompt or freshly busy, or while the registry cannot be read; it runs only after the tick gate and the Thinking Guard. The account-choice verdict is structured (slot, count, episode), with one notification per episode, and a manual switch raises or retracts the alert as the engine's own does. `accounts.follower_dialog_off` is the one proof that a follower will not be asked when the default login moves; a follower at a permission prompt holds the compaction switch however long it has waited (SPEC-CAPACITY 16.6).
- **The command line (`bswap_cli.py`):** `bswap claude` moves the default login under live followers with `account_dialog_off` only when every interactive follower's own start-up environment carries `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG` and the standby is in the active login's organization; an unreadable session record holds the rotation. A resume whose owner the Fable Guard skips is refused without `--cross-account`. `bswap handoff` launches through the same admission gate as `bswap claude`, shows the note and launches only on yes (or with `--yes`). `bswap roi` counts crossings with one scanner and says unknown when it cannot count.
- **Hooks (`hooks.py`):** `bswap hooks on|off` writes the file a symlinked `settings.json` points to, under a bounded lock, after reading it again right before the write; after three moving reads it writes nothing.
- **Wave 4b (`fleet.py`, `accounts.py`, `bswap_cli.py`, SPEC-CAPACITY 16.7):** a sessions folder that exists but cannot be listed is one unreadable record (a missing folder is still no sessions), and the compaction hold, the default-login rotation under followers, the Thinking Guard and the armed turn-boundary switch all count it as a live, busy follower. `bswap roi` and the panel's ownership count say unknown when the crossings scanner read no transcript, never 0, and `bswap dashboard` leaves that row out. `/handoff` outside git writes `~/.claude/handoffs/belkins-handoff-<session id>-<time>.md` and `bswap handoff <id>` finds it by its exact id; `--install-skill` replaces this tool's own two earlier skill texts (matched by SHA-256) and still refuses any other file; `bswap fix-thinking` labels an owner guessed from the newest transcript `(guess)` and pins nothing from it; `bswap claude` exits 1 when no seat qualifies, no default login is known and no slot was named, instead of launching on slot 1.
- **Checked (SPEC-CAPACITY 16.7):** suite 102 modules / 2,008 tests and CI mirror 102 / 2,001, 0 failed; 39 planted bugs, each caught by its own test (24 + 11 in the lanes, 4 at the join).

## 2026-12-05 — Wave 4: An Answer File and a Gate for New Agents, Quit and Restart for the Big Apps

- **`room.json` and `bswap room` (`room.py`, `bswap_cli.py`, SPEC-CAPACITY 16.1, 16.5):** after every Capacity pass that built a control room the panel writes `room.json` in its data folder (temporary file and rename, mode 0600, schema `bswap.room/1`): the verdict, the machine and quota halves, the reasons, the headroom, the compressed-memory share, session and helper counts and the heavy-check queue. Counts and words only: no name, no path, no session id, no account. `bswap room [--json] [--wait SECONDS] [--max-age SECONDS]` reads it and never measures the Mac itself; an answer older than `--max-age` (default 60 s) or missing is unknown. Exit status by the machine half: 0 yes, 2 tight, 3 no, 4 unknown, 1 a usage error. `--wait` (0 to 3600 s) reads again every 5 s while the machine half is no; `--max-age` takes 1 to 86400 s. One control room is built per Capacity pass, for the publish and `room.json` alike.
- **The agent memory gate (`tools/agent_memory_gate.py`, SPEC-CAPACITY 16.2, 16.5):** a Claude Code PreToolUse hook for `Agent`, `Task` and `Workflow`, standard library only. While the machine half of `room.json` is no it waits, reading again every 5 s plus up to 2 s of random spread, for at most `AMG_WAIT_S` seconds (default 90, clamped to 0 to 100), then lets the call go on with one line of `additionalContext`. It never denies a call and prints no `permissionDecision`, so the person's own permission prompt is untouched. A missing, unreadable, malformed or stale answer lets the call go on silently. Off with `~/.claude/state/agent-memory-gate/OFF` or `AMG_OFF=1`; one log line per wait in that folder's `log.jsonl` (mode 0600), never tool input. `package.sh` and the archive upgrade (`_TARBALL_SYNC_ITEMS`) ship `tools/`, and a test pins the gate's freshness constants to `room.py`'s.
- **Quit and Restart for the big apps (`apps.py`, `app.py`, `themes/`, SPEC-CAPACITY 16.3, 16.5, 16.6):** on the Memory page each holder of 1 GiB or more that matches a running macOS app gets a quiet `Quit…` and `Restart…` and a six-hour line of its memory (one point a minute, in memory only). Quit is a polite quit; the app may ask to save, and nothing is ever force quit. Restart waits up to 60 s for the exit, then opens the app again by its bundle id; an app still open then is not opened again. Never offered: an app that hosts a live Claude Code or Codex session (an in-bundle codex counts while it runs a process of its own), the terminals, Finder, the Dock and other parts of macOS, and the panel itself; a row with no button says why in a few words (`session inside`, `part of macOS`, `a terminal`). An offer's figure is what its quit reaches: the app's own process tree, except the container VM, which keeps its group's figure. Quit and Restart read the session hosts again right before anything is sent. `bswap apps [--json]` lists the apps; `bswap apps quit|restart <name>` asks `[y/N]` on a terminal and has no `--yes`.
- **The review (SPEC-CAPACITY 16.6):** 0 MUST, 5 SHOULD, 12 CONSIDER. The worker keeps one process table for the apps and reads the session hosts at most once a minute for the drawing; measured over 20 calls, 23.9 ms median per pass before, 1.8 ms on a pass that reuses the hosts, 21.6 ms on one that reads them. `apps.valid_bundle_id` and `apps.as_identity` are the one rule for a bundle id and an identity.

## 2026-12-05 — Wave 3: The Mac Tab as a Widget, End for Idle Sessions, the Memory Wall, Worktree Tiers and Sizes

- **The Mac tab (`themes/belkins.py`, `themes/__init__.py`, SPEC-CAPACITY 15.8):** the bar draws five tabs, Hub, Claude, Codex, Mac and AGY (Evo and Vault open from the header pills, Settings from the gear). The Mac tab opens on an overview: the answer card with its figure and words (`Room for N more`, `Tight, room for N`, `Full`, `Not now`), a memory bar of measured parts, `Memory you can get back` (idle sessions with `End…`, leftovers with `Stop…`), `Disk you can get back` (the safe worktree group's size and its one filled button), and a row of page pills: `Sessions`, `Worktrees`, `Memory`. Each page has a back pill. One filled button per screen, only for the safe group; every page fits 760 pt by folding.
- **Ending an idle session (`session_end.py`, `control.py`, `bswap_cli.py`, SPEC-CAPACITY 15.6, 15.10):** a session idle for 900 s or more, not a helper, whose pid and process start are read from the process table, gets `End…`. The sheet says its conversation is saved and that `claude --resume` in its folder continues it. At the click the registry and the process table are read again; the end is refused unless it is the same process, a session root of this user, and still idle for 900 s; then one SIGTERM, never a second signal and never SIGKILL. A row that may not be ended says why (`working`, `waiting for you`, `idle for under 15 minutes`, `a background task runs`, `a shell runs`, `at a limit`, `out of credits`, `a helper session`, `its process not read`, `not read`). `bswap capacity sessions` marks the rows that can be ended and `bswap capacity end <name>` ends one after `[y/N]` on a terminal, with no `--yes`.
- **The memory wall (`capacity.py`, `control.py`, SPEC-CAPACITY 15.7, 15.10):** the compressor's segments are read each pass against their limit. From 80% (`WALL_NEAR`) the answer's machine half is at most tight (`wall_near`), and after a minute there the state is `wall`; from 90% (`WALL_AT`) the machine half is no (`memory_wall`), and after 30 s there the state is critical; each clears after two minutes below. A Mac that does not give the two counters claims nothing. Percentages are rounded down. Processes of root and other users that hold 1 GiB or more are read with one bounded `top` call at most every 300 s (`system_big`), and the control room lists savers, the largest first. The Memory page draws the bar, swap, the compressed-memory bar marked at 80% and 90%, the holders, the savers that act, the heavy-check queue (`heavy_queue.py`, read only) and the notice switch.
- **Worktree tiers (`worktrees.py`, `worktrees_trash.py`, `worktrees_job.py`, SPEC-CAPACITY 15.2 to 15.4, 15.10):** the maker (rule 2) and merged (rule 5) no longer decide whether a folder may go; they decide its group. Each row gets a tier from one fresh verdict: `safe` (made by Claude Code), `yours` (made by Codex, by hand or unknown), `local` (holds ignored files that are not regenerable), `work` (uncommitted or untracked files, or commits only this folder holds), or kept. Rule 6's list of regenerable names is widened with build outputs and tool caches (15.3). `safe`, `yours` and `local` move as a group after their own sheet; `work` moves one folder at a time. `trash()` with no `allow` keeps the ten-rule move of 14.5. `bswap worktrees trash --tier safe|yours|local` moves a group after one `[y/N]`, never `work`.
- **Sizes for every row (`worktrees.py`, `worktrees_job.py`, SPEC-CAPACITY 15.5, 15.10):** sizes are walked for every row, 2 s in any 10 s, none while Capacity is critical or swapping, and kept in `worktree_sizes.json` in the data folder (no path, no name; ignored by git, removed by uninstall, refused by the packaging leak guard). A group's figure says `at least` while a row in it is unsized or partial.
- **Two reviews and a re-read (SPEC-CAPACITY 15.11):** among the fixes, a bare tuple of tokens keeps 14.5's rule, `End` is offered only with a start read from the process table, `bswap worktrees` walks sizes only within its wait, a batch's group and folders travel in the snapshot, and a flooded heavy-check lane reads as not read, never zero. 15.10 records 126 new tests and 124 planted bugs, each killed by a test.

## 2026-12-05 — Session Ownership Phases 1 and 2, and the Belkins Panel's Ownership Surfaces

- **Ownership-aware launch (`bswap_cli.py`, `accounts.py`, Phase 1):** `bswap claude` never moves the default login while a live default-profile interactive session exists; a record or a registry it cannot read counts as one. The one exception is the opt-in `account_dialog_off` (Phase 3 and the review fixes below). A resume (`--resume`, `-r`, `--continue`, `-c`, `--fork-session`) launches on the slot that owns the session; when that owner is spent, or the Fable Guard skips it, the resume is refused and names the `--cross-account` command that continues anyway. Pinned admission refuses a seat at or above `pinned_admission_max_pct` (default 85, 40 to 99) or with less than `pinned_admission_min_eta_min` minutes left (default 45, 5 to 240); a slot named by hand is launched with a warning that says why it would have been refused.
- **Owners and notices (`fleet.py`, Phase 2):** a session's owner is read at two levels, the account and the organization, as separate facts; one account in two organizations is matched on the pair. A long transcript's head is read once for its owner. A session waiting on the ownership prompt is marked `awaiting_account_choice`, and one whose thinking was dropped across organizations `thinking_dropped`; both clear when a good reply follows. `fleet.count_session_crossings` returns counts only, never transcript text.
- **Alerts (`notify.py`, `accounts.py`, Phase 2):** the account-choice alert (`account_choice`) is raised once per episode after a switch that would ask followers, and `account_dialog_off` silences it only where the Claude Code version honours the off switch. `pinned-threshold:<slot>` warns when a slot nears its line while pinned sessions run on it, naming them by label or folder name, never by path.
- **The compaction-boundary switch (`accounts.py`, Phase 2):** `.compact_armed.json` (atomic, mode 0600) is written only when its content changes, and it arms only when a switch is pending and the best target sits in another organization; a same-organization target never arms. The switch fires on a default-profile follower's compaction mark, only with autoswitch on, outside a manual switch's 180 s grace and at least 120 s after the last switch, after the tick gate and the Thinking Guard.
- **The Belkins panel (`themes/belkins.py`, `app.py`):** the bar draws five tabs, Hub, Claude, Codex, Mac and AGY, with Evo and Vault behind header pills and Settings behind the dock's gear; the slim header is the default. The Hub folds step by step to stay within 760 pt. Stamina bars fill by the share that is free and per-window bars by the share used. While the engine is in the 5h/7d fallback the Claude view says so with a pill and counts the 5h/7d room; it shows red zero only when the 5h or 7d window itself is full.
- **Ownership on the panel (`themes/belkins.py`, `dashboard.py`, `app.py`):** session rows carry `ASKING`, `THINKING`, `PINNED #N` or `FOLLOWS #N`. `Restore #N` is offered only when every live follower shares one owner and no registry record is unreadable; otherwise the row offers `Resume #N`, which copies `bswap claude N -- --resume <id>` and moves nobody. The accounts job publishes the ownership fields to the panel, and `bswap dashboard` gains a `Session Ownership & Isolation` section of counts, without names.
- **Tests:** `tests/test_ownership_phase1.py`, `tests/test_ownership_phase2.py` and `tests/test_ui_redesign_ownership.py`.

## 2026-12-05 — Session Ownership Phase 3: Hooks, Clean Handoff, `account_dialog_off` & Visibility

- **Opt-in Claude Code hooks (`hooks.py`, `bswap hooks [on|off|status]`):** added stdlib-only `cc_usage_widget/hooks.py` for atomic, backup-first merging of pure-POSIX `PreCompact` and `SessionStart` (matcher `"compact"`) shell one-liners into `~/.claude/settings.json` (zero Python startup inside hooks, zero transcript reads/writes, `0o600` `.compact_marks.jsonl` bounded to 200 lines, silent under `claude -p` or missing `.compact_armed.json`, byte-identical `on` → `off` round-trip restoration when no other keys changed, and zero-subprocess `hooks_status()`).
- **Clean handoff & latched recovery (`bswap handoff`):** added `bswap handoff <session> [--install-skill] [--note <path>] [--slot <N>]` with opt-in `~/.claude/skills/handoff/SKILL.md` installation, automatic handoff-note discovery launching a fresh pinned successor via `cswap run <best> --share-history`, and explicit two-option recovery output (owner resume after reset with countdown vs. `--cross-account` continuation with its reread/thinking cost) for latched/spent sessions in both `bswap handoff` and `bswap sessions`.
- **Opt-in `account_dialog_off` & `bswap doctor` upgrades (`bswap account-dialog [on|off|status]`, `bswap doctor`):** added default-off `account_dialog_off` toggle with explicit history-sharing and cross-org thinking caveat, exporting `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` on `bswap claude` / `bswap shim` launches when installed Claude Code `>= 2.1.337` (`MIN_CLAUDE_CODE_VERSION_ACCOUNT_DIALOG_OFF`). Upgraded `bswap doctor` (text and `--json` `ownership` section) to report Claude Code version, off-switch support/state, live follower count (recommending `bswap shim on` when followers are active with off-switch off), shim status, and hooks status.
- **Session & ROI ownership visibility (`bswap sessions`, `bswap roi`):** grouped live followers by owner, added `ASKING` (`awaiting_account_choice`) and `THINKING` (`thinking_dropped`) badges, enforced the unanimous-owner restore rule (offering `[Restore #N]` / `bswap fix-thinking` global-login restore only when all live followers share one owner so no follower is stranded), and surfaced 30-day zero-PII cross-account & thinking-drop counts in `bswap roi`.
- **Docs & Packaging (`README.md`, `.gitignore`, `package.sh`):** documented the Claude Code 2.1.333+ ownership prompt, Followers vs Pinned sessions, and the three ways forward; added `.compact_marks.jsonl` and `.compact_armed.json` to `.gitignore` and `package.sh` `LEAK_GUARD_REGEX`.

## 2026-12-05 — Belkins Usage Panel v1.4.1: macOS 26 sentence-wrap portability

- **Native menu wrapping tests (`tests/test_capacity_ui.py`):** assert the start-another sentence's two-line, whole-word contract instead of pinning one AppKit font's breakpoint. macOS 26 can fit `but` on the first line while preserving the same complete sentence and fixed menu width.

## 2026-12-04 — Round 2: Rows in the Order They Read, the Figure in the Compact Title, and Runaway Alerts That Mean Something

- **Runaway alerts (`capacity.py`, `notify.py`, `themes/__init__.py`, SPEC-CAPACITY 4.6):** on its first day the fast rule notified 58 times, 21 of them in one hour, and 46 of the 58 processes were under a minute old when flagged: every typecheck and test run of a JavaScript toolchain climbs like a runaway and then ends. A fast climb is now listed, and with that notified, only when the process is still above the floor 300 s after the rule first fired (`capacity.RUNAWAY_PERSIST_SECONDS`); a climb that turns stuck or slow before that is listed as that at once, and a listed alarm keeps its name. The words follow: `grew fast` in the menu, `grew fast and is still running` in the notification. Ten planted bugs, one per route, each killed by its own test (the slow rule's test was pinned to its exact pass after one survived).
- **The session rows (`control.py`, `app.py`, SPEC-CAPACITY 13.12):** a drawn memory figure is held until the fresh reading has moved 50 MB (`control.MEMORY_HOLD`) and rows are ordered by the figure they draw, so rows close in memory no longer read out of order (609 MB above 613 on the first live evening) and nothing moves for jitter. `control.build(..., previous=)` takes the room published before; `ControlRoom.helpers_footprint` holds the helpers' total the same way.
- **The title (`app.py`, `contracts.py`):** the compact title carries the `title_show_capacity` figure as its last group, and switching that figure no longer turns a compact title into the standard one.
- **At start-up (`control.py`):** with Capacity on and no reading yet the answer says the machine has not been read (`machine_unknown`), not that Capacity is off.

## 2026-12-04 — Worktrees (wave 2): What Could Be Lost, and the Few That May Go to the Trash

- **The engine and the move (`worktrees.py`, `worktrees_trash.py`, SPEC-CAPACITY 14.2 to 14.5):** worktrees are found from git's own files through the folders of live sessions and processes, Codex's folder, an optional `worktree_root` and the desktop app's list; states are read in time-bounded slices; ten rules decide which folder may go, read again at the moment of the move; one folder at a time goes to the macOS Trash and can be put back. Nothing is deleted, pruned or branch-deleted, and unknown is never clean.
- **The panel (`worktrees_job.py`, `app.py`, `themes/`, SPEC-CAPACITY 14.6, 14.8):** a thread of its own drives the engine (settings `worktrees_enabled`, `worktree_root`); the Mac tab gains a `Sessions | Worktrees` bar whose Worktrees side leads with what could be lost, offers Move (asked first) and Put back, and says why when nothing may go; Glance, Classic and the tail's Mac submenu carry the same groups.
- **Found at the join, by an independent review and by a focused re-read (SPEC-CAPACITY 14.10):** the desktop app's list is read at discovery and at the verdict and a folder it lists at all is kept (its pool sits beside Claude Code's own folders); tracked files flagged to hide their edits make rule 4 unknown; the process and session folders are read last, right before the verdict, and the command line reads the sessions again after its question; no caller `GIT_` variable reaches git; an offer in hand never vanishes for one snapshot and a read is partial until every candidate has a verdict; a state is read again after an hour; Put back checks that the Trash holds that very folder, uses a rename that refuses an existing destination, and its record outlives a change of the worktree settings; the header says `in 24 of 84 repositories` where it said 85 as if all held one. One blocking point, eleven should-fix and thirteen of fifteen optional points fixed, each with a test that a planted bug fails.
- **Checked on the Mac it was built on:** read-only over the real repositories, 301 worktrees in 24 of 84 repositories with the Desktop as root (147 with default settings), and **none offered for the Trash**; the real Trash call and Put back passed 24 of 24 checks from a terminal and from a launchd job on throwaway repositories, and 20 of 20 through the panel's own route.
- **`bswap worktrees` (`bswap_cli.py`, `tests/test_worktrees_cli.py`, SPEC-CAPACITY 14.8):**
  - Added `bswap worktrees [--json] [--wait SECONDS] [--all]` (`_cmd_worktrees()`): one engine (`worktrees.WorktreeEngine`) discovered over the fleet rows' session folders, the folder of every process of the user, `~/.codex/worktrees/` and the `worktree_root` setting (read by name, default empty); the engine also reads the desktop app's own list (`git-worktrees.json`) for the folders the app keeps. It reads in the engine's own slices for a bounded time by default, `--wait` changes the bound and `--all` reads to the end with a progress line on stderr; a read that stopped early says so, with how many were read and how to read the rest, and the rows it did not reach read `not read yet`, never a state. The view opens with the count of worktrees and repositories and the sources it looked in (a repository outside them is not counted), then what could be lost (`only_here`, `changes`, `unmerged`, each with its count and oldest age), then what may go to the Trash with its size in SPEC 14.7's words (`at least X in these folders, released when you empty the Trash, possibly less`, `(partial)` when a walk did not finish) and the command for each, then the rest by state; a merged folder that is kept says why in the refusal's own sentence.
  - `--json` prints schema `bswap.worktrees/1`: `schema`, `ok`, `read_at`, `partial`, `repos`, `sources`, `total`, `counts` (every state, zeros included) and `rows` (`token`, `repo`, `name`, `maker`, `state`, `evidence`, `age_seconds`, `size_min`, `size_partial`, `offered`, `refusal`), then `notes`. No path and no branch name anywhere; with nothing read, `counts` and `rows` are `null`.
  - Added `bswap worktrees why <token>`: the ten rules of SPEC 14.4 in order, each with its outcome from a fresh `judge()` (held, did not hold, could not be read), and the refusal's sentence (`worktrees_trash.refusal_sentence()`). A malformed token is a usage error before anything is read; a well-formed one that names no worktree found now is a usage error that says to take the token from `bswap worktrees`.
  - Added `bswap worktrees trash <token>`: says what it is, why it may go, that nothing is deleted and the two costs of SPEC 14.5 (the branch stays reserved until git's record is pruned; putting it back stops working once anything prunes it), then asks `[y/N]` on a terminal. There is no `--yes` (it is a usage error), and with no terminal nothing moves. A kept folder is refused with its sentence before any question. On yes it calls `worktrees_trash.trash()`, which judges every rule again at the move, prints its message, and says how to put the folder back by hand (this command does not remember where the Trash put it). Exit 0 only when the outcome is `moved`. The engine factory, the trasher, the answer reader and the terminal check are keyword-only seams that default to the real thing; under `CC_USAGE_WIDGET_NO_REVEAL` the real factory reads nothing and, with no trasher given, the move moves nothing.
  - Registered `worktrees` in the dispatcher, the known commands (so `bswap worktree` gets a did-you-mean and never reaches the account tool), `_COMPLETION_SUBCOMMANDS` (`why`, `trash`, `--json`, `--wait`, `--all`), the grouped `bswap help`, and a did-you-mean hint for a mistyped subcommand.
  - `bswap doctor`: one line under the Machine section, when `worktrees_enabled` is on (read by name, default on): how many worktrees were found and in how many repositories, with a pointer to `bswap worktrees`. It reads no worktree's state: a timed read had made the doctor take 5.6 s where it took 0.9 s, for a line that was still partial. It raises no issue.
- **Tests:** `tests/test_worktrees_cli.py` on temporary repositories the file makes itself (own git identity, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`) and a recording trasher, with the module's real trasher and mover replaced by recorders that refuse: the list in both forms, the JSON keys one by one, a partial read, the bounded and the full read on a clock seam, why for an offered folder and for folders refused by rules 2, 4, 5 and 6 and one git did not answer, the usage errors, trash with y (one move, exit 0), with n, an empty answer, no terminal and `--yes` (no move), a kept folder (refused before any question), no trasher in a test run (exit 1), a canary in a repository's path, a branch name, a lock reason and an ignored file's name (on no output), the doctor's line, and the registration. Every planted bug, one per route to the failure, was killed by its own test's assertion.
- **README:** a Worktrees section: where the panel looks, the states and their phrases, why the view leads with what could be lost, the ten rules for the Trash, what the move does and does not do and how to put a folder back, the sizes' wording, privacy, the doctor's line and the commands.

## 2026-12-04 — Control Room (wave 1): One Answer to "Can I Start Another", and the Session Rows Everywhere

- **The model (`control.py`, the model lane):** one `ControlRoom` built on the worker and published as `UiSnapshot.control` joins every live Claude Code session with its account, today's spend (from the whole day's index, not the top five), its memory (matched on pid and process start within 2 s) and its state, and answers "can I start another" with one of four verdicts (`yes`, `tight`, `no`, `unknown`) in a sentence every surface prints the same way. The number is always the machine's headroom; quota is a gate, never a count added across accounts. A Capacity reading older than three intervals is not shown as current anywhere.
- **The title (`app.py`, `contracts.py`, `tests/test_control_title.py`):**
  - Added `title_show_capacity` (default off, in `SETTINGS_DEFAULTS` so it is not dropped) and its switch, *Room for another session (+4)*, beside the other title switches. On, `_title_capacity_token()` puts `+N` after the Antigravity chip: quiet (`dim`) for `yes`, `warn` for `tight`, `crit` for `no`; `mem!` in the critical state; nothing at all while `control.machine_current(room)` is false (Capacity off, a failed reading, a stale one, no room). It reads the published room only, no clock. The slimming of a long running title skips the token, so it is never cut or dropped. With the default settings every golden title stays byte for byte.
- **The native menus (`app.py`):** Glance's and Classic's Mac section and the tail's `Mac` submenu of the Apple, Dense and Cards layouts open (under their head) with the start-another sentence and list the room's rows (`Sessions · N`) in place of Capacity's own session list; Classic's sessions section shows the same rows with the pin choices kept under each. Every cell comes from `control.row_cells` through the Capacity title fitting (the name is cut first), each row's tooltip is `control.row_tip`, helper sessions are one `control.helpers_line`, and the room's notes say why a cell is a dash. A native title holds about 270 pt, so the sentence and the helpers line wrap at a space onto a second line, words unchanged, whole in the tooltip. No session row offers a stop. With no room the sessions section says the details could not be read.
- **`bswap capacity` (`bswap_cli.py`, `tests/test_control_cli.py`, `tests/test_capacity_cli.py`):** the command builds the same `ControlRoom` with `control.build` from its one reading (`_capacity_control_room()`: the fleet rows, this pass's Capacity snapshot, today's spend from the panel's `attribution.json`) and opens with the sentence. The accounts' quota is not read here, so that half is `unknown` and the verdict is never `yes` from the CLI. `bswap capacity sessions` prints the joined rows in columns (session, account, today, memory, state) before the sessions by footprint. `--json` gains one key at the end, `control`, holding `control.to_json(room)` (`bswap.control/1`); no existing key changed (the pinned key lists in the tests gained `control`). The TUI's Capacity submenu lists the same row lines. A canary in a session's folder, argv and environment reaches neither stdout, stderr nor the JSON.
- **Riding along (SPEC-CAPACITY 13.8):** `bswap doctor --json` (the record the research calls `bswap status --json`) writes an empty `status` for a session that reported none, not `idle`; its text shows a dash there. A stop the worker sent writes one more log line, `capacity stop sent: <label>`, in the form the declined line has.
- **Tests:** `tests/test_control_title.py` (7) and `tests/test_control_cli.py` (6), two more in `tests/test_capacity_ui.py`, built from literals, synthetic tables and recording fakes. 27 planted bugs (9 in the title, 9 in the menus, 9 in the CLI: the token shown with the default settings, a stale figure shown, the token dropped or rewritten by the slimming, yes for an unread half, an existing JSON key renamed, a path printed by `capacity sessions`, a helper listed as a row, a clock read on the UI thread, among others), each killed by its own test's assertion.

## 2026-12-04 — Capacity Stop Slice: Leftovers, Stop After Asking & a Steadier Figure

- **`bswap capacity orphans` and `bswap capacity stop` (`bswap_cli.py`, `tests/test_capacity_stop_cli.py`, `tests/test_capacity_cli.py`):**
  - Added `bswap capacity orphans [--json]` (alias `leftovers`, `_cmd_capacity_orphans()`): every leftover of one quick reading with its token (`<pid>.<start in microseconds>`), its label, the word for its class (`capacity.LEFTOVER_WORDS`), its evidence, the size of its whole tree and how many processes it holds; one plain sentence when there is none. It says once that a single reading cannot know a leftover came from a session that has ended (the running panel can), so nothing here is called proven. `--json` prints `ok`, `sampled_at`, `leftovers` and `notes`; `leftovers` is `null`, never `[]`, when the pass did not read.
  - Added `bswap capacity stop <token> [--force] [--yes]` (`_cmd_capacity_stop()`, SPEC-CAPACITY 12.6). A bare pid or a malformed token is a usage error (exit 2) that points at `bswap capacity orphans`, before any process is read. The command builds its own engine on the live table, names the running panel's pid to it (0 when none runs), takes one sample with the fleet's rows so a live session's root is known, and judges the identity. A refusal prints the label and `capacity_stop.refusal_sentence()` and exits 1; a changed start time is refused without describing the process that now holds the pid. A stoppable one is described first (label, class word, evidence, tree size, number of processes), then `[y/N]` is asked on a terminal (anything but `y`/`yes`, a closed stdin or Ctrl-C stops nothing); `--yes` asks nothing, and with no terminal and no `--yes` nothing is stopped and the error says `--yes` is needed. The stop itself is `capacity_stop.stop()` (or `force_stop()`, whose prompt says it ends the process and its children at once and unsaved work in them is lost), which judges again at the moment of the signal. Exit 0 only when the signal was sent; a sent stop wakes the running panel with the `capacity` scope, best effort. The table, the killer, the question, the terminal check and the waker are keyword-only seams that default to the real thing; with no killer given, a run under `CC_USAGE_WIDGET_NO_REVEAL` signals nothing and exits 1.
  - `bswap capacity` gains a Leftovers group (after the runaways, only when there are some) and `--json` gains `headroom_now` (this reading's own figure) and `leftovers` (objects with `token`, `pid`, `start_us`, `label`, `class`, `evidence`, `footprint_bytes`, `procs`, `age_seconds`, `session`, `stop_state`; `null` when the pass did not read), both documented in `bswap capacity --help`. `bswap capacity why` checks its own sum against this reading. A command has no history, so `capacity.collect_once()` shows its last reading (its first pass only rates the CPU) and the two figures are the same there; the help says that the panel's figure, the lowest of its last 3 minutes, can be lower.
  - Registered `orphans`, `leftovers` and `stop` in the capacity dispatcher, `_COMPLETION_SUBCOMMANDS` (with `--force` and `--yes`), the grouped `bswap help`, and a did-you-mean hint for a mistyped capacity subcommand (`bswap capacity orphan` suggests `orphans`, exit 2, nothing run).
  - `bswap doctor`: the Machine section gains `Leftovers: N · <size> together` when there are some, and `_capacity_issues()` adds an issue for each leftover whose tree holds 1 GB or more (smaller ones are only counted), in the text and in the `machine` key of `--json` (`leftovers`: `count`, `footprint_bytes`, `items`; `null` when the pass did not read). The TUI's Doctor counter reads the same `_capacity_issues()`, so the two cannot disagree. The Mission Control Capacity submenu lists the leftovers with their tokens, display only, with a row that says to use `bswap capacity stop`.
  - Tests: 14 in `tests/test_capacity_stop_cli.py` over `procs.StaticTable` fixtures and a recording fake killer, with the module's real killer replaced by one that records and refuses for every test; a canary in an argv, a folder, an environment value and an exception's message reaches neither stdout, stderr nor a prompt on any orphans or stop path. 34 planted bugs, each killed by its own test's assertion.
- **Engine rules (`capacity.py`, the engine lane):** the classes `proven`, `likely`, `big` and `listed` with their evidence phrases and the never row of SPEC-CAPACITY 12.2 and 12.3, and the figure shown as the lowest reading of the last 180 s (`headroom`) beside this pass's own (`headroom_now`).
- **Worker and notifications (`app.py`, `notify.py`, `capacity_stop.py`, the worker lane):** `_CMD_CAPACITY_STOP` and `_CMD_CAPACITY_FORCE_STOP` judge again on the worker before any signal, the row reads `stopping…` and then offers Force stop after five seconds, and `capacity:big:<pid>:<start_us>` notifies once per identity for a leftover that asks for attention and holds 1 GB or more.
- **Menu (`themes/`, the menu lane):** a leftover that asks for attention takes the alarm's place on the Hub's Mac strip with a Stop pill, the Apple, Dense and Cards tail submenu and Glance and Classic gain a Leftovers group, and every Stop and Force stop is asked on a sheet that says what it is, why, and what the button does.
- **Found by running the joined build on a real Mac (`capacity.py`, `bswap_cli.py`, `themes/__init__.py`, `app.py`, `tests/test_capacity_stop_e2e.py`):**
  - A framework build of Python (Homebrew's, python.org's) runs every script as `Python.app/Contents/MacOS/Python`, so the never row answered "It is an app" for any script it left behind. `_is_app_main()` exempts an interpreter's stub inside a `.framework`; an app's own executable is still never offered.
  - A card row read `left behind · 3.2 GB` under a "Left behind" heading with nothing to show it can be pressed; it now ends in what a click does (`3.2 GB · Stop`, `still running · Force stop`). The native rows' second line is the evidence alone (with the class word after it the line ended in `· l…`), and the CLI says a listed leftover's class word once (`detached, 79 h`, not `detached · detached, 79 h`).
  - The sheet called `origin unknown` a reason nobody is waiting. For a big or a detached leftover it now says that the panel cannot tell whether anything still needs it; "why nobody seems to be waiting" is kept for a leftover with a reason (its session ended, its folder is gone).
  - Session and tool tooltips read "over 12 processs" since phase 0 (`themes._plural`).
  - Added `tests/test_capacity_stop_e2e.py`: the app's handlers, the real worker and the real engine over a synthetic table with a recording killer. A click to one `SIGTERM` for the root, a "no" on either sheet that sends nothing, the default layout's pill, a process that ignores the stop and is force stopped leaves first, a pid reused between the row and the click, and Stop all limited to the proven. 34 planted bugs across the joined build, each killed by its own test.
  - Answered an independent review (five readers on another model, each finding checked by a verifier: 1 blocking, 5 should-fix, 7 optional, 5 refuted). **Blocking: a Force stop ended every process under a leftover's top, and only the top had been through the never row**, so a detached runner with `claude -p` workers under it would have taken live sessions down. `REFUSAL_IN_USE_BELOW` (`CapacityEngine._in_use_below`): a tree with a live Claude Code session, a process on a terminal or a shared daemon anywhere under it is refused whole, in the pass that lists and in the fresh verdict before a signal; an app's own executable under it does not count (a test runner's headless browsers). Also: the `capacity:big` notification keys on `Leftover.heavy`, the engine's 1 GB line with its 90% hold for every class (the bare floor notified again on each swing of a tree at the line); `_read_origin` reads an `XPC_SERVICE_NAME` that gave no answer twice more, 50 ms apart, before the answer is used (one failed read cached a launchd job as "unknown" and offered it; a second review round found that retries left for later passes did not help a command, which judges and signals in the same instant); `bswap capacity stop` writes its reason with `_cap_leftover_why`; the README no longer lists a Claude Code CLI as a possible leftover; `capacity_stop.could_not_finish()` and `themes.capacity_name` replace a retyped sentence and a private name used across modules; and the session-root case of the CLI test, which a living parent made unable to fail, now has launchd as the seat's parent.
  - Run on this Mac against throwaway processes the harnesses started themselves: the worker's two commands with the real killer (a plain process ended by a Stop; one that ignores `SIGTERM` read "still running" five seconds later and was ended with its child by a Force stop), and `bswap capacity stop` (a bare pid, a wrong start time, no terminal, `--yes`, and again after it was gone).

## 2026-12-04 — Menu Rebuild Memory Leak Fix: a String Crosses to Objective-C Once

- **Every menu rebuild left its strings behind (`bridge.py`, `card_base.py`, `render.py`, `app.py`, `tests/test_bridge.py`):**
  - Found the cause of the panel's slow growth (about 23 MB an hour in a running panel: 91.9 MB at 09:43 to 209.4 MB at 14:49 on 2026-12-04, after the window-list fix below): PyObjC keeps a Python `str` for the life of the process when the SAME object is passed to Objective-C a second time before the autorelease pool drains. The callee does not have to keep it: two calls to `NSString.stringWithString_` with one `str` leak it. Reproduced without AppKit on PyObjC 11.1, 12.2.2, 13.0 and 13.1 (Python 3.13): one 4,000-character string added to an `NSMutableArray` twice leaves 4.2 KB behind each time; added once, or as two equal strings, or with the pool drained in between, it leaves nothing.
  - A rebuild did that to about 245 strings in the default layout: a block's tooltip went to its view and to its menu item, its label was measured, used as the item's title and set as the accessibility label, a native row's text was measured and then set as title and tooltip, and a section header's title built two items. Present since the card layouts of 2026-09-25.
  - Added `bridge.ns()`: an `NSString` built from the text's UTF-8 bytes, which cross as a C buffer with no proxy, so the Python string never crosses and the result can be handed over any number of times. Used in `Pen._astr()` (every text that is measured and then drawn), `fit_menu_title()`, `apply_native_title()`, `BlockView.viewForBlock_width_()`, `menu_items_for()`, `render.set_tooltip()`, `render._SectionHeader`, the attributed titles of `render.py` and the tooltips set in `app.py`.
  - Measured in a fresh process, growth per rebuild of the whole menu from one rich snapshot: 150 KB before in the default layout and 13 to 20 KB in the others; 0.0 to 0.3 KB after in all six (second half of 1,000 rebuilds each). Bridged strings left per rebuild, read from the heap: 245 before, 0 after.
  - Added `tests/test_bridge.py`: the helper, a block's tooltip and label, a text that is measured and then a title and a tooltip, a section header, drawing, and every layout rebuilt forty times with Python's own allocation count held under 8 per rebuild (1 to 2 with the fix; 247 before in the default layout). Those six tests fail on the tree before the fix. A seventh reads the source: with that snapshot eight of the call sites cross once, so taking `ns()` away from one of them moved no measurement (eight planted bugs survived). `test_every_text_set_on_a_native_object_goes_through_ns_or_is_written_in_place` requires `ns(...)` or a text written in place at every `setToolTip_`, `setAccessibilityLabel_`, `initWithString_attributes_` and `initWithString_` call in `app.py`, `card_base.py` and `render.py`.

## 2026-12-04 — Capacity (phase 0): How Full This Mac Is — Engine, Menu, `bswap capacity`, Doctor & Self Check

- **`bswap capacity [sessions|tools|why] [--json]` (`bswap_cli.py`, `tests/test_capacity_cli.py`):**
  - Added `_cmd_capacity` (aliases `cap`, `machine`): how full this Mac is, who holds the memory, and how many more Claude Code sessions fit. It samples in its own process with `capacity.collect_once` over the fleet rows from `fleet.collect(active_slot=None)`, guarded as `bswap doctor` guards it, and the stored settings (`_capacity_settings()`): no cache file, no call to the running panel, no file written.
  - The human output leads with the headline (`_capacity_headline()`: the token, the state word, the reason), then the machine, sessions by footprint with their three largest children, AI tools, other heavy apps, the busiest processes, runaways and notes. `sessions` and `tools` print their part alone; `why` prints the headroom arithmetic line by line (available = free + purgeable + file-backed; minus `capacity_reserve_gb`; divided by the median session, or the default when none is running; rounded down) and says so if its own sum ever differs from the engine's figure. The parts come from the very host sample the engine used (`_HostRecordingTable`), so they add up.
  - `--json` prints `_CAPACITY_JSON_KEYS` (`ok`, `stale`, `sampled_at`, `token`, `machine`, `headroom`, `per_session_bytes`, `state`, `states`, `reason`, `sessions`, `tools`, `other_apps`, `top_cpu`, `runaways`, `self_footprint_bytes`, `arithmetic`, `notes`), documented in `bswap capacity --help`. Sizes are bytes; a process is a label and a place, never an argv or a path. With `"ok": false` every figure is `null` and every list empty: the 550 MB default and the `calm` state of an unread pass are not printed as measurements. A failed pass names the exception's type only. `runaways` is `null` with a note, and the human output says "Not measured here": growth needs minutes of history, which a single sample does not have, so the running panel is what watches for it. `self_footprint_bytes` is the running panel's own footprint (`null` when none runs): `_capacity_sample()` names the pid that holds `widget.lock` to the engine (`collect_once(self_pid=...)`), so the command is never taken for the panel itself.
  - Registered in `_dispatch_command`, `_ALL_KNOWN_COMMANDS` (so `bswap capcity` gets the did-you-mean hint instead of a passthrough), `_COMPLETION_SUBCOMMANDS` and the grouped `bswap help`. `bswap sessions` still runs the Preserved-Thinking diagnostic.
- **`bswap doctor` section 5 "Machine" & the Mission Control `Capacity` submenu (`bswap_cli.py`):**
  - `_capacity_machine_view()` takes one quick `collect_once` pass (`passes=1`, no half-second CPU window: the section prints no CPU share, and the TUI recounts on every Doctor keypress) over the doctor's fleet rows. The running panel's own footprint is that snapshot's `self_footprint` (`_capacity_panel_reading()`: the pid in the flock-held `widget.lock` found by `_probe_lock_pid()`; "not running" when no panel holds the lock), the same figure the panel's self check compares with its cap. Text output gains section 5 (headline, memory wanted against RAM, swap, the largest holder, the panel's footprint); `--json` gains a `machine` key.
  - `_capacity_issues()` adds doctor issues for the critical state, a panel above `capacity_self_cap_mb` (binary MB), and any runaway the snapshot carries; a single sample never carries one, so in practice the doctor reports the first two. Soft states and an unread pass add none, and `capacity_enabled: false` switches the section off.
  - The TUI's own counter (`_doctor_entries`) adds the same `_capacity_issues()` count and a `Machine:` row, so the two cannot disagree. Added a `[M] Capacity · this Mac…` root entry, `Binding("M", "open_capacity")`, `_capacity_entries()` (rows from `_capacity_menu_entries()`), and the `belkins-capacity` / `capacity-refresh` actions.
  - Under `CC_USAGE_WIDGET_NO_REVEAL=1` Capacity reads no live process unless `BELKINS_TEST_CAPACITY=1` (`_capacity_live_reads_allowed()`), so the existing doctor tests never sample the developer's Mac.
- **Process table and engine (`procs.py`, `capacity.py`, `tests/test_capacity_contract.py`, `tests/test_capacity_engine.py`):**
  - Added `procs.py`: the process table and the host's memory read in-process through `libproc` and `sysctl` (`LibprocTable`, `HostSample`, the `ProcTable` protocol and `StaticTable` for fixtures). No `ps`, no child process; memory is `ri_phys_footprint`, never the resident size.
  - Added `capacity.py`: `CapacityEngine`, `CapacityMonitor`, `collect_once()` and the frozen `CapacitySnapshot` model. Attribution goes by process tree first (a session root, a tool's main executable, a launchd job label read from `XPC_SERVICE_NAME`), so Codex inside another app's bundle is one group and a tool's own browser is the tool's.
  - Headroom is `floor((free + purgeable + file-backed - capacity_reserve_gb) / median session)`. The five states (`few_left`, `swapping`, `critical`, `heat`, `cpu`) each have a window to be raised and a looser one to clear, so a Mac that sits at warning pressure for an hour stays calm.
  - Runaway rules over a bounded ring per large process: `fast` (a gigabyte inside a minute at 80% CPU), `stuck` (a developer tool of 2 GB at 80% CPU or more for two minutes with launchd as its parent) and `slow` (300 MB an hour for two hours). Everything the engine remembers is pruned when a process exits.
  - `label_for()` shows a process as its program and, for a runtime, what it runs (`node vitest`, `python3 -c`). It reads a runtime's arguments by its grammar and never shows inline code, the value of an option, free text or a title written over `argv[0]`.
- **Worker job, notifications and the self check (`app.py`, `notify.py`, `__main__.py`, `contracts.py`, `wake.py`, `tests/test_capacity_worker.py`):**
  - Added the capacity job to `BackgroundWorker` (`_run_capacity_job()`, `_CMD_REFRESH_CAPACITY`, the `capacity` wake scope), paced by `capacity_interval_seconds` and switched off by `capacity_enabled`.
  - Publish rule: `CapacitySnapshot.urgent_key()` (a reading gained or lost, the state, an alarm) publishes at once; a change of figures alone is stored and drawn by the next publish any job makes, or after `CAPACITY_FIGURES_MAX_AGE_SECONDS` (300 s). In a five-minute sample 29 of 30 ten-second passes changed a rounded figure, and every publish rebuilds the whole menu.
  - Added `SCOPE_CAPACITY` and `_capacity_conditions()` to `notify.py`: `capacity:critical`, `capacity:runaway:<pid>:<start>`, `capacity:self`, and the soft states only with `capacity_notify_soft_states`. A failed pass neither sends nor releases the ledger.
  - Self check: above `capacity_self_cap_mb` for three passes, the panel runs its normal shutdown and leaves with `SELF_RESTART_EXIT_STATUS` (75) so launchd (`KeepAlive {SuccessfulExit: false}`) starts it again; a normal quit still exits 0. Loop guard with no state file: `__main__._restarted_for_cap()` reads launchd's last exit code once, and a process whose predecessor left with 75 holds its own trip until `SELF_RESTART_MIN_UPTIME_SECONDS` (six hours) of uptime, with one standing problem line meanwhile (removed when the panel is under its cap again). An answer from launchd that cannot be read counts as a restart already spent (`EXIT_UNREADABLE`: the guard fails closed). A person's Quit and a self-restart never take each other's exit status (`shutdown(exit_status=...)`).
  - Added the settings `capacity_enabled`, `capacity_interval_seconds`, `capacity_reserve_gb`, `capacity_notify_left`, `capacity_notifications_enabled`, `capacity_notify_soft_states` and `capacity_self_cap_mb`, and `UiSnapshot.capacity`.
- **Menu (`themes/__init__.py`, `themes/belkins.py`, `themes/apple.py`, `themes/dense.py`, `themes/cards.py`, `app.py`, `tests/test_capacity_ui.py`):**
  - Added `themes.capacity_view()`: one text model (`CapacityView`, `CapacityRow`) built from the snapshot alone, so no two layouts can disagree on a figure. A failed pass draws its note and no figure.
  - Belkins: a 36 pt Hub strip (`_hub_capacity_strip_block()`), the Hub staying inside its 760 pt budget. An alarm takes the holders' place on the strip and the pill reads `runaway` or `over cap`.
  - Apple, Dense and Cards: a `Mac` row in the common tail whose submenu is the whole list, and a block of their own (`CapacityView.card_rows()`) only while something needs a person. With their tail those menus measure 843, 624 and 865 pt on the rich test fixture, and a full section added about 500 pt on a working Mac.
  - Glance and Classic: `_capacity_items()`. Added an `Open Activity Monitor` action that honours `CC_USAGE_WIDGET_NO_REVEAL`.
- **Tests (`tests/test_capacity_cli.py`):** the human output and every subcommand, the `why` arithmetic with literal figures, the JSON schema key by key under all three aliases, a canary planted in an argv, a folder and an environment that reaches neither stdout nor stderr (with a control that the folder's own name does print), `ok=False` printing its note and no figure, `--help`, exit 2 on an unknown option, the typo hint, the doctor's section and its three issues (the 1,024 MB cap in binary units, read from the settings), the doctor and TUI counters agreeing, the submenu rows, and the test-mode gate. `procs.StaticTable` fixtures only; no live process is read or signalled.

## 2026-12-04 — Menu-Bar Memory Leak Fix

- **Title-Fit Probe No Longer Leaks the Window List (`menubar.py`, `tests/test_regressions.py`):**
  - Fixed a native leak in `menubar._window_list()`, present since the 2026-09-30 title-fit fallback: `CGWindowListCopyWindowInfo` was bound through `objc.loadBundleFunctions` with the bare `(name, signature)` pair, so PyObjC never released the owned (+1) array a Core Foundation *Copy* function returns. `_check_title_fits()` calls it once per `TITLE_FIT_CHECK_SECONDS` (`2.0`), and every call left the whole window list behind: about 320 KB per call with 757 windows. A widget up 21 h 37 min measured 9,015 MB of physical footprint against the README's 55–85 MB; 8,786 MB of it was compressed, so `ps` RSS showed only about 170–230 MB.
  - The binding now declares `{"retval": {"already_cfretained": True}}` (`_WINDOW_LIST_SPEC`). Measured in a fresh process with the runtime interpreter: 300 calls grew the footprint by 93.8 MB before the fix and by 0.0 MB after it, and 3,000 calls after it stayed flat.
  - Added `test_window_list_is_bound_as_an_owned_copy_result` (the binding metadata, with stub `objc`/`Foundation` modules) and `test_window_list_result_carries_one_reference_fewer_than_a_bare_binding` (the real window server, against a deliberately bare control binding).

## 2026-11-30 — Belkins Usage Panel v1.4.0: Live Wake, Mission Control CLI/TUI, UI Excellence, Engine Reliability & Ops Hardening

- **Fleet-Wide Scoped-Exhaustion `5h/7d` Autoswitch Fallback (`accounts.py`, `bswap_cli.py`, `tests/test_scoped_fallback_autoswitch.py`):**
  - Fixed autoswitch stalling on `AllExhaustedEvent` when a per-model scoped window (such as `Fable`) hits `100%` across every switchable seat while substantial `5h`/`7d` general-pool capacity remains for Opus/Sonnet/Haiku: `SwapAccountSource.evaluate_autoswitch()` now detects fleet-wide scoped exhaustion (`fleet_exhausted_scoped_models()` / `_resolve_scoped_fallback()`, including a post-escalation boundary-tick retry), transparently falls back to `5h`/`7d` proactive and at-limit rotation (preserving Fable Guard, Thinking Guard, manual grace, cooldowns, and normal 30s cadence), and automatically restores full `model="all"` switching the instant any seat's scoped window resets or drops below `100%`.
  - Added two-pass general-pool fallback (`allow_scoped_fallback=True`) to `harvest_best_slot()`, `SwapAccountSource.switch_best()`, `bswap best`, `bswap claude`, and `bswap fix-thinking`, and expired-window awareness to `_slot_is_healthy_for_session()`.
- **Live `<250ms` `SIGUSR1` Wake Protocol, Anti-Clobber State, Atomic Restores & Unicode Notifications (`wake.py`, `__main__.py`, `state.py`, `belkins_game.py`, `statebackup.py`, `notify.py`, `accounts.py`, `app.py`):**
  - Added race-free, zero-CPU-idle `wake.py` (`WakeSignalListener`, `notify_widget_wake()`, `read_wake_scopes()`, `wake_file_path()`, `WAKE_FILE_NAME = ".widget_wake.json"`, `VALID_WAKE_SCOPES = {"accounts", "codex", "antigravity", "settings", "game", "update", "all"}`) using `flock`-verified `widget.lock` probing (never signaling stale PIDs) and CPython's `signal.set_wakeup_fd` self-pipe.
  - Wired `_start_wake_listener()` and clean `WakeSignalListener.stop()` shutdown in `__main__.py`, enforced `0o600` on `widget.lock` in `acquire_single_instance_lock()`, and widened `_TMP_ORPHAN_RE` to sweep `.update_check*.tmp*`, `.widget_wake*.tmp*`, `.belkins_shop*.tmp*`, `belkins_shop.tmp`, and stale `belkins_claude_relogin*.command` files.
  - Added `SettingsStore.reload_if_changed()` (`(st_ino, st_mtime_ns, st_size)` stat key) and `0o600` mode clamping in `state.py`, `WIDGET_HOME`-aware external reload (`_shop_stat_key()`) and `mkstemp` `0o600` atomic writes in `belkins_game.py`, `_atomic_copy_file()` `0o600` restores in `statebackup.py`, and `SwapAccountSource.invalidate_min_interval()` in `accounts.py` so explicit external `"accounts"` wakes bypass the 5 s refresh floor without forcing a full network poll.
  - Fixed `MacSender._try_osascript` in `notify.py` to pass notification text via `osascript` `on run argv` (eliminating `-2741` AppleScript syntax errors on Unicode `·`, `…`, `⚠`, `↺`, `⚡`) and added symlink rejection in `load_telegram_credentials()`.
- **Menu-Bar UI Excellence, 2-Sub-Tab Settings Studio, WCAG AA & Action Parity (`app.py`, `themes/belkins.py`, `themes/__init__.py`, `themes/cards.py`, `themes/apple.py`, `themes/dense.py`):**
  - Wired `_CMD_EXTERNAL_WAKE`, `CCUsageWidgetApp.trigger_external_wake(scopes)`, and coalesced main-queue repaints (`_schedule_main_repaint()`), deferred `rebuild_menu()` during active `NSMenu` tracking (`_is_menu_tracking()`), reloaded `SettingsStore.reload_if_changed()` inside `_merge_settings()`, unfroze `_read_autoswitch_strategy()`, hardened `_launch_update_app()` with launchd-safe `PATH` and `WIDGET_HOME/logs/widget.log` capture, hardened `_write_claude_relogin_command()` (`0o700` `O_EXCL|O_NOFOLLOW`, single-branch binary check, wake hook, self-delete), added cross-slot rate-limit filtering + post-switch dedup, delegated `_reset_clock_epoch()` to `resets.parse_reset_epoch`, and ranked fresh over stale targets in `_switch_targets()`.
  - Split Belkins `Settings` into a compact 2-sub-tab Control Center (**`Display`** | **`Engine & Updates`**, `<= 534pt`) exposing `update_check_enabled`, `title_show_antigravity`, `title_show_next_unlock`, `codex_autoswitch_enabled`, `expiring_quota_alert_enabled`, and `global_hotkeys_enabled`; tightened `Hub` **`Luxury`** height (`<= 703pt`); clamped Settings header feedback pills (auto-cleared on tab switch); locked the `AGY` status strip to a fixed `16.5pt` height; delivered per-slot/per-account clickable attention parity on `Claude` and `Codex` tabs (zero raw `cswap` leak, Codex `codex_new_login`); verified WCAG 2.1 AA (`>= 4.5:1`) contrast across Obsidian Dark and Pearl Alabaster Light (including `ORG SHIFTED` critical pills); added date-aware AGY sunset/retired pills (`Sunsetting today` / `Retired Nov 30`), synced Thinking Guard tooltips (`<= 90s`, `91.5%`/`88%`), active strategy header pills, Hub `P<tier>` badges, keyboard/VoiceOver segmented cycling, and `Open Command Center` footer alignment.
  - Added typed `claude_relogin` on `ThemeActions`, `update_ready` rows in `tail_rows()` for non-Belkins themes, `(?:b|c)swap` chip detection in `cards.py`, and `P<tier>` / `LAPSED` indicators across Cards, Apple, and Dense themes.
- **Mission Control `bswap` CLI/TUI, Native `bswap bar`, Codex Parity & Self-Healing `bswap doctor` (`bswap_cli.py`, `codex_login.py`):**
  - Wired live `<250ms` `SIGUSR1` wakes (`_notify_panel_wake()`) across all mutating CLI & TUI commands and `codex_login.py` browser login/adopt scripts.
  - Replaced external `usagebar` delegation with native `bswap bar` (`status [--json]`, `on`/`start`, `off`/`stop`, `restart`, `reload`, `refresh`, `logs [-n N] [-f]`, `open`, `check-update`), added on-the-fly `bswap dashboard [--no-open] [--path <file>]`, and upgraded `bswap status [--json]` to report unified Claude + `codex`, `antigravity`, `reset_radar`, `panel`, and `policy` (preserves upstream Claude JSON; zero ANSI/emails/secrets in Belkins-added sections).
  - Upgraded the interactive `bswap` TUI (`BelkinsDashboardScreen`, `BelkinsAccountsPanel`, `BelkinsSectionHeader`, `BelkinsMenuItem`, `BelkinsHudPanel`, `BelkinsWatchScreen`) with non-selectable `FLEET` / `PANEL & TOOLS` / `ACCOUNTS` section headers, aligned `[key]` shortcut column (`s`/`w`/`c`/`a`/`u`/`g`/`d`/`p`/`o`/`U`/`v`/`q`), clean deduplicated action wording, a dedicated `Cyber-Forge` submenu, `cswap -> bswap` rebranding in live account rows, update-ready HUD badges, and Codex + AGY watch rows.
  - Added first-class `bswap codex` parity (`list|status|switch|login|add|enable|disable|alias|adopt|best|probe|probe-refresh|link`), `bswap completions [zsh|bash|fish]`, `bswap uninstall [--purge-data]`, launchd-safe `bswap update` (`_resolve_tool_bin()` for `uv`/`pipx`, subprocess timeouts, `rumps` + `AppKit` check, full repo tarball sync, launcher/`run.sh`/`0o600` plist refresh + `bootout`/`bootstrap` reload on drift), and expanded idempotent `bswap doctor [--fix] [--json] [--strict]` (plist `0o600`/drift/TCC/env checks, rival `com.claude-swap.menubar.plist` bootout, `0o600`/`0o700` state/key/Codex perms, temp orphan sweep, Codex 401/settled `new-*` adoption, AGY key check, `claude-swap < 1.3.0` notice, `rumps`/`AppKit` venv repair, and `shlex.quote` + `uv tool dir` in `_cmd_shim`).
- **Core Engine Reliability, Concurrency, Sunset Dates, Pricing & Security (`accounts.py`, `codex_accounts.py`, `antigravity.py`, `contracts.py`, `fleet.py`, `history.py`, `attribution.py`, `indexer.py`, `codex_indexer.py`, `pricing.py`, `resets.py`):**
  - Hardened `codex_accounts.py` with `flock`-serialized `.codex_accounts.json.lock` (`_file_lock()`), `set_codex_enabled()`, `rename_codex_alias()`, `soonest_reset_at_after()`, a 4xx refresh circuit-breaker, and path-traversal/symlink rejection in `safe_switch_codex_auth()` and `CredentialStore.read()`.
  - Hardened `accounts.py` with `_claude_config_lock_ctx()` + symlink checks on `~/.claude.json` credit-cache clearing and `_sync_cached_policy()`, and filtered expired windows in `AccountRow.max_pct` (`contracts.py`).
  - Hardened `antigravity.py` with date-aware sunset classification (`_parse_iso_date()`), expired quota bucket filtering (`_bucket_is_expired()`), symlink rejection on `gemini_api_key.json`, `shlex.quote` + resolved Python 3.12+ (`_resolve_hook_python()`) in `statusline_hook_snippet()`, and `mkstemp` `0o600` atomic writes.
  - Added tail-based `detect_jsonl_owner_org()` in `fleet.py`, `_sanitize_quota_alias()` + read-only `_connect()` + `0o600` exports in `history.py`, `mkstemp` `0o600` atomic writes in `attribution.py` / `indexer.py` / `codex_indexer.py`, and OpenAI `gpt-6.2-astra` & `gpt-6.2-sol` rates in `pricing.py`.
- **Offline HTML Command Center Polish (`dashboard.py`):**
  - Rebranded to **`Belkins Usage Panel — Command Center`**, added sticky `<nav class="toc" aria-label="Dashboard sections">`, WCAG AA contrast + `role="img"` / `aria-label` accessibility on SVG charts and meters, `@media print` stylesheet, date-aware Antigravity sunset/retired badges (`Sunsetting today` / `Retired`), and `mkstemp` `0o600` atomic writes.
- **Installer, Uninstaller & Packaging Hardening (`install.sh`, `uninstall.sh`, `package.sh`, `.gitignore`):**
  - Hardened `install.sh` to resolve `uv` + `uv tool dir`, require Python `>= 3.12`, auto-repair `claude-swap` venvs missing `rumps`, export `PYTHONSAFEPATH=1` in launchers/shims/AGY hook (preventing CWD package shadowing), write `0o600` XML-escaped plists atomically via `plistlib.dump()`, lock `logs/` to `0o700`, safely quote paths containing spaces/quotes/`&`/`<`, and warn on TCC folders (`Desktop`/`Documents`/`Downloads`) or missing `~/.local/bin` on `$PATH`.
  - Hardened `uninstall.sh` to remove runtime caches, shims, `*.command`, `.widget_wake.json`, `.codex_accounts.json.lock`, and `*.tmp*` while preserving credentials, `history.sqlite*`, and `backup-state-*/` by default (with opt-in `--purge-data`), and fixed launcher path matching for quoted/`$HOME` scripts.
  - Updated `package.sh` to derive default `VERSION` from `contracts.WIDGET_VERSION` (`1.4.0`) and run the expanded `LEAK_GUARD_REGEX` during `--dry-run` as well as archive builds, and updated `.gitignore` for `shims/`, `*.command`, `.widget_wake.json`, and `.codex_accounts.json.lock`.
- **Canonical Version Contracts, Cached Updater Core & `claude-swap v1.3.0` Compatibility (`contracts.py`, `updater.py`, `bswap_cli.py`, `accounts.py`, `notify.py`):**
  - Added canonical branding and version contracts in `contracts.py`: `APP_BRAND` (`"Belkins Usage Panel"`), `WIDGET_VERSION` (`"1.4.0"`), `APP_REPO` (`"Belkins/belkins-usage-bar"`), `UPDATE_CHECK_PATH` (`update_check.json`, overridden via `CC_USAGE_WIDGET_UPDATE_CHECK`), `UPDATE_CHECK_TTL_SECONDS` (`21_600.0`, 6h), `UPDATE_CHECK_FAILURE_TTL_SECONDS` (`1_800.0`, 30m), and `SETTINGS_DEFAULTS["update_check_enabled"] = True`.
  - Added stdlib-only, offline-safe `updater.py` (`UpdateInfo`, `UpdateMonitor`, `check_for_updates()`, `clear_update_cache()`, `format_cli_update_notice()`, `format_ui_update_headline()`, `update_info_to_dict()`, `parse_semver()`, `normalize_version()`, `is_newer_version()`) unifying GitHub Releases (`https://api.github.com/repos/Belkins/belkins-usage-bar/releases/latest`) with read-only `~/.claude-swap-backup/cache/update_check.json` inspection and public PyPI fallback (`https://pypi.org/pypi/claude-swap/json`), persisted atomically to `0o600` `update_check.json` with `BELKINS_MOCK_UPDATE_VERSION` preview and `BELKINS_UPDATE_CHECK` opt-out.
  - Added `SCOPE_UPDATE` (`"update"`) and `_update_available_conditions()` in `notify.py`, `bswap version [--json]` (`--version`, `-V`), `sanitize_cswap_output()`, typo hints (`difflib.get_close_matches()`), non-disruptive scratch-profile `bswap login [slot]`, dynamic `40%` 5h threshold floor on `claude-swap 1.3+`, `settings.local.json` overlay & 0-byte support, `_TESTED_CLAUDE_SWAP_PREFIX` through `"1.3."`, public `claude_swap.oauth.window_reset_passed` & `claude_swap.switcher.sentinel_note`, and expired-window guards across `accounts.py`.

## 2026-11-27 — Antigravity Tab & Gemini Models Availability + claude-swap v1.2.0 Sync

- **Antigravity & Gemini Models Provider, Contracts & Reset Radar (`antigravity.py`, `contracts.py`, `resets.py`):**
  - Added read-only `AntigravityMonitor` (`antigravity.py`) tracking local Antigravity App/IDE/CLI versions, 24h local activity, GCP Gemini operational health (`https://status.cloud.google.com/incidents.json`), optional live Gemini Developer API (`x-goog-api-key` header only, `0o600` `gemini_api_key.json`), optional CLI `statusLine` quota buckets (`antigravity_statusline.json`), and a curated plan-aware model availability matrix (`Gemini` + `Partner` models across `auto`, `free`, `pro`, `ultra`, `enterprise`).
  - Added Antigravity settings defaults/clamping (`antigravity_enabled`, `antigravity_plan`, `antigravity_poll_interval_seconds`, `title_show_antigravity`), fork-free `contracts.spawn_run()` (delegating to `claude_swap.spawn` or Darwin `posix_spawn`), and `AccountRow` v1.2 fields (`login_expires_at`, `plan_expired`, `priority`, `per_account_threshold`).
  - Extended `resets.build_fleet_reset_radar(..., antigravity=...)` to include `"antigravity"` quota bucket reset timelines and filter lapsed (`plan_expired`) Claude seats cleanly.
- **Weighted 7-Tab Belkins UI, `AGY` Tab, Hub Strip & v1.2 Badges (`themes/belkins.py`, `themes/__init__.py`, `app.py`):**
  - Upgraded the Belkins tab bar to 7 weighted tabs at `W=360` (`Hub`, `Claude`, `Codex`, `AGY`, `Evo`, `Vault`, `Settings`) with a Sapphire-Blue `AGY` tab displaying plan/probe mode (`Catalog`, `Live API`, `Live API+CLI`, `CLI Live`, `StatusLine`), surfaces & 24h local activity, GCP health, live quota gauges, `Gemini` / `All + Partner` model matrix, local-catalog setup hint, and quick actions (`Open App`, `Refresh`, `Copy Key Cmd`, `Copy Hook Cmd`).
  - Added a `36pt` Hub Antigravity summary strip across all 4 Hub views (`Luxury`, `Detailed`, `Bento`, `Studio`) routing directly to `AGY`, opt-in `title_show_antigravity` (`✦G4` / `✦G4!`, off by default), Settings controls (`AGY: ON/OFF`, 5-segment `AGY PLAN`, 4-segment `STRATEGY` picker), and Claude Party `P<tier>`, `LAPSED`, and `re-login in Xd/Xh` (`<= 7d`) badges.
  - Wired `AntigravityMonitor` into `BackgroundWorker` (zero I/O when disabled), forwarded `antigravity=` into `build_fleet_reset_radar()` and `build_dashboard()`, and moved subprocess helpers to fork-free `contracts.spawn_run()`.
- **Offline HTML Dashboard Section (`dashboard.py`):**
  - Added an offline, zero-network **Antigravity & Gemini Models** section to `dashboard.html` (omitted when disabled/`None`) displaying surfaces, 24h activity, GCP health, live quota buckets, model availability matrix, and Reset Radar `antigravity` events.
- **`claude-swap v1.2.0` (+ `1.3b1` Forward-Compat) Adapter, Infra & Alerts (`accounts.py`, `notify.py`, `fleet.py`, `__main__.py`, `install.sh`):**
  - Expanded `_TESTED_CLAUDE_SWAP_PREFIX` through `1.2.`, classified `oauth_not_allowed_for_organization` and `tls-cert` (consulting upstream `ERROR_NOTES`), added dynamic `supported_autoswitch_strategies()` / `read_autoswitch_strategy()` / `set_autoswitch_strategy()` / `cached_autoswitch_strategy()` and `read_account_priorities()` / `set_account_priority()` (`0..1000` or unset), preferred live `subscription_plan` with Ultra & `plan_expired` Fable Guard rules, added `settings.local.json` / `settings_write_path` / `(st_ino, st_mtime_ns, st_size)` cache keys, dynamic `SETTING_SPECS` threshold floor, and `no-verified-target` handling.
  - Added LaunchAgent proxy/CA/profile env forwarding in `install.sh` (`0o600`, XML-escaped), fork-free `spawn_run` adoption in `__main__.py`/`fleet.py`/`notify.py`, and ledger-deduped Claude login-expiring (`<= 24h`) and plan-expired/lapsed alerts in `notify.py`.
- **Antigravity & `claude-swap v1.2` CLI Upgrades (`bswap_cli.py`):**
  - Added `bswap agy [status|models|key|hook] [--all] [--plan ...] [--live] [--json]` (aliases `antigravity`, `gemini`), `bswap status` 1-line Antigravity summary, `bswap priority [slot] [0..1000|--unset]` (alias `prio`), all 4 `bswap strategy` options (`best`, `weekly-first`, `consume-first`, `priority-consume-first`), `bswap claude --no-share-history` passthrough, and 5 new `bswap doctor` v1.2 diagnostics (`history-conflicts/`, `tls-cert` & `oauth_not_allowed_for_organization`, `setup-token` probe hints, `claude-swap < 1.2.0` upgrade hint, and `priority-consume-first` all-0 tier warning).

## 2026-11-21 — Unified Fleet Reset Radar, Banked Codex Reset Credits & 7-Day Capacity Forecast

- **Pure Zero-I/O Fleet Reset Radar Engine (`resets.py`):**
  - Added `build_fleet_reset_radar()` (`ResetEvent`, `ResetCreditAccount`, `ResetCreditsSummary`, `FleetCapacitySummary`, `FleetRecommendation`, `FleetResetRadar`) as the canonical stdlib-only domain layer computing unified Claude (`5h`, `7d`, `Fable`/`Opus`/`Sonnet`) and Codex (`5h`, `7d`) reset timelines, banked reset-credit balances (`total_available`, `live_available`, `total_usable`), effective fleet capacity equivalents, and privacy-safe advisor recommendations (`use_reset_credit`, `burn_perishable`, `unlock_soon`, `relogin_capacity`, `healthy`).
- **Menu-Bar Fleet Reset Radar Card, Next-Unlock Chip & Smart Alerts (`themes/belkins.py`, `app.py`, `contracts.py`, `notify.py`):**
  - Added an interactive **Fleet Reset Radar** card in Belkins `Hub` (compact + click-to-expand with next unlocks, perishable quota highlights, advisor insight, and banked Codex reset credits) plus banked Codex reset-credit pills (`↺ USE N×` / `↺ N×`) and per-row reset countdown clocks (`↺ 4d`, `Capped · 3h`) on the `Claude` and `Codex` party tabs.
  - Added opt-in `title_show_next_unlock` (`🔓3h` / `🔓45m` menu-bar token when a capped Fable/Codex seat unlocks within 24h, off by default) and `reset_imminent_alert_enabled` (default on) for ledger-deduped imminent-unlock (`<= 15m`) and high-usage Codex reset-credit (`>= 90%` with banked credits) alerts.
- **HTML Dashboard Fleet Reset Timeline & 7-Day Capacity Forecast (`dashboard.py`):**
  - Added a **Fleet Reset Timeline & Capacity Forecast** section to the local Belkins HTML dashboard with KPI cards, banked reset-credit summary, advisor callouts, and an interactive inline 7-day SVG swimlane timeline showing Claude & Codex unlock/perishable milestones with HTML-escaped, email-free labels.
- **Unified `bswap resets [--json]` CLI & TUI Integration (`bswap_cli.py`):**
  - Added `bswap resets [--json]` (also accessible from `bswap status`, `bswap doctor`, `bswap watch`, and the interactive `bswap` TUI) displaying live Claude + Codex reset countdowns, banked Codex reset credits, aggregate fleet capacity, and actionable recommendations with zero raw email or credential exposure.

## 2026-11-20 — Fable Guard, Earlier Proactive Fable Rotation & Manual-Switch Protection

- **Fable Guard — Exclude Non-Fable Team/Pro Seats from Auto-Rotation (`accounts.py`, `app.py`, `themes/belkins.py`, `contracts.py`):**
  - Detects accounts without an included `Fable` weekly allowance (e.g. `claude_team` / `default_raven` seats where Fable 5.2 fails with `requires usage credits` and permanently latches running Claude Code sessions in memory until restart).
  - Wraps `AutoSwitchEngine` in `_FableGuardSwitcher` (`belkins_fable_guard`, default `ON`), excluding non-Fable seats from automatic rotation, `Switch to best now` / `⚡ Best`, `bswap best`, and ready room counts while keeping explicit manual clicks working for Sonnet/Opus.
  - Marks non-Fable seats with a `NO FABLE` pill in the Belkins party list, points `NEXT` at the highest-headroom Fable-capable seat, suppresses hazardous `Restore #N` buttons pointing back to non-Fable seats, and adds a `Fable: ON/OFF` toggle in Settings.
- **Earlier Proactive Fable Rotation, 90s Thinking-Guard Hold Cap & Anti-Fight Grace Window (`accounts.py`, `bswap_cli.py`):**
  - Tightened default proactive Fable/weekly threshold to `88%`, `intervalSeconds` to `30s`, `cooldownSeconds` to `120s`, and Preserved-Thinking Guard busy ceilings (`91.5%` for 1 busy session, `90.0%` for 2, `88.0%` for 4+) with a hard `90s` max hold timeout so multi-agent Fable 5.2 bursts rotate with ~10–12% runway remaining and never hit 100% mid-turn.
  - Added a `180s` manual-switch grace window so clicking a slot manually is never immediately overridden 3 seconds later by proactive auto-switch (still bypassed on `>= 99%` at-limit failover).
  - Clears stale `cachedExtraUsageDisabledReason` from `~/.claude.json` on switches onto healthy seats.
- **EWMA Fable Burn Velocity/ETA, Predictive Pre-Switching & Hardened Fable-Safe Rotation (`accounts.py`, `fleet.py`):**
  - Tracks per-slot EWMA Fable burn velocity (`%/min`) and ETA to 100% (handling resets, drops, and idle gaps cleanly), shrinking the proactive Fable threshold and Thinking Guard hold ceiling under rapid burn and releasing holds early on `>= 3%` Fable jumps.
  - Adds `notify_local_limit_hit()` reactive failover wakeup, hardens `_FableGuardSwitcher` and store-refreshed `switch_best` (same-org + perishable-quota + Fable Guard), fsyncs `0o600` atomic stale credit-cache clearing, and adds 16 KiB tail-only `detect_session_interruptions()` for latched-session detection.
- **Real-Time Limit-Hit Wakeup, `⚡ LATCHED` / `Copy Resume` UX & Deduped Alerts (`app.py`, `themes/belkins.py`, `notify.py`):**
  - Wakes failover immediately (deduped per `(pid, session_id)`) when local sessions hit a rate or credit limit, renders `⚡ LATCHED` badges with one-click `Copy Resume` pills in Active Sessions, surfaces Fable burn ETA tooltips (`<= 240m`) and rapid-burn captions (`<= 45m`), keeps Hub standby & Bento switchers aligned with `belkins_fable_guard`, and fires deduped latched-session and rapid-burn notifications.
- **`bswap doctor [--fix]` & `bswap fable-guard [on|off|status]` (`bswap_cli.py`):**
  - Added `bswap doctor [--fix]` to audit and auto-heal auto-switch policy, Fable Guard, Fleet Fable readiness, latched sessions (`claude --resume`), stale `~/.claude.json` credit caches, and LaunchAgent status, plus `bswap fable-guard [on|off|status]` and Fable-safe session isolation in `bswap claude` / `bswap best` / `bswap sessions` / `bswap shim`.

## 2026-11-16 — Per-Model (Fable) Auto-Switch, Stale Busy-Session Filter & macOS 26 Menu-Bar Fix

- **Per-Model (`Fable` / `Opus` / `Sonnet`) Auto-Switch & Safe Proactive Buffer (`accounts.py`, `bswap_cli.py`):**
  - Auto-seeds `autoswitch.model = "all"` on live `claude-swap` installations when unconfigured (`None`), ensuring per-model weekly windows such as `Fable` always trigger proactive rotation, urgent polling, and `Switch to best now` target selection without overriding explicit user choices.
  - Migrates legacy `weeklyThreshold >= 98%` down to `92.0%` (leaving an 8% proactive Fable buffer so running `claude` sessions pick up refreshed Keychain credentials before hitting the 100% wall) and caps multi-hour `cooldownSeconds >= 1800s` to `300.0s`.
  - Wakes `evaluate_autoswitch()` immediately on `refresh()` whenever the active slot hits `>= 99%` on `5h`, `7d`, or any scoped model window.
  - Added `bswap model [all|Fable|off]` and extended `bswap threshold [5h_pct] [weekly_pct]` CLI commands.
- **Stale `"busy"` Session Filter in Turn-Boundary Guard (`accounts.py`):**
  - `_fresh_busy_session_count()` ignores lingering `status == "busy"` session records in `~/.claude/sessions/*.json` whose `statusUpdatedAt` / `updatedAt` is older than 5 minutes (caused by open background shells or subagents after a turn ends), preventing stuck Thinking Guard holds, and releases immediately at `>= 98%`.
- **macOS 26 (Tahoe) Menu-Bar Visibility & Notch Migration (`menubar.py`, `app.py`, `__main__.py`):**
  - Matched `win.frame()` directly against layer-25 strip windows (`10..60 pt` height) in `CGWindowListCopyWindowInfo(0, 0)` instead of trusting out-of-process `Control Centre` proxy `occlusionState()`, eliminating false-positive escalations to icon-only mode.
  - Migrated legacy `NSStatusItem Preferred Position Item-0 >= 1800` out from behind the MacBook camera notch to `250.0` while preserving user `⌘`-dragged positions.

## 2026-11-11 — Accuracy, Smart Fleet Rotation, Turn-Boundary Guard, ROI Forensics & Resilience

- **Pricing, Multi-Root Indexing & Attribution (`pricing.py`, `state.py`, `indexer.py`, `codex_indexer.py`, `attribution.py`, `audit.py`):**
  - Added `claude-fable-5-2` (`Fable 5.2`) published rate (\$8 / \$40 / \$0.20 cache read per MTok) and display formatting.
  - Preserved `inode == 0` incremental tombstones across `scan_state.json` round-trips (`raw_ino is not None`), preventing redundant re-scans of skipped files.
  - Extended Claude and Codex indexers + daily self-audit to discover transcripts across `claude-swap` per-account profile directories, `CLAUDE_CONFIG_DIR`, `codex-accounts/*/sessions`, and `CODEX_HOME`, with bounded memory guard (`MAX_TRANSCRIPT_LINE_BYTES = 8 MiB`) on oversized single-line tool payloads.
  - Captured `session_meta` workspace `cwd` and primary 5-hour Codex rate-limit windows (`five_hour_pct`, `five_hour_resets_at`) in `codex_indexer.py`.
  - Collapsed git worktree paths (`/.claude/worktrees/...`, `/.worktrees/...`, `/worktrees/...`) onto canonical repository names and windowed `top_projects()` over `days` (`1..30`) instead of `today` only.
- **History Quota Samples, Live Project Repricing & Subscription ROI (`history.py`, `dashboard.py`, `bswap_cli.py`):**
  - Added append-only 15-minute `quota_samples` table (`SCHEMA_VERSION == 2` preserved, no `DELETE`/`DROP`/`TRUNCATE`) for measured 7-day **Hours at the wall**.
  - Added **Subscription ROI** (`monthly_subscription_usd` + seat auto-estimation), **Prompt-cache efficiency** SVG breakdown, and live `DEFAULT_PRICING` 7d/30d/90d repricing in the **By project** dashboard table.
  - Added `bswap roi`, `bswap shim [on|off|status]`, `bswap threshold`, `bswap strategy`, and `bswap unpin` CLI commands.
- **Turn-Boundary Thinking Guard, Perishable-Quota Harvester & Safe Codex Switching (`accounts.py`, `codex_accounts.py`, `codex_login.py`, `fleet.py`):**
  - Fixed `belkins_thinking_guard` to inspect live cached `AccountRow` windows (`five_hour_pct`, `seven_day_pct`, `scoped_windows`), skip `disabled` / sentinel-quarantined slots, and arm a **deferred turn-boundary handoff** (`_handoff_armed`) that switches automatically once busy Claude sessions go idle.
  - Upgraded `pick_best_slot` and `bswap best` with **Same-Organization Affinity** (preserving Anthropic extended thinking blocks) and **Perishable-Quota Harvesting** (spending down healthy seats whose 7-day reset is `< 48h` away).
  - Eliminated false external-switch warnings after `bswap` switches via `.bswap_last_switch.json`, hardened `fleet.py` against OS PID reuse (`pid_matches_record`) while surfacing `org_shifted` + `owner_slot`, fixed `codex_login` unique `order` allocation + stale `new-*` directory cleanup, and added `safe_switch_codex_auth` (syncing CLI-rotated tokens back to `codex-accounts/<id>/auth.json` and backing up untracked logins) plus opt-in `codex_autoswitch_enabled`.
- **Menu-Bar Resilience, Belkins Passives, Dynamic Notifications & Opt-In Controls (`menubar.py`, `app.py`, `belkins_game.py`, `themes/belkins.py`, `notify.py`):**
  - Fixed `menubar.py` multi-monitor negative-X bounds checks, eliminated `ImportError` log spam in `_companion_sprite_icon`, and upgraded notch handling to **two-tier compaction** (`full` → `compact` → `icon-only`) with 60s self-healing recovery and compact alert badges (`!`).
  - Wired real gameplay passives across all 8 Cyber-Forms, added `cache_master` / `wall_guard` moods, fixed Trophy #8 (`Flawless Rotator`), added **Slim Hero Mode** (`belkins_slim_hero`), `[⚡ Best]` / `[⚡ Auto 85% ▾]` controls, and `[Restore #N]` / `[Pin #N]` remedies on `⚠ ORG SHIFTED` sessions.
  - Added dynamic `notify.json` reload, standing `ALERT_ALL_EXHAUSTED` / `ALERT_UNMANAGED_LOGIN` notifications, opt-in 12h **Use-It-Or-Lose-It** expiring-quota alerts (`expiring_quota_alert_enabled`), opt-in 2-way Telegram commands (`telegram_commands_enabled`), and opt-in global hotkeys (`⌃⌥U` / `⌃⌥B`, `global_hotkeys_enabled`).

## 2026-10-26 — Belkins Minimalist Luxury v7, 4 Hub Views, Game Icon & Interactive Settings

- **Minimalist Luxury UI (`cc_usage_widget/themes/belkins.py`):**
  - Expanded card margins (`12pt`), corner radii (`14pt`), and inter-card vertical spacing (`8pt`) with adaptive **Obsidian Dark** (`#111622`) and **Pearl Alabaster Light** (`#F5F6FA` canvas / `#FFFFFF` cards) palettes.
  - Simplified the Companion Hero header to three calm elements (`Belkins Prime  Lv.89`, `Apex Sovereign · ✦ 12.7K`, and a `178pt` gold XP bar) alongside a hexagonal game medallion and controller badge.
  - Streamlined the `Hub` tab into a minimalist Party Showcase: 1-line headers (`✦ Claude · 3/9` + `[⚡ Auto 85%]`), recessed active account panel (`45% free` + `5.5pt` stamina bar + concise window summary), top 2 ready standby accounts (`● callowayrupert NEXT  100% free`), and a 2-pill bottom telemetry strip (`⚡ Today  $388` and `✦ 30d  $58.1K`).
  - Redesigned `Claude` and `Codex` party tabs with single-line `30pt` standby rows, inline `⏸` / `▶ Enable` slot controls, a collapsed 1-line re-login summary (`4 need re-login · main, dmitry, sm +1  [bswap add]`), and a clean workspace-only `Active Sessions` card.
- **4 Switchable Hub Views & Interactive Settings (`Settings` tab):**
  - Added `belkins_hub_view` (`Luxury`, `Detailed`, `Bento`, `Studio`) and `menu_theme` (`Belkins ⚡`, `Cards`, `Apple`, `Dense`, `Classic`) pickers directly inside the `Settings` tab and bottom dock.
  - Added immediate optimistic UI state updates (`_LIVE_SETTINGS`, `_LIVE_AUTOSWITCH`), explicit `✓` active indicators on all segmented bars, and `ON` / `OFF` badges on all toggle chips.
- **Game Controller Menu-Bar Icon (`cc_usage_widget/menubar.py`):**
  - Added vector `gamecontroller.fill` (`"sprite"`) as the default menu-bar status icon (`16×16pt` template image).

## 2026-09-30 — Switching: a new login is never lost, a click lands on its slot

A `/login` into an account the pool did not hold (a new Team seat) left
claude-swap with no active slot. Its engine then refuses to act, and it says
so in a quiet tick that also cleared any standing alert: auto-switch sat
paused with nothing on screen, and the next click on another account parked
the login in `cswap unclaimed`, from which nothing restores it. It happened
twice in one afternoon.

- **Not in the pool:** while Claude Code is signed in to such a login, a
  standing alert names it (`pat@example.com (Acme) isn't in the pool: auto-switch
  is paused …`, title `⚠ not in pool`, shown with auto-switch on or off), and
  the menu offers **Add to pool: …** under Switch account. It runs
  claude-swap's own `cswap add` on the worker thread, with upstream's checks: a
  credential that is not the named account is refused, and the refusal reason
  is shown.
- **Clicks switch by slot number.** A row's alias falls back to its email's
  local part, so two slots of one login submitted the same name; claude-swap
  refused it and the fallback picked the first slot so named, and the click
  landed on the other subscription. The menu now submits the slot, a name that
  fits two slots never resolves to one, and the log reads `manual → 6 (team)`.
- Claude's own plan slugs are spelled by rule (`claude_max_5x` → Max 5x,
  `claude_pro` → Pro), and the HTML dashboard shows the display name instead of
  the raw slug. The active card's name gives way to its plan, so a long alias
  no longer cuts `personal` / `corporate`.

## 2026-09-30 — One login, two subscriptions; every reset time on a row

One email can hold a personal Max org and a company Team org, and claude-swap
keeps each as its own slot. The menu showed them as two unrelated accounts, and
an account row showed one reset — the binding window's — so when the others
came back was only in **All windows & resets ▸**.

- In the Cards, Apple and Dense menus every Claude slot names its plan beside
  the name (`Max 20x`, `Team`; the Glance and Classic text menus do not), read
  from the login claude-swap stored for it (the slot's config backup:
  `organizationType`, plus the Max multiplier from `organizationRateLimitTier`).
  A slot with no readable backup shows no plan rather than a guessed one.
- A login that holds more than one slot says which subscription each is:
  `Max 20x · personal` on the active account, `corporate · pat@` in a row's
  caption (the same `name@` on both rows is the pairing), and the tooltip reads
  `same login as …` with the organisation. Apple and Dense show the plan and
  kind too.
- **Cards:** a row's caption lists every OTHER reset time, `5h 31% ↺ 18:29`. A
  window resetting at the minute already shown beside the bar (weekly Fable
  with weekly 7d) is not repeated, an idle 5-hour window has none, and an ended
  window's reset is past. The times join a row's existing caption line where
  one exists (on the 2026-09-30 live state the Cards menu kept its 1019 pt); a
  row that had no caption gains one line.
- Claude has no banked reset credits: its usage endpoint reports extra-usage
  credits only, so `↺ … reset credit` stays a Codex fact.

## 2026-09-30 — A shorter title that leads with the wall that binds

The title read `backup-account 37% C86% ⚠ 7d96% 0/4` (290 pt): the 5-hour 37%
that does not bind was bright, the 7-day 96% that does sat dimmed at the end,
and `0/4` — nowhere to switch — was the faintest thing in the bar. It now reads
`backup-a… 7d96% C86% ⚠ 0/4` (230 pt):

- At the switch threshold a non-5h binding window replaces the 5-hour figure,
  labelled (`7d`, `F`) with the figure in its severity colour; the fleet suffix
  no longer repeats it. Below the threshold the title is unchanged.
- The room count is orange when it is `0/N`, dimmed otherwise.
- Aliases longer than ten characters are cut to eight and `…` in the title
  only.

## 2026-09-30 — The menu-bar title falls back to compact when the bar is full

After a reboot the widget could be running and absent: the full title grows
with live alerts (288 pt with an expired login, a capped account, a banked
reset and an unpriced-model alert, against 165 pt on 2026-09-25), and a full,
notched menu bar silently drops an item that does not fit.

- Every 30 s the repaint tick asks the window server whether the status item is
  drawn (new `menubar.py`, CoreGraphics through `objc` — no new dependency).
  Two hidden readings while the bar itself is visible switch this run to the
  compact title (`V·C 100/100`, ~105 pt) and log it once. A fullscreen app or
  an auto-hidden bar gives no verdict and never triggers it.
- `title_compact` is not written; **Settings ▸ Title ▸ Compact** reads
  `— on for now: menu bar full` while the fallback is active, and the next
  start tries the full title again.

## 2026-09-25 — Native card themes: Cards (default), Apple, Dense

The dropdown is now drawn by native views instead of text lines. **Settings ▸
Theme** switches between three designs, applied immediately: **Cards**
(default), **Apple** and **Dense**; **Glance** and **Classic** stay available
as text layouts.

- Real rounded bars, SF Pro with SF Pro Rounded figures (monospaced digits), a
  fixed 360 pt width, hover highlight, click to switch (Claude rows), Log in
  again (dead Codex logins), tooltips and VoiceOver labels on every card.
- Colours chosen on a wallpaper-tinted menu, not a grey mock-up: information
  text never uses the faint system tertiary, empty bars show a visible neutral
  groove (a 0 % account no longer looks full), warning/critical text stays
  vivid and meets AA contrast, a dead window's figure is dimmed, and green is
  reserved for a usable reset credit.
- Cards: near-opaque neutral panels so the wallpaper cannot wash the content
  out; Needs attention carries an orange edge and copyable `cswap` chips; the
  Codex fleet facts get their own line instead of being cut off.
- More air throughout (card padding, row pitch, pauses between attention
  items), within a height that fits a 14" MacBook menu.
- New setting `menu_theme` (`cards` | `apple` | `dense` | `glance` |
  `classic`, default `cards`); a stored `menu_layout_classic: true` migrates to
  `classic`. Any drawing failure falls back to Glance for that rebuild.

## 2026-09-25 — Menu redesign (glance layout)

The dropdown now opens on a **Claude** card and a **Codex** card that answer,
in two lines each, which account you are on and how close it is to the window
that binds, whether Codex is usable and on which login, what needs you, and
whether a reset credit is usable right now. Then **Needs attention** (absent
when empty), **Claude**, **Codex**, activity and tools. Details in the README
under *Reading the menu*.

- One reset format everywhere in the new layout: `↺ 14:50` / `↺ Thu 20:25` /
  `↺ Oct 2 10:49` / `↺ overdue`. Plan names read `Pro` / `Business` (other plan
  strings are shown as sent).
- Native section headers, count badges, SF Symbols and tooltips on macOS 14+;
  plain text on older systems. The menu-bar title is coloured per part; its text
  is unchanged. Green is reserved for a usable reset credit.
- New settings: `menu_layout_classic` (off; **Settings ▸ Classic menu
  layout** restores the previous menu exactly, and is chosen automatically on a
  machine with no Claude accounts and no live Codex row), `title_merge_alerts`
  (off; one `⚠N` instead of `C⚠ ⚠`), `title_show_reset_credit` (on; `↺now`
  when the active capped Codex account can use a reset credit).
- `codex_accounts best` and the menu's `best:` line share one ranking.

## 2026-09-25 — Codex logins that stay alive, account forensics, cost data

On 2026-09-20 every stored Codex token expired and four rows sat on `relogin`
for five days without a word in the log. This push keeps logins alive, says so
loudly when one does die, gives you a one-click way back, and makes the Claude
account block explain itself instead of just colouring a number.

**Upgrading.** A `settings.json` that already stores
`"codex_refresh_enabled": false` keeps it until you flip it (**Settings ▸
Refresh Codex logins automatically**). The LaunchAgent's new 20 s quit grace
reaches a running agent only after the plist is rewritten and reloaded:
`./install.sh --launch-agent --reload` does both (bootout, wait, bootstrap).
On first start
`attribution.json` migrates to version 2 (see Cost below).

### Codex logins

- **Token refresh is on by default** (`codex_refresh_enabled: true`, was
  `false`), with a menu switch: **Settings ▸ Refresh Codex logins
  automatically**, shown while live Codex quota is on. Four guards come with
  it: the account `~/.codex` is logged in as is never refreshed (the last
  account a read named stays protected through a torn or missing file, and
  while an existing login file has never been readable nothing is refreshed);
  a refused refresh (`invalid_grant`, `refresh_token_reused` / `_expired` /
  `_invalidated`, flat or nested) is final - not retried on the next poll or
  after a restart, until the credential file changes; a file the Codex CLI
  rotated while our request was in flight is kept and ours is discarded; and no
  token is ever logged.
- **The ChatGPT app's own login speaks for its account.** For the account
  `~/.codex` is logged in as, the widget reads the app's fresher token from
  `~/.codex/auth.json` - read-only, never refreshed, never written, refused if
  anyone else can read the file - and the row says `via ChatGPT app login`. When
  the app rewrites its login, a standing `relogin` clears within one tick.
- **`relogin in 1d 4h` only when a refresh cannot happen.** While refresh is
  working the countdown stays away; a capped row keeps it.
- **Log in again / add an account from the menu.** A dead row (`relogin`,
  `credential unreadable`) says when and what - `token expired Sep 20 11:13 ·
  Log in again…` (or `token refused` / `last reading 5d ago`) - and a click
  writes a `0700` `codex-accounts/login-<time>.command` (paths only, no token,
  no email) that runs `codex login` into a fresh home and then
  `python -m cc_usage_widget.codex_login adopt --replace`. **Settings ▸ Codex
  accounts ▸ Add Codex account…** does the same for a new account. A login whose
  Terminal was closed is adopted on the next poll after a 30 s settle. `codex`
  is found on `PATH`, `/usr/local/bin`, `/opt/homebrew/bin` or inside the
  ChatGPT app.
- **The log says when a login dies and when it comes back**, once each:
  `codex <alias>: relogin (<reason>)` / `codex <alias>: recovered`. A steady
  `200` is logged once, then only on a change, a non-200 or a request over 3 s.
  Diagnostics show `last 200 5d ago` rather than a bare status.
- **Reset credits.** A row whose account holds a rate-limit reset credit that
  applies now leads with `↺ 1 reset credit usable now — use it in Codex`; one
  held but not applicable reads `reset credits: N (not usable now)`. The fleet
  heading adds `· 1 reset usable` / `· N resets banked`. An unknown count says
  nothing, never `0`. The endpoint's upsell object is ignored on purpose.

### Notifications

- A Codex login **within 24 h of expiring** while its row shows the countdown.
- A standing Codex `warn` (dead login, no access, offline) is **sent again once
  a day** while it stands; Claude sentinels are not repeated.
- Claude **extra-usage spend** crossing the threshold, and again at its limit.
- A model with **no published rate** reaching `unpriced_alert_min_tokens` in a
  day (default 1,000,000; `0` turns it off).
- A Codex **reset credit becoming usable** (`Codex reset available`).
- Every delivered notification logs `notify: sent <key>` - the key, never the
  wording.

### Claude accounts

- **A slot whose usage fetch keeps failing says why.** After three refusals
  (a `401`, a `429` or a network blip does not count) the slot reads
  `usage forbidden (HTTP 403) since <day> · <n> failed polls — …` with the
  `cswap add` / `cswap remove` remedy, and the title shows `⚠ 403`. The one
  `429` that counts is a standing one: after three failures with no good fetch
  for a day, the slot reads `usage refused for N days since <day> (last error
  HTTP 429, upstream backoff)` and the title shows `⚠ 429`, even in a widget
  started inside the backoff hour.
- **Account flips are classified.** A running Claude Code session rewriting
  `~/.claude.json` behind claude-swap's back is a *ghost flip*; three in an
  hour is a *login fight*, with remedies, and always badges `⚠ ghost`. A single
  ghost flip badges only when the slot it landed on is in trouble. A switch
  reverted before the next pass is reported (`switch →X reverted to Y`); a
  revert that claude-swap's log does not record is a ghost flip and counts
  toward a login fight. claude-swap's log is read tail-only (64 KB), and only when its mtime
  changes.
- **Extra-usage spend is shown as real money**: an `extra $used / $limit  N%`
  line under the account and `Real spend (extra usage) … · real, not notional`
  in the Cost section. A partial upstream entry shows nothing, never `$0`.
- **The title binds on the window auto-switch decides on** (the max of 5h, 7d
  and the scoped windows the engine's model list names), and leads the fleet
  suffix with it (`F90%`, `7d92%`) when it is not the 5-hour one. A window
  whose reset has passed never binds the title and never costs a room.
- **Disabled slots** are marked `disabled`, sort last in **Switch account** with
  `(disabled)`, and are never counted as room.
- **Expired windows are dim**: a window whose reset has passed drops its colour
  and `(!)`. A slot with a standing note draws dim bars, and its header carries
  the short note and its age (`⚠ relogin · last seen 3d ago`); the full remedy
  prose is printed once, in the alert line at the top. `(!)` now marks 100 %
  only (red still starts at 90 %).
- **Menu top cleanup.** An external flip onto a healthy slot no longer badges the
  title; the alert line is not repeated by the recent-switches block; the newest
  switch is one inline line with the rest under a **Recent switches** submenu,
  below the accounts.
- **A fleet line per scoped window**, directly under `Accounts`:
  `Fable 4/4 · next Tue 09:00` - enabled, switchable slots with room in that
  weekly window, and the soonest full one's reset. Behind
  `scoped_fleet_line_enabled` (on by default) and **Settings ▸ Fable fleet line**
  (`Model fleet line` when slots report several windows); off, the block is
  byte-for-byte the old one.

### Operations

- Stale `*.tmp` files older than 24 h at the top of the widget home (including
  `dashboard.html.tmp` and the `scan_state_dedup.json.tmp.*` orphans) are swept
  at start; a live writer's file and anything under `codex-accounts/` are left
  alone. A failed or interrupted state write no longer leaves a `.tmp` behind.
- An idle tick writes neither the scan state nor the dedup sidecar.
- A warning that repeats within an hour is logged once, then as
  `(repeated N times since HH:MM)`; `logs/widget.log` is trimmed to its newest
  half once a day past 5 MB, dropping `MallocStackLogging` noise.
- The LaunchAgent plist sets `ExitTimeOut` to 20 s, so launchd no longer
  SIGKILLs a quit during its 5 s worker grace.

### Cost

- **`gpt-6-luna` and `gpt-6-sol` are priced** (were `$0`; `gpt-6-luna` was
  already in use). Rates from developers.openai.com/api/docs/pricing, read
  2026-09-25: Luna $0.10 / cached $0.01 / cache writes $0.125 / out $0.50,
  Sol $2.00 / $0.20 / $2.50 / $10.00. Menu labels are the model names.
  `gpt-6-sol` is its own key and never folds into `gpt-5.6-sol`.
- **OpenAI cache writes bill at the published "Cache writes" column** instead of
  the input rate: `gpt-6-astra` $12.50 (was $10.00), `gpt-5.6-sol` $5.00,
  `gpt-5.6-terra` $2.50, `gpt-5.6-luna` $0.25. Rows whose page cell is `-`
  (`gpt-5.5`, `gpt-5.4`), `gpt-5.4-mini` (no such column) and Sol's pre-cut row
  keep the input rate. `gpt-5.5` is now verified on OpenAI's own page; the $4
  Sol rate is recorded as promotional, at least through 2026-11-21.
  Long-context turns are still priced at the short-context rate (stated, no
  threshold invented).
- **The audit line says how big a small drift was, and which way.** A drift
  under 5 % in either direction now reads `+1.0M tok (+1.0%)` /
  `-2.0M tok (-2.0%)` instead of `1.0x`, which six nightly repairs
  (2026-09-16..21) all logged. Larger drifts keep the `12.7x` multiplier.
- **Workflow swarms fold into the session that ran them, and each run has a
  cost.** Agents under `<session>/subagents/workflows/wf_<id>/` used to be
  session rows of their own (`agent-<id>`), so "today's top sessions" ranked
  anonymous agents. They now count toward their parent session, and a new
  menu block, `today's top workflow runs`, lists the dearest runs
  (`wf_<id> · <project>`, tokens, notional $). It appears only when a run
  exists today (the Cost section is otherwise unchanged, line for line) and
  sits behind the existing `cost_by_project_enabled` switch.
- **Dashboard: a `Workflow runs` table** - today's and yesterday's runs with
  their per-phase, per-model and dearest-agent split. Phases and agent labels
  are read from each run's `journal.jsonl` (read-only, cleaned, clamped to 40
  characters) and are never written to `attribution.json`.
- `attribution.json` is now version 2 (a new `workflows` dimension, per agent,
  kept for two days like the session rows). Loading a version-1 file folds its
  anonymous `agent-<id>` session rows into their parent session and workflow
  run, found by transcript file name alone (no transcript is opened); a row
  whose transcript is gone, or whose id sits under two parents, is kept under
  its own key and labelled `partial`. Retractions owed under the version-1
  scope follow the fold. Project totals are unaffected.

## Unreleased — Opus 5.5 and Fable 5.1 are priced

`claude-opus-5-5` and `claude-fable-5-1` were unknown models and cost `$0`,
because the suffix rule refuses to fold a point release into its predecessor.
Each now has its own row, menu label (`Opus 5.5`, `Fable 5.1`) and published
rates: Opus 5.5 $4 / $20, cache writes $5 (5m) and $8 (1h), cache read $0.20;
Fable 5.1 $10 / $50, cache writes by the standard multipliers, cache read $0.25.
Both cache-read prices are below the standard `0.1x`, so a row may now state its
own read rate (`_row(..., cache_read_usd=...)`); every other row is unchanged.
A point release with no row (`claude-opus-5-7`) is still unknown, never billed
at a neighbour's rate.

## Unreleased — live quota for every Codex account (SPEC-CODEX 6)

The Codex row was honest but anonymous: rollout transcripts carry no account id,
so its percentage could only describe whichever login happened to write them.
With four Codex logins — two of them the same email in two ChatGPT workspaces —
that row answered the wrong question and said nothing at all about the other
three. The widget now reads each account's quota from OpenAI directly, one row
per login, with the one the CLI is using marked `· active`.

**Off by default** (`codex_live_quota_enabled: false`). With it off, or with no
credential adopted, the menu is byte-for-byte what it was — that is the rollback
switch, and a Claude-only machine sees nothing new either way.

- **One row per account**, in your own order, from
  `GET chatgpt.com/backend-api/wham/usage` — the endpoint that reports the plan's
  limits without invoking a model, so a poll costs no quota. Each account is read
  every 5 min (60–3600 s), sequentially, ≥20 s apart, with ±15 % jitter derived
  from a hash of the account id rather than `random`.
- **Windows are identified by their width, never their position.** `604800` is
  the week, `18000` the 5-hour bucket, anything else renders under a label
  derived from the width. A named `additional_rate_limits` pool always renders as
  itself and never occupies the plan's own bar.
- **A sentinel replaces a number, never decorates one**: `relogin`, `no access`,
  `rate limited` (honouring `Retry-After` in both legal forms, clamped),
  `endpoint error`, `offline`, `awaiting first reading`, `credential unreadable`
  — coloured from a stable `attention_kind`, never from the wording. `offline`
  and `endpoint error` appear only after three consecutive failures, because a
  note that fires on the first blip is a note the eye learns to ignore.
- **Ageing has two steps**: past 15 min a reading shows its age; past 6 h its
  bars are **withheld** and the row keeps only its header and reason. A
  six-hour-old percentage of a five-hour window is not stale, it is wrong.
- **Never refreshes a token.** `exp` is decoded locally (no verification, display
  only): 48 h out the row says `relogin in 1d 4h`; once it passes, `relogin` and
  **no request is made**. Refresh stays gated behind a probe that has not run —
  whether two `codex login`s share a refresh-token family is unverified, and a
  wrong guess logs you out of the account you are coding in. (Changed later:
  refresh is now on by default, `codex_refresh_enabled`, behind the SPEC-CODEX
  6.4 guards; see the README's *Refreshing tokens*.)
- **`~/.codex` is read-only to us**: exactly one field, `tokens.account_id`, to
  mark the active row. A test asserts the file is byte- and mtime-identical
  after a full cycle. A credential file with any group or world bit is refused
  rather than used.
- **Scheduling is on wall time.** `time.monotonic()` on this Mac pauses while the
  lid is shut; the two clocks are compared every cycle, and a divergence larger
  than two intervals is treated as a wake that makes every account due — which is
  what rescues an account sitting in a 30-minute backoff computed before the lid
  closed.
- **Onboarding CLI** in its own process (never contends with the widget's
  flock): `python -m cc_usage_widget.codex_accounts adopt | list | probe`.
  `adopt` is offline, names each directory after the account its own token
  claims, and refuses a duplicate id with both paths.
- **Privacy**: the access token is read, used in one header and dropped — never
  logged, never persisted, never in a label, and not even in a `repr`.
  `tests/test_privacy.py` plants a canary as both `access_token` and
  `refresh_token`, runs a full cycle, and asserts it reaches no file, no log line
  and no rendered row — with a negative control that proves the check fails when
  a transport deliberately logs the header.

+37 tests in `tests/test_codex_accounts.py`, +3 in `tests/test_privacy.py`.

- **Review fixes before merge** (1 blocker, 3 major, 8 minor found by two
  adversarial reviewers): live rows no longer read `resets resets 15:46` (the
  reset field carries the bare clock; the renderer adds the word); a reading
  past 6 h stays in the menu as header + age note instead of vanishing; a
  `capped` plan keeps `C100%` in the title (the alarm glyph is for a warn/crit
  row with no figure); the poller thread is created only once the source is
  available, never at boot on a Claude-only machine; a warn sentinel withholds
  the bars while it stands; a fresh `codex login` clears a standing sentinel
  within one cycle; the sidecar forgets removed accounts; a 429 streak no
  longer turns the first 502 into `endpoint error`; an unusable 200 takes the
  endpoint ladder; two unnamed windows of one width get distinct labels; the
  connect budget actually reaches the transport; the window-label clamp no
  longer touches Claude rows. 217 tests (was 141), every new one proven to
  fail against the pre-fix tree.
- **Codex is priced through Astra now.** `gpt-6-astra` (OpenAI's flagship since
  2026-09-03, and the dominant model in this corpus by 2026-09-09 — roughly
  three Astra turns per Sol turn) was costing `$0` on the unknown-model path. Added at its official standard rate ($10 / $1 cached /
  $50 per Mtok). `gpt-5.6-sol` is split into its two real rates ($5/$0.50/$30
  verified 2026-08-17; $4/$0.40/$20 on OpenAI's page 2026-09-09), bounded at
  Astra's launch day with the uncertainty recorded in
  `pricing.OPENAI_SOL_RATE_CUT_DAY`.
- **Five cost tests had never run.** `tests/test_cost_math.py` kept its
  `__main__` block mid-file, so every test defined below it (the unpriced-floor
  pair and the gpt-5.5 pin) was skipped by the script runner: 14 ran, 19 exist.
  The block is now last; all 19 run.

## 2026-09-01 — switching & scaling pass (4 accounts at the 5h wall, 8 switches in 80 min)

Provoked by one evening: all four enabled accounts hit 5h = 100 % with staggered
resets, the engine switched eight times in eighty minutes, and the active login
flipped back 5→1 three times with no line anywhere — a running Claude Code
session refreshing account 1's token back into the shared default login while a
bare `cswap` TUI was also open. The widget could neither see nor say any of it.

- **External switches are detected and named.** The adapter compares the active
  slot tick to tick; a change it did not make (no engine event, no menu click)
  logs a WARNING, lands in the journal as `HH:MM active A→B (external)` and
  raises a standing `⚠ ext` verdict that only a widget-made switch retracts.
  A `no-viable-target` / `no-candidates` tick is now a standing `⚠ no target`
  instead of a DEBUG line that also cleared the alert.
- **Recent switches** block in the menu (last 5 journal lines, newest first,
  local `HH:MM`), a `last switch HH:MM (trigger) · cooldown Nm left` line read
  from claude-swap's own `autoswitch_state.json`, and the all-exhausted line's
  ISO-UTC reset re-expressed in local time (it was seven hours off the clock).
- **Rival actors** are re-scanned every 5 min (one `pgrep`), and the pattern now
  catches a bare `cswap` / `cswap tui|watch` (the TUI switches on a keypress and
  can host its own engine), not only `cswap auto|menubar`.
- **Sessions section**: every live Claude Code instance with its name, directory,
  status and the account it is spending — default-login sessions follow every
  switch, `cswap run` profile sessions are pinned. Each row can **pin its
  directory to an account** (`mappings.json`, written by claude-swap's own
  `MappingStore`, by identity not slot) for the next `cswap run --share-history`
  there; the menu says a pin never moves a running session, and warns that
  pinning to the current default login launches an unpinned session.
- **Title at the wall**: `main 100% ⛔ exhausted 0/4 · next 00:00` — rooms with
  headroom under the engine's own threshold, and the soonest 5h reset among the
  full ones (verbatim reset strings; a next-day reset is not a "next room").
  Budgeted so a full menu bar sheds the time first, then the count.
- **Switch UX**: one-click `Switch to best now` (claude-swap's `strategy="best"`
  pick, folding in the policy's per-model windows; upstream `warnings` reach the
  journal), and a `Switch account ▸` submenu sorted by headroom that shows
  `5h 100% ↺00:00 · 7d 20% · Fable 40% (at limit)` instead of the 5h pct alone.
- **Engine cadence**: the worker honours the engine's own due time instead of
  rounding it up to the 60 s UI tick; a between-tick switch publishes rows,
  verdict and journal together.

141 tests (was 80).

## 2026-08-25 — hardening pass (post 4-dimension audit)

Audit verdict: the switching engine is sound — every observed "bug" was a
display artifact or a designed behavior. Widget-side fixes:

- **Display honesty:** "100%" now reserved for windows truly >= 100; 99.x
  floors to 99% (the menu had contradicted a legitimate at-limit switch).
- **Cost floors:** window totals carry a `+` marker and an
  "unpriced at $0 (N tok/30d)" line when unpriced tokens are excluded;
  `WindowCost.unpriced_tokens` is the new plumbing. Added the missing
  gpt-5.5 price row ($5/$0.50/$30 per Mtok, three agreeing sources).
- **Manual switches** log INFO + WARN when the target carries a sentinel
  (the 15:06 switch onto a token-dead account left zero log lines).
- **Supervisor:** 6th worker death exits(1) for a clean launchd relaunch
  (was: silently paint stale data forever); restart budget heals after 1h.
- **Ops:** dated log stamps, ~5MB log bound, startup tmp-orphan sweep,
  all-exhausted WARNING deduped to episode+hourly, claude-swap version
  contract warning, run.sh interpreter guard, launchd ThrottleInterval=60.

61 tests (was 57).

## 1.0.4 — 2026-08-21

Provoked by a real 4-day incident: Codex hit its weekly cap, the vendor's client
then wrote only aborted stubs (`info: null`, and a new `rate_limits` shape with
`primary: null`), and the widget — correctly refusing to invent data — kept
showing the last real sample: "100% (!), resets Aug 20" for a day after Aug 20
had passed. The pipeline was right; the display was dishonest.

- A quota window whose reset instant has passed now renders as **overdue**, never
  as a live percentage with a `(!)`: the widget cannot know the current value, so
  it says so.
- A quota sample older than 2 hours shows its age, same idiom as account rows.
- Adversarially verified against clock edge cases: an indexer living across
  month boundaries and 30-day lookback aging counts every day correctly (a
  frozen-clock hypothesis was disproved by execution — regression-locked anyway).
- 4 new tests (57 total).

## 1.0.3 — 2026-08-17

Fixes found by running the release on simulated stranger machines (fake HOME, no
claude-swap, no corpora, stock-macOS Python) rather than only on the author's.

- **The archive had no top-level directory**, so `unzip` sprayed 22 entries into
  whatever folder the user was in and the README's own first command,
  `cd cc-usage-widget`, exited 1. The zip now contains one `cc-usage-widget/`
  folder, deliberately unversioned so the instruction stays correct every release.
- **`uninstall.sh` stopped every widget on the machine.** `pkill -f` is an argv
  substring match; it reached out of an isolated test environment and killed an
  unrelated running instance. It now reads the owning PID from `widget.lock` and
  verifies that process really belongs to this install.
- **`install.sh` could build a Python 3.9 venv** that byte-compiles cleanly and
  then dies at import. The `uv` path now fails loudly instead of falling back,
  and an existing venv is version-checked before being reused — the pin alone
  only guarded creation.
- **Missing claude-swap showed a raw `ModuleNotFoundError`** in the menu. It now
  reads: "claude-swap not installed - account features are off (cost tracking
  still works)".
- **`--dry-run` and `--help` wrote to global macOS user defaults.** Both are
  documented as read-only; the status-item position seed now runs only on a real
  launch.
- **State files were created world-readable (0644)**, including the one holding
  subscription usage. New files are 0600.
- `uninstall.sh` now removes `codex_scan_state.json` and
  `codex_scan_state_quota.json`, which it previously left behind.

## 1.0.1 — 2026-08-17

**Codex (OpenAI) support — the widget is now dual-vendor.**

Added
- **Codex subscription quota** in the menu: the weekly window read from the local
  rollout logs (`used_percent`, reset time, plan), rendered beside the Claude
  accounts. This is a real number from OpenAI about the plan you are consuming —
  it is the headline figure, not the dollars.
- Notional per-model Codex cost from `~/.codex/sessions`, priced from OpenAI's
  published table (`gpt-5.6-sol` / `-terra` / `-luna`, `gpt-5.4`, `gpt-5.4-mini`).
- Vendor labelling throughout; cost totals span both vendors.
- 20 new tests (51 total) covering the Codex-specific correctness traps.

Notes on correctness — each of these is a trap that produces a *plausible wrong
number* rather than an error, so each has a test that fails on the naive version:
- The model is not on the Codex usage record; it is announced separately, so
  attribution is stateful and must survive a scan resuming mid-file.
- `total_token_usage` is cumulative **and resets mid-session** — only per-turn
  `last_token_usage` is summed.
- `cached_input_tokens` is a **subset** of `input_tokens` (OpenAI reports these
  overlapping; Anthropic does not), so uncached is `input - cached`.
- `reasoning_output_tokens` is a subset of `output_tokens` and is not re-added.

Fixed
- A lost or deleted Codex scan-state file could wipe the **entire** shared rollup,
  destroying Claude history too. Recovery is now per-vendor.
- A source joining mid-session could be merged twice (exactly 2× counts).
- A rate-limit record carrying a plan but no window could blank the quota bar.
- An absent `~/.claude/projects` now degrades silently instead of showing a
  permanent error row (matters for Codex-only users).
- Packaging now uses an explicit allowlist plus a leak guard, so runtime state —
  including the file holding subscription usage — cannot be swept into a release.

Performance
- Scanning the two corpora alternates ticks, keeping the combined tick inside
  budget (median 34 ms → 19 ms). Each vendor keeps its own cadence.

Unpriced models (e.g. `gpt-5.5`, `codex-auto-review`) show their token counts at
`$0` and are surfaced by name. Prices are never guessed.

## 1.0.0 — 2026-08-17

Initial release. Claude Code only: per-account quota bars (5h / weekly /
per-model), reset times, pace warnings, click-to-switch, optional auto-switch via
claude-swap, and notional cost from local transcripts.
