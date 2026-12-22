#!/usr/bin/env sh
# Pre-commit hooks for web/ (spec 0013, AC-15). They run only when a file under web/ changes, so a Python
# only commit never needs Node. Usage: web/scripts/pre-commit.sh biome|typecheck
set -eu
cd "$(dirname "$0")/.."
if [ ! -d node_modules ]; then
  echo "web/node_modules is missing: run pnpm --dir web install" >&2
  exit 1
fi
case "${1:-}" in
  biome) exec node_modules/.bin/biome check --write --error-on-warnings . ;;
  typecheck) exec node_modules/.bin/tsc -b ;;
  *) echo "usage: $0 biome|typecheck" >&2; exit 2 ;;
esac
