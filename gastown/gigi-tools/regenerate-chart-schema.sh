#!/usr/bin/env bash
# regenerate-chart-schema.sh <worktree>: regenerate deploy/charts/arcade/values.schema.json with the repo's own
# script and check it is formatted. Stops (non-zero) if biome or helm are missing or the result is unformatted.
# Environment: GIGI_NODE_MODULES, a root node_modules to symlink in when the worktree has none.
set -euo pipefail

wt=${1:?usage: regenerate-chart-schema.sh <worktree>}
cd "$wt"
for tool in helm bun jq; do
  command -v "$tool" >/dev/null 2>&1 || { echo "ERROR: $tool is required to regenerate the chart schema" >&2; exit 2; }
done
if [ ! -x node_modules/.bin/biome ]; then
  if [ -n "${GIGI_NODE_MODULES:-}" ] && [ -d "$GIGI_NODE_MODULES" ]; then
    ln -sfn "$GIGI_NODE_MODULES" node_modules
  else
    timeout 600 bun install --frozen-lockfile
  fi
fi
[ -x node_modules/.bin/biome ] || { echo "ERROR: biome is missing from node_modules; refusing to write an unformatted schema" >&2; exit 2; }

bash .github/scripts/chart-values-schema.sh
bun --bun biome format deploy/charts/arcade/values.schema.json >/dev/null \
  || { echo "ERROR: values.schema.json is not biome-formatted after regeneration" >&2; exit 3; }
