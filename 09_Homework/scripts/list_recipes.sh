#!/usr/bin/env bash
# Lists the recipes (file and title). With a word: only the recipes that contain it, e.g. ./scripts/list_recipes.sh vejce
# The way agent 3 looks around: it has no Grep/Glob, and the hook allows no other shell command than this and the archive script.
set -euo pipefail
cd "$(dirname "$0")/.."
word="${1:-}"
for file in recipes/*.md; do
  [[ -f "$file" ]] || continue
  if [[ -z "$word" ]] || grep -qiF -- "$word" "$file"; then
    printf '%s: %s\n' "$file" "$(head -n 1 "$file" | sed 's/^# *//')"
  fi
done
