#!/usr/bin/env bash
# merge-main-pr.sh <pr>: merge origin/main into a PR's head in a scratch worktree, check the result, push (no force).
#
# Fails loudly: any missing tool, failed command, leftover conflict marker or unformatted chart schema stops the
# script before anything is pushed. Prints one of:
#   <pr> UP-TO-DATE | <pr> CONFLICT: <files> (merge aborted, nothing pushed) | <pr> PUSHED <sha>
# On CONFLICT, resolve by hand in $GIGI_SCRATCH/wt<pr> (re-run `git -c rerere.enabled=false merge origin/main`),
# then `verify-resolutions.sh`, then `git push`.
#
# Environment (all optional):
#   GIGI_REPO_DIR    clone to fetch from        (default: ~/gt/monorepo/crew/gigi)
#   GIGI_SCRATCH     where worktrees are made   (default: ${TMPDIR:-/tmp}/gigi-merge-main)
#   GIGI_REPO        GitHub repo                (default: ArcadeAI/monorepo)
#   GIGI_NODE_MODULES  a root node_modules to symlink into the worktree instead of installing one
set -euo pipefail

pr=${1:?usage: merge-main-pr.sh <pr>}
repo=${GIGI_REPO:-ArcadeAI/monorepo}
root=${GIGI_REPO_DIR:-$HOME/gt/monorepo/crew/gigi}
scratch=${GIGI_SCRATCH:-${TMPDIR:-/tmp}/gigi-merge-main}
here=$(cd "$(dirname "$0")" && pwd)

need() { command -v "$1" >/dev/null 2>&1 || { echo "$pr ERROR: $1 is required and not on PATH" >&2; exit 2; }; }
need gh; need git; need python3

mkdir -p "$scratch"
branch=$(gh pr view "$pr" -R "$repo" --json headRefName --jq .headRefName)
cd "$root"
git fetch -q origin main "+$branch:refs/remotes/mm/$branch"
wt=$scratch/wt$pr
[ -d "$wt" ] && git worktree remove --force "$wt"
git worktree add -q -B "pr$pr" "$wt" "mm/$branch"
cd "$wt"

if git merge-base --is-ancestor origin/main HEAD; then echo "$pr UP-TO-DATE"; exit 0; fi

# --no-ff: a PR head that is already an ancestor of main must still produce a merge commit, so HEAD~1 below
# always means "the PR side".
if ! merge_out=$(git -c rerere.enabled=false merge --no-ff --no-edit origin/main 2>&1); then
  conflicted=$(git diff --name-only --diff-filter=U | tr '\n' ' ')
  if [ -n "$conflicted" ]; then
    echo "$pr CONFLICT: $conflicted"
    git merge --abort
    exit 1
  fi
  echo "$pr ERROR: git merge failed without a conflict:" >&2
  echo "$merge_out" >&2
  git merge --abort 2>/dev/null || true
  exit 4
fi

if git diff --name-only HEAD~1 HEAD | grep -q '^deploy/charts/arcade/values'; then
  "$here/regenerate-chart-schema.sh" "$wt"
  if ! git diff --quiet -- deploy/charts/arcade/values.schema.json; then
    git add deploy/charts/arcade/values.schema.json
    git commit -q -m "chore(chart): regenerate and format values.schema.json

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
  fi
fi

# One grep per changed file, files read NUL-separated so a name with a space stays one file. Deleted files are
# skipped (nothing to read). grep exits 0 on a match, 1 on none; anything else is an error and stops the script.
find_markers() {
  local f rc
  while IFS= read -r -d '' f; do
    rc=0
    grep -nHE '^ *(<<<<<<< |=======$|>>>>>>> |\|\|\|\|\|\|\| )' -- "$f" || rc=$?
    [ "$rc" -le 1 ] || { echo "$pr ERROR: cannot read $f (grep exit $rc)" >&2; exit 5; }
  done < <(git diff -z --name-only --diff-filter=d origin/main...HEAD)
}
markers=$(find_markers)
if [ -n "$markers" ]; then
  echo "$pr ERROR: conflict markers left in the merge result, not pushing:" >&2
  echo "$markers" >&2
  exit 3
fi

git push -q origin "HEAD:$branch"
echo "$pr PUSHED $(git rev-parse --short HEAD)"
