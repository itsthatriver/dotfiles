#!/usr/bin/env bash
# verify-resolutions.sh <worktree> <merge-commit> <file>...: after a merge of main into a PR, check that the
# PR's own change to each file is the same before and after, so a conflict resolution dropped or duplicated nothing.
#
# Compares the +/- lines of (old merge-base..pre-merge head) with (main-at-merge..merge commit), whitespace-normalised.
# Exit 0: identical for every file. Exit 1: at least one difference was printed (< only before, > only after);
# an intentional change such as a renumbered entry is then a decision to state, not something to ignore.
# Exit 2: a file is not in the merge commit or in either parent (a typo), or the commit is not a merge.
set -euo pipefail

wt=${1:?usage: verify-resolutions.sh <worktree> <merge-commit> <file>...}; merge=${2:?}; shift 2
[ $# -gt 0 ] || { echo "usage: verify-resolutions.sh <worktree> <merge-commit> <file>..." >&2; exit 2; }
cd "$wt"
p1=$(git rev-parse --verify -q "$merge^1") && p2=$(git rev-parse --verify -q "$merge^2") \
  || { echo "ERROR: $merge is not a merge commit" >&2; exit 2; }
base=$(git merge-base "$p1" "$p2")
norm() { { grep -E '^[+-]' || true; } | { grep -vE '^(\+\+\+|---)' || true; } | sed -E 's/[[:space:]]+/ /g; s/ \| */|/g' | sort; }
status=0
for f in "$@"; do
  if ! git cat-file -e "$merge:$f" 2>/dev/null && ! git cat-file -e "$p1:$f" 2>/dev/null && ! git cat-file -e "$p2:$f" 2>/dev/null; then
    echo "ERROR: $f is not in $merge or either parent" >&2; exit 2
  fi
  old=$(git diff "$base" "$p1" -- "$f" | norm)
  new=$(git diff "$p2" "$merge" -- "$f" | norm)
  echo "== $f: PR-own lines before=$(printf '%s\n' "$old" | grep -c . || true) after=$(printf '%s\n' "$new" | grep -c . || true)"
  # diff exits 1 on a difference; under pipefail that would end the script before it printed anything.
  differences=$({ diff <(printf '%s\n' "$old") <(printf '%s\n' "$new") || true; } | { grep -E '^[<>]' || true; } | cut -c1-130)
  if [ -n "$differences" ]; then echo "$differences"; status=1; fi
done
exit $status
