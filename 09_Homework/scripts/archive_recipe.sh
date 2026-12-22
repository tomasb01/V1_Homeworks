#!/usr/bin/env bash
# "Deletes" a recipe the safe way: moves recipes/<name>.md to recipes/_archive/<name>-<time>.md.
# The only shell command agent 3 may run (settings.json allows it, the hook in .claude/hooks/guard.py blocks the rest).
set -euo pipefail
cd "$(dirname "$0")/.."

name="${1:-}"
if [[ ! "$name" =~ ^[a-z0-9][a-z0-9-]*\.md$ ]]; then
  echo "Použití: scripts/archive_recipe.sh <nazev-receptu>.md   (malá písmena, číslice a pomlčky)" >&2
  exit 2
fi
if [[ ! -f "recipes/$name" ]]; then
  echo "Recept recipes/$name neexistuje. Nic se nepřesunulo." >&2
  exit 1
fi
mkdir -p recipes/_archive
target="recipes/_archive/${name%.md}-$(date +%Y%m%d-%H%M%S).md"
mv "recipes/$name" "$target"
echo "Recept $name byl přesunut do archivu: $target (jde vrátit přesunem zpět)."
