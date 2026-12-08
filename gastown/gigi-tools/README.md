# gigi-tools

Helpers the monorepo crew lead (gigi) uses to move many PRs through the gate. They live here so they are
reviewed and versioned instead of existing only in one rig.

| Script | What it does |
| ------ | ------------ |
| `merge-main-pr.sh <pr>` | Merge `origin/main` into a PR head in a scratch worktree, check the result, push without force. Stops before pushing on a missing tool, a conflict, a leftover marker or an unformatted chart schema. |
| `regenerate-chart-schema.sh <worktree>` | Regenerate `deploy/charts/arcade/values.schema.json` with the repo's script and require it to be biome-formatted. Never writes an unformatted schema silently. |
| `verify-resolutions.sh <worktree> <merge> <file>...` | After a merge, compare the PR's own change to each file before and after, so a resolution that dropped or duplicated a line shows up. |
| `resolve-both-sides.py <file>` | Resolve conflicts where both sides add separate entries (breach catalog): main first, then the PR. Handles diff3 blocks. |
| `resolve-readme-union.py <file>` | Resolve a chart README values-table conflict by keeping every row from both sides. Handles diff3 blocks. |
| `gate.sh <pr>` | The READY gate: one line per check and a final `GATE: PASS` or `GATE: FAIL`. |
| `pmap.sh add|done|list` | The polecat to bead to item map that a watcher reads. |
| `sling-safe.sh <bead>` | Refresh live polecats' heartbeats so `gt sling` does not reap one mid-build, then sling. |

## Rules these encode

- Merge with `rerere` off. `rerere` replays an earlier bad resolution into every later merge of the same hunk.
- A scripted resolution can leave a conflict marker or a duplicated block that a marker grep misses. Run
  `verify-resolutions.sh` on every file a resolver touched.
- The chart schema script ends by running the repo's biome. Without a root `node_modules` it fails, and a
  swallowed failure pushes an unformatted schema that fails `Check Biome` and `values-schema`.
- Refresh a PR right before its enqueue. Main moves constantly and each push re-runs the PR's checks.

## Exit codes

`merge-main-pr.sh`: 0 pushed or up to date, 1 conflict (merge aborted), 2 missing tool, 3 conflict marker left,
4 merge failed without a conflict, 5 unreadable file. `gate.sh`: 0 only on `GATE: PASS`, 1 on `GATE: FAIL` or when a
check could not be read. `verify-resolutions.sh`: 0 identical, 1 a difference printed, 2 bad file or commit.
Both resolvers exit non-zero and write nothing when they would lose or duplicate a line.

## Tests

`bash tests/run.sh` runs fixtures for the resolvers, `verify-resolutions.sh`, `merge-main-pr.sh` (a local origin
and a stubbed `gh`, including a conflict marker in a file name with a space) and `gate.sh` (failed API calls).

## Environment

`GIGI_REPO_DIR` (clone to fetch from), `GIGI_SCRATCH` (worktree directory), `GIGI_REPO` (GitHub repo),
`GIGI_NODE_MODULES` (a root `node_modules` to symlink instead of installing one), `GIGI_TOOLS_DIR` (where
`pmap.sh` keeps its map), `GIGI_TOWN_DIR` and `GIGI_RIG` (the Gas Town root and rig `sling-safe.sh` uses).
