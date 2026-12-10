#!/usr/bin/env python3
"""Check for anything that needs phagey's judgement, and wake phagey once if so.

The phagey-sweep dog reads Linear through the Arcade gateway (only an LLM
session can call it) and hands the raw JSON to this script, which owns every
decision: which comments count, what GitHub and the machine say, what has
already been reported, and who gets mailed.

    sweep.py begin             Takes the run lease. Prints BUSY, or
                               CURSOR <iso> then one LIST <feed> <inputs> line
                               per feed: the list_issues inputs to use.
    sweep.py ingest <feed>     stdin: one raw Linear.list_issues result. feed is
                               "plt" (team PLT), "assigned" or "created" (issues
                               assigned to or created by River). Once per page.
    sweep.py plan              Prints FETCH <identifier>... (the issues whose
                               comments to read) then one COMMENTS <identifier>
                               <inputs> line each, or NOTHING_TO_FETCH.
    sweep.py comments <ident>  stdin: one raw Linear.list_comments result for
                               an issue plan named. Once per page.
    sweep.py run               Filters, checks GitHub and health, then mails
                               phagey one digest (or logs it in a dry run).
    sweep.py fail <reason>     Records a failed run; mails phagey on the 3rd in a row.

Delivery is off until the file DELIVER exists in the runtime directory; until
then every mail is appended to dry-run.log instead of being sent.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RUNTIME_DIR = Path(
    os.environ.get("PHAGEY_SWEEP_HOME", Path.home() / "gt/.runtime/phagey-sweep")
)
STATE_FILE = RUNTIME_DIR / "state.json"
PENDING_DIR = RUNTIME_DIR / "pending"
DRY_RUN_LOG = RUNTIME_DIR / "dry-run.log"
DELIVER_FLAG = RUNTIME_DIR / "DELIVER"
LOCK_FILE = RUNTIME_DIR / "sweep.lock"
# A run spans begin, the dog's reads and run, so it holds a lease across all of
# them. Without it a second dog's begin would wipe the first dog's pages.
RUN_LEASE = RUNTIME_DIR / "run.lease"
RUN_LEASE_TTL = timedelta(minutes=20)
PLAN_FILE = PENDING_DIR / "plan.json"
COMMENTS_DIR = PENDING_DIR / "comments"

TOWN = Path(os.environ.get("PHAGEY_SWEEP_TOWN", Path.home() / "gt"))
GT = os.environ.get("PHAGEY_SWEEP_GT", "gt")
TOOLS = Path.home() / ".local/share/phagey-tools"
GH_SCRIPT = os.environ.get("PHAGEY_SWEEP_GH_SCRIPT", TOOLS / "gh-phagey-mentions.sh")
DELEGATES_SCRIPT = os.environ.get(
    "PHAGEY_SWEEP_DELEGATES_SCRIPT", TOOLS / "check-delegates.sh"
)
GH_TIMEOUT_SECONDS = 90
DELEGATES_TIMEOUT_SECONDS = 150
DISK_PATH = os.environ.get("PHAGEY_SWEEP_DISK_PATH", "/System/Volumes/Data")

PHAGEY = "monorepo/crew/phagey"
# Linear has no cross-team "recent comments" read, so the sweep lists issues
# updated since the cursor and reads their comments: team PLT, plus issues
# assigned to or created by River on any other team (the handle feeds).
FEEDS = ("plt", "assigned", "created")
# River's Linear user id. Agents post under her account too; the prefix rule
# below is what separates her instructions from their posts.
RIVER_LINEAR_ID = "abe159f5-c8a6-47fd-8d84-f9ee12fe4a02"
# A dog reads each issue's comments with one call per page, so a run reads at
# most this many issues; the digest says when more were left unread.
DEFAULT_MAX_FETCH = 15
# The gateway caches reads with byte-identical arguments (for at least a
# minute), and the cursor holds still while reads fail, so every read varies an
# argument by run start. Each listing reaches back a little before the cursor
# (plan still filters by the true cursor) and list_comments varies its limit.
LISTING_FIELDS = ["id", "updatedAt", "url"]
# Handle used in River's requests to phagey; the gh script matches it the same way.
HANDLE = "phagey:"
KNOWN_CREW = ("phagey", "gigi")
# River's decision (RIV-199 Q11): a comment is for an agent only when it opens
# with "phagey:" or an @crew mention. Agents post as River's user, unsigned, so
# nothing else tells River's instructions apart from agents' own posts.
AGENT_PREFIX = re.compile(
    r"\s*(?:" + re.escape(HANDLE) + r"|@(?:" + "|".join(KNOWN_CREW) + r")\b)",
    re.IGNORECASE,
)
# Agents post under River's account, so authorship can't separate them from
# River. Until 2026-12-01 every agent post was signed with this marker (Linear
# stores the leading "~" escaped, which the substring covers). Agents stopped
# signing then, so this only recognizes older posts.
AGENT_SIGNATURE = "Δ Delta"
# riv-relay already relays River's comments on these teams.
RELAYED_TEAMS = ("RIV",)
# The plt feed reads this team, so the handle feeds skip it.
PLT_TEAM = "PLT"

# A fresh state looks back a day, so the first dry run has something to show.
INITIAL_LOOKBACK = timedelta(days=1)
# Re-read a little before the last run so a comment Linear was slow to surface
# is still found; the seen set stops it being reported twice.
CURSOR_OVERLAP = timedelta(minutes=5)
SEEN_RETENTION = timedelta(days=7)
# A health problem is mailed when it appears, and again if it outlasts this.
HEALTH_REMIND_AFTER = timedelta(hours=6)
FAIL_MAIL_AT = 3
# An issue the cap or a page limit left unread is carried to the next run; only
# one still unread after this many runs is mailed (and then dropped).
UNREAD_REPORT_AFTER_RUNS = 3
EXCERPT_CHARS = 300
DEFAULT_MIN_DISK_GIB = 60


class SweepError(Exception):
    pass


def now() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def format_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def is_dry_run() -> bool:
    return not DELIVER_FLAG.exists()


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {
        "cursor": format_time(now() - INITIAL_LOOKBACK),
        "consecutive_failures": 0,
        "seen": {},
        "health_reported": {},
        "unread": {},
    }


def save_state(state: dict) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    partial = STATE_FILE.with_suffix(".tmp")
    partial.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    partial.replace(STATE_FILE)


def run_in_progress() -> bool:
    if not RUN_LEASE.exists():
        return False
    age = datetime.now(timezone.utc).timestamp() - RUN_LEASE.stat().st_mtime
    return age < RUN_LEASE_TTL.total_seconds()


def release_run() -> None:
    RUN_LEASE.unlink(missing_ok=True)


def excerpt(text: str) -> str:
    return " ".join(text.split())[:EXCERPT_CHARS]


# ---- Linear ----------------------------------------------------------------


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


def listing_reads(cursor: str, start: datetime) -> list[str]:
    bound = gateway_time(parse_time(cursor) - bound_offset(start))
    filters = {
        "plt": {"team": PLT_TEAM},
        "assigned": {"assignee": river_id()},
        "created": {"creator": river_id()},
    }
    return [
        f"LIST {feed} "
        + json.dumps(
            {**filters[feed], "updatedAt": bound, "fields": LISTING_FIELDS, "limit": 50}
        )
        for feed in FEEDS
    ]


def run_start() -> datetime:
    if not RUN_LEASE.exists():
        raise SweepError("no run lease; run begin first")
    return parse_time(RUN_LEASE.read_text().strip())


def river_id() -> str:
    return os.environ.get("PHAGEY_SWEEP_RIVER_ID", RIVER_LINEAR_ID)


def max_fetch() -> int:
    return max(1, int(os.environ.get("PHAGEY_SWEEP_MAX_FETCH", DEFAULT_MAX_FETCH)))


def is_agent_post(body: str) -> bool:
    return AGENT_SIGNATURE in body


def addresses_an_agent(body: str) -> bool:
    return AGENT_PREFIX.match(body) is not None


def team_of(identifier: str) -> str:
    return identifier.split("-")[0]


def parse_result(raw: str, what: str) -> dict:
    """A raw tool result, unwrapped from the gateway's {"result": "<json>"}
    envelope when the dog kept it."""
    try:
        result = json.loads(raw)
        if isinstance(result, dict) and isinstance(result.get("result"), str):
            result = json.loads(result["result"])
    except json.JSONDecodeError:
        raise SweepError(f"{what} did not return JSON: {raw.strip()[:200]!r}") from None
    if not isinstance(result, dict):
        raise SweepError(f"{what} did not return a JSON object: {raw.strip()[:200]!r}")
    return result


def comment_item(comment: dict, issue: dict) -> dict:
    url = issue.get("url")
    return {
        "key": f"linear:{comment['id']}",
        "source": f"Linear {team_of(issue['id'])}",
        "ref": issue["id"],
        "url": f"{url}#comment-{comment['id'][:8]}" if url else "n/a",
        "author": (comment.get("author") or {}).get("name") or "River",
        "created_at": comment["createdAt"],
        "text": excerpt(comment["body"]),
    }


def linear_items(plan: dict, river: str) -> list[dict]:
    """River's comments addressed to an agent, created after each issue's own
    cursor (an issue carried over from an earlier run keeps that run's cursor).

    A comment counts only when it starts with "phagey:" or an @crew mention,
    and River is known by her Linear user id (comments carry no email).
    """
    items: dict[str, dict] = {}
    for issue in plan["fetch"]:
        after = parse_time(issue["after"])
        for page in comment_pages(issue["id"]):
            for comment in page["comments"]:
                body = comment.get("body") or ""
                if (comment.get("author") or {}).get("id") != river:
                    continue
                if is_agent_post(body) or not addresses_an_agent(body):
                    continue
                if parse_time(comment["createdAt"]) <= after:
                    continue
                item = comment_item(comment, issue)
                items.setdefault(item["key"], item)
    return list(items.values())


def read_listing() -> dict[str, list[dict]]:
    pages: dict[str, list[dict]] = {}
    for feed in FEEDS:
        files = sorted(PENDING_DIR.glob(f"{feed}-*.json"))
        if not files:
            raise SweepError(f"the {feed} feed was not listed")
        pages[feed] = [json.loads(path.read_text()) for path in files]
    return pages


def issues_to_read(listing: dict[str, list[dict]], cursor: str) -> list[dict]:
    """Each issue updated after the cursor once, in feed order, minus teams
    covered elsewhere. The listings reach back a little further than the
    cursor so their arguments vary per run; those extra issues are dropped."""
    after = parse_time(cursor)
    chosen: dict[str, dict] = {}
    for feed in FEEDS:
        for page in listing[feed]:
            for issue in page["issues"]:
                team = team_of(issue["id"])
                if team in RELAYED_TEAMS or (feed != "plt" and team == PLT_TEAM):
                    continue
                if parse_time(issue["updatedAt"]) <= after:
                    continue
                chosen.setdefault(
                    issue["id"], {"id": issue["id"], "url": issue.get("url")}
                )
    return list(chosen.values())


def read_plan() -> dict:
    if not PLAN_FILE.exists():
        raise SweepError("no plan for this run; run plan after listing every feed")
    return json.loads(PLAN_FILE.read_text())


def comment_pages(identifier: str) -> list[dict]:
    files = sorted((COMMENTS_DIR / identifier).glob("*.json"))
    if not files:
        raise SweepError(
            f"plan asked for {identifier}'s comments but none were ingested"
        )
    return [json.loads(path.read_text()) for path in files]


def truncation_item(key: str, cursor: str, text: str) -> dict:
    # The cursor in the key makes each run's truncation its own item, so the
    # seen set doesn't hide a repeat.
    return {
        "key": f"truncated:{key}:{cursor}",
        "source": "sweep",
        "ref": key,
        "url": "n/a",
        "author": "sweep",
        "created_at": format_time(now()),
        "text": text,
    }


def feed_warnings(listing: dict[str, list[dict]], cursor: str) -> list[dict]:
    """A feed whose last page still has more can't be carried over, because the
    issues it didn't list are unknown; say so, don't hide it."""
    return [
        truncation_item(
            f"{feed} feed",
            cursor,
            f"The {feed} issue list had more pages that were not read; comments on those issues may be missing.",
        )
        for feed, pages in listing.items()
        if pages[-1].get("hasNextPage")
    ]


def comments_unread(issue: dict) -> bool:
    """True when pages were left whose comments could still be after the issue's
    cursor. list_comments is newest first, so pages left hold older comments,
    which only matter while the last page read still reaches back past it."""
    last = comment_pages(issue["id"])[-1]
    if not last.get("hasNextPage"):
        return False
    oldest = min((parse_time(c["createdAt"]) for c in last["comments"]), default=None)
    return oldest is None or oldest > parse_time(issue["after"])


def carry_over(previous: dict, plan: dict) -> tuple[dict, list[dict]]:
    """The unread issues to carry to the next run, and the ones that have stayed
    unread long enough to report. Each keeps the cursor it was first skipped
    under, so the cursor moving on never loses its comments."""
    carried: dict[str, dict] = {}
    overdue: list[dict] = []
    unread = [(issue, "cap") for issue in plan["skipped"]] + [
        (issue, "pages") for issue in plan["fetch"] if comments_unread(issue)
    ]
    for issue, why in unread:
        runs = previous.get(issue["id"], {}).get("runs", 0) + 1
        entry = {"url": issue["url"], "after": issue["after"], "runs": runs}
        if runs >= UNREAD_REPORT_AFTER_RUNS:
            overdue.append({**entry, "id": issue["id"], "why": why})
        else:
            carried[issue["id"]] = entry
    return carried, overdue


def overdue_items(overdue: list[dict], cursor: str) -> list[dict]:
    items = []
    capped = [issue["id"] for issue in overdue if issue["why"] == "cap"]
    if capped:
        items.append(
            truncation_item(
                "fetch cap",
                cursor,
                f"{len(capped)} updated issue(s) were still not read after "
                f"{UNREAD_REPORT_AFTER_RUNS} runs (cap {max_fetch()}), so they are dropped: "
                + ", ".join(capped),
            )
        )
    for issue in overdue:
        if issue["why"] == "pages":
            items.append(
                truncation_item(
                    f"{issue['id']} comments",
                    cursor,
                    f"{issue['id']} had more comments that were not read after "
                    f"{UNREAD_REPORT_AFTER_RUNS} runs, so it is dropped.",
                )
            )
    return items


# ---- GitHub ----------------------------------------------------------------


def github_cutoff(cursor: str) -> str:
    return parse_time(cursor).strftime("%Y-%m-%dT%H:%M:%SZ")


def github_items(cursor: str) -> tuple[list[dict], list[str]]:
    """Returns the mentions and a description of anything that went wrong."""
    result = subprocess.run(
        ["timeout", str(GH_TIMEOUT_SECONDS), str(GH_SCRIPT), github_cutoff(cursor)],
        capture_output=True,
        text=True,
    )
    items, problems = [], []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            record = {"kind": "line", "body": line}
        if "error" in record:
            where = record.get("repo") or record.get("kind") or "unknown"
            problems.append(f"{record['error']} ({where}, {record.get('kind', '?')})")
            continue
        items.append(github_item(record))
    if result.returncode != 0:
        reason = (
            "timed out" if result.returncode == 124 else f"exited {result.returncode}"
        )
        problems.append(
            f"gh-phagey-mentions.sh {reason}: {result.stderr.strip()[:200]}"
        )
    return items, problems


def github_item(record: dict) -> dict:
    repo, number = record.get("repo"), record.get("number")
    return {
        "key": f"github:{record.get('kind')}:{record.get('id') or record.get('body', '')[:40]}",
        "source": f"GitHub {record.get('kind', 'mention')}",
        "ref": f"{repo}#{number}" if repo and number else "(unknown)",
        "url": record.get("url") or "n/a",
        "author": "River",
        "created_at": record.get("created_at") or format_time(now()),
        "text": excerpt(record.get("body") or ""),
    }


# ---- Health ----------------------------------------------------------------


def run_quietly(args: list[str], timeout: int, cwd: Path | None = None):
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, cwd=cwd
    )


def min_disk_gib() -> float:
    return float(os.environ.get("PHAGEY_SWEEP_MIN_DISK_GIB", DEFAULT_MIN_DISK_GIB))


def disk_problems() -> dict[str, str]:
    # -k, not -h: the available column is then always a count of 1 KiB blocks.
    result = run_quietly(["df", "-k", DISK_PATH], timeout=30)
    try:
        available_kib = int(result.stdout.strip().splitlines()[-1].split()[3])
    except (IndexError, ValueError):
        return {
            "disk": f"df -k {DISK_PATH} was unreadable: {result.stdout.strip()[:100]}"
        }
    available_gib = available_kib / 1024 / 1024
    if available_gib < min_disk_gib():
        return {
            "disk": f"Only {available_gib:.1f} GiB free on {DISK_PATH} (threshold {min_disk_gib():g} GiB)."
        }
    return {}


REFINERY_STATE = re.compile(r"^\s*State:\s*\S*\s*(\w+)", re.MULTILINE)


def refinery_problems() -> dict[str, str]:
    """The monorepo refinery stays off (phagey's standing rule)."""
    result = run_quietly([GT, "refinery", "status", "monorepo"], timeout=60, cwd=TOWN)
    match = REFINERY_STATE.search(result.stdout)
    if result.returncode != 0 or not match:
        return {
            "refinery": f"The monorepo refinery status was unreadable: {(result.stdout + result.stderr).strip()[:150]}"
        }
    if match.group(1).lower() == "running":
        return {
            "refinery": "The monorepo refinery is running; the standing rule is that it stays off."
        }
    return {}


def delegate_problems() -> dict[str, str]:
    try:
        result = run_quietly([str(DELEGATES_SCRIPT)], timeout=DELEGATES_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return {"delegates": "check-delegates.sh timed out."}
    flagged = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if result.returncode > 1:
        return {
            "delegates": f"check-delegates.sh exited {result.returncode}: {result.stderr.strip()[:150]}"
        }
    return {f"delegate:{line}": f"Delegate check: {line}" for line in flagged}


def health_problems() -> dict[str, str]:
    return {**disk_problems(), **refinery_problems(), **delegate_problems()}


def new_health_items(
    problems: dict[str, str], reported: dict[str, str]
) -> tuple[list[dict], dict]:
    """The problems worth mailing now, and the reported-at record to keep.

    A persisting problem would otherwise mail phagey every 30 minutes.
    """
    items, still_reported = [], {}
    for key, text in problems.items():
        last = reported.get(key)
        if last and now() - parse_time(last) < HEALTH_REMIND_AFTER:
            still_reported[key] = last
            continue
        still_reported[key] = format_time(now())
        items.append(
            {
                "key": f"health:{key}",
                "source": "Health",
                "ref": key.split(":")[0],
                "url": "n/a",
                "author": "sweep",
                "created_at": format_time(now()),
                "text": text,
            }
        )
    return items, still_reported


# ---- Mail ------------------------------------------------------------------


def run_gt(args: list[str]) -> str:
    result = subprocess.run([GT, *args], capture_output=True, text=True, cwd=TOWN)
    if result.returncode != 0:
        raise SweepError(
            f"gt {' '.join(args[:2])} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


def digest(items: list[dict], cursor: str) -> str:
    lines = [f"phagey-sweep found {len(items)} item(s) since {cursor}.", ""]
    for number, item in enumerate(items, start=1):
        lines += [
            f"{number}. {item['source']}: {item['ref']}",
            f"   URL: {item['url']}",
            f"   Author: {item['author']}",
            f"   When: {item['created_at']}",
            f"   {item['text']}",
            "",
        ]
    lines.append(
        "Sent by the phagey-sweep plugin. Answer on the item, not by replying to this mail."
    )
    return "\n".join(lines)


def deliver(subject: str, body: str) -> None:
    if is_dry_run():
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        with DRY_RUN_LOG.open("a") as log:
            log.write(
                f"=== {format_time(now())} WOULD SEND to {PHAGEY}\nSubject: {subject}\n{body}\n\n"
            )
        return
    run_gt(["mail", "send", PHAGEY, "-s", subject, "-m", body])


# ---- Commands --------------------------------------------------------------


def command_begin() -> str:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if run_in_progress():
            return "BUSY"
        RUN_LEASE.write_text(format_time(now()))
    # Pages left by a failed run must never stand in for this run's reads.
    shutil.rmtree(PENDING_DIR, ignore_errors=True)
    PENDING_DIR.mkdir()
    cursor = load_state()["cursor"]
    return "\n".join([f"CURSOR {cursor}", *listing_reads(cursor, run_start())])


def command_ingest(feed: str, raw: str) -> str:
    if feed not in FEEDS:
        raise SweepError(f"unknown feed {feed!r}; expected one of {', '.join(FEEDS)}")
    result = parse_result(raw, f"{feed} read")
    if not isinstance(result.get("issues"), list):
        # An authorization link or an error message has no issues list.
        raise SweepError(f"{feed} read returned no issues list: {raw.strip()[:200]!r}")
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    pages = len(list(PENDING_DIR.glob(f"{feed}-*.json")))
    (PENDING_DIR / f"{feed}-{pages + 1:02d}.json").write_text(json.dumps(result))
    return f"ingested {feed} page {pages + 1}: {len(result['issues'])} issue(s)"


def command_plan() -> str:
    state = load_state()
    cursor = state["cursor"]
    # Issues carried over from earlier runs go first, the longest-waiting first,
    # each with the cursor it was skipped under; then this run's new issues.
    queue = [
        {"id": ident, "url": entry["url"], "after": entry["after"]}
        for ident, entry in sorted(
            state.get("unread", {}).items(), key=lambda item: item[1]["after"]
        )
    ]
    queued = {issue["id"] for issue in queue}
    queue += [
        {**issue, "after": cursor}
        for issue in issues_to_read(read_listing(), cursor)
        if issue["id"] not in queued
    ]
    fetch, skipped = queue[: max_fetch()], queue[max_fetch() :]
    PLAN_FILE.write_text(json.dumps({"fetch": fetch, "skipped": skipped}))
    if not fetch:
        return "NOTHING_TO_FETCH"
    limit = comments_limit(run_start())
    return "\n".join(
        ["FETCH " + " ".join(issue["id"] for issue in fetch)]
        + [
            f"COMMENTS {issue['id']} "
            + json.dumps({"issueId": issue["id"], "limit": limit})
            for issue in fetch
        ]
    )


def command_comments(identifier: str, raw: str) -> str:
    if identifier not in {issue["id"] for issue in read_plan()["fetch"]}:
        raise SweepError(f"{identifier} is not in this run's plan")
    result = parse_result(raw, f"{identifier} comments read")
    if not isinstance(result.get("comments"), list):
        raise SweepError(
            f"{identifier} comments read returned no comments list: {raw.strip()[:200]!r}"
        )
    folder = COMMENTS_DIR / identifier
    folder.mkdir(parents=True, exist_ok=True)
    pages = len(list(folder.glob("*.json")))
    (folder / f"{pages + 1:02d}.json").write_text(json.dumps(result))
    return f"ingested {identifier} comments page {pages + 1}: {len(result['comments'])} comment(s)"


def command_run() -> str:
    try:
        return sweep()
    finally:
        release_run()


def sweep() -> str:
    if not RUN_LEASE.exists():
        raise SweepError("run without begin; there is no run lease")
    started = parse_time(RUN_LEASE.read_text().strip())
    listing = read_listing()
    plan = read_plan()
    state = load_state()
    cursor = state["cursor"]

    github, github_problems = github_items(cursor)
    health, health_reported = new_health_items(
        health_problems(), state["health_reported"]
    )
    unread, overdue = carry_over(state.get("unread", {}), plan)
    found = (
        linear_items(plan, river_id())
        + github
        + feed_warnings(listing, cursor)
        + overdue_items(overdue, cursor)
    )
    found = [item for item in found if item["key"] not in state["seen"]]

    failures = state["consecutive_failures"] + 1 if github_problems else 0
    notify_failure = needs_failure_mail(state, failures)
    if notify_failure:
        found.append(
            failure_item(f"GitHub read failing: {'; '.join(github_problems)}", failures)
        )
    items = found + health

    if items:
        deliver(f"phagey-sweep: {len(items)} items", digest(items, cursor))

    state["consecutive_failures"] = failures
    state["failure_mailed"] = failures > 0 and (
        notify_failure or state.get("failure_mailed", False)
    )
    state["health_reported"] = health_reported
    state["unread"] = unread
    for item in found:
        state["seen"][item["key"]] = item["created_at"]
    horizon = format_time(now() - SEEN_RETENTION)
    state["seen"] = {k: v for k, v in state["seen"].items() if v >= horizon}
    # A failed GitHub read keeps the cursor, so its window is read again.
    if not github_problems:
        state["cursor"] = max(cursor, format_time(started - CURSOR_OVERLAP))
    save_state(state)

    if not items:
        return "phagey-sweep: nothing to report"
    mode = "logged to dry-run.log" if is_dry_run() else "sent"
    return f"phagey-sweep: {len(items)} item(s) {mode}"


def needs_failure_mail(state: dict, failures: int) -> bool:
    """Mail once per failure streak, from the FAIL_MAIL_AT-th failure on.

    ">=" with a per-streak flag, not "== FAIL_MAIL_AT": the outage being
    reported can take mail down too, and an equality check that loses its one
    send would leave the rest of the streak silent.
    """
    return failures >= FAIL_MAIL_AT and not state.get("failure_mailed", False)


def failure_item(reason: str, failures: int) -> dict:
    return {
        "key": f"failure:{failures}",
        "source": "sweep",
        "ref": "sweep failing",
        "url": "n/a",
        "author": "sweep",
        "created_at": format_time(now()),
        "text": f"{failures} runs in a row have failed. Last: {reason}",
    }


def command_fail(reason: str) -> str:
    release_run()
    state = load_state()
    state["consecutive_failures"] += 1
    failures = state["consecutive_failures"]
    save_state(state)
    if needs_failure_mail(state, failures):
        item = failure_item(reason, failures)
        deliver(
            f"phagey-sweep: failing, {failures} runs in a row",
            digest([item], state["cursor"]),
        )
        # Recorded only after the send succeeds, so a failed send retries next run.
        state["failure_mailed"] = True
        save_state(state)
        return f"phagey-sweep: failure {failures} in a row, mailed phagey: {reason}"
    return f"phagey-sweep: failure {failures} in a row: {reason}"


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    # Only begin may start without a lease. A missing lease anywhere else means
    # an earlier step of this run already failed, released it and was counted.
    if command in {"run", "fail"} and not RUN_LEASE.exists():
        print(
            f"phagey-sweep {command}: this run already failed and was counted; "
            "see the earlier step's error",
            file=sys.stderr,
        )
        return 1
    try:
        if command == "begin":
            print(command_begin())
        elif command == "ingest":
            print(command_ingest(argv[2] if len(argv) > 2 else "", sys.stdin.read()))
        elif command == "plan":
            print(command_plan())
        elif command == "comments" and len(argv) == 3:
            print(command_comments(argv[2], sys.stdin.read()))
        elif command == "run":
            print(command_run())
        elif command == "fail":
            print(command_fail(" ".join(argv[2:]) or "unspecified"))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Exception as error:
        if command == "fail":
            raise
        print(f"phagey-sweep {command} failed: {error}", file=sys.stderr)
        print(command_fail(f"{command}: {error}"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
