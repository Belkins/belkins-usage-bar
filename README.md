<div align="center">

# Belkins Usage Panel

**How much of your AI coding subscriptions have you actually used?**

A macOS menu bar panel & CLI/TUI Mission Control (`bswap`) for Claude Code, Codex, and Google Antigravity — live quota bars, Gemini & Partner model availability, fleet reset radar,
and what your usage would cost at published API rates. Computed entirely on your
own machine.

[![tests](https://github.com/Belkins/belkins-usage-bar/actions/workflows/tests.yml/badge.svg)](https://github.com/Belkins/belkins-usage-bar/actions/workflows/tests.yml)
[![platform](https://img.shields.io/badge/platform-macOS%2013%2B-lightgrey)](#60-second-quickstart)
[![python](https://img.shields.io/badge/python-3.12%2B-blue)](#60-second-quickstart)
[![license](https://img.shields.io/badge/license-MIT-informational)](LICENSE)
[![no telemetry](https://img.shields.io/badge/telemetry-none-brightgreen)](#privacy)

</div>

---

```
▁▄█ $42/d                                    ← always visible in your menu bar
└─────────────────────────────────────────────────────────────────┐
  Auto-switch:      ON                                            │
  Cost tracking:    ON                                            │
                                                                  │
  Accounts                                                        │
  1  work (you@company.com)                                       │
     5h    ░░░░░░░░░░░░░░░░░░   0%                                │
     7d    █████████████▍░░░░  74%     resets Aug 21  (ahead)     │
     Opus  ██████████████████ 100% (!) resets Aug 21  (ahead)     │
  2  personal (you@gmail.com)                    ● active         │
     5h    ██████████▋░░░░░░░  59%     resets 14:50               │
     7d    ██▊░░░░░░░░░░░░░░░  15%     resets Aug 22               │
                                                                  │
  Codex (pro)                                                     │
     weekly ██████░░░░░░░░░░░  34%     resets Aug 20              │
                                                                  │
  Cost (notional, API list prices)                                │
    Today        $41.98                                           │
    Last 7d     $310.20   ($44.31/day avg)                        │
    Last 30d  $1,284.55                                           │
    ── by model ─────────────────────────                         │
    Opus 5        61.0M tok    $31.10                             │
    gpt-5.6-sol   44.2M tok    $10.88                             │
└──────────────────────────────────────────────────────────────────┘
```

## Why

Subscription plans hide the two numbers you actually need: **how close to the
wall am I**, and **which account still has room**. This puts both in the menu
bar, for both tools, and adds a burn-rate figure so you can see a heavy week
coming before it lands.

## What it does

**Claude Code** — every account's 5-hour, weekly, and per-model quota windows as
bars, with real reset times and an *ahead of pace* warning when you're burning
faster than the window refills. Click any account to switch to it. Optional
auto-switch moves you off an account before it hits the wall.
*Account features need [claude-swap](https://github.com/realiti4/claude-swap) (tested through `v1.5.0`, including non-disruptive scratch-profile `bswap login [slot]`, `settings.local.json` overlays, `40%` 5h threshold floor, expired-window guards, priority tiers, all 4 rotation strategies, Ultra/lapsed plan detection, and corporate proxy/CA forwarding); everything else works without it.*

**Codex** — your weekly subscription quota, read from the local rollout logs.
Optionally, one live row **per Codex account** — see below.

**Antigravity & Gemini Models** — read-only tracking of local Antigravity App/IDE/CLI versions, 24h local activity, GCP Gemini health, optional CLI statusLine quota buckets, and a plan-aware Gemini + Partner model availability matrix (`AGY` tab, `dashboard.html`, and `bswap agy`).

**Both** — notional per-model cost, computed by scanning your own transcripts,
and a [notification](#notifications) the moment an account crosses 85 %, hits the
wall, or comes back — once per transition, macOS and optionally Telegram.

## 60-Second Quickstart

Requires macOS 13+ and [uv](https://docs.astral.sh/uv/) (recommended) or Python 3.12+.

```bash
# 1. Install the underlying Claude account runtime with menu-bar extras (recommended)
uv tool install "claude-swap[menubar]"

# 2. Clone Belkins Usage Panel into ~/.claude/cc-usage-widget and run the installer
git clone https://github.com/Belkins/belkins-usage-bar.git ~/.claude/cc-usage-widget
cd ~/.claude/cc-usage-widget
./install.sh --launch-agent --reload   # sets up run.sh, ~/.local/bin/{bswap,belkins}, 0600 LaunchAgent & starts panel

# 3. Ensure ~/.local/bin is on your PATH (install.sh prints this if missing)
export PATH="$HOME/.local/bin:$PATH"

# 4. Day-1 commands (every CLI/TUI change wakes the running panel in <250ms)
bswap setup           # One-command onboarding: prints the plan, then asks (shims, hooks, memory gate, /handoff, weekly-first & Fable Guard)
bswap                 # Interactive Mission Control TUI (Fleet, Panel & Policy, Vault, Boss Raid)
bswap status          # Unified Claude + Codex + Reset Radar + Antigravity + Panel status (--json supported)
bswap login           # Non-disruptive scratch-profile Claude account sign-in (claude-swap v1.3+)
bswap resets          # Unified Claude + Codex + Antigravity Fleet Reset Radar (--json supported)
bswap agy             # Antigravity & Gemini Models availability, 0600 API key & CLI hook
bswap doctor --fix    # Self-heal LaunchAgent/plist 0600, state perms, temp orphans, policy & rival actors
bswap update          # Pull latest Belkins Usage Panel, upgrade runtime, refresh launchers & reload
```

#### One-Command Onboarding (Individual & Belkins Team Rollout)

Run `bswap setup` after `./install.sh` to preview or apply the recommended protection stack in one idempotent step:

```bash
bswap setup                                # In a terminal: print the planned changes, then ask before changing anything
bswap setup --dry-run                      # Preview readiness checklist & planned actions (no writes; --json supported)
bswap setup --apply                        # Apply the recommended set without asking: shims, hooks, memory gate, /handoff, weekly-first & Fable Guard
bswap setup --apply --strategy consume-first  # Override auto-switch strategy (weekly-first | consume-first | best | priority-consume-first)
bswap setup --apply --no-memory-gate       # Skip installing the memory gate (a gate already installed stays in place)
bswap setup --apply --with-codex-auto      # Also turn on Codex auto-switch (optional; --no-codex-auto turns it off)
bswap setup --apply --skip-runtime-update  # Leave the claude-swap runtime as it is
bswap setup --apply --with-dialog-off      # Opt into account_dialog_off (only applies on Claude Code >= 2.1.337; prints caveat)
```

In a terminal, a plain `bswap setup` first prints `Planned changes:`, one line per change, and changes nothing before you answer. It then asks `Apply N recommended setup change(s) now? [Y/n]`: Enter, `y` or `yes` applies them, N leaves out Codex auto-switch and the runtime upgrade, and the question is skipped when N is 0; a no changes nothing and asks nothing more. After that it asks `Also turn on Codex auto-switch? The panel then replaces the Codex login (~/.codex/auth.json) by itself when a seat fills. [y/N]` when Codex auto-switch is off and no Codex flag was given, and `Also upgrade the account runtime now (uv tool upgrade claude-swap, a network download)? [y/N]` when the installed claude-swap is older than 1.5.0; for these two only `y` or `yes` means yes. A `--with-codex-auto` or `--no-codex-auto` typed on the command line stands in for the second question. Outside a terminal, and with `--json` alone, `bswap setup` only previews, as `--dry-run` does.

`bswap setup --apply` (or `--yes`) applies the recommended set without a question, and also upgrades claude-swap with `uv tool upgrade claude-swap` (or pipx), a network download, when the installed version is older than 1.5.0, unless `--skip-runtime-update` is given. It changes Codex auto-switch only when `--with-codex-auto` or `--no-codex-auto` is given: Codex auto-switch is optional, is not one of the recommended protections, and is off by default. The `bswap` menu's `Apply recommended setup` entry runs `bswap setup --apply --skip-runtime-update` in one click, with no question.

What it changes on your Mac: it adds the compaction hooks and the memory gate to `~/.claude/settings.json` and keeps your own hooks there (a `PreToolUse` entry of your own whose command names `agent_memory_gate.py` counts as the gate already installed and is left as it is); it installs the `/handoff` skill and leaves a custom one untouched (SHA-256 checked); it sets claude-swap's `autoswitch.strategy` to `weekly-first`, replacing whatever strategy was set, unless `--strategy` names another; it turns `belkins_fable_guard` back on if it was off; and it removes `cachedExtraUsageDisabledReason` from `~/.claude.json` (or the Claude config file claude-swap points at) whenever the key is present, whatever its value, unless that file is a symlink, rewriting it (re-indented) with every other key kept. Every run, the dry run included, also runs `claude --version` (and `claude-swap --version` when the runtime cannot be imported) and reads your accounts through claude-swap, which may fetch fresh usage over the network when its own cache is due. It lists any Claude/Codex seats needing browser re-login (slot/alias only, zero emails), inspects Codex's memory-gate trust status **read-only** (never writes `~/.codex/config.toml`), wakes the running panel on every run that applies (`--apply` or a yes), and prints a **Before → After** readiness table.

Before its first edit of `~/.claude/settings.json`, the hook code saves a copy beside it (`settings.json.belkins.bak` for the compaction hooks, `settings.json.belkins-gate.bak` for the memory gate, both mode `0600`), and it holds a lock file, `.settings.json.belkins.lock`, in the same folder while it edits. A `settings.json` it cannot parse, a lock another `bswap` holds, or a file that keeps changing while it edits makes it stop with an error and write nothing to `settings.json`.

The readiness score counts six recommended protections: CLI shims, compaction hooks, the memory gate, the `/handoff` skill, the `weekly-first` strategy and Fable Guard; any other strategy counts as missing. `bswap setup`, `bswap doctor` (text and `--json`), the `bswap` menu's `Guided setup`, the readiness line in the Belkins layout's Settings and the Command Center dashboard all show this one score, and the panel and the dashboard say `All protections active` only when all six are on; when some are missing, `bswap doctor` says `Run 'bswap setup' to enable N recommended protections` (`protection` when N is 1). The shim item wants both the `claude` and the `codex` shim, on every one of these surfaces. Codex auto-switch never counts toward the score: `bswap setup`, `bswap doctor` and the menu show it on a line of its own marked optional, the dashboard as a `Codex Auto (optional)` badge, and the panel keeps its own `CdxAuto` switch.

> **Note:** Do not install `--launch-agent` inside macOS TCC-protected folders (`~/Desktop`, `~/Documents`, `~/Downloads`) — launchd can fail with exit `126`. Use `~/.claude/cc-usage-widget`.

### Updating & Uninstalling Belkins Usage Panel

Check your installed **Belkins Usage Panel** and runtime versions anytime:

```bash
bswap version          # e.g. Belkins Usage Panel v1.7.0 (runtime v1.5.0)
bswap --version        # or: bswap -V
bswap version --json   # structured JSON (never prints update notices on stderr)
```

Update the app, upgrade the underlying `claude-swap` runtime (resolving `uv`/`pipx` even under launchd's minimal `PATH` and automatically verifying/repairing `rumps` + `AppKit`), byte-compile, refresh `run.sh` / `~/.local/bin/{bswap,belkins}` / `0o600` LaunchAgent plist, clear `update_check.json`, and reload the menu-bar panel with a single command:

```bash
bswap update                # aliases: bswap upgrade, bswap self-update, belkins update
bswap update --no-runtime   # skip runtime engine upgrade (alias: --skip-engine)
bswap update --force        # reset git checkout or download release archive if diverged
```

When a newer release is available, **Belkins Usage Panel** surfaces a single unified update prompt everywhere:
- **Menu bar (`Hub`, `Settings` & secondary themes)**: a sleek `36pt` **Update Ready · Belkins Usage Panel vX.Y.Z** banner at the top of `Hub` (across all 4 Hub views) with a clickable **`Update ▸`** pill (click text to open release notes), a compact **Version & Update Row** (`Check` / `Update ▸`) and dynamic **`Update vX.Y.Z`** button in `Settings`, plus an `Update ready` footer row across Cards / Apple / Dense / Glance / Classic themes.
- **CLI & TUI**: a concise Belkins Usage Panel update notice on `stderr` for normal commands (suppressed on `--json`/`-j`/`--raw`/`-h`/`--help`), friendly typo suggestions for mistyped commands (exit `2`, e.g. `bswap upgrage` → ``Did you mean `bswap upgrade` or `bswap update`?``), an update badge in the interactive `bswap` TUI HUD, and **🔄 Update Belkins Usage Panel (app + runtime + restart)** inside the TUI menu.
- **Preview & opt-out**: preview the update banner and CLI notice locally with zero network or disk I/O via `BELKINS_MOCK_UPDATE_VERSION=1.7.0 bswap version`, or disable automatic update checks via `"update_check_enabled": false` in `settings.json`, **Settings → Engine & Updates**, or `BELKINS_UPDATE_CHECK=0`.

- **Start manually in foreground:** `./run.sh`
- **Remove panel (preserving credentials, `history.sqlite` & backups):** `bswap uninstall` (or `./uninstall.sh`)
- **Full purge (also deletes credentials, history & backups):** `bswap uninstall --purge-data` (or `./uninstall.sh --purge-data`)

## Belkins ⚡ Minimalist Luxury 5-Tab Menu Bar UI, Antigravity `AGY`, Cyber-Forge & `bswap` CLI

`./install.sh` installs the unified **`bswap`** and **`belkins`** CLI commands into `~/.local/bin` and enables the default **`Belkins ⚡ (Companion & Party)`** Minimalist Luxury theme (adaptive Obsidian Dark `#111622` & Pearl Alabaster Light `#F5F6FA` surfaces, `#FF6B2C` Belkins Flame accents, `#D97757` Claude Terracotta, `#00C49A` Emerald Aqua, Sapphire-Blue `#3B82F6` Antigravity accents, and crisp vector SF Symbols):

### Interactive 5-Tab Menu Bar Architecture
The bar draws five tabs: `Hub`, `Claude`, `Codex`, `Mac` and `AGY`. `Evo` and `Vault` open from the header pills, and `Settings` from the dock's gear.

- **`Hub` (Minimalist Party Showcase & Telemetry)**:
  - **Conditional Update Banner**: When a newer Belkins Usage Panel (or runtime) release is ready, a compact `36pt` **`Update Ready · Belkins Usage Panel vX.Y.Z`** banner appears at the top of `Hub` across all 4 Hub views with a one-click **`Update ▸`** pill (clicking the text opens the release notes). Hidden completely when up to date or disabled.
  - **Belkins Companion Hero & Slim Hero Mode**: by default the hero is an ultra-compact `34pt` single-line bar (**`Slim Hero`**, `belkins_slim_hero`, on by default). Switch it off, with `Slim` in `Settings` or the hero's own pill, for the `68pt` calm, minimalist companion showcase (`Belkins Prime  Lv.89`, `Apex Sovereign · ✦ 12.7K`, and an uninterrupted `178pt` gold XP bar) paired with a glowing hexagonal game medallion; on the Luxury Hub the hero stays slim while the update banner, the Antigravity strip and Reset Radar are all showing.
  - **Claude & Codex Party Cards + Antigravity Summary Strip**: Single-line header (`✦ Claude · 3/9` + `[⚡ Best]` + `[⚡ Auto 85% ▾]`), recessed active account showcase (`● podol` + `45% free` + `5.5pt` stamina gauge + concise window summary), up to 2 ready standby accounts (`● callowayrupert NEXT  100% free`), a 1-line summary footer (`4 need re-login · +2 more  All ▸`), and a compact `36pt` Antigravity & Gemini availability strip (shown across all 4 Hub views, clicking straight into `AGY`).
  - **Sleek Telemetry Strip**: Two single-line glass pills at the bottom of the Hub (`⚡ Today  $388` and `✦ 30d  $58.1K`).
  - **4 Switchable Hub View Styles**: Switch anytime in `Settings` between **`Luxury`** (`luxury`, Minimalist Party Showcase, default), **`Full Party`** (`detailed`, Full Party Roster), **`2×2 Bento`** (`bento`, 2-Column Game Deck), and **`CleanMac`** (`cleanmymac`, Clean Gauge Rings).
- **`Claude` & `Codex` Full Party Tabs**:
  - **Recessed Active Account Panel**: Shows `● active`, plan badge, `45% free`, and individual `luxury_bar` tracks for `5h`, `7d`, and `Fable` / `Weekly` windows with concise reset times (`↺ 10:20`, `↺ Sat`).
  - **Single-Line `30pt` Standby Rows, Perishable-Quota Harvester & `claude-swap v1.2/v1.3` Badges**: Click **any** standby Claude or Codex account row to switch immediately, click **`[⚡ Best]`** to pick the optimal seat (prioritizing same-organization affinity to preserve thinking blocks and harvesting capacity from seats whose weekly reset is < 48 hours away), or click `⏸` / `▶ Enable` to pause/resume a slot. Claude rows also surface `P<tier>` priority badges (`bswap priority`), `LAPSED` subscription pills, and `re-login in Xd/Xh` (`<= 7d`) expiry hints (including across secondary Cards, Apple, and Dense themes).
  - **Per-Slot Clickable Attention Parity & Non-Disruptive `v1.3` Login**: Dedicated `Claude` and `Codex` tabs render per-slot / per-account clickable attention rows (kept compact on `Hub`): clicking a Claude attention row launches non-disruptive scratch-profile **`bswap login <slot>`** via a `0o700` self-deleting launcher when `claude-swap v1.3+` (`claude_swap.signin`) is installed (falling back to `claude login && bswap add` on `< 1.3`), while clicking a Codex attention row triggers a Codex browser login & auto-adopt flow (`codex_new_login`).
  - **Active Sessions Card & Turn-Boundary Guard (`Claude` tab)**: Displays running Claude Code CLI processes (verified against PID reuse) grouped by workspace name, flags **`⚠ ORG SHIFTED`** sessions (high-contrast AA critical badge) with one-click **`[Restore #N]`** and **`[Pin #N]`** remedies, and pairs **`[🛡️ Guard ON]`** with automatic **idle turn-boundary handoff** — holding mid-turn switches while sessions are busy (up to `90s` hold cap, `91.5%`/`88%` proactive buffer) and executing the queued switch as soon as all sessions go idle.
- **`Mac` Tab (how full this Mac is)**: an overview with the answer to "can I start another session", the line that says which sessions need you, the memory you can get back (idle sessions to end, leftovers to stop) and the disk you can get back (worktrees), then a `Sessions`, a `Worktrees` and a `Memory` page. The tab's label carries the number of sessions that need you now (`Mac 3`, `99+` past 99, nothing at zero); the `Claude` and `Codex` tabs carry no count. Only the tab you are looking at is built; the others are built when you open them, and the count in the bar comes from the panel's data either way. See [Capacity](#capacity-how-full-this-mac-is) and [Worktrees](#worktrees-what-could-be-lost-and-what-may-go).
- **`AGY` Tab (Antigravity & Gemini Models Availability)**:
  - **Surfaces, Activity & GCP Health**: Fixed-height status strip showing installed Antigravity App/IDE/CLI versions, 24h local activity, live GCP Gemini operational health, plan tier (`Auto` / `Free` / `Pro` / `Ultra` / `Enterprise`), and probe mode (`Catalog`, `Live API`, `Live API+CLI`, `CLI Live`, or `StatusLine`).
  - **Quota Buckets & Date-Aware Model Matrix**: Renders live CLI `statusLine` quota gauges when hooked (`bswap agy hook`), a compact model availability table with **`Gemini`** and **`All + Partner`** sub-tabs plus date-aware sunset/retirement pills (`Sunsetting today`, `Retired Nov 30`), and quick actions (`Open App`, `Refresh`, `Copy Key Cmd`, `Copy Hook Cmd`).
- **`Evo` Tab (Boss Raid Arena, Daily Supply Crate, 8 Cyber-Forms & 14 Trophies)**:
  - **Boss Raid Arena**: Recessed glass inner panel with a `luxury_bar` Boss HP gauge. Click directly in the menu to strike Raid Bosses (`HTTP-429 Golem`, `Context Leviathan`, `Latency Archlich`, `Quota Behemoth`, `Null Singularity`) using your Companion's **ATK & Crit** to loot **SparkCoins (`✦ CR`)** and **Bonus XP**!
  - **Daily Supply Crate (`🎁 Daily Supply Crate · Day N Streak`)**: Claimable once per calendar day directly inside `Evo` (or via `bswap claim`) for `+150..300 ✦ CR` and `+15,000..45,000 XP` scaling with your consecutive daily streak!
  - **8-Stage Cyber-Forms with Real Passives**: `Sparkbit` (Lv.1) → `Outreachik` (Lv.8) → `Pipelinex` (Lv.18) → `Contexton` (Lv.30) → `Belkinosaur` (Lv.45) → `Chronoflare` (Lv.62) → `Belkins Prime` (Lv.80) → `Omega Belkion` (Lv.95). Morphing into any unlocked form activates real passive multipliers (`+XP%`, `+ATK%`, `+Crit%`, `+SparkCoin%`), alongside dynamic moods including **Cache Master** (≥ 85% prompt-cache hit ratio) and **Wall Guard**.
  - **14 Hall of Fame Trophies**: `7×2` Bento Grid tracking mid-to-endgame milestones (`Kilowatt Day` \$1.5K/day, `Quarter-Trillion` 250B tokens, `Fleet Admiral` 8+ healthy accounts, `Flawless Rotator` 15+ clean rotations with 0 alerts, `Leviathan Hunter` 10+ Bosses, `Raid Godslayer` 50+ Bosses, `Serum Alchemist` 25+ Serums, `Vault Tycoon` 12/12 Vault relics, `Prismatic Triad`, `Omega Ascendant` Lv.95, and `Lv.99 Immortal`).
- **`Vault` Tab (12-Item Belkins Spark Vault)**:
  - **`⚔️ Relics & Lab`**: `Cool-Down Cell`, repeatable `Overclock Serum` (`+60K XP & +20 ATK` per serum), `Deal Closer Visor`, `Plasma Token Blade`, `Sovereign Crown`, and `Prismatic Core` (mutates your Companion into its ★ Prismatic gold/violet/cyan palette!).
  - **`🎨 Skins & Bots`**: `Solar Forge Pad`, `Emerald Grove Pad`, `Void Nebula Pad`, `Cyber Halo Aura`, `Mini-Drone Sidekick`, and `Cyber Arcade UI Skin` (reskins all menu cards into a Gold Arcade Console!).
- **`Settings` Tab (Compact 2-Sub-Tab Control Center: `Display` | `Engine & Updates`)**:
  - **`Display` sub-tab**: Live Menu-Bar Preview Strip (`LIVE MENU BAR` + active icon + live rendered title text), clamped header confirmation pill, **`HUB VIEW`** 4-segment picker (`Luxury`, `Full Party`, `2×2 Bento`, `CleanMac`), **`THEME`** 6-segment picker (`Belkins`, `Cards`, `Apple`, `Dense`, `Glance`, `Classic`), **`HEADER ICON`** 6-segment picker (`Game` controller, `Sprite`, `Bolt` default, `Crown`, `Bars`, `None`), **`HEADER PRESET`** & **`HEADER STATS`** toggles (including `title_show_antigravity` and `title_show_next_unlock`), all with WCAG 2.1 AA (`≥ 4.5:1`) contrast across Obsidian Dark and Pearl Alabaster Light plus keyboard/VoiceOver segmented cycling.
  - **`Engine & Updates` sub-tab**: One-click controls for Claude & opt-in Codex Auto-Switch (`codex_autoswitch_enabled`), 4-segment **`STRATEGY`** picker (`Best`, `Weekly`, `Consume`, `Prio`), 5-segment **`AGY PLAN`** picker (`Auto`, `Free`, `Pro`, `Ultra`, `Ent`), `AGY: ON/OFF` (`antigravity_enabled`), a Mac row of four segments (`Capacity: ON/OFF` for `capacity_enabled`, `Asks: ON/OFF` for `notify_session_asking`, `Think: ON/OFF` for `notify_thinking_dropped`, and the worktree folder, which opens the system's folder picker and shows the chosen folder's name, never its path), Desktop Notifications (`Bell ON ✓` + `1m`..`15m`), 12h Use-It-Or-Lose-It Reminder (`expiring_quota_alert_enabled`), opt-in Global Hotkeys (`⌃⌥U` / `⌃⌥B`, `global_hotkeys_enabled`), `update_check_enabled`, `Codex Live`, `Cost Track`, `Idle Anim`, `Slim: ON/OFF` (`belkins_slim_hero`), `Tail: ON/OFF` (`belkins_native_tail`, the classic menu tail at the bottom of the dropdown), a compact **Version & Update Row** (`Belkins Usage Panel v1.7.0` + `Check` or `Belkins Usage Panel · vX.Y.Z Ready` + `Update ▸`), and `Cmd Center` / `Export CSV` tools — alongside the bottom dock's **`Open Command Center`** button.

### `bswap` / `belkins` Interactive TUI & CLI Reference

A `bswap` command that changes what the panel shows delivers a race-free `SIGUSR1` live wake (`.widget_wake.json` + `flock`-verified `widget.lock`) so the running menu bar repaints in **< 250 ms** without polling or restarting. `bswap shim on|off` wakes it too, and the panel then reads the ownership probe again, so the Shim switch is right on its next publish. With `NO_COLOR` set (any value), or when stdout is not a terminal, no command prints colour codes.

```bash
bswap                       # Launch interactive Mission Control TUI (Fleet, Panel & Policy, Vault, Boss Raid; hotkeys c/a/d/p)
bswap status [--json]       # Unified Claude + Codex + Reset Radar + Antigravity + Panel & Policy status
bswap bar [status|on|off|restart|reload|refresh|logs|open|check-update]
                            # Native Belkins Usage Panel LaunchAgent & live <250ms wake controller (no external scripts)
bswap dashboard [--no-open] [--path <file>]
                            # Regenerate fresh offline Belkins Usage Panel — Command Center HTML & open in browser
bswap update [--force] [--no-runtime]
                            # Pull latest Belkins Usage Panel, upgrade runtime engine, refresh launchers/plist & reload
bswap version [--json]      # Show Belkins Usage Panel & runtime version (aliases: --version, -V)
bswap claim                 # Claim your Daily Supply Crate (+150..300 CR & +15K..45K XP)
bswap resets [--json]       # Unified Claude, Codex & Antigravity Fleet Reset Radar, banked credits & advisor
bswap agy [status|models|key|hook] [--all] [--plan auto|free|pro|ultra|enterprise] [--live] [--json]
                            # Inspect Antigravity & Gemini Models availability, configure 0o600 API key, or print CLI statusLine hook
bswap codex [list|status|switch|login|add|enable|disable|alias|adopt|best|probe|probe-refresh|link]
                            # First-class Codex fleet manager (atomic switch, browser login & auto-adopt, enable/disable, alias, probe, best, link)
bswap watch                 # Launch live multi-account Watch monitor in TUI (Claude + Codex + AGY)
bswap roi [monthly_usd]     # Print 30d notional API value, subscription ROI multiple & cache savings
bswap setup [--apply|--yes|--dry-run] [--json] [--strategy weekly-first|consume-first|best|priority-consume-first] [--with-memory-gate|--no-memory-gate] [--with-codex-auto|--no-codex-auto] [--with-dialog-off|--no-dialog-off] [--skip-runtime-update]
                            # One-command guided onboarding: shims, hooks, memory gate, /handoff, strategy, Fable Guard & readiness table; Codex auto-switch only when asked
bswap shim [on|off|status]  # Install/remove optional shell wrapper routing `claude` -> `bswap claude`
bswap hooks [on|off|status] [--with-memory-gate]
                            # Install/remove opt-in Claude Code PreCompact, SessionStart(compact) & PreToolUse memory-gate hooks
bswap handoff <session> [--note <path>] [--slot <N>] [--install-skill]
                            # Hand off a session cleanly to a fresh pinned slot (or print latched recovery options)
bswap account-dialog [on|off|status]
                            # Opt-in toggle for CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1 (Claude Code >= 2.1.337)
bswap threshold [5h] [wk]   # View or set 5h (40..99 on v1.3+, 50..99 older) & weekly/Fable (50..99) auto-switch thresholds
bswap model [all|Fable|off] # Configure per-model weekly auto-switch limits (default: `all`)
bswap strategy [best|weekly-first|consume-first|priority-consume-first]
                            # View or set claude-swap v1.2+ rotation strategy (honors settings.local.json)
bswap priority [slot] [0..1000|--unset]
                            # View or set per-slot drain priority tiers (for `priority-consume-first`, alias: `bswap prio`)
bswap evo                   # 8-Stage Cyber-Forms, Boss Raid status & 14 Hall of Fame Trophies
bswap raid [strikes]        # Attack the active Raid Boss for SparkCoins & Bonus XP (e.g. bswap raid 3)
bswap morph <1..8|auto>     # Morph your active Companion into any unlocked Cyber-Form
bswap vault                 # Open the 12-item Belkins Spark Vault in terminal (alias: bswap shop)
bswap buy <item>            # Buy, equip, or inject a relic (e.g. bswap buy serum, blade, core, arcade)
bswap <slot|alias>          # Switch active Claude account to slot number or alias
bswap login [slot]          # Sign in to a Claude account in an isolated profile without switching active login (v1.3+)
bswap best [--dry-run]      # Switch to the healthiest Fable-safe Claude account (same-org + perishable-quota aware)
bswap doctor [--fix] [--json] [--strict]
                            # Self-heal LaunchAgent/plist 0600, rival actors, 0600 state/key perms, temp orphans, Codex/AGY/Fable policy & runtime
bswap capacity [sessions|tools|why] [--json]
                            # How full this Mac is, who holds the memory & how many more Claude Code sessions fit (aliases: cap, machine)
bswap capacity orphans [--json]
                            # Developer processes nobody is waiting for any more, each with its token (alias: leftovers)
bswap capacity mcp [--json] # What each kind of MCP server holds, in how many sessions, and its calls since yesterday
bswap capacity tuning [--json] [--compare DAYS]
                            # Which of three habits fills this Mac, from daily counters (a finding needs three days)
bswap capacity containers [--json]
                            # One read of the containers inside the VM: memory, limit, and advice
bswap worktrees [--json] [--wait SECONDS] [--all] [--group safe|yours|local|work|kept]
                            # Git worktrees by what could be lost first, then which may go to the Trash
bswap worktrees why <token> # Every rule for the Trash with its outcome for one folder, and its size measured now
bswap worktrees trash <token>
                            # Move one folder to the Trash: says what it holds and why it may go, asks [y/N], no --yes
bswap worktrees trash --tier safe|yours|local
                            # Move one whole group to the Trash after one [y/N], no --yes; never the work group
bswap capacity stop <token> [--force] [--yes]
                            # Stop one leftover by its token: says what it is and why, asks [y/N], wakes the panel
bswap capacity end <name>   # End one idle session by the name `bswap capacity sessions` prints: asks [y/N], no --yes
bswap room [--json] [--wait SECONDS] [--max-age SECONDS] [--for session|heavy|fanout:N]
                            # Whether this Mac has room for one more agent (exit 0 yes, 2 tight, 3 no, 4 unknown)
bswap apps [--json]         # The apps holding the most memory, and whether Quit and Restart are offered
bswap apps quit|restart <name>
                            # Quit or restart one app by its name, after saying what stops and asking (no --yes)
bswap fable-guard [on|off|status] # Inspect or toggle Fable Guard (skip non-Fable Team/Pro seats)
bswap claude [--no-share-history] [slot] [args]
                            # Launch Claude Code pinned to its owning Fable-safe slot (`--share-history` default; opt out with `--no-share-history`)
bswap unpin [dir]           # Remove directory-to-slot workspace pin for [dir] (default: cwd)
bswap sessions              # Inspect active Claude Code sessions, org owners & Preserved-Thinking health
                            #   (a dash for a status the session did not report; "copied from <name>" under a copy of a listed session)
bswap fix-thinking          # Auto-align active account to session org owners, pin workspaces & tune thresholds
bswap completions [zsh|bash|fish]
                            # Emit shell completions (e.g. `eval "$(bswap completions zsh)"`)
bswap uninstall [--purge-data]
                            # Uninstall LaunchAgent, venv, launchers & caches (preserves credentials/history/backups unless `--purge-data`)
```

## Claude Code 2.1.333+ Ownership Prompt: Followers vs Pinned Sessions

Starting with Claude Code `2.1.333+`, each transcript records its owning account (`session-owner`). If the default `~/.claude` login changes while an unisolated terminal is open, Claude Code pauses that session with an ownership prompt (*"This session belongs to another account, so nothing was sent..."*) — and switching across organizations also drops extended thinking blocks (*"Claude can't use thinking from another organization"*).

- **Followers** are plain `claude` terminals sharing the default `~/.claude` login. Moving the default login affects every live follower at once.
- **Pinned sessions** are launched via `bswap claude` (or automatically via `bswap shim on`) inside an isolated `CLAUDE_CONFIG_DIR` profile (`cswap run <slot> --share-history`). Each pinned session stays locked to its own slot regardless of default-login rotation.

### Three Ways Forward

1. **Answer the prompt directly** in Claude Code (*Change login*, *Copy to &lt;account&gt; and continue*, or *Continue, and don't ask again*): Belkins keeps Anthropic's ownership guard enabled by default, shows `ASKING` / `THINKING` badges in `bswap sessions`, and only offers `[Restore #N]` / `bswap fix-thinking` when all live followers unanimously share owner `#N`.
2. **Pin & hand off cleanly (recommended — or run `bswap setup` to set up the shim, the hooks and the `/handoff` skill in one step)**:
   - Run `bswap shim on` so every new `claude` terminal starts pinned to an admissible slot.
   - Run `bswap hooks on` (or `bswap hooks on --with-memory-gate`) to install lightweight pure-POSIX `PreCompact` & `SessionStart` (`compact`) hooks — and optionally the `PreToolUse` (`Agent|Task|Workflow`) memory gate — in `~/.claude/settings.json` (backed up first). `bswap hooks off` removes the compaction hooks and leaves the memory gate in place; `bswap hooks off --with-memory-gate` removes both. `bswap hooks off --with-memory-gate`, or `bswap hooks off` when the gate was never installed, puts back the file's original bytes when nothing else in it changed.
   - Optionally install the `/handoff` skill with `bswap handoff --install-skill`, then run `bswap handoff <session>` to launch a fresh pinned successor from the handoff note. It takes the session's own note from the repository's git folder, then the session's own note from `~/.claude/handoffs/`, then the newest note in the git folder named by time alone, and never a note named for another session. For latched/spent sessions that cannot call the model, `bswap handoff` and `bswap sessions` print both exact recovery paths (owner resume after reset, or explicit `--cross-account` continuation with its reread/thinking cost).
   - **`active-stale` follower protection** (on by default, `active_stale_hold_under_followers`): when `/api/oauth/usage` keeps answering HTTP `429` for the active account, so that its reading is more than 300 s old, and no trusted reading shows that account at or over its switch line, Belkins keeps the default login on that account instead of moving it on the stale reading while live followers that `account_dialog_off` does not protect are present (with it off, every live follower counts), so the login does not move under them. In the Belkins layout, the active account's card on the `Claude` tab and its tooltip then read `Usage API 429 — holding switch for N followers`. The hold lasts at most two hours from when the reading went stale (a settings change that rebuilds the engine, or turning auto-switch off and on, starts that time afresh); after that the panel logs `active-stale hold on <account> ended after N min (cap); normal failover resumes` and the normal switch on a stale reading resumes. It ends sooner when the `429` clears, the account reaches its switch line, another account becomes active, or no such follower is live. With auto-switch on, a live session that hits a real rate limit wakes the switch at once, past the hold, and while that session stays limited and the hold applies, the panel wakes the switch again whenever 300 s have passed since the last wake. A stop at a limit counts against the active account only when it was written after the panel saw that account become active (for a switch by another tool, at the panel's next pass): a session that stopped on the previous account does not wake the switch on the new one, whoever moved the login. The account the panel finds active when it starts is the exception: an older stop there still wakes the switch once and is not repeated. A stop record that carries no time wakes the switch once on each account it is seen on and is never repeated. Simultaneous asking or thinking-drop alerts across two or more sessions coalesce into one notification per kind (asking, thinking dropped).
3. **Opt into `account_dialog_off` (Claude Code `>= 2.1.337`)**:
   - Run `bswap account-dialog on` to export `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` on `bswap claude` / `bswap shim` launches.
   - **Caveat:** Continuing a session under another account shares its history with that account and does **not** prevent cross-org thinking drops. Check status anytime with `bswap doctor`.

## Reading the menu

The dropdown opens on two cards that answer the questions you open it for:

* **Claude** — the account you are on, its *binding* window (the one
  auto-switch decides on) and when it resets (`↺ 14:50`), then the next
  account to move to, how many rooms have headroom (`4/5 room`), each model
  fleet line (`Fable 4/4`) and extra-usage spend once it passes 70 %. A badge
  counts the slots that need you.
* **Codex** — the login `~/.codex` is using, its weekly figure (or `⚠ relogin`
  instead of a figure it cannot vouch for), then `best:` (the same account
  `bswap codex best` prints), the fleet count, the next reset and any reset
  credits. A reset credit you can use **now** is the one green line in the menu.

Below them: **Needs attention** (every slot or login waiting on you, with the
remedy — absent when nothing is), **Claude** (the active account's full bars,
then one line per other account, most headroom first), **Codex** (one line per
account plus its single most useful fact), recent switches and cost, then the
tools. Every reset reads the same way everywhere: `↺ 14:50` today, `↺ Thu
20:25` this week, `↺ Oct 2 10:49` later, `↺ overdue` once passed. The full
bars are one submenu away (**All Claude bars ▸**, **All Codex bars ▸**).

**Settings ▸ Theme** (`menu_theme`) picks how the dropdown is drawn:
**Belkins ⚡ (Companion & Party)** (default: Minimalist Luxury Companion Hero, Claude & Codex Party Showcase with 4 switchable Hub views, Antigravity & Gemini Models Availability (`AGY`), Boss Raid Arena, 14-Trophy Hall of Fame, Spark Vault `✦ CR`, and five tabs: `Hub`, `Claude`, `Codex`, `Mac` and `AGY`, with `Evo` and `Vault` behind the header pills and `Settings` behind the dock's gear), **Cards** (one rounded panel per provider, the active account large,
the others one line each), **Apple** (the
language of Control Center: hero lines, section headers, symbols, two-line
rows), **Dense** (every account on one aligned line; the shortest menu), or the
text layouts **Glance** (described above) and **Classic** (the previous menu,
exactly).

The card themes are drawn by native views in the system font,
with rounded figures and colours chosen to stay readable on a menu tinted by
your wallpaper; clicking a Claude row switches to it, a dead Codex login opens
Log in again. A stored `menu_layout_classic: true` still means Classic, and
Classic is also what a machine with no Claude accounts and no live Codex row
shows under the Glance theme. **Settings ▸ Title ▸ Merge alerts into ⚠N**
(`title_merge_alerts`, off) folds `C⚠` and the bare `⚠` into one count that
matches the Needs attention section, which makes the title narrower. When the
Codex account you are on is capped and holds a usable reset credit, its
`↺<time>` countdown becomes a green `↺now` (**Reset-credit marker**,
`title_show_reset_credit`, on). The title text is otherwise unchanged; each
part is now coloured by its severity.

The title's attention badge also counts [Capacity](#capacity-how-full-this-mac-is),
only while Capacity is on and its reading is current: one for critical memory
pressure, one when a runaway is listed, and one when the panel's own footprint is
over its cap. With **Merge alerts into ⚠N** on, that count is added to N; with it
off, it raises the bare `⚠`. On a calm Mac it adds nothing.

Glance, Classic and the `Mac` submenu of the Apple, Dense and Cards layouts print
one line above the session rows that says which sessions need you (for example
`3 need you: 1 asks for an account, 2 waiting`), and nothing when no session has
an item (with only blocked ones it reads `Nothing needs you now · …`). The
[Capacity](#capacity-how-full-this-mac-is) section says what each part means.

## Reading the Accounts block

With [claude-swap](https://github.com/realiti4/claude-swap) installed, the
Accounts block shows more than the bars:

* **A fleet line per model window**, directly under `Accounts` —
  `Fable 2/4 · next Tue 09:00`: how many enabled, switchable slots still have
  room in that weekly window, and when the soonest full one resets. One line
  per scoped window your slots report; a machine that reports none never sees
  it. **Settings ▸ Fable fleet line** (`Model fleet line` when there are
  several) turns it off — `scoped_fleet_line_enabled`, on by default — and the
  block is then exactly what it was before.
* **Extra usage is real money**, so it gets its own line under the account that
  spends it — `extra $480.00 / $500.00  96%  resets …` — and a
  `Real spend (extra usage) … · real, not notional` line in the Cost section. A
  notification fires when it crosses your threshold and again at the limit.
* **A window whose reset has passed is drawn dim**, without its `(!)`: the
  number is from the previous window. `(!)` itself now means *at the wall*
  (100 %); red still starts at 90 %.
* **A slot with a standing problem is dimmed and says so once** — its header
  reads `⚠ relogin · last seen 3d ago` or `⚠ 403`, and the full remedy is in
  the alert line at the top. A slot whose usage has been refused three times
  or more says why and what to run: `usage forbidden (HTTP 403) since <day> ·
  <n> failed polls — … log in as <email> and run bswap login <slot> / bswap add,
  or bswap remove <slot> to stop polling`. A slot held in upstream's `429` backoff with no good
  fetch for a day or more says so too: `usage refused for N days since <day>
  (last error HTTP 429, upstream backoff)`, with `⚠ 429` in the title.
* **A `bswap disable`d slot is marked `disabled`**, sorts last in **Switch
  account** with `(disabled)`, and is never counted as room.
* **Account flips are named.** A running Claude Code session that rewrites
  `~/.claude.json` behind claude-swap's back is a *ghost flip*; three in an
  hour is a *login fight* (`⚠ ghost` in the title, always), and the alert lists
  the remedies. A switch that was reverted before the next pass says so
  (`switch →2 reverted to 1`); when claude-swap's log shows no revert, it is a
  ghost flip (`switch →2 reverted: ~/.claude.json rewritten to …`) and counts
  toward a login fight. A plain `bswap switch` or a single ghost flip to a
  healthy slot no longer badges the title. The newest switch is shown inline,
  and the rest are under a **Recent switches** submenu.
* **The title follows the window auto-switch actually decides on.** If that is
  the Fable or 7-day window rather than the 5-hour one and it is at the
  switch threshold, it takes the 5-hour figure's place, labelled and in its own
  colour (`backup-a… 7d96% C86% ⚠ 0/4`), so you can see which wall is closing.
  The room count (`0/4`) turns orange when no other account has room. A window
  whose reset has passed never binds the title and never costs the fleet a room.
* **Long aliases are shortened in the title** to eight characters and `…`
  (`backup-account` → `backup-a…`); the menu shows the full name.

## Optional: a live row for each of your Codex accounts

Out of the box the Codex row is read from your local rollout logs. Those logs
carry no account id, so the figure describes whichever login wrote them — fine
for one account, useless for several (and two ChatGPT workspaces under one email
are two accounts).

If you run more than one Codex login, the panel can show **one row per
account**, all of them live, with the login the CLI is currently using marked
`· active`. **Passive polling is strictly read-only on `~/.codex`** — the panel
never writes to `~/.codex/auth.json` unless you explicitly switch via
`bswap codex switch <alias>` (or click a standby Codex account in the menu) or
opt in to proactive switching (`codex_autoswitch_enabled`, off by default).

Live per-account polling makes authenticated quota requests, so it is **off by
default** (see [Privacy](#privacy) for every public and opt-in network path).
Turning it on takes one login per account via `bswap codex`:

```bash
# 1. Log in once per account (opens browser workspace picker & auto-adopts into codex-accounts/)
bswap codex login             # or: bswap codex add (pick a different workspace per account)

# Or adopt manually created codex-accounts/new-*/auth.json logins offline:
bswap codex adopt

# 2. Rename, enable/disable, inspect, or probe your tracked Codex accounts
bswap codex list              # registry + which login ~/.codex currently holds
bswap codex alias <old> <new> # set a clean alias ("work", "personal", …)
bswap codex enable <alias>    # or: bswap codex disable <alias>
bswap codex probe <alias>     # one live usage request, raw numbers
```

Then enable **Codex Live** in **Settings → Engine & Updates** (or **Settings ▸ Codex accounts** in classic menus). Every `bswap codex` command runs in its own process. The ones that change an account or its files (`switch`, `login`, `add`, `adopt`, `enable`, `disable`, `alias`, `link`) and the probes (`probe`, `probe-refresh`) wake the running panel immediately via `SIGUSR1` once they succeed (a login opened in Terminal or prepared with `--no-open` wakes nothing); `list` and `best` only read.

What to expect:

* Each account is read every 5 minutes (configurable 1–60 min), spaced out and
  sequentially — never four requests at once.
* A row says what is wrong instead of showing a wrong number: `relogin`,
  `no access`, `rate limited`, `endpoint error`, `offline`. A reading older than
  6 hours drops its bars and keeps the reason.
* Codex access tokens last about ten days. The widget **refreshes them by
  default**, about a day before one expires; see
  [Refreshing tokens](#refreshing-tokens) for the switch and its
  guards. Only when a refresh cannot happen does the row say `relogin in 1d 4h`
  two days out, and a dead login offers **Log in again…** in the menu (see
  below).
* Delete `codex_accounts.json` and the menu goes back to exactly what it was.
  While the file exists the account controls stay, even with every account
  unticked.

### Log in again / add an account from the menu

A Codex row whose login is dead (`relogin`, or `credential unreadable`) is
clickable, and says when and what: `token expired Sep 20 11:13 · Log in again…`
(or `last reading 5d ago · Log in again…` when the expiry is not known).
**Settings ▸ Codex accounts ▸ Add Codex account…** does the same for an
account the widget does not track yet.

Either click writes a small script, `codex-accounts/login-<time>.command`
(0700, paths only — no token, no email), and opens it in Terminal. It runs
`CODEX_HOME=…/codex-accounts/new-<time> codex login` and then
`python -m cc_usage_widget.codex_login adopt --replace`, which reads the id the
NEW token claims and either swaps the fresh `auth.json` into that account's
existing home (a relogin: alias and checkbox kept) or registers it (a new
account). The browser shows a workspace picker; pick the workspace of the
account you clicked — two of these accounts can share an email, and the adopt
step files the login under whichever account it really is. The script deletes
itself when it succeeds.

Closed the Terminal before it finished? The panel adopts any finished
`new-*/auth.json` on its next poll (after a 30 s settle, so it never moves a
file `codex login` is still writing). `codex` is looked up on `PATH`, then
`/usr/local/bin`, `/opt/homebrew/bin`, and the ChatGPT app's own copy — the
LaunchAgent has no `/usr/local/bin` on its `PATH`. By hand:

```bash
bswap codex adopt --replace
```

Plain `bswap codex adopt` still refuses an account that is already tracked; only `--replace` swaps a fresh login into an existing account home.

<!-- The old anchor, kept so links from before 2026-09-25 still land here. -->
<a id="refreshing-tokens-off-by-default"></a>

## Refreshing tokens

Ten days is not long, and four accounts means four browser logins every ten
days. The widget avoids them by exchanging the refresh token in each
`auth.json` for a fresh one about a day before the old one expires. The setting
that allows it, `codex_refresh_enabled`, is **on by default** since 2026-09-25,
and **Settings → Refresh Codex logins automatically** (shown while live Codex
quota is on) turns it off. Off means silent: no token request of any kind is
made and the widget only ever *reads* your credential files. There is a test
whose whole job is to fail if that stops being true.

It used to ship off, because of one unanswered question: every `codex login`
uses the same public OAuth client, and it is not documented whether rotating
the token for one login invalidates the others. The off default then cost more
than it protected: on 2026-09-20 every stored token expired and the Codex rows
said `relogin` for five days. Hand-run refreshes on 2026-09-25 rotated three
accounts cleanly while `~/.codex` kept working, and four guards now keep
refresh away from everything it could break:

* **The account `~/.codex` is logged in as is never refreshed.** The ChatGPT
  app owns that login. For that one account the widget instead borrows the
  app's own, fresher token from `~/.codex/auth.json` — read-only, never
  refreshed, never written — and the row says `via ChatGPT app login`. While
  the app's login is live, the widget's own copy of that account shows no
  countdown. The guard fails closed: the last account a read of
  `~/.codex/auth.json` named stays protected through a torn or missing file,
  and while an existing file has never been readable no account is refreshed.
* **A refused refresh is final** (`invalid_grant` and the
  `refresh_token_reused` / `_expired` / `_invalidated` codes): nothing is
  retried — not on the next poll, not after a restart — until you log in again
  and the file changes. While the stored token still works the row keeps its
  figures and counts down (`relogin in …`); once it expires the row says
  `relogin`.
* **A file the Codex CLI rotated mid-refresh is kept.** If `auth.json` changed
  while the widget's request was in flight, the widget throws its own result
  away and uses what the CLI wrote.
* **Nothing about a token is logged.** Log lines carry the alias, the outcome
  and how long the new token lasts.

And the grant itself stays narrow:

* a refresh is attempted when a token is within **24 hours** of expiring, and
  exactly **once more** if the API answers `401` — never twice in one poll;
* a `403` never triggers a refresh (that is an answer about permissions, not
  about the token);
* the rotated tokens are written to disk, atomically and `0600`, **before** the
  new access token is used for anything, so a crash costs one grant and never
  your login;
* the old refresh token is overwritten in place — no backup copy, nothing that
  could be re-sent by accident;
* any other failure changes nothing: your stored token is still valid until it
  expires, and the `relogin in 1d 4h` countdown comes back so the deadline is
  not hidden. While refresh is working that countdown stays away, because
  nobody needs to do anything.

To see one refresh happen end to end, on an account you choose:

```bash
bswap codex probe-refresh gmail
```

That performs **one** refresh on that account, writes the rotated tokens into
its `auth.json` before using them, and then makes one usage request to prove
the new token is accepted. It prints the plan, email and expiry before and
after — never a token — and exits non-zero if either half fails. It refuses
the account `~/.codex` is logged in as.

## Notifications

The widget knows the moment an account crosses a line; by default it tells you
about it once, in Notification Center, and never again for the same transition.

It notifies on:

| | |
|---|---|
| a window crossing **85 %** upward | `Codex vlad · weekly 87% · crossed 85%` |
| a window reaching **100 %** | `Codex vlad · weekly 100% · resets Sat 09:00` |
| a window **coming back** (below 50 % after having been at or over the threshold) | `back: vlad 0% weekly` |
| a row that needs attention (`relogin`, `no access`, `offline`, `endpoint error`, out of credits) | the row's own wording |
| a claude-swap sentinel, or a self-audit that found drift | the note itself |
| a Codex login **within 24 h of expiring** while its row shows the `relogin in …` countdown | `Codex vlad · login expires Sep 20 11:13 · Log in again from the menu` |
| Claude **extra-usage spend** crossing the threshold, and again at its limit | `Claude main · extra usage $480.00 / $500.00 (96%) · crossed 85% of the extra-usage limit` |
| a model with **no published rate** reaching `unpriced_alert_min_tokens` today (default 1,000,000; 0 = off) | `Usage Bar · unpriced model · Codex gpt-… · 2.0M tokens today, counted at $0 (no published rate)` |
| a Codex **reset credit** becoming usable | `Codex reset available · vlad: 1 reset credit usable now — weekly 87%` |
| **all accounts exhausted** or an **unmanaged login** blocking auto-switch | standing alert verdict (`all accounts exhausted · soonest …` / `… isn't in the pool`) |
| **Use-It-Or-Lose-It** (`expiring_quota_alert_enabled`, on by default) | a weekly window resetting within 12 h with ≥ 35 % unused capacity |
| a live Claude Code session **asks which account to use** (`notify_session_asking`, on), once per ask; two or more sessions asking at the same moment arrive as one notification, `… · sessions ask for an account`: `N Claude sessions waiting for account choice (…)` | `… · session asks for an account`: `Session <folder> is waiting for you to pick an account — answer it in that session` |
| a live session **lost its thinking** to an account change (`notify_thinking_dropped`, on), once per drop; two or more at the same moment arrive as one notification, `… · sessions lost their thinking`: `N Claude sessions lost preserved thinking (…)` | `… · session lost its thinking`: `Session <folder> cannot use its thinking from another organization and goes on without it` |
| **Belkins Usage Panel update ready** (`update_check_enabled`, once per release; skipped for `BELKINS_MOCK_UPDATE_VERSION` previews) | `Belkins Usage Panel vX.Y.Z ready · New version available · Run bswap update or click Update in Belkins Usage Panel` |

Once per transition, not once per tick: a standing condition notifies once and
is only re-armed when it stops being true, so an account that sits at 100 % for
four days produces one notification, and the next time it walls it notifies
again. The ledger is `notify_state.json`; deleting it costs at most one repeat.
One exception: a standing Codex `warn` (a dead login, no access, offline) is
sent again once a day while it stands — a dead login announced once and then
never again is how four rows once sat on `relogin` for five days. Claude
sentinels are not repeated. Every notification actually delivered leaves one
line in `logs/widget.log`: `notify: sent <key>` (the key, never the wording).

Settings ▸ Notifications has the master switch and the threshold. The threshold
lives in `settings.json` as `notification_threshold_pct` (50–100).

### Telegram (optional)

Off until you configure it (one of the four opt-in credentialed network paths
listed under [Privacy](#privacy)). The bot token is read from an **environment
variable**, never from the command line, so it cannot land in your shell history
or in `ps`:

```bash
cd ~/.claude/cc-usage-widget                      # your install directory
export TELEGRAM_BOT_TOKEN='…'                     # from @BotFather

# PY is the interpreter install.sh chose — extracted safely from ./run.sh
PY=$(sed -n 's/^PY=//p' run.sh | head -n 1 | sed "s/^['\"]//;s/['\"]$//")
"$PY" -m cc_usage_widget.notify setup \
    --telegram-token-from-env TELEGRAM_BOT_TOKEN \
    --chat-id 123456789
"$PY" -m cc_usage_widget.notify test     # one macOS + one Telegram message
"$PY" -m cc_usage_widget.notify status   # prints no secret
```

`setup` writes `notify.json` at `0600` (and the running widget picks up changes
to `notify.json` automatically without a restart). The widget refuses to send from a
credential file that anyone else on the machine can read, and until the file is
there Settings shows a line saying to run `notify setup` in place of the Telegram
switches. The token goes into
exactly one URL and is never logged, never rendered and never written anywhere
else — there is a test that plants a canary token and asserts it, plus a
companion test proving that check can fail.

When `telegram_commands_enabled` is explicitly switched on (**off by default**),
the widget also polls `getUpdates` for commands from your configured `chat_id`
only (`/status`, `/best`, `/switch <slot>`, `/codex <alias>`), ignoring any
other sender and never echoing emails, tokens, or transcript text.

The switch is `Telegram commands (/status, /best)` under **Settings ▸
Notifications**, shown once Telegram is set up (a `notify.json` that only you
can read). The layouts other than Belkins have that menu. The Belkins Settings
tab has no switch for it: there, switch on `Tail` under Settings ▸ Engine &
Updates, which adds the classic menu tail with its Settings, or set
`"telegram_commands_enabled": true` in `settings.json`.

It is off by default since v1.6.3. From v1.1.0 to v1.6.2 the code had it on by
default. The panel writes every setting into `settings.json` on its first run
and at each change, so an install that first ran, or changed a setting, under
one of those versions has it saved as on, and a saved value is kept: switch it
off if you do not use the commands. It never ran unless Telegram was set up and
its notifications were on.

Sends happen on their own short-lived thread: a Telegram request that times out
cannot delay the widget's tick.

What the block tells you once more than one account is live:

* a heading — `Codex 1/4 · next Sat 09:00 (vlad)` — how many logins still have
  weekly headroom, and when the first capped one reopens, named;
* `out of credits · Add credits` instead of a bare `capped …` when a workspace
  is blocked on credits rather than on a spent window, plus `credits 12` and
  `gpt-6-astra back Sep 15` when the endpoint reports them;
* `at this pace: wall in 6h` on a rising account — only with three readings
  spanning at least half an hour, and never on a capped one;
* `↺ 1 reset credit usable now — use it in Codex` first on a row whose
  account holds a rate-limit reset credit that applies now (`reset credits: 2
  (not usable now)` when it holds some and none applies), `· 1 reset usable` /
  `· 2 resets banked` on the heading, and a one-time `Codex reset available`
  notification. Display only: the widget never spends a credit;
* `C100%↺4d` in the menu bar when the account you are coding on is at the wall
  (that component is `title_show_codex_pct`, off by default).

**A narrow menu bar.** Set `"title_compact": true` (or **Settings ▸ Title ▸
Compact**) and the title becomes `V·C 100/100` — the active Claude account's
initial and 5-hour percentage, then Codex's initial and the active login's
weekly percentage, at most twelve characters. The other title switches are
inert while it is on, and a standing problem still replaces the figure it
invalidates (`V·C ⚠/100`) rather than showing a percentage the account can no
longer support.

The widget also compacts its title in **two tiers** (`full` → `compact` →
`icon-only`) when the menu bar is crowded: every 30 seconds it asks the window
server whether its item is onscreen (including negative-X secondary displays),
steps down after two hidden readings while the menu bar is visible (never in a
fullscreen app), and **self-heals** back up after 60 seconds once menu-bar
neighbors close. The setting is not written — Title ▸ Compact reads `— on for
now: menu bar full` — so the next start tries the full title again.

## Run Codex on the best account

With several logins tracked, `bswap codex best` can tell you which isolated
`CODEX_HOME` to start the next session on. It reads the local sidecar — no
network request, no switching, and nothing written to `~/.codex`:

```bash
bswap codex best          # prints a CODEX_HOME path
bswap codex best --json   # + alias, weekly %, reset
```

It picks the enabled account with the lowest weekly usage that still has room,
skipping any that needs attention (`relogin`, `no access`, out of credits). When
every account is capped it picks the one whose window reopens first. When
nothing is usable it prints one line saying why and **exits 2**.

The per-account homes hold only `auth.json`, so a session started in one sees
none of your configuration. `bswap codex link` mirrors it in, and it does so
two different ways on purpose:

```bash
bswap codex link
#   copied once:  config.toml, memories        (Codex writes to these)
#   symlinked:    AGENTS.md, skills, plugins, agents, rules
```

**The names Codex writes to are copied, never symlinked.** A symlink at
`config.toml` would send the next `codex config set` inside an isolated session
straight through into `~/.codex` — by a write the panel did not make and could
not log. Copied, each isolated account home gets its own model, approval mode,
and memories while `~/.codex` remains untouched by passive polling or `link`.
The copy happens once: a `config.toml` you have since edited in an account home
is that account's configuration and a later `bswap codex link` leaves it alone.
A home still carrying a write-through symlink from an earlier version is
converted to a copy of the same file.

Everything else is linked, only when the name exists under `~/.codex`, never
overwriting anything already there — so an edit to a skill or a rule reaches
every account at once. `bswap codex link --unlink` removes exactly the links it
made; the copies are the home's own files and stay.

Then put this in your shell profile:

```bash
codexb() {
  local h
  h=$(bswap codex best) || return $?
  CODEX_HOME="$h" codex "$@"
}
```

Note on multi-home indexing & switching: **Codex writes under the `CODEX_HOME` you give it**
— sessions, history and logs land in that account's directory, not in `~/.codex`.
The panel's indexers automatically discover and scan `codex-accounts/*/sessions`
(plus `CODEX_HOME` when set) alongside `~/.codex/sessions`, as well as
`claude-swap` per-account profile directories alongside `~/.claude/projects`, so
both quota rows and cost rollups stay accurate across every isolated home. If you
prefer switching `~/.codex/auth.json` directly instead of per-shell `CODEX_HOME`,
run `bswap codex switch <alias>` (or opt in to proactive switching via
`codex_autoswitch_enabled`, `bswap setup --apply --with-codex-auto` or a yes to
`bswap setup`'s Codex question), which runs under an exclusive lock, syncs any
CLI-rotated token back into `codex-accounts/<id>/auth.json`, and backs up
untracked logins before atomically replacing `~/.codex/auth.json`. When
`codex_autoswitch_enabled` is on, the panel looks for another seat once the active seat's 7d,
5h or scoped usage reaches `codex_autoswitch_threshold_pct` (default 85, from 50
to 100, set in `settings.json`), and at once at the hard limit (`≥ 99 %`, a
critical seat, or a login that needs signing in again). It picks by perishable
soonest reset with banked reset-credit awareness and skips disabled or
401/re-login seats. Below the hard limit the new seat must itself be under the
threshold and have at least 10 percentage points more headroom than the active
one, and the panel does not switch while a Codex session that is not idle uses
the default `CODEX_HOME`. At the hard limit those three checks are skipped; the
120 s cooldown after its last switch always applies. Rotation runs only while
`codex_tracking_enabled` is on (the default).

## Capacity: how full this Mac is

Capacity answers "can I start another Claude Code session?" with one figure, and
shows who holds the memory when the answer is no. The idea comes from the Belkins
CTO's "Claude Code capacity" SwiftBar plugin; the design record is
`SPEC-CAPACITY.md` in the repository.

```bash
bswap capacity            # "Start another: ...", what needs you, headline, machine, sessions, sessions by footprint,
                          #   AI tools, other heavy apps, busiest, runaways
bswap capacity sessions   # one row per live session (name, account, spend today, memory, state), then what
                          #   needs you, item by item, and the other AI tools' lines, then every session by the
                          #   footprint of its whole process tree
bswap capacity tools      # AI tools (Claude desktop app, ChatGPT / Codex, Antigravity, Cursor, local models,
                          #   the container VM) and any other app whose tree holds 1 GB or more
bswap capacity why        # the headroom figure taken apart, line by line, so you can redo the sum
bswap capacity --json     # the same as JSON with stable keys (listed in `bswap capacity --help`); sizes in bytes;
                          #   "control" is the start-another answer and the session rows, then "needs",
                          #   "vendors" and "mcp"
bswap capacity orphans    # every leftover developer process with its token (alias: leftovers; --json too)
bswap capacity mcp        # the MCP servers your sessions started: memory, sessions, calls since yesterday (--json too)
bswap capacity tuning     # which of three habits fills this Mac, from daily counters (--json, --compare DAYS)
bswap capacity containers # one read of the containers inside the VM, with their memory and limits (--json too)
bswap capacity stop <token> [--force] [--yes]
                          # stop one leftover by its token, after it says what and why and asks
bswap capacity end <name> # end one idle session by the name `bswap capacity sessions` prints; asks, no --yes
bswap room                # the panel's last answer for one more agent, from room.json (exit 0/2/3/4);
                          #   --for heavy or --for fanout:N asks about a heavy check or N agents at once
bswap apps                # the apps holding the most memory; `bswap apps quit|restart <name>` acts on one
```

The headline reads like `+4 · calm · 18.3 GB already in swap; room for 4 more
sessions of about 550 MB.`: how many more sessions fit, the state, and one
sentence that says why. The figure is

```
available = free + purgeable + file-backed pages
headroom  = floor((available - capacity_reserve_gb) / median session), never below 0
```

with a reserve of 4 GB by default and the median footprint of the live
interactive sessions (550 MB when none is running to measure). Inactive pages
are not counted: most of them can only be freed by compressing or swapping, which
is how a Mac with gigabytes in swap could still look roomy. Every memory figure is
the physical *footprint* (Activity Monitor's Memory column), not the `ps` resident
size, which leaves out compressed and swapped pages. A footprint counts a
compressed page at its size before compression, so "memory wanted" can be larger
than your RAM.

In the menu the figure shown is the lowest reading of the last three minutes
(180 s), so it falls at once and rises only after three minutes of room instead
of jumping with every gigabyte the system moves. A command has no history:
`bswap capacity` shows its own reading, which can be higher than the panel's
figure at the same moment, and `--json` carries both names (`headroom` and
`headroom_now`, the same number there).

**Can I start another?** The panel joins everything it knows about each live
session (its account, today's spend, its memory, its state) into one model, and
gives one answer, in one sentence that every surface prints the same way:

* **yes**: `Start another: yes, room for 4 · main 5h 42%`. The number is always
  the machine's: sessions of the median size that still fit in memory. Quota is a
  gate, not a count, and no figure is ever added up across accounts.
* **tight**: it fits, but something is close: memory pressure is high, only a
  few more fit, compressed memory is filling up (80% of what macOS allows), the
  Mac is running hot or the CPU is saturated, or the default login is full and
  auto-switch is off (switch first).
* **no**: memory is critical, the Mac is swapping, compressed memory is at 90% of
  what macOS allows (macOS ends processes at the limit), there is no free memory
  for one more, or no account has room (with the time the next one opens).
* **unknown**: the machine was not read (Capacity off, a failed reading, or a
  reading older than three of its intervals) or nothing is known about the
  accounts. Unknown is never shown as yes. The accounts' half is also unknown
  when the default login's usage reading is old: older than three of the account
  refresh intervals and older than fifteen minutes. The sentence then ends in
  ` · accounts reading is old`. A refresh that fails keeps the time of the last
  good read, so the reading stays old through any number of failures.

A session row shows five things: the name (or its folder's name), the account it
is on (`#2`), what it spent today with its agents, the memory of its whole process
tree, and its state: `waiting` with how long, `working`, `background` (busy for
more than five minutes, often a background shell), `shell`, `idle`, `at a limit`
or `out of credits`. Durations move in steps (`<5m`, `5m+`, `15m+`, `30m+`, then
hours up to 48, then days), so a row does not change every second. A dash (`—`)
is a figure that was not read: memory when Capacity has no current reading or the
process did not match, spend when the session has no row in today's store yet (or
the store is off), a state when the session reported none. A dash is never a zero.
Sessions stopped at a limit or out of credits sort first, then the waiting ones
(longest first), then the largest. Helper sessions that another tool
starts are not rows: they are one line with their count and memory, and their spend
is not recorded. A session row offers **End…** for an idle session (below), and
in the default Belkins layout also **Open folder** (below).

A session's name comes from Claude Code and can be anything, a path included. A
name that holds a `/` or starts with `~` is replaced by the session's place (its
folder's own name) on every row, tooltip, sheet, notification, log line and JSON,
in the panel and in `bswap`; the name of a session it was copied from reads
`another session` when it is a path. Two processes can share one session id (a
session resumed in a second terminal while the first is open): the session's
spend, tokens and model stand on the row whose process started last, and the
other row says `shared` and that its spend is counted with that one (JSON
`spend_with`).

**What needs you.** One line answers "which session needs me": `3 need you: 1
asks for an account, 2 waiting`. It counts, in this order, sessions that ask
which account to use, sessions waiting for you, sessions stopped at a limit
whose account can serve them again now (`can continue`), and sessions out of
credits. A session stopped at a limit whose account cannot serve it yet is
*blocked*, and the line says so after a dot with the soonest clock it knows:
` · 1 blocked until 23:00`, or ` · 2 blocked` when no clock is known. With only
blocked ones it reads `Nothing needs you now · 1 blocked until 23:00`; with none,
there is no line. The account a stopped session is about is the account that
owns it, else the one it runs on, and "can serve it now" is the same admission
rule `bswap claude` uses (the settings' ceiling and the Fable Guard included), so
`can continue` means that typing continue in that session works. Unknown is never
*can continue*: an owner that is not known, an account whose usage was not read
or was read before the session stopped, or an account with a note makes the
session blocked. A session that asks for an account is never offered End. The
default Belkins layout draws the line under the answer card (a click opens the
Sessions page) and puts the count on the Mac tab (`Mac 3`); each such row draws
its short words in its right cell (`account?`, the wait's length such as `15m+`,
`can go on`, `no credits`, `till 23:00` or `blocked`) and a whole sentence in its
tooltip. The command line reads no account usage, so in `bswap capacity
sessions` a session stopped at a limit is always blocked, with its usage unread.
One known difference: the panel knows how fast the Fable quota burns for the
active account only, so an owner on another account can read *can continue* in
the panel while `bswap handoff` calls it spent.

**The facts of a session.** In the default Belkins layout each session row is
the parent of a submenu: its facts, `Open folder`, the pin choices, and `End…`
when it may be ended. The facts are only the ones that were read, in this order
(this example is from the tests):

```
Process ID          4242
Running for         3h
Model               Opus 5.5
Context             184.0K tokens
Memory              600 MB, +8 MB a minute
Largest children    node vitest 412 MB · python3 120 MB · rg 50 MB
Tokens today        3.2M
Spend today         $12.40
Workflow runs       2 · $3.75
Copied from         atlas-2b
```

`Memory` gives the growth as the rate it was measured at. A workflow cost ends in
a plus when some of its runs' tokens have no price. `Copied from` names the
session this one was copied from with Claude Code's "copy to ... and continue":
it is read from the copied transcript's first 32 KiB, so a transcript whose link
lies further in shows none. The Sessions heading reads `Sessions · 12 · average
610 MB · largest 1.9 GB` when every row's memory was read, and the count alone
otherwise. A row stopped at a limit says in its tooltip that typing `continue` in
it resumes it once its account has room. `bswap capacity --json` gives each
session `pid`, `model`, `tokens`, `context_tokens`, `growth_per_min` (bytes a
minute) and `parent`.

**Open folder** shows the session's folder in Finder. At the click the panel
reads the session registry again and reveals the folder only when the record for
that process has the same session id and the same start as the row you clicked;
otherwise it reveals nothing and says once in the menu `Could not show the folder
of <name>:` with the reason (the session has ended; its process is another
session now; its folder is not known; the sessions could not be read again). The
path is never drawn, logged or written to JSON.

**The other AI tools.** Under the helpers line, the Sessions page has one line
for each other AI tool while it is in use: `ChatGPT / Codex` (the processes of
its Capacity group, which holds the ChatGPT app as well, their memory and today's
spend) and `Antigravity` (its own count of the conversations it runs). An example
from the tests: `ChatGPT / Codex · 4 processes · 2.0 GB · — today`. A count of
processes is never called sessions, and a part that was not read is a dash, never
a zero. `bswap capacity sessions` prints the same lines; the command reads no
cost index and no Antigravity store, so there the spend and Antigravity's count
are dashes.

**Live Codex sessions that can be proven.** A Codex process is shown as a
session only when it can be proven: exactly one of its open files is a session
(rollout) file under its own `CODEX_HOME`. Such sessions are the submenu of the
`ChatGPT / Codex` line, one row each with the folder's name, the account's alias
(a dash when the panel's Codex registry does not name that home), 13 characters
of the thread id, the memory and the age; for example, from the tests, `orbit-7c
· pat · thread 019aec3b-7d21 · 320 MB · 2 h`. A session on the default Codex home
is named by account only when the default login has not changed since the
session started. A process that cannot be proven is not a row; it stays in the
line's count of processes, and when some are proven the line's tooltip says how
many of them are. No path, no thread title and no prompt is shown, and a Codex row
offers no action. The rows are in the panel only.

The default Belkins layout has a **Mac** tab, fourth in the bar (Hub, Claude,
Codex, Mac, AGY). It opens on an overview:

* **The answer card**: the figure in the state's colour (`+4`, `No`, or `-` when
  unknown) beside the words (`Room for N more`, `Tight, room for N`, `Full`,
  `Not now`) and at most two reasons; a memory bar of measured parts against the
  RAM; and the compressed-memory line from 80%. Under the card, the line that says
  which sessions need you, in the warning colour while some do and quiet when only
  blocked ones are left.
* **Memory you can get back**: the idle sessions that can be ended, each with
  `End…`, what was left behind with `Stop…`, and the app holding the most.
* **Disk you can get back**: the size of the worktrees that can go, with the one
  filled button on the screen, and a way to the other groups. It folds to one
  line while the Mac has no room.
* **The pages**: `Sessions N`, `Worktrees N` and `Memory`, each with a back pill.
  Sessions lists the rows grouped by what you can do, with the Left behind card
  below; a session that needs you is drawn under `Waiting for you` with its short
  words. Worktrees lists the groups (see [Worktrees](#worktrees-what-could-be-lost-and-what-may-go)).
  Memory shows the memory bar, swap, the compressed-memory bar marked at 80% and
  90%, the holders (system processes in plain words, with no action), the
  savers that act, the MCP servers' line with its kinds as a submenu, the
  container row with its submenu, the tuning findings under `Ways to free memory
  here` when there are any, the heavy-check queue, the notification switch and
  Activity Monitor.

Every row stays reachable at any number of sessions, and no page grows past 760
pt. Rows fold quiet first, then background, then working; then the rows that can
be ended (the smallest first), then the rows that wait (blocked ones first, an
ask for an account last, the shortest wait first), so the rows still drawn on a
crowded page are the longest waits. The `+N more` line opens a submenu that
lists every folded row by name and words, and a folded row that can be ended
keeps its `End…` there.

Glance, Classic and the `Mac` submenu of the Apple, Dense and Cards layouts list
the same rows under the same sentence.

**Ending an idle session.** A session row gets `End…` when the session has been
idle for 15 minutes (900 s) or more, is not a helper, and its process number and
start time were read from the process table. Any other row says why not:
`working`, `waiting for you`, `idle for under 15 minutes`, `a background task
runs`, `a shell runs`, `at a limit`, `out of credits`, `a helper session`,
`its process not read` or `not read`. The sheet says how long it has been idle, how much memory it holds,
that its conversation is saved, and that `claude --resume` in its folder
continues it. On yes the panel reads the sessions and the process table again
and refuses unless it is the same process, a session of yours, and still idle
for 900 s; then it sends `SIGTERM` once. It never sends a second signal and never
`SIGKILL`. There is no batch and no end by age. From a terminal, `bswap capacity
sessions` marks the rows that can be ended and `bswap capacity end <name>` ends
one by the name it prints, after `[y/N]` on a terminal; there is no `--yes`.

**The figure in the title** is off by default. Turn on *Room for another session
(+4)* among the title switches and the title ends with `+4` after the Antigravity
chip: quiet when the answer is yes, in the warning colour when it is tight, in the
critical colour when it is no, and `mem!` when memory is critical. While the
machine half is unknown the title shows nothing at all, never an old figure, and
shortening a long title never cuts or drops it.

From a terminal, `bswap capacity` opens with the same sentence and `bswap capacity
sessions` prints the rows in columns. The command reads the machine and today's
spend itself, but not the accounts' quota (only the running panel keeps that
current). It takes the accounts' half from the panel's `room.json` while that
answer is under a minute old, so its verdict can be yes, tight or no; without a
fresh answer it speaks for the machine alone and says so: `by memory alone, yes,
room for N · accounts not read`, and the verdict in its JSON stays `unknown`, with
the two halves beside it (`machine`, `quota`). `bswap capacity --json` has a key
`control` (schema `bswap.control/1`): the verdict, the number, the reasons and the
sentence, and one entry per session; then `needs` (schema `bswap.needs/1`: the
count, the blocked count, the sentence and the items) and `vendors` (schema
`bswap.vendors/1`), then `mcp` (below). In `bswap doctor
--json` a session that reported no status now has an empty status instead of
`idle`.

**Leftovers.** A leftover is a developer process (a runtime such as `node` or
`python3`, a build or test tool) whose starter is gone, so
launchd is now its parent, and that nobody is waiting for any more: the `vitest`
worker of a session you closed, a dev server in a folder you deleted. Each row
says what it is (a label such as `node vitest`), how much its whole tree holds,
and why the panel thinks so, in one of four classes:

* **left behind** (`proven`): the running panel saw it inside a Claude Code
  session's process tree on one pass and that session's root gone on the next;
  the row reads `left by <session>, which ended HH:MM`.
* **likely left behind** (`likely`): started from an interactive session, at
  least 10 minutes old, and its folder has been deleted (`folder deleted`), or it
  runs inside an agent worktree or a trashed folder.
* **big**: started from an interactive session or of unknown origin, and its
  tree holds 1 GB or more. It is flagged at once, with no age wait.
* **detached** (`listed`): anything else that passes the checks below; the row
  reads `detached from <session>, <age>` when the panel saw it leave a session
  that was still running (detached on purpose, so never *left behind*),
  `detached, <age>` when it was started from an interactive session, and
  `origin unknown` otherwise. Only this class is left out of the alerts: it
  appears in the full list and in `bswap capacity orphans`.

Some processes have launchd as their parent on purpose, and these are never
offered, whatever their size: another user's process, the system itself, this
panel and anything it started or that started it, a live Claude Code session, a
live Codex or Gemini command-line session (the binary, or a runtime running its
script, outside an app bundle), a launchd job, a process that still holds a
terminal, a shared helper built to outlive its starter (a Gradle or Kotlin
daemon, Bazel and Buck servers, `watchman`, `sccache`, `tmux`, `screen`,
`caffeinate`, `ollama`, the container runtimes), an app's own main program,
anything whose parent is still running, and any tree with something still in use
under it (a live Claude Code, Codex or Gemini session, a process on a terminal, a
shared helper): a Force stop ends the whole tree, so such a tree is not offered
at all. The codex or gemini binary inside an app bundle counts as a session only
while it runs a process of its own. A fact that could not be read (a folder the panel may not look into, an
origin with no answer) counts as unknown, and unknown is never evidence for
stopping anything. When a launchd-parented process's origin is still unknown,
the panel asks launchd itself which processes are its jobs (read-only
`launchctl print` for your two domains and the system's, with `launchctl list`
standing in for one, at most once a pass and within 2 s, process numbers only): a
listed process is refused as a launchd job, and when the list could not be read
the process is refused too (`Its origin could not be read: it may be a background
job the system keeps running, so it is not offered.`). Plain Stop also reads
the process's start time again right before its signal and refuses if it changed.

**Stop** asks the process to quit (`SIGTERM` to that one process) and forces
nothing; a runtime closes its own children. If it is still running five seconds
later the row offers **Force stop**, a second, separately confirmed action that
ends it and its children at once (`SIGKILL`, the children first): unsaved work in
them is lost. Every stop is asked first, and the process is read again at the
moment of the signal and refused if it is not the same process (a process number
alone can belong to another program by then) or no longer a leftover. A stop
that is refused or fails after you said yes is told once in the menu's problem
lines, with the label and the reason. The panel logs every stop with the label,
the evidence and the outcome, and one more line with the label alone when a stop
was sent (as it does when you answer no), never an argument list or a path.

From a terminal, `bswap capacity orphans` lists every leftover with a token
(`<pid>.<start>`), and `bswap capacity stop <token>` reads it again, prints what
it is and why, asks `[y/N]`, and wakes the panel after a stop; `--force` is the
force stop, and `--yes` skips the question (required when there is no terminal to
ask on). A bare process number is refused. A single reading cannot know that a
leftover came from a session that has ended, so the command never calls one
*left behind*: it shows the class it can see.

**`bswap doctor`** has a fifth section, *Machine*, and a `machine` key in
`--json`: the headline, memory wanted against RAM, swap, the largest holder, and
the panel's own footprint (or "not running"), and how many leftovers there are
with their total size. It adds a doctor issue for three things a single sample
can show: critical memory pressure, a panel above `capacity_self_cap_mb` (1,024 MB
by default) or, below that, above its budget `capacity_self_budget_mb` (150 MB by
default, 32 to 8192), and a leftover whose tree holds 1 GB or more (smaller ones
are only counted on the line). The section also prints one budget line (`Panel
budget: … of 150 MB (capacity_self_budget_mb)`) and, when there is one, the MCP
finding (see *What the MCP servers cost* below). The softer states (few left,
swapping, running hot, CPU saturated) are shown, never counted as issues: a busy
Mac lives in them for hours. A runaway is not something one sample can see (it
takes minutes of history), so the running panel is what watches for one and
notifies; `bswap capacity` says so in its Runaways section and prints
`"runaways": null` in JSON, never "none". The Mission Control TUI has a
**`[M] Capacity · this Mac…`** entry built from the same kind of pass, with a
refresh action and the leftovers with their tokens (to read: stopping is
`bswap capacity stop`), and its Doctor submenu counts the same issues. While it
is open, the Capacity screen refreshes itself every 10 s.

**In the menu.** The default Belkins layout gains one strip on the Hub:
`Mac +4 · <the two largest holders>` and the state in a pill, with every other
figure in its tooltip and a click that opens Activity Monitor. The Apple, Dense
and Cards layouts gain one row in their tail, `Mac  +4 · calm ▸`, whose submenu
is the whole list (machine, sessions, AI tools, other heavy apps, the busiest
processes); they draw a block of their own only while something needs you (a
state other than calm, a runaway, a failed reading), because those menus are
already about as tall as a 14-inch screen. Glance and Classic list the section
in text. An alarm is never left to a tooltip: on the strip a runaway takes the
holders' place and the pill reads `runaway`.

A leftover that asks for attention (left behind, likely left behind, big) is an
alarm too. On the default layout it takes the alarm's place on the strip
(`Mac +4 · node vitest · left behind`) and the pill becomes the action: `Stop`,
`Stop 3` when several are left behind, `stopping…` with nothing to click, then
`Force stop` if it is still running. A click on the pill asks first; a click
anywhere else on the strip still opens Activity Monitor. A runaway that is still
growing, and critical memory pressure, keep the strip; the leftovers are then in
its tooltip. In Apple, Dense and Cards the block that appears lists up to two
alarms, a leftover's row ending in what a click does (`3.2 GB · Stop`), and the
tail row's submenu has a `Leftovers` group with every leftover, the detached ones
too, and `Stop all left behind` when there are several; Glance and Classic have
the same group. A detached one is not offered on the default layout's strip: stop
it from another layout's list or with `bswap capacity stop`. Every Stop opens a
sheet that says what it is, how much it holds, why the panel lists it (and, for a
big or a detached one, that the panel cannot tell whether anything still needs
it), and what the button does.

**In the panel itself**, the engine (`capacity.py` over the in-process process
table of `procs.py`) does the accounting, and a worker job samples every
`capacity_interval_seconds` (10 by default). Every publish rebuilds the whole
menu, and on a working Mac some figure moves on nearly every pass, so the job
publishes at once only what is urgent (a reading gained or lost, a change of
state, an alarm); a change of figures alone is drawn with the next repaint the
panel makes anyway, or after five minutes if there is none.

**Notifications** are sent for four things: memory pressure turning critical, a
runaway process (one that grew by a gigabyte inside a minute and is still
running five minutes later, one pinned at 80% CPU or more after its parent is
gone, or one leaking slowly for two hours), a leftover that
asks for attention and holds 1 GB or more (once per process), and the panel
itself going over its own memory cap. The softer states (few left, swapping, running hot, CPU
saturated) notify only with `capacity_notify_soft_states`, and
`capacity_notifications_enabled` switches all of them off.

**The panel watches itself.** When its own footprint stays above
`capacity_self_cap_mb` (1,024 MB by default) it saves its state and restarts
through launchd, at most once in six hours of uptime; a second trip inside six
hours shows a problem line instead and restarts when the six hours are up.

**What it reads, and what it never keeps.** The CLI samples once, in its own
process, through `libproc` and `sysctl` (two passes about half a second apart, so
CPU shares are measured), plus one `ps` call for the heavy processes of other users,
which `libproc` cannot read; no call to the running
panel; it reads the panel's own `attribution.json`, for today's spend per
session and the MCP tool calls, and its `room.json`, for the accounts' half of
the answer while that is fresh. For each of your processes it reads the parent, the start time,
the footprint and CPU time, the executable path and the argument list (to
recognise the tool), and the working directory (to name a session by its
folder). What it prints is a *label* (the runtime and the script it runs, such as
`node vitest`; inline code shows as `python3 -c`, and the value of an option is
never shown) and a *place* (the folder's own name). No argument list, no full
path and no environment value is printed, logged, written to JSON or stored.
The CLI writes no file but the wake file; the panel writes `room.json` (below) and
`tuning.json`, with counts and words only. The commands that act are `bswap capacity stop`, `bswap capacity
end` and `bswap apps quit|restart`: each acts only on what you confirmed, then
wakes the panel through its usual wake file. Nothing else can
make the panel signal a process or quit an app: the wake file carries no stop,
and the menu's Stop, End, Quit and Restart reach the worker only after their
sheet was answered yes. Two environment values are read: a launchd-parented
process's `XPC_SERVICE_NAME`, to tell a launchd job (and which tool owns it) from
a process that a session started, and, in the panel, a Codex process's
`CODEX_HOME`, to prove its session (above). The panel also reads the paths of a
Codex process's open files, in memory, to find its one session file; none of
them is shown or kept.

**The memory wall.** macOS keeps compressed memory in segments and ends
processes when they run out. Each pass reads how many are in use against the
limit. From 80% the answer is at most tight, and after a minute there the state
is `wall`; from 90% the answer is no, and after 30 s there the state is critical.
Each state clears after two minutes below its line. Percentages are rounded down
(89.9% is drawn 89%). On a Mac that does not give the two counters, nothing is
claimed: the overview draws no compressed-memory line and the Memory page says
`Compressed memory: unknown`. Processes of root and of other users that hold 1 GiB or more are read with one
bounded `top` call at most every 300 s, names only, and shown as holders with no
action.

**The Machine rows.** The native menus' Machine rows show the load over 1, 5 and
15 minutes (`load 6.0 / 7.0 / 8.0 on 18 cores`; the one-minute load alone when the
15-minute one was not read), and the CPU row's tooltip names the kinds of core in
the Mac's own words, fastest first (`The processor has 6 Super and 12 Performance
cores.`, on a Mac that names its kinds so; nothing on a Mac with one kind). The
Swap row adds how much swap grew in the last ten minutes (`… more in 10 min`),
and a `Compressor` row shows how much RAM the memory compressor occupies and how
much it holds there (`2.0 GB of RAM holding 6.0 GB`); it is drawn only when that
was read. A row too wide for the menu continues on a second line, its label kept
whole and the whole figure in its tooltip. `bswap capacity` prints the same
figures (`load 6.0 / 7.0 / 8.0 (1, 5 and 15 min) on 18 cores: 6 Super, 12
Performance`). These examples are made from the code's own formats. There is no
per-session compressed figure: the engine reads none per process.

**What the MCP servers cost.** Every Claude Code session starts its own MCP
servers, and they hold memory whether or not the session calls them. The panel
counts as an MCP server a direct child process of a live session that is not a
shell, not Claude Code and not `caffeinate`, `git` or `rg`, and that either
carries `mcp` in its label or was started within 30 s of the session and still
runs. The Memory page draws one line, for example (from the tests) `MCP servers:
5 in 3 sessions hold 408 MB`, with one row per kind of server in its submenu: the
kind's label, in how many sessions it runs, what those processes hold with their
children and, where it can tell, its calls since yesterday (`railway · 3 sessions
· 24 MB · called in 1 since yesterday`). Calls are counted from the names of the
tool calls in today's and yesterday's transcripts (`mcp__<server>__<tool>`), a
subagent's toward its session, and nothing else of the call is read or kept. A
kind is tied to its calls only when the server's name is a whole word of its
label; most local servers run under a runtime's label (`Python server.py`), so
most kinds have no call figure and their row says only what was measured. What
needs no tie is per session: how many of the sessions that run servers made no
MCP call at all since yesterday, and what their servers hold. That figure is
unknown until today and yesterday were both counted whole, so it says nothing for
the first two days after an upgrade, a rebuild of the cost index or the cost
tracking being switched off and on, and it has not been drawn from real data yet.
`bswap doctor` gives it as a finding, never an issue and never an action: when at
least three sessions run servers and at least half of them called none since
yesterday (`MCP servers: 7 of the 10 sessions that run them called none since
yesterday; those hold about 308 MB. A server can be switched off per project in
Claude Code's own settings.`, from the tests), or when a kind tied to its calls
runs in three or more sessions and was called in fewer than half. The panel
never edits Claude Code's configuration, and reads no file of it. `bswap
capacity mcp` prints the kinds, the sessions' figure and the finding; `--json`
prints the `bswap.mcp/1` document.

**Which tuning would help.** Three habits fill a Mac: test runners that fork a
worker per core, full typechecks run again and again, and heavy runs that go
around the heavy-check queue. The panel counts them each local day from the
passes it already makes and from the queue's own record of runs (read-only): the
most test workers at once and their memory, how many typecheck runs started and
how many started while another ran, how many heavy processes ran outside the
queue while it was on, and the queue's totals. A finding needs counters from at
least three days and says its numbers, for example (from the tests) `Test
workers: up to 8 at once, 9.6 GB (seen on 2 of 3 days)`; the floors are four
workers at once and three overlapping typecheck starts. No finding has been
drawn from real data yet. The findings appear
on the Memory page under `Ways to free memory here`, one line each, only when
there are any. The words name what was measured, never what to edit: nothing
here changes a repository or a setting. `bswap capacity tuning` prints the
findings (`Not three days of counters yet: N days so far.` before that), and
`--compare N` (1 to 35) puts the last N calendar days beside the N before them,
in the words `better`, `worse`, `no change` or `too few days`: nothing is called
better until the later span has three days. Counters that could not be read are
said so, with exit 1.

**The containers inside the VM.** The Memory page's container row has a
submenu of the containers running in the VM, read with one call of the container
tool's own command line (`docker stats --no-stream`, at most 4 s, no shell). It is
read only when you open the Memory page (or open the menu with that page
showing), at most once a minute and never while memory is critical, and never on
a timer, since a read can wake a VM the app had put to sleep. The answer fills
the open submenu in place, about a second later. Its lines are `Containers not
read yet` before the first read, each container with its memory and limit,
advice when the containers use less than half of what the VM holds (`The VM holds
4.5 GB and its containers use 1.1 GB: its memory limit can be lowered in the
app's own settings`, the spec's example), `read HH:MM`, and `Open <app>`, which
opens the container app while it runs. The advice is given only when the VM's
figure belongs to exactly one of Docker Desktop, OrbStack, and Colima or Lima.
The panel never changes the VM. `bswap capacity containers` reads once and
prints the same list; it reads nothing while this Mac's memory is critical (exit
1).

**Quit and Restart for the big apps.** On the Memory page, each holder of 1 GiB
or more that is a running macOS app gets a quiet `Quit…` and `Restart…` and a
line of its memory over the last six hours (one point a minute, kept in memory
only). The figure an offer quotes is what its quit reaches: the app's own process
tree, and for a container app (Docker Desktop or OrbStack) what that app owns: its
own tree and the VM it runs, tied to it through the process macOS holds
responsible for the VM. Another runtime's VM (colima, lima, a bare qemu) is not in
it. When the panel cannot tell which app runs the VM, the figure is the app's own
tree and the row's tooltip, the sheet and `bswap apps` say `Its VM is not counted:
the panel could not tell which app runs it.` Where a quit reaches less than the
row's figure, the tooltip and the pill say what it frees (`Quit frees about 4.6 GB
of it`).
**Quit** asks the app to quit, as its own Quit does: it may ask to save or say no,
and nothing is ever force quit. **Restart** sends the same quit, waits up to 60 s
for the app to exit, then opens it again; if it is still open then, nothing is
opened and the panel says it may be asking to save. Whether it reopens its
windows is the app's own setting. For the container VM's app the sheet says its
containers stop and start again only if their restart policy says so. An app is
never offered when a live Claude Code or Codex session runs inside it, when it is
a terminal (Terminal, iTerm2, Warp, Ghostty, kitty, Alacritty, WezTerm), when it
is part of macOS (Finder, the Dock and other system processes), when it is this
panel, when it is not yours, when the panel could not read which app it is or
which apps hold a session (every session's chain of parents must be read up to
launchd), or when its own tree is under 1 GiB. A row with no
button says why in a few words (`session inside`, `a terminal`, `part of macOS`).
Right before anything is sent the panel checks again which apps hold a session.
From a terminal, `bswap apps` lists the apps and whether each is offered, and
`bswap apps quit <name>` or `bswap apps restart <name>` asks `[y/N]` on a terminal;
there is no `--yes`.

**The answer for agents: `bswap room`.** After every Capacity pass that built
an answer, the panel writes it to `room.json` in its data folder (written whole, mode 0600,
schema `bswap.room/1`): the verdict, the machine and quota halves, the reasons,
the headroom, the compressed-memory share, how many sessions and helpers run,
and the heavy-check queue. No name, no path, no session id, no account. `bswap
room` reads that file and never measures the Mac itself, so an agent can ask
every few seconds:

```bash
bswap room                  # the answer in words
bswap room --json           # the file as JSON
bswap room --wait 120       # while the Mac says no, read again every 5 s, for at most 120 s
bswap room --max-age 30     # an answer older than 30 s counts as unknown (default 60)
```

The exit status follows the machine half: `0` yes, `2` tight, `3` no, `4`
unknown, and `1` a usage error. A missing file, or one older than `--max-age`, is
unknown, never yes. `--wait` takes 0 to 3600 seconds and `--max-age` 1 to 86400.

`--for` says what the agent is about to start. `--for session` is the answer
above, and what you get without `--for`. `--for fanout:N` (N from 1 to 64) asks
whether N more agents fit at once: yes when the headroom is at least N, tight
when it is at least one, else no. `--for heavy` asks about one more heavy check
and reads the heavy-check queue in `room.json`, an object `{running, waiting,
free}` that is `null` when the queue is not installed or is switched off: with
no queue it gives the session's answer; when the queue was not read, unknown
(`the heavy-check queue was not read`); while a check waits for a lane, no (`a
heavy check is already waiting for a lane`); while checks run, unknown (`checks
are running and the heavy-check lanes' size is not known`), because `free`, the
number of free lanes, is `null` on every Mac today (the queue's folders do not
say a lane's size); and when the queue is idle, the session's answer.

**The agent memory gate.** `tools/agent_memory_gate.py` is a Claude Code
PreToolUse hook for the `Agent`, `Task` and `Workflow` tools. While the Mac's
answer in `room.json` is no, a new agent waits: the hook reads the file again
every 5 s (plus up to 2 s of random spread), for at most `AMG_WAIT_S` seconds
(default 90, at most 100). When the answer stops being no, or the time is up, the
call goes on with one line of context saying how long it waited and why. It never
denies a call and never answers the permission prompt for you. A missing,
unreadable or stale answer (older than 60 s) lets the call go on at once and
silently. Install it with `bswap setup` or `bswap hooks on --with-memory-gate`
(which also installs the compaction hooks); both back up `~/.claude/settings.json`
first and add an entry like the one below, pointing at this install's script.
`bswap hooks off --with-memory-gate` removes the gate and the compaction hooks
together, and puts back the file's original bytes when nothing else in it
changed; plain `bswap hooks off` leaves the gate in place.
Any `PreToolUse` entry whose command names `agent_memory_gate.py`, one added by
hand included, counts as this gate: `bswap setup` leaves it as it is,
`bswap hooks on --with-memory-gate` replaces it with its own entry (matcher
`Agent|Task|Workflow`, timeout 120), and `bswap hooks off --with-memory-gate`
deletes it. Or add it by hand to `~/.claude/settings.json` with a timeout above
the wait and a `test -f` so that a removed install never fails a call:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Agent|Task|Workflow",
        "hooks": [
          {
            "type": "command",
            "command": "test -f ~/.claude/cc-usage-widget/tools/agent_memory_gate.py || exit 0; python3 -I ~/.claude/cc-usage-widget/tools/agent_memory_gate.py",
            "timeout": 120
          }
        ]
      }
    ]
  }
}
```

Switch it off with an empty file at `~/.claude/state/agent-memory-gate/OFF`, or
`AMG_OFF=1` in the environment; remove the entry to uninstall it. Each wait
writes one line to `~/.claude/state/agent-memory-gate/log.jsonl` (mode 0600): the
time, the seconds waited, the outcome and the reason code, never a prompt or a
tool's input. `AMG_ROOM` points it at another answer file. No read of the answer
starts once the bound has passed, so a Mac that frees during the last read
before the bound reads `still full after N s`.

**The gate for Codex.** The same script has a second entry point for Codex's
own PreToolUse hooks: `agent_memory_gate.py --codex`. It holds Codex's `Bash`
and `spawn_agent` calls under the same rules (it never denies, gives no
permission decision, is silent on any error, and uses the same off switch and
log, whose lines add `"client": "codex"`), with one more: Codex has no agent-only
tool the gate could be sure of, so it holds shell commands too, and after a wait that ran to
its bound the same Codex session goes on at once for `AMG_CODEX_COOLDOWN_S`
seconds (default 600, 0 to 3600). The cooldown is a small file per session,
named by a hash of the session id, in the gate's state folder (mode 0600, swept
after a day). **The panel installs no Codex hook.** To use it, add this entry to
`~/.codex/hooks.json` under `hooks.PreToolUse` yourself, after a backup of the
file (this is the entry the script's own docstring proposes):

```json
{
  "matcher": "Bash|spawn_agent",
  "hooks": [
    {
      "type": "command",
      "command": "test -f ~/.claude/cc-usage-widget/tools/agent_memory_gate.py || exit 0; python3 -I ~/.claude/cc-usage-widget/tools/agent_memory_gate.py --codex",
      "timeout": 120,
      "statusMessage": "Waiting for memory (usage bar)..."
    }
  ]
}
```

Codex runs a hook entry only once it holds a trust record for that entry. On
Codex 0.173 the records are `[hooks.state]` in `~/.codex/config.toml`, one
`trusted_hash` per entry, and Codex's own help names the rule
(`--dangerously-bypass-hook-trust` runs hooks "without requiring persisted hook
trust"). A new entry has no record, and `codex exec` passes it over without a
word: on 6 December 2026, with the entry added and not yet reviewed, three real
turns each ran their shell command with one PreToolUse hook, as before the entry
existed, and nothing showed the gate being started. So after adding the entry,
review the hooks in Codex itself; the panel never writes that record. This entry
point was tested with payloads of the shape Codex 0.173's hooks send; it has not
yet held a call under a live Codex turn. Whether Codex sends a PreToolUse for
`spawn_agent` under that name has not been seen in a real turn; if it does not,
nothing is held for it. The `OFF` file or `AMG_OFF=1` stops both entry points at
once; remove the entry to uninstall it.

**Switching it off.** Turn `Capacity` off in the Belkins Settings tab's Mac row,
or set `"capacity_enabled": false` in `settings.json`. The
panel stops sampling and the doctor's Machine section says "Switched off";
`bswap capacity` still samples once when you run it, and notes that the setting
is off.

## Worktrees: what could be lost, and what may go

Agents make git worktrees and leave them behind. Some hold the only copy of work;
a few are finished and only take space. The panel lists them by what holds them,
groups the ones that may go by how safe the move is, and moves them to the Trash
only after you said yes. The design record is sections 14 and 15 of
`SPEC-CAPACITY.md`.

```bash
bswap worktrees               # every worktree found: what could be lost first, then what may go, then the rest
bswap worktrees --all         # read to the end, with a progress line on stderr (it can take minutes)
bswap worktrees --wait SECONDS  # read for that long, then print what it has
bswap worktrees --json        # schema bswap.worktrees/1: counts by state and one row per worktree
bswap worktrees --group safe|yours|local|work|kept  # only that group, rows and counts alike
bswap worktrees why <token>   # every rule for the Trash with its outcome for that folder, read now,
                              #   then its size measured now beside the last walk's figure
bswap worktrees trash <token> # move that one folder, in any group but kept, after saying what it holds and asking
bswap worktrees trash --tier safe|yours|local  # move one whole group after one question; never work
```

**Where it looks.** In the folders of live sessions and of every process of
yours (each leads to its repository), in Codex's `~/.codex/worktrees/`, and in one
folder you may name with the `worktree_root` setting (walked four levels deep, at
most once an hour). In the Belkins layout you choose that folder in the Settings
tab's Mac row, with the system's folder picker; the row shows the folder's name,
never its path. The setting is stored exactly as the picker gave it, and only a
value you write by hand that starts with `~` is read as your home folder. It also reads the Claude desktop app's own list of worktrees,
for the folders the app keeps. With no `worktree_root` it sees only what a live
session, a running process or Codex's folder leads to: on the Mac this was built
on, 147 worktrees of the 301 that a root at the Desktop found. Worktrees are found from git's own files, not from one app's
list. The view says how many repositories hold a worktree, of how many it searched
(`in 24 of 84 repositories`), and from which sources; a
repository none of them leads to is not counted, and the view does not call its
count complete. Reading status and history for every worktree took 84 s on a busy
Mac, so a plain `bswap worktrees` reads for a bounded time, prints what it has and
says plainly when the read is partial and how to read the rest (`--all`, or a
longer `--wait`).

**The states.** Each worktree gets the first that holds:

| State | What the row says | What it means |
|---|---|---|
| in use | `a session works here` / `a process works here` | someone works inside it now |
| kept by the app | `the app keeps it for a session` | the desktop app holds it for a session |
| locked | `locked` | someone locked it on purpose |
| recent | `changed 34 min ago` | something in it changed in the last 120 minutes |
| changes | `3 uncommitted or untracked` | files that no commit holds |
| only here | `2 commits on no branch: only this folder holds them` | commits no branch, tag or remote has: the folder's registration is all that keeps them |
| unmerged | `5 commits not in main` | commits the default branch lacks (as of the last fetch) |
| merged | `clean, merged into main (as of the last fetch)` | nothing in it that main lacks |
| gone | `git still lists it; the folder is gone` | git's record outlived the folder |
| unknown | `could not be read` | a read failed or timed out; never taken for clean |

Beside the state each row says who made it, from where it lives and never
guessed: `Claude Code` (under `<repo>/.claude/worktrees/`), `Codex` (under
`~/.codex/worktrees/`), `the app`, or `you, or unknown` (which covers
`<repo>/.worktrees/`, the place for hand-made worktrees). A merge done by a
squashed pull request cannot be seen without asking the host, and no network call
is made, so such work reads "unmerged" and is kept.

**Why it leads with what could be lost.** On the Mac this was built on, disk was
not short, and most worktrees held commits their default branch lacked. So the
view opens with `only here`, then `changes`, then `unmerged`, each with its count
and its oldest age; then what may go to the Trash; then the rest by state.

**The ten rules for the Trash.** Every folder is judged against ten rules, read
again immediately before the move; a read that fails never counts as a rule that
holds. A folder for which all ten hold is *offered* and is always in the `safe`
group. Rules 2 and 5 no longer decide on their own whether a folder may go: they
decide its group (below).

1. A registered worktree, not the main checkout: a real folder (not a link) whose
   `.git` points back to its own record.
2. Made by Claude Code (under `<repo>/.claude/worktrees/`).
3. Not locked, and not kept by the app: a folder the desktop app lists at all is
   kept (its pool for new sessions sits beside Claude Code's own folders), its list
   is read again at that moment, and if it cannot be understood nothing is offered.
4. `git status` is clean, untracked files included, and no tracked file is flagged
   to hide its edits from it (assume-unchanged, skip-worktree; so a sparse checkout
   is never offered).
5. Its commit is already in the default branch, as last fetched.
6. Every ignored file is a cache or build output that can be rebuilt, by its own
   name: `node_modules`, `.next`, `.turbo`, `coverage`, `playwright-report`,
   `test-results`, `.pnpm-store`, `.DS_Store`, `*.tsbuildinfo`, `next-env.d.ts`,
   `__pycache__`, `dist`, `build`, `.vercel`, `.astro`, `.nuxt`, `.output`,
   `.svelte-kit`, `.cache`, `.parcel-cache`, `.vite`, `.swc`, `.eslintcache`,
   `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.gradle`, `.dart_tool`,
   `Pods`, `.wrangler`, `.expo`, `storybook-static`, `.nyc_output`,
   `.ipynb_checkpoints`, `.venv`, `venv`, `target`, `.temp`, `*.egg-info`, and
   anything under `.husky/_/`. Anything else could be a secret or work; `out`,
   `tmp`, `logs`, `*.log`, `.local`, `.data`, `shots`, `media`, every `.env*` and
   `.secrets` are left out on purpose.
7. Nothing nested in it: no other worktree, repository or mounted disk.
8. No process of yours and no live session works inside it, read last, right
   before the verdict. If the panel cannot read its own working folder, or does not
   find itself in the process list, nothing is offered at all.
9. Nothing in it, or in git's record of it, changed in the last 120 minutes.
10. It is on the same disk as the Trash it would go to.

One more rule keeps a folder that an agent of a running session may still need.
An agent makes a worktree with no lock and often works in it with no process of
its own inside, so after 120 quiet minutes rule 9 alone would let it go. A
worktree made less than 24 hours ago is kept, with the words `made in a live
session` on the quiet line (`bswap worktrees why` says `made in a live session
of this repository, or of a folder that holds the repository or this folder`), when a live Claude Code session
of the same repository (its main checkout or any of its worktrees) started
before the worktree was made, or its start is not known. A session whose own
folder holds the repository's git folder, or the worktree itself, counts the
same way: one started in a folder above the main checkout, such as a folder of
several products or your home folder, is in no repository itself and makes
worktrees with `git -C`. While such a session runs, no worktree made after it
started is offered in its first 24 hours. The panel looks in two places: the
session registry, and Claude Code processes, by their folders. A process, a
folder or a scan that cannot be read counts as such a session, so the rule fails
closed. It decides only where no other rule keeps the folder, and after 24 hours
the other rules decide alone. Two cases this rule does not see: a session in an
unrelated folder that makes a worktree elsewhere, and a session whose folder
reaches the repository only through a symbolic link. The other rules are what
keep those folders.

`bswap worktrees why <token>` prints each rule with its outcome for one folder:
held, did not hold, or could not be read. It then measures the folder's size now
(`du` of that one folder, at most 10 s) and prints it beside the last walk's
figure, for example `Size: measured 1.4 GB now · at least 1.2 GB by the last
walk` (made from the command's own format); a measure that does not finish reads
`not measured`. The menu keeps no such figure.

**The groups.** Each folder's group comes from one fresh verdict, the first line
that holds:

| Group (panel name) | When | How it moves |
|---|---|---|
| kept (`Stay`) | rule 1, 3, 7, 8, 9 or 10 fails or could not be read; or `git status`, whether HEAD is on a branch, or the ignored list could not be read; or a tracked file hides its edits | never |
| `work` (`Hold work`) | uncommitted or untracked files, or HEAD on no branch that no branch or remote ref holds | one folder at a time, after a sheet that says what only that folder holds |
| `local` (`Hold local files`) | an ignored entry that is not on rule 6's list | as a group, after its own sheet, which says they hold ignored files that are not caches |
| `safe` (`Can go`) | made by Claude Code | as a group, after one sheet |
| `yours` (`Made by you or Codex`) | made by Codex, by hand, or unknown | as a group, after its own sheet, which says who made them |

A folder in `safe`, `yours` or `local` need not be merged: HEAD is on a branch,
or a branch or remote ref holds it, and the move never touches a branch. A folder
the desktop app lists is kept by rule 3 before any of this. At the move every rule
is read again, and the folder moves only when its fresh group is the one you
agreed to; one that changed group in the meantime is refused (`tier_changed`).
A single folder's Move also carries the time the row you saw was made (when its
own git folder was created): if the folder registered under that token now was
made at another time, or either time cannot be read, the move is refused as
`changed`, so a new folder made in place of the one you saw is never moved. A
group's move carries no such stamp and keeps its own rule.

**What the move does, and does not do.** One folder at a time goes to the Trash
of its own disk. Nothing is deleted, no branch is touched, and git's record of the
worktree is left alone, so a folder put back where it was works again at once.
That has two costs, and the question says both: the branch stays reserved (it
cannot be checked out elsewhere) until git's record is pruned, and putting the
folder back stops working once anything prunes that record (`git worktree prune`,
or a tool that runs it). While the panel runs, it remembers where the Trash put
each folder and offers Put back (across a change of its worktree settings too),
after checking that the Trash still holds that very folder and that its old place
is free. `bswap worktrees trash` does not remember: to
restore a folder it moved, drag it out of the Trash back to the place it came
from (for a folder made by Claude Code, its repository's `.claude/worktrees`
folder). The command asks `[y/N]` on a terminal and has no
`--yes`; with no terminal it moves nothing. It exits 0 only when the folder moved.
`bswap worktrees trash --tier safe|yours|local` moves every folder of one group
after one `[y/N]`; it never moves `work` folders, which go one at a time by token.

**In the panel.** The Mac tab's overview has a `Disk you can get back` card with
the size of `Can go` and its one filled button. The `Worktrees` page lists the
groups `Can go`, `Made by you or Codex`, `Hold local files`, `Hold work` and
`Stay`, each with its count, size and a plain line; only `Can go` has a button
there. Each group has its own page, its rows largest first: `Made by you or
Codex` and `Hold local files` have a quiet move button at the end of their page,
and each row in `Hold work` has its own `Move…`, in the group's `Show N more`
submenu too. Every move asks first. A local or
work row says what it keeps (`keeps .env, media and 2 more`). While a group
moves, its button turns into progress and Stop (which ends the batch after the
folder in hand), and every other move is dimmed. A folder the panel moved has
Put back. When no folder may go, the overview's disk card says why in one line,
from the engine's own counts, the commonest reason first: for example (from the
tests) `Nothing can go: changes (12), in use (3) and 4 more`, where `4 more`
counts folders; its tooltip lists every reason. While the read is still partial
it says `Nothing can go so far:`.

**Moved aside earlier.** Folders that an earlier tool moved aside sit in
`.ccd-trash` folders beside the repositories. The panel looks for them in each
main checkout, in its `.claude/worktrees` and `.worktrees` folders, and beside
every registered worktree, and shows one line on the Worktrees page and in
`bswap worktrees`: `Moved aside earlier: 3 folders, at least 1.2 GB` (the command
always says `at least`; the panel only while a size is partial, and `size not
read` when none was measured). Nothing offers to delete them and no name of
theirs is drawn. A folder there that git still registers as a worktree is an
ordinary row and is not counted in the line.

**Sizes.** On APFS, `du` overstates what removing a worktree frees, because
cloned files share their blocks. A size is the private size of the files that
folder alone holds, so it always reads `at least X`, and a group's figure is the
sum of its rows; a walk that did not finish says `(partial)`. Every row is sized
in the background, the groups that can go first, then the kept rows: 2 s of
walking in any 10 s, and none while Capacity reads the Mac as critical or
swapping. A walk that finished but met a listing it could not read gives no
size, never a smaller one. Sizes are kept in `worktree_sizes.json` in the panel's
data folder, keyed by token (no path, no name), and walked again when a row
changes or after 24 hours. The moved-aside folders' sizes are kept there too, as
`aside:` records keyed by a hash of the folder's device, inode and modification
time, so a restart does not walk them again.

**Privacy.** A worktree is named by its repository's folder name, its own folder
name and a token (`wt:` and a short hash). No path, no branch name and no lock
text reaches a row, a log line, JSON or a file. File names reach only a local or
work row, its sheet, the question of `bswap worktrees trash <token>` and
`bswap worktrees why`: at most three, the last part of
each path, cut at 32 characters; never a log line, a notification or JSON.

**The doctor.** `bswap doctor` adds one line under the Machine section: how many
worktrees it found, in how many repositories, and where to read the rest (`bswap
worktrees`). It reads no worktree's state, so the doctor stays quick. It is never an
issue, so `--strict` does not go red for it. Set `"worktrees_enabled": false` in
`settings.json` to switch the line and the panel's view off; `bswap worktrees`
still looks once when you run it, and notes that the setting is off.

## What it costs your machine

Measured against a 1.4 GB Claude corpus and a 15 GB Codex corpus:

| | |
|---|---|
| Idle CPU | **~0%** before Capacity (August 2026) — unchanged files are never opened; with Capacity on, 4.0% of one core on average over 46 minutes of v1.6.0 and 2.3% from its start over three and a half hours of v1.6.1 (6 December 2026; that day, up to the last CPU reading at 16:11:56 UTC, the panel's log named ten sessions at every turn of its answer) |
| Memory | ~55–85 MB before Capacity (August 2026); with Capacity and the control room on, 100 to 126 MB of footprint over three hour-long runs on 5 and 6 December 2026 (one reading every five minutes, 39 readings; one of them was 164 MB, and the next 115 MB) (`SPEC-CAPACITY.md` 20) |
| Steady tick | ~19 ms |
| First index | seconds to under a minute, in the background — the menu never blocks |

Transcripts are read incrementally: each file is remembered by size and
modification time, and only the bytes appended since last time are parsed.

The panel holds itself to a budget: `bswap doctor` compares its footprint with
`capacity_self_budget_mb` (150 MB by default, 32 to 8192) on one line, and a
footprint above it is a doctor issue; when its footprint stays above
`capacity_self_cap_mb` (1,024 MB by default) the panel restarts itself
([Capacity](#capacity-how-full-this-mac-is)).
In the default Belkins layout only the tab you are looking at is built, at each
rebuild of the menu; another tab is built when you open it, and its items are
inserted into the open menu. A test runs 200 rebuilds of the whole menu twice and
fails when both runs leave more than 64 KB behind, on the default tab, on the Mac
tab's Memory and Sessions pages, and with a tab switched in the open menu at every
rebuild. The
design record gives no measured figure for what building one tab saves.

## Privacy

**Everything stays on your machine.** The widget has no telemetry and no analytics.
There are two optional, public, zero-auth outbound metadata checks (both send zero credentials, tokens, emails, or paths and can be switched off completely):

1. **Belkins Usage Panel release check** (default: `"update_check_enabled": true`): performs a public, unauthenticated `GET` to GitHub Releases (`https://api.github.com/repos/Belkins/belkins-usage-bar/releases/latest`) — plus read-only inspection of `~/.claude-swap-backup/cache/update_check.json` with public PyPI metadata fallback (`https://pypi.org/pypi/claude-swap/json`) when `claude-swap` is installed — cached in `0o600` `update_check.json` with a **6-hour TTL** (30-minute backoff on failure). Disable completely with `"update_check_enabled": false` in `settings.json` or `BELKINS_UPDATE_CHECK=0` (preview locally with zero network I/O using `BELKINS_MOCK_UPDATE_VERSION=1.5.0`).
2. **Google Cloud Service Health feed** (default: `"antigravity_enabled": true`): performs a public, zero-auth read of `https://status.cloud.google.com/incidents.json` for Gemini/Vertex operational status in the `AGY` tab. Disable completely with `AGY: OFF` (`"antigravity_enabled": false`).

Turning off both (`"update_check_enabled": false` or `BELKINS_UPDATE_CHECK=0`, plus `"antigravity_enabled": false`) leaves **zero** default outbound network calls.

There are four opt-in credentialed network paths, and each runs only when you configure or enable it. The
first is [Telegram notifications](#telegram-optional), which POST one line of
text — the same line Notification Center shows — to your own bot (and, only if
you also enable `telegram_commands_enabled`, poll `getUpdates` restricted to
your own `chat_id`). The second is
the [live per-account Codex quota](#optional-a-live-row-for-each-of-your-codex-accounts), which
reads `https://chatgpt.com/backend-api/wham/usage` — your own account, with your
own login, for your own quota numbers. The third is
[token refresh](#refreshing-tokens), which POSTs one OAuth
refresh grant to `https://auth.openai.com/oauth/token` for a login of yours that
is about to expire. The fourth is the optional live Gemini Developer API model probe
(`https://generativelanguage.googleapis.com/v1beta/models`), which runs only when
`GEMINI_API_KEY` / `GOOGLE_API_KEY` or `0o600` `gemini_api_key.json` (`bswap agy key set`) is
configured and passes the key strictly in the `x-goog-api-key` header (never in query strings,
logs, or snapshots). Nothing is sent anywhere else, nothing is
uploaded, and no request contains transcript content. Your Codex access
token and Gemini API key are read from their `0o600` files, used only in their request header,
and dropped: they are never logged, never written to any file the widget creates,
and never shown in the menu. A credential file that other users can read is
refused rather than used. There are canary tests in `tests/test_privacy.py` that plant canary tokens/keys, run
full poll cycles and assert no canary reaches any file, log line, or menu
label — paired with companion tests proving each check can actually fail.

Your transcripts contain your source code and possibly your secrets. Records are
parsed as JSON — so content passes through memory, as it must for any parser —
but the indexers **extract only** token counts, the model name and a timestamp.
No prompt, completion, file content or tool output is ever stored, aggregated,
transmitted, or written to any file — there is a test that plants a canary secret in a
fixture and asserts it appears in none of the files the widget writes.

[Capacity](#capacity-how-full-this-mac-is) reads your processes' argument lists
and working directories in memory to recognise tools and name sessions; it shows
only a label and a folder's own name. A session name that is itself a path is
replaced by the folder's own name everywhere it would appear. To prove a live
Codex session it reads that process's `CODEX_HOME` and the paths of its open
files in memory, and shows only the folder's name, the account's alias and 13
characters of the thread id. The names of the containers inside the VM are shown
in the container row's submenu and printed by `bswap capacity containers`, and
are never logged or written to any file. The MCP figures keep only a server's
label and, from the transcripts, the server part of each MCP tool call's name,
as a count. The files Capacity writes are `room.json`, `tuning.json` and
`worktree_sizes.json` (below), with counts, sizes and words only.

State files are created `0600` in the install directory (with `logs/` and `codex-accounts/` at `0700`, and `~/Library/LaunchAgents/com.cc-usage-widget.plist` at `0600`):

| File | Contains |
|---|---|
| `rollups.json` | per-day, per-model token counters |
| `scan_state.json`, `codex_scan_state.json` | absolute path, size, offset per transcript |
| `codex_scan_state_quota.json` | your most recent Codex subscription quota |
| `scan_state_dedup.json` | request IDs seen today, for de-duplication |
| `attribution.json` | per-day, per-project notional cost & token attribution (worktrees collapsed) |
| `audit_state.json` | daily self-audit drift ledger & last repair timestamp |
| `belkins_shop.json` | Belkins Companion XP, SparkCoins, Cyber-Form, Boss Raid & Vault save state |
| `.bswap_last_switch.json` | timestamp/slot of the last explicit `bswap` switch (suppresses false ghost-flip alerts) |
| `.widget_wake.json` | `0o600` monotonic `seq` + scope names for `<250ms` `SIGUSR1` CLI-to-panel wakes — zero PII |
| `widget.lock` | `0o600` `flock`-held single-instance lock carrying the live panel PID |
| `codex_accounts.json` | *(live Codex quota only)* account ids, your aliases, order — no token |
| `.codex_accounts.json.lock` | *(live Codex quota only)* `0o600` `flock` sidecar serializing Codex registry updates & switches |
| `codex_quota_snapshots.json` | *(live Codex quota only)* the last quota reading per account — no token |
| `codex-accounts/<id>/auth.json` | *(live Codex quota only)* one Codex login (`0o600`), written by `codex login` — and by the panel when [token refresh](#refreshing-tokens) rotates it (on by default; Settings → Refresh Codex logins automatically turns it off) |
| `notify.json` | *(Telegram notifications only)* your bot token and chat id (`0o600`) |
| `notify_state.json` | which transitions have already been announced — no figures, no names but your own aliases |
| `history.sqlite` | the long-term copy of `rollups.json` — same counters + 90-day bounded 15m `quota_samples_ring` (with legacy `quota_samples` read fallback), kept past the window |
| `dashboard.html` | *(Command Center)* the offline HTML page **Open Command Center** / `bswap dashboard` last rendered |
| `backup-state-<ts>/` | a copy of the state files above, taken before a **Rebuild cost index** |
| `antigravity_snapshot.json` | *(Antigravity tab)* cached read-only Antigravity surfaces, GCP health & model availability — no secrets or emails |
| `antigravity_statusline.json` | *(optional CLI hook)* sanitized quota bucket snapshot written by the `bswap agy hook` statusLine command |
| `gemini_api_key.json` | *(optional live Gemini probe)* `0o600` Gemini Developer API key written via `bswap agy key set` — sent only via `x-goog-api-key` header, never logged |
| `update_check.json` | *(optional update checker)* `0o600` cached public release version metadata (6h TTL / 30m failure backoff) — no secrets, tokens, emails, or paths |
| `room.json` | *(Capacity)* the panel's last answer to "is there room for one more agent": the verdict, its two halves, the reasons, the headroom, counts of sessions and helpers, and the heavy-check queue as `{running, waiting, free}` (`null` when the queue is not installed or is off) — no name, no path, no session id, no account |
| `tuning.json` | *(Capacity)* daily counters for the tuning findings, kept 35 days: counts and sums only — no name, no path, no package label |
| `worktree_sizes.json` | *(Worktrees)* each worktree's last measured size, keyed by token, and `aside:` records for the moved-aside folders, keyed by a hash of the folder's device, inode and modification time — no name, no path |
| `shims/` | *(optional `bswap shim on`)* shell wrapper routing `claude` through `bswap claude` |
| `settings.json` | your preferences (`0o600`, auto-reloaded on external CLI edits) |
| `logs/widget.log` | *(inside `0o700` `logs/`)* only if you use `--launch-agent`; trimmed to its newest half once a day past 5 MB, and a warning that repeats within an hour is written once, then as `(repeated N times since HH:MM)` |

If [claude-swap](https://github.com/realiti4/claude-swap) is installed, *it*
talks to Anthropic to read your own account quotas. That is its network activity,
on your behalf, not ours.

## About the dollar figures

They are **notional**: what your usage would cost at published API list prices.
You are on a flat-rate subscription, so this is **not a bill** — it is a
burn-rate signal, and a decent answer to "is this subscription worth it".

Prices come only from vendors' published tables and are dated, so a rate change
applies from the day it took effect. **A model we don't have a published price
for shows its token count at `$0` and is named in the menu.** Prices are never
guessed — if you see an unpriced model, please
[open an issue](../../issues/new?template=unpriced-model.yml) with a link to the
published rate.

Priced today (Anthropic's table re-verified 2026-09-09, with Opus 5.5 and
Fable 5.1 read 2026-09-23, and Fable 5.2 added 2026-11-11; OpenAI's updated through `gpt-6.2-astra` / `gpt-6.2-sol`): Anthropic's Fable 5.2, Fable 5.1, Fable 5, Mythos 5, Opus 5, Opus 5.5, Opus 4.8, Sonnet 5,
Sonnet 4.6 and Haiku 4.5; OpenAI's `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6-astra`,
`gpt-6.1-sol`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.6-sol` / `-terra` / `-luna`, `gpt-5.5`,
`gpt-5.4` and `gpt-5.4-mini`, with cache writes at OpenAI's published "Cache
writes" rate where it prints one. `codex-auto-review` has no published rate
and stays at `$0` by design; any other unpriced model with heavy use in a day
[notifies you](#notifications) once.

## History and export

`rollups.json` only keeps `lookback_days` (30 by default), and Claude Code
prunes `~/.claude/projects` on its own schedule, so once a day ages out there is
nothing left to rebuild it from.

The widget therefore keeps a second copy in `history.sqlite`, in the install
directory, `0600`. It is a mirror of the same per-day, per-model token counters
— no prompt, path or session text, the same as everything else the widget writes
— and it is **append-only**: days are added and corrected, never removed. A
rebuild or a repair that lowers a figure is copied across, so the long-term
record cannot preserve a number the live store has since fixed.

Under **Cost** in the menu, once the mirror has actually recorded something:

* **Export usage (CSV)…**
* **Export usage (JSON)…**

Both write `~/Downloads/usage-bar-<today>.csv` / `.json` and reveal the file in
Finder. Before the first scan has finished — and on a machine where history is
off — the two items are replaced by a single `! history: nothing recorded yet`
line, because a file with a header and no rows is not an empty answer: read back
a week later it is the claim that nothing was spent. Each row is one day × one
model:

| Column | Meaning |
|---|---|
| `day`, `vendor`, `model` | the cell |
| `input`, `output`, `cache_read`, `cache_write_5m`, `cache_write_1h`, `total_tokens` | the counters |
| `usd_at_record_notional` | what that day cost at the rates in effect **on that day** |
| `usd_at_today_rates_notional` | the same tokens repriced at **today's** table |

Two dollar columns, because a price change should read as a difference rather
than quietly rewrite your past. Both are [notional](#about-the-dollar-figures).

To switch the mirror off, set `"history_enabled": false` in `settings.json`; the
file is then never opened or created, and the Cost section goes back to exactly
what it drew before this feature existed — no export items, and no line about a
mirror you deliberately turned off.

## The Command Center dashboard

**Open Command Center** (or `bswap dashboard [--no-open] [--path <file>]`)
atomically writes one offline HTML file (`dashboard.html`, `0o600`, titled
**Belkins Usage Panel — Command Center**) and opens it in your browser. It is
regenerated fresh on every open — including on-the-fly from the CLI — with the
timestamp printed at the top and a sticky section jump bar (`<nav class="toc">`).

It answers the questions a menu cannot: how the last 30 and 90 days compare,
your **Subscription ROI** multiple against flat-rate seat spend (`monthly_subscription_usd`),
**Prompt-cache efficiency** (cache hit ratio and notional dollar savings vs uncached input),
how tokens and notional dollars split by vendor, by model, and **by project** (with 7d/30d/90d
live repricing and automatic git worktree collapsing), how each vendor's model mix moved day
by day, which windows each account is currently sitting in, a **7-day Fleet Reset Timeline**,
an **Antigravity & Gemini Models** availability section with date-aware sunset/retirement badges
(`Sunsetting today` / `Retired`), and how much volume is unpriced.

Workflow swarms count toward the session that ran them. When one ran today, the
menu's Cost section adds `today's top workflow runs` (`wf_<id> · <project>`,
tokens, notional $; behind **Settings ▸ Cost by project**), and the dashboard's
`Workflow runs` table splits today's and yesterday's runs by phase, model and
dearest agent. Phase and agent names are read from the run's own
`journal.jsonl` and never stored.

Everything about the file is deliberate:

* **It loads nothing.** Inline CSS, inline SVG, no `<script>`, no CDN, no
  network of any kind. It is a record of your spend, so it does not announce
  itself to anyone, and it will still render years from now with no library
  available.
* **Light, dark, print & accessible.** Follows `prefers-color-scheme` with WCAG
  AA contrast, includes `@media print` styling for clean PDF export, and adds
  `role="img"` / `aria-label` descriptions to every SVG chart and meter.
* **Every number is a measurement.** Compact figures (`1.2M`) sit beside their
  exact integers so the page reconciles against the menu, unpriced models are
  named with their token magnitude and never given a dollar amount, and an empty
  store renders an honest empty state rather than sample data.
* **Days inside the 30-day window come from the live store; older days come from
  `history.sqlite`.** Where both hold a day the live store wins, because a
  rebuild or an audit repair lands there first.
* **What is not measured is not drawn.** `history.sqlite` records a 90-day
  bounded 15-minute `quota_samples_ring` (with read fallback to legacy
  `quota_samples`, keyed by vendor + sanitized alias, never tokens or emails),
  so the "hours at the wall" panel reports measured 7-day wall time once samples
  exist and honestly states when no history has been recorded yet instead of
  estimating one.

To switch it off, set `"dashboard_enabled": false` in `settings.json`: the menu
item disappears and no `dashboard.html` is ever written or opened.

### Rebuilding, and undoing a rebuild

**Settings ▸ Rebuild cost index** re-reads every transcript from the start. It is
the right move after a corrupt scan state or a suspicious total — but it is not
free: a day whose transcripts Claude Code or Codex has since pruned cannot come
back, so a rebuild can legitimately produce *less* than it destroyed.

So it snapshots first. Before anything is cleared, `rollups.json`, the scan
states and the dedup sidecar are copied into `backup-state-<timestamp>/` in the
install directory, and the confirmation dialog names that directory before you
agree to anything. If the copy cannot be written, the rebuild does not run.

**Settings ▸ Restore last backup…** puts them back. Indexing then stops until you
relaunch the widget: a scanner reads its offsets once, so a running process
holds the *post*-rebuild offsets while the files on disk are the *pre*-rebuild
ones — scanning on would double-count and saving would undo the restore. The
menu says so in the diagnostics block, the restored figures are shown, and a
relaunch picks everything up normally. Backups are never deleted by the widget.

## Troubleshooting

<details>
<summary><b>No icon appeared in my menu bar</b></summary>

The most common first-run problem, and usually not a crash — check
`ps aux | grep cc_usage_widget` first.

macOS assigns menu bar slots by a stored per-app position. On a **full menu bar**
(very likely on a notched MacBook), an item with no stored position silently
loses arbitration and is never drawn — no error anywhere. The widget seeds its own
position to avoid this, but if the bar is genuinely full something has to give.

The full title grows with live alerts, so an item that fitted yesterday can
lose its slot after a reboot. The widget notices and falls back to the compact
title on its own within about a minute (`title: status item hidden by a full
menu bar` in `logs/widget.log`); if even that does not fit:

Fixes, in order:
1. Quit a menu bar app you don't need and restart the widget.
2. Shrink the widget: **Settings → title** — turning the cost text off leaves an
   icon-only item roughly a third of the width.
3. Confirm it is otherwise healthy: `./run.sh --dry-run` prints the composed menu
   and every path it uses, without touching the menu bar.
</details>

<details>
<summary><b>The accounts section says claude-swap is not installed</b></summary>

Expected — account bars, switching and auto-switch come from
[claude-swap](https://github.com/realiti4/claude-swap). Cost tracking and the
Codex section work fine without it.
</details>

<details>
<summary><b>Cost says "indexing…"</b></summary>

The first scan is still running. It shows `indexing…` rather than a partial
number that would look like a real total. Large corpora take under a minute.
</details>

<details>
<summary><b>What the newer <code>bswap doctor</code> lines mean</b></summary>

* **The earlier SwiftBar capacity plugin is still installed.** The panel's
  Capacity replaces it. The line names the plugin's file and says to remove it
  from SwiftBar's plugin folder (SwiftBar's own menu opens that folder). In
  `--json` it is `swiftbar_plugin: {installed, file}`, with no path.
* **Sessions that moved to another account, ask for an account, or lost their
  thinking.** One line per kind, with the count and the slot numbers, and each
  line is an issue. Answer an asking session in that session; see
  [Followers vs Pinned Sessions](#claude-code-21333-ownership-prompt-followers-vs-pinned-sessions)
  for the ways forward.
* **`Panel budget: …`** under Machine: the panel's own footprint against
  `capacity_self_budget_mb` (150 MB by default). Above the budget it is also an
  issue.
* **An MCP finding** under Machine (`ℹ MCP servers: …` or `ℹ MCP server … runs
  in …`): at least half of three or more sessions that run MCP servers called
  none since yesterday, or one kind of server runs in three or more sessions and
  was called in fewer than half, with what they hold. It is never an issue
  and changes no exit code; a server is switched off per project in Claude
  Code's own settings, which the panel never edits.
* **`bswap hooks status`** says when the installed hook text is from an earlier
  build (``Older hook text: run `bswap hooks on` to replace it with this build's.``).
</details>

<details>
<summary><b>install.sh says Python 3.12+ is required</b></summary>

macOS ships Python 3.9, which cannot run this. Install
[uv](https://docs.astral.sh/uv/) (it brings its own Python) and re-run
`./install.sh`.
</details>

## Development

```bash
python tests/test_cost_math.py     # Claude cost math
python tests/test_codex.py         # Codex extraction
python tests/test_privacy.py       # the canary: no transcript content escapes
python tests/test_regressions.py   # everything previously broken
python tests/test_statebackup.py   # the backup taken before a rebuild
```

Each file is its own runner (there is no test framework to install) and exits
non-zero on a failure. `.github/workflows/tests.yml` runs **every**
`tests/test_*.py` on a macOS runner that has neither `~/.claude` nor `~/.codex`
— which is the point: most of the guarantees below are claims about a machine
with no corpus, and only a machine with no corpus can check them.

The tests are the interesting part of this repository. AI transcript accounting
is full of traps that produce a *plausible wrong number* rather than an error —
cumulative counters that reset mid-session, cached tokens that are a subset of
input rather than an addition, a model attribution that has to survive a scan
resuming mid-file. Each has a test that fails on the naive implementation.

Design notes: [docs/SPEC.md](docs/SPEC.md), [docs/SPEC-CODEX.md](docs/SPEC-CODEX.md).

## Credits

Account features build on [claude-swap](https://github.com/realiti4/claude-swap)
by [@realiti4](https://github.com/realiti4) — a separate project, gratefully used.

## Disclaimer

Not affiliated with, endorsed by, or sponsored by Anthropic or OpenAI. "Claude",
"Claude Code", "Codex" and "ChatGPT" are their respective owners' marks, used
only to describe what this reads. Pricing is reproduced from public pages and may
be out of date — check the vendor's own page before making decisions about money.

MIT licensed.
