#!/usr/bin/env bash
# Belkins Usage Panel installer — idempotent, nothing global, macOS only.
#
#   ./install.sh                           set up the venv + run.sh + bswap/belkins CLI
#   ./install.sh --launch-agent            also write a start-at-login LaunchAgent
#   ./install.sh --launch-agent --reload   ...and (re)load it now: bootout the
#                                          running agent, wait, bootstrap again
#
# Env overrides (mostly for testing):
#   CC_WIDGET_VENV   where the venv lives   (default: <here>/.venv, or claude-swap's)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="${CC_WIDGET_VENV:-$HERE/.venv}"

say()  { printf '\033[1m%s\033[0m\n' "$*"; }
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }

_sh_quote() {
    local sq="'"
    local repl="'\\''"
    printf "'%s'" "${1//$sq/$repl}"
}

_py_ge_312() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1
}

_find_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
    fi
    local cand
    for cand in \
        "$HOME/.local/bin/uv" \
        "/opt/homebrew/bin/uv" \
        "/usr/local/bin/uv" \
        "$HOME/.cargo/bin/uv"; do
        if [ -x "$cand" ]; then
            printf '%s\n' "$cand"
            return 0
        fi
    done
    return 1
}

CLEANUP_FILES=()
_cleanup() {
    local f
    if [ "${#CLEANUP_FILES[@]}" -eq 0 ]; then
        return 0
    fi
    for f in "${CLEANUP_FILES[@]}"; do
        if [ -n "$f" ]; then
            rm -f "$f"
        fi
    done
}
trap _cleanup EXIT

_track_tmp() {
    CLEANUP_FILES+=("$1")
}

_atomic_install_script() {
    local dest="$1"
    local mode="$2"
    local dir base tmp
    dir="$(dirname "$dest")"
    base="$(basename "$dest")"
    mkdir -p "$dir"
    tmp="$(mktemp "$dir/.${base}.XXXXXX")"
    _track_tmp "$tmp"
    cat > "$tmp"
    chmod "$mode" "$tmp"
    mv -f "$tmp" "$dest"
}

LAUNCH_AGENT=0
RELOAD=0
for arg in "$@"; do
    case "$arg" in
        --launch-agent) LAUNCH_AGENT=1 ;;
        --reload) LAUNCH_AGENT=1; RELOAD=1 ;;
        *) fail "unknown option: $arg (see the header of $0)" ;;
    esac
done

[ "$(uname)" = "Darwin" ] || fail "macOS only (Belkins Usage Panel is a menu bar app)"

UV_BIN="$(_find_uv || true)"
TOOLS_DIR=""
if [ -n "$UV_BIN" ]; then
    TOOLS_DIR="$("$UV_BIN" tool dir 2>/dev/null || true)"
fi
if [ -z "$TOOLS_DIR" ]; then
    TOOLS_DIR="${UV_TOOL_DIR:-$HOME/.local/share/uv/tools}"
fi
CSWAP_PY="$TOOLS_DIR/claude-swap/bin/python"

# ── 1. Pick a Python >= 3.12 that has (or can get) rumps + pyobjc ────────────
PYTHON=""
if [ -x "$CSWAP_PY" ]; then
    if _py_ge_312 "$CSWAP_PY"; then
        if "$CSWAP_PY" -c "import rumps, AppKit" >/dev/null 2>&1; then
            PYTHON="$CSWAP_PY"
            say "using claude-swap's venv (rumps already present; account features enabled)"
        else
            say "claude-swap runtime found without menu-bar extras (rumps) — installing rumps into its venv"
            REPAIRED=0
            if [ -n "$UV_BIN" ]; then
                if "$UV_BIN" pip install --quiet --python "$CSWAP_PY" rumps >/dev/null 2>&1 \
                        && "$CSWAP_PY" -c "import rumps, AppKit" >/dev/null 2>&1; then
                    REPAIRED=1
                elif "$UV_BIN" tool install --quiet --upgrade "claude-swap[menubar]" >/dev/null 2>&1; then
                    NEW_TOOLS_DIR="$("$UV_BIN" tool dir 2>/dev/null || printf '%s' "$TOOLS_DIR")"
                    CSWAP_PY="$NEW_TOOLS_DIR/claude-swap/bin/python"
                    if [ -x "$CSWAP_PY" ] && _py_ge_312 "$CSWAP_PY" \
                            && "$CSWAP_PY" -c "import rumps, AppKit" >/dev/null 2>&1; then
                        REPAIRED=1
                    fi
                fi
            elif "$CSWAP_PY" -m pip install --quiet rumps >/dev/null 2>&1 \
                    && "$CSWAP_PY" -c "import rumps, AppKit" >/dev/null 2>&1; then
                REPAIRED=1
            fi
            if [ "$REPAIRED" = 1 ]; then
                PYTHON="$CSWAP_PY"
                say "repaired claude-swap's venv with rumps (account features enabled)"
            else
                say "warning: could not install rumps into claude-swap's venv; falling back to local venv (try: uv tool install --upgrade 'claude-swap[menubar]')"
            fi
        fi
    else
        say "warning: claude-swap's venv uses Python < 3.12; falling back to local venv (try: uv tool install --python 3.12 'claude-swap[menubar]')"
    fi
fi

if [ -z "$PYTHON" ]; then
    if [ -x "$VENV/bin/python" ] \
            && "$VENV/bin/python" -c "import rumps, AppKit" >/dev/null 2>&1 \
            && _py_ge_312 "$VENV/bin/python"; then
        # The version check matters as much as the rumps check: a 3.9 venv built by
        # an older installer would otherwise be adopted forever, since the pin below
        # only guards CREATION.
        PYTHON="$VENV/bin/python"
        say "reusing existing venv at $VENV"
    else
        say "creating venv at $VENV (one-time; installs rumps + pyobjc locally, nothing global)"
        if [ -n "$UV_BIN" ]; then
            # Pin the interpreter: bare `uv venv` uses whatever it finds first,
            # which on a Mac with Xcode CLT can be a Python that cannot build or
            # load pyobjc, producing a venv that installs fine and then fails at
            # import time. 3.12 is the floor the package needs.
            # No `||` fallback: a bare `uv venv` picks whatever it finds first,
            # which on a stock Mac is Apple's 3.9 — it byte-compiles fine and then
            # dies at import on `typing.Self`. Failing loudly beats a venv that
            # installs cleanly and never runs.
            "$UV_BIN" venv --quiet --python 3.12 "$VENV" \
                || fail "uv could not provide Python >= 3.12 (try: uv python install 3.12)"
            "$UV_BIN" pip install --quiet --python "$VENV/bin/python" rumps
        else
            command -v python3 >/dev/null 2>&1 || fail "need uv or python3 — https://docs.astral.sh/uv/"
            _py_ge_312 python3 \
                || fail "python3 >= 3.12 required (or install uv, which brings its own)"
            python3 -m venv "$VENV"
            "$VENV/bin/pip" install --quiet --upgrade pip rumps
        fi
        PYTHON="$VENV/bin/python"
    fi
fi

"$PYTHON" -c "import rumps, AppKit" >/dev/null 2>&1 || fail "rumps/pyobjc failed to install"

# ── 2. Byte-compile as a sanity check (catches a corrupt download) ───────────
"$PYTHON" -m compileall -q "$HERE/cc_usage_widget" || fail "package failed to compile"

# ── 3. Launcher (`run.sh`) ───────────────────────────────────────────────────
# The interpreter guard is load-bearing: a uv tool reinstall, python upgrade or
# cache prune can move or delete the venv, and launchd's KeepAlive would then
# respawn a dead exec in a loop. Re-resolve once, then fail loudly.
HERE_Q="$(_sh_quote "$HERE")"
PYTHON_Q="$(_sh_quote "$PYTHON")"
HERE_COMMENT="${HERE//$'\n'/ }"

_atomic_install_script "$HERE/run.sh" 755 <<EOF
#!/usr/bin/env bash
# Launch Belkins Usage Panel (foreground; Ctrl-C or menu Quit to stop).
# Belkins Usage Panel install: $HERE_COMMENT
#
# The interpreter can move or vanish (uv tool reinstall, python upgrade,
# cache prune); without the guard below, launchd's KeepAlive would respawn a
# dead exec in a loop. Re-resolve once (claude-swap's uv venv), then fail loudly.
WIDGET_DIR=$HERE_Q
PY=$PYTHON_Q
if [ ! -x "\$PY" ]; then
  UV_BIN=""
  if command -v uv >/dev/null 2>&1; then
    UV_BIN="\$(command -v uv)"
  else
    for _cand in "\$HOME/.local/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv" "\$HOME/.cargo/bin/uv"; do
      if [ -x "\$_cand" ]; then
        UV_BIN="\$_cand"
        break
      fi
    done
  fi
  TOOLS_DIR=""
  if [ -n "\$UV_BIN" ]; then
    TOOLS_DIR="\$("\$UV_BIN" tool dir 2>/dev/null || true)"
  fi
  if [ -z "\$TOOLS_DIR" ]; then
    TOOLS_DIR="\${UV_TOOL_DIR:-\$HOME/.local/share/uv/tools}"
  fi
  if [ -n "\$TOOLS_DIR" ] && [ -x "\$TOOLS_DIR/claude-swap/bin/python" ]; then
    PY="\$TOOLS_DIR/claude-swap/bin/python"
    echo "[run.sh] interpreter moved — re-resolved to \$PY" >&2
  else
    echo "[run.sh] FATAL: python not found at \$PY (venv removed or moved?). Re-run: \$WIDGET_DIR/install.sh" >&2
    exit 1
  fi
fi
cd "\$WIDGET_DIR" && exec "\$PY" -m cc_usage_widget "\$@"
EOF

# ── 3b. Belkins Usage Panel CLI (`bswap` & `belkins`) ────────────────────────
_atomic_install_script "$HOME/.local/bin/bswap" 755 <<EOF
#!/usr/bin/env bash
# Belkins Usage Panel CLI launcher (\`bswap\`).
# Belkins Usage Panel install: $HERE_COMMENT
set -euo pipefail
WIDGET_DIR=$HERE_Q
PY=$PYTHON_Q
if [ ! -x "\$PY" ]; then
  UV_BIN=""
  if command -v uv >/dev/null 2>&1; then
    UV_BIN="\$(command -v uv)"
  else
    for _cand in "\$HOME/.local/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv" "\$HOME/.cargo/bin/uv"; do
      if [ -x "\$_cand" ]; then
        UV_BIN="\$_cand"
        break
      fi
    done
  fi
  TOOLS_DIR=""
  if [ -n "\$UV_BIN" ]; then
    TOOLS_DIR="\$("\$UV_BIN" tool dir 2>/dev/null || true)"
  fi
  if [ -z "\$TOOLS_DIR" ]; then
    TOOLS_DIR="\${UV_TOOL_DIR:-\$HOME/.local/share/uv/tools}"
  fi
  if [ -n "\$TOOLS_DIR" ] && [ -x "\$TOOLS_DIR/claude-swap/bin/python" ]; then
    PY="\$TOOLS_DIR/claude-swap/bin/python"
  else
    PY="python3"
  fi
fi
export PYTHONSAFEPATH=1
export PYTHONPATH="\$WIDGET_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec "\$PY" -m cc_usage_widget.bswap_cli "\$@"
EOF

_atomic_install_script "$HOME/.local/bin/belkins" 755 <<'EOF'
#!/usr/bin/env bash
# Belkins Usage Panel CLI launcher (`belkins` alias for `bswap`).
exec "$HOME/.local/bin/bswap" "$@"
EOF

# ── 4. Optional start-at-login ───────────────────────────────────────────────
_write_base_plist() {
    local PLIST="$1"
    # ExitTimeOut: launchd's default 5 s SIGKILLs a quit whose 5 s worker grace
    # plus a tick overruns it, mid final flush (tests/test_ops.py pins >= 11).
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.cc-usage-widget</string>
  <key>ProgramArguments</key><array>
    <string>$HERE/run.sh</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ProcessType</key><string>Interactive</string>
  <key>ExitTimeOut</key><integer>20</integer>
  <key>ThrottleInterval</key><integer>60</integer>
  <key>StandardOutPath</key><string>$HERE/logs/widget.log</string>
  <key>StandardErrorPath</key><string>$HERE/logs/widget.log</string>
</dict></plist>
EOF
}

if [ "$LAUNCH_AGENT" = 1 ]; then
    case "$HERE" in
        "$HOME/Desktop"|"$HOME/Desktop/"*|"$HOME/Documents"|"$HOME/Documents/"*|"$HOME/Downloads"|"$HOME/Downloads/"*)
            say "warning: $HERE is inside a macOS TCC-protected folder (Desktop/Documents/Downloads)."
            say "         launchd agents launched from TCC folders can fail with exit 126."
            say "         recommended install location: ~/.claude/cc-usage-widget"
            ;;
    esac

    LABEL="com.cc-usage-widget"
    DOMAIN="gui/$(id -u)"
    PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
    mkdir -p "$HOME/Library/LaunchAgents" "$HERE/logs"
    chmod 700 "$HERE/logs"

    # Write atomically (0600 temp file + mv) via plistlib.dump() so paths with
    # spaces/&/</> and allowlisted proxy, CA-bundle, and Claude profile env vars
    # (upstream claude-swap #519) are always validly XML-escaped. Explicitly
    # empty lowercase proxy vars (e.g. https_proxy="") are preserved because
    # Python urllib treats them as cancelling their uppercase twin; only
    # completely unset variables are omitted. Never echo values.
    PLIST_TMP="$(mktemp "$HOME/Library/LaunchAgents/.$LABEL.plist.XXXXXX")"
    _track_tmp "$PLIST_TMP"
    chmod 600 "$PLIST_TMP"
    HERE="__CC_WIDGET_HERE__" _write_base_plist "$PLIST_TMP"
    "$PYTHON" - "$PLIST_TMP" "$HERE" <<'PY'
import os
import plistlib
import sys

FORWARDED_ENV_KEYS = (
    "https_proxy",
    "HTTPS_PROXY",
    "http_proxy",
    "HTTP_PROXY",
    "no_proxy",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_SECURESTORAGE_CONFIG_DIR",
    "XDG_DATA_HOME",
)

plist_path = sys.argv[1]
real_here = sys.argv[2]

with open(plist_path, "rb") as fh:
    data = plistlib.load(fh)

placeholder = "__CC_WIDGET_HERE__"
data["ProgramArguments"] = [
    arg.replace(placeholder, real_here) if isinstance(arg, str) else arg
    for arg in data.get("ProgramArguments", [])
]
for path_key in ("StandardOutPath", "StandardErrorPath"):
    val = data.get(path_key)
    if isinstance(val, str):
        data[path_key] = val.replace(placeholder, real_here)

forwarded = {key: os.environ[key] for key in FORWARDED_ENV_KEYS if key in os.environ}
if forwarded:
    data["EnvironmentVariables"] = forwarded
else:
    data.pop("EnvironmentVariables", None)

with open(plist_path, "wb") as fh:
    plistlib.dump(data, fh, fmt=plistlib.FMT_XML, sort_keys=False)
PY
    chmod 600 "$PLIST_TMP"
    mv -f "$PLIST_TMP" "$PLIST"
    say "Belkins Usage Panel LaunchAgent written: $PLIST"

    # launchd reads a plist at bootstrap only, and refuses to bootstrap a label
    # that is already loaded - so on a running agent the new plist (ExitTimeOut
    # above) never takes effect until it is booted out first (R2-OPS-1). Same
    # clean teardown sequence: bootout, WAIT for the teardown (an immediate
    # bootstrap fails with "5: Input/output error"), then bootstrap.
    loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }
    if [ "$RELOAD" = 1 ]; then
        if loaded; then
            say "reloading $LABEL so launchd reads the new plist"
            launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
            for _ in 1 2 3 4 5 6 7 8 9 10; do
                loaded || break
                sleep 1
            done
            if loaded; then
                fail "bootout sent but $LABEL is still tearing down; re-run with --reload"
            fi
        fi
        ERR=""
        for _ in 1 2 3 4 5; do
            ERR="$(launchctl bootstrap "$DOMAIN" "$PLIST" 2>&1)" && break
            loaded && break
            sleep 1
        done
        loaded || fail "could not load $PLIST: ${ERR:-unknown}"
        say "LaunchAgent loaded ($(launchctl print "$DOMAIN/$LABEL" 2>/dev/null \
            | awk '/exit timeout/ {sub(/^[ \t]+/, ""); print; exit}'))"
    elif loaded; then
        say "$LABEL is already loaded and keeps its OLD plist until reloaded:"
        echo "    launchctl bootout $DOMAIN/$LABEL"
        echo "    # wait until 'launchctl print $DOMAIN/$LABEL' fails, then:"
        echo "    launchctl bootstrap $DOMAIN \"$PLIST\""
        say "or let this script do it:   $HERE/install.sh --launch-agent --reload"
    else
        say "activate it now with:"
        echo "    launchctl bootstrap $DOMAIN \"$PLIST\""
    fi
fi

case ":${PATH:-}:" in
    *":$HOME/.local/bin:"*) ;;
    *)
        say ""
        say "note: $HOME/.local/bin is not on your PATH yet."
        say "      add it to ~/.zshrc so 'bswap' and 'belkins' work in every shell:"
        echo '    export PATH="$HOME/.local/bin:$PATH"'
        ;;
esac

say ""
say "Belkins Usage Panel installed."
say "  start manually:  $HERE/run.sh"
say "  CLI & TUI:       bswap (or belkins) — try: bswap status, bswap doctor --fix"
say "then look for Belkins Usage Panel in your macOS menu bar and click it."
