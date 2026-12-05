#!/usr/bin/env bash
# Build Belkins Usage Panel release archive dist/cc-usage-widget-<version>.zip
# from an explicit ALLOWLIST.
#
# Why an allowlist and not a denylist: WIDGET_HOME defaults to this directory,
# so a live install accumulates its own runtime state right here -
#
#   rollups.json                    every day's token counters
#   scan_state.json                 ~860 KB, one entry per transcript
#   scan_state_dedup.json[.tmp.*]   the current day's request ids
#   codex_scan_state.json           ~250 KB, the absolute path of every
#                                   in-window Codex session (i.e. the names of
#                                   your projects and worktrees)
#   codex_scan_state_quota.json     your ChatGPT subscription used_percent,
#                                   plan_type and reset time
#   settings.json, widget.lock, credentials, backups, shims, helper scripts
#
# - and a hand-built zip from this directory ships all of it. Listing what
# goes IN cannot rot the same way: a new state file is excluded by default, and
# a new source file that is genuinely missing fails the check below loudly.
#
# Usage:  ./package.sh [version]        (default: WIDGET_VERSION from contracts.py)
#         ./package.sh --dry-run [ver]  print the file list and run all checks;
#                                       build nothing

set -euo pipefail

cd "$(dirname "$0")"
DRY_RUN=0
if [ "${1:-}" = "--dry-run" ]; then
  DRY_RUN=1
  shift
fi

DEFAULT_VERSION="$(sed -nE 's/^WIDGET_VERSION[^=]*=[[:space:]]*"([^"]+)".*/\1/p' cc_usage_widget/contracts.py | head -n 1)"
DEFAULT_VERSION="${DEFAULT_VERSION:-1.0.0}"
VERSION="${1:-$DEFAULT_VERSION}"
NAME="cc-usage-widget-${VERSION}"
OUT="dist/${NAME}.zip"

# Runtime-state & secret leak guard (Rule 12). Applied to BOTH --dry-run and
# the final zip listing via a here-string (never `cmd | grep -q` under pipefail,
# where SIGPIPE on early match masks a leak).
LEAK_GUARD_REGEX='rollups\.json|worktree_sizes\.json|room\.json|scan_state|settings\.json|settings\.local\.json|widget\.lock|belkins_shop\.json|\.bswap_last_switch\.json|\.widget_wake\.json|\.compact_marks\.jsonl|\.compact_armed\.json|attribution\.json|audit_state\.json|codex_accounts\.json|codex_quota_snapshots\.json|codex-accounts/|notify\.json|notify_state\.json|history\.sqlite|dashboard\.html|antigravity_snapshot\.json|antigravity_statusline\.json|gemini_api_key\.json|update_check\.json|backup-state-|\.tmp|\.command|logs/|widget\.log|shims/|run\.sh'

_check_no_leaks() {
  local listing="$1"
  if grep -E "$LEAK_GUARD_REGEX" <<<"$listing" >/dev/null; then
    echo "PRIVATE RUNTIME STATE LEAKED INTO ${OUT}" >&2
    exit 1
  fi
}

# --- the allowlist ---------------------------------------------------------
# The code half is DERIVED: every tracked .py in the package and in tests/.
# Outside a git checkout (an unpacked release) the .py files on disk are the
# list. Runtime state never lives under these two directories.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  CODE="$(git ls-files -- 'cc_usage_widget/*.py' 'tests/*.py' 'tools/*.py')"
else
  CODE="$(find cc_usage_widget tests $([ -d tools ] && echo tools) -name '*.py' -not -path '*__pycache__*' | sort)"
fi
[ -n "$CODE" ] || { echo "no source files found - wrong directory?" >&2; exit 1; }
FILES=()
while IFS= read -r file; do
  FILES+=("$file")
done <<<"$CODE"
# The documents and scripts stay an explicit list. The SPECs sit at the root
# here and under docs/ in the public repository (REPO-PLAN §2); take whichever
# exists, and let the absence check below name the root path when neither does.
for spec in SPEC.md SPEC-CODEX.md; do
  if [ ! -f "$spec" ] && [ -f "docs/$spec" ]; then
    FILES+=("docs/$spec")
  else
    FILES+=("$spec")
  fi
done
FILES+=(
  README.md
  CHANGELOG.md
  CONTRIBUTING.md
  LICENSE
  install.sh
  uninstall.sh
  package.sh
)

# Every .py under cc_usage_widget/ and tests/ must be listed: an untracked new
# module would otherwise ship broken, so it fails here until it is committed.
missing=0
while IFS= read -r found; do
  case " ${FILES[*]} " in
    *" ${found} "*) ;;
    *) echo "NOT IN THE ALLOWLIST: ${found}" >&2; missing=1 ;;
  esac
done < <(find cc_usage_widget tests $([ -d tools ] && echo tools) -name '*.py' -not -path '*__pycache__*' | sort)
[ "$missing" -eq 0 ] || { echo "refusing to package an incomplete tree" >&2; exit 1; }

for file in "${FILES[@]}"; do
  [ -f "$file" ] || { echo "allowlisted but absent: ${file}" >&2; exit 1; }
done

FILE_LIST="$(printf '%s\n' "${FILES[@]}")"
_check_no_leaks "$FILE_LIST"

if [ "$DRY_RUN" = 1 ]; then
  printf '%s\n' "$FILE_LIST"
  echo "dry run: ${#FILES[@]} files would go into ${OUT}; nothing written" >&2
  exit 0
fi

# The archive must contain ONE top-level directory. Zipping from *inside* the
# staging dir (`cd dist/$NAME && zip -r ../x.zip .`) flattens it, so `unzip`
# sprays 22 entries into whatever directory the user happened to be in -- their
# Downloads folder -- and the README's own first line, `cd cc-usage-widget`,
# exits 1. The folder is deliberately UNversioned so that one README instruction
# stays correct for every release.
TOPDIR="cc-usage-widget"
rm -rf "dist/${TOPDIR}" "$OUT"
mkdir -p "dist/${TOPDIR}"
for file in "${FILES[@]}"; do
  mkdir -p "dist/${TOPDIR}/$(dirname "$file")"
  cp "$file" "dist/${TOPDIR}/${file}"
done

(cd dist && zip -q -r "${NAME}.zip" "${TOPDIR}")
rm -rf "dist/${TOPDIR}"

echo "wrote ${OUT}"
LISTING="$(unzip -l "$OUT")"
tail -n +4 <<<"$LISTING"

_check_no_leaks "$LISTING"
