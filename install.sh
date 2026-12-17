#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.agents/skills"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      TARGET_DIR="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: bash install.sh [--target <skills_dir>]"
      echo "Default target: ~/.agents/skills"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

mkdir -p "$TARGET_DIR"

SKILLS=(stock-workflow a-stock-analysis a-stock-data serenity-skill)

for name in "${SKILLS[@]}"; do
  src="${SCRIPT_DIR}/skills/${name}"
  dst="${TARGET_DIR}/${name}"
  if [[ -e "$dst" || -L "$dst" ]]; then
    backup="${dst}.bak.$(date +%Y%m%d%H%M%S)"
    echo "Backing up existing ${dst} -> ${backup}"
    mv "$dst" "$backup"
  fi
  cp -R "$src" "$dst"
  echo "Installed: ${dst}"
done

echo ""
echo "✅ Installed stock-workflow (single exposed SKILL.md) + 3 internal backends into: ${TARGET_DIR}"

if command -v hithink-finance >/dev/null 2>&1; then
  echo "✅ hithink-finance CLI detected: $(hithink-finance --version 2>/dev/null || true)"
else
  echo "ℹ️  Next step (recommended): install Tonghuashun official CLI (requires Node 22.13+ or 24+):"
  echo "    npm install -g @hithink-tech/hithink-finance-cli"
  echo "    hithink-finance skills remove --agent universal --format json"
  echo "    hithink-finance auth login --method oauth"
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "ℹ️  Optional: install 'uv' for a-stock-analysis intraday minute volume scripts (brew install uv)."
fi
