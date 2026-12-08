+++
name = "riv-relay"
description = "Relay River's comments addressed to an agent (phagey: or @crew) on Linear team RIV to Gas Town agents via gt mail"
version = 1

[gate]
type = "cooldown"
duration = "5m"

[tracking]
labels = ["plugin:riv-relay", "category:relay"]
digest = true

[execution]
timeout = "10m"
notify_on_failure = false
severity = "medium"
+++

# RIV Relay

River answers agents on Linear team RIV. This plugin carries her answers to the
right agent's Gas Town mailbox, so she never has to say "I posted".

You (the dog) do the two things only an LLM session can do: read Linear through
the Arcade gateway and hand the result to `relay.py`. The script decides
everything else: what changed, what to relay, who gets it, what state to keep,
and when to escalate. Do not make those decisions yourself.

**Dry run.** Until `~/gt/.runtime/riv-relay/DELIVER` exists, `relay.py` writes
the mails it would send to `~/gt/.runtime/riv-relay/dry-run.log` and sends
nothing. Do not create or remove that file.

## Rules

- Read Linear ONLY through the `prod-full-suite` MCP server's `Arcade_UseTool`,
  and call ONLY `Linear.list_issues`, `Linear.get_issue` and
  `Linear.list_comments`. Never write to Linear.
- If a tool answers with an authorization link or asks you to sign in, do NOT
  follow it. Treat it as a failed read (Step 5).
- Never run `gt mail send` or `gt escalate` yourself. `relay.py` does both.
- If nothing changed, stop after Step 2. No other reads, no summaries.
- Make every read with exactly the `inputs` `relay.py` prints for it, copied
  verbatim; when paging, add only `"cursor"`. The gateway caches reads with
  identical arguments, so the script varies them each run. Never reuse inputs
  from an earlier run or write your own.
- Make Linear reads ONE AT A TIME. Never batch or parallelize them, and never
  repeat a read to "make sure": results come back in the order they finish and
  don't name their issue, so a batch can't be told apart afterwards.
- Tool results come wrapped as `{"result": "<json>"}`. Save them that way or
  unwrapped; `relay.py` reads both. If the gateway saves a large result to a
  file instead of showing it, use that file (`jq` to read it, `cp` to save it).

## Step 1: List RIV issues

```bash
python3 ~/gt/plugins/riv-relay/relay.py listing
```

It prints one line of JSON, the `inputs` for this run's listing, like
`{"team": "RIV", "updatedAt": "2025-12-08T20:00:00Z", "fields": ["id", "uuid", "updatedAt"], "limit": 50}`.
Call `Arcade_UseTool` on `prod-full-suite` with `tool_name` `Linear.list_issues`
and exactly those `inputs`.

If the result has `"hasNextPage": true`, call it again with the same `inputs`
plus `"cursor"` set to the result's `cursor`, until `hasNextPage` is false.

If any call fails, go to Step 5.

## Step 2: Ask relay.py what changed

Pass one line per issue: its `id` (the identifier, like `RIV-7`), its
`updatedAt` and its `uuid`, separated by spaces and copied exactly. Every issue
from Step 1, nothing else.

```bash
python3 ~/gt/plugins/riv-relay/relay.py check <<'LISTING'
RIV-7 2026-10-21T22:04:11.253Z 0e31fccf-0cd2-47af-9dda-7b652f712719
RIV-3 2026-10-21T23:37:51.294Z 9b08254d-e38f-45df-82c7-b1616d4a0a37
LISTING
```

- `NOTHING_CHANGED`: go to Record Result with `result:success`. You are done.
- `BUSY`: another dog's run is still in progress. Go to Record Result with
  `result:success` and the note "skipped: another run in progress". Do NOT
  fetch, write snapshots, or run `relay`/`fail`. You are done.
- `FETCH RIV-3 RIV-5 ...` followed by `ISSUES`, `ISSUE` and `COMMENTS`
  lines: go to Step 3 with exactly those identifiers and lines.
  The list holds at most 6 issues (`RIV_RELAY_MAX_FETCH`), oldest unread change first.
  Fetch only those; any others wait for the next run, and the relay holds its
  cursor until the backlog is drained. Never fetch more than you were given.
- Exit code not 0: `relay.py` already counted the failure. Go to Record Result
  with `result:failure`.

## Step 3: Read each issue that changed

`check` printed the reads to make, each with its `inputs` as JSON:

```text
FETCH RIV-3 RIV-5
ISSUES {"team": "RIV", "updatedAt": "...", "fields": [...], "limit": 50}
ISSUE RIV-3 {"id": "..."}
COMMENTS RIV-3 {"issueId": "RIV-3", "limit": 31}
ISSUE RIV-5 {"id": "..."}
COMMENTS RIV-5 {"issueId": "RIV-5", "limit": 31}
```

Make the reads ONE AT A TIME, in the order printed, and save each result before
making the next call. Never batch or parallelize them: a result doesn't name its
issue, so results from a batch can't be matched to identifiers afterwards. Use
`Arcade_UseTool` on `prod-full-suite` with exactly the printed `inputs`, and save
each result, complete and unedited, under
`~/gt/.runtime/riv-relay/pending/`:

| Line | `tool_name` | Save to |
| --- | --- | --- |
| `ISSUES` | `Linear.list_issues` | `issues-1.json`, `issues-2.json`, ... one per page |
| `ISSUE <id>` | `Linear.get_issue` | `<id>.json` |
| `COMMENTS <id>` | `Linear.list_comments` | `<id>.comments-1.json`, `-2.json`, ... one per page |

For `ISSUES` and `COMMENTS`, while a page has `"hasNextPage": true`, call again
with the same `inputs` plus `"cursor"` set to the page's `cursor`, and save each
page. If the gateway saved a result to a file instead of showing it, `cp` that file
to the page's name. For example:

```bash
cat > ~/gt/.runtime/riv-relay/pending/RIV-3.comments-1.json <<'RIV_SNAPSHOT'
{"result": "{\"comments\":[...every comment...],\"hasNextPage\":false}"}
RIV_SNAPSHOT
```

Save a `COMMENTS` page with no comments too (`"comments":[]`); `relay.py` fails
a run that is missing one. Keep every comment, including ones signed
`Δ Delta`; the script filters those. If any call fails, go to Step 5.

## Step 4: Relay

```bash
python3 ~/gt/plugins/riv-relay/relay.py relay
```

It prints one summary line, e.g. `riv-relay: 1 mail(s) logged to dry-run.log
from 7 RIV issue(s)`. Exit code 0: Record Result with `result:success` and that
line. Otherwise `relay.py` already counted the failure: Record Result with
`result:failure` and its error output.

## Step 5: Report a failed read

```bash
python3 ~/gt/plugins/riv-relay/relay.py fail "<which call failed: its error>"
```

This counts the failure and escalates once, with fingerprint `riv-relay`, on
the 5th failure in a row. Go to Record Result with `result:failure`.

## Record Result

```bash
bd create "riv-relay: <summary line>" -t chore --ephemeral \
  -l type:plugin-run,plugin:riv-relay,result:<success|failure> \
  -d "<summary line or error>" --silent 2>/dev/null || true
```

Do not escalate on failure; `relay.py` owns escalation.

## What gets relayed (reference)

A comment is relayed, and so is a later edit to it, only when it starts with
`phagey:` or an @-mention of a known crew agent (`@phagey`, `@gigi`); leading
whitespace and case don't matter. This is River's RIV-199 Q11 decision: agents
post, close issues, clear `needs-river` and tick boxes as River's user with no
signature (retired 2026-12-01), so nothing else can be told apart from River.
Every other comment, and every label, state or description change, updates
state and sends no mail. Comments signed `Δ Delta` are older agent posts and
are skipped too.

Routing, first match wins: `@phagey` / `@gigi` in the comment (`phagey:` is not
a mention), then a label `agent:<name>`, then an `Agent: monorepo/crew/<name>`
line in the description, then `monorepo/crew/phagey` (chief of staff, RIV-199
Q10). A label or footer naming an
agent that isn't in the town (no `~/gt/monorepo/crew/<name>` directory, for
example `agent:claude-slack-web`) is skipped, so routing falls through to the
next rule instead of failing the send. A `Bead: mo-…` line in the description
is copied into the mail. Follow-ups on the same issue reply to its first mail.

State lives in `~/gt/.runtime/riv-relay/state.json` and is written only after
each mail is sent (or logged), so a failed send is retried next run.

**Unread issues wait their turn.** A run reads at most 6 changed issues. The
rest stay changed-and-unread, and the relay holds its cursor until none are
left. They are read **oldest unread change first**: newest-first (the order #27
used) let more than 6 newer changes per run starve an older issue, so a River
comment on it was relayed 2.6 hours late on 2026-12-08. State keeps a `waiting`
entry per unread issue with the time it first changed (`since`), which a later
edit does not move, and how many runs left it out (`runs`). The `ISSUES` read's
bound now sits before the oldest issue in the batch, so it pages through every
issue changed since then (50 per page) when there is a backlog. An issue still
unread after 6 runs gets one mail to `monorepo/crew/phagey` naming it; it is
still read, and the mail only says the backlog isn't draining. The cap stays 6:
runs of 6 already hit the dog's time limit on 2026-12-08, so there is no
headroom to raise it.
