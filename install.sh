#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT_DIR="${PI_AGENT_DIR:-$HOME/.pi/agent}"
EXT_DIR="$AGENT_DIR/extensions"
SKILL_DIR="$AGENT_DIR/skills/herdr-video-factory"

mkdir -p "$EXT_DIR" "$SKILL_DIR"

cp "$REPO_DIR/extensions/herdr-video-factory.ts" "$EXT_DIR/herdr-video-factory.ts"
cp "$REPO_DIR/extensions/preflight-guard.ts" "$EXT_DIR/preflight-guard.ts"

rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
  "$REPO_DIR/skills/herdr-video-factory/" "$SKILL_DIR/"

chmod +x "$SKILL_DIR/scripts/board.py" "$SKILL_DIR/scripts/test_board.py"

echo "Installed herdr-video-factory into $AGENT_DIR"
echo "  - $EXT_DIR/herdr-video-factory.ts"
echo "  - $EXT_DIR/preflight-guard.ts"
echo "  - $SKILL_DIR/"
echo ""
echo "Next: run /reload in Pi (or restart Pi)."
