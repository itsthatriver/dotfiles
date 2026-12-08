#!/usr/bin/env bash
# verify-resolutions.sh <worktree> <merge-commit> <file>...: after a merge of main into a PR, check that the
# PR's own change to each file is the same before and after, so a conflict resolution dropped or duplicated nothing.
# Compares the +/- lines of (old merge-base..pre-merge head) with (main-at-merge..merge commit), whitespace-normalised.
# Any line printed with < or > is a difference to explain (an intentional renumber is one; a missing line is not).
set -euo pipefail

wt=${1:?usage: verify-resolutions.sh <worktree> <merge-commit> <file>...}; merge=${2:?}; shift 2
cd "$wt"
p1=$(git rev-parse "$merge^1"); p2=$(git rev-parse "$merge^2"); base=$(git merge-base "$p1" "$p2")
norm() { grep -E '^[+-]' | grep -vE '^(\+\+\+|---)' | sed -E 's/[[:space:]]+/ /g; s/ \| */|/g' | sort; }
for f in "$@"; do
  old=$(git diff "$base" "$p1" -- "$f" | norm || true)
  new=$(git diff "$p2" "$merge" -- "$f" | norm || true)
  echo "== $f: PR-own lines before=$(printf '%s\n' "$old" | grep -c . || true) after=$(printf '%s\n' "$new" | grep -c . || true)"
  diff <(printf '%s\n' "$old") <(printf '%s\n' "$new") | grep -E '^[<>]' | cut -c1-130 || true
done
