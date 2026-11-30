#!/usr/bin/env bash
# Install the ship-pr skill for Claude Code, Codex, Antigravity (agy), and shared Agents (Gemini CLI).
# Usage: bash scripts/install.sh [--agent all|claude,codex,agy,agents] [--home DIR] [--dry-run]

set -euo pipefail

SKILL_NAME="ship-pr"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ITEMS=(SKILL.md LICENSE agents assets references scripts)

AGENT="all"
HOME_PATH="${HOME}"
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --agent)
      AGENT="${2:-}"
      shift 2
      ;;
    --home)
      HOME_PATH="${2:-}"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      echo "Usage: bash scripts/install.sh [--agent all|claude,codex,agy,agents] [--home DIR] [--dry-run]"
      exit 0
      ;;
    *)
      echo "ERROR: unknown option '$1'" >&2
      exit 2
      ;;
  esac
done

target_dir_for() {
  case "$1" in
    claude) printf '%s/.claude/skills' "$HOME_PATH" ;;
    codex)  printf '%s/.codex/skills' "$HOME_PATH" ;;
    agy)    printf '%s/.gemini/config/skills' "$HOME_PATH" ;;
    agents) printf '%s/.agents/skills' "$HOME_PATH" ;;
    *)      return 1 ;;
  esac
}

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"
  fi
}

build_manifest() {
  local root="$1"
  (
    cd "$root"
    for item in "${ITEMS[@]}"; do
      if [[ ! -e "$item" ]]; then
        echo "ERROR: missing package item: $root/$item" >&2
        exit 1
      fi
      if [[ -f "$item" ]]; then
        printf '%s %s\n' "$(sha256_file "$item")" "$item"
      else
        while IFS= read -r rel; do
          rel="${rel#./}"
          printf '%s %s\n' "$(sha256_file "$rel")" "$rel"
        done < <(find "$item" -type f ! -path '*/__pycache__/*' ! -name '*.pyc' ! -name '*.pyo' | LC_ALL=C sort)
      fi
    done
  ) | LC_ALL=C sort
}

copy_filtered() {
  local src_root="$1"
  local dest_root="$2"
  (
    cd "$src_root"
    for item in "${ITEMS[@]}"; do
      if [[ -f "$item" ]]; then
        cp "$item" "${dest_root}/${item}"
      else
        while IFS= read -r rel; do
          rel="${rel#./}"
          mkdir -p "${dest_root}/$(dirname "$rel")"
          cp "$rel" "${dest_root}/${rel}"
        done < <(find "$item" -type f ! -path '*/__pycache__/*' ! -name '*.pyc' ! -name '*.pyo')
      fi
    done
  )
}

if [[ "$AGENT" == "all" ]]; then
  WANTED=(claude codex agy agents)
else
  IFS=',' read -r -a RAW_WANTED <<< "$AGENT"
  WANTED=()
  for entry in "${RAW_WANTED[@]}"; do
    trimmed="$(echo "$entry" | tr '[:upper:]' '[:lower:]' | xargs)"
    if [[ -n "$trimmed" ]]; then
      WANTED+=("$trimmed")
    fi
  done
fi

if [[ ${#WANTED[@]} -eq 0 ]]; then
  echo "ERROR: --agent cannot be empty. Use: claude, codex, agy, agents or all" >&2
  exit 2
fi

for w in "${WANTED[@]}"; do
  if ! target_dir_for "$w" >/dev/null; then
    echo "ERROR: unknown agent '$w'. Use: claude, codex, agy, agents or all" >&2
    exit 2
  fi
done

EXPECTED="$(build_manifest "$SOURCE_DIR")"
FILE_COUNT="$(printf '%s\n' "$EXPECTED" | wc -l | xargs)"

for w in "${WANTED[@]}"; do
  base_dir="$(target_dir_for "$w")"
  dest="${base_dir}/${SKILL_NAME}"

  if [[ -e "$dest" && "$(cd "$dest" 2>/dev/null && pwd || true)" == "$SOURCE_DIR" ]]; then
    echo "[$w] running from the installed copy; skipped"
    continue
  fi

  if [[ -L "$dest" ]]; then
    echo "ERROR: [$w] $dest is a symlink; remove it yourself first" >&2
    exit 1
  fi
  if [[ -d "${dest}/.git" ]]; then
    echo "ERROR: [$w] $dest is a git clone; use git pull there" >&2
    exit 1
  fi

  exists=0
  if [[ -e "$dest" ]]; then
    exists=1
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ "$exists" -eq 1 ]]; then
      echo "[$w] would replace (with backup) $dest"
    else
      echo "[$w] would create $dest"
    fi
    continue
  fi

  mkdir -p "$base_dir"
  if [[ "$exists" -eq 1 ]]; then
    ts="$(date '+%Y%m%d-%H%M%S')"
    backup="${HOME_PATH}/.agents/skill-backups/${SKILL_NAME}-${w}-${ts}"
    mkdir -p "$(dirname "$backup")"
    mv "$dest" "$backup"
    echo "[$w] backup: $backup"
  fi

  mkdir -p "$dest"
  copy_filtered "$SOURCE_DIR" "$dest"
  chmod +x "${dest}/scripts/install.sh" "${dest}/scripts/pr_preflight.py" "${dest}/scripts/pr_checks.py" 2>/dev/null || true

  ACTUAL="$(build_manifest "$dest")"
  if [[ "$EXPECTED" != "$ACTUAL" ]]; then
    echo "ERROR: [$w] verification failed: $dest" >&2
    exit 1
  fi
  echo "[$w] installed and verified (${FILE_COUNT} files): $dest"
done
