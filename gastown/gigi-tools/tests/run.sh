#!/usr/bin/env bash
# Fixtures for the resolvers, verify-resolutions.sh and merge-main-pr.sh. Run: bash tests/run.sh
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
fails=0
expect() { # expect <name> <want-exit> <cmd...>
  local name=$1 want=$2; shift 2
  "$@" >"$tmp/out" 2>&1; local got=$?
  if [ "$got" = "$want" ]; then echo "ok   $name"; else echo "FAIL $name: exit $got, want $want"; sed 's/^/     /' "$tmp/out" | head -8; fails=$((fails+1)); fi
}
conflict() { printf '%s\n' "$@" > "$tmp/c.md"; }

# --- resolve-both-sides.py
conflict 'intro' '<<<<<<< HEAD' '- **A1. PR entry**: text' '||||||| base' '=======' '- **A1. Main entry**: text' '>>>>>>> origin/main' 'outro'
expect "both-sides keeps both entries" 0 python3 "$here/resolve-both-sides.py" "$tmp/c.md"
grep -q '^||||||| ' "$tmp/c.md" && { echo "FAIL both-sides left a diff3 marker"; fails=$((fails+1)); }
[ "$(grep -n 'Main entry' "$tmp/c.md" | cut -d: -f1)" -lt "$(grep -n 'PR entry' "$tmp/c.md" | cut -d: -f1)" ] || { echo "FAIL both-sides: main entry not first"; fails=$((fails+1)); }
conflict '<<<<<<< HEAD' '- id: shared block' '=======' '- id: shared block' '>>>>>>> origin/main'
expect "both-sides refuses an identical entry on both sides" 1 python3 "$here/resolve-both-sides.py" "$tmp/c.md"
grep -q '<<<<<<<' "$tmp/c.md" || { echo "FAIL both-sides rewrote the file it refused"; fails=$((fails+1)); }
conflict '<<<<<<< HEAD' '=======' '- id: only main' '>>>>>>> origin/main'
expect "both-sides refuses an empty side" 1 python3 "$here/resolve-both-sides.py" "$tmp/c.md"

# --- resolve-readme-union.py
conflict '<<<<<<< HEAD' '| `a`  | No | pr a |' '| `b`  | No | PR version |' '=======' '| `a`  | No | pr a |' '| `b`  | No | MAIN version, new text |' '| `c`  | No | new on main |' '>>>>>>> origin/main'
expect "readme-union refuses when both sides changed a row" 1 python3 "$here/resolve-readme-union.py" "$tmp/c.md"
grep -q '<<<<<<<' "$tmp/c.md" || { echo "FAIL readme-union rewrote the file it refused"; fails=$((fails+1)); }
conflict '<<<<<<< HEAD' '| `a`  | No | pr a |' '| `p`  | No | only in the PR |' '=======' '| `a`  | No | pr a |' '| `c`  | No | new on main |' '>>>>>>> origin/main'
expect "readme-union keeps the rows of both sides" 0 python3 "$here/resolve-readme-union.py" "$tmp/c.md"
for k in '`a`' '`p`' '`c`'; do grep -q "| $k" "$tmp/c.md" || { echo "FAIL readme-union lost row $k"; fails=$((fails+1)); }; done
conflict '<<<<<<< HEAD' '| `a`  | No | pr a |' '=======' '| `a`  | No | pr a |' '' '> **Note:** a callout main added inside the hunk' '>>>>>>> origin/main'
expect "readme-union refuses a non-table line on main's side" 1 python3 "$here/resolve-readme-union.py" "$tmp/c.md"
grep -q '<<<<<<<' "$tmp/c.md" || { echo "FAIL readme-union rewrote the file it refused (note)"; fails=$((fails+1)); }
conflict '<<<<<<< HEAD' 'prose the PR changed' '=======' 'prose main changed' '>>>>>>> origin/main'
expect "readme-union refuses a hunk with no table rows" 1 python3 "$here/resolve-readme-union.py" "$tmp/c.md"

# --- a throwaway repo with a real merge, for verify-resolutions.sh and merge-main-pr.sh
git init -q --bare "$tmp/origin.git"; git clone -q "$tmp/origin.git" "$tmp/work" 2>/dev/null
cd "$tmp/work"; git config user.email t@t; git config user.name t; git checkout -q -b main
printf 'one\n' > f.txt; git add f.txt; git commit -q -m base; git push -q origin main
git checkout -q -b pr; printf 'one\npr line\n' > f.txt; git commit -qam pr
git checkout -q main; printf 'one\nmain line\n' > g.txt; git add g.txt; git commit -q -m main; git push -q origin main
git checkout -q pr; git merge -q --no-ff --no-edit main >/dev/null; m=$(git rev-parse HEAD)
expect "verify-resolutions: an intact merge exits 0" 0 "$here/verify-resolutions.sh" "$tmp/work" "$m" f.txt
git checkout -q -b bad "$m^1"; git merge -q --no-commit --no-ff main >/dev/null; printf 'one\n' > f.txt; git commit -qam "bad merge dropping the PR line"; bad=$(git rev-parse HEAD)
expect "verify-resolutions: a dropped line exits 1" 1 "$here/verify-resolutions.sh" "$tmp/work" "$bad" f.txt
printf 'g only\n' > "$tmp/g-dropped" ; git checkout -q -b bad2 "$m^1"; git merge -q --no-commit --no-ff main >/dev/null; printf 'one\n' > f.txt; printf 'main line\nextra\n' > g.txt; git add g.txt; git commit -qam "bad merge dropping the PR line and adding to g"; bad2=$(git rev-parse HEAD)
"$here/verify-resolutions.sh" "$tmp/work" "$bad2" f.txt g.txt >"$tmp/vout" 2>&1; vrc=$?
if [ "$vrc" = 1 ] && grep -q '^< +pr line' "$tmp/vout" && grep -q '^== g.txt' "$tmp/vout"; then echo "ok   verify-resolutions: prints the lost line and still reports the next file"
else echo "FAIL verify-resolutions output (exit $vrc)"; sed 's/^/     /' "$tmp/vout" | head -8; fails=$((fails+1)); fi
expect "verify-resolutions: a typo'd file exits 2" 2 "$here/verify-resolutions.sh" "$tmp/work" "$m" no-such-file.txt
expect "verify-resolutions: a non-merge commit exits 2" 2 "$here/verify-resolutions.sh" "$tmp/work" "$m^1" f.txt

# --- merge-main-pr.sh with a stubbed gh and a local origin
mkdir -p "$tmp/bin"; cat > "$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
case "$*" in *headRefName*) echo "${STUB_BRANCH:?}";; *) echo "unexpected gh $*" >&2; exit 9;; esac
STUB
chmod +x "$tmp/bin/gh"
run_merge() { PATH="$tmp/bin:$PATH" STUB_BRANCH=$1 GIGI_REPO_DIR="$tmp/work" GIGI_SCRATCH="$tmp/scratch" "$here/merge-main-pr.sh" "$2"; }
git -C "$tmp/work" checkout -q main
git -C "$tmp/work" checkout -q -b clean-pr; printf 'x\n' > clean.txt; git -C "$tmp/work" add clean.txt; git -C "$tmp/work" commit -q -m clean; git -C "$tmp/work" push -q origin clean-pr
git -C "$tmp/work" checkout -q main; printf 'two\n' > h.txt; git -C "$tmp/work" add h.txt; git -C "$tmp/work" commit -q -m 'main moves'; git -C "$tmp/work" push -q origin main
expect "merge-main-pr: a clean merge pushes" 0 run_merge clean-pr 1
git -C "$tmp/work" checkout -q main
git -C "$tmp/work" checkout -q -b marker-pr; printf '<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> main\n' > 'my file.md'; git -C "$tmp/work" add 'my file.md'; git -C "$tmp/work" commit -q -m marker; git -C "$tmp/work" push -q origin marker-pr
git -C "$tmp/work" checkout -q main; printf 'three\n' > i.txt; git -C "$tmp/work" add i.txt; git -C "$tmp/work" commit -q -m 'main moves again'; git -C "$tmp/work" push -q origin main
before=$(git -C "$tmp/origin.git" rev-parse marker-pr)
expect "merge-main-pr: a marker in a file with a space is caught" 3 run_merge marker-pr 2
[ "$before" = "$(git -C "$tmp/origin.git" rev-parse marker-pr)" ] || { echo "FAIL merge-main-pr pushed the branch that has markers"; fails=$((fails+1)); }

# --- gate.sh with a stubbed gh whose API calls fail: it must fail, never report "0 unresolved threads"
cat > "$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  pr) echo '{"number":1,"title":"t","state":"OPEN","isDraft":false,"mergeable":"MERGEABLE","autoMergeRequest":null,"body":"Closes PLT-1","baseRefName":"main","headRefOid":"abc","statusCheckRollup":[]}';;
  *) echo "HTTP 502" >&2; exit 1;;
esac
STUB
gate_out=$(PATH="$tmp/bin:$PATH" "$here/gate.sh" 1 o/r 2>&1); gate_rc=$?
if [ "$gate_rc" = 1 ] && grep -q 'cannot read review threads' <<<"$gate_out" && grep -q 'cannot read workflow runs' <<<"$gate_out" \
   && ! grep -qE 'no workflows awaiting approval|0 unresolved threads|GATE: PASS' <<<"$gate_out"; then echo "ok   gate: failed API calls fail the gate and exit 1"
else echo "FAIL gate failed open (exit $gate_rc)"; echo "$gate_out" | sed 's/^/     /' | head -10; fails=$((fails+1)); fi

[ "$fails" = 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
