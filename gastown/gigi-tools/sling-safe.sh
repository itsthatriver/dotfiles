#!/usr/bin/env bash
# sling-safe.sh <bead> [extra gt sling flags]: refresh the heartbeat timestamp of every
# live mo-* polecat (state preserved) so gt sling's ReconcilePool doesn't kill one that
# is mid-build (stale after 3 min), then sling with --merge=local --no-boot.
set -u
bead=$1; shift
now=$(date -u +%Y-%m-%dT%H:%M:%S.000000Z)
for s in $(tmux ls -F '#S' 2>/dev/null | grep '^mo-' | grep -vE '^mo-(crew|witness)'); do
  pid=$(tmux display-message -pt "$s" '#{pane_pid}' 2>/dev/null)
  hb=${GIGI_TOWN_DIR:-$HOME/gt}/.runtime/heartbeats/$s.json
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && [ -f "$hb" ]; then
    jq --arg t "$now" '.timestamp=$t' "$hb" > "$hb.tmp" && mv "$hb.tmp" "$hb"
  fi
done
cd "${GIGI_TOWN_DIR:-$HOME/gt}" && gt sling "$bead" "${GIGI_RIG:-monorepo}" --merge=local --no-boot "$@"
