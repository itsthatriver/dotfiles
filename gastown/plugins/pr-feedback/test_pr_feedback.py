"""Fixture tests for pr_feedback.py. Run: python3 -m unittest discover gastown/plugins/pr-feedback"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "pr_feedback.py"
RIVER = "itsthatriver"
NOW = datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc)
MONOREPO = "ArcadeAI/monorepo"
DOTFILES = "itsthatriver/dotfiles"
GIGI = "monorepo/crew/gigi"
PHAGEY = "monorepo/crew/phagey"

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
    if args[:2] == ["pr", "list"]:
        repo = args[args.index("-R") + 1].replace("/", "_")
        listing = home / f"list_{repo}.json"
        print(listing.read_text() if listing.exists() else "[]")
    elif args[:2] == ["api", "graphql"]:
        fields = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("query="))
        pr = home / "prs" / f"{fields['owner']}_{fields['name']}_{fields['number']}.json"
        if not pr.exists():
            sys.exit("gh: Could not resolve to a PullRequest")
        print(pr.read_text())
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


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(hours: float = 0, minutes: float = 0) -> str:
    return iso(NOW - timedelta(hours=hours, minutes=minutes))


def who(login: str, typename: str = "User") -> dict:
    return {"login": login, "__typename": typename}


def comment(
    comment_id,
    login,
    body="please rename this",
    at=None,
    typename="User",
    state="SUBMITTED",
):
    return {
        "state": state,
        "id": comment_id,
        "url": f"https://github.com/x/y/pull/1#comment-{comment_id}",
        "author": who(login, typename),
        "createdAt": at or ago(minutes=50),
        "body": body,
    }


def thread(thread_id, comments, resolved=False, path="src/engine.go", line=12):
    return {
        "id": thread_id,
        "isResolved": resolved,
        "path": path,
        "line": line,
        "comments": {"nodes": comments},
    }


def review(review_id, login, state="COMMENTED", body="", at=None, typename="User"):
    return {
        "id": review_id,
        "url": f"https://github.com/x/y/pull/1#review-{review_id}",
        "author": who(login, typename),
        "state": state,
        "submittedAt": at or ago(minutes=50),
        "body": body,
    }


class PrFeedbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "runtime"
        self.home.mkdir()
        (self.home / "DELIVER").touch()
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
            **os.environ,
            "PR_FEEDBACK_HOME": str(self.home),
            "PR_FEEDBACK_GH": str(binaries["gh"]),
            "PR_FEEDBACK_GT": str(binaries["gt"]),
            "FAKE_GH_HOME": str(self.gh_home),
            "FAKE_GT_HOME": str(self.gt_home),
        }
        self.listings: dict[str, list] = {}

    def tearDown(self):
        self.tmp.cleanup()

    def open_pr(
        self,
        number=7678,
        repo=MONOREPO,
        title="feat(engine): read every profile",
        threads=(),
        reviews=(),
        comments=(),
        labels=(),
        assignees=(),
    ):
        """River has an open PR in repo with this feedback on it."""
        url = f"https://github.com/{repo}/pull/{number}"
        self.listings.setdefault(repo, []).append(
            {
                "number": number,
                "title": title,
                "url": url,
                "labels": [{"name": name} for name in labels],
                "assignees": [{"login": login} for login in assignees],
            }
        )
        owner, name = repo.split("/")
        pull = {
            "number": number,
            "title": title,
            "url": url,
            "reviewThreads": {"nodes": list(threads)},
            "reviews": {"nodes": list(reviews)},
            "comments": {"nodes": list(comments)},
        }
        (self.gh_home / "prs" / f"{owner}_{name}_{number}.json").write_text(
            json.dumps({"data": {"repository": {"pullRequest": pull}}})
        )
        (self.gh_home / f"list_{owner}_{name}.json").write_text(
            json.dumps(self.listings[repo])
        )
        return url

    def configure_repos(self, repos: dict[str, str]):
        (self.home / "repos.json").write_text(json.dumps(repos))

    def run_plugin(self, now: datetime = NOW, command="run"):
        env = {**self.env, "PR_FEEDBACK_NOW": iso(now)}
        return subprocess.run(
            [sys.executable, str(SCRIPT), command],
            env=env,
            capture_output=True,
            text=True,
        )

    def calls(self) -> list[dict]:
        log = self.gt_home / "calls.jsonl"
        return (
            [json.loads(line) for line in log.read_text().splitlines()]
            if log.exists()
            else []
        )

    def mails(self, to=None) -> list[dict]:
        sent = []
        for call in self.calls():
            args = call["args"]
            if args[:2] == ["mail", "send"] and (to is None or args[2] == to):
                subject = args[args.index("-s") + 1]
                sent.append({"to": args[2], "subject": subject, "body": call["stdin"]})
        return sent

    def escalations(self) -> list[dict]:
        return [c for c in self.calls() if c["args"][:1] == ["escalate"]]

    def state(self) -> dict:
        return json.loads((self.home / "state.json").read_text())


class Detection(PrFeedbackTest):
    def test_an_unresolved_thread_last_answered_by_a_reviewer_is_reported(self):
        url = self.open_pr(
            threads=[thread("T1", [comment("c1", "jose", at=ago(minutes=50))], line=42)]
        )
        result = self.run_plugin()
        self.assertEqual(result.returncode, 0, result.stderr)
        [mail] = self.mails(GIGI)
        self.assertIn("ArcadeAI/monorepo#7678", mail["body"])
        self.assertIn(url, mail["body"])
        self.assertIn("@jose", mail["body"])
        self.assertIn("50m", mail["body"])
        self.assertIn("src/engine.go:42", mail["body"])
        self.assertIn("please rename this", mail["body"])

    def test_a_thread_river_answered_last_is_not_reported(self):
        self.open_pr(
            threads=[
                thread(
                    "T1",
                    [
                        comment("c1", "jose"),
                        comment("c2", RIVER, "done", at=ago(minutes=5)),
                    ],
                )
            ]
        )
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_a_resolved_thread_is_not_reported(self):
        self.open_pr(threads=[thread("T1", [comment("c1", "jose")], resolved=True)])
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_a_bot_reply_after_a_human_does_not_hide_the_human(self):
        self.open_pr(
            threads=[
                thread(
                    "T1",
                    [
                        comment("c1", "jose", "needs a test", at=ago(minutes=40)),
                        comment(
                            "c2",
                            "cursor",
                            "Bugbot agrees",
                            at=ago(minutes=30),
                            typename="Bot",
                        ),
                    ],
                )
            ]
        )
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("needs a test", mail["body"])
        self.assertNotIn("Bugbot agrees", mail["body"])

    def test_a_thread_river_answered_before_a_bot_replied_is_not_reported(self):
        self.open_pr(
            threads=[
                thread(
                    "T1",
                    [
                        comment("c1", "jose", at=ago(minutes=40)),
                        comment("c2", RIVER, "fixed", at=ago(minutes=30)),
                        comment(
                            "c3", "cursor", "ok", at=ago(minutes=20), typename="Bot"
                        ),
                    ],
                )
            ]
        )
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_rivers_unpublished_draft_reply_does_not_answer_a_thread(self):
        self.open_pr(
            threads=[
                thread(
                    "T1",
                    [
                        comment("c1", "jose", "needs a test", at=ago(minutes=40)),
                        comment(
                            "c2", RIVER, "draft", at=ago(minutes=5), state="PENDING"
                        ),
                    ],
                )
            ]
        )
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("needs a test", mail["body"])

    def test_rivers_unpublished_draft_does_not_answer_a_review(self):
        self.open_pr(
            reviews=[review("r1", "jose", body="please rethink", at=ago(hours=2))],
            threads=[
                thread(
                    "T1",
                    [comment("c1", RIVER, "draft", at=ago(minutes=5), state="PENDING")],
                )
            ],
        )
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("please rethink", mail["body"])

    def test_a_review_with_a_body_after_rivers_last_comment_is_reported(self):
        self.open_pr(
            reviews=[
                review(
                    "r1",
                    "jose",
                    body="Overall this needs a rethink",
                    at=ago(minutes=50),
                )
            ],
            comments=[comment("c1", RIVER, "pushed", at=ago(hours=2))],
        )
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("Overall this needs a rethink", mail["body"])

    def test_a_review_river_has_since_answered_is_not_reported(self):
        self.open_pr(
            reviews=[
                review(
                    "r1", "jose", body="Overall this needs a rethink", at=ago(hours=2)
                )
            ],
            comments=[comment("c1", RIVER, "pushed", at=ago(hours=1))],
        )
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_rivers_reply_in_a_thread_counts_as_answering_a_review(self):
        self.open_pr(
            reviews=[review("r1", "jose", body="see inline", at=ago(hours=2))],
            threads=[
                thread(
                    "T1",
                    [
                        comment("c1", "jose", at=ago(hours=2)),
                        comment("c2", RIVER, "done", at=ago(hours=1)),
                    ],
                )
            ],
        )
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_changes_requested_is_reported_even_with_an_empty_body(self):
        self.open_pr(reviews=[review("r1", "jose", state="CHANGES_REQUESTED", body="")])
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("CHANGES_REQUESTED", mail["body"])

    def test_empty_comment_and_approval_reviews_are_not_reported(self):
        self.open_pr(
            reviews=[
                review("r1", "jose", state="COMMENTED", body=""),
                review("r2", "sam", state="APPROVED", body=""),
            ]
        )
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_an_issue_comment_after_rivers_last_is_reported(self):
        self.open_pr(
            comments=[comment("c1", "jose", "any update on this?", at=ago(minutes=20))]
        )
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("any update on this?", mail["body"])

    def test_bots_are_never_reported(self):
        self.open_pr(
            comments=[
                comment("c1", "cursor", typename="Bot"),
                comment("c2", "github-actions"),
                comment("c3", "linear"),
                comment("c4", "vercel"),
                comment("c5", "coderabbitai"),
                comment("c6", "dependabot[bot]"),
                comment("c7", "some-app", typename="Bot"),
            ],
            threads=[thread("T1", [comment("c8", "cursor", typename="Bot")])],
        )
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_the_excerpt_is_cut_at_120_characters(self):
        self.open_pr(comments=[comment("c1", "jose", "word " * 80)])
        self.run_plugin()
        [mail] = self.mails(GIGI)
        excerpt = next(
            line for line in mail["body"].splitlines() if "word word" in line
        )
        quoted = excerpt.split("“", 1)[1].rsplit("”", 1)[0]
        self.assertLessEqual(len(quoted), 120)
        self.assertTrue(quoted.endswith("…"))

    def test_one_digest_lists_every_pr_with_feedback(self):
        self.open_pr(number=1, title="first", comments=[comment("c1", "jose", "one")])
        self.open_pr(number=2, title="second", comments=[comment("c2", "sam", "two")])
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("#1", mail["body"])
        self.assertIn("#2", mail["body"])
        self.assertIn("2 ", mail["subject"])

    def test_nothing_to_report_sends_nothing(self):
        self.open_pr(comments=[comment("c1", RIVER, "hi")])
        result = self.run_plugin()
        self.assertEqual(result.returncode, 0)
        self.assertIn("nothing new", result.stdout)
        self.assertEqual(self.mails(), [])


class Dedupe(PrFeedbackTest):
    def test_an_item_is_reported_once(self):
        self.open_pr(comments=[comment("c1", "jose")])
        self.run_plugin()
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(GIGI)), 1)

    def test_only_the_new_item_is_in_the_next_digest(self):
        self.open_pr(comments=[comment("c1", "jose", "first ask")])
        self.run_plugin()
        self.listings.clear()
        self.open_pr(
            comments=[
                comment("c1", "jose", "first ask"),
                comment("c2", "sam", "second ask", at=ago(minutes=5)),
            ]
        )
        self.run_plugin(now=NOW + timedelta(minutes=30))
        first, second = self.mails(GIGI)
        self.assertIn("second ask", second["body"])
        self.assertNotIn("first ask", second["body"])

    def test_a_pr_that_closed_leaves_no_state(self):
        self.open_pr(comments=[comment("c1", "jose")])
        self.run_plugin()
        self.listings.clear()
        (self.gh_home / f"list_{MONOREPO.replace('/', '_')}.json").write_text("[]")
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(self.state()["prs"], {})


class Escalation(PrFeedbackTest):
    def test_feedback_unanswered_for_4_hours_is_mailed_to_phagey_once(self):
        self.open_pr(comments=[comment("c1", "jose", "still waiting", at=ago(hours=5))])
        self.run_plugin()
        [escalation] = self.mails(PHAGEY)
        self.assertIn("still waiting", escalation["body"])
        self.assertIn("ArcadeAI/monorepo#7678", escalation["body"])
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(PHAGEY)), 1)

    def test_fresh_feedback_waits_for_the_owner_then_escalates_at_4_hours(self):
        self.open_pr(comments=[comment("c1", "jose", at=ago(hours=3, minutes=40))])
        self.run_plugin()
        self.assertEqual(self.mails(PHAGEY), [])
        self.run_plugin(now=NOW + timedelta(minutes=15))
        self.assertEqual(self.mails(PHAGEY), [])
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(PHAGEY)), 1)
        self.assertEqual(len(self.mails(GIGI)), 1)

    def test_feedback_river_answered_before_4_hours_is_not_escalated(self):
        self.open_pr(comments=[comment("c1", "jose", at=ago(hours=3, minutes=40))])
        self.run_plugin()
        self.listings.clear()
        self.open_pr(
            comments=[
                comment("c1", "jose", at=ago(hours=3, minutes=40)),
                comment("c2", RIVER, "on it", at=ago(minutes=2)),
            ]
        )
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(self.mails(PHAGEY), [])

    def test_one_escalation_mail_per_run_lists_every_overdue_item(self):
        self.open_pr(number=1, comments=[comment("c1", "jose", at=ago(hours=6))])
        self.open_pr(number=2, comments=[comment("c2", "sam", at=ago(hours=9))])
        self.run_plugin()
        [escalation] = self.mails(PHAGEY)
        self.assertIn("#1", escalation["body"])
        self.assertIn("#2", escalation["body"])


class Routing(PrFeedbackTest):
    def test_only_monorepo_is_watched_until_configured(self):
        self.open_pr(repo=DOTFILES, number=9, comments=[comment("c1", "jose")])
        self.run_plugin()
        self.assertEqual(self.mails(), [])

    def test_a_configured_repo_mails_its_own_owner(self):
        self.configure_repos({MONOREPO: GIGI, DOTFILES: "dotfiles/crew/marsha"})
        self.open_pr(number=1, comments=[comment("c1", "jose", "monorepo ask")])
        self.open_pr(
            repo=DOTFILES, number=9, comments=[comment("c2", "sam", "dotfiles ask")]
        )
        self.run_plugin()
        [to_gigi] = self.mails(GIGI)
        [to_marsha] = self.mails("dotfiles/crew/marsha")
        self.assertIn("monorepo ask", to_gigi["body"])
        self.assertNotIn("dotfiles ask", to_gigi["body"])
        self.assertIn("dotfiles ask", to_marsha["body"])

    def test_only_rivers_own_open_prs_are_listed(self):
        self.open_pr(comments=[comment("c1", "jose")])
        self.run_plugin()
        listing = next(
            call
            for call in map(
                json.loads, (self.gh_home / "calls.jsonl").read_text().splitlines()
            )
            if call[:2] == ["pr", "list"]
        )
        self.assertIn(RIVER, listing)
        self.assertEqual(listing[listing.index("--state") + 1], "open")


class HandedOff(PrFeedbackTest):
    """A PR with the handed-off label belongs to someone else; River's agents stop."""

    def test_a_handed_off_pr_gets_no_digest_and_no_escalation(self):
        self.open_pr(
            labels=["handed-off"],
            comments=[comment("c1", "jose", "old ask", at=ago(hours=9))],
        )
        self.run_plugin()
        self.assertEqual(self.mails(PHAGEY), [])
        self.assertFalse(
            any("old ask" in mail["body"] for mail in self.mails()),
            "feedback on a handed-off PR was reported",
        )

    def test_other_labels_do_not_stop_the_watch(self):
        self.open_pr(
            labels=["risk:high", "app:engine"], comments=[comment("c1", "jose")]
        )
        self.run_plugin()
        self.assertEqual(len(self.mails(GIGI)), 1)

    def test_a_newly_handed_off_pr_is_mailed_to_its_owner_once(self):
        url = self.open_pr(number=7700, labels=["handed-off"], assignees=["wils"])
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("handed-off", mail["subject"])
        self.assertIn("ArcadeAI/monorepo#7700", mail["body"])
        self.assertIn(url, mail["body"])
        self.assertIn("@wils", mail["body"])
        self.assertIn(
            "River's agents will no longer push, reply or post here", mail["body"]
        )
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(GIGI)), 1)

    def test_a_handed_off_pr_without_an_assignee_asks_the_owner_to_name_who(self):
        self.open_pr(labels=["handed-off"])
        self.run_plugin()
        [mail] = self.mails(GIGI)
        self.assertIn("no assignee", mail["body"])

    def test_a_pr_that_gains_the_label_is_noticed_and_dropped_from_state(self):
        self.open_pr(comments=[comment("c1", "jose", at=ago(hours=3, minutes=50))])
        self.run_plugin()
        self.assertIn("ArcadeAI/monorepo#7678", self.state()["prs"])
        self.listings.clear()
        self.open_pr(
            labels=["handed-off"],
            comments=[comment("c1", "jose", at=ago(hours=3, minutes=50))],
        )
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertNotIn("ArcadeAI/monorepo#7678", self.state()["prs"])
        self.assertEqual(
            self.mails(PHAGEY), [], "escalated feedback on a handed-off PR"
        )
        takeover = [m for m in self.mails(GIGI) if "handed-off" in m["subject"]]
        self.assertEqual(len(takeover), 1)

    def test_a_pr_handed_back_and_handed_off_again_is_mailed_again(self):
        self.open_pr(labels=["handed-off"])
        self.run_plugin()
        self.listings.clear()
        self.open_pr()
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.listings.clear()
        self.open_pr(labels=["handed-off"])
        self.run_plugin(now=NOW + timedelta(hours=1))
        self.assertEqual(len(self.mails(GIGI)), 2)

    def test_a_dry_run_mails_and_records_no_takeover(self):
        (self.home / "DELIVER").unlink()
        self.open_pr(labels=["handed-off"])
        self.run_plugin()
        self.assertEqual(self.mails(), [])
        self.assertIn("handed-off", (self.home / "dry-run.log").read_text())
        (self.home / "DELIVER").touch()
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(GIGI)), 1)

    def test_a_failed_takeover_mail_is_retried_next_run(self):
        self.open_pr(labels=["handed-off"])
        (self.gt_home / "FAIL").touch()
        self.assertEqual(self.run_plugin().returncode, 1)
        (self.gt_home / "FAIL").unlink()
        (self.gt_home / "calls.jsonl").unlink()
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(GIGI)), 1)

    def test_a_repo_that_cannot_be_read_keeps_what_it_knew_about_takeovers(self):
        self.open_pr(labels=["handed-off"])
        self.run_plugin()
        (self.gh_home / "FAIL").touch()
        self.run_plugin(now=NOW + timedelta(minutes=30))
        (self.gh_home / "FAIL").unlink()
        (self.gt_home / "calls.jsonl").unlink()
        self.run_plugin(now=NOW + timedelta(hours=1))
        self.assertEqual(self.mails(), [])


class DryRun(PrFeedbackTest):
    def test_without_deliver_nothing_is_mailed_and_nothing_is_recorded(self):
        (self.home / "DELIVER").unlink()
        self.open_pr(comments=[comment("c1", "jose", "wake up")])
        result = self.run_plugin()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.mails(), [])
        self.assertIn("wake up", (self.home / "dry-run.log").read_text())
        (self.home / "DELIVER").touch()
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(GIGI)), 1)


class Failures(PrFeedbackTest):
    def test_a_failed_mail_is_retried_next_run(self):
        self.open_pr(comments=[comment("c1", "jose")])
        (self.gt_home / "FAIL").touch()
        result = self.run_plugin()
        self.assertEqual(result.returncode, 1)
        (self.gt_home / "FAIL").unlink()
        (self.gt_home / "calls.jsonl").unlink()
        self.run_plugin(now=NOW + timedelta(minutes=30))
        self.assertEqual(len(self.mails(GIGI)), 1)

    def test_one_unreadable_pr_does_not_hide_the_others(self):
        self.open_pr(number=1, comments=[comment("c1", "jose", "good one")])
        self.listings[MONOREPO].append(
            {"number": 2, "title": "broken", "url": "u", "labels": [], "assignees": []}
        )
        (self.gh_home / f"list_{MONOREPO.replace('/', '_')}.json").write_text(
            json.dumps(self.listings[MONOREPO])
        )
        result = self.run_plugin()
        self.assertEqual(result.returncode, 1)
        self.assertIn("#2", result.stderr)
        [mail] = self.mails(GIGI)
        self.assertIn("good one", mail["body"])

    def test_the_fifth_failed_run_in_a_row_escalates_once(self):
        (self.gh_home / "FAIL").touch()
        for run_number in range(1, 7):
            result = self.run_plugin(now=NOW + timedelta(minutes=30 * run_number))
            self.assertEqual(result.returncode, 1)
            self.assertEqual(len(self.escalations()), 1 if run_number >= 5 else 0)

    def test_failure_escalation_is_retried_until_it_succeeds(self):
        (self.gh_home / "FAIL").touch()
        for run_number in range(4):
            self.run_plugin(now=NOW + timedelta(minutes=30 * run_number))
        (self.gt_home / "FAIL").touch()
        self.run_plugin(now=NOW + timedelta(hours=2))
        (self.gt_home / "FAIL").unlink()
        (self.gt_home / "calls.jsonl").unlink()
        self.run_plugin(now=NOW + timedelta(hours=2, minutes=30))
        self.assertEqual(len(self.escalations()), 1)
        self.run_plugin(now=NOW + timedelta(hours=3))
        self.assertEqual(len(self.escalations()), 1)

    def test_a_dry_run_never_escalates_for_real(self):
        (self.home / "DELIVER").unlink()
        (self.gh_home / "FAIL").touch()
        for run_number in range(6):
            self.run_plugin(now=NOW + timedelta(minutes=30 * run_number))
        self.assertEqual(self.escalations(), [])
        self.assertIn("WOULD ESCALATE", (self.home / "dry-run.log").read_text())

    def test_a_missing_gh_counts_as_a_failed_run(self):
        self.env["PR_FEEDBACK_GH"] = "/nonexistent/gh"
        result = self.run_plugin()
        self.assertEqual(result.returncode, 1)
        self.assertIn("gh", result.stderr)
        self.assertEqual(self.state()["consecutive_failures"], 1)

    def test_a_good_run_resets_the_failure_count(self):
        (self.gh_home / "FAIL").touch()
        for run_number in range(4):
            self.run_plugin(now=NOW + timedelta(minutes=30 * run_number))
        (self.gh_home / "FAIL").unlink()
        self.assertEqual(self.run_plugin(now=NOW + timedelta(hours=3)).returncode, 0)
        self.assertEqual(self.state()["consecutive_failures"], 0)


if __name__ == "__main__":
    unittest.main()
