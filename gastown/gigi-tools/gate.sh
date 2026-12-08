#!/usr/bin/env bash
# gate.sh <pr> [repo]: the Ready-for-River gate. Prints one line per check and a
# final "GATE: PASS|FAIL". Lines for checks still running contain "pending".
set -u
pr=${1:?usage: gate.sh <pr> [repo]}; repo=${2:-${GIGI_REPO:-ArcadeAI/monorepo}}
owner=${repo%/*}; name=${repo#*/}
j=$(gh pr view "$pr" -R "$repo" --json number,title,state,isDraft,mergeable,autoMergeRequest,body,baseRefName,headRefOid,statusCheckRollup) || { echo "GATE: FAIL (cannot read PR)"; exit 1; }
fail=0
ok()  { echo "  ✓ $*"; }
bad() { echo "  ✗ $*"; fail=1; }
echo "#$pr $(jq -r .title <<<"$j")  [base=$(jq -r .baseRefName <<<"$j")]"
st=$(jq -r .state <<<"$j");      [ "$st" = OPEN ] || bad "state $st"
[ "$(jq -r .isDraft <<<"$j")" = false ] && ok "out of draft" || bad "still draft"
m=$(jq -r .mergeable <<<"$j");   [ "$m" = MERGEABLE ] && ok "mergeable" || bad "mergeable=$m"
[ "$(jq -r '.autoMergeRequest==null' <<<"$j")" = true ] && ok "auto-merge off" || bad "AUTO-MERGE ARMED"
link=$(jq -r .body <<<"$j" | grep -oE '(Closes|Part of)[[:space:]]+[A-Z]+-[0-9]+' | head -1)
[ -n "$link" ] && ok "linked: $link" || bad "no 'Closes/Part of <Linear>' in body"
# Normalise CheckRuns and StatusContexts to name / done / outcome.
checks=$(jq -c '[.statusCheckRollup[] | if .__typename=="StatusContext"
  then {n:.context, t:(.createdAt // ""), done:(.state!="PENDING" and .state!="EXPECTED"), o:(.state|ascii_downcase)}
  else {n:.name, t:(.startedAt // .completedAt // ""), done:(.status=="COMPLETED"), o:((.conclusion // "")|ascii_downcase)} end
  | select(.n|test("vercel";"i")|not)]
  | group_by(.n) | map(max_by(.t))' <<<"$j")  # GitHub keeps superseded runs; judge only the latest per check
pend=$(jq -r '[.[]|select(.done|not)|.n]|unique|join(", ")' <<<"$checks")
fails=$(jq -r '[.[]|select(.done and (.o|IN("failure","cancelled","timed_out","action_required","startup_failure","error")))|.n]|unique|join(", ")' <<<"$checks")
total=$(jq 'length' <<<"$checks")
if [ -n "$fails" ]; then bad "CI not green: fail: $fails${pend:+; pending: $pend}"
elif [ -n "$pend" ]; then bad "CI not green: pending: $pend"
else ok "CI green, Vercel excluded ($total checks)"; fi
sha=$(jq -r .headRefOid <<<"$j")
if ar=$(gh api "repos/$repo/actions/runs?head_sha=$sha&per_page=100" --jq '[.workflow_runs[]|select(.conclusion=="action_required")]|length' 2>&1); then
  [ "$ar" = 0 ] && ok "no workflows awaiting approval" || bad "$ar workflow run(s) awaiting approval"
else
  bad "cannot read workflow runs: $ar"
fi
named() { # named <label> <regex>: the latest check whose name matches
  local r; r=$(jq -r --arg re "$2" '[.[]|select(.n|test($re))]|last // empty|"\(.done) \(.o)"' <<<"$checks")
  if [ -z "$r" ]; then bad "$1: missing"; return; fi
  case "$r" in
    false*) bad "$1: pending";;
    "true success"|"true neutral") ok "$1: pass";;
    "true skipped") bad "$1: skipping";;
    *) bad "$1: ${r#true }";;
  esac; }
named "agent" '^agent$'
named "Merge ready" '^Merge ready$'
named "Cursor Bugbot" 'Cursor Bugbot'
named "Cursor Security Agent" 'Cursor Security Agent'
# Every review thread, 100 at a time. A failed query is a failure, never "0 unresolved".
unresolved=0; cursor=""; threads_ok=1
while :; do
  if ! page=$(gh api graphql -f query='query($o:String!,$n:String!,$p:Int!,$c:String){repository(owner:$o,name:$n){pullRequest(number:$p){reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor} nodes{isResolved}}}}}' \
      -f o="$owner" -f n="$name" -F p="$pr" ${cursor:+-f c="$cursor"} 2>&1); then
    bad "cannot read review threads: $page"; threads_ok=0; break
  fi
  n=$(jq -r '[.data.repository.pullRequest.reviewThreads.nodes[]|select(.isResolved==false)]|length' <<<"$page") \
    || { bad "cannot parse review threads"; threads_ok=0; break; }
  unresolved=$((unresolved + n))
  [ "$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.hasNextPage' <<<"$page")" = true ] || break
  cursor=$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.endCursor' <<<"$page")
done
if [ "$threads_ok" = 1 ]; then
  [ "$unresolved" = 0 ] && ok "0 unresolved threads" || bad "$unresolved unresolved threads"
fi
if [ "$fail" = 0 ]; then echo "GATE: PASS"; exit 0; else echo "GATE: FAIL"; exit 1; fi
