# Changelog

## 2026-12-04 — v1.3.2: Menu Rebuild Memory Leak Fix

- **Every Menu Rebuild Left Its Strings Behind (`bridge.py`, `card_base.py`, `render.py`, `app.py`, `tests/test_bridge.py`):**
  - Fixed the panel's remaining slow growth after v1.3.1. It was found in a development build that grew about 23 MB an hour over five hours; on this tree one rebuild of the default layout left 94.6 KB behind (figures below). PyObjC keeps a Python `str` for the life of the process when the SAME object is passed to Objective-C a second time before the autorelease pool drains, whether or not the callee keeps it. Reproduced with Foundation alone on PyObjC 11.1, 12.2.2, 13.0 and 13.1 (Python 3.13): one 4,000-character string added to an `NSMutableArray` twice leaves 4.2 KB behind each time; added once, or as two equal strings, or with the pool drained in between, it leaves nothing.
  - A rebuild did that to every block: its tooltip went to its view and to its menu item, its label was measured, used as the item's title and set as the accessibility label, a native row's text was measured and then set as title and tooltip, and a section header's title built two items. Present since the card layouts of 2026-09-25.
  - Added `bridge.ns()`: an `NSString` built from the text's UTF-8 bytes, which cross as a C buffer with no proxy, so the Python string never crosses and the result can be handed over any number of times. Used in `Pen._astr()`, `fit_menu_title()`, `apply_native_title()`, `BlockView.viewForBlock_width_()`, `menu_items_for()`, `render.set_tooltip()`, `render._SectionHeader` and the attributed titles of `render.py`.
  - Measured in a fresh process on this tree, per rebuild of the whole menu (500 rebuilds after 100 to warm up, the Cards suite's snapshot): the default layout left 94.6 KB and 169 strings before and 0.8 KB and 0.1 after; Cards 7.7 KB and 17 before, 1.2 KB and 0.1 after; Glance 2.8 KB and 4 before, 1.7 KB and 0.1 after.
  - Added `tests/test_bridge.py`: the helper, a block's tooltip and label, a text that is measured and then a title and a tooltip, a section header, drawing, and every layout rebuilt forty times with Python's own allocation count held under 8 per rebuild. Those six tests fail without the fix. A seventh, `test_every_text_set_on_a_native_object_goes_through_ns_or_is_written_in_place`, reads the source: every `setToolTip_`, `setAccessibilityLabel_`, `initWithString_attributes_` and `initWithString_` call in `app.py`, `card_base.py` and `render.py` passes `ns(...)` or a text written in place, because a site whose text crosses once with the test's data moves no measurement when its `ns()` is taken away.
  - Update with `bswap update`. A panel that has been running for days holds the leaked memory until it restarts, which the update does.

## 2026-12-04 — v1.3.1: Menu-Bar Memory Leak Fix

- **Title-Fit Probe No Longer Leaks the Window List (`menubar.py`, `tests/test_regressions.py`):**
  - Fixed a native leak in `menubar._window_list()`, present since the 2026-09-30 title-fit fallback: `CGWindowListCopyWindowInfo` was bound through `objc.loadBundleFunctions` with the bare `(name, signature)` pair, so PyObjC never released the owned (+1) array a Core Foundation *Copy* function returns. `_check_title_fits()` calls it once per `TITLE_FIT_CHECK_SECONDS` (`2.0`), and every call left the whole window list behind: about 320 KB per call with 757 windows. A widget up 21 h 37 min measured 9,015 MB of physical footprint against the README's 55–85 MB; 8,786 MB of it was compressed, so `ps` RSS showed only about 170–230 MB.
  - The binding now declares `{"retval": {"already_cfretained": True}}` (`_WINDOW_LIST_SPEC`). Measured in a fresh process with the runtime interpreter: 300 calls grew the footprint by 93.8 MB before the fix and by 0.0 MB after it, and 3,000 calls after it stayed flat.
  - Added `test_window_list_is_bound_as_an_owned_copy_result` (the binding metadata, with stub `objc`/`Foundation` modules) and `test_window_list_result_carries_one_reference_fewer_than_a_bare_binding` (the real window server, against a deliberately bare control binding).
  - Update with `bswap update`. A panel that has been running for days holds the leaked memory until it restarts, which the update does.
- **Reset Radar CLI Tests No Longer Depend on the Date or the Hour (`tests/test_resets_cli.py`):**
  - `FIXED_NOW` was pinned to 2026-11-21, so `test_bswap_status_and_doctor_reset_radar_integration` failed on every later day; it is now today at 10:00 local. The radar engine also fell back to the wall clock where a caller passed no `now`, which made the same test pass only before 12:54 local time; `_isolated_env` now pins that clock too (`_PinnedClock`). Test-only: no shipped behaviour changes.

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
  wrong guess logs you out of the account you are coding in.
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
