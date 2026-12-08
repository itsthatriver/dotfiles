+++
name = "phagey-sweep"
description = "Cheap 30-minute check that wakes phagey by gt mail only when River's comments, GitHub mentions, or machine health need judgement"
version = 1

[gate]
type = "cooldown"
duration = "30m"

[tracking]
labels = ["plugin:phagey-sweep", "category:relay"]
digest = true

[execution]
timeout = "10m"
notify_on_failure = false
severity = "medium"
+++

# phagey Sweep

Replaces phagey's hourly Opus sweep. This plugin looks for anything that needs
phagey's judgement and mails phagey once if it finds some. If it finds nothing,
nobody is woken and nothing is spent.

You (the dog) do the one thing only an LLM session can do: read Linear through
the Arcade gateway and hand the raw JSON to `sweep.py`. The script decides
everything else: the cursor, which comments count, GitHub, machine health, what
was already reported, who gets mailed, and when to escalate. Do not make those
decisions yourself, and do not summarize, filter or edit what you read.

**Dry run.** Until `~/gt/.runtime/phagey-sweep/DELIVER` exists, `sweep.py`
writes the mail it would send to `~/gt/.runtime/phagey-sweep/dry-run.log` and
sends nothing. Do not create or remove that file.

**Not RIV.** `riv-relay` already relays River's comments on team RIV. The
script drops RIV issues from every feed; do not add a RIV read.

**Issues only.** Linear has no cross-team "recent comments" read, so the sweep
lists issues updated since the cursor and reads their comments. Comments on
Linear projects and documents are not covered.

Tool results come wrapped as `{"result": "<json>"}`. Pass them to `sweep.py`
that way or unwrapped; it reads both. If the gateway saves a large result to a
file instead of showing it, pass that file: `sweep.py ... < <that file>`.

## Rules

- Read Linear ONLY through the `prod-full-suite` MCP server's `Arcade_UseTool`,
  and call ONLY `Linear.list_issues` and `Linear.list_comments`. Never write
  to Linear.
- If a tool answers with an authorization link or asks you to sign in, do NOT
  follow it. Treat it as a failed read (Step 5).
- Never run `gt mail send` or `gt escalate` yourself. `sweep.py` does the mailing.
- Never run GitHub, disk, refinery or delegate checks yourself. `sweep.py` does.
- Make every read with exactly the `inputs` `sweep.py` prints for it, copied
  verbatim; when paging, add only `"cursor"`. The gateway caches reads with
  identical arguments, so the script varies them each run. Never reuse inputs
  from an earlier run or write your own.
- Make Linear reads ONE AT A TIME. Never batch or parallelize them, and never
  repeat a read to "make sure": results come back in the order they finish and
  name neither the feed nor the issue, so a batch can't be told apart afterwards.

## Step 1: Begin

```bash
python3 ~/gt/plugins/phagey-sweep/sweep.py begin
```

- `BUSY`: another dog's run is still in progress. Go to Record Result with
  `result:success` and the note "skipped: another run in progress". Do NOT
  read, ingest, plan, run or fail. You are done.
- `CURSOR <timestamp>` followed by three `LIST <feed> <inputs>` lines: go to
  Step 2.
- Exit code not 0: `sweep.py` already counted the failure. Go to Record Result
  with `result:failure`.

## Step 2: List the issues updated since the cursor

`begin` printed one line per feed, for example:

```text
CURSOR 2026-12-08T19:25:00.000Z
LIST plt {"team": "PLT", "updatedAt": "2026-12-08T19:13:41Z", "fields": ["id", "updatedAt", "url"], "limit": 50}
LIST assigned {"assignee": "abe159f5-...", "updatedAt": "...", ...}
LIST created {"creator": "abe159f5-...", "updatedAt": "...", ...}
```

For each `LIST` line, call `Arcade_UseTool` on `prod-full-suite` with
`tool_name` `Linear.list_issues` and exactly that line's `inputs`, and hand each
page to the script, complete and unedited, right after you read it:

```bash
python3 ~/gt/plugins/phagey-sweep/sweep.py ingest plt <<'PHAGEY_PAGE'
{"result": "{\"issues\":[...every issue...],\"hasNextPage\":false}"}
PHAGEY_PAGE
```

If a page has `"hasNextPage": true`, call the tool again with the same
`inputs` plus `"cursor"` set to the page's `cursor`, up to 4 pages per feed.
Stop after 4 even if more remain; the script notes it in the mail. List all
three feeds, even when one comes back empty.

Then run:

```bash
python3 ~/gt/plugins/phagey-sweep/sweep.py plan
```

- `NOTHING_TO_FETCH`: go to Step 4.
- `FETCH PLT-12 TOO-5 ...` followed by one `COMMENTS <identifier> <inputs>`
  line each: go to Step 3 with exactly those lines.
  The list holds at most 15 issues (`PHAGEY_SWEEP_MAX_FETCH`): issues carried
  over from earlier runs first, then this run's new ones. The script carries any
  it left out to the next run (see "Unread issues" below). Never read more than
  you were given.

## Step 3: Read each issue's comments

Work through the `COMMENTS` lines ONE AT A TIME, in order. Never batch or
parallelize these calls: a result doesn't name its issue, so results from a batch
can't be matched to identifiers afterwards. For each line:

1. Call `Linear.list_comments` with exactly that line's `inputs` (like
   `{"issueId": "PLT-12", "limit": 31}`).
2. Hand over the page before making any other call:

```bash
python3 ~/gt/plugins/phagey-sweep/sweep.py comments PLT-12 <<'PHAGEY_PAGE'
{"result": "{\"comments\":[...every comment...],\"hasNextPage\":false}"}
PHAGEY_PAGE
```

If the gateway saved the result to a file instead of showing it, pass that file:

```bash
python3 ~/gt/plugins/phagey-sweep/sweep.py comments PLT-12 < <that file>
```

While a page has `"hasNextPage": true`, call again with the same `inputs` plus
`"cursor"` set to the page's `cursor`, and hand over each page the same way, up
to 16 pages per issue. Hand over every page, even one with no comments. Only
then go on to the next `COMMENTS` line.

## Step 4: Run

```bash
python3 ~/gt/plugins/phagey-sweep/sweep.py run
```

It prints one summary line, e.g. `phagey-sweep: 2 item(s) sent` or
`phagey-sweep: nothing to report`. Exit code 0: Record Result with
`result:success` and that line. Otherwise `sweep.py` already counted the
failure: Record Result with `result:failure` and its error output.

If any Linear call in Steps 2 or 3 fails, go to Step 5. If `ingest`, `plan`
or `comments` exits with a code other than 0, `sweep.py` already counted the
failure: Record Result with `result:failure` and its error output.

## Step 5: Report a failed read

```bash
python3 ~/gt/plugins/phagey-sweep/sweep.py fail "<which call failed: its error>"
```

This counts the failure and releases the run lease. On the 3rd failure in a
row it mails phagey. Go to Record Result with `result:failure`.

## Record Result

```bash
bd create "phagey-sweep: <summary line>" -t chore --ephemeral \
  -l type:plugin-run,plugin:phagey-sweep,result:<success|failure> \
  -d "<summary line or error>" --silent 2>/dev/null || true
```

Do not escalate on failure; `sweep.py` owns that.

## What wakes phagey (reference)

One mail to `monorepo/crew/phagey`, subject `phagey-sweep: N items`. For each
item the body gives the source, the issue or PR, a URL, the author and the first
300 characters. Sources:

- **Linear PLT:** River's comments, created since the cursor, on PLT issues
  updated since the cursor, that start with `phagey:` or an @crew mention.
- **Linear, other teams:** the same, on issues assigned to or created by River
  on any team but RIV and PLT. Comments on team RIV are left to `riv-relay`.
  A `phagey:` comment on an issue River neither owns nor created, or on a
  Linear project or document, is not found.
- **GitHub:** every line `~/.local/share/phagey-tools/gh-phagey-mentions.sh`
  prints for the cursor window.
- **Health:** free space on `/System/Volumes/Data` under 60 GiB
  (`PHAGEY_SWEEP_MIN_DISK_GIB`), the monorepo refinery running (phagey's
  standing rule is that it stays off), and anything
  `~/.local/share/phagey-tools/check-delegates.sh` flags.

River is known by her Linear user id (`PHAGEY_SWEEP_RIVER_ID` overrides it);
comments carry no author email. Agents post under River's account with no
signature (retired 2026-12-01), so authorship can't tell them apart. Per River's
RIV-199 Q11 decision, a comment counts only when it starts with `phagey:` or an
@-mention of a known crew agent (`@phagey`, `@gigi`); leading whitespace and
case don't matter. Her plain comments don't wake phagey. Comments signed
`Δ Delta` are older agent posts and are skipped too.

**Unread issues are carried over, not dropped.** The cursor moves on every run
(unlike `riv-relay`, which holds its cursor while a backlog drains), so what a
run can't read is kept on a list in `state.json` instead. An issue left out by
the 15-issue cap, or whose comments still had pages left that could hold
comments after the cursor (`list_comments` is newest first), is carried with the
cursor it was skipped under. The next run reads carried issues first, the
longest-waiting first, and counts only comments created after that old cursor.
An issue still unread after 3 runs in a row is mailed once, named, and dropped;
anything less is silent. A run reads about 15 issues in 6 to 7 minutes, so a
backlog of 48 issues drains in about three runs. A feed whose issue list had
pages left (more than 4 pages of 50 updated issues) can't be carried over, since
the script doesn't know which issues it missed; that is still mailed every run.

A health problem is mailed when it first appears and again after 6 hours if it
persists, so a stuck problem doesn't mail every 30 minutes. A comment or mention
is mailed once.

State lives in `~/gt/.runtime/phagey-sweep/state.json` and is written only after
the mail is sent (or logged), so a failed send is retried next run. The cursor
trails the run start by 5 minutes and holds still while the GitHub read is
failing. After 3 failures in a row (a failed Linear read, a rejected page, or a
failing GitHub read) the script mails phagey once.
