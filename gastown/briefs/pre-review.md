# Pre-review brief: a GitHub review request to River

River was asked to review a PR. This brief has two outputs: an agent-executed review, and one
RIV issue that flags every point River must settle before anyone is blocked on her. This is
read-only: post nothing on GitHub, and write nothing to Linear. Return the issue text; phagey
files it.

Inputs: `PR=<number>` (ArcadeAI/monorepo unless stated otherwise), `RIV=<id or "new">`,
`HEAD=<sha>`, and optionally `SINCE=<sha>` for a re-review of the commits after River's last
review.

## 1. Gather

Use a clean worktree of the PR head, e.g. `git worktree add`, and never the crew checkout.

- **The PR:** `gh pr view $PR --json title,body,author,files,commits,labels,reviews,comments`,
  the full diff (`gh pr diff $PR`), and every linked Linear issue (prod-full-suite gateway,
  `Linear.get_issue`, read only).
- **Current behaviour on main:** for each touched area, read the code on `origin/main` that
  the diff changes, and say what the system does today, in user terms first.
- **Decisions and docs:**
  - `docs/docs/decisions/adr-*.md` (ADRs), `docs/behaviors/**` (behaviour specs, and
    whether the PR updates the ones it affects), and `docs/docs/security/**` (boundary
    docs and the breach catalog);
  - the README or runbook for the touched app;
  - `git log --oneline -15 -- <touched paths>` for recent intent.

  Searching and finding nothing is a finding.

## 2. Evaluate

Flag each of these. Each flag is something River must decide or ask about.

- **Unclear purpose.** The PR doesn't say who is affected or how; or the diff doesn't
  actually achieve what the title, body or linked issue claims; or it does more than it
  says. Quote the claim, and show the code that does, or fails to do, what it claims.
- **One-way door.** Anything hard to undo once merged and deployed:
  - data migrations that drop, rewrite or backfill data;
  - persisted formats, identifiers, key or crypto formats;
  - public API, SDK, CLI or MCP surface, and wire contracts;
  - external side effects such as billing, emails or third-party state;
  - deleting a feature or a config option;
  - infrastructure that can't be rolled back by revert.

  Say what reverting would and would not undo.
- **Breaking change.** Who must act (Cloud users, on-prem operators, SDK or API clients,
  dashboard users, other services), what exactly they must do, and whether there's a
  compatibility path, a flag or a deprecation window. Say whether it belongs in an
  existing breaking-change bundle (RIV-203's A–J) so customers change once.
- **Ambiguity or missing decision.** Behaviour the PR picks without a recorded decision.
  This covers a contradicted ADR or spec, a spec that should change and doesn't, and a
  choice between reasonable alternatives with no rationale.

Also note ordinary review findings (bugs, missing tests, risky code) with `path:line`. These
go in the draft review, not in the flags, unless one is a one-way door or a break.

Verify before you flag: cite `path:line` or a quote for every claim, and confirm with a
targeted read or test where you can. No speculation. If you aren't sure, say so.

## 3. Output: the RIV issue text

Return exactly this markdown. phagey files it as High priority with needs-river.

```markdown
**Title:** #<PR> <short PR title>: <N> points to settle before review (`<default reply>` recommended)
  (if there are no flags: `#<PR> <short title>: clean, approve recommended`)

**Decision:** <one line: what River must decide to unblock the author>

**Verdict:** <approve | approve after answers | request changes>, in one line on why.

## What it does today
<3-6 lines: the current behaviour of the system this PR touches, in user terms, with links
to main>

## What changes
<3-8 lines: user-visible effect first, then mechanism. Who is affected.>

## Why (stated vs actual)
<The stated purpose (quote it), and whether the diff achieves it. Name any gap.>

## Points to settle
1. **<one-way door | breaking | unclear purpose | ambiguity>: <title>.** <evidence with
   path:line>.
   - Options: `<a>` (**recommended**: why) / `<b>` / `ask author`
2. ...

## Decisions and docs
- <ADR, spec or boundary doc, and whether it agrees>. Or: **none found** for <topic>.

## Other review findings
- <path:line: finding (bug, test gap or nit)>

## Draft GitHub review
<the review text phagey will post as River's review if she replies with the defaults:
event (APPROVE / COMMENT / REQUEST_CHANGES), body, and inline comments as path:line: text>

**Reply** `phagey: defaults`, or per point, e.g. `phagey: 1 b, 2 ask author, approve`.
```

Keep the context River needs inside the issue. Context is at most 10 lines per section,
plus links. She shouldn't need to open the PR to decide. Plain language. No signature.

Then return a short summary to phagey: the verdict, the count of flags, and anything you
could not verify.
