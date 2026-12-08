#!/usr/bin/env python3
"""Turn River's GitHub review requests into issues on Linear team RIV.

This script reads GitHub itself with gh and owns every decision: which PRs are
new, which tracked PRs moved, what to write to Linear, and when to mail or
escalate. Only an LLM session can call the Arcade gateway, so the review-inbox
dog makes the Linear calls this script prints and saves their results.

    review_inbox.py check           Reads GitHub and diffs it against state.
                                    Prints BUSY if another run has calls out,
                                    otherwise NOTHING_CHANGED, DONE <summary>, or
                                    CALLS <n> then one "CALL <id> <json>" line
                                    per Linear call for the dog to make.
    review_inbox.py apply [reason]  Reads pending/<id>.json for each call the
                                    dog made, records the results, and sends
                                    any mails. A reason says which call failed.
    review_inbox.py fail <reason>   Records a failed run; escalates on the 5th
                                    in a row.
    review_inbox.py adopt <pr> <RIV-N>  Records the issue a dead run created.
    review_inbox.py retry <pr>      Releases a held create so the next run files it.
    review_inbox.py pre-reviewed <RIV-N|pr>
                                    Records that phagey's pre-review is on the issue, so
                                    the 3-hour reminder is not sent.

Every new request, new push after River's review, and re-request mails
PRE_REVIEWER to pre-review it (see gastown/briefs/pre-review.md). One still not
recorded as pre-reviewed 3 hours after that mail is mailed to PRE_REVIEWER once
more.

A plan still on disk at check time means a run printed its calls and died
before apply or fail, so its creates may already exist in Linear. Those PRs
are held, not filed again, and RECONCILER is mailed once to adopt or retry.
A create whose result carries an id that isn't a RIV identifier is held the same
way: the issue may exist, so it is never filed again without a human's adopt or retry.

Delivery is off until the file DELIVER exists in the runtime directory; until
then check appends every Linear call and mail it would make to dry-run.log,
makes none, and records the PR as if it had.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RUNTIME_DIR = Path(
    os.environ.get("REVIEW_INBOX_HOME", Path.home() / "gt/.runtime/review-inbox")
)
STATE_FILE = RUNTIME_DIR / "state.json"
PENDING_DIR = RUNTIME_DIR / "pending"
PLAN_FILE = PENDING_DIR / "plan.json"
DRY_RUN_LOG = RUNTIME_DIR / "dry-run.log"
DELIVER_FLAG = RUNTIME_DIR / "DELIVER"
LOCK_FILE = RUNTIME_DIR / "review-inbox.lock"
RUN_LEASE = RUNTIME_DIR / "run.lease"
GH = os.environ.get("REVIEW_INBOX_GH", "gh")
GT = os.environ.get("REVIEW_INBOX_GT", "gt")

SEARCH_QUERY = "user-review-requested:@me"
TEAM = "RIV"
TODO_STATE = "Todo"
DONE_STATE = "Done"
NEEDS_RIVER_LABEL = "needs-river"
RIVER_LINEAR_ID = "abe159f5-c8a6-47fd-8d84-f9ee12fe4a02"
REVIEW_DISPATCHER = "monorepo/crew/gigi"
RECONCILER = "monorepo/crew/phagey"
PRE_REVIEWER = "monorepo/crew/phagey"
PRE_REVIEW_PRIORITY = 2  # Linear: 1 urgent, 2 high, 3 medium, 4 low
PRE_REVIEW_REMINDER_AFTER = timedelta(hours=3)
PRE_REVIEW_EVENTS = {"create", "new-commits", "rerequested"}
LARGE_PR_LINES = 500
HIGH_RISK_LABEL = "risk:high"
RISK_LABEL = re.compile(r"^(risk:[\w-]+|review:human-only)$")
ESCALATE_AFTER_FAILURES = 5
# Twice the dog's 5m timeout: a run with calls out holds this, and a check that
# finds a live lease answers BUSY instead of replanning the same creates.
RUN_LEASE_TTL = timedelta(minutes=10)
DRY_RUN_ISSUE = "dry-run"

PR_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  viewer { login }
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      title url state body additions deletions changedFiles headRefOid
      author { login }
      labels(first: 50) { nodes { name } }
      reviewRequests(first: 50) {
        nodes { asCodeOwner requestedReviewer { ... on User { login } } }
      }
      reviews(last: 50) {
        nodes { id state submittedAt author { login } commit { oid } }
      }
    }
  }
}
"""

COMMENTS = {
    "reviewed": "River submitted a review ({review}) on {link}. Moving to Done.",
    "withdrawn": "The review request on {link} was withdrawn. Moving to Done.",
    "merged": "{link} was merged. Moving to Done.",
    "closed": "{link} was closed without merging. Moving to Done.",
    "new-commits": "New commits landed on {link} after River's review (head {head}). Flagging needs-river.",
    "rerequested": "River's review was requested again on {link}. Flagging needs-river.",
}
DONE_EVENTS = {"reviewed", "withdrawn", "merged", "closed"}
FLAG_EVENTS = {"new-commits", "rerequested"}
NEXT_PHASE = {
    "create": "requested",
    "resume": "requested",
    "rerequested": "requested",
    "reviewed": "reviewed",
    "new-commits": "changed",
    "withdrawn": "withdrawn",
    "merged": "closed",
    "closed": "closed",
}
# Headings, tables, images, and the issue-link lines PR templates start with.
SUMMARY_SKIP = re.compile(
    r"^(#|<!--|-->|---|\||!\[|(closes|fixes|part of|linear (issue|ticket):)(\s|$))",
    re.I,
)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


class ReviewInboxError(Exception):
    pass


class UnrecognizedCreate(ReviewInboxError):
    """save_issue returned an id that isn't a RIV identifier. The issue may exist."""

    def __init__(self, message: str, returned_id: str):
        super().__init__(message)
        self.returned_id = returned_id


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_dry_run() -> bool:
    return not DELIVER_FLAG.exists()


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"consecutive_failures": 0, "prs": {}}


def save_state(state: dict) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    partial = STATE_FILE.with_suffix(".tmp")
    partial.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    partial.replace(STATE_FILE)


def run(binary: str, args: list[str], stdin: str | None = None) -> str:
    result = subprocess.run(
        [binary, *args], input=stdin, capture_output=True, text=True
    )
    if result.returncode != 0:
        name = Path(binary).name
        raise ReviewInboxError(
            f"{name} {' '.join(args[:2])} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


def search_requests() -> dict[str, dict]:
    """Open PRs that request River's review directly, keyed "<owner/repo>#<number>"."""
    output = run(
        GH,
        ["search", "prs", "--state=open", SEARCH_QUERY]
        + ["--json", "repository,number,title,url", "--limit", "200"],
    )
    return {
        f"{pr['repository']['nameWithOwner']}#{pr['number']}": pr
        for pr in json.loads(output or "[]")
    }


def fetch_pr(key: str) -> dict:
    repo, number = key.split("#")
    owner, name = repo.split("/")
    response = json.loads(
        run(
            GH,
            ["api", "graphql", "-f", f"query={PR_QUERY}"]
            + ["-F", f"owner={owner}", "-F", f"name={name}", "-F", f"number={number}"],
        )
    )
    if response.get("errors"):
        raise ReviewInboxError(f"GitHub could not read {key}: {response['errors']}")
    return parse_pr(key, response["data"])


def parse_pr(key: str, data: dict) -> dict:
    login = data["viewer"]["login"]
    pr = data["repository"]["pullRequest"]
    request = next(
        (
            r
            for r in pr["reviewRequests"]["nodes"]
            if (r.get("requestedReviewer") or {}).get("login") == login
        ),
        None,
    )
    reviews = [
        r
        for r in pr["reviews"]["nodes"]
        if (r.get("author") or {}).get("login") == login
    ]
    latest = max(reviews, key=lambda r: r["submittedAt"] or "", default=None)
    return {
        "key": key,
        "title": pr["title"],
        "url": pr["url"],
        "state": pr["state"],
        "body": pr["body"] or "",
        "author": (pr.get("author") or {}).get("login", "ghost"),
        "additions": pr["additions"],
        "deletions": pr["deletions"],
        "changed_files": pr["changedFiles"],
        "head": pr["headRefOid"],
        "labels": [label["name"] for label in pr["labels"]["nodes"]],
        "requested": request is not None,
        "as_code_owner": request["asCodeOwner"] if request else None,
        "review": None
        if latest is None
        else {
            "id": latest["id"],
            "state": latest["state"],
            "commit": (latest.get("commit") or {}).get("oid"),
        },
    }


def is_created(record: dict | None) -> bool:
    if record is None or not record.get("riv"):
        return False
    # Issues recorded during a dry run were never created.
    return record["riv"] != DRY_RUN_ISSUE or is_dry_run()


def is_held(record: dict | None) -> bool:
    return bool(record and record.get("unconfirmed_create"))


def needs_detail(record: dict | None, in_search: bool) -> bool:
    if not is_created(record):
        return in_search and not is_held(record)
    phase = record["phase"]
    if in_search:
        return phase != "requested"
    return phase in ("requested", "reviewed", "changed")


def review_id(pr: dict) -> str | None:
    return pr["review"]["id"] if pr["review"] else None


def next_event(record: dict | None, in_search: bool, pr: dict | None) -> str | None:
    """The one transition a PR makes this run, or None. pr is read when needs_detail."""
    if not is_created(record):
        return "create" if in_search and not is_held(record) else None
    phase = record["phase"]
    if in_search:
        if phase == "requested":
            return None
        # New commits already flagged needs-river; a re-request adds nothing.
        return "resume" if phase == "changed" else "rerequested"
    if phase in ("withdrawn", "closed"):
        return None
    if pr["state"] != "OPEN":
        return "merged" if pr["state"] == "MERGED" else "closed"
    reviewed_since = review_id(pr) not in (None, record.get("review_id"))
    if phase == "requested":
        if pr["requested"]:
            # GitHub's search index lags the PR itself.
            return None
        return "reviewed" if reviewed_since else "withdrawn"
    if phase == "reviewed":
        return "new-commits" if pr["head"] != record.get("review_commit") else None
    return "reviewed" if reviewed_since else None


def is_heavy(pr: dict) -> bool:
    return (
        pr["additions"] + pr["deletions"] > LARGE_PR_LINES
        or HIGH_RISK_LABEL in pr["labels"]
    )


def why_tagged(pr: dict) -> str:
    if pr["as_code_owner"] is True:
        return "direct request, as a CODEOWNER"
    if pr["as_code_owner"] is False:
        return "direct request, added manually"
    return "direct request"


def summary_lines(body: str, count: int = 2, limit: int = 200) -> list[str]:
    lines = []
    for raw in HTML_COMMENT.sub("", body).splitlines():
        line = raw.strip().lstrip("-*> ").strip()
        if not line or SUMMARY_SKIP.match(line):
            continue
        lines.append(line if len(line) <= limit else line[: limit - 1] + "…")
        if len(lines) == count:
            break
    return lines or ["(The PR has no description.)"]


def link(key: str, url: str) -> str:
    return f"[{key}]({url})"


def issue_description(pr: dict) -> str:
    risk = [label for label in pr["labels"] if RISK_LABEL.match(label)]
    return "\n".join(
        [
            f"River was asked to review {link(pr['key'], pr['url'])}.",
            "",
            f"- **Author:** @{pr['author']}",
            f"- **Size:** +{pr['additions']} / -{pr['deletions']} across {pr['changed_files']} file(s)",
            f"- **Risk:** {', '.join(risk) if risk else 'no risk label'}",
            f"- **Why River:** {why_tagged(pr)}",
            "",
            *(f"> {line}" for line in summary_lines(pr["body"])),
            "",
            f"PR: {pr['key']}",
        ]
    )


def calls_for(event: str, record: dict | None, pr: dict | None) -> list[dict]:
    if event == "create":
        inputs = {
            "team": TEAM,
            "title": f"Review: #{pr['key'].split('#')[1]} {pr['title']}",
            "description": issue_description(pr),
            "state": TODO_STATE,
            "labels": [NEEDS_RIVER_LABEL],
            "assignee": RIVER_LINEAR_ID,
            "priority": PRE_REVIEW_PRIORITY,
        }
        return [{"step": "create", "tool_name": "Linear.save_issue", "inputs": inputs}]
    if event == "resume":
        return []
    riv = record["riv"]
    text = COMMENTS[event].format(
        link=link(record["key"], record["url"]),
        review=(
            pr["review"]["state"].lower().replace("_", " ") if pr["review"] else ""
        ),
        head=pr["head"][:7] if pr else "",
    )
    update = (
        {"id": riv, "state": DONE_STATE}
        if event in DONE_EVENTS
        else {"id": riv, "addLabels": [NEEDS_RIVER_LABEL]}
    )
    return [
        {
            "step": "comment",
            "tool_name": "Linear.save_comment",
            "inputs": {"issueId": riv, "body": text},
        },
        {"step": "update", "tool_name": "Linear.save_issue", "inputs": update},
    ]


def settled_record(record: dict | None, event: str, key: str, pr: dict | None) -> dict:
    """The record to store once every call for the event has succeeded."""
    settled = dict(record or {"key": key})
    settled["phase"] = NEXT_PHASE[event]
    settled.pop("partial", None)
    if pr:
        settled.update(key=key, title=pr["title"], url=pr["url"])
    if event in ("create", "resume", "rerequested"):
        settled["review_id"] = review_id(pr)
    if event == "create":
        settled["mail"] = "pending" if is_heavy(pr) else None
        settled["heavy_reason"] = heavy_reason(pr)
    if event in PRE_REVIEW_EVENTS:
        request = pre_review_request(record, event, pr)
        # A create starts the list over: a dry run's entries were never really sent.
        earlier = [] if event == "create" else settled.get("pre_review", [])
        settled["pre_review"] = [*earlier, request]
    if event in DONE_EVENTS:
        settled["pre_review"] = [
            {**request, "done": True} for request in settled.get("pre_review", [])
        ]
    if event == "reviewed":
        settled["review_id"] = review_id(pr)
        settled["review_commit"] = pr["review"]["commit"]
    return settled


def pre_review_request(record: dict | None, event: str, pr: dict) -> dict:
    """A pre-review phagey is asked for. since is River's last reviewed commit, so
    a push or re-request after her review gets a delta review."""
    return {
        "head": pr["head"],
        "since": None if event == "create" else (record or {}).get("review_commit"),
        "author": pr["author"],
        "labels": [label for label in pr["labels"] if RISK_LABEL.match(label)],
        "mail": "pending",
        "sent_at": None,
        "done": False,
        "reminded": False,
    }


def pre_review_mail(record: dict, request: dict) -> dict:
    labels = ", ".join(request["labels"]) or "no risk or review label"
    lines = [
        f"River was asked to review {record['key']}: {record['title']}",
        record["url"],
        f"Author: @{request['author']}",
        f"Labels: {labels}",
        "",
        "Pre-review it per gastown/briefs/pre-review.md and put the result on the issue:",
        f"PR={record['key'].split('#')[1]}",
        f"RIV={record['riv']}",
        f"HEAD={request['head']}",
    ]
    if request["since"]:
        lines.append(
            f"SINCE={request['since']}  (River's last review; do a delta review)"
        )
    lines += [
        "",
        "When it is on the issue, record it so no reminder is sent:",
        f"  python3 ~/gt/plugins/review-inbox/review_inbox.py pre-reviewed {record['riv']}",
    ]
    return {
        "to": PRE_REVIEWER,
        "subject": f"pre-review: {record['key']} {record['riv']} head {request['head'][:7]}",
        "body": "\n".join(lines),
    }


def pre_review_reminder(record: dict, request: dict) -> dict:
    return {
        "to": PRE_REVIEWER,
        "subject": f"pre-review overdue: {record['key']} {record['riv']} head {request['head'][:7]}",
        "body": "\n".join(
            [
                f"No pre-review is recorded for {record['key']} ({record['riv']}) 3 hours",
                f"after it was requested at head {request['head']}. River's issue is waiting:",
                record["url"],
                "",
                "When the pre-review is on the issue:",
                f"  python3 ~/gt/plugins/review-inbox/review_inbox.py pre-reviewed {record['riv']}",
            ]
        ),
    }


def reminder_due(request: dict) -> bool:
    if request["mail"] != "sent" or request["done"] or request["reminded"]:
        return False
    sent = datetime.strptime(request["sent_at"], "%Y-%m-%dT%H:%M:%SZ")
    current = datetime.strptime(now(), "%Y-%m-%dT%H:%M:%SZ")
    return current - sent >= PRE_REVIEW_REMINDER_AFTER


def heavy_reason(pr: dict) -> str:
    reasons = []
    lines = pr["additions"] + pr["deletions"]
    if lines > LARGE_PR_LINES:
        reasons.append(f"{lines} changed lines (over {LARGE_PR_LINES})")
    if HIGH_RISK_LABEL in pr["labels"]:
        reasons.append(f"the {HIGH_RISK_LABEL} label")
    return " and ".join(reasons)


def review_mail(record: dict) -> dict:
    body = "\n".join(
        [
            f"River was asked to review {record['key']}: {record['title']}",
            record["url"],
            f"RIV: {record['riv']} {record.get('riv_url') or ''}".rstrip(),
            "",
            f"It has {record['heavy_reason']}. Please sling a read-only preliminary",
            f"review, like RIV-8: read the PR and post findings on {record['riv']}.",
            "No GitHub writes.",
            "",
            "Sent by the review-inbox plugin, which never slings and never writes to GitHub.",
        ]
    )
    subject = f"review-inbox: preliminary review for {record['key']}? ({record['riv']})"
    return {"to": REVIEW_DISPATCHER, "subject": subject, "body": body}


def log_dry_run(lines: list[str]) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with DRY_RUN_LOG.open("a") as log:
        log.write("\n".join([f"=== {now()} {lines[0]}", *lines[1:]]) + "\n\n")


def send_mail(mail: dict) -> None:
    if is_dry_run():
        log_dry_run(
            [f"WOULD SEND to {mail['to']}", f"Subject: {mail['subject']}", mail["body"]]
        )
        return
    run(
        GT, ["mail", "send", mail["to"], "-s", mail["subject"], "--stdin"], mail["body"]
    )


def send_pending_mails(state: dict, reminders: bool = True) -> int:
    """Send the mails owed for created issues: the preliminary review to gigi, each
    pre-review request to phagey, and a reminder for one still unrecorded after 3
    hours. A failed send is retried next run. Reminders wait until the run has
    applied its events, so a PR that just finished isn't nagged about."""
    sent = 0
    for record in state["prs"].values():
        if not is_created(record):
            continue
        if record.get("mail") == "pending":
            send_mail(review_mail(record))
            record["mail"] = "sent"
            save_state(state)
            sent += 1
        for request in record.get("pre_review", []):
            if request["mail"] == "pending" and not request["done"]:
                send_mail(pre_review_mail(record, request))
                request.update(mail="sent", sent_at=now())
            elif reminders and reminder_due(request):
                send_mail(pre_review_reminder(record, request))
                request["reminded"] = True
            else:
                continue
            save_state(state)
            sent += 1
    return sent


def escalate(reason: str) -> None:
    run(
        GT,
        [
            "escalate",
            f"review-inbox failed {ESCALATE_AFTER_FAILURES} runs in a row",
            "--severity",
            "medium",
            "--source",
            "plugin:review-inbox",
            "--fingerprint",
            "review-inbox",
            "--reason",
            reason,
        ],
    )


def planned_events(state: dict) -> list[dict]:
    requests = search_requests()
    keys = list(requests) + [k for k in state["prs"] if k not in requests]
    events = []
    for key in keys:
        record = state["prs"].get(key)
        in_search = key in requests
        pr = fetch_pr(key) if needs_detail(record, in_search) else None
        event = next_event(record, in_search, pr)
        if event is None:
            continue
        partial = (record or {}).get("partial") or {}
        done = partial.get("done", []) if partial.get("event") == event else []
        calls = [c for c in calls_for(event, record, pr) if c["step"] not in done]
        events.append(
            {
                "key": key,
                "event": event,
                "calls": calls,
                "settled": settled_record(record, event, key, pr),
            }
        )
    return events


def hold_abandoned_creates(state: dict) -> None:
    """Hold the creates of a run that printed its calls and never applied or failed."""
    if not PLAN_FILE.exists():
        return
    for item in json.loads(PLAN_FILE.read_text()):
        recorded = is_created(state["prs"].get(item["key"]))
        if not recorded and any(call["step"] == "create" for call in item["calls"]):
            record = dict(item["settled"])
            record.update(unconfirmed_create=True, reconcile_mail="pending")
            state["prs"][item["key"]] = record
    PLAN_FILE.unlink()
    save_state(state)


def hold_unconfirmed_create(state: dict, item: dict, returned_id: str) -> None:
    """Hold a PR whose create may have worked. Filing it again could duplicate the issue."""
    record = dict(item["settled"])
    record.update(
        unconfirmed_create=True, unconfirmed_id=returned_id, reconcile_mail="pending"
    )
    state["prs"][item["key"]] = record
    save_state(state)


def reconcile_body(key: str, record: dict) -> list[str]:
    if record.get("unconfirmed_id"):
        reason = [
            f"A review-inbox create for {key} ({record.get('title', '')}) returned the id",
            f"{record['unconfirmed_id']!r}, which isn't a RIV identifier, so the issue may exist",
            "in RIV without being recorded. The PR is held until you:",
        ]
    else:
        reason = [
            f"A review-inbox run printed the Linear create for {key}",
            f"({record.get('title', '')}) and died before apply, so the issue",
            "may exist in RIV without being recorded. The PR is held until you:",
        ]
    return [
        *reason,
        f"  python3 ~/gt/plugins/review-inbox/review_inbox.py adopt {key} RIV-N",
        f"  python3 ~/gt/plugins/review-inbox/review_inbox.py retry {key}",
        "Adopt if the issue exists (close any duplicates); retry if it doesn't.",
    ]


def send_reconcile_mails(state: dict) -> None:
    for key, record in state["prs"].items():
        if record.get("reconcile_mail") != "pending":
            continue
        send_mail(
            {
                "to": RECONCILER,
                "subject": f"review-inbox: check RIV for an unrecorded issue for {key}",
                "body": "\n".join(reconcile_body(key, record)),
            }
        )
        record["reconcile_mail"] = "sent"
        save_state(state)


def held_record(state: dict, key: str) -> dict:
    record = state["prs"].get(key)
    if not is_held(record):
        raise ReviewInboxError(f"{key} has no held create")
    return record


def command_adopt(key: str, riv: str) -> str:
    if not re.match(r"^RIV-\d+$", riv):
        raise ReviewInboxError(f"not a RIV identifier: {riv}")
    state = load_state()
    record = held_record(state, key)
    for field in ("unconfirmed_create", "unconfirmed_id", "reconcile_mail"):
        record.pop(field, None)
    record["riv"] = riv
    save_state(state)
    return f"review-inbox: {key} recorded as {riv}"


def command_retry(key: str) -> str:
    state = load_state()
    held_record(state, key)
    del state["prs"][key]
    save_state(state)
    return f"review-inbox: {key} released; the next run files it"


def command_pre_reviewed(target: str) -> str:
    state = load_state()
    matches = [
        record
        for key, record in state["prs"].items()
        if target in (key, record.get("riv")) and record.get("pre_review")
    ]
    if not matches:
        raise ReviewInboxError(f"no tracked PR or issue with a pre-review: {target}")
    for record in matches:
        record["pre_review"] = [
            {**request, "done": True} for request in record["pre_review"]
        ]
    save_state(state)
    recorded = ", ".join(f"{r['key']} ({r.get('riv')})" for r in matches)
    return f"review-inbox: pre-review recorded for {recorded}"


def run_in_progress() -> bool:
    if not RUN_LEASE.exists():
        return False
    age = datetime.now(timezone.utc).timestamp() - RUN_LEASE.stat().st_mtime
    return age < RUN_LEASE_TTL.total_seconds()


def release_run() -> None:
    RUN_LEASE.unlink(missing_ok=True)


def command_check() -> str:
    if run_in_progress():
        return "BUSY"
    release_run()
    state = load_state()
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    hold_abandoned_creates(state)
    # Results left by a failed run must never stand in for this run's calls.
    for leftover in PENDING_DIR.glob("*.json"):
        leftover.unlink()
    mails = 0 if is_dry_run() else send_pending_mails(state, reminders=False)
    if not is_dry_run():
        send_reconcile_mails(state)
    events = planned_events(state)

    if is_dry_run():
        writes = 0
        for item in events:
            for call in item["calls"]:
                log_dry_run(
                    [
                        f"WOULD CALL {call['tool_name']} for {item['key']} ({item['event']})",
                        json.dumps(call["inputs"], indent=2, ensure_ascii=False),
                    ]
                )
                writes += 1
            record = item["settled"]
            if item["event"] == "create":
                record["riv"] = DRY_RUN_ISSUE
            state["prs"][item["key"]] = record
            save_state(state)
        mails = send_pending_mails(state)
        return finish(
            state,
            f"DONE review-inbox: {writes} Linear write(s) and {mails} mail(s) logged to dry-run.log for {len(events)} PR(s)",
            quiet=not events,
        )

    silent = [item for item in events if not item["calls"]]
    for item in silent:
        state["prs"][item["key"]] = item["settled"]
    save_state(state)
    calling = [item for item in events if item["calls"]]
    if not calling:
        mails += send_pending_mails(state)
        return finish(
            state,
            f"DONE review-inbox: no Linear writes; {mails} mail(s) sent, {len(silent)} PR(s) updated",
            quiet=not (mails or silent),
        )

    lines, counter = [], 0
    for item in calling:
        for call in item["calls"]:
            counter += 1
            call["id"] = f"c{counter}"
            payload = {"tool_name": call["tool_name"], "inputs": call["inputs"]}
            lines.append(f"CALL {call['id']} {json.dumps(payload, ensure_ascii=False)}")
    PLAN_FILE.write_text(json.dumps(calling, indent=2, ensure_ascii=False) + "\n")
    RUN_LEASE.write_text(now() + "\n")
    return "\n".join([f"CALLS {counter}", *lines])


def finish(state: dict, summary: str, quiet: bool) -> str:
    state["consecutive_failures"] = 0
    save_state(state)
    return "NOTHING_CHANGED" if quiet else summary


def read_result(raw: str) -> dict:
    """The tool's result, unwrapped from the gateway's {"result": "<json>"}
    envelope when the dog saved it with one."""
    result = json.loads(raw)
    if isinstance(result, dict) and isinstance(result.get("result"), str):
        result = json.loads(result["result"])
    if not isinstance(result, dict):
        raise ReviewInboxError(f"result is not a JSON object: {raw.strip()[:300]!r}")
    return result


def check_result(call: dict, result: dict, riv: str | None) -> None:
    """Raise unless the saved result names the object the call wrote.

    save_issue and save_comment often echo the object as it was before the
    write, so the state, labels and body in a result prove nothing; only the
    identifier of the issue (or the new comment's id) is checked.
    """
    if call["step"] == "create":
        ok = re.match(r"^RIV-\d+$", str(result.get("id", "")))
        returned_id = result.get("id") or result.get("uuid")
        if not ok and returned_id:
            raise UnrecognizedCreate(
                f"{call['id']} ({call['tool_name']}) created something but returned id "
                f"{returned_id!r}, not a RIV identifier; the PR is held, not retried: "
                f"{json.dumps(result)[:300]}",
                str(returned_id),
            )
    elif call["step"] == "comment":
        ok = bool(result.get("id"))
    else:
        ok = result.get("id") == riv
    if not ok:
        raise ReviewInboxError(
            f"{call['id']} ({call['tool_name']}) result is not a success: {json.dumps(result)[:300]}"
        )


def apply_event(state: dict, item: dict) -> str | None:
    """Record each successful call of one event. Returns why it stopped, or None."""
    key = item["key"]
    record = dict(state["prs"].get(key) or {"key": key})
    partial = record.get("partial") or {}
    if partial.get("event") != item["event"]:
        partial = {"event": item["event"], "done": []}
    for call in item["calls"]:
        saved = PENDING_DIR / f"{call['id']}.json"
        if not saved.exists():
            return f"{call['id']} ({call['tool_name']} for {key}) has no saved result"
        try:
            result = read_result(saved.read_text())
            check_result(call, result, record.get("riv"))
        except UnrecognizedCreate as error:
            hold_unconfirmed_create(state, item, error.returned_id)
            return str(error)
        except (ValueError, ReviewInboxError) as error:
            return str(error)
        if call["step"] == "create":
            record.update(riv=result["id"], riv_url=result.get("url"))
        partial["done"] = [*partial["done"], call["step"]]
        record["partial"] = partial
        state["prs"][key] = record
        save_state(state)
    settled = dict(item["settled"])
    for field in ("riv", "riv_url"):
        if field in record:
            settled[field] = record[field]
    state["prs"][key] = settled
    save_state(state)
    return None


def command_apply(reason: str) -> str:
    if not PLAN_FILE.exists():
        raise ReviewInboxError("apply ran without a plan; run check first")
    state = load_state()
    plan = json.loads(PLAN_FILE.read_text())
    release_run()
    problems = [p for p in (apply_event(state, item) for item in plan) if p]
    mails = send_pending_mails(state)
    send_reconcile_mails(state)
    for leftover in PENDING_DIR.glob("*.json"):
        leftover.unlink()
    done = len(plan) - len(problems)
    if problems:
        detail = "; ".join(filter(None, [reason, *problems]))
        raise ReviewInboxError(
            f"{len(problems)} of {len(plan)} PR(s) not written, retrying next run: {detail}"
        )
    state["consecutive_failures"] = 0
    save_state(state)
    return f"review-inbox: {done} PR(s) written to RIV, {mails} mail(s) sent"


def command_fail(reason: str) -> str:
    # A reported failure is not an abandoned run; its plan must not be held.
    PLAN_FILE.unlink(missing_ok=True)
    release_run()
    state = load_state()
    state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
    save_state(state)
    failures = state["consecutive_failures"]
    if failures == ESCALATE_AFTER_FAILURES:
        escalate(reason)
        return f"review-inbox: failure {failures} in a row, escalated: {reason}"
    return f"review-inbox: failure {failures} in a row: {reason}"


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    reason = " ".join(argv[2:])
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if command == "check":
                print(command_check())
            elif command == "apply":
                print(command_apply(reason))
            elif command == "fail":
                print(command_fail(reason or "unspecified"))
            elif command == "adopt" and len(argv) == 4:
                print(command_adopt(argv[2], argv[3]))
            elif command == "pre-reviewed" and len(argv) == 3:
                print(command_pre_reviewed(argv[2]))
            elif command == "retry" and len(argv) == 3:
                print(command_retry(argv[2]))
            else:
                print(__doc__, file=sys.stderr)
                return 2
        except Exception as error:
            if command == "fail":
                raise
            print(f"review-inbox {command} failed: {error}", file=sys.stderr)
            print(command_fail(f"{command}: {error}"), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
