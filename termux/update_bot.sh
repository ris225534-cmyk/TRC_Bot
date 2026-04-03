#!/data/data/com.termux/files/usr/bin/bash
set -e

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR"

OLD_HEAD="$(git rev-parse HEAD)"
git pull --ff-only
NEW_HEAD="$(git rev-parse HEAD)"

if [ "$OLD_HEAD" != "$NEW_HEAD" ]; then
  if git diff --name-only "$OLD_HEAD" "$NEW_HEAD" | grep -q "^requirements.txt$"; then
    echo "requirements.txt changed. Installing dependencies..."
    python -m pip install -r requirements.txt
  fi
fi

echo "TRC Bot update complete."
