# cc-usage-widget — Capacity (machine headroom and the live AI fleet)

**Status: built.** Phase 0 (§11), the Stop slice (§12.9), the control room (§13.10), worktrees (§14.10), the
widget (§15.10, §15.11) and wave 4 with 4b (§16.5 to §16.8) are built and merged; where an "as built" section
differs from the design text before it, the "as built" section is what the code does. The paragraph below is the
status of the first draft, kept as written.

**First draft: proposed, not built.** Design of 2026-12-04, revised the same day after an adversarial
review by two readers on another model (§10 lists what they changed). It follows the shape of
`SPEC-CODEX.md`: evidence first, then the traps (each becomes a fixture test), then the deltas to
the code that exists, then a definition of done per phase. One fix found on the way is shipped and
one fault is found and not fixed; both are named at the end of §1. Everything else is a proposal.

**Where the idea comes from.** Belkins' CTO wrote a SwiftBar plugin, "Claude Code capacity" 2.0,
and a write-up, "Mac Tuning for Claude Code". The plugin puts one figure in the menu bar: how many
more Claude Code sessions fit in memory. Behind it are RAM, pressure and swap; CPU load, heat and
the busiest processes; every session by memory with its three largest children and its title from
the Claude desktop app; leftover developer processes with a Stop row; the Docker VM and its
containers; disk; the desktop app's worktrees sorted into five groups, with a guarded move to the
Trash for lost ones; and one notification when memory runs low. The write-up measures four causes
of a 48 GB Mac running out of memory and fixes each. This spec keeps that idea and most of that
list. It puts them inside the panel, which already knows the accounts and the live sessions, widens
them to every AI tool on the Mac, and changes the parts that gave a wrong answer on a second
machine.

---

## 1. Evidence base

Measured on 2026-12-04 on one 48 GB MacBook (18 cores, macOS 26) with the panel's own interpreter
(Python 3.13, PyObjC 13.1), unless a row says otherwise. Sizes are binary units (1 GB = 1,024 MB),
as Activity Monitor and `top` print them. The probe scripts and their raw output are in
`.research/probes/` of the working checkout, untracked.

| # | Fact | How it was established |
|---|---|---|
| E1 | `ps` RSS and physical footprint disagree most when it matters. The user's processes summed to 24.2–32.8 GB of RSS and 68.1–71.5 GB of footprint on 48 GB of RAM, with 23.9–27.1 GB of swap in use. | `proc_pid_rusage(RUSAGE_INFO_V2)` against `ps -axo rss=` over about 600 processes, two passes |
| E2 | One process showed 172–233 MB of RSS and 9,015 MB of footprint (8,786 MB of it compressed, counted at its size before compression). It was this panel. Its growth had been noted twice before without a cause: 5,350 MB on 19 Nov and 15 GB after 2 days 15 h on 24 Nov 2026. | the same passes, cross-checked with `top -stats mem,cmprs` and `footprint` |
| E3 | A libproc pass over every process the user can read takes 4–5 ms in-process. The plugin's two `ps` calls alone take 100–134 ms; by a reading of its script (not measured) one refresh starts about 40 processes, every 10 s. | `time.perf_counter` around both, same minute |
| E4 | libproc's short process name is **not** `claude` for the Claude Code CLI. It is the version file's name (`2.1.336`), because the executable is `~/.local/share/claude/versions/<version>`. A port that matches on the short name finds no sessions. | the first probe run found 0 sessions where `ps` found 13; `argv[0]` or the executable path found the same 13 |
| E5 | Claude Code keeps a registry of live instances, one file per process: `~/.claude/sessions/<pid>.json` with `pid`, `procStart` (`'Tue Dec  1 09:03:23 2026'`), `sessionId`, `cwd`, `name`, `kind`, `entrypoint`, `status` (`busy`, `idle`, `waiting`, `shell`), `statusUpdatedAt`, `waitingFor`, `version`. `fleet.py` reads it. Every terminal session wrote `kind: interactive, entrypoint: cli`. One `claude -p` run wrote `kind: interactive, entrypoint: sdk-cli`. No session started by the Claude desktop app was live, so what those write is unknown. | read of 9 live records; `fleet.py:9-19, 69-111` |
| E6 | A Claude Code session's process tree cost 525 MB of footprint on average over 9 roots (4.62 GB together), and 579 MB on average, 607 MB at the median, over the 8 interactive ones. By RSS: 369 MB. The CTO's write-up says about 550 MB. | tree sums per session root |
| E7 | Claude Code sessions were 4.6 GB of about 71 GB. Grouped by executable path, the rest was: a browser at 20.6–20.7 GB (59 processes), Antigravity at 12.8–13.3 GB (its `language_server` alone 8.8 GB), this panel at 8.8 GB (9,015 MB), the Docker Desktop VM at 4.5 GB, the ChatGPT app with its Codex server at 3.3–3.4 GB, the Claude desktop app at 1.4 GB. | grouping by executable path, footprint |
| E8 | Grouping by path misattributes. Codex runs inside `ChatGPT.app` (`…/codex-cli/CodexCLI.app/…/codex`). Walking the tree from the ChatGPT app's root found 63 descendants and 3,691 MB, 43 of them (440 MB) outside the bundle, among them 34 processes of a deploy CLI started by a Codex agent. Antigravity started its own copy of a browser, which the path grouping had counted under the browser. | a reviewer's tree walk; the executable paths in the probe |
| E9 | The plugin's leftover rule (mine, parent is launchd, executable is a dev tool) matched 4 processes. Two were launchd jobs: this panel (`XPC_SERVICE_NAME=com.cc-usage-widget`) and a helper of another app (`com.openai.…`). One still held a controlling terminal. One was a true leftover: a 72-hour-old `node` with four headless-browser children, 69 MB together. | the rule re-run in Python; one environment key through `KERN_PROCARGS2`; `proc_bsdinfo.e_tdev` |
| E10 | A Gradle daemon (3.8–4.4 GB with its child, parent launchd, started from a terminal 0.8 h earlier) was alive on the same Mac. A rule that calls every launchd-parented descendant of an ended session an orphan would have stopped it. | `argv` match, footprint |
| E11 | `XPC_SERVICE_NAME` tells a launchd job from a terminal descendant only when it can be read. Of 254 launchd-parented processes of the user, 218 gave no value, 12 a job label, 11 `0`, 13 `application.…`. The panel's own children gave none. | one key read per process |
| E12 | The plugin's headroom figure read `+19` (RSS basis; `+13` on footprint) while the Mac had 23.9 GB in swap, the kernel reported memory pressure "warning", and the 1-minute load was 37–58 on 18 cores. | the plugin's formula on that sample |
| E13 | "Available" depends on what is counted. At 09:42 the plugin's pool (free, inactive, speculative, purgeable) was 12.0 GB and gave `+13`. Counting file-backed pages instead of inactive ones, which is what Activity Monitor leaves outside "Memory Used", gave 6.7 GB and `+4`. Swap in use was 18.3 GB and pressure read normal. At 09:25 the kernel called memory "67 % free" with 26.4 GB in swap and 57.8 GB held in the compressor (in 9.5 GB of RAM). | `vm_stat`, `sysctl vm.swapusage`, `kern.memorystatus_level` |
| E14 | The plugin's `sh()` helper strips `"` and wraps in double quotes (line 218), then passes a leftover's working directory to `system("test -d " …)` in awk (line 405). Inside double quotes `$`, the backtick and the backslash stay live: a `$(…)` in a folder name is executed. Its Stop action re-checks only "parent is launchd and the user is me" (lines 76–80), with no start time, before a dialog that can stay open; "Stop all" reads pids from the last refresh's file. | a harmless reproduction of the helper (the substituted `echo` ran); reading |
| E15 | The panel starts about 19 `/usr/bin/security` children in a burst roughly every 30 s: keychain reads by the accounts refresh. Each fork writes one `MallocStackLogging` line: 26,332 of the 34,133 lines in `widget.log`. None is a `ps`. | two child watches that re-read each child's executable after exec: 19 of 21 in 40 s, and a reviewer's 48 of 54 in 180 s |
| E16 | The panel's normal shutdown exits with status 0. launchd showed `last exit code = 0` after two graceful restarts. With `KeepAlive {SuccessfulExit: false}`, a panel that quit that way on its own would not come back. | `launchctl print`; `install.sh:284-288`; `rumps` quits through `NSApplication terminate` |
| E17 | The libproc readings match the tools. Start time against `ps -o lstart=`, working directory against `lsof -a -d cwd`, footprint against `top -stats mem`, on four processes. All 8 live registry records equal `floor(start)` formatted in UTC. The evidence Mac's local zone is GMT, so that last check cannot tell UTC from local time. | a reviewer's cross-check |
| E18 | Footprint is steady enough to rate. Over two minutes at 5 s, eight processes of 1.25–8.9 GB moved by at most 16.6 MB per step, and the largest growth in any 60 s was 36 MB. | a reviewer's sampling |
| E19 | Thermal state is readable in-process: `NSProcessInfo.processInfo().thermalState()` returned `fair`. The plugin compiles a Swift helper for it and also runs `pmset -g therm` every refresh. | PyObjC call in the panel's interpreter |

Found in the same session:

* **Shipped 2026-12-04 (local commit `12a4a3c`).** The panel leaked the whole window list on every
  title-fit check: about 320 KB per call, a call every 2 to 3 s, 417–478 MB an hour measured. A
  panel up 21 h 37 min held 9,015 MB against the README's 55–85 MB. See `CHANGELOG.md`.
* **Found, not fixed.** In automatic icon-only title mode the 2 s title-fit gate is never re-armed
  (`app.py`, `_check_title_fits`: the early returns come before `self._title_fit_checked_at = now`),
  so the recovery probe runs on every 1 s tick.
* **Found, not fixed, not Capacity's.** The keychain reads of E15. Caching or batching them is a
  change to the accounts refresh.
* **Found, not fixed, cause unknown.** After the fix the panel still grows slowly: about 570
  bridged strings a minute (0.24 MB a minute of heap), in step with menu rebuilds, while the
  counts of menu items and views stay flat. Three suspects were tested in fresh processes and
  cleared: the fixed helper, tooltips on views, and the operation-queue hand-off of the fast
  repaint (which by itself leaks about 1 KB per repaint). The self check of §4.9 is the seatbelt
  until it is found.

## 2. The traps

Each trap is a way the obvious implementation is wrong. Each gets a fixture test in
`tests/test_capacity.py`.

### 2.1 RSS is not memory use (E1, E2)

Resident size leaves out pages the kernel compressed or swapped. A process that is leaking, or one
that sat idle under pressure, shows a small RSS and a large footprint. Activity Monitor's Memory
column and `top`'s MEM are the footprint. **Every memory figure in Capacity is
`ri_phys_footprint`.** RSS is collected only to show how much of a process is compressed.

Footprint is not occupancy either. It counts a compressed page at its size before compression,
so a process whose footprint is mostly compressed costs less real memory than the figure says:
an earlier measurement on the same Mac (24 Nov 2026) found that ending a panel with a 15 GB
footprint moved swap by 8 MB. Footprint says who has claimed memory and who is growing. It is
shown with its compressed share beside it, and never as "RAM in use".

### 2.2 A pid is not an identity

Between the sample that drew a row and the click on it, a pid can belong to another process. Every
reference to a process is `(pid, start time in microseconds)`, and every action reads the process
again and compares both before it does anything.

### 2.3 "Parent is launchd" is not "orphan" (E9, E10, E11)

Four kinds of process have launchd as their parent and must never be offered for stopping:

* a launchd job, or anything that carries a job's label;
* a daemon built to outlive the command that started it and to be shared (a Gradle or Kotlin
  daemon, a build server, a file watcher, a terminal multiplexer);
* a process that still holds a controlling terminal;
* a process whose origin cannot be read. `XPC_SERVICE_NAME` has three answers, not two: a label
  (a job), `0` or `application.…` (it descends from an interactive session), and nothing (unknown).
  Unknown is never treated as interactive.

### 2.4 "Available" is not "idle" (E12, E13)

Inactive pages are mostly anonymous memory that the kernel can reclaim only by compressing or
swapping it. Counting them as room is how a Mac with 24 GB in swap reads `+19`. Capacity counts
what can be handed out without compressing anything: free, speculative, purgeable and file-backed
pages. On the same sample that is the difference between `+13` and `+4`.

### 2.5 The short process name is not the tool, and the path is not the owner (E4, E8)

A tool is recognised by `argv[0]`, by executable path and, where one exists, by its own registry;
never by `pbi_comm`. A process belongs to the nearest ancestor that is a tool's root, not to
whatever bundle its executable sits in: an agent's children and a tool's own browser are the
tool's.

### 2.6 No shell (E14)

Capacity never builds a command line from a path, an argv or a title. Existence checks are
`os.path.isdir`; signals are `os.kill`. Where a subprocess is unavoidable (§4.7) it goes through
`contracts.spawn_run` with an argument list.

### 2.7 The monitor is a process too, and launchd restarts only failures (E2, E16)

The panel had the third largest footprint on the Mac it was meant to watch, and nothing in it
noticed. Capacity samples the panel's own footprint on every pass. A self-restart has to exit
with a non-zero status, or launchd leaves the panel down.

### 2.8 A publish is a full menu rebuild

Every publish schedules a rebuild of the whole menu, and the default theme builds all seven tabs
each time (`app.py:6658-6668`, `themes/belkins.py:6460-6546`). Capacity samples often and
publishes only when something a person can see has changed (§4.2).

### 2.9 Reading a process is reading someone's work

An argv can hold a token. A working directory names a client. Capacity shows a *label* (the
runtime and the script it runs, for example `node vitest`) and a *place* (the folder's own name, or
the worktree's), never a full argv, and persists neither. The only environment value it reads is
`XPC_SERVICE_NAME`.

### 2.10 A Mac can live under pressure

The evidence Mac sat at pressure "warning" with a load of two to three times its core count for
the whole session. A state that is raised whenever that is true is raised all day, and a
notification tied to it is noise. States need a window to be raised and a looser one to clear, and
a notification marks entering a state, never staying in it (§3.2).

## 3. What it shows

### 3.1 The rows

* **Machine.** Memory wanted against RAM, swap in use and how fast it is growing, what sits in the
  compressor, pressure, CPU busy and load against cores, thermal state, and disk free of total.
  The busiest five processes, each tied to its session or tool.
* **Sessions.** Each live Claude Code session the fleet already lists gains its tree's footprint,
  its CPU share and its three largest children (usually MCP servers and test runners). The row
  keeps what the fleet knows: name, account, pinned or following the default login, status, and
  Open folder. The status is shown per row today (`app.py:1887-1888`); what is new is a line that
  gathers the waiting ones and says for how long, from `statusUpdatedAt`: "2 sessions are waiting
  for you: 14 min, 3 min".
* **Desktop-app sessions.** Sessions started by the Claude desktop app take their title from the
  app's own records, as in the plugin, and the section counts the sessions that are open in the app
  and not running, with a hint when that number is large (§4.4).
* **Tools.** One row per tool found running: the Claude desktop app, ChatGPT / Codex (one product,
  one row, each `codex` process a session under it), Antigravity, Cursor, Gemini CLI, local model
  servers, the container VM. A row is the footprint of the tool's whole tree, with its largest
  member named.
* **Other heavy apps.** Any other app tree above 1 GB, so the list explains the memory even when AI
  tools are not the cause. On the evidence machine the largest single holder was a browser (E7).
* **Leftovers.** Proven first, each with its evidence ("its session ended 14:02", "folder
  deleted", "detached, 72 h", "origin unknown") and the size of its whole tree.

### 3.2 The headroom figure and the states

```
available   = free + speculative + purgeable + file-backed pages
per_session = median footprint of the live interactive Claude Code session trees, 550 MB when there are none
N           = max(0, floor((available - reserve) / per_session))
```

The plugin uses the mean with a 0.8 GB fallback. The median is used here because one session
holding several gigabytes should not shrink the figure for all the others, and 550 MB is the
write-up's own number (E6).

**In the menu the number always shows**, with the state beside it and one sentence that explains
it ("+4 · 18.3 GB already in swap"). The states:

| State | Raised when | Cleared when |
|---|---|---|
| few left | `N <= capacity_notify_left` for 1 minute | `N >= capacity_notify_left + 2` for 2 minutes |
| swapping | swap in use grew by 1 GB or more inside 10 minutes; or pressure has read "warning" for 5 minutes while `N <= capacity_notify_left` | no growth for 10 minutes and pressure normal for 2 |
| critical | pressure has read "critical" for 30 s | below critical for 2 minutes |
| heat | thermal state serious or critical for 1 minute (since 13.10: the thermal pressure level heavy or above) | nominal or fair for 2 minutes (since 13.10: nominal or moderate) |
| cpu | the 5-minute load is 1.5 times the core count or more **and** the host was under 10 % idle over those 5 minutes | 25 % idle or more for 2 minutes |

When several hold, the one shown is the first of: critical, swapping, heat, cpu, few left.

**In the title** the token is off by default (`title_show_capacity`), because a quiet machine must
render a byte-identical title (`tests/test_regressions.py:6929`). When it is on it reads `+N`,
tinted by the state, and `mem!` only in the critical state, where no number means anything. Only
the critical state, a runaway and the self check raise the existing attention badge; the others
are menu states.

### 3.3 What it says when it does not know

The repository's honesty rule applies (`fleet.py:21-32`): a figure that could not be read is a
note, never a guess. A pass that failed says so and keeps the previous figures marked stale; it
does not draw zeros. A tool whose registry could not be read is counted as a tool, not as sessions.

## 4. Architecture deltas

### 4.1 Two new modules, both stdlib only

`cc_usage_widget/procs.py` — the libproc layer. `ctypes` over `/usr/lib/libproc.dylib` and
`sysctl`. It exposes a `ProcTable` protocol with one production implementation and is the only file
that knows a struct layout (verified against the system tools, E17):

| Call | Source | Gives |
|---|---|---|
| `pids()` | `proc_listallpids` | every pid |
| `info(pid)` | `proc_pidinfo(PROC_PIDTBSDINFO)`, 136 bytes | parent, effective and real uid, start time with microseconds, controlling terminal |
| `usage(pid)` | `proc_pid_rusage(RUSAGE_INFO_V2)` | footprint, resident size, CPU time (mach ticks, scaled) |
| `cwd(pid)` | `proc_pidinfo(PROC_PIDVNODEPATHINFO)`, 2,352 bytes | working directory |
| `argv(pid)`, `env_value(pid, key)` | `sysctl(KERN_PROCARGS2)`, cut at `argc` | argument list; one named variable |
| `path(pid)` | `proc_pidpath` | executable path |
| `host()` | `host_statistics64`, CPU ticks, `vm.swapusage`, `kern.memorystatus_vm_pressure_level`, `os.getloadavg`, `os.statvfs` | page counts, CPU idle, swap, pressure, load, disk |

"Mine" means the effective and the real uid are both the user's. The module imports cleanly
anywhere and returns an `Unavailable` result off macOS or when a call fails. CPU percent comes
from the difference in CPU time between two passes, so there is no `top`.

`cc_usage_widget/capacity.py` — the engine. Pure over a `ProcTable`, the fleet's session rows and
its own previous state. It owns the tool signatures and the shared-daemon list (data tables), the
tree accounting, the lineage memory, the headroom model, the states with their windows, the
runaway rules and the self check. A `CapacityMonitor` wraps it the way `AntigravityMonitor` wraps
its collector (`antigravity.py:2165-2300`): paced, thread-safe, with a diagnostics ring and an
injectable table and clock for tests.

### 4.2 The worker job

The Antigravity trio is the template (`app.py:4354-4403`): `_capacity_interval()` clamped by
`SETTINGS_BOUNDS`, `_capacity_due_at(now)` in the `min()` of deadlines at `app.py:4039-4042`, and
`_run_capacity_job()` which re-arms before it runs. It runs after the accounts job so it can join
the fleet rows that job just produced. The settings handler clears the snapshot field and re-arms
the job when the feature is switched (`app.py:4842-4862`), and the wake handler gains a `capacity`
scope (`app.py:4621-4626`, `wake.py:60-62`).

Sampling and publishing are separate. A pass runs every `capacity_interval_seconds` (default 10).
A new `UiSnapshot.capacity` is published only when the *display key* changes: the state, `N`, the
set of leftovers, a runaway starting or ending, the order of the top three holders, or any shown
figure moving past its rounding step (0.5 GB for totals, 0.1 GB for a holder, 50 MB for a
session). With none of those, at most one publish per 60 s.

### 4.3 Sessions are the fleet's, with numbers attached

`fleet.SessionRow` stays the session's identity. Capacity receives the fleet rows and attaches a
`SessionLoad` to each by `(pid, start time)`:

```python
@dataclass(frozen=True)
class SessionLoad:
    pid: int
    start_us: int
    footprint: int          # the whole tree
    resident: int
    cpu_pct: float
    procs: int
    children: tuple[ProcLine, ...]   # the three largest, labels only
    growth_mb_min: float | None      # None until there are enough samples
```

A `claude` process under another `claude` (a helper, a `claude -p` child) belongs to the outer
session, as in the plugin. Which registry field separates a seat from a headless run and from a
desktop-started session is settled by a probe at the start of phase 0: `entrypoint` did so for the
one headless run observed, and `kind` did not (E5).

**Attribution of everything else** goes tree first (trap 2.5): a process belongs to the nearest
ancestor that is a tool root (an app's main executable, a session root, a `codex` process); a
launchd-parented process with a job label belongs to the tool that owns the label prefix
(`com.openai.` is ChatGPT / Codex, `com.cc-usage-widget` is this panel); the executable path
decides only what is left.

### 4.4 Desktop-app sessions

Read-only, from the two files the plugin reads: the per-session records under
`~/Library/Application Support/Claude/claude-code-sessions/` (title, `cliSessionId`, `cwd`,
`createdAt`, `isArchived`) and `git-worktrees.json`. A running session started by the app takes its
title from its record, matched by session id and, failing that, by the record created in the same
folder within ten minutes of the process start, which is the plugin's rule. The section also shows
how many sessions are open in the app and not running, because each holds its memory until it is
archived; that count is where the write-up's 57 sessions would have shown. Nothing here was
exercised on the evidence Mac, which had no desktop-started session live: it is designed from the
plugin's source and has to be measured on a Mac that uses the desktop app before phase 1 ships.

### 4.5 Leftovers

The engine keeps, for every process it has seen under a session root, the identity of that session
and whether the process was still inside the tree on the last pass. The map is in memory, pruned as
processes exit, and bounded. It does not survive a restart of the panel: a session that ended
before a restart can no longer yield a *proven* leftover.

| Class | Rule | In "Stop all" |
|---|---|---|
| proven | on the last pass before a session's root disappeared the process was inside that root's tree, and on the pass where the root disappeared its parent became launchd | yes |
| likely | parent is launchd; origin interactive; dev-tool executable; at least 10 minutes old; and its folder is gone, or is inside `.claude/worktrees/` or a `.ccd-trash` | no, row by row |
| big | parent is launchd; origin interactive or unknown; dev-tool executable; a tree of 1 GB or more. Flagged on the first pass, with no age wait | no, row by row |
| listed | parent is launchd; dev-tool executable; none of the above. The row says "detached" or "origin unknown" | no, row by row |
| never | not mine; a launchd job or anything carrying a job's label; a controlling terminal; a match in the shared-daemon list; an app bundle's main executable; a session root; this panel, its ancestors and its descendants; pid 1 | — |

*Never* wins over every other row. A process that became launchd-parented while its session was
still alive was detached on purpose: it is remembered as detached from that session and can be
listed, never proven. The shared-daemon list starts with `GradleDaemon`, `KotlinCompileDaemon`,
Bazel and Buck servers, `watchman`, `sccache`, `tmux`, `screen`, `caffeinate`, `ollama`, and the
container runtimes.

On the evidence Mac at 09:42 these rules gave: one listed leftover (the 72-hour `node` tree of E9),
and four refusals — two launchd jobs, one process on a terminal, one Gradle daemon.

### 4.6 Runaways

Independent of leftover status, for every process of the user's above 512 MB the engine keeps a
short ring of footprints. Sample noise is tens of megabytes (E18), so thresholds in the hundreds
are safe from it.

* **Fast.** A process or tree grew by 1 GB or more inside 60 s (at least three samples) at 80 % CPU
  or more, and is still above 512 MB five minutes after the rule first fired (the second half since
  4 December 2026, below).
* **Stuck.** Parent is launchd, dev-tool executable, 2 GB or more, 80 % CPU or more for 2 minutes.
* **Slow.** 300 MB an hour or more for two consecutive hours on a process above 1 GB.

The vitest worker of the CTO's write-up climbs at about 150 MB a second for about 30 s and then
sits at 4.3–4.7 GB. *Stuck* sees the plateau after its two minutes, whether or not the panel saw the
climb, and *big* (§4.5) sees it once its session is gone; *fast* alone would list it five minutes
after the climb. A fixture replays that curve and requires an alarm. The panel's own leak is
caught by the self check (§4.9), which trips hours before *slow* would. Each alarm names its owner
(the session, the tool, or "detached") and is raised once per `(pid, start time)`.

**A climb alone is not an alarm (4 December 2026).** On its first day the fast rule notified 58
times, 21 of them in one hour, and 46 of the 58 processes were under a minute old when flagged. An
independent recorder (the 15 busiest and the 15 largest processes every 30 s) also saw 34 of them:
26 were last seen within five minutes of their start, none between five and seven, and 8 lived on,
among them node processes that went from about 2.8 to 13.0 GB and from 8.3 to 12.9 GB. Every
typecheck and test run of a JavaScript toolchain climbs like a runaway and then ends; what told the
two apart that evening was only whether the process was still there. So a fast climb is listed, and
notified, once the process has stayed above the floor for 300 s after the rule first fired; one that
turns *stuck* or *slow* before that is listed as that at once; and a listed alarm keeps its name. The
words follow: `grew fast`, where the row used to say `growing fast`. What is given up is the first five
minutes of a real fast leak, which the critical state and the session rows' own memory still show.

### 4.7 What still needs a subprocess

Nothing on the periodic path. Off it, through `contracts.spawn_run`: `docker stats --no-stream`
for the per-container split when the user opens that row, `du` for worktree sizes in phase 3, and
one `launchctl print` at start for the self check.

### 4.8 The fleet's pid check, in-process (optional)

`fleet._pid_matches_proc_start` asks `claude_swap.process_detection` to run `ps -o lstart=` for a
record, cached for 60 s. The process table gives the same start time for nothing. The port keeps
claude-swap's rule, not a string comparison: the start time in whole seconds against the parsed
`procStart`, in the same direction and with the same 120 s of slack, and the same fallback to "is
this process Claude" (by `argv[0]` or path, never the short name), so a clock step can never turn
a live session into a dead one. The contract test runs under UTC, `America/New_York` and
`Asia/Tokyo`, because the evidence Mac's zone hides a local-time bug (E17). This saves at most a
handful of forks a minute. The panel's real fork volume is the keychain reads of E15.

### 4.9 The self check

Every pass records the panel's own footprint. Above `capacity_self_cap_mb` (default 1,024, about
twelve times the README's budget) for three consecutive passes, the panel logs it, notifies once,
runs its normal flush (worker stop, rollup save), and then leaves with `os._exit(75)` from the
before-quit callback, because the normal path ends in a status 0 that launchd does not restart
(E16). `KeepAlive {SuccessfulExit: false}` brings it back after `ThrottleInterval`.

The loop guard needs no state file. At start the panel reads launchd's `last exit code` for its own
job once. If it is 75, this process never restarts itself: it raises a standing problem line and a
notification instead. One automatic recovery, then a loud warning. A test asserts that a cap trip
ends in status 75. `bswap doctor` prints the footprint; it compares against the README's budget
only after phase 0 has re-measured that budget with Capacity on (the fixed panel ran at 76–92 MB
in its first 20 minutes, already at the edge of the 55–85 MB the README states).

### 4.10 Actions

Capacity adds the first code in this repository that signals another process, so the guard is the
feature.

* **Identity.** A stop is addressed to `(pid, start time in microseconds)`. It re-reads the process
  and refuses unless both match, the process is still mine, it still falls in a stoppable class,
  and it is not in the *never* row.
* **The tree.** At confirm time the engine records the target's subtree as identity pairs and shows
  its total footprint. Stop sends `SIGTERM` to the root only, which lets a runtime close its own
  children. It never escalates by itself: after 5 s, anything still alive gets a "Force stop" row,
  a second and separately confirmed action that re-checks each member and sends `SIGKILL` to the
  leaves first and the root last. A process group is never signalled unless its leader is the
  confirmed target.
* **Confirmation.** The menu asks through `self._confirm_cb` on the main thread, the precedent set
  by `_on_rebuild_index` (`app.py:10717-10759`), and the worker does the signalling
  (`_CMD_CAPACITY_STOP`, beside `_CMD_REFRESH_ANTIGRAVITY` at `app.py:379-421`). "Stop all" covers
  proven leftovers only and shows one sheet that names every label and its footprint.
* **The CLI.** `bswap capacity orphans` prints a token per row, `<pid>.<start in microseconds>`,
  and `bswap capacity stop` takes that token and refuses a bare pid. The CLI classifies again
  before it signals. It can stop likely, big and listed processes. It cannot see lineage, so it
  refuses a proven one with "stop it from the menu". After a stop it wakes the panel.
* **Tests.** Under `CC_USAGE_WIDGET_NO_REVEAL` the confirm answers no and the killer is a fake: no
  test can signal a real process. Every stop is logged with the label and the evidence, never the
  argv.

### 4.11 Settings

Flat keys in `contracts.SETTINGS_DEFAULTS`, integers with bounds, as the schema requires
(`contracts.py:2925-3267`: there is no float type). Gigabytes are binary.

| Key | Default | Bounds |
|---|---|---|
| `capacity_enabled` | `True` | — |
| `capacity_interval_seconds` | `10` | 5–300 |
| `capacity_reserve_gb` | `4` | 0–32 |
| `capacity_notify_left` | `2` | 0–20 |
| `capacity_notifications_enabled` | `True` | — |
| `capacity_notify_soft_states` | `False` | — |
| `capacity_self_cap_mb` | `1024` | 256–8192 |
| `title_show_capacity` (comes with the title token in phase 1; not a key yet) | `False` | — |

With the defaults, a notification is sent on entering the critical state, for a runaway, for a big
leftover and for the self check. Entering "few left", "swapping", "heat" or "cpu" notifies only
with `capacity_notify_soft_states` on.

### 4.12 Notifications, history, dashboard, CLI

* **Notifications** (`notify.py:428-470, 1497-1524`). A `SCOPE_CAPACITY` and a
  `_capacity_conditions(snapshot)` returning stable keys: `capacity:critical`,
  `capacity:runaway:<pid>:<start>`, `capacity:big:<pid>:<start>`, `capacity:self`, and the soft
  ones. The scope is observed only when the pass succeeded, or one failed pass would release the
  ledger and announce everything again. `notify.py` has no quiet hours and no global rate limit,
  so the windows of §3.2 are the limit. A fixture holds a Mac at pressure "warning" with 24 GB of
  flat swap for an hour and requires no notification at all.
* **History** (`history.py:168-207, 891-934`). A `capacity_ring` table shaped like
  `quota_samples_ring`: 15-minute buckets, 90 days, the maximum within a bucket. Columns are
  numbers and a tool key: memory wanted, swap, pressure, session count, headroom, the largest
  holder. One write per bucket, not per pass (a connection is opened per write).
* **Dashboard** (`dashboard.py:3738-3989`). A `capacity` section: the last seven days of memory
  wanted against RAM, and the holders now. Empty markup drops it, like every other section.
* **CLI** (`bswap_cli.py:9365-9478`). `bswap capacity` with `--json`, and the subcommands
  `sessions`, `tools`, `orphans`, `stop <token>`, `why` (the headroom arithmetic, line by line).
  `bswap sessions` is taken by the Preserved-Thinking diagnostic (`bswap_cli.py:9452-9453`).
  `bswap doctor` gets a fifth section, and the TUI's own issue counter
  (`bswap_cli.py:1111-1130`) gets the same checks so the two cannot disagree. The new command goes
  into `_ALL_KNOWN_COMMANDS`, the completion table and the grouped help.

### 4.13 Where it goes in the menu

* **Belkins theme.** A one-row Hub strip modelled on `_hub_antigravity_strip_block`
  (`themes/belkins.py:4405`), and an eighth tab, `Mac`. A tab, because the data is not Claude's (it
  does not belong under the Claude tab) and the Hub is at its 760 pt budget
  (`tests/test_ui_excellence.py:652-688`). The tab bar's widths are pinned by tests
  (`tests/test_antigravity_ui.py:488-500`: seven tabs, widths summing to 336); they change with it,
  on purpose.
* **Apple, Dense, Cards.** One more section each (`apple.py:577`, `dense.py:289`,
  `cards.py:874`), and a `capacity` row in the common tail (`themes/__init__.py:184-187`).
* **Glance and Classic.** A `_capacity_items` builder wired in at `_glance_sections`
  (`app.py:8222`) and in `_rebuild_classic`. The existing session rows (`_session_items`,
  `app.py:9483`) gain the memory and CPU of each session.
* **Title.** One entry in `_TITLE_TOGGLES` (`app.py:264-287`), one token method beside
  `_title_antigravity_token` (`app.py:7396`), appended where that chip is (`app.py:7177`). A longer
  title makes the notch fallback of `_check_title_fits` more likely; the token is short on purpose.
* **Small things kept from the plugin.** Open folder on a session row, Open Docker or OrbStack on
  the container row, an Activity Monitor link, a notifications toggle in Settings.

### 4.14 Worktrees (phase 3; replaced by section 14)

The plugin's worktree section is its most careful part and is kept whole: the five groups (lost;
archived, kept for its changes; the app's pool for new sessions; session open, not running; in
use), each row's size, age and uncommitted changes, and the move of lost clean worktrees to the
Trash with every guard re-checked at click time (the app's registry, the working directories of
running sessions, `git status --porcelain`), a timestamped name in the Trash, then `git worktree
prune`. It waits for phase 3 for one reason: the desktop app's registry is the only source of
truth the plugin has, and it does not know the worktrees that CLI subagents and other tools
create. On a Mac that works from the terminal those would all read as lost. Phase 3 has to add a
second source (the fleet's sessions and each repository's own `git worktree list`) before the
action is safe there. Until then the Machine section shows worktree disk use and offers nothing.

### 4.15 Hygiene

One new state file at most (a 0600 cache of the last snapshot for the CLI; no argv, no folder
path). It goes into `package.sh`'s `LEAK_GUARD_REGEX`, `.gitignore`, `uninstall.sh` and the hygiene
test lists (`tests/test_ops_hardening.py:437-461, 637-677`) in the same change, or those tests
fail. The module must import with `claude_swap` and `rumps` masked under `python3 -W error`
(`tests/test_bswap_mission_control.py:1342-1362`). README and CHANGELOG sections ship with the
code, and the README's "What it costs your machine" table is re-measured with Capacity on.

## 5. Phases and definition of done

Each phase is useful alone and ships alone.

**Phase 0 — see it and be told.** `procs.py`, `capacity.py`, the worker job, the Hub strip and a
Machine section in every layout (memory, swap, CPU, heat, disk, sessions with their weight, tools,
other heavy apps), `bswap capacity [--json]`, the doctor section, the settings, the notifications
for the critical state and for runaways, and the self check. Done when:

* a fixture table reproduces E1, E2, E4, E7 and E8 and the engine reports each correctly;
* traps 2.1, 2.4, 2.5, 2.7, 2.8, 2.9 and 2.10 each have a test that fails on the naive
  implementation, one mutant per route;
* the vitest curve of §4.6 raises an alarm, and an hour at steady pressure raises none;
* a cap trip ends in exit status 75 and the next start does not trip again;
* the panel's own footprint is flat over one hour with Capacity on;
* a canary planted in an argv, a working directory and an environment reaches no file the panel
  writes.

**Phase 1 — act.** Leftovers with lineage (§4.5), Stop from the menu and the CLI (§4.10), the
waiting line, desktop-app titles and the open-not-running count (§4.4), the history ring and the
dashboard section, the title token, the `Mac` tab, and optionally §4.8. Done when E9, E10 and E11
are fixtures and every row of the *never* list has a test; every refusal of §4.10 has a test with
an injected killer, including a pid reused between the list and the stop, in the menu and in the
CLI; and §4.4 has been measured on a Mac that runs desktop-app sessions.

**Phase 2 — join.** Per session: account, tokens and spend today, by `session_id`, from the
attribution store (`attribution.py`, kept two days). What each session's MCP servers cost, and a
doctor line when a server that every session starts is used by few. One figure for "can I start
another": see section 13.4 (quota is a gate on the machine's figure, not a second count). Session actions: copy the resume
command (`bswap_cli._resume_command`), bring its terminal forward.

**Phase 3 — prevent.** A host-wide queue for heavy checks as `bswap heavy -- <command>`, with
lanes, readable by the panel. The CTO's reference queue is meant to be host-wide, but its porting
instruction renames the folder for each repository, so two repositories ported that way do not
queue behind each other; one queue owned by the panel removes that trap. Worktrees (§4.14). Advice
on the container VM.

## 6. What stays outside the panel

The repository changes in the CTO's write-up (test workers on threads, incremental typecheck, MCP
servers scoped to the projects that use them, a lighter container runtime, the desktop app's
auto-archive switches) are changes to those repositories and that machine. The panel can measure
what they are worth and say when they are missing. It does not make them.

## 7. Open decisions

1. **On for everyone.** §4.11 turns the engine and its hard notifications on by default for every
   colleague who updates. The alternative is off until someone switches it on.
2. **An eighth tab.** §4.13 proposes it. The alternative is a card under the Claude tab, which
   costs no test changes and puts cross-vendor data under one vendor.
3. **Stop from the menu.** §4.10 proposes it for proven, likely, big and listed leftovers, with
   "Stop all" limited to proven ones. The cautious alternative ships phase 1 with proven only.
4. **The self check's restart.** §4.9 proposes one automatic restart above 1,024 MB, then a
   standing warning. The alternative is the warning alone.
5. **Worktree clean-up.** §4.14 keeps it for phase 3. If the colleagues who use the desktop app
   need it sooner, it can ship for desktop-app worktrees only, as the plugin has it.

## 8. For people running the SwiftBar plugin

The plugin keeps working beside the panel; nothing here removes it. Two things in it are worth
fixing now, whatever happens to this spec, and both are for the CTO as its author:

* **A folder name can run a command** (E14). The fix is to test the directory without building a
  shell string: after awk, in bash, with the path as an argument; or through `ENVIRON`.
* **Stop can reach the wrong process** (E14). The fix is to store each leftover's pid with its
  start time and compare both, and re-check the leftover rule, after the dialog is answered.

When Capacity ships, the panel's figure replaces the plugin's: two `+N` items in one menu bar
computed two ways would disagree (trap 2.4). `bswap doctor` says when the plugin is installed and
prints its own removal command (`bash ~/Downloads/install-claude-capacity.sh --uninstall`).

## 9. Parity with the plugin

| The plugin has | Here |
|---|---|
| `+N` in the title, tinted by trouble | kept; off by default; formula changed (§3.2) |
| RAM, pressure, swap, compressed | kept, on footprint; adds swap growth |
| "About N more sessions fit" | kept; median instead of mean, file-backed instead of inactive pages |
| CPU busy, load, cores, thermal state | kept, in-process; the `pmset -g therm` lines are dropped (they need a subprocess every refresh and the thermal state covers them) |
| The busiest processes, tied to their session | kept (five rows) |
| Sessions by memory, three largest children, running time, folder, Open folder | kept, on the fleet's rows, with account and status added |
| Session titles from the Claude desktop app | kept (§4.4), phase 1 |
| Leftover processes with Stop and Stop all | changed (§4.5, §4.10): classes with evidence, identity, a never list |
| Docker memory, per-container rows, Open Docker | kept; per-container rows on demand instead of every minute |
| Disk free of total | kept, phase 0 |
| Worktree disk per repository, five groups, move lost ones to the Trash | kept whole, phase 3, for the reason in §4.14 |
| One notification when memory runs low, a toggle | changed: entering a state, with windows (§3.2, §4.11) |
| Activity Monitor link, Refresh | kept |
| MCP scoping, the heavy-check queue, incremental typecheck, a smaller container VM | measured and advised (phase 2), the queue offered host-wide (phase 3); the changes themselves stay outside (§6) |

## 10. What the review changed

Two readers on another model reviewed the first draft against the plugin's source, this
repository and the live machine. Every item below is a claim they backed with evidence and that
was then checked again before it was adopted.

* The self-restart could not have worked: the normal shutdown exits 0 and launchd would have left
  the panel down (E16, §4.9).
* "Stop all" would have reached shared daemons: a Gradle daemon of 3.8–4.4 GB was alive on the
  evidence Mac (E10). *Proven* is redefined and a never list added (§4.5).
* One of the two processes the draft called orphans was attached to a terminal (E9).
* An unreadable `XPC_SERVICE_NAME` is "unknown", not "interactive" (E11, trap 2.3).
* The headroom formula counted inactive pages and read `+13` where `+4` was honest; the number is
  now always shown instead of being replaced by a word (E13, §3.2).
* The states would have been raised all day on the evidence Mac; they now need windows, and the
  soft ones do not notify by default (trap 2.10).
* The runaway rule could not fire on the case it named (§4.6).
* The panel's child processes are keychain reads, not the fleet's `ps` (E15, §4.8).
* The CLI's stop had no identity to compare; it takes a token now (§4.10).
* Tools are attributed by tree, not by path (E8, §4.3).
* The draft had dropped the plugin's desktop-app side, the disk row and the worktree groups
  without saying so (§4.4, §4.14, §9).
* The credit and the note to the plugin's users were missing (the opening, §8).

## 11. Phase 0 as built

Phase 0 was built on 4 December 2026. Where the build differs from the sections above, the build
is right and this list says why.

* **Publish rule (§4.2).** "Publish only on a visible change" was not enough: in a five-minute
  sample 29 of 30 ten-second passes changed some rounded figure, which is a full menu rebuild about
  six times a minute. A change of state, an alarm or a lost reading publishes at once; a change of
  figures alone is drawn with the next publish any job makes, or after 300 s undrawn.
* **Card layouts (§4.13).** Apple, Dense and Cards carry one tail row (`Mac  +4 · calm`, the whole
  list in its submenu) and draw a block only while something needs a person. Their menus measure
  843, 624 and 865 pt with their tail before any Mac block; the full section added about 500 pt
  on a working Mac, past the bottom of a 14-inch screen. The default layout has the Hub strip, and
  an alarm takes the holders' place on it.
* **Self check (§4.9).** At most one self-restart in six hours of uptime, not "one, then never":
  with a leak that takes a day to reach the cap, the first rule left every second trip waiting for
  a person. An answer from launchd that cannot be read counts as a restart already spent. launchd
  prints a non-zero code with its name (`75: EX_TEMPFAIL`).
* **The CLI (§4.12).** A single sample cannot raise a runaway (every rule needs minutes of
  history), so `bswap capacity` says "not measured here" and prints `null`; the running panel
  watches for runaways. The command names the panel's pid to the engine so that it is not itself
  taken for the panel. The doctor takes one quick pass with no CPU window.
* **Labels (trap 2.9).** Position is not enough to tell a script from free text. A second word is
  shown only when it can be a path or a bare name; the label ends at inline code (`-c`, `-e`,
  `-p`, a flag cluster ending in one, `--eval`, `--print`), at a URL, at `key=value`, and after a
  launcher's package name; a title written over `argv[0]` falls back to the image's file name.
* **Not built in phase 0:** per-session memory on the existing session rows (it is in the Mac
  detail instead), a title token, a `Mac` tab, the plugin check in the doctor (§8).
* **Found on the way.** The panel's remaining slow growth was a leak in the Python to Objective-C
  bridge (a string passed twice before the autorelease pool drains is never freed); `bridge.py`
  and `tests/test_bridge.py` are the fix and its guard.

## 12. The Stop slice (the first part of phase 1): decisions for the build

Picked on 4 December 2026: leftover processes with their evidence, Stop from the menu and from
`bswap`, and the figure shown as the lowest reading of the last three minutes. Not in this slice:
the waiting line, desktop-app titles (§4.4), the history ring and the dashboard section, the title
token, the `Mac` tab, §4.8. Sections 4.5 and 4.10 are the design; this section fixes what they
left open and says where the build departs from them. The names every lane codes against are in
`capacity.py`, `capacity_stop.py` and the two command constants of `app.py`, pinned by
`tests/test_capacity_contract.py`.

### 12.1 Measured before the build (this Mac, 4 December 2026)

* A process whose starter exits is reparented to launchd and keeps the environment it was born
  with. Two throwaway children of a session shell read: parent 1, no controlling terminal,
  `XPC_SERVICE_NAME` `0`. So an interactive origin is readable for what a session started.
* After its folder is removed, the process's working directory still reads as the old path, and
  `os.stat` on it raises `FileNotFoundError`.
* A panel run by launchd could `stat` and list a folder on the Desktop here. That is this Mac's
  privacy grant, not a rule. `os.path.isdir` answers `False` both for a folder that is gone and
  for one the process may not look into, so the engine uses `capacity.folder_state`: only
  `FileNotFoundError` and `NotADirectoryError` mean gone; anything else is unknown, and unknown
  is never evidence.
* Of 270 launchd-parented processes of the user, 6 were developer tools: three launchd jobs, one
  on a terminal, and two stoppable ones, both small (a 78-hour `node` tree of 68 MB, origin
  interactive, and a 25-hour process of 50 MB, origin unknown). No proven, likely or big one.
* The baseline path was run end to end on two throwaway processes: listed in a snapshot, refused
  with a wrong start time (`changed`), refused when aimed at a process with a live parent
  (`has_parent`), signalled nothing under the test switch, ended by a stop, ended by a force stop.

### 12.2 Classes

A process of the user's whose parent is launchd and that is a developer tool (`is_dev_tool`) gets
the first class that fits, in the order of `LEFTOVER_CLASSES`. The never row (§12.3) wins over
all of them.

| Class | Rule | Evidence phrase |
|---|---|---|
| `proven` | on the previous pass it was inside the tree of a session root; on this pass that root is gone and its parent is launchd | `left by <session>, which ended HH:MM`, or `its session ended HH:MM` when the session has no name. `HH:MM` is the local time of the pass that found the root gone |
| `likely` | origin interactive; at least 600 s old; and its folder is gone (`folder_state`), or lies inside `.claude/worktrees/` or a `.ccd-trash` | `folder deleted`, `in an agent worktree`, `in a trashed folder` |
| `big` | origin interactive or unknown; its tree holds 1 GB or more. No age wait. Once big, it stays big while the tree holds 90% of that, so a tree at the line does not change class with every pass | as for `listed` |
| `listed` | anything else that passes the never row | `detached from <session>, <age>` when the panel saw it leave a session that was still alive; `detached, <age>` for an interactive origin; `origin unknown` otherwise |

`<age>` is `N min` under an hour, `N h` under 100 hours, `N d` from there. Origin is
`XPC_SERVICE_NAME`: `0` or `application.…` is interactive, a label is a job, no answer is unknown.
A process that became launchd-parented while its session was still alive was detached on purpose:
it is remembered as detached from that session and is never proven. The memory of who was in
which tree is in the engine, bounded and pruned as processes exit, and does not survive a restart
of the panel. Rows are shown in `leftover_sort_key` order: the proven, then the likely and the
big together, then the listed; the largest tree first.

`proven`, `likely` and `big` are the classes that ask for attention (`LEFTOVER_ATTENTION`). A
`listed` one appears in the full list and in `bswap capacity orphans`, and nowhere else.

### 12.3 The never row

Checked in the order of `REFUSALS`; the first that holds is the answer a person reads.

| Code | Holds when |
|---|---|
| `gone` | no process has that pid |
| `changed` | the pid's start time is not the one in the identity |
| `not_mine` | its effective or real user is not mine |
| `pid1` | the pid is 1 or below |
| `panel` | it is this panel, an ancestor of it or a descendant of it |
| `session_root` | it is a live Claude Code session's root |
| `launchd_job` | its `XPC_SERVICE_NAME` is a job label |
| `terminal` | it holds a controlling terminal |
| `shared_daemon` | it matches the shared-daemon list of §4.5: `GradleDaemon`, `KotlinCompileDaemon`, Bazel and Buck servers, `watchman`, `sccache`, `tmux`, `screen`, `caffeinate`, `ollama`, the container runtimes |
| `app_main` | it is an app bundle's main executable |
| `has_parent` | its parent is not launchd |
| `not_dev_tool` | it is not a developer tool |
| `in_use_below` | something in its tree is still in use: a live Claude Code session (a root the fleet named, or any Claude Code process), a process on a terminal, or a shared daemon, however deep. An app's own executable under it does not count: a test runner's headless browsers are what a leftover tree is made of |

### 12.4 Stop and force stop

* The person confirms on the AppKit thread, from the row the last snapshot drew. The worker then
  takes a fresh verdict (`judge`) and signals: the verdict a click was drawn from is never used
  for the signal. `_CMD_CAPACITY_STOP` carries the identities the sheet named;
  `_CMD_CAPACITY_FORCE_STOP` carries one.
* Stop is `SIGTERM` to the root. The engine is told (`note_stop`), and the row reads
  `stopping…` with nothing to click (`STOP_STATE_STOPPING`). The worker draws at once and again
  when the five seconds are over. A process still alive then reads `still running` and offers
  "Force stop" (`STOP_STATE_STILL_RUNNING`).
* Force stop is `SIGKILL` to the tree the fresh verdict names, leaves first and the root last,
  each member's identity read again before its signal. §4.10 says the tree is recorded when the
  person confirms; the build takes it from the verdict at the moment of the signal instead, a
  moment later, so that the AppKit thread reads no process.
* "Stop all" is the same command with every proven identity. A member that is no longer
  stoppable when its turn comes is skipped, and the rest go on.
* Nothing signals a process group, pid 0 or pid 1. The real killer is not a public name, and
  with no killer given a process running under `CC_USAGE_WIDGET_NO_REVEAL` signals nothing.
* A stop that is refused or fails after the person said yes tells the person once: the label and
  the refusal's sentence. One that is sent says nothing more than the row does.
* Every stop is logged with the label, the evidence and the outcome. No argv, no path.

### 12.5 Where it shows

* **Default layout.** No new height: the Hub is at 752 of its 760 pt. While a leftover that asks
  for attention stands, it takes the alarm's place on the Mac strip (`Mac +4 · node vitest ·
  left behind`) and the pill becomes the action: `Stop`, `Stop 3` when several are proven,
  `stopping…` with nothing to click, `Force stop`. A click on the pill asks first; a click
  anywhere else on the strip still opens Activity Monitor. The tooltip lists every leftover with
  its evidence. A `listed` one is stoppable there only through `bswap capacity stop`: the `Mac`
  tab that would carry the full list is not in this slice.
* **Apple, Dense, Cards.** The tail row's submenu gains a `Leftovers` group with every leftover,
  each a row that asks and stops, and "Stop all left behind" when more than one is proven. The
  alert block appears for a leftover that asks for attention, with one row per leftover up to
  two, inside the block's bound.
* **Glance and Classic.** The same group in `_capacity_items`.
* **The sheets** say what it is (label, size, how many processes), why the panel thinks nobody is
  waiting for it (the evidence), and what the button does: Stop asks it to quit and forces
  nothing; Force stop ends it and its children at once and unsaved work in them is lost.

### 12.6 The CLI

`bswap capacity orphans [--json]` lists every leftover with its token. `bswap capacity stop
<token> [--force] [--yes]` takes a fresh verdict in its own process, prints what and why, asks
`[y/N]` on a terminal, refuses without `--yes` when there is no terminal, and wakes the panel
after a stop. A bare pid is refused. A single reading cannot know a leftover came from an ended
session, so the CLI never calls one proven; it shows the class it can see. `bswap capacity
--json` gains `leftovers` and `headroom_now`.

### 12.7 The figure

`headroom` is the lowest reading of the last 180 s (`HEADROOM_WINDOW_SECONDS`), by time and not
by count, so a long interval shows the reading itself. `headroom_now` is this pass's own. The
sentence beside the figure uses the figure shown. The states step on `headroom_now`, as before:
a state needs its condition to hold without a break, and a window's lowest reading would turn one
dip into three minutes of "few left". So the figure can sit at the threshold while the state
reads calm. Measured over 20 minutes of ten-second passes: the raw figure changed on 80 of 119
passes and ran from 2 to 11, all from the memory the system can hand out (5.2 to 9.5 GB, up to
4.0 GB between two passes); the lowest of the last 180 s changed 8 times, stayed between 2 and
4, and never showed more room than a reading had.

### 12.8 Notifications

`capacity:big:<pid>:<start_us>` for a leftover that asks for attention and whose tree holds 1 GB
or more, whatever its class, once per identity, under `capacity_notifications_enabled`. "1 GB or
more" is the engine's own line with its hold (`Leftover.heavy`: reached at 1 GB, kept while the
tree holds 90% of it), for every class, so a tree at the line notifies once.

### 12.9 As built (4 December 2026)

Where the build differs from §12.1 to §12.8, the build is right and this list says why.

* **A framework Python is a developer tool.** Homebrew's and python.org's Python run every script
  as `…/Python.framework/…/Python.app/Contents/MacOS/Python`, which the `app_main` check took for
  an app. An interpreter's stub inside a `.framework` is exempt; an app's own executable is not.
* **Proven can come a pass later.** When a middle parent (a shell) outlives the session's root,
  its child is proven on the later pass where its own parent becomes launchd. The evidence keeps
  the time of the pass that found the root gone.
* **Only a developer tool is listed, proven ones too.** §4.5 puts no such condition on the
  proven class. A shell that a session left behind with a build under it is therefore not
  offered: its top is not a developer tool. Measured on this Mac: no such tree (four
  launchd-parented trees whose top is not a developer tool hold one; two are apps and two are
  shells on a terminal). Lifting the condition for proven leftovers is an open decision.
* **A refusal is told in the menu, not in a notification**: one problem line with the label and
  the refusal's sentence, replaced by the next stop and dropped after 300 s, as a failed account
  switch is told.
* **What outranks a leftover on the strip**: a failed reading, critical memory pressure (nothing
  is offered to stop then), and a runaway that is not itself a leftover. A runaway that is one
  of the leftovers is drawn once, as the leftover that can stop it. The other states do not
  outrank a leftover: it is often what the room went to.
* **The sheet claims no more than the panel knows.** "Why nobody seems to be waiting for it" is
  said only of a proven or a likely leftover. Of a big or a listed one the sheet says that it
  runs with no parent and no terminal and that the panel cannot tell whether anything still
  needs it.
* **A command shows its own reading.** `collect_once` takes two passes half a second apart to
  rate the CPU; the first one's headroom is not history, so a command's figure is its last
  reading and can be higher than the panel's at the same moment.
* **Rows say what a click does.** A card row ends in the action (`3.2 GB · Stop`); a native row
  begins with it (`Stop node vitest  3.2 GB`) with the evidence alone on the line under it.
* **The sheet waits for the menu to close.** A theme block's action runs inside the menu's
  tracking loop. The handler is deferred with a `rumps.Timer`, which rumps schedules in the
  default run-loop mode only. Checked with the real run loop and no window: 0 firings in 1.0 s
  of tracking mode, one at once back in the default mode. The click itself on the live menu was
  not watched.
* **The never row holds for the whole tree** (`in_use_below`, found by the independent review).
  The row was checked on a leftover's top only, while a force stop ends every process under it.
  A detached runner with `claude -p` workers under it passed every check, was big by the size
  of those workers, and its Force stop would have ended live sessions. A tree with a session, a
  terminal or a shared daemon anywhere under it is now refused whole: not listed, not stopped.
* **An origin that could not be read is read again**, twice more, 50 ms apart, before the
  answer is used, for a process the never row decides on. Believed after one read, a launchd job
  whose read failed would have been offered from then on. The second review found that retries
  left for later passes did not help where it matters: a command judges and signals in the same
  instant. A process that rewrote its own title can have an environment nobody can read; it
  stays *origin unknown*, is offered as that, and its sheet says the panel cannot tell whether
  anything still needs it. Asking launchd for its jobs' pids would settle it; that is not built.
* **Run against real processes**, each time ones the harness started itself: the worker's stop
  and force stop with the real killer, and `bswap capacity stop` (a bare pid, a wrong start
  time, no terminal, `--yes`, and again after it was gone).

## 13. The control room, wave 1: decisions for the build (4 December 2026)

The owner asked for the panel's own functions (accounts, quota, sessions, spend) to be connected with Capacity
into one widget. A nine-agent design swarm and measurements on the real Mac sit behind this section; it is the
brief for the build. Where it differs from an earlier section, this one wins. One correction to section 5: phase
2's "the smaller of quota rooms and machine headroom" compares accounts with sessions. Section 13.4 replaces it.

### 13.1 Measured before the build (this Mac, 4 December 2026)

* **The join.** Claude Code's registry had 12 to 13 live records. Those with `entrypoint: cli` are the person's
  sessions, and every one of them had a row in today's spend store under its full session id. Four records had
  `entrypoint: sdk-cli`: helper sessions of another tool. They write no transcript the indexer reads, so they
  have no spend row, and Capacity already marks them headless (their median footprint was 148 MB against 558 MB
  for a real session, and the headroom's per-session figure does not include them).
* **The account.** A session on the default login is on whichever account is active now and follows every
  switch. A pending pin (`mapped_slot`) is the next launch's account, never this one's.
* **Spend.** The worker publishes the day's top five sessions only (`top_sessions`, limit 5), so a join on the
  published rows would leave most sessions blank. One session id can sit under more than one project key.
* **State.** Every registry record carries `statusUpdatedAt` in epoch milliseconds. It stays constant while a
  session waits (waits of 23 to 57 minutes were seen at 09:46, three short ones in a 40-minute sample at 18:31).
  `waitingFor` read `input needed` in 14 of 14 waiting samples: it does not tell a question from a permission
  prompt. A `busy` stamp can be hours old when a background shell stays open.
* **Swap.** macOS grows and shrinks its swap files with use: 16.8 of 18.0 GB at 14:52, 22.8 of 24.0 at 17:30,
  34.1 of 35.0 and 39.6 of 42.0 at 18:01, 27.5 of 29.0 at 18:07. "Share of swap in use" was about 95 % at every
  reading, the calm one included, so it says nothing. Memory pressure read `normal` at 14:52 and `warning` from
  17:30 on. At 18:07 a single reading gave `+3` and `calm` while pressure was `warning`: a plain "yes" there
  would have been wrong (found by the swarm's red team).
* **Budgets.** Eight tab labels need 315.1 pt of the 336 pt bar. The menu's budget is 760 pt; the parts that are
  always visible take 106 to 143 pt; the Hub is at 739 to 752 pt.
* **Limits.** The limit and credit flags of a session go back to false 180 s after its transcript stops
  changing. What a session stopped at a limit writes afterwards was not measured, so no latch is built in this
  wave.

### 13.2 One model: `cc_usage_widget/control.py`

An engine module: standard library only, importable with `claude_swap` and `rumps` masked, pure functions over
values passed in (no clock read, no file read). The worker builds a `ControlRoom` on each pass that changes one
of its inputs and publishes it as `UiSnapshot.control`. Every surface (the tab, the title, the native menus, the
CLI, the TUI, JSON) reads that one object and computes no figure of its own.

```python
SESSION_STATES = ("credits", "limit", "waiting", "working", "background", "shell", "idle", "")
SPEND_NOTES = ("", "helper", "off", "none_yet")
VERDICTS = ("yes", "tight", "no", "unknown")
REASONS = ("memory_critical", "quota_full", "swapping", "no_headroom", "pressure_warning", "few_left", "heat",
           "cpu", "quota_switch", "quota_unknown", "machine_unknown", "machine_stale", "capacity_off")
BACKGROUND_AFTER_SECONDS = 300.0   # a busy stamp older than this reads "background"
STALE_INTERVALS = 3                # a Capacity reading older than 3 intervals is not shown as current
FOOTPRINT_SORT_STEP = 100 * 1024 * 1024

@dataclass(frozen=True)
class SessionSpend:      # one session's day, summed over every project key and model
    usd: Any; tokens: int = 0; unpriced_tokens: int = 0; workflow_runs: int = 0

@dataclass(frozen=True)
class SpendToday:
    day: str; by_session: Mapping[str, SessionSpend]

@dataclass(frozen=True)
class QuotaGate:         # what the worker knows about quota, in the engine's words
    default_alias: str = ""; default_has_room: bool | None = None
    rooms: tuple[int, int] | None = None; autoswitch: bool = False
    window: str = ""; pct: float | None = None; next_reset: str = ""

@dataclass(frozen=True)
class SessionLine:
    pid: int; start_us: int = 0; session_id: str = ""; name: str = ""; place: str = ""
    slot: int | None = None; account: str = ""; pinned: bool = False; next_account: str = ""
    status: str = ""; state: str = ""; state_since: float | None = None; helper: bool = False
    footprint: int | None = None; cpu_pct: float | None = None; procs: int | None = None
    usd: Any = None; tokens: int | None = None; unpriced_tokens: int = 0; spend_note: str = ""
    workflow_runs: int = 0; hit_rate_limit: bool = False; latched_credits: bool = False
    org_shifted: bool = False

@dataclass(frozen=True)
class StartAnother:
    verdict: str; number: int | None = None; reasons: tuple[str, ...] = ()
    sentence: str = ""; schema: str = "bswap.start/1"
    machine: str = ""; quota: str = ""      # the two halves, each yes, tight, no or unknown

@dataclass(frozen=True)
class ControlRoom:
    built_at: float; sessions: tuple[SessionLine, ...] = (); helpers: tuple[SessionLine, ...] = ()
    start: StartAnother = StartAnother("unknown"); spend_day: str = ""; notes: tuple[str, ...] = ()
    helpers_footprint: int | None = None    # the helpers' memory as drawn (held like a row's; 13.12)

def session_state(status, since, *, now, latched_credits=False, hit_rate_limit=False) -> str
def duration_bucket(seconds) -> str
def join_sessions(rows, capacity, spend, *, account_of, now, previous=None) -> tuple[SessionLine, ...]
def start_another(capacity, quota, *, now, settings) -> StartAnother
def build(rows, capacity, spend, quota, *, account_of, now, settings, previous=None) -> ControlRoom
# previous: the room published before. A drawn memory figure is held until the fresh reading has moved
# MEMORY_HOLD = 50 MB (13.12); the CLI passes none and draws fresh readings.
def to_json(room) -> dict      # schema "bswap.control/1", an allow-list
def sentence_tone(start) -> str    # "warn", "crit" or nothing; a yes is plain
def figure_tone(start) -> str      # the machine half's tone, for the +N where it stands alone
def log_line(room) -> str          # one line for the log when the answer changes; no name in it
```

`fleet.SessionRow` gains `status_since: float | None` (from `statusUpdatedAt` only: a positive number above
1e11 is milliseconds; anything else, a missing value or a time in the future is `None`; `updatedAt` is not a
fallback, it moves for other reasons), `entrypoint: str` and `proc_start: float | None` (the registry's
`procStart`). `AttributionStore.session_index(day, pricing)` returns the `SpendToday` mapping for every session
of the day, keyed by the full session id.

### 13.3 The join and what it shows when a part is unknown

* **Identity is (pid, process start).** A session's memory, CPU and process count come from the Capacity session
  with the same pid whose `start_us` agrees with the registry's `proc_start` to within 2 s. With no agreement,
  or with `proc_start` unknown and the pid not in this pass, the three stay `None` and the row draws "—". The
  never row is not touched: a fleet pid stays a session root for Stop whatever its start says.
* **Spend is matched on the whole session id,** never a prefix. No row means `usd is None` and a note:
  `helper` for an `sdk` entrypoint, `off` when the store is off or its day is not today, `none_yet` otherwise.
  A missing row is never drawn as `$0`. Unpriced tokens draw as `$X+`.
* **The account** of a pinned session is its slot's alias. For a session on the default login it is the active
  account's alias, with `pinned` false; `next_account` carries a pending pin for a submenu and nothing else.
* **State**, the first that holds: `credits` (latched credits), `limit` (hit a rate limit), `waiting` (status
  `waiting`), `working` (status `busy`, stamp at most 300 s old or absent), `background` (status `busy`, older),
  `shell`, `idle`, and `""` for any other word, which is then shown verbatim. An empty status is never "idle".
* **Durations are shown in steps,** so a row's text changes rarely: under 5 minutes `<5m`, then `5m+`, `15m+`,
  `30m+`, then whole hours `3h` up to 48 hours, then days `4d`. No stamp: no duration.
* **Order:** `credits` and `limit` first, then `waiting` (longest first), then by the memory figure each row draws,
  largest first, an unknown footprint last, ties to the older session. A drawn figure is held until the fresh
  reading has moved 50 MB, so the order and the numbers always agree and nothing moves for jitter (13.12). Helpers are never rows: every surface
  folds them into one line with their count and their memory, and says their spend is not recorded.
* **Privacy.** The model holds no working directory, no argv and no environment value: a place is
  `capacity.place_for`'s short name. `to_json` is an allow-list; a session id appears in full there and nowhere
  else (never in a log line or a notification). A canary planted in a cwd, a name, an argv, an environment
  value and a branch must reach no output, and a deliberately leaky serializer must fail that test.

### 13.4 "Can I start another"

The number shown is always the machine's headroom: sessions of the median size that fit. Quota is a gate, not
a count, and no figure is ever added across accounts.

The machine half, in this order (`cap` is the Capacity reading, `age` its age, `interval` the setting):

| When | Half | Reason |
|---|---|---|
| Capacity is switched off | unknown | `capacity_off` |
| it is on and there is no reading yet (the first second after a start) | unknown | `machine_unknown` |
| the reading failed | unknown | `machine_unknown` |
| `age` is more than 3 intervals | unknown | `machine_stale` |
| state `critical` | no | `memory_critical` |
| state `swapping` | no | `swapping` |
| headroom is 0 | no | `no_headroom` |
| the pressure level is above normal now, or was within the last 180 s | tight | `pressure_warning` |
| state `few_left`, `heat` or `cpu` | tight | that state |
| otherwise | yes | |

The quota half: unknown when nothing is known about the default login and there are no rooms
(`quota_unknown`); no when no room has headroom (`quota_full`); tight when the default login is full while
another room has headroom and auto-switch is off (`quota_switch`); yes otherwise, with `quota_switch` as a note
when auto-switch will move to another room.

Together: `no` if either half says no; else `unknown` if either is unknown; else `tight` if either is tight;
else `yes`. Reasons are listed most binding first: `memory_critical`, `quota_full`, then the machine's, then
the quota's. The sentence is built in the model, so every surface says the same words, and takes its tone from
the model too (`sentence_tone`: warning for tight, critical for no, plain for yes and for unknown; green in
this menu stays what it was, a reset credit that can be used now).

**The pressure level is held for three minutes.** Measured on the evening of 4 December: the kernel's level
changed 13 times in 1.8 hours (7 an hour) and 4 times in 45 minutes of 10 s readings, and its stretches at
normal lasted 30 to 210 s. Read from one pass, the answer would have said yes for half a minute in the middle
of a warning. So the engine keeps the worst level of the last 180 s beside the lowest headroom of the same
window (`CapacitySnapshot.pressure_recent`), the answer reads that, and a critical level that has not yet
raised the critical state counts as high too. A 45-minute shadow log of the answer on that evening (265
readings) said `no` at every one and never yes while the level was above normal.

**When only the accounts are unread** (the CLI always, the panel before its first accounts pass) the verdict is
`unknown`, and the sentence says what the machine half found and for which half it speaks. The two halves are
fields of the answer (`machine`, `quota`), for a reader that has no accounts.


| Verdict | Example |
|---|---|
| yes | `Start another: yes, room for 4 · main 5h 42%` |
| yes, switching | `Start another: yes, room for 4 · main is full, auto-switch moves on (2 of 4 have room)` |
| tight | `Start another: tight, +3 by free memory but memory pressure is high` |
| tight, few left | `Start another: tight, 1 more fits` |
| tight, quota | `Start another: tight, room for 4 · main is full, switch first (2 of 4 have room)` |
| no, memory | `Start another: no, memory is critical` · `no, the Mac is swapping` · `no, no free memory for one more` |
| no, quota | `Start another: no, 0 of 4 accounts have room · next 00:00` |
| unknown | `Start another: unknown, machine not read · 2 of 4 accounts have room` |
| unknown, accounts unread | `Start another: by memory alone, yes, room for 6 · accounts not read` |

### 13.5 The Mac tab (default layout)

* An eighth tab, `("mac", "Mac")`, in fourth place: Hub, Claude, Codex, Mac, AGY, Evo, Vault, Settings
  (`themes/belkins.py` `ALL_TABS`). Since the 5-tab overhaul only the first five (`PRIMARY_TABS`) are drawn in the
  bar, with widths 58, 74, 70, 62, 72 (`_TAB_WIDTHS`, sum 336); Evo and Vault open from the header pills and
  Settings from the dock's gear. (Wave 1 shipped Mac in second place, Hub, Mac, Claude, Codex, AGY, Evo, Vault,
  Settings, with widths 36, 36, 50, 46, 37, 33, 41, 57; the 5-tab overhaul, fdd5079, moved it to fourth.) Icon
  `memorychip`. No new colour.
* Card A, always there: the tab's head with the figure and the state pill, the sentence of 13.4, one machine
  line (a click on it opens Activity Monitor) and one holders line. With Capacity off, or a failed reading, the
  card says so and the sessions below keep everything but memory.
* Card S, sessions: one row of 24 pt per session: name, account, spend today, memory, state with its step.
  Everything else (model, place, age, CPU, processes, a pending pin, workflow runs) is in the tooltip.
* Card L, left behind: the leftover rows with their Stop, as built in section 12. While a leftover is the
  view's alarm, Card L is drawn above Card S. A leftover row keeps its Stop in every state.
* Height: at most 760 pt in every state (a quiet Mac; 11 sessions with one waiting and one leftover; critical
  with a runaway; nine leftovers; Capacity off; a failed reading). When it does not fit, in this order: the
  column caption goes; idle and shell rows fold, smallest first, into `+N more`; then working rows; listed
  leftovers fold into one line; attention leftovers beyond four fold into `+N more · covered by Stop all`; the
  holders line moves into a tooltip. Never cut: Card A's head and sentence, alarm rows, notes, and rows that
  are waiting, at a limit or out of credits.
* The Hub's Mac strip: its pill is unchanged; a click anywhere else opens the Mac tab and keeps the menu open.
  The Claude tab's sessions card stays as it is and gains one 20 pt row that opens the Mac tab.
* No session row offers a stop, an end or a signal of any kind.

### 13.6 The title

`title_show_capacity`, default off, with its switch beside the other title switches. With the default a quiet
machine's title is byte for byte what it was. On: `+N` after the Antigravity chip (in the compact title: as its last
group, after one space, its width bound growing by exactly that), in the machine half's
tone (quiet, warning for tight, critical for no: the figure is the machine's, so a full account does not
paint it); `mem!` in the critical state; nothing at all when the
machine half is unknown. The slimming of a long title never rewrites or drops it. Switching it never
changes which title is drawn: every other title switch turns a compact title into the standard one, because
the compact title draws none of those parts; it does draw this one.

### 13.7 The CLI and the other menus

`bswap capacity` opens with the sentence. `bswap capacity sessions` prints the joined rows. `bswap capacity
--json` gains one key, `control`, holding `to_json(room)`; no existing key changes. The two native menus, the
tail's `Mac` submenu of the three card layouts and the TUI's capacity menu list the same rows from the same
object.

### 13.8 Riding along

* A Capacity reading older than three intervals is not shown as current anywhere (until now `stale` was set
  only when a pass failed, so a stalled worker left the last figure standing).
* `bswap status --json` no longer writes `idle` for a session whose status is empty.
* One log line when the answer changes its verdict or its reasons (`control: start another no (swapping) ·
  machine no · quota yes · 13 sessions, 6 helpers`): the model's own words and two counts, no name.

### 13.9 Not in this wave

Any new notification, a state file or a command for agents (`room.json`, `bswap room`), a resume or a terminal
action on a healthy session, rows for single Codex or Antigravity sessions, a dashboard section.

### 13.10 As built so far, and three engine fixes that ride with this wave

**The model as built** (`control.py`, merged): section 13.2's names, plus `capacity_is_current`,
`machine_current(room)`, `display_key` and `clock_key`, and the words of a row as functions (`account_cell`,
`spend_cell`, `memory_cell`, `state_cell`, `row_tip`, `row_cells`, `sessions_heading`, `helpers_line`,
`more_line`): every surface calls these and formats nothing itself. A duration is taken at the room's own
`built_at`, never from a clock on the UI thread. Money is a float, as `contracts.Usd` is. Built from the live
Mac before anything was drawn: 11 sessions and 5 helpers, every state with its stamp, the registry's start and
the process table's start 0.23 to 1.00 s apart (tolerance 2 s), 10 of 11 sessions with a spend row. That run
also found that the fleet's second place that builds a row dropped the three new fields for every row with a
pin or an owner; it is fixed and has its own test.

**A session stopped at a limit stays marked.** Measured over 900 transcripts (16 stops, 21 October to
3 December): every stop is an assistant record marked as an API error, model `<synthetic>`, error
`rate_limit`. The person came back after a median of 1,180 s (5.7 s to 6,690 s). In 5 of the 16 the session
wrote other records while still stopped (queued notices of background tasks, one scheduled-task record), so
"the transcript grew" does not mean "it resumed". Until now the fleet dropped the flag 180 s after the
transcript's last change, so the mark described three minutes of a stop that lasted twenty. Rule: once a stop
is seen for a (pid, session id), the flag holds while that process lives, until a later record is the person's
own text or an assistant reply that is not an error; records of any other kind do not release it. The stop's
own time is kept (`limit_since`), so the row can say for how long: `at a limit 30m+`.

**Heat reads the level macOS publishes.** `NSProcessInfo.thermalState` read `fair` while the notify key
`com.apple.system.thermalpressurelevel` read 2 (heavy) in 48 of 48 samples of an independent recorder over
23 minutes of load, and again when read side by side. The heat state needed `serious` or `critical`, so it
could not have been raised that evening. Rule: the engine reads the notify key through `ctypes` (0 nominal,
1 moderate, 2 heavy, 3 trapping, 4 sleeping); `NSProcessInfo` stays as the fallback when the key cannot be
read (nominal, fair as moderate, serious as heavy, critical as trapping). Heat is raised by heavy or above
held for 60 s and cleared by nominal or moderate held for 120 s.

**Heavy processes of other users are listed.** libproc tells a user process nothing about another user's
processes (216 of 685 on this Mac), the window server among them. One `ps` call a minute, bounded at 2 s and
never on the UI thread, lists those whose resident size is 1 GB or more, as their own group beside the other
heavy apps, marked `resident` because it is not a footprint. Their size is added to no figure that is
computed from footprints. A failed call leaves the group empty with a note.


### 13.11 What the first look at real data and the review changed

**Built from the live Mac between stages.** The model lane's 30 tests were green and all 15 real rows had lost
the three new fields (13.10). The tab lane's tests and renders were clean, and drawn from that evening's real
readings the machine line was cut in the middle of a figure, the order looked unsorted in 256 MB steps, and
three merely detached processes wore the warning mark and the orange Stop of a proven leftover: the line now
keeps whole parts and drops what does not fit (the word "wanted" first); the order uses the display's own step;
a detached leftover gets a plain mark and a plain pill, an attention leftover keeps both.

**The join of the three lanes.** The CLI cannot read accounts, so its answer was always "unknown, accounts not
read": the two halves and "by memory alone" above. The first join ran the real `ps` inside a test; one rule now
says whether a table is the real one (`procs.reads_live_processes`), and both sides of it are tested.

**An independent review** (five readers on another model, a verifier for every finding): no blocking finding,
eleven should-fix, seven optional, two refuted; both refutations held when checked. All eighteen are fixed:

* *Rebuilds nobody can see.* Time republishes only what a row draws: `clock_key` covers the session rows and
  the words `state_cell` draws for them, never the helpers; the tick builds the room and publishes only when
  `display_key` differs. A room that cannot be built is not shown at all (every surface says the sessions could
  not be read), where keeping the old one would have republished on every wake.
* *A stop that vanished.* The limit latch is pruned by whether the process ended, not by whether this pass read
  its record. And its cost: with the latch as first built the owner lookup read 3,145,728 bytes of transcripts
  per pass for 12 unchanged sessions (196,608 before the latch); it now reads none, and only the new bytes of a
  transcript that grew.
* *One source per figure.* The next reset in the sentence and in the title come from one helper on the worker's
  clock; the day key and the percent text come from `contracts`; the sentence's tone and the heat tone
  (`capacity.heat_tone`) are functions, not four tables.
* *The CLI.* A missing or unreadable spend file reads "spend not counted", never "no spend recorded today".
* *Cost on the UI thread.* The tab's fold decides from heights and builds each card once or twice (20 builds per
  card at 25 sessions before); the native menu's wrap fits a line in 3 to 5 measurements (4 to 16 before).


### 13.12 What the first live evening changed (round 2)

Wave 1 went live at 21:02 on 4 December. Over its first 25 minutes the panel's own footprint went from 86.6 to
94.6 MB and stayed there, its heap held 187 bridged strings at minute 1 and at minute 26, and the answer was
logged once per change. Three things showed on the live tab and in the log, and one in the notifications:

* **Rows close in memory read out of order** (609 MB above 613, 468 above 524): inside one 100 MB step the
  older session came first. A drawn memory figure is now held until the fresh reading has moved 50 MB
  (`MEMORY_HOLD`), and rows are ordered by exactly the figure they draw. `control.build` takes the room
  published before (`previous`); the CLI has none and draws fresh readings. The helpers' total is held the same
  way (`ControlRoom.helpers_footprint`), and `display_key` reads the drawn figures as they are.
* **The title figure did not reach the compact title,** which is the title the Mac this was built on runs. It
  is the compact title's last group now, and switching it leaves a compact title compact.
* **For one second after a start the answer said Capacity was off.** With the setting on and no reading yet it
  says the machine has not been read (`machine_unknown`); `capacity_off` is the setting alone.
* **Runaway notifications were a flood** (58 on the alarm's first day): section 4.6 has the measurement and the
  rule that followed.


## 14. Worktrees, wave 2: decisions for the build (4 December 2026)

The plugin lists git worktrees by what holds them and moves the "lost" ones to the Trash. Section 4.14 deferred
that; the owner asked for it inside the panel. This section is the brief for the build and replaces 4.14.

### 14.1 Measured before the build (this Mac, 4 December 2026)

* **How many.** 278 registered worktrees besides the main checkouts, in 23 of 81 repositories (79, 53, 26, 23
  and 12 in the five largest). 116 sit under `<repo>/.claude/worktrees/`, 55 under `<repo>/.worktrees/`, the
  rest elsewhere: Codex's own folder, another IDE's own folder, temporary folders.
* **What they hold.** 200 are clean and hold commits their repository's default branch lacks; 36 have
  uncommitted or untracked entries; 21 are clean, merged and unlocked; 18 are registered while their folder is
  gone; 2 are locked; 1 could not be read. No live session had its folder inside any of them. Among the clean
  ones with commits, some stand on a detached HEAD whose tip is on no branch, tag or remote ref (2 of the 116
  under `.claude/worktrees/` by this probe, 5 in all by the design swarm's): only that folder's registration
  keeps those commits.
* **Merged cannot be known for a squashed pull request** without asking the host: ancestry fails by
  construction. No network call is added, so such work reads "unmerged" and is kept.
* **The desktop app's registry** (`git-worktrees.json`) lists no worktree on this Mac, and cannot see the ones a
  CLI session's agents make. It is one source among several, never the definition of "lost".
* **The plugin's move**, read as data: its one check of content is an empty `git status`; an unreadable status
  and a folder with no `.git` both pass; then `mv` and `git worktree prune` for the whole repository. Here it
  would accept 100 of the 116 worktrees under `.claude/worktrees/`, 96 of them holding commits the default
  branch lacks.
* **The Trash, tried on a throwaway repository.** `NSFileManager trashItemAtURL` moved a worktree folder in
  42 ms and kept its name; two folders of one name got distinct names. With git's registration left alone, the
  folder moved back to its place worked at once (same HEAD, ignored files back, no repair), and meanwhile its
  branch could not be checked out elsewhere. After `git worktree prune` the folder moved back was no longer a
  worktree and `git worktree repair` refused it.
* **Costs.** Asking all 563 processes of the user for their working folder took 7 ms. Reading status and
  history for every worktree took 84 s on a busy Mac, and longer with ignored files. Disk was not short
  (about 650 GB free), so the view's first job is what could be lost, not what could be freed.
* **Sizes.** On APFS `du` overstates what removing a worktree frees (cloned files). A file's private size reads
  0 for a clone and the full size for a copy (the design swarm's probe).

### 14.2 Finding worktrees

`cc_usage_widget/worktrees.py`, an engine module (standard library only, importable bare). Sources, joined on
each repository's common git folder: the folders of live sessions and of every process of the user (walk up to
`.git`; a `.git` file's `gitdir:` leads to the admin folder, its `commondir` to the repository); the folder
`~/.codex/worktrees/`; one optional root from the setting `worktree_root` (default empty), walked four levels
deep at most once an hour; the desktop app's registry (`~/Library/Application Support/Claude/git-worktrees.json`), which the engine reads itself at every discovery and again at every verdict: no file is a reading (the app keeps nothing), a file that cannot be understood is unknown. Worktrees are enumerated
from git's own files (`<common>/worktrees/<id>/gitdir`, `locked`, `HEAD`), not by running git. The view says
how many repositories hold a worktree, of how many it searched (`in 24 of 84 repositories`), and from which sources: a repository outside them is not counted, and the
view says so instead of calling the count complete.

Paths stay inside the worker. What is published names a worktree by its repository's folder name, its own
folder name and a token (`wt:` and a short hash); no path, no branch name and no lock text reaches a row, a
log line, JSON or a file.

### 14.3 States, the first that holds, and the phrase a row shows

| State | Phrase | Ever offered |
|---|---|---|
| `in_use` | `a session works here` / `a process works here` | never |
| `leased` | `the app keeps it for a session` | never |
| `locked` | `locked` | never |
| `recent` | `changed 34 min ago` (under 120 minutes) | never |
| `changes` | `3 uncommitted or untracked` | never |
| `only_here` | `2 commits on no branch: only this folder holds them` | never |
| `unmerged` | `5 commits not in main` | never in this wave |
| `merged` | `clean, merged into main (as of the last fetch)` | if 14.4 holds |
| `gone` | `git still lists it; the folder is gone` | no action in this wave |
| `unknown` | `could not be read` | never |

Who made it is shown beside the state and is never guessed: `Claude Code` under `<repo>/.claude/worktrees/`,
`Codex` under `~/.codex/worktrees/`, `the app` when the registry lists it, otherwise `you, or unknown`
(that covers `<repo>/.worktrees/`, which the owner's own rule reserves for hand-made worktrees).

### 14.4 What may go to the Trash (all must hold; a failed read means not offered)

1. A registered worktree that is not the main checkout, whose folder is a real directory (not a symlink) and
   whose `.git` file points back to its own admin folder.
2. Made by Claude Code: its path is under `<repo>/.claude/worktrees/`. Nothing else in this wave.
3. Not locked, and not kept by the desktop app. A folder the app's registry lists at all is kept, lease or no
   lease: the app's pool for new sessions sits under the same `.claude/worktrees` as Claude Code's own, so
   rule 2 cannot tell them apart, and a pooled folder is clean, merged and idle. The registry is read again at
   the verdict; one that cannot be understood leaves this rule unknown.
4. `git status --porcelain --untracked-files=all`, run with no optional locks and no fsmonitor, exits 0 and
   prints nothing, and `git ls-files -v` shows no tracked file flagged assume-unchanged or skip-worktree (status
   never reports their edits, so a sparse checkout is never offered). Any other exit is unknown. None of the
   caller's `GIT_` variables reaches git.
5. HEAD is an ancestor of the repository's default branch as last fetched.
6. Every ignored entry is a regenerable cache from the fixed list (`node_modules`, `.next`, `.turbo`,
   `coverage`, `playwright-report`, `test-results`, `.pnpm-store`, `.DS_Store`, `*.tsbuildinfo`,
   `next-env.d.ts`, `__pycache__`). Anything else could be a secret or work, and the row says so.
7. Nothing nested in it: no other worktree's folder, no second `.git`, no mount point.
8. No process of the user and no live session has its working folder at or under it (every process, real
   paths, compared on a path boundary), read last, immediately before the verdict. If the panel cannot read its
   own working folder, or does not find itself in the process list, nothing is offered at all.
9. No file in it, and nothing in its admin folder, changed in the last 120 minutes.
10. It is on the same volume as the Trash it would go to.

On this Mac that is 0 to 2 worktrees. Loosening rule 2 or rule 5 is the owner's decision and is not built.

### 14.5 The move

One folder at a time, on the worker, after a sheet that names how many, their repositories and why each
qualifies. Immediately before each move every rule of 14.4 is read again for that folder; one that no longer
holds is kept and named. The move is `trashItemAtURL`, behind an injected seam as the killer is in section 12:
tests pass a recording stand-in, and with none given a process running under the test switch moves nothing.
Nothing is deleted, no branch is touched, and **git's registration is left alone**: a folder put back works
again at once. The sheet says the two costs in plain words: the branch stays reserved until that registration
is pruned, and Put back stops working once anything prunes it. While the panel runs it remembers where the
Trash put each folder and offers Put back, which checks that the Trash still holds that very folder (its
device and inode), that the registration still names the old place and that the place is free, and moves the
folder back with a rename that refuses an existing destination. The record outlives one engine: it is handed to
the next when the worktree settings change or the job restarts, and is dropped only when the Trash no longer
holds the folder or git's record of it is gone. One log line per folder: repository name, folder name, outcome.

### 14.6 Cadence and bounds

Never on the UI thread and never inside the 10 s Capacity pass. A slow job of its own: discovery every 10
minutes, status and history only for worktrees whose key (admin id, HEAD, index time, folder time) changed,
each git call bounded at 10 s, each slice at 2 s, with the worker's commands (a switch, a Stop) never waiting
behind it. A time-out is `unknown`. A reading older than an hour is read again whatever its key (the key does
not move when a tracked file in a subfolder is edited). It publishes only when something a person can see
changes (a count, a state, the offer, the list in the Trash, the sources, a note, the partial mark, a drawn
size), at most every 10 s while a first read is partial, and the view says when it was read. A read is partial
until every merged, agent-made row has a verdict: a verdict in hand is applied whatever is left of a slice (an
offered row never vanishes for one snapshot), a row with none is judged while there is time and one per slice
even when there is none, and until then the view says `N not judged yet`. A partial slice that made no progress
is followed by the next after 10 s, never at once.

### 14.7 Sizes

`at least X`: the sum of the private size of regular files with one link, measured for the offered folders
and capped per pass (the cap counts every entry looked at, and the pass stops at the slice's deadline); a
partial walk says `(partial)`. The words are `at least X in these folders, released
when you empty the Trash, possibly less`. Never "frees", never a `du` figure in the menu.

### 14.8 Where it shows

A two-way bar under the Mac tab's first card, `Sessions | Worktrees`. The Worktrees side leads with what could
be lost (`only_here`, then `changes`, then `unmerged`, each with its count and oldest age), then `Can go`
with its button when it is not empty, then `In the Trash, can be put back`, then the rest. A click on a row
shows its folder in Finder (on a `Can go` row: a click off its Move pill; an `In the Trash` row's click is Put
back, asked first; a group opens its rows as a submenu, and a row there shows its folder; a folder in the Trash
or gone has nothing to show). When a complete read offers nothing, the view says so and why. `bswap worktrees` lists the states (it reads for 20 s by default and says when that was partial; `--wait
SECONDS`, `--all`), `bswap worktrees why <token>` prints every rule
of 14.4 with its outcome, `bswap worktrees trash <token>` asks on a terminal and has no `--yes`. No
notification, no title figure, nothing on the Hub. `bswap doctor` has one line: how many were found, in how
many repositories; it reads no worktree's state.

### 14.9 Names the lanes share

```python
WORKTREE_STATES = ("in_use", "leased", "locked", "recent", "changes", "only_here", "unmerged", "merged",
                   "gone", "unknown")
WORKTREE_MAKERS = ("claude_code", "codex", "app", "unknown")
TRASH_REFUSALS = ("gone", "changed", "not_a_worktree", "maker", "locked", "leased", "status_unreadable",
                  "changes", "not_merged", "ignored_files", "nested", "in_use", "recent", "other_volume",
                  "panel_blind")
RECENT_SECONDS = 7200.0

@dataclass(frozen=True)
class Worktree:
    token: str; repo: str; name: str; maker: str; state: str; evidence: str
    changes: int | None = None; ahead: int | None = None; age_seconds: float | None = None
    size_min: int | None = None; size_partial: bool = False; offered: bool = False; refusal: str = ""

@dataclass(frozen=True)
class TrashedWorktree:
    token: str; repo: str; name: str; moved_at: float

@dataclass(frozen=True)
class WorktreeSnapshot:
    read_at: float; ok: bool = True; repos: int = 0; sources: tuple[str, ...] = ()
    items: tuple[Worktree, ...] = (); trashed: tuple[TrashedWorktree, ...] = ()
    partial: bool = False; notes: tuple[str, ...] = ()

class WorktreeEngine:           # owns the paths; nothing it publishes holds one
    def discover(self, session_dirs, process_dirs) -> None
    def read_slice(self, budget_seconds) -> WorktreeSnapshot
    def judge(self, token) -> WorktreeVerdict      # a fresh read of every rule of 14.4 for one folder
    def path_of(self, token) -> str | None         # for the worker only
```

### 14.10 As built, and what was checked on this Mac (4 December 2026)

**Built.** The engine and the move (`worktrees.py`, `worktrees_trash.py`); a thread of its own that drives them
and three commands (`worktrees_job.py`, the worker in `app.py`); the `Sessions | Worktrees` bar, the view, the
sheets and the native submenus (`themes/`, `app.py`); `bswap worktrees`, `why`, `trash` and the doctor's line
(`bswap_cli.py`). Settings: `worktrees_enabled` (default on) and `worktree_root` (default empty). Names added
after 14.9 was written: `WorktreeSnapshot.repos_holding` and `repos_phrase(snapshot)`; on the engine
`reveal_path_of`, `set_session_dirs`, `put_back_check`, `export_trashed` and `import_trashed`, and the
constructor's `app_registry`; `read_app_registry(path)`.

**Read-only on the real repositories** (22:33). With default settings the panel sees 147 worktrees in 10 of 12
repositories: only what a live session, a running process or Codex's folder leads to. With the Desktop as
`worktree_root`: 301 worktrees in 24 of 84 repositories, read in 117 s over 54 slices; 194 unmerged, 39 with
changes, 20 recent, 20 merged, 18 with their folder gone, 4 in use, 3 holding commits on no branch, 2 not read,
1 locked. **Offered for the Trash: 0.** The two merged folders Claude Code made are kept for ignored files that
are not caches. No offer vanished between two snapshots and no path reached a published field.

**The real Trash call and the real mover, on throwaway repositories made for it** (never a real worktree):
24 of 24 checks from a terminal and 24 of 24 from a one-shot launchd job, each also with the repository inside
a project folder on the Desktop, where the real worktrees live (the call lands in the home Trash); 20 of 20
through the panel's own route, the job driven by hand: found, offered, a kept folder refused and told in words,
moved, listed as in the Trash, not revealed there, put back, and git working in it again.

**Found at the join, by an independent review and by one focused re-read of its fixes.** The review (five
readers on another model, a verifier per finding) had one blocking point, eleven should-fix and fifteen optional;
all are fixed but two optional ones about speed (computing the maker once per discovery, one status call in
place of two), and the re-read found no route to the Trash and three smaller things, fixed too:

* *Unknown read as clean.* The desktop app's list was never read and counted as "not leased" (rule 3); a folder
  listed without a lease could go; tracked files flagged to hide their edits read clean (rule 4); the judge's
  folder walk had no test on its failure routes (the blocking point: the code was right, a planted bug showed
  nothing would have caught it going wrong); a failed read of which branch holds a commit read "unmerged"; a
  reading with no age read "merged".
* *A verdict that could be stale.* Rule 8 was read first, before tens of seconds of git calls; the session
  folders were those of the last discovery; the command line used the sessions from before its question; a
  caller's `GIT_DIR` could point the judge at another tree.
* *States and offers that did not hold still.* An offered row could vanish for one snapshot; a state could stay
  stale for ever after an edit in a subfolder; one unreadable worktree kept the read partial and the thread
  busy; a size walk rebuilt the menu every minute.
* *Put back.* It checked only that something sat at the remembered place; the record died with its engine; the
  rename that refuses an existing destination had never run in a test.
* *Words.* "281 worktrees in 85 repositories" where 85 were searched and 24 hold one; nothing said why no folder
  could go; the doctor read state for 4 s to print a partial line (0.9 s before, 5.6 s with it).

**Not built.** Loosening rule 2 or rule 5 (the owner's decision). A reveal or a Put back for a folder the command
line moved (it says to drag the folder back). **Not verified on a real screen:** that a group row on the tab
opens its rows when pointed at (a view-based menu row with a native submenu); the native menus and the command
line list the same rows.

## 15. The widget, wave 3: decisions for the build (5 December 2026)

The owner's ask, with his panel's Worktrees side and the SwiftBar plugin's menu beside it: a better design and
better usability, "widget like", better navigation, "features to close, kill worktrees", and every improvement
about memory in place beside the widget. The panel of 4 December read 275 worktrees and offered none. This
section fixes the data and the actions first (15.2 to 15.7, built by three lanes on disjoint files); the drawing
is decided on rendered images after a design panel and is recorded in 15.8.

### 15.1 Measured before the build (this Mac, 4 and 5 December 2026; files in `.research/probes/`)

* `worktree-tiers.txt`: 273 worktrees in 23 of 85 repositories, every state read in 51 s, 255 rows judged in
  216 s. By state: unmerged 186, changes 37, merged 22, gone 18, recent 4, only here 3, locked 2, unknown 1. By
  maker: unknown 143, Claude Code 118, Codex 12. Every rule of 14.4 holds for 1 folder made by Claude Code and,
  but for rule 2, for 9 made elsewhere. With rule 5 as the only rule that fails (HEAD on a branch that stays):
  9 more made by Claude Code (the tip of 7 is on a remote) and 44 made elsewhere (20 on a remote). What keeps
  the others, a row counted once per rule: ignored files that are not caches 183, changes 40, changed in the
  last two hours 6, locked or kept by the app 3. Private size, at least: 0.3 GB (1 folder), 0.8 GB (9), 2.0 GB
  (44); 597,051 entries walked for those 54 folders inside the probe's 150 s.
* `worktree-ignored-names.txt`: 212 of 275 worktrees are clean. 64 of them hold only caches of 14.4's list. The
  ignored entries that keep the others, by how many clean worktrees hold each: `dist` 94, `.vercel` 81,
  `.astro` 76, `shots` 42, `.local` 24, `media` 19, `.data` 18, `.nuxt` 10, `.output` 9, husky's generated hook
  files 6, `build` 4, `.env` 3, `.env.local` 2, `.secrets` 1.
* The SwiftBar plugin's rule, read as data and never run: a worktree under `.claude/worktrees` that the app's
  registry does not list, with no session's folder at or under it and an empty `git status --porcelain`, is
  "lost"; one confirmation moves them all to the Trash with the words "Their branches stay in git", then it
  prunes. It reads no ignored file and does not ask whether HEAD is on a branch.
* `session-end-probe.txt`: SIGTERM sent to a throwaway interactive session the probe started itself (one prompt
  answered first): gone after 1.32 s with exit code 143, both of its child processes gone within 3 s, its last
  screen printed its own resume command, and its transcript held 55 records, every line parsable.
* The wall: `sysctl vm.compressor.segment.total vm.compressor.segment.limit` read 394,016 of 1,234,882 (32%)
  at 00:07 on 5 December, half an hour after a restart. The Mac-load recorder of another session (its rows:
  `~/.claude/state/mac-load/<UTC day>.jsonl`, `s` rows with `mem.seg` and `mem.seg_limit`) read 93.5 to 94.4% at
  a peak on 4 December, the evening macOS ended 4,259 processes when that store ran out.

### 15.2 Tiers: what may be moved, and by which action

Rule 2 (the maker) and rule 5 (merged) no longer decide whether a folder may go; they decide which group it
is in and what its sheet says. `offered` keeps its meaning (all ten rules of 14.4 hold) so every older reader
stays right; a row's `tier` is new.

```python
WORKTREE_TIERS = ("safe", "yours", "local", "work")     # "" means kept
```

The tier comes from one fresh verdict, the first line that holds:

| | When | Tier |
|---|---|---|
| a | rule 1, 3, 7, 8, 9 or 10 fails or could not be read | `""` |
| b | rule 4 could not be read (status failed, or a tracked file hides its edits) | `""` |
| c | rule 4 fails: uncommitted or untracked files | `work` |
| d | whether HEAD is on a branch could not be read, or the ignored list could not be read | `""` |
| e | HEAD is on no branch and no branch or remote ref holds it | `work` |
| f | some ignored entry is not regenerable (15.3) | `local` |
| g | made by Claude Code | `safe` |
| h | made by anything else (Codex, by hand, unknown) | `yours` |

A folder the app's registry lists is kept by rule 3 before any of this. `Worktree` and `WorktreeVerdict` gain,
all with defaults: `tier: str = ""`, `on_branch: bool | None = None`, `local_count: int = 0` (ignored entries
that are not regenerable) and `local_names: tuple[str, ...] = ()` (at most three of them, the last path part
only, at most 32 characters each). The names reach a single folder's sheet and `bswap worktrees why`, and
nothing else: no log line, no notification, no JSON.

| Tier | Action |
|---|---|
| `safe` | one action for the whole group, after one sheet |
| `yours` | one action for its group, after its own sheet, which says who made them |
| `local` | one action for its group, after its own sheet, which says they hold ignored files that are not caches |
| `work` | one folder at a time, after a sheet that says what only that folder holds |
| kept | none |

### 15.3 Regenerable names (rule 6, widened)

14.4's list, plus build outputs and tool caches by an ignored entry's own name: `dist`, `build`, `.vercel`,
`.astro`, `.nuxt`, `.output`, `.svelte-kit`, `.cache`, `.parcel-cache`, `.vite`, `.swc`, `.eslintcache`,
`.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.gradle`, `.dart_tool`, `Pods`, `.wrangler`, `.expo`,
`storybook-static`, `.nyc_output`, `.ipynb_checkpoints`, `.venv`, `venv`, `target`, `.temp`, `*.egg-info`, and
every entry under `.husky/_/`. Left out on purpose, because they can be work or secrets: `out`, `tmp`, `logs`,
`*.log`, `.local`, `.data`, `shots`, `media`, every `.env*`, `.secrets`.

### 15.4 The move by tier

`worktrees_trash.trash(token, *, engine, allow=("safe",), trasher=None, log=None)`: every rule is read again,
and the folder moves only when the fresh verdict's tier is in `allow`; otherwise it is refused with the
verdict's own refusal, or `tier_changed` when the folder is now in another tier than the person agreed to.
The job's `trash` request takes `TrashAsk(tokens, allow=("safe",))`; a bare tuple of tokens still means
`allow=("safe",)`. `work` is honoured only for an ask that names exactly one token. While a batch runs the
snapshot carries `moving=(done, total)`, published at most once a second; `trash_stop` ends a batch after the
folder in hand. Put back, the record and "git's registration is left alone" are as in 14.5. One log line per
folder: repository name, folder name, tier, outcome. On the command line: `bswap worktrees` lists the groups by
tier with their sizes, `bswap worktrees trash <token>` works for any tier and says what the folder holds, and
`bswap worktrees trash --tier safe|yours|local` moves a group after one `[y/N]` on a terminal: no `--yes`,
never `work`.

### 15.5 Sizes for every row

The walk of 14.7 reaches every row in time: queued `safe`, `yours`, `local`, `work`, then kept rows; at most
2 s of walking in any 10 s; none while Capacity's state is critical or swapping (as built, 15.10: a "no" reached
by zero headroom alone does not hold the walk; `app._worktree_hold`). Results live in
`worktree_sizes.json` in the data home, keyed by token, with the row's state key, bytes, entries and the time:
no path and no name. A size is walked again when its key changes or after 24 hours. `WorktreeSnapshot` gains
`sizes_left: int = 0` and `moving: tuple[int, int] | None = None`. A group's figure is the sum of its sized
rows and says "at least" while a row in it is unsized or partial.

### 15.6 Ending an idle session (this replaces the last line of 13.5 for idle sessions only)

A row may be ended when its state is `idle`, has been for at least 900 s, it is not a helper, and its identity
(pid and process start) is known. `SessionLine.can_end: bool = False` and `end_note: str = ""` (why not, in
plain words: `working`, `a background task runs`, `waiting for you`, `idle for under 15 minutes`, `at a
limit`, `not read`). `cc_usage_widget/session_end.py`, standard library only, in the pattern of
`capacity_stop.py`: `end(pid, start_us, *, sessions, table, killer=None, log=None)` reads the registry and
the process table again, refuses unless the process is the same one (pid and start), is a session root of this
user, and is still idle for 900 s, then sends SIGTERM once. It never sends a second signal and never SIGKILL.
Outcomes `sent`, `refused`, `suppressed`, `failed`; refusals `gone`, `changed`, `not_a_session`, `not_idle`,
`not_mine`. With no killer given, a process under the test switch sends nothing. The app: command
`session_end` with payload `(pid, start_us)`, `ThemeActions.session_end(line)` (ask, then end) and
`themes.session_end_sheet(line)`. The sheet says the conversation is saved and how to resume it. No batch, no
end by age. `bswap capacity end <name>` asks `[y/N]` on a terminal and has no `--yes`.

### 15.7 Memory: the wall, the holders, the savers

* `Machine.wall_used` and `Machine.wall_limit` (`int | None`, the two counters of 15.1, read each pass;
  `None` on a Mac that lacks them), `capacity.wall_share(machine) -> float | None`, `WALL_NEAR = 0.80`,
  `WALL_AT = 0.90`. At `WALL_AT` the state is `critical`, with a reason that says compressed memory is at N% of
  what macOS allows and that macOS ends processes at the limit. From `WALL_NEAR` a new soft state, `wall`.
  Before it ships the rule is replayed on the recorder's rows of 4 December and the number of notifications it
  would have sent is written in 15.10: a rule tried only on the incident it was written for floods on ordinary
  traffic (4.6).
* The answer of 13.4: the machine half is `no` at `WALL_AT` (reason `memory_wall`) and `tight` from
  `WALL_NEAR` (reason `wall_near`).
* `CapacitySnapshot.system_big`: processes of root and of other users that hold 1 GB or more, which libproc
  cannot read: one bounded `top -l 1 -o mem` at most every 300 s, off the UI thread, names only. The cost of
  one call is measured and written in 15.10.
* `ControlRoom.savers: tuple[Saver, ...]`, `Saver(key, title, figure, bytes, action)`, the largest first:
  `idle_sessions` (action `sessions`), `leftovers` (action `stop_all`), `helpers`, `app:<key>` for another
  app holding 4 GB or more, `system:<name>` for a row of `system_big`. A saver with no action is a fact the
  person acts on elsewhere. The notice is the existing `capacity_notifications_enabled`; the widget shows its
  switch.

### 15.8 The view (decided on rendered pictures, 5 December 2026)

Three directions were drawn with the panel's own drawing code from this Mac's data and judged on 35 pictures each by
three judges (the owner, a visual designer, the person blamed when a click loses work). Totals: Tiles 136, Free up
134, Rows 120; two judges ranked Free up first, one Tiles. The build takes Tiles' answer and pages, Free up's action
cards and Rows' quiet risky moves (`.research/build/widget-design-decision.md`, with the pictures).

* **Overview.** The answer card: a large figure in the state's colour (`+4`, `No`, `-` when unknown) beside the verdict
  words (`Room for N more`, `Tight, room for N`, `Full`, `Not now`) and at most two reasons; a memory bar of measured
  parts (sessions, other apps with AI tools, everything else, free) against a tick at the RAM, with its key; the
  compressed-memory line from 80%. `Memory you can get back`: the idle sessions that can be ended, each with `End…`,
  what was left behind with `Stop…`, the gain, how far it goes when more is claimed than the RAM holds, and the biggest
  holder as text. `Disk you can get back`: the safe group's size with its one filled button and a chevron to the rest;
  it folds to one line while the machine half says no. A pages row: `Sessions N`, `Worktrees N`, `Memory`.
* **Pages**, each with a back pill and a one-line answer: Sessions (grouped by what a person can do, `End…` only where
  `can_end`, the Left behind card below); Worktrees (the groups `Can go`, `Made by you or Codex`, `Hold local files`,
  `Hold work`, `Stay`, with count, size and plain line; only `Can go` has a button here); one page per group (rows
  largest first; the yours and local moves are quiet buttons at the end of their own page; each work row has its own
  `Move…`); Memory (the bar, swap, the compressed-memory bar marked at 80% and 90%, the one sentence about claimed
  memory, holders with system processes in plain words and no action, the savers that act, the heavy-check queue,
  the notice switch, Activity Monitor).
* **One filled button per screen**, only for the safe group. A running batch replaces its group's button with progress
  and Stop and dims every other move. Every page fits 760 pt in every state by folding, never by shrinking.
* **Local file names on rows.** A local or work row says what it keeps (`keeps .env, media and 2 more`): at most three
  last path parts, cut at 32 characters. This widens 15.2, which kept them to a folder's sheet and `why`: a person
  deciding on a group needs to see what is in it, and the names are file names of the kind the rows already show for
  folders. They still reach no log line, notification or JSON.
* **Sizes** always read `at least X` (14.7): a size counts only the files that folder alone holds.

### 15.10 As built: the data and the actions (5 December 2026)

Three lanes built 15.2 to 15.7 on disjoint files (126 new tests; 124 planted bugs, each killed by a test) and were
joined on one branch. What differs from the text above, and why:

* **The move.** `trash(token, *, engine, allow=None, ...)`: with no `allow` it keeps 14.5's rule exactly (all ten
  rules), so a bare call never moves more than it did; an explicit `allow` uses the tier. `TrashAsk` defaults to
  `allow=("safe",)` as written. A fourth worker command, `worktree_trash_stop` (payload `None`), ends a batch after
  the folder in hand. A row with no tier says why it is kept with the code of the 15.2 line that keeps it (a
  hand-made locked folder says `locked`, not `maker`), and an offer also needs the branch and the ignored-list
  reads to have succeeded. `TRASH_REFUSALS` gained `tier_changed` at the end.
* **Verdicts and sizes.** Every row in `merged`, `unmerged`, `changes` or `only_here` is judged, clean rows first.
  An offered row is judged again after 600 s, a row that offers nothing after six hours (`VERDICT_RECHECK_SECONDS
  = 21600`): measured read-only on this Mac with the joined build, the first full read judged 69 rows in 388 s and
  214 s of CPU (each judge walks its whole folder), and every later slice with nothing changed took 0.0 s. Sizes
  are walked by `WorktreeEngine.walk_sizes(budget_seconds)`, paced by the job (2 s in any 10 s, none while
  Capacity is critical or swapping); the cache key is a 16-hex hash of the row's key without the default branch's
  tip, so a commit on main walks nothing again. `worktree_sizes.json` is ignored by git, removed by uninstall
  and refused by the packaging leak guard.
* **The memory limit.** `STATE_PRECEDENCE` is critical, swapping, wall, heat, cpu, few_left (the wall after
  swapping, whose answer is no while the wall's is tight). An unread share counts as below the line for clearing,
  after the same 120 s window. Percentages are rounded down everywhere (89.9% is drawn 89%). The answer reads
  the share before the state: from 0.90 it says `memory_wall` even though the state is critical too; a critical
  state the wall did not cause keeps `memory_critical`. Replayed read-only on the Mac-load recorder's file of
  4 December (128 rows with the counters, 22:54 to 23:59 UTC, share up to 95.3%) through the engine's own windows:
  critical by the wall entered once (23:02:17Z to 23:07:18Z), `wall` twice (15.0 and 5.5 minutes); 27.6 minutes of
  5 December (share 12 to 42%) entered neither. `system_big`: one `top -l 1 -o mem -n 30` measured at 1.86 and
  2.06 s wall and 1.68 and 1.90 s of CPU (load 13 to 39), every 300 s from the panel's second pass; after two failed
  or slow calls the list is empty with a note. It overlaps the ps-based `(resident)` rows: a surface draws one.
* **Ending a session.** Identity needs the registry's own `procStart`, not a start lent by Capacity for the same
  pid. `end()` takes `now=` for tests and the CLI. A refused or failed end is told with the existing `Could not stop`
  marker so the refused-Stop path replaces and expires it. Notes: `out of credits`, `a shell runs`, `a helper
  session`, `not read`. Run end to end on a throwaway interactive session the harness started itself
  (`.research/build/session_end_harness.py`): refused with a wrong start time, refused for a process that is not a
  session, refused while idle under 15 minutes, then after 15 minutes of idle sent, exited with 143 within 10 s,
  children gone, transcript intact: 10 of 10.
* **Savers.** `leftovers` counts every leftover; `Stop all` stops the proven ones only, so a surface opens the list
  from this saver rather than stopping everything. The JSON carries key, title, bytes and action.
* **Checked with the real Trash on throwaway repositories:** `trash_harness.py` 24 of 24, `trash_job_harness.py`
  20 of 20, and `trash_tier_harness.py` 32 of 32 (every tier moved by its own ask and refused by the default one,
  `work` only alone, every folder put back with its files, nothing pruned, no branch touched).

### 15.11 What the two reviews and the re-read changed (5 December 2026)

Two five-dimension reviews with adversarial verification, then one focused re-read of every fix:

* **The data and the actions** (7,277 lines): approved with notes, 0 MUST, 4 SHOULD, 10 CONSIDER, 4 refuted. Fixed:
  the menu's old batch (a bare tuple of offered tokens) had reached the move as `allow=("safe",)`, which does not
  read rule 5, so a folder the sheet called merged could move after a fresh read where it no longer was; a bare
  tuple now keeps 14.5's rule. `End` was offered with a start rebuilt from the registry's whole second, which every
  end refused with a false reason; it now needs a start read from the process table. `bswap worktrees` walked every
  folder's size before it asked; it now loads the panel's size file and walks only within its wait, only the chosen
  group for `--tier`. A commit on main judged every row of the repository again; a verdict that offers nothing is
  now kept without the default branch's tip. Plus the ten smaller points (the one-folder question says when the
  branch could not be read; one token pattern; `allowed_tiers` public; a name printed cut still ends its session;
  missing tests).
* **The widget and its wiring** (5,728 lines): approved with notes, 0 MUST, 11 SHOULD, 10 CONSIDER, 5 refuted.
  Fixed: the view remembered a move's group on the click, before the sheet was answered, so a declined ask placed a
  later batch under the wrong group; the batch's group and folders now travel in the snapshot (`moving_tier`,
  `last_batch`, `last_batch_tier`), set by the job. The tab read an unread queue as `not installed`; it uses the
  queue module's own words (`not read`). The native menu kept its own copies of the tab's words and answer; it uses
  the tab's. The sessions page rebuilt its card once per fold candidate; it folds by arithmetic. The queue reader
  sorted every name of a folder anyone can write before its cap; a flooded lane now reads as not read.
* **The re-read** closed 31 of 36 routes outright and 5 in part (each part either fixed or dismissed with its
  reason checked), and found three new problems in the fixes, all fixed with a test each: after a batch every slice
  was published (the job keyed the raw slice against the stamped one); the CLI's closing read had no budget and
  called a complete read partial; three page-head keys repeated on every page and broke the whole-panel unique-key
  checks. Dismissed with their reasons: an unreadable session folder still reads as an empty registry (it fails
  safe; older than this wave; changed in wave 4b, 16.7: a sessions folder that cannot be listed is now one unreadable
record, and every hold counts it as a live follower), and a dirty folder whose ignored list timed out does not say so (the verdict has no
  field for it; the move takes the folder whole and Put back restores it); a second size helper in the themes
  (`_wt_sized` beside `wt_size_of`) gives the same sums; and the overview's own fold loop is not bounded by a test
  (the whole tab measured 9.1 to 10.0 ms a rebuild, median of 5, at a load of 20 to 26).

### 15.9 Not in this wave

Forgetting git's record of a folder that is gone; ending several sessions at once or by age; bringing a
session's terminal to the front; any prune. (The heavy-check queue's row is in: the home session gave its read-only
contract during the build, and `heavy_queue.py` reads the folder without ever writing there; `not installed` until its
tool is.)

## 16. Wave 4: a gate for new agents, and Quit or Restart for the big apps (5 December 2026)

The owner chose four things after wave 3: check the widget on the real screen, gate new agents on memory, review the
ownership work another tool put on main, and add Quit and Restart for the apps that hold the most memory. This section
is the contract of the two builds. Measured at 11:56 UTC on 5 December: 67 GB claimed against 48 GB of RAM, swap 15.5 GB;
Dia 35.4 GB in 82 processes, ChatGPT / Codex 7.9 GB in 93, WindowServer 6.4 GB, all Claude sessions 6.3 GB in 21,
the container VM 4.5 GB in 11, Antigravity 3.6 GB in 23. The apps, not the sessions, hold the memory.

### 16.1 The answer for agents: `room.json` and `bswap room`

* The worker writes `WIDGET_HOME/room.json` after every Capacity pass that built a control room: written to a temporary
  file beside it and renamed (never half-written), mode 0600. Schema `bswap.room/1`:
  `{"schema", "written_at", "read_at", "verdict", "machine", "quota", "reasons", "headroom", "wall_pct",
  "sessions", "helpers", "queue": {"running", "waiting"} | null}`. Counts and words of the answer only: no name, no
  path, no session id, no account. `written_at` is the wall clock of the write; `read_at` the Capacity reading's.
* `bswap room [--json] [--wait SECONDS] [--max-age SECONDS]` reads it. A file older than `--max-age` (default 60 s)
  or missing reads as unknown, never as yes. `--wait` re-reads every 5 s until the machine half is not `no` or the
  time is up. Exit status: 0 yes, 2 tight, 3 no, 4 unknown. It never starts a Capacity pass of its own.

### 16.2 The gate: `tools/agent_memory_gate.py`

A Claude Code PreToolUse hook for the tools `Agent`, `Task` and `Workflow`, shipped in the repository and run from the
live install (`~/.claude/cc-usage-widget/tools/agent_memory_gate.py`). Standard library only.

* It reads `room.json` (the path may be set with `AMG_ROOM`). Missing, unreadable, malformed, or older than 60 s:
  the call goes on, silently. The machine half not `no`: the call goes on, silently.
* The machine half `no`: it waits, re-reading every 5 s with up to 2 s of random spread, for at most `AMG_WAIT_S`
  seconds (default 90). When the answer stops being `no` the call goes on, with one line of `additionalContext` saying
  how long it waited and why. When the time is up the call still goes on, with `additionalContext` saying the Mac is
  still full, the reason in the answer's own words, and that starting fewer agents helps. **It never denies a call
  and never waits past its bound**: a gate that blocked would stall every swarm on the Mac.
* Off: the file `~/.claude/state/agent-memory-gate/OFF` or `AMG_OFF=1`. One line per wait to
  `~/.claude/state/agent-memory-gate/log.jsonl` (mode 0600): the time, the seconds waited, the outcome, the reason
  code. No prompt text, no tool input, no name.
* Installed by the integrator in `~/.claude/settings.json` with `timeout: 120`, behind `test -f <file> || exit 0` so
  that a removed install never fails a call.

### 16.3 Quit and Restart for the big apps: `cc_usage_widget/apps.py`

* **Which apps.** From the Capacity reading's `tools` and `other_apps` with a footprint of 1 GiB or more, each matched
  to a running macOS app (a bundle with a regular activation policy) through a seam that lists running apps:
  bundle id, process id, launch time, name, bundle path. Never offered: an app that hosts a live Claude Code or Codex
  session (an app process is an ancestor of a session root: Terminal, iTerm, Warp, Ghostty, VS Code, Cursor, the
  Claude desktop app when it does), Finder, the Dock, any system process, and the panel itself. An app whose
  identity is not read is not offered.
* **Quit.** A polite quit (`NSRunningApplication.terminate`): the app may ask to save or say no. Never a force quit.
  Outcomes `sent`, `refused`, `suppressed`, `failed`; refusals `gone`, `changed` (another process or launch time),
  `hosts_session`, `not_offered`. Under the test switch nothing is sent.
* **Restart.** The same quit, then up to 60 s for the app to exit, then it is opened again by its bundle id. If it has
  not exited by then, nothing is opened and the person is told it may be asking to save. Whether it reopens its
  windows is the app's own setting: the sheet never promises it.
* **Container VM.** Its app (Docker Desktop or OrbStack) is offered; the sheet says its containers stop and start
  again only if their restart policy says so.
* **History.** For each offered app the panel keeps one point a minute (the highest footprint of that minute) for six
  hours, in memory only.
* **Names.** `apps.AppOffer(key, title, bundle_id, pid, launched_at, footprint, procs, can_quit, can_restart, note,
  history)`; `UiSnapshot.apps: tuple[AppOffer, ...]` (last field); worker commands `app_quit` and `app_restart`
  with payload `(bundle_id, pid, launched_at)`; `ThemeActions.app_quit(offer)` and `app_restart(offer)`;
  `themes.app_quit_sheet(offer)` and `app_restart_sheet(offer)`; `bswap apps`, `bswap apps quit|restart <name>`
  (asks `[y/N]` on a terminal, no `--yes`).
* **Drawn** on the Memory page only: each holder that is offered gets a quiet `Quit…` and `Restart…` and a six-hour
  line of its memory. The overview keeps its one line (`Holding most: Dia 35.4 GB`). One filled button per screen
  still holds.

### 16.4 Not in this wave

Closing a browser's tabs, capping the container VM's memory, ending several apps at once, anything that runs without
the person's yes.

### 16.5 As built (the wave-4 join, 5 December 2026)

What the lanes and the join settled beyond 16.1 to 16.3. Each point is held by a test.

* **`bswap room`** exits by the machine half (0 yes, 2 tight, 3 no, 4 unknown): `--wait` waits on that half, and an
  agent shares its parent's account. A usage error exits 1, since 2 means tight here. `--wait` takes 0 to 3600 s and
  `--max-age` 1 to 86400 s. It prints no update notice: agents poll it.
* **The gate** prints no `permissionDecision` at all, only `additionalContext` after it waited. An `allow` would
  skip the person's own permission prompt for that Agent or Workflow call (found at the join; the lane had followed
  16.2's word "allow"). `AMG_WAIT_S` is clamped to 0 to 100 s, under the hook's 120 s timeout. `AMG_STATE_DIR`
  moves the off file and the log for tests. The default answer file is the install's `room.json`; `AMG_ROOM`
  overrides it. An answer that becomes missing or stale mid-wait ends the wait (outcome `unread`). Log lines hold
  `at`, `waited_s`, `outcome`, `reason` and `subagent`, never tool input. `package.sh` ships `tools/` when present.
* **Apps hosting a session.** Session roots are the registry's sessions and every Claude Code or Codex CLI process,
  plus a codex binary inside an app bundle **while it runs a process of its own**. Seen live: ChatGPT's codex ran a
  second codex with zsh, Python, node and 19 railway processes, and the lane's first rule (an in-bundle codex is
  never a session) offered ChatGPT for Quit. Terminals (Terminal, iTerm2, Warp, Ghostty, kitty, Alacritty,
  WezTerm) are never offered: a session in iTerm need not descend from the app. A root process's parent the kernel
  will not give is read with one `ps` call.
* **Matching.** The container VM's app is matched by bundle name (Docker, Docker Desktop, OrbStack); when that app
  also has its own row, only the first row carries the buttons. A launch time AppKit does not know (Docker Desktop
  has none) is the kernel's process start.
* **Restart** waits up to 60 s for the exit on its own thread; an app still running then, or one that does not
  reopen, ends as `failed` (`quit_sent`, `reopened` say which). A second restart while one runs is refused as busy.
  `quit()` and `restart()` also take `hosts`, `panel_pid` and `wait_seconds`; `offers()` takes the host pids from
  `session_hosts()`, plus `parent_of` and `panel_pid`.
* **Drawn.** Quit… then Restart…, the Restart… pill at the right edge. Every holder row keeps its figure left of
  the widest row's pills, so the figures stay one column, and a row with neither button draws a few words of why
  there (`apps.short_note`: "session inside", "part of macOS", "a terminal"). The six-hour line has no label of its
  own: the section head reads "memory, last 6 h" while a line is drawn, each line's tooltip gives its span, points,
  low, high and latest, and it is drawn in the "Other apps" colour, never the accent. A minute not read splits a
  line. A holder row's figure may use the room a short title leaves (the queue line "3 running, 0 waiting" was cut
  at a fixed 110 pt on the real screen).

### 16.6 After the review of wave 4 (5 December 2026)

The review (0 MUST, 5 SHOULD, 12 CONSIDER) and a re-read of the ownership fixes settled these. Each is held by a test.

* **An offer's figure is what its quit reaches.** With the process table, an offer's footprint and procs are the app's
  own tree (its pid and every descendant, summed from each process's footprint; a process whose memory cannot be read
  adds nothing and is not counted). Only `container_vm` keeps its group's figure: the VM is launched by launchd for the
  app, not a descendant. A matched app whose tree is under 1 GiB, or cannot be read, gets no offer. The holder row
  still draws the Capacity group's figure; the sheet says what the quit reaches.
* **Cost.** The worker keeps one process table for the apps (built once) and reads the session hosts only when a group
  of 1 GiB or more names a running app, and at most once a minute for the drawing. Quit and Restart read the hosts
  fresh right before anything is sent, so a minute-old drawing never lets a send through. Measured on this Mac over
  20 calls: 23.9 ms median per pass before, 1.8 ms on a pass that reuses the hosts, 21.6 ms on one that reads them.
* **One rule each.** `apps.valid_bundle_id` (fullmatch) and `apps.as_identity` (a launch time that is not finite is
  refused) serve the engine, the opener and the worker's payload check. `bswap apps quit|restart <name>` acts on the
  one same-titled offer that allows the verb and refuses as ambiguous only when several do; its fresh hosts come from
  the process table and the fleet rows alone. The archive upgrade (`_TARBALL_SYNC_ITEMS`) copies `tools/`.
* **Drawn.** The column right of the holder figures is the widest of the row pills and the rows' short reasons, so a
  page with no button still says why. The click map and the tooltips follow `APP_QUIT_LABEL` and `APP_RESTART_LABEL`.
  One control room is built per Capacity pass, for the publish and `room.json` alike. The gate's freshness constants
  (`MAX_AGE_S`, `FUTURE_SLACK_S`, `VERDICTS`, `READ_MAX_BYTES`) are pinned to `room.py`'s by a test.
* **Ownership, from the re-read.** `accounts.follower_dialog_off` is the one proof that a follower will not be asked
  when the default login moves: its registry version honours `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG` AND that pid's own
  start-up environment carries the variable (E8). The panel's alert and the CLI's rotation refusal both use it. A
  follower at a permission prompt holds the compaction switch however long it has waited; only `busy` records take
  the Thinking Guard's 5-minute freshness rule. The CLI hands `fleet.unreadable_records` to `fleet.followers_by_owner`
  like the panel: one parser for the note, one restore rule.
* **Left as written, with the reason.** The CLI judges dialog-off support by the installed Claude Code (will a session
  it launches now honour the variable), the panel by each follower's recorded version (does this running session):
  two questions, one gate function. `app.py` keeps using two private names of `apps` (one package, no behaviour at
  stake). Six CONSIDER-level points of the re-read were listed for the owner in the build notes, not fixed in this
wave; wave 4b fixed all six (16.7).

### 16.7 Wave 4b (5 December 2026, live as 789e57e)

The six CONSIDER points of the ownership re-read, and the same defects wherever else they occurred.

* **An unreadable registry holds every switch.** `fleet.read_registry` lists the folder with `os.scandir`: a sessions
  folder that exists but cannot be listed is one unreadable record (a missing folder is still no sessions). The
  compaction hold, the default-login rotation under followers, the Thinking Guard and the armed turn-boundary switch
  all count an unreadable record as a live, busy follower; the armed switch does not even run the tick under one.
* **A scan that read nothing is unknown.** `bswap roi`, `bswap dashboard` and the panel's ownership re-read count say
  unknown (the dashboard leaves the row out) when the crossings scanner read no transcript, never a 0.
* **The command line.** `/handoff` outside git writes `~/.claude/handoffs/belkins-handoff-<session id>-<time>.md`, and
  `bswap handoff <id>` finds that note by its exact id (the git folder first); `--install-skill` replaces this tool's
  own two earlier skill texts (matched by SHA-256) and still refuses any other file; `bswap fix-thinking` labels an
  owner guessed from the newest transcript "(guess)" and pins nothing from it; `bswap claude` refuses with exit 1 when
  no seat qualifies, no default login is known and no slot was named, instead of launching on slot 1.
* Checked: suite 102 modules / 2,008 tests and CI mirror 102 / 2,001, 0 failed; 39 planted bugs, each caught by its
  own test (24 + 11 in the lanes, 4 at the join).

### 16.8 Leftover Stop and live Codex or Gemini work (5 December 2026)

Found by Codex in the "what is left to build" check and confirmed by a fixture run of the engine: the never row of
section 12.3 knew Claude Code, terminals and shared daemons only, so a detached Codex run got a Stop pill whose Force
stop would have ended live Codex work. The leftover rules now follow app Quit's (16.5). A Codex or Gemini command-line
session (the binary, or a runtime running its script, outside an app bundle) is a session wherever it sits in a tree:
at the root it refuses as `session_root`, below it the tree refuses as `in_use_below`. The codex or gemini binary
inside an app bundle counts only while it runs a process of its own; an idle app engine does not take a tree out.
No such tree existed on this Mac when it was checked.
