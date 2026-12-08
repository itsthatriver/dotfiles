+++
name = "pr-feedback"
description = "Mail the owner of River's open PRs when a human reviewer's feedback sits unanswered"
version = 1

[gate]
type = "cooldown"
duration = "30m"

[tracking]
labels = ["plugin:pr-feedback", "category:relay"]
digest = true

[execution]
timeout = "5m"
notify_on_failure = false
severity = "medium"
+++

# PR Feedback

Nobody else watches for feedback ON River's PRs: `review-inbox` covers reviews
requested OF River and `phagey-sweep` covers mentions of phagey. This plugin
finds human feedback on River's open PRs that she hasn't answered, mails the
PR's owner once, and mails phagey if it is still unanswered after 4 hours.

`pr_feedback.py` reads GitHub itself and makes every decision: what counts, what
was already reported, who to mail, when to escalate. It makes no Linear or
gateway calls, so you (the dog) only run it and record the result. Do not decide
anything yourself.

**Dry run.** Until `~/gt/.runtime/pr-feedback/DELIVER` exists, the script mails
nothing and records nothing; it writes what it would mail to
`~/gt/.runtime/pr-feedback/dry-run.log`. Do not create or remove that file.

## Rules

- Never write to GitHub. Never run `gt mail send` or `gt escalate` yourself. The
  script does all mail and escalation.
- Do not retry a failed run. The script counts the failure and retries next run.

## Step 1: Run it

```bash
python3 ~/gt/plugins/pr-feedback/pr_feedback.py run
```

It prints one line:

- `pr-feedback: nothing new`
- `pr-feedback: <n> new item(s) mailed to <m> owner(s), <k> escalated to phagey`
  (with `(dry run: nothing mailed)` while DELIVER is absent)

Exit code 0: Record Result with `result:success` and that line. Otherwise Record
Result with `result:failure` and its error output (stderr).

## Record Result

```bash
bd create "pr-feedback: <summary line>" -t chore --ephemeral \
  -l type:plugin-run,plugin:pr-feedback,result:<success|failure> \
  -d "<summary line or error>" --silent 2>/dev/null || true
```

Do not escalate on failure; `pr_feedback.py` owns escalation.

## What it does (reference)

- **Scope:** open PRs authored by `itsthatriver` in each repo of
  `~/gt/.runtime/pr-feedback/repos.json`, a map of `"owner/repo"` to the mailbox
  that owns its PRs. Without that file only `ArcadeAI/monorepo` is watched, owned
  by `monorepo/crew/gigi`. To watch this repo too, add
  `"itsthatriver/dotfiles": "dotfiles/crew/marsha"` (no code change).
- **Handed-off PRs are skipped.** A PR labeled `handed-off` belongs to someone else
  and River's agents stop managing it (River, 12-08): no digest, no escalation,
  and any state or pending escalation for it is dropped. When a PR gains the label
  since the last run, its owner is mailed once (naming the assignee if there is
  one) to post the one-line handoff note and close the bead. Removing the label
  puts the PR back on the watch list, and labeling it again mails again. The
  first delivered run mails for every PR already labeled.
- **Feedback** is from a human other than River (bots are excluded: Bot accounts,
  `*[bot]`, and logins starting `cursor`, `github-actions`, `linear`, `vercel`,
  `coderabbit`; bot findings are part of gigi's READY gate). It is either:
  - an **unresolved review thread** whose last human comment isn't River's (a bot
    reply after it doesn't hide it); or
  - a **review with a body, or CHANGES_REQUESTED, or an issue comment**, newer than
    River's last comment or review on the PR (her thread replies count).
- **Dedupe:** state in `~/gt/.runtime/pr-feedback/state.json` is keyed per PR on
  the comment or review id, so each item is mailed once. An item River answers or
  resolves drops out; a new reply in a thread is a new item. State is written
  only after the mail is sent, so a failed send is retried next run.
- **Digest:** one mail per owner per run: PR, feedback author, age, `path:line` for
  a thread, a 120-character excerpt and the link.
- **Escalation:** an item with no reply from River 4 hours after it was posted is
  listed in one mail to `monorepo/crew/phagey`, once per item. The first delivered
  run reports everything already outstanding, so it may escalate old items at once.
- **Failures:** a repo or PR that can't be read, or a mail that fails, makes the
  run exit 1 and is retried next run; the other PRs are still processed. The 5th
  failed run in a row makes one `gt escalate`, fingerprint `pr-feedback`, retried
  each run until it succeeds. In a dry run it only logs "WOULD ESCALATE".
- **Limits:** it reads the first 100 review threads, the last 50 reviews and 50
  issue comments of a PR, and the last 10 comments of a thread, and up to 200 open
  PRs per repo. A busier PR is judged on what it shows.
