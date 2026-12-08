#!/usr/bin/env bash
# pmap.sh: the polecat -> bead -> item map that gigi stays accountable for (River's rule 8).
#   pmap.sh add <polecat> <bead> <item>   record a sling (item: PR number like #6878, or an issue like PLT-3288)
#   pmap.sh done <polecat>                the polecat finished (READY sent, or its bead closed)
#   pmap.sh list                          show active entries
# watch-wake.sh reads the active entries to tell a crashed polecat from a finished one.
set -euo pipefail
map=${GIGI_TOOLS_DIR:-$HOME/.local/share/gigi-tools}/polecat-map.tsv
mkdir -p "$(dirname "$map")"
touch "$map"
case "${1:-list}" in
  add)
    [ $# -eq 4 ] || { echo "usage: pmap.sh add <polecat> <bead> <item>" >&2; exit 2; }
    grep -v "^$2	" "$map" > "$map.tmp" || true
    printf '%s\t%s\t%s\t%s\n' "$2" "$3" "$4" "$(date -u +%Y-%m-%dT%H:%MZ)" >> "$map.tmp"
    mv "$map.tmp" "$map" ;;
  done)
    [ $# -eq 2 ] || { echo "usage: pmap.sh done <polecat>" >&2; exit 2; }
    grep -v "^$2	" "$map" > "$map.tmp" || true
    mv "$map.tmp" "$map" ;;
  list) column -t -s $'\t' "$map" 2>/dev/null || cat "$map" ;;
  *) echo "unknown command: $1" >&2; exit 2 ;;
esac
