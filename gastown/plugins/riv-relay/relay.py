#!/usr/bin/env python3
"""Relay River's Linear comments on team RIV to Gas Town agents via gt mail.

A comment is for an agent only when it starts with "phagey:" or an @crew
mention. Nothing else is relayed: agents post, close issues, clear labels and
tick boxes as River's user, unsigned, so nothing else can be attributed to her.

The riv-relay dog reads Linear through the Arcade gateway (only an LLM session
can call it) and hands what it read to this script, which owns every decision:
what changed, what to relay, who receives it, and what state to keep.

    relay.py listing         Prints the Linear.list_issues inputs for this
                             run's RIV listing.
    relay.py check           stdin: one "<identifier> <updatedAt> <uuid>" line
                             per RIV issue. Prints NOTHING_CHANGED, or
                             FETCH <identifier>... followed by the inputs of
                             every read to make (ISSUES, ISSUE, COMMENTS lines).
    relay.py relay           Reads each fetched issue's snapshot (the ISSUES
                             pages in pending/issues-<n>.json, the get_issue
                             result in pending/<identifier>.json and every
                             list_comments page in
                             pending/<identifier>.comments-<n>.json), then logs
                             (dry run) or sends the mails.
    relay.py fail <reason>   Records a failed run; escalates on the 5th in a row.

Delivery is off until the file DELIVER exists in the runtime directory; until
then every mail is appended to dry-run.log instead of being sent.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RUNTIME_DIR = Path(
    os.environ.get("RIV_RELAY_HOME", Path.home() / "gt/.runtime/riv-relay")
)
STATE_FILE = RUNTIME_DIR / "state.json"
PENDING_DIR = RUNTIME_DIR / "pending"
LISTING_FILE = PENDING_DIR / "listing.txt"
# The issues this run was asked to fetch. Anything else that changed waits.
BATCH_FILE = PENDING_DIR / "batch.txt"
# A dog copies each fetched issue into a snapshot by hand, so one run can
# only take a few. A backlog drains over several runs.
DEFAULT_MAX_FETCH = 6
DRY_RUN_LOG = RUNTIME_DIR / "dry-run.log"
DELIVER_FLAG = RUNTIME_DIR / "DELIVER"
LOCK_FILE = RUNTIME_DIR / "relay.lock"
# A run spans check → the dog's fetches → relay, so it holds a lease across all
# three. Without it, a second dog's check wipes the first dog's snapshots.
RUN_LEASE = RUNTIME_DIR / "run.lease"
GT = os.environ.get("RIV_RELAY_GT", "gt")
# The Gas Town root. A recipient is deliverable only if its agent directory
# exists here; labels can name agents outside the town, such as a Slack bot.
TOWN = Path(os.environ.get("RIV_RELAY_TOWN", Path.home() / "gt"))

# Agents post to Linear as River's user, so authorship can't separate them from
# River. Until 2026-12-01 every agent post was signed with this marker (Linear
# stores the leading "~" escaped). Agents stopped signing then, by direction
# from the CEO, so this only recognizes older posts. AGENT_PREFIX below is what
# keeps newer agent posts from reading as River's instructions.
AGENT_SIGNATURE = "Δ Delta"
KNOWN_CREW = ("phagey", "gigi")
# phagey is chief of staff over the crew (RIV-199 Q10), so it takes what no
# label or footer assigns to another agent.
DEFAULT_RECIPIENT = "monorepo/crew/phagey"
CURSOR_OVERLAP = timedelta(minutes=5)
# A relay this long after River wrote is flagged, because outages (spend caps,
# expired auth, failed snapshots) can hold comments back for days and a stale
# "go" acted on as if new would redo work.
LATE_AFTER = timedelta(hours=1)
ESCALATE_AFTER_FAILURES = 5
# Longer than any run takes; a lease this old belongs to a run that died.
RUN_LEASE_TTL = timedelta(minutes=20)
EPOCH = "1970-01-01T00:00:00.000Z"
# The gateway caches reads with byte-identical arguments (for at least a
# minute), so every read varies an argument by run start without changing what
# it returns. The listing reaches back a year, which still covers all of RIV
# (started October 2026).
LISTING_LOOKBACK = timedelta(days=365)
LISTING_FIELDS = ["id", "uuid", "updatedAt"]
ISSUE_FIELDS = ["id", "uuid", "updatedAt", "title", "url", "status", "labels"]

MENTION = re.compile(r"(?<![\w@])@(" + "|".join(KNOWN_CREW) + r")\b", re.IGNORECASE)
# River's decision (RIV-199 Q11): a comment is for an agent only when it opens
# with "phagey:" or an @crew mention. Agents post as River's user, unsigned, so
# nothing else tells River's instructions apart from agents' own posts.
AGENT_PREFIX = re.compile(
    r"\s*(?:phagey:|@(?:" + "|".join(KNOWN_CREW) + r")\b)", re.IGNORECASE
)
AGENT_LABEL = re.compile(r"^agent:([\w-]+)$")
AGENT_FOOTER = re.compile(r"^\s*Agent:\s*`?([\w-]+/crew/[\w-]+)`?\s*$", re.MULTILINE)
BEAD_FOOTER = re.compile(r"^\s*Bead:\s*`?(mo-[\w.-]+)`?", re.MULTILINE)
# list_comments renders one unedited comment differently from read to read: an
# issue mention as plain "PLT-4684" or as a markdown link to the issue, bullets
# as "*" or "-", characters escaped or not. A body compared across reads drops
# all three. Other links keep their target, so a corrected URL is an edit.
ISSUE_MENTION_LINK = re.compile(
    r"\[([^\]]*)\]\(https://linear\.app/[\w-]+/issue/[^)\s]*\)"
)
MARKDOWN_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!~>|])")
BULLET = re.compile(r"^(\s*)[*+-](?=\s)", re.MULTILINE)


class RelayError(Exception):
    pass


def parse_time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def format_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def now() -> datetime:
    return datetime.now(timezone.utc)


def gateway_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_minute(start: datetime) -> int:
    return int(start.timestamp()) // 60


def comments_limit(start: datetime) -> int:
    """25 to 35, different for runs a minute apart. Small pages keep a long
    thread's page from outgrowing what the gateway returns inline."""
    return 35 - run_minute(start) % 11


def bound_offset(start: datetime) -> timedelta:
    """1 second to 24 minutes, different for runs a minute apart."""
    return timedelta(seconds=1 + run_minute(start) % 1440)


def listing_inputs(start: datetime) -> dict:
    return {
        "team": "RIV",
        "updatedAt": gateway_time(start - LISTING_LOOKBACK),
        "fields": LISTING_FIELDS,
        "limit": 50,
    }


def fetch_reads(
    batch: list[str], listing: dict, uuids: dict, start: datetime
) -> list[str]:
    """The reads for one run's batch, each with inputs no other run repeats.

    Title, status and labels come from list_issues (its updatedAt bound sits
    just before the oldest change, so every batch issue is in it). get_issue
    is still needed for the full description, which list_issues truncates; its
    only argument alternates between the identifier and the UUID.
    """
    oldest = min(parse_time(listing[ident]) for ident in batch)
    issues = {
        "team": "RIV",
        "updatedAt": gateway_time(oldest - bound_offset(start)),
        "fields": ISSUE_FIELDS,
        "limit": 50,
    }
    lines = [f"ISSUES {json.dumps(issues)}"]
    for ident in batch:
        by_uuid = run_minute(start) % 2 and uuids.get(ident)
        issue_id = uuids[ident] if by_uuid else ident
        comments = {"issueId": ident, "limit": comments_limit(start)}
        lines.append(f"ISSUE {ident} {json.dumps({'id': issue_id})}")
        lines.append(f"COMMENTS {ident} {json.dumps(comments)}")
    return lines


def lateness(created_at: str) -> str | None:
    """How late a relay is, like "25h" or "4d", or None if it's within LATE_AFTER."""
    delay = now() - parse_time(created_at)
    if delay < LATE_AFTER:
        return None
    hours = int(delay.total_seconds() // 3600)
    return f"{hours // 24}d" if hours >= 48 else f"{hours}h"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_dry_run() -> bool:
    return not DELIVER_FLAG.exists()


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    # A fresh dry run replays all history so it can be checked against what
    # actually happened; fresh delivery starts from now so nothing old is sent.
    start = EPOCH if is_dry_run() else format_time(datetime.now(timezone.utc))
    return {"cursor": start, "consecutive_failures": 0, "issues": {}}


def save_state(state: dict) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    partial = STATE_FILE.with_suffix(".tmp")
    partial.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    partial.replace(STATE_FILE)


def is_agent_post(body: str) -> bool:
    return AGENT_SIGNATURE in body


def addresses_an_agent(body: str) -> bool:
    return AGENT_PREFIX.match(body) is not None


def comparable_body(body: str) -> str:
    """The body without what list_comments renders inconsistently."""
    text = MARKDOWN_ESCAPE.sub(r"\1", body)
    text = ISSUE_MENTION_LINK.sub(r"\1", text)
    text = BULLET.sub(r"\1-", text)
    return " ".join(text.split())


def comment_key(comment: dict) -> str:
    """The comment's updatedAt, when the read has it, and a digest of its body
    minus what renders inconsistently: "updated:<updatedAt> body:<digest>", or
    "body:<digest>" alone."""
    body = f"body:{digest(comparable_body(comment.get('body', '')))}"
    edited_at = comment.get("updated_at")
    return f"updated:{edited_at} {body}" if edited_at else body


def key_parts(key: str) -> dict:
    return dict(part.split(":", 1) for part in key.split())


def river_edited(known: str, comment: dict, previous: dict | None) -> bool:
    """True when River edited the comment since the read that stored known.

    The body has to differ. So does updatedAt, when both reads have it: Linear
    moves it on every edit, and the body alone can't be trusted, since the
    same unedited body comes back rendered differently across reads. Neither
    alone is enough, because updatedAt may also move for things that aren't
    edits, such as resolving the thread. A read that gains or loses updatedAt
    can't show an edit, so it only replaces the key.
    """
    if is_legacy_key(known):
        changed = known != digest(comment.get("body", ""))
        return changed and edited_since_read(comment, previous)
    before, after = key_parts(known), key_parts(comment_key(comment))
    if before["body"] == after["body"]:
        return False
    if "updated" in before and "updated" in after:
        return before["updated"] != after["updated"]
    return "updated" not in before and "updated" not in after


def is_legacy_key(key: str) -> bool:
    """True for a key stored before keys named their parts: a digest of the
    body as one read rendered it, or the edit time the old Linear.GetIssue
    gave. Such a key is replaced without mail unless the comment was edited
    after the last read, or the first read after the switch would relay every
    stored comment as an edit."""
    return not key.startswith(("updated:", "body:"))


def edited_since_read(comment: dict, previous: dict | None) -> bool:
    """True when the comment's updatedAt is later than the issue's updatedAt at
    the relay's last read, so River edited it after that read."""
    edited_at = comment.get("updated_at")
    last_read = previous and previous.get("updated_at")
    return bool(edited_at and last_read) and parse_time(edited_at) > parse_time(
        last_read
    )


def label_names(issue: dict) -> list[str]:
    return [
        label["name"] if isinstance(label, dict) else label
        for label in issue.get("labels") or []
    ]


def route(issue: dict, comment_body: str) -> tuple[str, str]:
    """Pick the recipient, first match wins. Returns (address, reason)."""
    mention = MENTION.search(comment_body)
    name = mention.group(1).lower() if mention else None
    address = crew_address(name) if name else None
    if address:
        return address, f"@{name} in the comment"
    for label in label_names(issue):
        match = AGENT_LABEL.match(label)
        address = crew_address(match.group(1)) if match else None
        if address:
            return address, f"label {label}"
    footer = AGENT_FOOTER.search(issue.get("description") or "")
    if footer and is_town_agent(footer.group(1)):
        return footer.group(1), "Agent: footer in the description"
    return DEFAULT_RECIPIENT, "default recipient"


def crew_address(name: str) -> str | None:
    """The crew member's address: monorepo if they're there, else the one rig
    that has them. None when no rig has them, or when several do, because the
    name alone can't say which; the footer or the default decides then."""
    if is_town_agent(f"monorepo/crew/{name}"):
        return f"monorepo/crew/{name}"
    others = sorted(TOWN.glob(f"*/crew/{name}"))
    return str(others[0].relative_to(TOWN)) if len(others) == 1 else None


def is_town_agent(address: str) -> bool:
    """True when gt mail can deliver to the address. An unknown recipient fails
    the send, and one failed send stalls the whole relay."""
    return (TOWN / address).is_dir()


def one_line(text: str, limit: int = 60) -> str:
    return " ".join(text.split())[:limit]


def comment_url(issue: dict, comment_id: str) -> str:
    return f"{issue['url']}#comment-{comment_id[:8]}"


def build_mail(issue: dict, event: dict) -> dict:
    ident = issue["identifier"]
    comment = event["comment"]
    address, reason = route(issue, comment["body"])
    bead = BEAD_FOOTER.search(issue.get("description") or "")
    is_edit = event["kind"] == "edit"

    verb = "edited a comment" if is_edit else "commented"
    # Lateness counts from when River wrote the comment, which says nothing
    # about when she edited it.
    late = None if is_edit else lateness(comment["created_at"])
    marker = f" ({late} late)" if late else ""
    subject = f"[{ident}] River {verb}{marker}: {one_line(comment['body'])}"
    lead = [f"River {verb} on {ident}: {issue['title']}"]
    if late:
        lead.append(
            f"Late: River wrote this at {comment['created_at']}, {late} before this relay. "
            "It may already be handled; check the issue before acting."
        )
    if is_edit:
        lead.append(
            "The comment changed after the relay's last read of it; "
            "check the comment on Linear before acting."
        )
    lead += [comment_url(issue, comment["id"]), "", comment["body"]]

    footer = [
        "",
        "---",
        f"Issue: {ident} ({issue['state']['name']}) {issue['url']}",
        f"Comment ID: {comment['id']}",
        f"Parent comment ID: {comment.get('parent_id') or 'none'}",
        f"Bead: {bead.group(1) if bead else 'none'}",
        f"Routed to {address} by {reason}.",
        "Relayed by the riv-relay plugin. Answer River on Linear, not by replying to this mail.",
    ]
    return {"to": address, "subject": subject, "body": "\n".join(lead + footer)}


def diff_issue(
    issue: dict, previous: dict | None, cursor: str
) -> tuple[list[dict], dict]:
    """Compare a fetched issue's comments with its stored record.

    Returns the comments to relay, in order, and the record to store once every
    one has been relayed. Each event carries the comment key it settles, so
    state can be committed one successful send at a time.

    Label, state and description changes are never relayed: agents make them
    under River's account, so none of them can be attributed to her.
    """
    first_sight = previous is None
    record = {
        "comments": dict(previous["comments"]) if previous else {},
        "thread_root": previous.get("thread_root") if previous else None,
        "updated_at": issue["updated_at"],
    }
    events = []
    for comment in sorted(issue.get("comments") or [], key=lambda c: c["created_at"]):
        key = comment_key(comment)
        known = record["comments"].get(comment["id"])
        if known == key:
            continue
        silent = (
            (known is not None and not river_edited(known, comment, previous))
            or is_agent_post(comment["body"])
            or not addresses_an_agent(comment["body"])
            or (known is None and first_sight and comment["created_at"] <= cursor)
        )
        if silent:
            record["comments"][comment["id"]] = key
            continue
        kind = "comment" if known is None else "edit"
        events.append({"kind": kind, "comment": comment, "key": key})
    return events, record


def settle(record: dict, event: dict) -> None:
    record["comments"][event["comment"]["id"]] = event["key"]


def run_gt(args: list[str], stdin: str | None = None) -> str:
    result = subprocess.run([GT, *args], input=stdin, capture_output=True, text=True)
    if result.returncode != 0:
        raise RelayError(
            f"gt {' '.join(args[:2])} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


def find_sent_message_id(mail: dict) -> str | None:
    inbox = json.loads(run_gt(["mail", "inbox", mail["to"], "--json"]) or "[]")
    matches = [m for m in inbox if m.get("subject") == mail["subject"]]
    return (
        max(matches, key=lambda m: m.get("timestamp") or "")["id"] if matches else None
    )


def deliver(mail: dict, thread_root: str | None) -> str:
    """Log or send one mail. Returns the thread root to keep for the issue."""
    if is_dry_run():
        with DRY_RUN_LOG.open("a") as log:
            stamp = format_time(datetime.now(timezone.utc))
            log.write(
                f"=== {stamp} WOULD SEND to {mail['to']}\nSubject: {mail['subject']}\n{mail['body']}\n\n"
            )
        return thread_root or "dry-run"
    args = ["mail", "send", mail["to"], "-s", mail["subject"], "--stdin"]
    # Roots recorded during a dry run are placeholders, not message IDs.
    real_root = thread_root if thread_root and thread_root != "dry-run" else None
    if real_root:
        args += ["--reply-to", real_root]
    run_gt(args, stdin=mail["body"])
    return real_root or find_sent_message_id(mail)


def end_failure_streak(state: dict) -> None:
    state["consecutive_failures"] = 0
    state["escalated"] = False


def escalate(reason: str, failures: int) -> None:
    title = f"riv-relay failed {failures} runs in a row"
    run_gt(
        [
            "escalate",
            title,
            "--severity",
            "medium",
            "--source",
            "plugin:riv-relay",
            "--fingerprint",
            "riv-relay",
            "--reason",
            reason,
        ]
    )


def max_fetch() -> int:
    return max(1, int(os.environ.get("RIV_RELAY_MAX_FETCH", DEFAULT_MAX_FETCH)))


def needs_fetch(issues: dict, ident: str, updated_at: str) -> bool:
    known = issues.get(ident)
    return known is None or known["updated_at"] != updated_at


def in_progress(record: dict, previous: dict | None) -> dict:
    """The record to store while an issue's events are still being relayed.

    It keeps the previous updated_at, so a failed send leaves the issue looking
    unread and the unsent comments are found again next run.
    """
    progress = dict(record, comments=dict(record["comments"]))
    progress["updated_at"] = previous["updated_at"] if previous else None
    return progress


def run_in_progress() -> bool:
    if not RUN_LEASE.exists():
        return False
    age = datetime.now(timezone.utc).timestamp() - RUN_LEASE.stat().st_mtime
    return age < RUN_LEASE_TTL.total_seconds()


def release_run() -> None:
    RUN_LEASE.unlink(missing_ok=True)


def command_listing() -> str:
    return json.dumps(listing_inputs(now()))


def command_check(lines: list[str]) -> str:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if run_in_progress():
            return "BUSY"
        RUN_LEASE.write_text(format_time(datetime.now(timezone.utc)))
    try:
        answer = check_listing(lines)
    except Exception:
        release_run()
        raise
    if answer == "NOTHING_CHANGED":
        release_run()
    return answer


def check_listing(lines: list[str]) -> str:
    state = load_state()
    listing, uuids = {}, {}
    for line in lines:
        fields = line.split()
        if len(fields) < 2:
            continue
        parse_time(fields[1])
        listing[fields[0]] = fields[1]
        if len(fields) > 2:
            uuids[fields[0]] = fields[2]
    if not listing:
        raise RelayError(
            "check got no '<identifier> <updated_at>' lines; the Linear read returned nothing usable"
        )

    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    # A snapshot left by a failed run must never stand in for this run's read.
    for leftover in PENDING_DIR.glob("*.json"):
        leftover.unlink()
    LISTING_FILE.write_text(
        "".join(f"{ident} {stamp}\n" for ident, stamp in listing.items())
    )
    # Newest change first: list_issues returns newest first, so the ISSUES read
    # (bounded by the batch's oldest change) then covers only the batch and not
    # the whole backlog behind it.
    changed = sorted(
        (
            (parse_time(stamp), ident)
            for ident, stamp in listing.items()
            if needs_fetch(state["issues"], ident, stamp)
        ),
        reverse=True,
    )
    batch = [ident for _, ident in changed[: max_fetch()]]
    if batch:
        BATCH_FILE.write_text(" ".join(batch))
        reads = fetch_reads(batch, listing, uuids, now())
        return "\n".join(["FETCH " + " ".join(batch), *reads])
    LISTING_FILE.unlink()
    end_failure_streak(state)
    save_state(state)
    return "NOTHING_CHANGED"


def read_result(path: Path) -> dict:
    """A saved tool result, unwrapped from the gateway's {"result": "<json>"}
    envelope when the dog kept it."""
    result = json.loads(path.read_text())
    if isinstance(result, dict) and isinstance(result.get("result"), str):
        result = json.loads(result["result"])
    if not isinstance(result, dict):
        raise RelayError(f"{path.name} is not a JSON object")
    return result


def comment_pages(ident: str) -> list[Path]:
    pages = PENDING_DIR.glob(f"{ident}.comments-*.json")
    return sorted(pages, key=lambda page: int(page.stem.rsplit("-", 1)[1]))


def listed_issue(ident: str) -> dict:
    """The issue as this run's ISSUES list_issues read returned it."""
    for page in PENDING_DIR.glob("issues-*.json"):
        result = read_result(page)
        if not isinstance(result.get("issues"), list):
            raise RelayError(f"{page.name} has no issues list")
        for found in result["issues"]:
            if found.get("id") == ident:
                return found
    raise RelayError(f"check asked for {ident} but no issues-<n>.json lists it")


def read_snapshot(ident: str) -> dict:
    """The issue and all its comments, in the shape the rest of relay.py uses.

    Everything but the description comes from list_issues and list_comments,
    whose arguments vary per run; get_issue's may repeat, so its result can be
    a cached copy.
    """
    snapshot = PENDING_DIR / f"{ident}.json"
    if not snapshot.exists():
        raise RelayError(f"check asked for {ident} but {snapshot} was not written")
    pages = comment_pages(ident)
    if not pages:
        raise RelayError(
            f"check asked for {ident} but no {ident}.comments-<n>.json was written"
        )
    comments = []
    for page in pages:
        result = read_result(page)
        if not isinstance(result.get("comments"), list):
            raise RelayError(f"{page.name} has no comments list")
        comments += result["comments"]
    if result.get("hasNextPage"):
        raise RelayError(f"{pages[-1].name} says more comments remain unread")
    found = listed_issue(ident)
    description = read_result(snapshot).get("description") or ""
    try:
        return {
            "identifier": found["id"],
            "title": found["title"],
            "url": found["url"],
            "updated_at": found["updatedAt"],
            "state": {"name": found.get("status") or "unknown"},
            "labels": found.get("labels") or [],
            "description": description,
            "comments": [
                {
                    "id": comment["id"],
                    "body": comment.get("body") or "",
                    "created_at": comment["createdAt"],
                    "updated_at": comment.get("updatedAt"),
                    "parent_id": comment.get("parentId"),
                }
                for comment in comments
            ],
        }
    except KeyError as missing:
        raise RelayError(f"{ident} snapshot has no {missing} field") from None


def command_relay() -> str:
    if not LISTING_FILE.exists():
        raise RelayError("relay ran without a listing; run check first")
    with LOCK_FILE.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load_state()
        listing = dict(
            line.split()
            for line in LISTING_FILE.read_text().splitlines()
            if line.strip()
        )
        issues = state["issues"]
        # Every issue in a run is judged against the cursor the run started with.
        cursor = state["cursor"]
        batch = set(BATCH_FILE.read_text().split()) if BATCH_FILE.exists() else None
        deferred = False
        sent = 0
        for ident, updated_at in listing.items():
            if not needs_fetch(issues, ident, updated_at):
                continue
            if batch is not None and ident not in batch:
                deferred = True
                continue
            issue = read_snapshot(ident)
            previous = issues.get(ident)
            events, record = diff_issue(issue, previous, cursor)
            progress = in_progress(record, previous)
            for event in events:
                progress["thread_root"] = deliver(
                    build_mail(issue, event), progress.get("thread_root")
                )
                settle(progress, event)
                settle(record, event)
                issues[ident] = progress
                save_state(state)
                sent += 1
            record["thread_root"] = progress.get("thread_root")
            issues[ident] = record
            save_state(state)
            (PENDING_DIR / f"{ident}.json").unlink()
            for page in comment_pages(ident):
                page.unlink()
        # A deferred issue is read in a later run against this same cursor, so a
        # new issue's recent comments aren't mistaken for history.
        if not deferred:
            newest = max(parse_time(stamp) for stamp in listing.values())
            state["cursor"] = max(cursor, format_time(newest - CURSOR_OVERLAP))
        LISTING_FILE.unlink()
        BATCH_FILE.unlink(missing_ok=True)
        for page in PENDING_DIR.glob("issues-*.json"):
            page.unlink()
        end_failure_streak(state)
        save_state(state)
        release_run()
    mode = "logged to dry-run.log" if is_dry_run() else "sent"
    return f"riv-relay: {sent} mail(s) {mode} from {len(listing)} RIV issue(s)"


def command_fail(reason: str) -> str:
    release_run()
    state = load_state()
    state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
    save_state(state)
    failures = state["consecutive_failures"]
    # ">=" with a per-streak flag, not "==": the outage being escalated can take
    # gt down too, and an equality check that loses its one escalation would
    # leave the rest of the streak silent. Flagged only once escalate succeeds.
    if failures >= ESCALATE_AFTER_FAILURES and not state.get("escalated", False):
        escalate(reason, failures)
        state["escalated"] = True
        save_state(state)
        return f"riv-relay: failure {failures} in a row, escalated: {reason}"
    return f"riv-relay: failure {failures} in a row: {reason}"


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    try:
        if command == "listing":
            print(command_listing())
        elif command == "check":
            print(command_check(sys.stdin.read().splitlines()))
        elif command == "relay":
            print(command_relay())
        elif command == "fail":
            print(command_fail(" ".join(argv[2:]) or "unspecified"))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Exception as error:
        if command == "fail":
            raise
        print(f"riv-relay {command} failed: {error}", file=sys.stderr)
        print(command_fail(f"{command}: {error}"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
