"""Fixture tests for review_inbox.py. Run: python3 -m unittest discover gastown/plugins/review-inbox"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
RIVER = "itsthatriver"
KEY = "ArcadeAI/monorepo#5766"
NEEDS_RIVER = "needs-river"
GIGI = "monorepo/crew/gigi"
PHAGEY = "monorepo/crew/phagey"
RIVER_LINEAR_ID = "abe159f5-c8a6-47fd-8d84-f9ee12fe4a02"

FAKE_GH = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    home = Path(os.environ["FAKE_GH_HOME"])
    args = sys.argv[1:]
    with (home / "calls.jsonl").open("a") as calls:
        calls.write(json.dumps(args) + "\\n")
    if (home / "FAIL").exists():
        sys.exit("gh: API rate limit exceeded")
    if args[:2] == ["search", "prs"]:
        print((home / "search.json").read_text())
    elif args[:2] == ["api", "graphql"]:
        fields = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("query="))
        name = f"{fields['owner']}_{fields['name']}_{fields['number']}.json"
        print((home / "prs" / name).read_text())
    """
)

FAKE_GT = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    home = Path(os.environ["FAKE_GT_HOME"])
    args = sys.argv[1:]
    body = sys.stdin.read() if "--stdin" in args else None
    with (home / "calls.jsonl").open("a") as calls:
        calls.write(json.dumps({"args": args, "stdin": body}) + "\\n")
    if (home / "FAIL").exists():
        sys.exit("gt is down")
    """
)


def review(review_id, state="APPROVED", commit="h1"):
    return {
        "id": review_id,
        "state": state,
        "submittedAt": f"2026-10-22T12:00:0{review_id[-1]}Z",
        "author": {"login": RIVER},
        "commit": {"oid": commit},
    }


def pull(
    key=KEY,
    title="feat(engine): central multi-profile status read",
    state="OPEN",
    additions=40,
    deletions=5,
    labels=("app:engine",),
    requested=True,
    as_code_owner=False,
    reviews=(),
    head="h1",
    body="Closes [TOO-2654](https://linear.app/x)\n\n## What/why\n\nReads every profile at once.\nSo the dashboard stops polling.\nThird line.",
):
    repo, number = key.split("#")
    requests = [{"asCodeOwner": True, "requestedReviewer": {}}]
    if requested:
        requests.append(
            {"asCodeOwner": as_code_owner, "requestedReviewer": {"login": RIVER}}
        )
    return {
        "key": key,
        "search": state == "OPEN" and requested,
        "data": {
            "viewer": {"login": RIVER},
            "repository": {
                "pullRequest": {
                    "title": title,
                    "url": f"https://github.com/{repo}/pull/{number}",
                    "state": state,
                    "body": body,
                    "additions": additions,
                    "deletions": deletions,
                    "changedFiles": 3,
                    "headRefOid": head,
                    "author": {"login": "byrro"},
                    "labels": {"nodes": [{"name": name} for name in labels]},
                    "reviewRequests": {"nodes": requests},
                    "reviews": {
                        "nodes": [
                            {
                                "id": "bot",
                                "state": "COMMENTED",
                                "submittedAt": "2026-10-22T13:00:00Z",
                                "author": {"login": "cursor"},
                                "commit": {"oid": head},
                            },
                            *reviews,
                        ]
                    },
                }
            },
        },
    }


class ReviewInboxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "runtime"
        self.gh_home = root / "gh"
        self.gt_home = root / "gt"
        (self.gh_home / "prs").mkdir(parents=True)
        self.gt_home.mkdir()
        binaries = {}
        for name, script in (("gh", FAKE_GH), ("gt", FAKE_GT)):
            binaries[name] = root / f"{name}-bin"
            binaries[name].write_text(script)
            binaries[name].chmod(0o755)
        self.env = {
            "REVIEW_INBOX_HOME": str(self.home),
            "REVIEW_INBOX_GH": str(binaries["gh"]),
            "REVIEW_INBOX_GT": str(binaries["gt"]),
            "FAKE_GH_HOME": str(self.gh_home),
            "FAKE_GT_HOME": str(self.gt_home),
        }
        os.environ.update(self.env)
        sys.path.insert(0, str(HERE))
        import review_inbox

        self.inbox = importlib.reload(review_inbox)
        self.linear = []
        self.next_riv = 12
        self.github()

    def tearDown(self):
        sys.path.remove(str(HERE))
        for key in self.env:
            os.environ.pop(key)
        self.tmp.cleanup()

    def github(self, *prs):
        """Set what GitHub returns: the search lists the PRs still requesting River."""
        search = []
        for pr in prs:
            repo, number = pr["key"].split("#")
            name = f"{repo.replace('/', '_')}_{number}.json"
            (self.gh_home / "prs" / name).write_text(json.dumps({"data": pr["data"]}))
            if pr["search"]:
                search.append(
                    {
                        "repository": {"nameWithOwner": repo},
                        "number": int(number),
                        "title": pr["data"]["repository"]["pullRequest"]["title"],
                        "url": pr["data"]["repository"]["pullRequest"]["url"],
                    }
                )
        (self.gh_home / "search.json").write_text(json.dumps(search))

    def deliver_for_real(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "DELIVER").touch()

    def linear_result(self, call):
        """What the gateway returns. An update echoes the issue as it was before
        the write, so its status and labels are stale."""
        inputs = call["inputs"]
        if call["tool_name"] == "Linear.save_issue" and "id" not in inputs:
            riv = f"RIV-{self.next_riv}"
            self.next_riv += 1
            return {
                "id": riv,
                "uuid": f"uuid-{riv}",
                "title": inputs["title"],
                "url": f"https://linear.app/arcadedev/issue/{riv}",
                "status": "Todo",
            }
        if call["tool_name"] == "Linear.save_comment":
            return {
                "id": "6f1c2d3e-0000-4000-8000-000000000001",
                "body": inputs["body"],
                "author": {"id": RIVER_LINEAR_ID, "name": "River"},
            }
        return {"id": inputs["id"], "uuid": "uuid-x", "status": "Todo", "labels": []}

    def run_once(self, fail_at=None):
        """One dog run: check, make each printed call, then apply."""
        answer = self.inbox.command_check()
        if not answer.startswith("CALLS"):
            return answer
        for line in answer.splitlines()[1:]:
            _, call_id, payload = line.split(" ", 2)
            call = json.loads(payload)
            if call_id == fail_at:
                return self.inbox.command_apply(f"{call_id} failed")
            self.linear.append(call)
            (self.home / "pending" / f"{call_id}.json").write_text(
                json.dumps(self.linear_result(call))
            )
        return self.inbox.command_apply("")

    def tracked(self, pr, **kwargs):
        """Deliver mode with the PR's issue already created, and calls forgotten."""
        self.deliver_for_real()
        self.github(pr)
        self.run_once(**kwargs)
        self.linear.clear()
        (self.gt_home / "calls.jsonl").unlink(missing_ok=True)

    def tools(self):
        return [call["tool_name"] for call in self.linear]

    def mails(self, to=None, subject=None):
        calls = self.gt_home / "calls.jsonl"
        if not calls.exists():
            return []
        return [
            call
            for call in map(json.loads, calls.read_text().splitlines())
            if call["args"][:2] == ["mail", "send"]
            and (to is None or call["args"][2] == to)
            and (subject is None or call["args"][4].startswith(subject))
        ]

    def gt_calls(self):
        calls = self.gt_home / "calls.jsonl"
        return (
            [json.loads(line) for line in calls.read_text().splitlines()]
            if calls.exists()
            else []
        )

    def state(self):
        return json.loads((self.home / "state.json").read_text())

    def record(self, key=KEY):
        return self.state()["prs"][key]


class NewRequests(ReviewInboxTest):
    def test_a_new_request_creates_one_riv_issue_with_every_field(self):
        self.deliver_for_real()
        self.github(pull(labels=("risk:medium",)))
        self.run_once()
        self.assertEqual(self.tools(), ["Linear.save_issue"])
        inputs = self.linear[0]["inputs"]
        self.assertEqual(
            {k: v for k, v in inputs.items() if k != "description"},
            {
                "team": "RIV",
                "title": "Review: #5766 feat(engine): central multi-profile status read",
                "state": "Todo",
                "labels": [NEEDS_RIVER],
                "assignee": RIVER_LINEAR_ID,
                "priority": 2,
            },
        )
        description = inputs["description"]
        for expected in (
            "@byrro",
            "+40 / -5 across 3 file(s)",
            "risk:medium",
            "direct request, added manually",
            "[ArcadeAI/monorepo#5766](https://github.com/ArcadeAI/monorepo/pull/5766)",
            "> Reads every profile at once.\n> So the dashboard stops polling.",
        ):
            self.assertIn(expected, description)
        self.assertNotIn("Third line", description)
        self.assertNotIn("Closes", description)
        # Agents stopped signing posts on 2026-12-01: the description ends at the PR line.
        self.assertNotIn("Delta", description)
        self.assertTrue(description.endswith("PR: ArcadeAI/monorepo#5766"))
        self.assertEqual(self.record()["riv"], "RIV-12")

    def test_the_summary_skips_template_lines_and_marks_truncation(self):
        body = (
            "<!--\ninstructions\n-->\nLinear ticket: [change_me]\nPart of TOO-1\n"
            + "y" * 250
        )
        lines = self.inbox.summary_lines(body)
        self.assertEqual(lines, ["y" * 199 + "…"])
        self.assertEqual(self.inbox.summary_lines(""), ["(The PR has no description.)"])

    def test_the_same_pr_twice_makes_one_issue(self):
        self.deliver_for_real()
        self.github(pull())
        self.run_once()
        self.assertEqual(self.run_once(), "NOTHING_CHANGED")
        self.assertEqual(self.tools(), ["Linear.save_issue"])

    def test_a_codeowner_request_says_so(self):
        self.deliver_for_real()
        self.github(pull(as_code_owner=True))
        self.run_once()
        self.assertIn("as a CODEOWNER", self.linear[0]["inputs"]["description"])

    def test_the_search_asks_only_for_direct_requests(self):
        self.run_once()
        searches = [
            args
            for args in map(
                json.loads, (self.gh_home / "calls.jsonl").read_text().splitlines()
            )
            if args[:2] == ["search", "prs"]
        ]
        self.assertIn("user-review-requested:@me", searches[0])
        self.assertIn("--state=open", searches[0])

    def test_nothing_changed_reads_only_the_search(self):
        self.tracked(pull())
        (self.gh_home / "calls.jsonl").unlink()
        self.assertEqual(self.run_once(), "NOTHING_CHANGED")
        gh_calls = (self.gh_home / "calls.jsonl").read_text().splitlines()
        self.assertEqual(len(gh_calls), 1)


class NoPreliminaryReviewMail(ReviewInboxTest):
    """phagey's pre-review covers every request, so large and risky PRs no longer
    also cost gigi a polecat slot."""

    def mails_after(self, **kwargs):
        self.deliver_for_real()
        self.github(pull(**kwargs))
        self.run_once()
        return self.mails()

    def test_a_large_pr_mails_only_phagey(self):
        mails = self.mails_after(additions=400, deletions=101)
        self.assertEqual([m["args"][2] for m in mails], [PHAGEY])

    def test_a_risk_high_pr_mails_only_phagey_and_names_the_label(self):
        mails = self.mails_after(labels=("risk:high",))
        self.assertEqual([m["args"][2] for m in mails], [PHAGEY])
        self.assertIn("risk:high", mails[0]["stdin"])

    def test_a_record_that_still_holds_a_pending_gigi_mail_sends_none(self):
        self.tracked(pull())
        state = self.state()
        state["prs"][KEY].update(mail="pending", heavy_reason="501 changed lines")
        (self.home / "state.json").write_text(json.dumps(state))
        self.github(pull(requested=False, reviews=[review("r1")]))
        self.run_once()
        self.assertEqual(self.mails(to=GIGI), [])


class PreReview(ReviewInboxTest):
    """phagey pre-reviews every request: it is mailed once per request, per push and
    per re-request, and again if no pre-review is recorded 3 hours later."""

    def requests(self):
        return self.mails(to=PHAGEY, subject="pre-review: ")

    def overdue(self):
        return self.mails(to=PHAGEY, subject="pre-review overdue: ")

    def at(self, stamp):
        return mock.patch.object(self.inbox, "now", return_value=stamp)

    def reviewed_then(self, **later):
        """River reviewed at h1; then the PR changes as later says."""
        self.tracked(pull())
        self.github(pull(requested=False, reviews=[review("r1", commit="h1")]))
        self.run_once()
        self.mails_before = len(self.requests())
        self.github(pull(**later))
        self.run_once()

    def test_a_new_request_mails_phagey_what_to_pre_review(self):
        self.deliver_for_real()
        self.github(pull(labels=("risk:medium", "app:engine")))
        self.run_once()
        [mail] = self.requests()
        self.assertEqual(
            mail["args"][4], "pre-review: ArcadeAI/monorepo#5766 RIV-12 head h1"
        )
        body = mail["stdin"]
        for expected in (
            "https://github.com/ArcadeAI/monorepo/pull/5766",
            "feat(engine): central multi-profile status read",
            "@byrro",
            "RIV=RIV-12",
            "HEAD=h1",
            "risk:medium",
        ):
            self.assertIn(expected, body)
        self.assertNotIn("app:engine", body)
        self.assertNotIn("SINCE", body)

    def test_a_request_without_a_risk_or_review_label_says_so(self):
        self.deliver_for_real()
        self.github(pull(labels=("app:engine",)))
        self.run_once()
        self.assertIn("no risk or review label", self.requests()[0]["stdin"])

    def test_the_review_human_only_label_counts_as_found(self):
        self.deliver_for_real()
        self.github(pull(labels=("review:human-only",)))
        self.run_once()
        self.assertIn("review:human-only", self.requests()[0]["stdin"])

    def test_the_mail_is_sent_once(self):
        self.deliver_for_real()
        self.github(pull())
        self.run_once()
        self.run_once()
        self.assertEqual(len(self.requests()), 1)

    def test_new_commits_mail_phagey_for_a_delta_review(self):
        self.reviewed_then(
            requested=False, reviews=[review("r1", commit="h1")], head="h2"
        )
        [delta] = self.requests()
        self.assertEqual(
            delta["args"][4], "pre-review: ArcadeAI/monorepo#5766 RIV-12 head h2"
        )
        self.assertIn("HEAD=h2", delta["stdin"])
        self.assertIn("SINCE=h1", delta["stdin"])

    def test_being_asked_again_mails_phagey_since_rivers_review(self):
        self.reviewed_then(reviews=[review("r1", commit="h1")])
        [again] = self.requests()
        self.assertIn("HEAD=h1", again["stdin"])
        self.assertIn("SINCE=h1", again["stdin"])

    def test_a_re_request_after_flagged_new_commits_adds_no_second_mail(self):
        self.reviewed_then(
            requested=False, reviews=[review("r1", commit="h1")], head="h2"
        )
        self.github(pull(reviews=[review("r1", commit="h1")], head="h2"))
        self.run_once()
        self.assertEqual(len(self.requests()), 1)

    def test_a_failed_mail_is_retried_without_recreating_the_issue(self):
        self.deliver_for_real()
        self.github(pull())
        (self.gt_home / "FAIL").touch()
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once()
        (self.gt_home / "FAIL").unlink()
        (self.gt_home / "calls.jsonl").unlink()
        self.run_once()
        self.assertEqual(self.tools(), ["Linear.save_issue"])
        self.assertEqual(len(self.requests()), 1)

    def test_a_record_from_before_pre_reviews_still_works(self):
        self.tracked(pull())
        state = self.state()
        del state["prs"][KEY]["pre_review"]
        (self.home / "state.json").write_text(json.dumps(state))
        self.github(pull(requested=False, reviews=[review("r1", commit="h1")]))
        self.run_once()
        self.github(
            pull(requested=False, reviews=[review("r1", commit="h1")], head="h2")
        )
        self.run_once()
        self.assertEqual(len(self.requests()), 1)

    def test_with_no_pre_review_after_3_hours_phagey_is_mailed_once_more(self):
        self.deliver_for_real()
        self.github(pull())
        with self.at("2026-12-08T10:00:00Z"):
            self.run_once()
        with self.at("2026-12-08T12:59:00Z"):
            self.run_once()
        self.assertEqual(self.overdue(), [])
        with self.at("2026-12-08T13:01:00Z"):
            self.run_once()
            self.run_once()
        [late] = self.overdue()
        self.assertEqual(
            late["args"][4], "pre-review overdue: ArcadeAI/monorepo#5766 RIV-12 head h1"
        )
        self.assertIn("pre-reviewed RIV-12", late["stdin"])

    def test_a_recorded_pre_review_stops_the_escalation(self):
        self.deliver_for_real()
        self.github(pull())
        with self.at("2026-12-08T10:00:00Z"):
            self.run_once()
        self.assertIn("RIV-12", self.inbox.command_pre_reviewed("RIV-12"))
        with self.at("2026-12-08T14:00:00Z"):
            self.run_once()
        self.assertEqual(self.overdue(), [])

    def test_recording_an_older_head_does_not_complete_a_newer_request(self):
        self.deliver_for_real()
        self.github(pull())
        with self.at("2026-12-08T10:00:00Z"):
            self.run_once()
        self.github(pull(requested=False, reviews=[review("r1", commit="h1")]))
        self.run_once()
        self.github(
            pull(requested=False, reviews=[review("r1", commit="h1")], head="h2")
        )
        with self.at("2026-12-08T11:00:00Z"):
            self.run_once()
        # phagey was still finishing h1 when h2 was mailed.
        self.inbox.command_pre_reviewed(KEY, "h1")
        with self.at("2026-12-08T14:01:00Z"):
            self.run_once()
        [late] = self.overdue()
        self.assertIn("head h2", late["args"][4])

    def test_the_mails_name_the_head_to_record(self):
        self.deliver_for_real()
        self.github(pull())
        self.run_once()
        self.assertIn("pre-reviewed RIV-12 h1", self.requests()[0]["stdin"])

    def test_a_short_head_matches_and_an_unknown_head_is_an_error(self):
        self.deliver_for_real()
        self.github(pull(head="abcdef1234567890"))
        self.run_once()
        self.inbox.command_pre_reviewed("RIV-12", "abcdef1")
        self.assertTrue(self.record()["pre_review"][0]["done"])
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.inbox.command_pre_reviewed("RIV-12", "ffffff")

    def test_a_push_after_a_recorded_pre_review_starts_a_new_wait(self):
        self.deliver_for_real()
        self.github(pull())
        with self.at("2026-12-08T10:00:00Z"):
            self.run_once()
        self.inbox.command_pre_reviewed(KEY)
        self.github(pull(requested=False, reviews=[review("r1", commit="h1")]))
        self.run_once()
        self.github(
            pull(requested=False, reviews=[review("r1", commit="h1")], head="h2")
        )
        with self.at("2026-12-08T11:00:00Z"):
            self.run_once()
        with self.at("2026-12-08T14:01:00Z"):
            self.run_once()
        [late] = self.overdue()
        self.assertIn("head h2", late["args"][4])

    def test_a_pr_that_finishes_is_not_escalated(self):
        self.deliver_for_real()
        self.github(pull())
        with self.at("2026-12-08T10:00:00Z"):
            self.run_once()
        self.github(pull(state="MERGED"))
        with self.at("2026-12-08T14:00:00Z"):
            self.run_once()
        self.assertEqual(self.overdue(), [])

    def test_recording_a_pre_review_for_an_unknown_issue_is_an_error(self):
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.inbox.command_pre_reviewed("RIV-999")

    def test_the_brief_is_versioned_and_plugin_md_points_at_it(self):
        brief = HERE.parents[1] / "briefs" / "pre-review.md"
        self.assertTrue(brief.exists())
        self.assertIn("Pre-review brief", brief.read_text())
        self.assertIn("briefs/pre-review.md", (HERE / "plugin.md").read_text())


class Transitions(ReviewInboxTest):
    def assert_comment_then(self, update, phrase):
        self.assertEqual(self.tools(), ["Linear.save_comment", "Linear.save_issue"])
        comment, change = (call["inputs"] for call in self.linear)
        self.assertEqual(comment["issueId"], "RIV-12")
        self.assertIn(phrase, comment["body"])
        self.assertNotIn("Delta", comment["body"])
        self.assertEqual(change, {"id": "RIV-12", **update})

    def test_a_withdrawn_request_comments_then_moves_to_done(self):
        self.tracked(pull())
        self.github(pull(requested=False))
        self.run_once()
        self.assert_comment_then({"state": "Done"}, "was withdrawn")

    def test_a_merged_pr_comments_then_moves_to_done(self):
        self.tracked(pull())
        self.github(pull(state="MERGED"))
        self.run_once()
        self.assert_comment_then({"state": "Done"}, "was merged")

    def test_a_closed_pr_comments_then_moves_to_done(self):
        self.tracked(pull())
        self.github(pull(state="CLOSED"))
        self.run_once()
        self.assert_comment_then({"state": "Done"}, "closed without merging")

    def test_river_reviewing_comments_then_moves_to_done(self):
        self.tracked(pull())
        self.github(pull(requested=False, reviews=[review("r1", "CHANGES_REQUESTED")]))
        self.run_once()
        self.assert_comment_then(
            {"state": "Done"}, "submitted a review (changes requested)"
        )

    def test_an_older_review_from_before_the_request_does_not_count(self):
        self.tracked(pull(reviews=[review("r1")]))
        self.github(pull(requested=False, reviews=[review("r1")]))
        self.run_once()
        self.assert_comment_then({"state": "Done"}, "was withdrawn")

    def test_search_lag_is_not_a_withdrawal(self):
        self.tracked(pull())
        lagging = pull()
        lagging["search"] = False
        self.github(lagging)
        self.assertEqual(self.run_once(), "NOTHING_CHANGED")
        self.assertEqual(self.linear, [])

    def test_new_commits_after_her_review_flag_needs_river_once(self):
        self.tracked(pull())
        self.github(pull(requested=False, reviews=[review("r1", commit="h1")]))
        self.run_once()
        self.linear.clear()
        pushed = pull(requested=False, reviews=[review("r1", commit="h1")], head="h2")
        self.github(pushed)
        self.run_once()
        self.assert_comment_then({"addLabels": [NEEDS_RIVER]}, "head h2")
        self.linear.clear()
        self.assertEqual(self.run_once(), "NOTHING_CHANGED")

    def test_no_new_commits_after_her_review_is_quiet(self):
        self.tracked(pull())
        self.github(pull(requested=False, reviews=[review("r1")]))
        self.run_once()
        self.linear.clear()
        self.assertEqual(self.run_once(), "NOTHING_CHANGED")

    def test_reviewing_the_new_commits_moves_it_back_to_done(self):
        self.tracked(pull())
        self.github(pull(requested=False, reviews=[review("r1", commit="h1")]))
        self.run_once()
        self.github(
            pull(requested=False, reviews=[review("r1", commit="h1")], head="h2")
        )
        self.run_once()
        self.linear.clear()
        self.github(
            pull(requested=False, reviews=[review("r2", commit="h2")], head="h2")
        )
        self.run_once()
        self.assert_comment_then({"state": "Done"}, "submitted a review (approved)")

    def test_being_asked_again_after_a_review_flags_needs_river(self):
        self.tracked(pull())
        self.github(pull(requested=False, reviews=[review("r1")]))
        self.run_once()
        self.linear.clear()
        self.github(pull(reviews=[review("r1")]))
        self.run_once()
        self.assert_comment_then({"addLabels": [NEEDS_RIVER]}, "requested again")

    def test_being_asked_again_after_new_commits_were_flagged_writes_nothing(self):
        self.tracked(pull())
        self.github(pull(requested=False, reviews=[review("r1", commit="h1")]))
        self.run_once()
        self.github(
            pull(requested=False, reviews=[review("r1", commit="h1")], head="h2")
        )
        self.run_once()
        self.linear.clear()
        self.github(pull(reviews=[review("r1", commit="h1")], head="h2"))
        self.assertIn("no Linear writes", self.run_once())
        self.assertEqual(self.linear, [])
        self.assertEqual(self.record()["phase"], "requested")

    def test_a_merged_pr_is_never_read_again(self):
        self.tracked(pull())
        self.github(pull(state="MERGED"))
        self.run_once()
        (self.gh_home / "calls.jsonl").unlink()
        self.assertEqual(self.run_once(), "NOTHING_CHANGED")
        self.assertEqual(
            len((self.gh_home / "calls.jsonl").read_text().splitlines()), 1
        )


class DryRun(ReviewInboxTest):
    def test_dry_run_logs_the_writes_and_mail_and_performs_none(self):
        self.github(pull(labels=("risk:high",)))
        answer = self.run_once()
        self.assertTrue(
            answer.startswith("DONE review-inbox: 1 Linear write(s) and 1 mail(s)")
        )
        self.assertEqual(self.linear, [], "the dog is given no calls to make")
        self.assertEqual(self.gt_calls(), [], "gt is never called")
        log = (self.home / "dry-run.log").read_text()
        self.assertIn(
            "WOULD CALL Linear.save_issue for ArcadeAI/monorepo#5766 (create)", log
        )
        self.assertIn('"title": "Review: #5766', log)
        self.assertNotIn("monorepo/crew/gigi", log)
        self.assertIn("WOULD SEND to monorepo/crew/phagey", log)

    def test_dry_run_records_progress_so_each_write_is_logged_once(self):
        self.github(pull())
        self.run_once()
        self.assertEqual(self.run_once(), "NOTHING_CHANGED")
        self.github(pull(state="MERGED"))
        self.assertIn("2 Linear write(s)", self.run_once())
        log = (self.home / "dry-run.log").read_text()
        self.assertIn('"issueId": "dry-run"', log)
        self.assertEqual(self.gt_calls(), [])

    def test_turning_on_delivery_creates_real_issues_for_open_requests(self):
        self.github(pull(), pull(key="ArcadeAI/monorepo#4646"))
        self.run_once()
        self.github(pull())
        self.run_once()
        self.deliver_for_real()
        self.run_once()
        self.assertEqual(self.tools(), ["Linear.save_issue"])
        self.assertEqual(self.record()["riv"], "RIV-12")


class FailuresAndRetries(ReviewInboxTest):
    def test_a_failed_update_retries_only_that_call(self):
        self.tracked(pull())
        self.github(pull(state="MERGED"))
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once(fail_at="c2")
        self.assertEqual(self.tools(), ["Linear.save_comment"])
        self.assertEqual(self.record()["phase"], "requested")
        self.run_once()
        self.assertEqual(self.tools(), ["Linear.save_comment", "Linear.save_issue"])
        self.assertEqual(self.record()["phase"], "closed")

    def test_a_failed_create_is_retried_next_run(self):
        self.deliver_for_real()
        self.github(pull())
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once(fail_at="c1")
        self.run_once()
        self.assertEqual(self.tools(), ["Linear.save_issue"])
        self.assertEqual(self.record()["riv"], "RIV-12")

    def test_a_result_that_is_not_a_success_counts_as_a_failure(self):
        self.deliver_for_real()
        self.github(pull())
        self.inbox.command_check()
        (self.home / "pending" / "c1.json").write_text(
            json.dumps({"error": "Team 'RIV' not found", "suggestions": ["RIVER"]})
        )
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.inbox.command_apply("")
        self.assertNotIn(KEY, self.state()["prs"])

    def test_a_github_failure_counts_through_main(self):
        (self.gh_home / "FAIL").touch()
        self.assertEqual(self.inbox.main(["review_inbox.py", "check"]), 1)
        self.assertEqual(self.state()["consecutive_failures"], 1)

    def test_five_failures_in_a_row_escalate_once(self):
        for _ in range(7):
            self.inbox.command_fail("Linear write failed")
        escalations = [c["args"] for c in self.gt_calls() if c["args"][0] == "escalate"]
        self.assertEqual(len(escalations), 1)
        self.assertEqual(
            escalations[0][escalations[0].index("--fingerprint") + 1], "review-inbox"
        )

    def test_a_clean_run_resets_the_failure_streak(self):
        for _ in range(4):
            self.inbox.command_fail("Linear write failed")
        self.run_once()
        self.assertEqual(self.state()["consecutive_failures"], 0)

    def test_apply_without_a_plan_fails_loudly(self):
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.inbox.command_apply("")


class AbandonedRuns(ReviewInboxTest):
    """A dog that dies after making its Linear calls never runs apply or fail."""

    def abandon_a_create(self):
        self.deliver_for_real()
        self.github(pull())
        self.assertTrue(self.inbox.command_check().startswith("CALLS"))
        # The dog died: its lease runs out without apply or fail.
        lease = self.home / "run.lease"
        stale = lease.stat().st_mtime - 3600
        os.utime(lease, (stale, stale))

    def reconcile_mails(self):
        return self.mails(to=PHAGEY, subject="review-inbox: check RIV")

    def test_a_create_from_a_run_that_never_applied_is_held_not_repeated(self):
        self.abandon_a_create()
        self.run_once()
        self.run_once()
        self.assertEqual(self.tools(), [])
        self.assertTrue(self.record()["unconfirmed_create"])
        self.assertEqual(len(self.reconcile_mails()), 1)
        self.assertIn(KEY, self.reconcile_mails()[0]["args"][4])

    def test_adopt_records_the_issue_the_abandoned_run_created(self):
        self.abandon_a_create()
        self.run_once()
        self.inbox.command_adopt(KEY, "RIV-40")
        self.assertEqual(self.record()["riv"], "RIV-40")
        self.assertNotIn("unconfirmed_create", self.record())
        self.run_once()
        self.assertEqual(self.tools(), [])

    def test_retry_releases_the_hold_so_the_next_run_creates(self):
        self.abandon_a_create()
        self.run_once()
        self.inbox.command_retry(KEY)
        self.run_once()
        self.assertEqual(self.tools(), ["Linear.save_issue"])

    def test_a_create_that_apply_recorded_is_never_held(self):
        self.deliver_for_real()
        self.github(pull())
        self.run_once()
        # apply recorded the issue, then died before clearing its plan.
        (self.home / "pending" / "plan.json").write_text(
            json.dumps(
                [
                    {
                        "key": KEY,
                        "event": "create",
                        "calls": [{"step": "create", "id": "c1"}],
                        "settled": {"key": KEY},
                    }
                ]
            )
        )
        self.run_once()
        self.assertEqual(self.record()["riv"], "RIV-12")
        self.assertNotIn("unconfirmed_create", self.record())
        self.assertEqual(self.tools(), ["Linear.save_issue"])

    def test_a_reported_failure_is_not_mistaken_for_an_abandoned_run(self):
        self.abandon_a_create()
        self.inbox.command_fail("c1 Linear.save_issue: timeout")
        self.run_once()
        self.assertEqual(self.tools(), ["Linear.save_issue"])


class OneRunAtATime(ReviewInboxTest):
    """Overlapping dogs once wiped each other's results and filed PRs twice."""

    def start_a_run(self):
        self.deliver_for_real()
        self.github(pull())
        self.assertTrue(self.inbox.command_check().startswith("CALLS"))

    def test_a_check_while_a_run_has_calls_out_is_busy_and_keeps_its_plan(self):
        self.start_a_run()
        self.assertEqual(self.inbox.command_check(), "BUSY")
        self.assertTrue((self.home / "pending" / "plan.json").exists())

    def test_apply_ends_the_run(self):
        self.start_a_run()
        (self.home / "pending" / "c1.json").write_text(
            json.dumps(
                {"id": "RIV-12", "url": "https://linear.app/arcadedev/issue/RIV-12"}
            )
        )
        self.inbox.command_apply("")
        self.assertNotEqual(self.inbox.command_check(), "BUSY")

    def test_fail_ends_the_run(self):
        self.start_a_run()
        self.inbox.command_fail("c1 Linear.save_issue: timeout")
        self.assertNotEqual(self.inbox.command_check(), "BUSY")

    def test_a_run_older_than_the_lease_is_treated_as_dead(self):
        self.start_a_run()
        lease = self.home / "run.lease"
        stale = lease.stat().st_mtime - 3600
        os.utime(lease, (stale, stale))
        self.run_once()
        self.assertEqual(self.tools(), [])
        self.assertTrue(self.record()["unconfirmed_create"])


class GatewayResults(ReviewInboxTest):
    """The gateway's save_* tools often echo the object as it was before the
    write, so a result proves success only by naming the right object."""

    def answer_with(self, result_for):
        gateway = self.linear_result
        self.linear_result = lambda call: result_for(call, gateway(call))

    def test_a_result_wrapped_in_the_gateway_envelope_is_read(self):
        self.answer_with(lambda call, result: {"result": json.dumps(result)})
        self.deliver_for_real()
        self.github(pull())
        self.run_once()
        self.assertEqual(self.record()["riv"], "RIV-12")
        self.assertEqual(
            self.record()["riv_url"], "https://linear.app/arcadedev/issue/RIV-12"
        )

    def test_an_update_echoing_the_issue_before_the_write_counts_as_done(self):
        self.tracked(pull())
        self.github(pull(state="MERGED"))
        self.run_once()
        self.assertEqual(self.record()["phase"], "closed")
        self.assertNotIn("partial", self.record())

    def test_a_create_result_without_a_riv_identifier_is_not_a_success(self):
        self.answer_with(lambda call, result: {"error": "tool not found"})
        self.deliver_for_real()
        self.github(pull())
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once()
        self.assertNotIn("riv", self.state()["prs"].get(KEY, {}))
        self.assertNotIn("unconfirmed_create", self.state()["prs"].get(KEY, {}))

    def create_returns_an_id_that_is_not_a_riv_identifier(self):
        self.answer_with(
            lambda call, result: (
                {**result, "id": "5c0a9e4e-1111-4222-8333-444455556666"}
                if call["tool_name"] == "Linear.save_issue"
                and "title" in call["inputs"]
                else result
            )
        )
        self.deliver_for_real()
        self.github(pull())

    def reconcile_mails(self):
        return self.mails(to=PHAGEY, subject="review-inbox: check RIV")

    def test_a_create_that_returns_some_other_id_is_held_not_repeated(self):
        self.create_returns_an_id_that_is_not_a_riv_identifier()
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once()
        self.linear.clear()
        self.run_once()
        self.run_once()
        self.assertEqual(self.tools(), [])
        record = self.record()
        self.assertTrue(record["unconfirmed_create"])
        self.assertEqual(
            record["unconfirmed_id"], "5c0a9e4e-1111-4222-8333-444455556666"
        )
        self.assertNotIn("riv", record)

    def test_the_held_create_mails_phagey_once_with_the_id_that_came_back(self):
        self.create_returns_an_id_that_is_not_a_riv_identifier()
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once()
        self.run_once()
        self.run_once()
        mails = self.reconcile_mails()
        self.assertEqual(len(mails), 1)
        self.assertIn("5c0a9e4e-1111-4222-8333-444455556666", json.dumps(mails[0]))

    def test_the_held_create_counts_one_failure(self):
        self.create_returns_an_id_that_is_not_a_riv_identifier()
        self.inbox.command_check()
        plan = json.loads((self.home / "pending" / "plan.json").read_text())
        call = plan[0]["calls"][0]
        (self.home / "pending" / f"{call['id']}.json").write_text(
            json.dumps(self.linear_result(call))
        )
        self.assertEqual(self.inbox.main(["review_inbox.py", "apply"]), 1)
        self.assertEqual(self.state()["consecutive_failures"], 1)

    def test_adopting_the_held_create_clears_the_returned_id(self):
        self.create_returns_an_id_that_is_not_a_riv_identifier()
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once()
        self.inbox.command_adopt(KEY, "RIV-40")
        self.assertEqual(self.record()["riv"], "RIV-40")
        self.assertNotIn("unconfirmed_id", self.record())

    def test_a_comment_result_without_an_id_is_not_a_success(self):
        self.tracked(pull())
        self.github(pull(state="MERGED"))
        self.answer_with(
            lambda call, result: (
                {"body": "x"} if call["tool_name"] == "Linear.save_comment" else result
            )
        )
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once()
        self.assertNotEqual(self.record()["phase"], "closed")

    def test_an_update_result_for_another_issue_is_not_a_success(self):
        self.tracked(pull())
        self.github(pull(state="MERGED"))
        self.answer_with(
            lambda call, result: (
                {"id": "RIV-99"} if call["tool_name"] == "Linear.save_issue" else result
            )
        )
        with self.assertRaises(self.inbox.ReviewInboxError):
            self.run_once()
        self.assertNotEqual(self.record()["phase"], "closed")


if __name__ == "__main__":
    unittest.main()
