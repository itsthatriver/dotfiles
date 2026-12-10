"""Fixture tests for sweep.py. Run: python3 -m unittest discover gastown/plugins/phagey-sweep"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RIVER = "abe159f5-c8a6-47fd-8d84-f9ee12fe4a02"
SIGNATURE = "\\~ Δ Delta, downstream of River"

FAKE_GT = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    home = Path(os.environ["FAKE_GT_HOME"])
    args = sys.argv[1:]
    with (home / "calls.jsonl").open("a") as calls:
        calls.write(json.dumps({"args": args}) + "\\n")
    if args[:2] == ["mail", "send"]:
        if (home / "MAIL_FAILS").exists():
            sys.exit("gt mail is down")
    elif args[:2] == ["refinery", "status"]:
        state = (home / "refinery").read_text() if (home / "refinery").exists() else "stopped"
        if state == "garbled":
            print("something unexpected")
        else:
            print(f"Refinery: monorepo\\n\\n  State: {state}\\n\\n  Queue: 0 pending")
    """
)

# The refinery prints a symbol before the state; the fake mimics that.
STOPPED = "○ stopped"
RUNNING = "● running"
GARBLED = "garbled"


def comment(
    comment_id="c1",
    body="phagey: please look at this",
    author=RIVER,
    issue="PLT-7",
    created_at="2026-11-23T10:00:00.000Z",
):
    """A comment as Linear.list_comments returns it. "issue" is fixture only:
    it says which issue's comments the comment belongs to."""
    return {
        "id": comment_id,
        "body": body,
        "createdAt": created_at,
        "updatedAt": created_at,
        "parentId": None,
        "resolvedAt": None,
        "author": {"id": author, "name": "River" if author == RIVER else "Evan"},
        "onBehalfOf": None,
        "issue": issue,
    }


def first_line(answer):
    return answer.splitlines()[0]


def reads(answer):
    """The read lines after begin's CURSOR or plan's FETCH, keyed like
    ("LIST", "plt") or ("COMMENTS", "PLT-7")."""
    found = {}
    for line in answer.splitlines()[1:]:
        kind, name, inputs = line.split(" ", 2)
        found[(kind, name)] = json.loads(inputs)
    return found


def listed(ident, updated_at="2026-11-23T10:10:00.000Z"):
    """An issue as Linear.list_issues returns it with fields id, updatedAt, url."""
    return {
        "id": ident,
        "updatedAt": updated_at,
        "url": f"https://linear.example.test/issue/{ident}",
    }


def issues_page(*issues, has_next_page=False):
    result = {"issues": list(issues), "hasNextPage": has_next_page}
    if has_next_page:
        result["cursor"] = "next-issues"
    return result


def comments_page(*comments, has_next_page=False):
    found = [{k: v for k, v in c.items() if k != "issue"} for c in comments]
    result = {"comments": found, "hasNextPage": has_next_page}
    if has_next_page:
        result["cursor"] = "next-comments"
    return result


def mention(number=12, body="phagey: please review", kind="thread"):
    return {
        "kind": kind,
        "repo": "ArcadeAI/monorepo",
        "number": number,
        "id": 900 + number,
        "created_at": "2026-11-23T10:00:00Z",
        "url": f"https://github.example.test/ArcadeAI/monorepo/pull/{number}#c",
        "path": None,
        "line": None,
        "body": body,
    }


class SweepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "runtime"
        self.gt_home = root / "gt"
        self.gt_home.mkdir()
        self.town = root / "town"
        self.town.mkdir()

        fake_gt = root / "gt-bin"
        fake_gt.write_text(FAKE_GT)
        fake_gt.chmod(0o755)

        self.gh_output = root / "gh-output"
        self.gh_output.write_text("")
        self.gh_calls = root / "gh-calls"
        self.gh_script = self.script(
            root / "gh-mentions.sh",
            f'echo "$@" >> {self.gh_calls}\n'
            f"cat {self.gh_output}\n"
            f"[ -f {root}/GH_FAILS ] && exit 1\nexit 0\n",
        )
        self.delegates_output = root / "delegates-output"
        self.delegates_output.write_text("")
        self.delegates_script = self.script(
            root / "check-delegates.sh",
            f"cat {self.delegates_output}\n"
            f"[ -s {self.delegates_output} ] && exit 1\nexit 0\n",
        )
        self.root = root

        self.env = {
            "PHAGEY_SWEEP_HOME": str(self.home),
            "PHAGEY_SWEEP_GT": str(fake_gt),
            "PHAGEY_SWEEP_TOWN": str(self.town),
            "PHAGEY_SWEEP_GH_SCRIPT": str(self.gh_script),
            "PHAGEY_SWEEP_DELEGATES_SCRIPT": str(self.delegates_script),
            "PHAGEY_SWEEP_DISK_PATH": str(root),
            "PHAGEY_SWEEP_MIN_DISK_GIB": "0",
            "FAKE_GT_HOME": str(self.gt_home),
        }
        os.environ.update(self.env)
        sys.path.insert(0, str(HERE))
        import sweep

        self.sweep = importlib.reload(sweep)
        self.set_clock("2026-11-23T10:30:00.000Z")

    def tearDown(self):
        sys.path.remove(str(HERE))
        for key in self.env:
            os.environ.pop(key, None)
        os.environ.pop("PHAGEY_SWEEP_RIVER_ID", None)
        os.environ.pop("PHAGEY_SWEEP_MAX_FETCH", None)
        self.tmp.cleanup()

    @staticmethod
    def script(path, body):
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o755)
        return path

    def set_clock(self, stamp):
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        self.sweep.now = lambda: moment

    def deliver_for_real(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "DELIVER").touch()

    def set_refinery(self, state):
        (self.gt_home / "refinery").write_text(state)

    def set_gh(self, *mentions):
        self.gh_output.write_text("".join(json.dumps(m) + "\n" for m in mentions))

    def sweep_once(self, plt=(), handle=(), created=()):
        """One dog run: begin, list each feed, plan, read the comments of each
        issue the plan names, run. Each feed lists the issues its comments are on;
        handle comments are on issues assigned to River."""
        answer = self.sweep.command_begin()
        if answer == "BUSY":
            return answer
        on_issue = {}
        for feed, comments in (
            ("plt", plt),
            ("assigned", handle),
            ("created", created),
        ):
            for item in comments:
                on_issue.setdefault(item["issue"], {})[item["id"]] = item
            idents = dict.fromkeys(item["issue"] for item in comments)
            # Each issue was updated just now, inside the run's window.
            just_now = self.sweep.format_time(self.sweep.now())
            self.list_feed(feed, *[listed(ident, just_now) for ident in idents])
        for ident in first_line(self.sweep.command_plan()).split()[1:]:
            self.read_comments(ident, *on_issue.get(ident, {}).values())
        return self.sweep.command_run()

    def list_feed(self, feed, *issues, has_next_page=False):
        page = issues_page(*issues, has_next_page=has_next_page)
        return self.sweep.command_ingest(feed, json.dumps(page))

    def read_comments(self, ident, *comments, has_next_page=False):
        page = comments_page(*comments, has_next_page=has_next_page)
        return self.sweep.command_comments(ident, json.dumps(page))

    def list_every_feed(self, *plt_issues):
        self.list_feed("plt", *plt_issues)
        self.list_feed("assigned")
        self.list_feed("created")

    def mails(self):
        return [
            call["args"]
            for call in self.gt_calls()
            if call["args"][:2] == ["mail", "send"]
        ]

    def gt_calls(self):
        calls = self.gt_home / "calls.jsonl"
        return (
            [json.loads(line) for line in calls.read_text().splitlines()]
            if calls.exists()
            else []
        )

    def digest(self):
        args = self.mails()[-1]
        return args[args.index("-m") + 1]

    def subject(self):
        args = self.mails()[-1]
        return args[args.index("-s") + 1]

    def state(self):
        return json.loads((self.home / "state.json").read_text())

    def dry_run_log(self):
        return (self.home / "dry-run.log").read_text()


class LinearFiltering(SweepTest):
    def test_keeps_rivers_comment_on_plt(self):
        self.deliver_for_real()
        self.sweep_once(plt=[comment(body="phagey: can you chase this?")])
        self.assertEqual(self.subject(), "phagey-sweep: 1 items")
        self.assertIn("PLT-7", self.digest())
        self.assertIn("phagey: can you chase this?", self.digest())

    def test_keeps_a_plt_comment_that_starts_with_a_crew_mention(self):
        self.deliver_for_real()
        self.sweep_once(
            plt=[comment("c1", "@gigi chase this"), comment("c2", "@phagey too")]
        )
        self.assertEqual(self.subject(), "phagey-sweep: 2 items")

    def test_drops_a_plain_plt_comment(self):
        # Agents post as River, unsigned; only a prefix marks River talking to one.
        self.deliver_for_real()
        self.sweep_once(plt=[comment(body="Can you chase this?")])
        self.assertEqual(self.mails(), [])

    def test_drops_a_plt_comment_whose_prefix_comes_later(self):
        self.deliver_for_real()
        self.sweep_once(
            plt=[
                comment("c1", "Done, cc @gigi"),
                comment("c2", "Notes for phagey: later"),
                comment("c3", "@marsha take this"),
            ]
        )
        self.assertEqual(self.mails(), [])

    def test_prefix_ignores_leading_whitespace_and_case(self):
        self.deliver_for_real()
        self.sweep_once(
            plt=[comment("c1", "  \n PHAGEY: go"), comment("c2", "\t@Gigi go")]
        )
        self.assertEqual(self.subject(), "phagey-sweep: 2 items")

    def test_drops_other_peoples_comments(self):
        self.deliver_for_real()
        self.sweep_once(plt=[comment(author="evan-linear-id")])
        self.assertEqual(self.mails(), [])

    def test_river_is_known_by_her_linear_user_id_not_her_name(self):
        self.deliver_for_real()
        impostor = comment(author="evan-linear-id")
        impostor["author"]["name"] = "River"
        self.sweep_once(plt=[impostor])
        self.assertEqual(self.mails(), [])

    def test_drops_comments_created_before_the_cursor(self):
        # The issue was updated in the window, but this comment is older.
        self.deliver_for_real()
        self.sweep_once(plt=[comment(created_at="2026-11-22T09:00:00.000Z")])
        self.assertEqual(self.mails(), [])

    def test_drops_agent_signed_comments_in_both_escaped_forms(self):
        self.deliver_for_real()
        self.sweep_once(
            plt=[
                comment("c1", "Done.\n\n~ Δ Delta, downstream of River"),
                comment("c2", "Done.\n\n" + SIGNATURE),
            ]
        )
        self.assertEqual(self.mails(), [])

    def test_handle_feed_keeps_phagey_colon_comments_outside_plt(self):
        self.deliver_for_real()
        self.sweep_once(handle=[comment("c9", "phagey: check this", issue="TOO-5")])
        self.assertIn("phagey: check this", self.digest())
        self.assertIn("Linear TOO: TOO-5", self.digest())

    def test_issues_river_created_are_read_too(self):
        self.deliver_for_real()
        self.sweep_once(created=[comment("c9", "phagey: and this", issue="ML-3")])
        self.assertIn("phagey: and this", self.digest())

    def test_handle_feeds_leave_plt_to_the_plt_feed(self):
        self.sweep.command_begin()
        self.list_feed("plt", listed("PLT-7"))
        self.list_feed("assigned", listed("PLT-7"), listed("PLT-8"), listed("TOO-5"))
        self.list_feed("created", listed("TOO-5"), listed("RIV-3"), listed("ML-3"))
        self.assertEqual(
            first_line(self.sweep.command_plan()), "FETCH PLT-7 TOO-5 ML-3"
        )

    def test_handle_feed_drops_comments_without_the_handle(self):
        self.deliver_for_real()
        self.sweep_once(handle=[comment("c9", "just a note", issue="TOO-5")])
        self.assertEqual(self.mails(), [])

    def test_handle_feed_drops_comments_where_the_handle_comes_later(self):
        self.deliver_for_real()
        self.sweep_once(
            handle=[comment("c9", "Notes for phagey: later", issue="TOO-5")]
        )
        self.assertEqual(self.mails(), [])

    def test_handle_match_ignores_case(self):
        self.deliver_for_real()
        self.sweep_once(handle=[comment("c9", "Phagey: hi", issue="TOO-5")])
        self.assertEqual(len(self.mails()), 1)

    def test_never_duplicates_riv(self):
        # riv-relay already carries RIV; a "phagey:" there must not mail twice.
        self.deliver_for_real()
        self.sweep_once(
            plt=[comment("c1", "phagey: on RIV", issue="RIV-130")],
            handle=[comment("c2", "phagey: do both", issue="RIV-130")],
        )
        self.assertEqual(self.mails(), [])

    def test_a_comment_in_both_feeds_is_one_item(self):
        self.deliver_for_real()
        both = comment("c1", "phagey: look at PLT-7")
        self.sweep_once(plt=[both], handle=[both])
        self.assertEqual(self.subject(), "phagey-sweep: 1 items")

    def test_digest_carries_source_issue_url_author_and_300_characters(self):
        self.deliver_for_real()
        self.sweep_once(plt=[comment(body="phagey: " + "x" * 500)])
        digest = self.digest()
        self.assertIn("Linear PLT", digest)
        self.assertIn("PLT-7", digest)
        self.assertIn("https://linear.example.test/issue/PLT-7#comment-c1", digest)
        self.assertIn("Author: River", digest)
        self.assertIn("phagey: " + "x" * 292, digest)
        self.assertNotIn("x" * 293, digest)

    def test_unexpected_user_shape_is_dropped_not_crashed(self):
        self.deliver_for_real()
        broken = comment()
        broken["author"] = None
        self.sweep_once(plt=[broken])
        self.assertEqual(self.mails(), [])


class RiverIdentity(SweepTest):
    def test_river_is_her_linear_user_id_by_default(self):
        self.assertEqual(self.sweep.river_id(), RIVER)

    def test_the_river_id_can_be_overridden(self):
        os.environ["PHAGEY_SWEEP_RIVER_ID"] = "someone-else"
        self.deliver_for_real()
        self.sweep_once(plt=[comment(author="someone-else")])
        self.assertEqual(len(self.mails()), 1)


class GitHubMentions(SweepTest):
    def test_each_output_line_is_a_mention(self):
        self.deliver_for_real()
        self.set_gh(mention(12), mention(13, "phagey: second"))
        self.sweep_once()
        digest = self.digest()
        self.assertEqual(self.subject(), "phagey-sweep: 2 items")
        self.assertIn("GitHub thread", digest)
        self.assertIn("ArcadeAI/monorepo#12", digest)
        self.assertIn("https://github.example.test/ArcadeAI/monorepo/pull/12#c", digest)
        self.assertIn("phagey: second", digest)

    def test_script_gets_the_cursor_as_a_second_precision_cutoff(self):
        self.sweep_once()
        # first run looks back 24h from the clock, 2026-11-23T10:30:00Z
        self.assertEqual(self.gh_calls.read_text().strip(), "2026-11-22T10:30:00Z")

    def test_a_line_that_is_not_json_is_still_a_mention(self):
        self.deliver_for_real()
        self.gh_output.write_text("something odd\n")
        self.sweep_once()
        self.assertIn("something odd", self.digest())

    def test_a_fetch_error_line_holds_the_cursor_and_is_not_a_mention(self):
        self.deliver_for_real()
        self.sweep_once()
        cursor = self.state()["cursor"]
        self.gh_output.write_text(
            json.dumps(
                {"error": "fetch failed", "repo": "ArcadeAI/mlops", "kind": "thread"}
            )
            + "\n"
        )
        self.set_clock("2026-11-23T11:30:00.000Z")
        self.sweep_once()
        self.assertEqual(self.mails(), [])
        self.assertEqual(self.state()["cursor"], cursor)
        self.assertEqual(self.state()["consecutive_failures"], 1)

    def test_a_failing_script_holds_the_cursor(self):
        self.deliver_for_real()
        self.sweep_once()
        cursor = self.state()["cursor"]
        (self.root / "GH_FAILS").touch()
        self.set_clock("2026-11-23T11:30:00.000Z")
        self.sweep_once()
        self.assertEqual(self.state()["cursor"], cursor)
        self.assertEqual(self.state()["consecutive_failures"], 1)

    def test_third_github_failure_in_a_row_mails_phagey(self):
        self.deliver_for_real()
        (self.root / "GH_FAILS").touch()
        for minute in ("10:30", "11:00", "11:30"):
            self.set_clock(f"2026-11-23T{minute}:00.000Z")
            self.sweep_once()
        self.assertEqual(len(self.mails()), 1)
        self.assertIn("GitHub", self.digest())
        self.assertIn("3 runs in a row", self.digest())

    def test_mentions_are_not_resent_while_the_cursor_is_held(self):
        self.deliver_for_real()
        self.set_gh(mention(12))
        (self.root / "GH_FAILS").touch()
        self.sweep_once()
        self.sweep_once()
        self.assertEqual(len(self.mails()), 1)


class Health(SweepTest):
    def test_low_disk_is_an_item(self):
        self.deliver_for_real()
        os.environ["PHAGEY_SWEEP_MIN_DISK_GIB"] = "100000000"
        self.sweep_once()
        self.assertIn("disk", self.digest().lower())
        self.assertIn("GiB", self.digest())

    def test_plenty_of_disk_is_silent(self):
        self.deliver_for_real()
        self.sweep_once()
        self.assertEqual(self.mails(), [])

    def test_a_running_monorepo_refinery_is_an_item(self):
        self.deliver_for_real()
        self.set_refinery(RUNNING)
        self.sweep_once()
        self.assertIn("refinery", self.digest().lower())

    def test_a_stopped_refinery_is_silent(self):
        self.deliver_for_real()
        self.set_refinery(STOPPED)
        self.sweep_once()
        self.assertEqual(self.mails(), [])

    def test_unreadable_refinery_status_is_an_item(self):
        self.deliver_for_real()
        self.set_refinery(GARBLED)
        self.sweep_once()
        self.assertIn("refinery", self.digest().lower())
        self.assertIn("unreadable", self.digest().lower())

    def test_flagged_delegates_are_items(self):
        self.deliver_for_real()
        self.delegates_output.write_text(
            "DOWN gs/crew/drummer\nPROMPT dotfiles/crew/marsha\n"
        )
        self.sweep_once()
        self.assertIn("DOWN gs/crew/drummer", self.digest())
        self.assertIn("PROMPT dotfiles/crew/marsha", self.digest())
        self.assertEqual(self.subject(), "phagey-sweep: 2 items")

    def test_a_health_problem_is_mailed_once_then_reminded_after_six_hours(self):
        self.deliver_for_real()
        self.set_refinery(RUNNING)
        self.sweep_once()
        self.set_clock("2026-11-23T11:00:00.000Z")
        self.sweep_once()
        self.assertEqual(len(self.mails()), 1)
        self.set_clock("2026-11-23T16:31:00.000Z")
        self.sweep_once()
        self.assertEqual(len(self.mails()), 2)

    def test_a_cleared_problem_is_mailed_again_if_it_returns(self):
        self.deliver_for_real()
        self.set_refinery(RUNNING)
        self.sweep_once()
        self.set_refinery(STOPPED)
        self.sweep_once()
        self.set_refinery(RUNNING)
        self.sweep_once()
        self.assertEqual(len(self.mails()), 2)


class Cursor(SweepTest):
    def test_first_run_looks_back_a_day(self):
        self.assertEqual(
            first_line(self.sweep.command_begin()), "CURSOR 2026-11-22T10:30:00.000Z"
        )

    def test_cursor_advances_to_run_start_minus_overlap(self):
        self.deliver_for_real()
        self.sweep_once()
        self.assertEqual(self.state()["cursor"], "2026-11-23T10:25:00.000Z")
        self.assertEqual(
            first_line(self.sweep.command_begin()), "CURSOR 2026-11-23T10:25:00.000Z"
        )

    def test_cursor_never_moves_backwards(self):
        self.deliver_for_real()
        self.sweep_once()
        self.set_clock("2026-11-23T10:00:00.000Z")
        self.sweep_once()
        self.assertEqual(self.state()["cursor"], "2026-11-23T10:25:00.000Z")

    def test_overlap_does_not_resend_a_comment_already_mailed(self):
        self.deliver_for_real()
        # Created inside the 5-minute overlap, so the next run reads it again.
        again = comment("c1", created_at="2026-11-23T10:27:00.000Z")
        self.sweep_once(plt=[again])
        self.set_clock("2026-11-23T11:00:00.000Z")
        self.sweep_once(plt=[again])
        self.assertEqual(len(self.mails()), 1)

    def test_a_failed_send_keeps_the_cursor_and_retries_the_item(self):
        self.deliver_for_real()
        (self.gt_home / "MAIL_FAILS").touch()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep_once(plt=[comment()])
        self.assertFalse((self.home / "state.json").exists())
        (self.gt_home / "MAIL_FAILS").unlink()
        self.sweep_once(plt=[comment()])
        self.assertIn("PLT-7", self.digest())

    def test_seen_ids_are_pruned_after_a_week(self):
        self.deliver_for_real()
        self.sweep_once(plt=[comment("old")])
        self.set_clock("2026-12-01T10:30:00.000Z")
        self.sweep_once()
        self.assertEqual(self.state()["seen"], {})


class DeliveryGate(SweepTest):
    def test_without_deliver_nothing_is_sent_and_the_digest_is_logged(self):
        self.sweep_once(plt=[comment(body="phagey: please look")])
        self.assertEqual(self.mails(), [])
        log = self.dry_run_log()
        self.assertIn("WOULD SEND to monorepo/crew/phagey", log)
        self.assertIn("Subject: phagey-sweep: 1 items", log)
        self.assertIn("phagey: please look", log)

    def test_dry_run_still_advances_state(self):
        self.sweep_once(plt=[comment()])
        self.assertEqual(self.state()["cursor"], "2026-11-23T10:25:00.000Z")

    def test_with_deliver_one_mail_goes_to_phagey(self):
        self.deliver_for_real()
        self.set_gh(mention())
        self.sweep_once(plt=[comment()])
        self.assertEqual(len(self.mails()), 1)
        self.assertEqual(self.mails()[0][2], "monorepo/crew/phagey")

    def test_nothing_found_sends_nothing_and_logs_nothing(self):
        self.sweep_once()
        self.assertEqual(self.mails(), [])
        self.assertFalse((self.home / "dry-run.log").exists())

    def test_summary_line_counts_items(self):
        self.assertEqual(
            self.sweep_once(plt=[comment()]),
            "phagey-sweep: 1 item(s) logged to dry-run.log",
        )
        self.deliver_for_real()
        self.assertEqual(
            self.sweep_once(plt=[comment("c2", created_at="2026-11-23T10:28:00.000Z")]),
            "phagey-sweep: 1 item(s) sent",
        )
        self.assertEqual(self.sweep_once(), "phagey-sweep: nothing to report")


class Robustness(SweepTest):
    def test_overlapping_run_is_told_busy(self):
        self.sweep.command_begin()
        self.assertEqual(self.sweep.command_begin(), "BUSY")

    def test_a_dead_runs_lease_expires(self):
        self.sweep.command_begin()
        # the lease's age is its file mtime, so age the file rather than the clock
        lease = self.home / "run.lease"
        old = lease.stat().st_mtime - 3600
        os.utime(lease, (old, old))
        self.assertTrue(self.sweep.command_begin().startswith("CURSOR"))

    def test_run_releases_the_lease(self):
        self.sweep_once()
        self.assertTrue(self.sweep.command_begin().startswith("CURSOR"))

    def test_plan_without_every_feed_listed_fails_loudly(self):
        self.sweep.command_begin()
        self.list_feed("plt")
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_plan()

    def test_run_without_a_plan_fails_loudly(self):
        self.sweep.command_begin()
        self.list_every_feed()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_run()

    def test_run_fails_loudly_when_a_planned_issue_was_not_read(self):
        self.sweep.command_begin()
        self.list_every_feed(listed("PLT-7"))
        self.sweep.command_plan()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_run()

    def test_comments_for_an_issue_outside_the_plan_are_rejected(self):
        self.sweep.command_begin()
        self.list_every_feed(listed("PLT-7"))
        self.sweep.command_plan()
        with self.assertRaises(self.sweep.SweepError):
            self.read_comments("PLT-8", comment(issue="PLT-8"))

    def test_results_in_the_gateway_envelope_are_read(self):
        self.deliver_for_real()
        self.sweep.command_begin()
        for feed, issues in (
            ("plt", [listed("PLT-7")]),
            ("assigned", []),
            ("created", []),
        ):
            raw = json.dumps({"result": json.dumps(issues_page(*issues))})
            self.sweep.command_ingest(feed, raw)
        self.assertEqual(first_line(self.sweep.command_plan()), "FETCH PLT-7")
        raw = json.dumps({"result": json.dumps(comments_page(comment()))})
        self.sweep.command_comments("PLT-7", raw)
        self.sweep.command_run()
        self.assertEqual(self.subject(), "phagey-sweep: 1 items")

    def test_a_truncation_is_flagged_on_every_run_it_happens(self):
        self.deliver_for_real()
        for clock in ("2026-11-23T10:30:00.000Z", "2026-11-23T11:30:00.000Z"):
            self.set_clock(clock)
            self.sweep.command_begin()
            self.list_feed("plt", has_next_page=True)
            self.list_feed("assigned")
            self.list_feed("created")
            self.sweep.command_plan()
            self.sweep.command_run()
        self.assertEqual(len(self.mails()), 2)

    def test_an_auth_link_instead_of_issues_is_rejected(self):
        self.sweep.command_begin()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_ingest(
                "plt", json.dumps({"authorization_url": "https://example.test/auth"})
            )

    def test_an_auth_link_instead_of_comments_is_rejected(self):
        self.sweep.command_begin()
        self.list_every_feed(listed("PLT-7"))
        self.sweep.command_plan()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_comments(
                "PLT-7", json.dumps({"authorization_url": "https://example.test/auth"})
            )

    def test_non_json_is_rejected(self):
        self.sweep.command_begin()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_ingest("plt", "Please sign in at https://example.test")

    def test_unknown_feed_is_rejected(self):
        self.sweep.command_begin()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_ingest("rubbish", json.dumps(issues_page()))

    def test_extra_pages_are_all_read(self):
        self.deliver_for_real()
        self.sweep.command_begin()
        self.list_feed("plt", listed("PLT-7"), has_next_page=True)
        self.list_feed("plt", listed("PLT-8"))
        self.list_feed("assigned")
        self.list_feed("created")
        self.assertEqual(first_line(self.sweep.command_plan()), "FETCH PLT-7 PLT-8")
        self.read_comments("PLT-7", comment("c1"), has_next_page=True)
        self.read_comments("PLT-7", comment("c2"))
        self.read_comments("PLT-8", comment("c3", issue="PLT-8"))
        self.sweep.command_run()
        self.assertEqual(self.subject(), "phagey-sweep: 3 items")

    def test_stopping_with_more_pages_available_is_flagged_not_hidden(self):
        self.deliver_for_real()
        self.sweep.command_begin()
        self.list_feed("plt", listed("PLT-7"), has_next_page=True)
        self.list_feed("assigned")
        self.list_feed("created")
        self.sweep.command_plan()
        self.read_comments("PLT-7", comment("c1"))
        self.sweep.command_run()
        self.assertIn("not read", self.digest())

    def test_fail_counts_and_stays_quiet_until_the_third(self):
        self.deliver_for_real()
        self.sweep.command_fail("plt read: boom")
        self.sweep.command_fail("plt read: boom")
        self.assertEqual(self.mails(), [])
        self.assertEqual(self.state()["consecutive_failures"], 2)

    def test_third_consecutive_failure_mails_phagey_with_the_reason(self):
        self.deliver_for_real()
        for _ in range(3):
            self.sweep.command_fail("plt read: needs authorization")
        self.assertEqual(len(self.mails()), 1)
        self.assertEqual(self.mails()[0][2], "monorepo/crew/phagey")
        self.assertIn("3 runs in a row", self.subject())
        self.assertIn("plt read: needs authorization", self.digest())

    def test_a_fourth_failure_does_not_mail_again(self):
        self.deliver_for_real()
        for _ in range(4):
            self.sweep.command_fail("boom")
        self.assertEqual(len(self.mails()), 1)

    def failure_mails(self):
        return [m for m in self.mails() if "failing" in m[m.index("-s") + 1]]

    def test_a_failure_mail_that_fails_to_send_is_retried_on_the_next_failure(self):
        # The outage being reported can take mail down too; one lost send must not
        # silence the whole streak.
        self.deliver_for_real()
        self.sweep.command_fail("boom")
        self.sweep.command_fail("boom")
        (self.gt_home / "MAIL_FAILS").touch()
        with self.assertRaises(self.sweep.SweepError):
            self.sweep.command_fail("boom")
        (self.gt_home / "MAIL_FAILS").unlink()
        self.sweep.command_fail("boom")
        self.assertEqual(len(self.failure_mails()), 2)
        self.assertIn("4 runs in a row", self.subject())

    def test_a_new_failure_streak_mails_again(self):
        self.deliver_for_real()
        for _ in range(3):
            self.sweep.command_fail("boom")
        self.sweep_once()
        for _ in range(3):
            self.sweep.command_fail("boom")
        self.assertEqual(len(self.failure_mails()), 2)

    def test_a_good_run_resets_the_failure_count(self):
        self.sweep.command_fail("boom")
        self.sweep.command_fail("boom")
        self.sweep_once()
        self.assertEqual(self.state()["consecutive_failures"], 0)

    def test_fail_releases_the_lease(self):
        self.sweep.command_begin()
        self.sweep.command_fail("boom")
        self.assertTrue(self.sweep.command_begin().startswith("CURSOR"))

    def test_main_counts_a_rejected_ingest_as_a_failure(self):
        self.sweep.command_begin()
        sys.stdin = __import__("io").StringIO("not json")
        try:
            code = self.sweep.main(["sweep.py", "ingest", "plt"])
        finally:
            sys.stdin = sys.__stdin__
        self.assertEqual(code, 1)
        self.assertEqual(self.state()["consecutive_failures"], 1)

    def test_steps_after_a_failed_step_do_not_count_the_run_again(self):
        # A rejected page fails the run and releases its lease. The dog may still
        # call run or fail; those must not count the same run a second time, or
        # one bad page reads as two failed runs and mails phagey early.
        self.sweep.command_begin()
        sys.stdin = __import__("io").StringIO("not json")
        try:
            self.sweep.main(["sweep.py", "ingest", "plt"])
        finally:
            sys.stdin = sys.__stdin__
        self.assertEqual(self.sweep.main(["sweep.py", "run"]), 1)
        self.assertEqual(self.sweep.main(["sweep.py", "fail", "dog gave up"]), 1)
        self.assertEqual(self.state()["consecutive_failures"], 1)


class CarryOver(SweepTest):
    """An issue the run couldn't read stays on a list the next run reads first,
    and keeps the cursor it was skipped under, so the cursor moving on loses
    nothing. Only what is still unread after a few runs is mailed."""

    def setUp(self):
        super().setUp()
        self.deliver_for_real()

    def run_at(self, clock, *plt_issues, read=None, truncated=()):
        """One dog run listing plt_issues. read maps an issue to the comments
        returned for it; an issue in truncated comes back with pages left."""
        self.set_clock(clock)
        self.sweep.command_begin()
        self.list_every_feed(*plt_issues)
        planned = first_line(self.sweep.command_plan()).split()[1:]
        for ident in planned:
            self.read_comments(
                ident,
                *(read or {}).get(ident, ()),
                has_next_page=ident in truncated,
            )
        self.sweep.command_run()
        return planned

    def test_a_capped_issue_is_read_first_next_run_with_its_old_cursor(self):
        os.environ["PHAGEY_SWEEP_MAX_FETCH"] = "1"
        first = self.run_at(
            "2026-11-23T10:30:00.000Z", listed("PLT-7"), listed("PLT-8")
        )
        self.assertEqual(first, ["PLT-7"])
        self.assertEqual(self.mails(), [])
        self.assertEqual(
            self.state()["unread"]["PLT-8"]["after"], "2026-11-22T10:30:00.000Z"
        )
        # River replied on PLT-8 after the first cursor but before the new one.
        reply = comment("c8", issue="PLT-8", created_at="2026-11-23T10:10:00.000Z")
        second = self.run_at("2026-11-23T11:30:00.000Z", read={"PLT-8": [reply]})
        self.assertEqual(second, ["PLT-8"])
        self.assertIn("PLT-8", self.digest())
        self.assertEqual(self.state()["unread"], {})

    def test_the_cursor_still_advances_past_a_capped_run(self):
        os.environ["PHAGEY_SWEEP_MAX_FETCH"] = "1"
        self.run_at("2026-11-23T10:30:00.000Z", listed("PLT-7"), listed("PLT-8"))
        self.assertEqual(self.state()["cursor"], "2026-11-23T10:25:00.000Z")

    def test_an_issue_still_unread_after_three_runs_is_mailed_once_and_dropped(self):
        os.environ["PHAGEY_SWEEP_MAX_FETCH"] = "1"
        issues = [listed(f"PLT-{n}") for n in (1, 2, 3, 4)]
        self.run_at("2026-11-23T10:30:00.000Z", *issues)
        self.run_at("2026-11-23T11:30:00.000Z")
        self.assertEqual(self.mails(), [])
        self.run_at("2026-11-23T12:30:00.000Z")
        self.assertEqual(len(self.mails()), 1)
        self.assertIn("PLT-4", self.digest())
        self.assertIn("not read", self.digest())
        self.assertEqual(self.state()["unread"], {})
        self.run_at("2026-11-23T13:30:00.000Z")
        self.assertEqual(len(self.mails()), 1)

    def test_comments_with_newer_pages_unread_are_carried_then_flagged(self):
        # list_comments is newest first, so a truncated page whose oldest
        # comment is still after the cursor may hide newer-than-cursor comments.
        read = {"PLT-7": [comment("c1", body="just a note")]}
        self.run_at(
            "2026-11-23T10:30:00.000Z", listed("PLT-7"), read=read, truncated={"PLT-7"}
        )
        self.run_at("2026-11-23T11:30:00.000Z", read=read, truncated={"PLT-7"})
        self.assertEqual(self.mails(), [])
        self.assertIn("PLT-7", self.state()["unread"])
        self.run_at("2026-11-23T12:30:00.000Z", read=read, truncated={"PLT-7"})
        self.assertIn("PLT-7 had more comments that were not read", self.digest())
        self.assertEqual(self.state()["unread"], {})

    def test_pages_left_that_are_all_older_than_the_cursor_are_not_unread(self):
        old = comment("c1", created_at="2026-11-20T10:00:00.000Z")
        self.run_at(
            "2026-11-23T10:30:00.000Z",
            listed("PLT-7"),
            read={"PLT-7": [old]},
            truncated={"PLT-7"},
        )
        self.assertEqual(self.mails(), [])
        self.assertEqual(self.state()["unread"], {})

    def test_a_state_file_from_before_carry_over_still_loads(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "state.json").write_text(
            json.dumps(
                {
                    "cursor": "2026-11-23T09:00:00.000Z",
                    "consecutive_failures": 0,
                    "seen": {},
                    "health_reported": {},
                }
            )
        )
        self.run_at("2026-11-23T10:30:00.000Z", listed("PLT-7"))
        self.assertEqual(self.state()["unread"], {})


class FreshReads(SweepTest):
    """The gateway caches reads with byte-identical arguments, and the cursor
    holds still while reads fail, so every read varies an argument per run
    without changing which issues and comments count."""

    START = "2026-11-23T10:30:00.000Z"
    MINUTE_LATER = "2026-11-23T10:31:00.000Z"
    CURSOR = "2026-11-22T10:30:00.000Z"

    def begin_at(self, stamp):
        self.set_clock(stamp)
        return self.sweep.command_begin()

    def plan_at(self, stamp, *plt_issues):
        self.begin_at(stamp)
        self.list_every_feed(*plt_issues)
        answer = self.sweep.command_plan()
        self.sweep.command_fail("test: end the run here")
        return answer

    def test_each_listing_differs_a_minute_apart_while_the_cursor_holds(self):
        first = reads(self.begin_at(self.START))
        self.sweep.command_fail("plt read: boom")
        second = reads(self.begin_at(self.MINUTE_LATER))
        self.assertEqual(
            set(first), {("LIST", "plt"), ("LIST", "assigned"), ("LIST", "created")}
        )
        for key in first:
            self.assertNotEqual(first[key], second[key], key)

    def test_listings_reach_back_to_or_before_the_cursor(self):
        for stamp in (self.START, self.MINUTE_LATER, "2026-11-23T23:59:00.000Z"):
            for inputs in reads(self.begin_at(stamp)).values():
                self.assertLessEqual(inputs["updatedAt"], self.CURSOR)
            self.sweep.command_fail("test: end the run here")

    def test_listing_inputs_name_each_feed(self):
        listings = reads(self.begin_at(self.START))
        self.assertEqual(listings[("LIST", "plt")]["team"], "PLT")
        self.assertEqual(listings[("LIST", "assigned")]["assignee"], RIVER)
        self.assertEqual(listings[("LIST", "created")]["creator"], RIVER)
        for inputs in listings.values():
            self.assertEqual(inputs["fields"], ["id", "updatedAt", "url"])
            self.assertEqual(inputs["limit"], 50)

    def test_comment_reads_differ_a_minute_apart(self):
        first = reads(self.plan_at(self.START, listed("PLT-7")))
        second = reads(self.plan_at(self.MINUTE_LATER, listed("PLT-7")))
        self.assertEqual(set(first), {("COMMENTS", "PLT-7")})
        self.assertEqual(first[("COMMENTS", "PLT-7")]["issueId"], "PLT-7")
        self.assertNotEqual(first, second)

    def test_the_comment_limit_stays_between_25_and_35(self):
        limits = {
            reads(self.plan_at(f"2026-11-23T10:{minute:02d}:00.000Z", listed("PLT-7")))[
                ("COMMENTS", "PLT-7")
            ]["limit"]
            for minute in range(30, 60)
        }
        self.assertEqual(limits, set(range(25, 36)))

    def test_plan_skips_issues_the_earlier_bound_let_in(self):
        self.begin_at(self.START)
        self.list_every_feed(
            listed("PLT-7", "2026-11-22T10:29:00.000Z"),
            listed("PLT-8", "2026-11-22T10:31:00.000Z"),
        )
        self.assertEqual(first_line(self.sweep.command_plan()), "FETCH PLT-8")


if __name__ == "__main__":
    unittest.main()
