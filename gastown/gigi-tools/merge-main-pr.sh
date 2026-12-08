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

if ! git -c rerere.enabled=false merge --no-edit origin/main >/dev/null 2>&1; then
  echo "$pr CONFLICT: $(git diff --name-only --diff-filter=U | tr '\n' ' ')"
  git merge --abort
  exit 1
fi

if git diff --name-only HEAD~1 HEAD | grep -q '^deploy/charts/arcade/values'; then
  "$here/regenerate-chart-schema.sh" "$wt"
  if ! git diff --quiet -- deploy/charts; then
    git add -A deploy/charts
    git commit -q -m "chore(chart): regenerate and format values.schema.json

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
  fi
fi

markers=$(git diff --name-only origin/main...HEAD | xargs -r grep -nE '^ *(<<<<<<< |=======$|>>>>>>> |\|\|\|\|\|\|\| )' 2>/dev/null || true)
if [ -n "$markers" ]; then
  echo "$pr ERROR: conflict markers left in the merge result, not pushing:" >&2
  echo "$markers" >&2
  exit 3
fi

git push -q origin "HEAD:$branch"
echo "$pr PUSHED $(git rev-parse --short HEAD)"
