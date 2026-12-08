#!/usr/bin/env python3
"""Tell the owner of River's open PRs when a human reviewer's feedback sits unanswered.

This script reads GitHub itself with gh and owns every decision: which feedback
counts, which has been reported, who to mail, and when to escalate. It makes no
Linear or gateway calls, so the pr-feedback dog only runs it and records the result.

    pr_feedback.py run      Reads every watched repo, mails each owner one digest of
                            feedback not yet reported, and mails phagey once about
                            feedback still unanswered after 4 hours. Prints one
                            summary line; exits 1 if anything could not be read or sent.

Feedback is human (not a bot) and from anyone but River, and is either
  - an unresolved review thread whose last human comment isn't River's, or
  - a review with a body (or CHANGES_REQUESTED), or an issue comment, newer than
    River's last comment or review on that PR.
Each item is keyed on its comment or review id and reported once. An item River
has answered or resolved drops out of state; a new reply is a new item.

Watched repos and the mailbox that owns each are in repos.json in the runtime
directory ({"owner/repo": "rig/crew/name"}); without it only ArcadeAI/monorepo
is watched. Delivery is off until the file DELIVER exists in the runtime
directory; until then run writes what it would mail to dry-run.log and records
nothing, so the first delivered run reports everything outstanding.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RUNTIME_DIR = Path(
    os.environ.get("PR_FEEDBACK_HOME", Path.home() / "gt/.runtime/pr-feedback")
)
STATE_FILE = RUNTIME_DIR / "state.json"
REPOS_FILE = RUNTIME_DIR / "repos.json"
DRY_RUN_LOG = RUNTIME_DIR / "dry-run.log"
DELIVER_FLAG = RUNTIME_DIR / "DELIVER"
LOCK_FILE = RUNTIME_DIR / "pr-feedback.lock"
GH = os.environ.get("PR_FEEDBACK_GH", "gh")
GT = os.environ.get("PR_FEEDBACK_GT", "gt")

RIVER = "itsthatriver"
DEFAULT_REPOS = {"ArcadeAI/monorepo": "monorepo/crew/gigi"}
ESCALATE_TO = "monorepo/crew/phagey"
HANDED_OFF_LABEL = "handed-off"
ESCALATE_AFTER = timedelta(hours=4)
ESCALATE_AFTER_FAILURES = 5
EXCERPT_LENGTH = 120
# GraphQL shows a bot's login without "[bot]", so Bot accounts are also caught by type.
BOT_LOGIN_PREFIXES = ("cursor", "github-actions", "linear", "vercel", "coderabbit")

# Reads at most the first 100 threads and the last 50 reviews and issue comments
# of a PR, and the last 10 comments of a thread; a PR busier than that is read
# on what it shows.
PR_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100) {
        nodes {
          id isResolved path line
          comments(last: 10) {
            nodes { id url body createdAt state author { login __typename } }
          }
        }
      }
      reviews(last: 50) {
        nodes { id url body state submittedAt author { login __typename } }
      }
      comments(last: 50) {
        nodes { id url body createdAt author { login __typename } }
      }
    }
  }
}
"""


class PrFeedbackError(Exception):
    pass


def now() -> datetime:
    override = os.environ.get("PR_FEEDBACK_NOW")
    if override:
        return parse_time(override)
    return datetime.now(timezone.utc)


def parse_time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def format_time(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_dry_run() -> bool:
    return not DELIVER_FLAG.exists()


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {
        "consecutive_failures": 0,
        "failure_escalated": False,
        "handed_off": [],
        "prs": {},
    }


def save_state(state: dict) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    partial = STATE_FILE.with_suffix(".tmp")
    partial.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    partial.replace(STATE_FILE)


def load_repos() -> dict[str, str]:
    if not REPOS_FILE.exists():
        return DEFAULT_REPOS
    repos = json.loads(REPOS_FILE.read_text())
    if not isinstance(repos, dict) or not all(
        isinstance(owner, str) for owner in repos.values()
    ):
        raise PrFeedbackError(f'{REPOS_FILE} must map "owner/repo" to a mailbox')
    return repos


def run(binary: str, args: list[str], stdin: str | None = None) -> str:
    name = Path(binary).name
    try:
        result = subprocess.run(
            [binary, *args], input=stdin, capture_output=True, text=True
        )
    except OSError as error:
        raise PrFeedbackError(f"{name} could not start: {error}") from error
    if result.returncode != 0:
        raise PrFeedbackError(
            f"{name} {' '.join(args[:2])} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


# ---- Reading GitHub


def list_prs(repo: str) -> list[dict]:
    output = run(
        GH,
        ["pr", "list", "-R", repo, "--author", RIVER, "--state", "open"]
        + ["--limit", "200", "--json", "number,title,url,labels,assignees"],
    )
    return json.loads(output or "[]")


def fetch_pr(repo: str, number: int) -> dict:
    owner, name = repo.split("/")
    response = json.loads(
        run(
            GH,
            ["api", "graphql", "-f", f"query={PR_QUERY}"]
            + ["-F", f"owner={owner}", "-F", f"name={name}", "-F", f"number={number}"],
        )
    )
    if response.get("errors"):
        raise PrFeedbackError(f"GitHub could not read it: {response['errors']}")
    return response["data"]["repository"]["pullRequest"]


# ---- Deciding what is feedback


def login(node: dict) -> str:
    return (node.get("author") or {}).get("login", "ghost")


def is_bot(node: dict) -> bool:
    author = node.get("author") or {}
    name = author.get("login", "").lower()
    return (
        author.get("__typename") == "Bot"
        or name.endswith("[bot]")
        or name.startswith(BOT_LOGIN_PREFIXES)
    )


def thread_comments(thread: dict) -> list[dict]:
    """A thread's published comments. River's own drafts show up in what GitHub
    returns to her, but nobody else can read them, so they answer nothing."""
    return [c for c in thread["comments"]["nodes"] if c.get("state") != "PENDING"]


def is_other_human(node: dict) -> bool:
    return login(node) != RIVER and not is_bot(node)


def excerpt(body: str) -> str:
    text = " ".join(body.split())
    return text if len(text) <= EXCERPT_LENGTH else text[: EXCERPT_LENGTH - 1] + "…"


def rivers_last_activity(pull: dict) -> datetime | None:
    """River's latest comment or review, anywhere on the PR, including thread replies."""
    stamps = [
        parse_time(c["createdAt"])
        for c in pull["comments"]["nodes"]
        if login(c) == RIVER
    ]
    stamps += [
        parse_time(r["submittedAt"])
        for r in pull["reviews"]["nodes"]
        if login(r) == RIVER and r["submittedAt"]
    ]
    stamps += [
        parse_time(c["createdAt"])
        for t in pull["reviewThreads"]["nodes"]
        for c in thread_comments(t)
        if login(c) == RIVER
    ]
    return max(stamps, default=None)


def feedback_item(node: dict, where: str, at: str, text: str) -> dict:
    return {
        "id": node["id"],
        "where": where,
        "author": login(node),
        "at": at,
        "excerpt": excerpt(text),
        "url": node["url"],
    }


def find_feedback(pull: dict) -> list[dict]:
    """The unanswered human feedback on one PR, oldest first."""
    items = []
    for thread in pull["reviewThreads"]["nodes"]:
        humans = [c for c in thread_comments(thread) if not is_bot(c)]
        if thread["isResolved"] or not humans or not is_other_human(humans[-1]):
            continue
        last = humans[-1]
        place = (
            f"{thread['path']}:{thread['line']}" if thread["line"] else thread["path"]
        )
        items.append(
            feedback_item(last, f"thread {place}", last["createdAt"], last["body"])
        )
    since = rivers_last_activity(pull)
    for review in pull["reviews"]["nodes"]:
        if not is_other_human(review) or not review["submittedAt"]:
            continue
        has_text = bool(review["body"].strip())
        if not (has_text or review["state"] == "CHANGES_REQUESTED"):
            continue
        if since and parse_time(review["submittedAt"]) <= since:
            continue
        text = review["body"] if has_text else f"({review['state']}, no text)"
        items.append(
            feedback_item(
                review, f"review {review['state']}", review["submittedAt"], text
            )
        )
    for note in pull["comments"]["nodes"]:
        if not is_other_human(note):
            continue
        if since and parse_time(note["createdAt"]) <= since:
            continue
        items.append(feedback_item(note, "comment", note["createdAt"], note["body"]))
    return sorted(items, key=lambda item: item["at"])


# ---- Mail


def age(at: str, moment: datetime) -> str:
    minutes = max(0, int((moment - parse_time(at)).total_seconds() // 60))
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def listing(entries: list[tuple[dict, dict]], moment: datetime) -> str:
    """Items grouped under their PR, in the order given."""
    lines: list[str] = []
    for pr in dict.fromkeys(pr["key"] for pr, _ in entries):
        group = [(p, i) for p, i in entries if p["key"] == pr]
        lines += [f"{pr} {group[0][0]['title']}", f"  {group[0][0]['url']}"]
        for _, item in group:
            lines += [
                f"  - @{item['author']}, {item['where']}, {age(item['at'], moment)} ago",
                f"    “{item['excerpt']}”",
                f"    {item['url']}",
            ]
        lines.append("")
    return "\n".join(lines).rstrip()


def digest_mail(to: str, entries: list[tuple[dict, dict]], moment: datetime) -> dict:
    return {
        "to": to,
        "subject": f"pr-feedback: {len(entries)} new item(s) on River's open PRs",
        "body": "\n".join(
            [
                "Human feedback on River's open PRs that she hasn't answered. Each item is",
                "reported once; one still unanswered after 4 hours also goes to phagey.",
                "",
                listing(entries, moment),
            ]
        ),
    }


def escalation_mail(entries: list[tuple[dict, dict]], moment: datetime) -> dict:
    return {
        "to": ESCALATE_TO,
        "subject": f"pr-feedback: {len(entries)} item(s) unanswered for 4h+ on River's PRs",
        "body": "\n".join(
            [
                "Feedback on River's open PRs with no reply from River after 4 hours. Each",
                "was already mailed to the PR's owner; this is the only time it comes to you.",
                "",
                listing(entries, moment),
            ]
        ),
    }


def takeover_mail(to: str, handed: list[dict]) -> dict:
    lines = [
        "These PRs of River's now carry the handed-off label. They belong to someone",
        "else, and River's agents stop managing them: no pushes, replies, status or",
        "READY posts, merge requests or feedback alerts here. For each one, post this",
        "line once on the PR (naming who it went to), push any unpushed work to a",
        "separate branch (never the PR branch) and name it there, and close the bead",
        "with 'handed to <name>':",
        "",
        "  Handed to <name>; River's agents will no longer push, reply or post here.",
        "  Remove the handed-off label to hand it back.",
        "",
    ]
    for pr in handed:
        who = ", ".join(f"@{login}" for login in pr["assignees"])
        lines += [
            f"{pr['key']} {pr['title']}",
            f"  {pr['url']}",
            f"  assigned to {who}"
            if who
            else "  no assignee; name who it went to from the PR",
            "",
        ]
    return {
        "to": to,
        "subject": f"pr-feedback: {len(handed)} PR(s) handed-off, stop managing them",
        "body": "\n".join(lines).rstrip(),
    }


def send_mail(mail: dict, moment: datetime) -> None:
    run(
        GT, ["mail", "send", mail["to"], "-s", mail["subject"], "--stdin"], mail["body"]
    )


def would_send(mail: dict) -> str:
    return f"WOULD SEND to {mail['to']}\nSubject: {mail['subject']}\n{mail['body']}"


def log_dry_run(sections: list[str], moment: datetime) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    DRY_RUN_LOG.write_text(
        f"=== {format_time(moment)} dry run (create DELIVER to send)\n\n"
        + ("\n\n".join(sections) if sections else "(nothing to send)")
        + "\n"
    )


ESCALATION_TITLE = f"pr-feedback failed {ESCALATE_AFTER_FAILURES} runs in a row"


def escalate(reason: str) -> None:
    run(
        GT,
        [
            "escalate",
            ESCALATION_TITLE,
            "--severity",
            "medium",
            "--source",
            "plugin:pr-feedback",
            "--fingerprint",
            "pr-feedback",
            "--reason",
            reason,
        ],
    )


# ---- The run


def read_open_prs(
    repos: dict[str, str],
) -> tuple[list[dict], list[dict], set[str], list[str]]:
    """Open PRs with their feedback; the PRs labeled handed-off, which are not read;
    the repos and PRs that couldn't be read; the problems."""
    prs: list[dict] = []
    handed: list[dict] = []
    unread: set[str] = set()
    problems: list[str] = []
    for repo, owner in repos.items():
        try:
            listed = list_prs(repo)
        except PrFeedbackError as error:
            unread.add(repo)
            problems.append(f"{repo}: {error}")
            continue
        for entry in listed:
            key = f"{repo}#{entry['number']}"
            if HANDED_OFF_LABEL in [label["name"] for label in entry["labels"]]:
                handed.append(
                    {
                        "key": key,
                        "owner": owner,
                        "title": entry["title"],
                        "url": entry["url"],
                        "assignees": [a["login"] for a in entry["assignees"]],
                    }
                )
                continue
            try:
                items = find_feedback(fetch_pr(repo, entry["number"]))
            except PrFeedbackError as error:
                unread.add(key)
                problems.append(f"{key}: {error}")
                continue
            prs.append({**entry, "key": key, "owner": owner, "items": items})
    return prs, handed, unread, problems


def kept_state(old: dict, prs: list[dict], unread: set[str]) -> dict:
    """What state remembers after this read: still-open PRs' unanswered items that
    were reported, plus everything for a PR or repo that couldn't be read."""
    current = {pr["key"]: {item["id"] for item in pr["items"]} for pr in prs}
    kept = {}
    for key, record in old.items():
        if key in unread or key.rsplit("#", 1)[0] in unread:
            kept[key] = record
        elif key in current:
            kept[key] = {
                "items": {i: v for i, v in record["items"].items() if i in current[key]}
            }
    return kept


def command_run() -> str:
    moment = now()
    state = load_state()
    prs, handed, unread, problems = read_open_prs(load_repos())
    kept = kept_state(state["prs"], prs, unread)
    mails: list[dict] = []

    # A handed-off PR leaves every list, so kept_state already dropped its items.
    # Mail its owner once when it gains the label; remember it until it loses it.
    known = set(state.get("handed_off", []))
    handed_keys = {pr["key"] for pr in handed}
    still_handed = {
        k for k in known if k in handed_keys or k.rsplit("#", 1)[0] in unread
    }
    new_by_owner_handed: dict[str, list[dict]] = {}
    for pr in handed:
        if pr["key"] not in known:
            new_by_owner_handed.setdefault(pr["owner"], []).append(pr)
    for owner, group in new_by_owner_handed.items():
        mail = takeover_mail(owner, group)
        mails.append(mail)
        if is_dry_run():
            continue
        try:
            send_mail(mail, moment)
        except PrFeedbackError as error:
            problems.append(f"mail to {owner}: {error}")
            continue
        still_handed |= {pr["key"] for pr in group}
    state["handed_off"] = sorted(still_handed)

    new_by_owner: dict[str, list[tuple[dict, dict]]] = {}
    for pr in prs:
        reported = kept.get(pr["key"], {"items": {}})["items"]
        for item in pr["items"]:
            if item["id"] not in reported:
                new_by_owner.setdefault(pr["owner"], []).append((pr, item))
    for owner, entries in new_by_owner.items():
        mail = digest_mail(owner, entries, moment)
        mails.append(mail)
        if is_dry_run():
            continue
        try:
            send_mail(mail, moment)
        except PrFeedbackError as error:
            problems.append(f"mail to {owner}: {error}")
            continue
        for pr, item in entries:
            record = kept.setdefault(pr["key"], {"items": {}})
            record["items"][item["id"]] = {
                "reported_at": format_time(moment),
                "escalated": False,
            }

    overdue = [
        (pr, item)
        for pr in prs
        for item in pr["items"]
        if moment - parse_time(item["at"]) >= ESCALATE_AFTER
        and (is_dry_run() or item["id"] in kept.get(pr["key"], {"items": {}})["items"])
        and not kept.get(pr["key"], {"items": {}})["items"]
        .get(item["id"], {})
        .get("escalated")
    ]
    if overdue:
        mail = escalation_mail(overdue, moment)
        mails.append(mail)
        if not is_dry_run():
            try:
                send_mail(mail, moment)
                for pr, item in overdue:
                    kept[pr["key"]]["items"][item["id"]]["escalated"] = True
            except PrFeedbackError as error:
                problems.append(f"mail to {ESCALATE_TO}: {error}")

    failures = state.get("consecutive_failures", 0) + 1 if problems else 0
    state["consecutive_failures"] = failures
    sections = [would_send(mail) for mail in mails]
    if not problems:
        state["failure_escalated"] = False
    elif failures >= ESCALATE_AFTER_FAILURES and not state.get("failure_escalated"):
        reason = "; ".join(problems)
        if is_dry_run():
            sections.append(f"WOULD ESCALATE {ESCALATION_TITLE}\n{reason}")
        else:
            # Retried every run until it lands, so a gt outage can't swallow it.
            try:
                escalate(reason)
                state["failure_escalated"] = True
            except PrFeedbackError as error:
                problems.append(f"gt escalate: {error}")
    if is_dry_run():
        log_dry_run(sections, moment)
    state["prs"] = kept
    save_state(state)
    if problems:
        raise PrFeedbackError(
            f"{len(problems)} problem(s), failure {failures} in a row: "
            + "; ".join(problems)
        )
    return summary(new_by_owner, overdue, sum(map(len, new_by_owner_handed.values())))


def summary(
    new_by_owner: dict[str, list[tuple[dict, dict]]],
    overdue: list[tuple[dict, dict]],
    newly_handed: int,
) -> str:
    sent = sum(len(entries) for entries in new_by_owner.values())
    if not (sent or overdue or newly_handed):
        return "pr-feedback: nothing new"
    mode = " (dry run: nothing mailed)" if is_dry_run() else ""
    return (
        f"pr-feedback: {sent} new item(s) mailed to {len(new_by_owner)} owner(s), "
        f"{len(overdue)} escalated to phagey, "
        f"{newly_handed} newly handed-off PR(s){mode}"
    )


def main(argv: list[str]) -> int:
    if argv[1:] != ["run"]:
        print(__doc__, file=sys.stderr)
        return 2
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            print(command_run())
        except Exception as error:
            print(f"pr-feedback run failed: {error}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
