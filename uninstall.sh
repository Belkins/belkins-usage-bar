#!/usr/bin/env bash
# Belkins Usage Panel uninstaller.
#
#   ./uninstall.sh                remove LaunchAgent, venv, launchers, shims & runtime caches
#                                 (preserves credentials, history.sqlite & backups by default)
#   ./uninstall.sh --purge-data   also remove credentials (notify.json, gemini_api_key.json,
#                                 codex-accounts/), history.sqlite* & backup-state-*/
#
# Never touches your transcripts (~/.claude/projects, ~/.codex/sessions) or claude-swap.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
HERE_PHYS="$(cd "$(dirname "$0")" && pwd -P)"

PURGE_DATA=0
for arg in "$@"; do
    case "$arg" in
        --purge-data) PURGE_DATA=1 ;;
        -h|--help)
            sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            printf 'error: unknown option: %s (usage: %s [--purge-data])\n' "$arg" "$0" >&2
            exit 2
            ;;
    esac
done

_sh_quote() {
    local sq="'"
    local repl="'\\''"
    printf "'%s'" "${1//$sq/$repl}"
}

_launcher_matches_here() {
    local target="$1"
    [ -f "$target" ] || return 1
    local cand
    local candidates=("$HERE" "$HERE_PHYS" "$(_sh_quote "$HERE")" "$(_sh_quote "$HERE_PHYS")")
    if [ "${HERE#"$HOME"/}" != "$HERE" ]; then
        local rel="${HERE#"$HOME"/}"
        candidates+=("\$HOME/$rel" "\${HOME}/$rel")
    fi
    if [ "${HERE_PHYS#"$HOME"/}" != "$HERE_PHYS" ]; then
        local rel_p="${HERE_PHYS#"$HOME"/}"
        candidates+=("\$HOME/$rel_p" "\${HOME}/$rel_p")
    fi
    for cand in "${candidates[@]}"; do
        if grep -qF "$cand" "$target" 2>/dev/null; then
            return 0
        fi
    done
    return 1
}

PLIST="$HOME/Library/LaunchAgents/com.cc-usage-widget.plist"
if [ -f "$PLIST" ]; then
    launchctl bootout "gui/$(id -u)/com.cc-usage-widget" 2>/dev/null || true
    rm -f "$PLIST"
    echo "removed Belkins Usage Panel LaunchAgent (com.cc-usage-widget)"
fi

# Stop ONLY the instance installed here. `pkill -f "python -m cc_usage_widget"`
# is an argv substring match across the whole machine: it kills a copy running
# from any other directory, which is somebody else's panel, not this install.
# widget.lock carries the owning PID (written under an exclusive flock), so use
# it and verify the PID really is this install before signalling anything.
LOCK="$HERE/widget.lock"
if [ -f "$LOCK" ]; then
    PID="$(tr -dc '0-9' < "$LOCK" 2>/dev/null || true)"
    if [ -n "${PID:-}" ] && kill -0 "$PID" 2>/dev/null; then
        # Confirm the PID's argv actually points at THIS directory.
        if ps -o command= -p "$PID" 2>/dev/null | grep -qF "$HERE"; then
            kill "$PID" 2>/dev/null && echo "stopped Belkins Usage Panel installed here (pid $PID)"
        else
            echo "widget.lock names pid $PID, but it is not this install - leaving it alone"
        fi
    fi
fi

# Remove runtime dirs, caches, shims, helper scripts & temp orphans (never touches
# credentials/history/backups unless --purge-data is passed).
rm -rf "$HERE/.venv" "$HERE/logs" "$HERE/shims"
rm -f \
    "$HERE/codex_scan_state.json" \
    "$HERE/codex_scan_state_quota.json" \
    "$HERE/codex_quota_snapshots.json" \
    "$HERE/scan_state.json" \
    "$HERE/scan_state_dedup.json" \
    "$HERE/rollups.json" \
    "$HERE/settings.json" \
    "$HERE/widget.lock" \
    "$HERE/.codex_accounts.json.lock" \
    "$HERE/run.sh" \
    "$HERE/.bswap_last_switch.json" \
    "$HERE/.widget_wake.json" \
    "$HERE/attribution.json" \
    "$HERE/worktree_sizes.json" \
    "$HERE/room.json" \
    "$HERE/audit_state.json" \
    "$HERE/notify_state.json" \
    "$HERE/dashboard.html" \
    "$HERE/belkins_shop.json" \
    "$HERE/antigravity_snapshot.json" \
    "$HERE/antigravity_statusline.json" \
    "$HERE/update_check.json"

shopt -s nullglob
for leftover in \
    "$HERE"/*.command \
    "$HERE"/.*.command \
    "$HERE"/*.tmp \
    "$HERE"/*.tmp.* \
    "$HERE"/.*.tmp \
    "$HERE"/.*.tmp.*; do
    [ -f "$leftover" ] || [ -L "$leftover" ] || continue
    rm -f "$leftover"
done
shopt -u nullglob

# Remove CLI launchers only if they point to THIS install.
BSWAP_BIN="$HOME/.local/bin/bswap"
BELKINS_BIN="$HOME/.local/bin/belkins"
REMOVED_BSWAP=0
if _launcher_matches_here "$BSWAP_BIN"; then
    rm -f "$BSWAP_BIN"
    REMOVED_BSWAP=1
fi
if [ -f "$BELKINS_BIN" ]; then
    if [ "$REMOVED_BSWAP" = 1 ] || _launcher_matches_here "$BELKINS_BIN"; then
        rm -f "$BELKINS_BIN"
    fi
fi

if [ "$PURGE_DATA" = 1 ]; then
    rm -f \
        "$HERE/notify.json" \
        "$HERE/gemini_api_key.json" \
        "$HERE/codex_accounts.json" \
        "$HERE/history.sqlite" \
        "$HERE/history.sqlite-wal" \
        "$HERE/history.sqlite-shm" \
        "$HERE/history.sqlite.corrupt"
    rm -rf "$HERE/codex-accounts"
    shopt -s nullglob
    for bdir in "$HERE"/backup-state-*; do
        if [ -d "$bdir" ]; then
            rm -rf "$bdir"
        fi
    done
    shopt -u nullglob
    echo "Belkins Usage Panel uninstalled and all local credentials, history, and backups purged (--purge-data)."
else
    PRESERVED=()
    for item in \
        "notify.json" \
        "gemini_api_key.json" \
        "codex_accounts.json" \
        "codex-accounts" \
        "history.sqlite" \
        "history.sqlite-wal" \
        "history.sqlite-shm" \
        "history.sqlite.corrupt"; do
        if [ -e "$HERE/$item" ]; then
            PRESERVED+=("$item")
        fi
    done
    shopt -s nullglob
    for bdir in "$HERE"/backup-state-*; do
        if [ -e "$bdir" ]; then
            PRESERVED+=("$(basename "$bdir")")
        fi
    done
    shopt -u nullglob

    echo "Belkins Usage Panel uninstalled (removed LaunchAgent, venv, launchers, shims, and caches)."
    if [ "${#PRESERVED[@]}" -gt 0 ]; then
        echo "Preserved user credentials, history, and backups in $HERE:"
        for item in "${PRESERVED[@]}"; do
            echo "  - $item"
        done
        echo "Re-run with --purge-data to delete these too: $HERE/uninstall.sh --purge-data"
    fi
fi
echo "Delete this folder to finish: $HERE"
