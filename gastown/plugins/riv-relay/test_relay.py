"""Fixture tests for relay.py. Run: python3 -m unittest discover gastown/plugins/riv-relay"""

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
SIGNATURE = "\\~ Δ Delta, downstream of River"
RIVER_LINEAR_ID = "abe159f5-c8a6-47fd-8d84-f9ee12fe4a02"
ISSUE_FIELDS = ("id", "uuid", "updatedAt", "title", "url", "status", "labels")


def fetched(answer):
    """The identifiers on check's FETCH line."""
    return answer.splitlines()[0].split()[1:]


def reads(answer):
    """check's read lines after FETCH, keyed like ("COMMENTS", "RIV-9")."""
    found = {}
    for line in answer.splitlines()[1:]:
        kind, rest = line.split(" ", 1)
        if kind == "ISSUES":
            found[(kind,)] = json.loads(rest)
        else:
            ident, inputs = rest.split(" ", 1)
            found[(kind, ident)] = json.loads(inputs)
    return found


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
    sent = home / "sent.json"
    messages = json.loads(sent.read_text()) if sent.exists() else []
    if args[:2] == ["mail", "send"]:
        messages.append({"id": f"hq-wisp-{len(messages) + 1}", "to": args[2],
                         "subject": args[args.index("-s") + 1], "timestamp": f"2026-10-21T00:00:{len(messages):02d}Z"})
        sent.write_text(json.dumps(messages))
    elif args[:2] == ["mail", "inbox"]:
        print(json.dumps([m for m in messages if m["to"] == args[2]]))
    """
)


def comment(
    comment_id,
    body,
    created_at="2026-10-21T10:00:00.000Z",
    parent_id=None,
    updated_at=None,
):
    """One comment as Linear.list_comments returns it. Linear sets updatedAt
    when the comment is written and again on every edit."""
    return {
        "id": comment_id,
        "body": body,
        "createdAt": created_at,
        "updatedAt": updated_at or created_at,
        "parentId": parent_id,
        "resolvedAt": None,
        "quotedText": None,
        "author": {"id": RIVER_LINEAR_ID, "name": "River"},
        "onBehalfOf": None,
    }


def issue(
    ident="RIV-9",
    updated_at="2026-10-21T10:00:00.000Z",
    comments=(),
    labels=(),
    description="",
    state=("Todo", "unstarted"),
    completed_at=None,
):
    """An issue as Linear.get_issue returns it, plus the comments that
    Linear.list_comments returns for it (the "comments" key, fixture only)."""
    return {
        "id": ident,
        "uuid": f"uuid-{ident}",
        "title": f"Title of {ident}",
        "url": f"https://linear.app/arcadedev/issue/{ident}",
        "updatedAt": updated_at,
        "completedAt": completed_at,
        "status": state[0],
        "statusType": state[1],
        "labels": list(labels),
        "description": description,
        "team": "River",
        "comments": list(comments),
    }


class RelayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "runtime"
        self.gt_home = root / "gt"
        self.gt_home.mkdir()
        self.town = root / "town"
        for address in (
            "monorepo/crew/gigi",
            "monorepo/crew/phagey",
            "ml/crew/lovelace",
        ):
            (self.town / address).mkdir(parents=True)
        fake_gt = root / "gt-bin"
        fake_gt.write_text(FAKE_GT)
        fake_gt.chmod(0o755)
        self.env = {
            "RIV_RELAY_HOME": str(self.home),
            "RIV_RELAY_GT": str(fake_gt),
            "FAKE_GT_HOME": str(self.gt_home),
            "RIV_RELAY_TOWN": str(self.town),
        }
        os.environ.update(self.env)
        sys.path.insert(0, str(HERE))
        import relay

        self.relay = importlib.reload(relay)
        # Before most fixture comments, so they read as fresh unless a test moves the clock.
        self.set_clock("2026-10-21T10:00:00.000Z")

    def set_clock(self, stamp):
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        self.relay.now = lambda: moment

    def tearDown(self):
        sys.path.remove(str(HERE))
        for key in self.env:
            os.environ.pop(key)
        self.tmp.cleanup()

    def deliver_for_real(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "DELIVER").touch()

    def run_once(self, *issues):
        """One dog run: check the listing, then relay the issues it asks for."""
        lines = [f"{i['id']} {i['updatedAt']} {i['uuid']}" for i in issues]
        answer = self.relay.command_check(lines)
        if answer == "NOTHING_CHANGED":
            return answer
        for item in issues:
            if item["id"] in fetched(answer):
                self.write_snapshot(item)
        return self.relay.command_relay()

    def write_snapshot(self, item, page_size=None, wrap=lambda result: result):
        """What the dog saves: the issue as the ISSUES list_issues call returns
        it, the get_issue result, then each list_comments page."""
        pending = self.home / "pending"
        found = {k: v for k, v in item.items() if k != "comments"}
        listed = {k: found[k] for k in ISSUE_FIELDS}
        number = len(list(pending.glob("issues-*.json"))) + 1
        (pending / f"issues-{number}.json").write_text(
            json.dumps(wrap({"issues": [listed], "hasNextPage": False}))
        )
        (pending / f"{item['id']}.json").write_text(json.dumps(wrap(found)))
        comments = item["comments"]
        size = page_size or max(1, len(comments))
        pages = [comments[at : at + size] for at in range(0, len(comments), size)] or [
            []
        ]
        for number, page in enumerate(pages, start=1):
            result = {"comments": page, "hasNextPage": number < len(pages)}
            if number < len(pages):
                result["cursor"] = f"cursor-{number}"
            (pending / f"{item['id']}.comments-{number}.json").write_text(
                json.dumps(wrap(result))
            )

    def gt_calls(self):
        calls = self.gt_home / "calls.jsonl"
        return (
            [json.loads(line) for line in calls.read_text().splitlines()]
            if calls.exists()
            else []
        )

    def mails(self):
        return [
            call for call in self.gt_calls() if call["args"][:2] == ["mail", "send"]
        ]

    def subjects(self):
        return [m["args"][m["args"].index("-s") + 1] for m in self.mails()]

    def dry_run_log(self):
        return (self.home / "dry-run.log").read_text()

    def state(self):
        return json.loads((self.home / "state.json").read_text())

    def baseline(self, *issues):
        """Record issues as already read, so later runs relay only what changes."""
        self.deliver_for_real()
        self.run_once(*issues)
        (self.gt_home / "calls.jsonl").unlink(missing_ok=True)


class AddressedToAnAgent(RelayTest):
    """Agents post as River's user, unsigned, so a comment reaches an agent only
    when it starts with "phagey:" or an @-mention of a known crew agent."""

    def relayed(self, *bodies):
        self.baseline(issue())
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[
                    comment(f"c{n}", body, f"2026-10-21T10:5{n}:00.000Z")
                    for n, body in enumerate(bodies)
                ],
            )
        )
        return self.subjects()

    def test_a_plain_comment_is_not_relayed(self):
        self.assertEqual(self.relayed("Ship it."), [])

    def test_a_plain_comment_is_recorded_so_it_is_not_read_again(self):
        self.relayed("Ship it.")
        later = issue(
            updated_at="2026-10-21T11:00:00.000Z",
            comments=[comment("c0", "Ship it.", "2026-10-21T10:50:00.000Z")],
        )
        self.assertEqual(self.run_once(later), "NOTHING_CHANGED")

    def test_a_comment_starting_with_phagey_colon_is_relayed(self):
        self.assertEqual(
            self.relayed("phagey: ship it."),
            ["[RIV-9] River commented: phagey: ship it."],
        )

    def test_a_comment_starting_with_a_crew_mention_is_relayed(self):
        self.assertEqual(
            self.relayed("@gigi ship it.", "@phagey hold it."),
            [
                "[RIV-9] River commented: @gigi ship it.",
                "[RIV-9] River commented: @phagey hold it.",
            ],
        )

    def test_leading_whitespace_and_case_do_not_matter(self):
        self.assertEqual(
            len(self.relayed("  \n PHAGEY: go", "\t@Gigi go")),
            2,
        )

    def test_a_prefix_later_in_the_comment_is_not_enough(self):
        self.assertEqual(self.relayed("Done, cc @gigi", "Note for phagey: later"), [])

    def test_a_mention_of_someone_else_is_not_enough(self):
        self.assertEqual(self.relayed("@marsha go", "@gigiolo go"), [])

    def test_an_edit_that_adds_the_prefix_is_relayed(self):
        self.relayed("Ship it.")
        self.run_once(
            issue(
                updated_at="2026-10-21T11:05:00.000Z",
                comments=[
                    comment(
                        "c0",
                        "phagey: ship it.",
                        "2026-10-21T10:50:00.000Z",
                        updated_at="2026-10-21T11:05:00.000Z",
                    )
                ],
            )
        )
        self.assertEqual(
            self.subjects(), ["[RIV-9] River edited a comment: phagey: ship it."]
        )


class SignatureAndEdits(RelayTest):
    def test_agent_signed_comments_are_never_relayed(self):
        self.baseline(issue())
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[
                    comment(
                        "c-agent",
                        f"Picked this up.\n\n{SIGNATURE}",
                        "2026-10-21T10:59:00.000Z",
                    ),
                    comment("c-river", "phagey: Ship it.", "2026-10-21T10:59:30.000Z"),
                ],
            )
        )
        self.assertEqual(self.subjects(), ["[RIV-9] River commented: phagey: Ship it."])

    def test_an_edit_to_a_relayed_comment_is_relayed_again(self):
        self.baseline(issue())
        first = issue(
            updated_at="2026-10-21T11:00:00.000Z",
            comments=[
                comment("c1", "phagey: Use option A", "2026-10-21T10:59:00.000Z")
            ],
        )
        self.run_once(first)
        edited = issue(
            updated_at="2026-10-21T11:05:00.000Z",
            comments=[
                comment(
                    "c1",
                    "phagey: Use option B",
                    "2026-10-21T10:59:00.000Z",
                    updated_at="2026-10-21T11:05:00.000Z",
                )
            ],
        )
        self.run_once(edited)
        self.assertEqual(
            self.subjects(),
            [
                "[RIV-9] River commented: phagey: Use option A",
                "[RIV-9] River edited a comment: phagey: Use option B",
            ],
        )

    def test_keys_stored_before_the_gateway_switch_do_not_relay_old_comments(self):
        # Before list_comments, an edited comment was keyed by its edit time;
        # an unedited one by a digest of its body. Later, every comment was keyed
        # by a digest of its body. None may read as an edit.
        body = "phagey: Use option A"
        current = {
            "updated_at": "2026-10-21T11:00:00.000Z",
            "comments": [
                {
                    "id": "c1",
                    "body": body,
                    "created_at": "2026-10-21T10:59:00.000Z",
                    "parent_id": None,
                }
            ],
        }
        for stored_key in ("2026-10-21T11:02:00.000Z", self.relay.digest(body)):
            with self.subTest(stored_key=stored_key):
                previous = {"comments": {"c1": stored_key}, "updated_at": "earlier"}
                events, migrated = self.relay.diff_issue(
                    current, previous, "2026-10-21T10:00:00.000Z"
                )
                self.assertEqual(events, [])
                self.assertEqual(
                    migrated["comments"]["c1"],
                    self.relay.comment_key(current["comments"][0]),
                )

    def test_an_edit_says_to_check_linear_before_acting(self):
        self.baseline(issue())
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[
                    comment("c1", "phagey: Use option A", "2026-10-21T10:59:00.000Z")
                ],
            )
        )
        self.run_once(
            issue(
                updated_at="2026-10-21T11:05:00.000Z",
                comments=[
                    comment(
                        "c1",
                        "phagey: Use option B",
                        "2026-10-21T10:59:00.000Z",
                        updated_at="2026-10-21T11:05:00.000Z",
                    )
                ],
            )
        )
        edit_body = self.mails()[1]["stdin"]
        self.assertIn("changed after the relay's last read", edit_body)
        self.assertIn("check the comment on Linear before acting", edit_body)

    def test_subject_carries_the_first_60_characters_on_one_line(self):
        self.baseline(issue())
        body = "phagey: Line one\nline two " + "x" * 80
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[comment("c1", body, "2026-10-21T10:59:00.000Z")],
            )
        )
        self.assertEqual(
            self.subjects(),
            [
                "[RIV-9] River commented: "
                + ("phagey: Line one line two " + "x" * 80)[:60]
            ],
        )


class RenderingIsNotAnEdit(RelayTest):
    """list_comments renders the same unedited comment differently across reads
    (an issue mention as plain text or as a markdown link, "*" or "-" bullets),
    so only a new updatedAt marks an edit (RIV-203, 2026-12-14)."""

    PLAIN = "phagey:\nBundle PLT-4684\n* D goes to Sterling\n* E needs review"
    LINKED = (
        "phagey:\nBundle [PLT-4684](https://linear.app/arcadedev/issue/PLT-4684/a-key)"
        "\n- D goes to Sterling\n- E needs review"
    )
    WRITTEN = "2026-10-21T10:59:00.000Z"

    def read(self, body, issue_updated_at, **edit):
        self.run_once(
            issue(
                updated_at=issue_updated_at,
                comments=[comment("c1", body, self.WRITTEN, **edit)],
            )
        )

    def relayed_once(self):
        self.baseline(issue())
        self.read(self.PLAIN, "2026-10-21T11:00:00.000Z")
        self.assertEqual(len(self.mails()), 1)

    def test_a_rerendered_comment_with_the_same_updated_at_is_not_an_edit(self):
        self.relayed_once()
        self.read(self.LINKED, "2026-10-21T12:00:00.000Z")
        self.read(self.PLAIN, "2026-10-21T13:00:00.000Z")
        self.assertEqual(len(self.mails()), 1)

    def test_a_new_updated_at_with_a_new_body_is_one_edit(self):
        self.relayed_once()
        edit = {"updated_at": "2026-10-21T11:30:00.000Z"}
        self.read("phagey: Bundle nothing", "2026-10-21T11:30:00.000Z", **edit)
        self.read("phagey: Bundle nothing", "2026-10-21T12:00:00.000Z", **edit)
        self.assertEqual(
            self.subjects()[1:],
            ["[RIV-9] River edited a comment: phagey: Bundle nothing"],
        )

    def without_updated_at(self, body):
        return {
            "updated_at": "2026-10-21T11:00:00.000Z",
            "comments": [
                {
                    "id": "c1",
                    "body": body,
                    "created_at": self.WRITTEN,
                    "parent_id": None,
                }
            ],
        }

    def test_without_updated_at_only_a_change_beyond_rendering_is_an_edit(self):
        cursor = "2026-10-21T10:00:00.000Z"
        new, first = self.relay.diff_issue(
            self.without_updated_at(self.PLAIN), None, cursor
        )
        self.relay.settle(first, new[0])
        rerendered, _ = self.relay.diff_issue(
            self.without_updated_at(self.LINKED), first, cursor
        )
        self.assertEqual(rerendered, [])
        edited, _ = self.relay.diff_issue(
            self.without_updated_at("phagey: Bundle nothing"), first, cursor
        )
        self.assertEqual([event["kind"] for event in edited], ["edit"])

    def snapshot(self, body, updated_at=None):
        """An issue as read_snapshot returns it, with one comment, c1."""
        found = {"id": "c1", "body": body, "created_at": self.WRITTEN}
        found.update(parent_id=None, updated_at=updated_at)
        return {"updated_at": "2026-10-21T11:00:00.000Z", "comments": [found]}

    def second_read(self, first, second):
        """The event kinds the second of two reads of c1 produces."""
        cursor = "2026-10-21T10:00:00.000Z"
        new, record = self.relay.diff_issue(self.snapshot(*first), None, cursor)
        self.relay.settle(record, new[0])
        events, _ = self.relay.diff_issue(self.snapshot(*second), record, cursor)
        return [event["kind"] for event in events]

    # Some renderings may not be known yet; "**bold**" stands in for one.
    UNKNOWN_RENDERING = "phagey: **Bundle** PLT-4684"

    def test_a_read_that_drops_updated_at_is_not_an_edit(self):
        for body in (self.LINKED, self.UNKNOWN_RENDERING):
            with self.subTest(body=body):
                first = (self.PLAIN, self.WRITTEN)
                self.assertEqual(self.second_read(first, (body, None)), [])

    def test_a_read_that_regains_updated_at_is_not_an_edit(self):
        for body in (self.LINKED, self.UNKNOWN_RENDERING):
            with self.subTest(body=body):
                first = (self.PLAIN, None)
                self.assertEqual(self.second_read(first, (body, self.WRITTEN)), [])

    def test_an_unknown_rendering_with_the_same_updated_at_is_not_an_edit(self):
        first = (self.PLAIN, self.WRITTEN)
        second = (self.UNKNOWN_RENDERING, self.WRITTEN)
        self.assertEqual(self.second_read(first, second), [])

    def test_without_updated_at_a_changed_link_outside_linear_is_an_edit(self):
        old = "phagey: use the [runbook](https://example.com/old)"
        new = "phagey: use the [runbook](https://example.com/new)"
        self.assertEqual(self.second_read((old, None), (new, None)), ["edit"])

    def test_a_new_updated_at_with_the_same_body_is_not_an_edit(self):
        # Resolving a thread may move updatedAt without touching the body.
        self.relayed_once()
        resolved = comment(
            "c1", self.LINKED, self.WRITTEN, updated_at="2026-10-21T11:30:00.000Z"
        )
        resolved["resolvedAt"] = "2026-10-21T11:30:00.000Z"
        self.run_once(issue(updated_at="2026-10-21T11:30:00.000Z", comments=[resolved]))
        self.assertEqual(len(self.mails()), 1)
        self.assertEqual(
            self.state()["issues"]["RIV-9"]["comments"]["c1"],
            self.relay.comment_key(
                {"body": self.LINKED, "updated_at": "2026-10-21T11:30:00.000Z"}
            ),
        )

    def stored_as_body_digest(self, body):
        """State as the relay kept it before this change: a digest of the body
        exactly as that read rendered it."""
        state = self.state()
        state["issues"]["RIV-9"]["comments"]["c1"] = self.relay.digest(body)
        (self.home / "state.json").write_text(json.dumps(state))

    def test_a_stored_body_digest_is_replaced_without_mail(self):
        self.relayed_once()
        self.stored_as_body_digest(self.PLAIN)
        self.read(self.LINKED, "2026-10-21T12:00:00.000Z")
        self.assertEqual(len(self.mails()), 1)
        self.assertEqual(
            self.state()["issues"]["RIV-9"]["comments"]["c1"],
            self.relay.comment_key({"body": self.LINKED, "updated_at": self.WRITTEN}),
        )
        self.read(self.PLAIN, "2026-10-21T13:00:00.000Z")
        self.assertEqual(len(self.mails()), 1)

    def test_a_resolve_after_the_last_read_over_a_stored_body_digest_is_silent(self):
        self.relayed_once()
        self.stored_as_body_digest(self.PLAIN)
        moved = {"updated_at": "2026-10-21T11:30:00.000Z"}
        self.read(self.PLAIN, "2026-10-21T11:30:00.000Z", **moved)
        self.assertEqual(len(self.mails()), 1)

    def test_an_edit_after_the_last_read_is_relayed_over_a_stored_body_digest(self):
        self.relayed_once()
        self.stored_as_body_digest(self.PLAIN)
        edit = {"updated_at": "2026-10-21T11:30:00.000Z"}
        self.read("phagey: Bundle nothing", "2026-10-21T11:30:00.000Z", **edit)
        self.assertEqual(
            self.subjects()[1:],
            ["[RIV-9] River edited a comment: phagey: Bundle nothing"],
        )


class Routing(RelayTest):
    # "phagey:" makes a comment relayable but is not a mention, so it leaves
    # routing to the label, footer and default rules: the agent that owns the
    # issue acts on River's answer, and phagey (chief of staff) takes the rest.
    FOOTER = "Body\n\nAgent: monorepo/crew/phagey\nBead: mo-iprp6b.95"

    def route_of(self, body, labels=(), description=""):
        self.baseline(issue(labels=labels, description=description))
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                labels=labels,
                description=description,
                comments=[comment("c1", body, "2026-10-21T10:59:00.000Z")],
            )
        )
        return self.mails()[-1]

    def test_a_mention_wins_over_label_and_footer(self):
        mail = self.route_of(
            "@gigi please take this", labels=["agent:phagey"], description=self.FOOTER
        )
        self.assertEqual(mail["args"][2], "monorepo/crew/gigi")

    def test_a_label_wins_over_the_footer(self):
        mail = self.route_of(
            "phagey: Looks good", labels=["agent:gigi"], description=self.FOOTER
        )
        self.assertEqual(mail["args"][2], "monorepo/crew/gigi")

    def test_the_footer_wins_over_the_default(self):
        mail = self.route_of("phagey: Looks good", description=self.FOOTER)
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")
        self.assertIn("Bead: mo-iprp6b.95", mail["stdin"])

    def test_default_recipient_is_phagey_the_chief_of_staff(self):
        mail = self.route_of("phagey: Looks good")
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")
        self.assertIn("Bead: none", mail["stdin"])

    def test_a_label_for_an_agent_outside_the_town_falls_through_to_the_footer(self):
        mail = self.route_of(
            "phagey: Looks good",
            labels=["agent:claude-slack-web"],
            description=self.FOOTER,
        )
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")

    def test_a_label_for_an_agent_outside_the_town_falls_through_to_the_default(self):
        mail = self.route_of("phagey: Looks good", labels=["agent:claude-slack-web"])
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")

    def test_a_footer_naming_an_agent_outside_the_town_falls_through_to_the_default(
        self,
    ):
        mail = self.route_of(
            "phagey: Looks good", description="Body\n\nAgent: monorepo/crew/nobody"
        )
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")

    def test_a_label_routes_to_crew_in_another_rig(self):
        mail = self.route_of("phagey: Looks good", labels=["agent:lovelace"])
        self.assertEqual(mail["args"][2], "ml/crew/lovelace")

    def test_a_footer_routes_to_crew_in_another_rig(self):
        mail = self.route_of(
            "phagey: Looks good", description="Body\n\nAgent: ml/crew/lovelace"
        )
        self.assertEqual(mail["args"][2], "ml/crew/lovelace")

    def add_crew(self, *addresses):
        for address in addresses:
            (self.town / address).mkdir(parents=True)

    def test_a_label_for_crew_in_several_rigs_falls_through_to_the_footer(self):
        # marsha has a workspace in both rigs; the label alone can't say which.
        self.add_crew("blog/crew/marsha", "dotfiles/crew/marsha")
        mail = self.route_of(
            "phagey: Looks good",
            labels=["agent:marsha"],
            description="Body\n\nAgent: dotfiles/crew/marsha",
        )
        self.assertEqual(mail["args"][2], "dotfiles/crew/marsha")

    def test_a_label_for_crew_in_several_rigs_without_a_footer_goes_to_the_default(
        self,
    ):
        self.add_crew("blog/crew/marsha", "dotfiles/crew/marsha")
        mail = self.route_of("phagey: Looks good", labels=["agent:marsha"])
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")

    def test_a_mention_routes_to_crew_in_another_rig(self):
        (self.town / "monorepo/crew/gigi").rmdir()
        self.add_crew("gs/crew/gigi")
        mail = self.route_of("@gigi please take this", description=self.FOOTER)
        self.assertEqual(mail["args"][2], "gs/crew/gigi")

    def test_a_mention_of_crew_outside_the_town_falls_through_to_the_footer(self):
        (self.town / "monorepo/crew/gigi").rmdir()
        mail = self.route_of("@gigi please take this", description=self.FOOTER)
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")

    def test_an_email_address_is_not_a_mention(self):
        mail = self.route_of("phagey: cc ops@gigi.example", description=self.FOOTER)
        self.assertEqual(mail["args"][2], "monorepo/crew/phagey")

    def test_mail_body_carries_text_url_ids_and_parent(self):
        self.baseline(issue())
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[
                    comment(
                        "5a57a400-337b",
                        "phagey: Full text here",
                        "2026-10-21T10:59:00.000Z",
                        "p-1",
                    )
                ],
            )
        )
        body = self.mails()[0]["stdin"]
        self.assertIn("phagey: Full text here", body)
        self.assertIn("https://linear.app/arcadedev/issue/RIV-9#comment-5a57a400", body)
        self.assertIn("Comment ID: 5a57a400-337b", body)
        self.assertIn("Parent comment ID: p-1", body)


class StateChangesAreSilent(RelayTest):
    """Agents clear labels, close issues and tick boxes under River's account,
    so none of these can be attributed to her. They update state and send no mail."""

    BEFORE = "Steps:\n- [ ] Move ML issues\n- [ ] Close PLT-1777"
    AFTER = "Steps:\n- [X] Move ML issues\n- [ ] Close PLT-1777"

    def assert_silent(self, before, after):
        self.baseline(before)
        self.run_once(after)
        self.run_once(after)
        self.assertEqual(self.mails(), [])
        self.assertEqual(self.run_once(after), "NOTHING_CHANGED")

    def test_clearing_needs_river_sends_nothing(self):
        self.assert_silent(
            issue(labels=["needs-river"]),
            issue(updated_at="2026-10-21T11:00:00.000Z"),
        )

    def test_moving_to_done_sends_nothing(self):
        self.assert_silent(
            issue(),
            issue(updated_at="2026-10-21T11:00:00.000Z", state=("Done", "completed")),
        )

    def test_canceling_sends_nothing(self):
        self.assert_silent(
            issue(),
            issue(
                updated_at="2026-10-21T11:00:00.000Z", state=("Canceled", "canceled")
            ),
        )

    def test_ticking_checkboxes_sends_nothing(self):
        self.assert_silent(
            issue(labels=["needs-river"], description=self.BEFORE),
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                labels=["needs-river"],
                description=self.AFTER,
            ),
        )

    def test_a_comment_with_a_close_is_still_relayed(self):
        self.baseline(issue())
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                state=("Done", "completed"),
                comments=[
                    comment("c1", "phagey: not needed.", "2026-10-21T10:59:00.000Z")
                ],
            )
        )
        self.assertEqual(
            self.subjects(), ["[RIV-9] River commented: phagey: not needed."]
        )


class CursorAndChecks(RelayTest):
    def test_nothing_changed_needs_no_fetch(self):
        self.baseline(issue())
        self.assertEqual(
            self.relay.command_check(["RIV-9 2026-10-21T10:00:00.000Z"]),
            "NOTHING_CHANGED",
        )

    def test_a_new_issue_relays_comments_inside_the_cursor_overlap_only(self):
        self.run_once(issue(ident="RIV-1", updated_at="2026-10-21T12:00:00.000Z"))
        self.assertEqual(self.state()["cursor"], "2026-10-21T11:55:00.000Z")
        self.deliver_for_real()
        new_issue = issue(
            ident="RIV-2",
            updated_at="2026-10-21T12:01:00.000Z",
            comments=[
                comment("old", "phagey: Before the cursor", "2026-10-21T11:00:00.000Z"),
                comment(
                    "new", "phagey: Inside the overlap", "2026-10-21T11:58:00.000Z"
                ),
            ],
        )
        self.run_once(
            issue(ident="RIV-1", updated_at="2026-10-21T12:00:00.000Z"), new_issue
        )
        self.assertEqual(
            self.subjects(), ["[RIV-2] River commented: phagey: Inside the overlap"]
        )

    def test_issues_read_in_the_same_run_share_one_cursor(self):
        # Relayed promptly, so not marked late; LateRelays covers lateness.
        self.set_clock("2026-10-19T11:30:00.000Z")
        newest_first = [
            issue(ident="RIV-3", updated_at="2026-10-21T12:00:00.000Z"),
            issue(
                ident="RIV-2",
                updated_at="2026-10-19T12:00:00.000Z",
                comments=[
                    comment("c1", "phagey: Older issue", "2026-10-19T11:00:00.000Z")
                ],
            ),
        ]
        self.run_once(*newest_first)
        self.assertIn(
            "[RIV-2] River commented: phagey: Older issue", self.dry_run_log()
        )

    def test_fresh_delivery_does_not_replay_history(self):
        self.deliver_for_real()
        self.run_once(
            issue(
                comments=[comment("c1", "phagey: Old news", "2026-10-01T00:00:00.000Z")]
            )
        )
        self.assertEqual(self.mails(), [])

    def test_check_rejects_an_empty_listing(self):
        with self.assertRaises(self.relay.RelayError):
            self.relay.command_check([])

    def test_relay_fails_loudly_when_a_requested_snapshot_is_missing(self):
        self.relay.command_check(["RIV-9 2026-10-21T10:00:00.000Z"])
        with self.assertRaises(self.relay.RelayError):
            self.relay.command_relay()


class FetchCap(RelayTest):
    """A run fetches at most RIV_RELAY_MAX_FETCH issues, so a dog never has to
    transcribe a whole backlog in one session."""

    def cap(self, value):
        os.environ["RIV_RELAY_MAX_FETCH"] = str(value)
        self.env["RIV_RELAY_MAX_FETCH"] = str(value)

    def test_check_asks_for_at_most_the_cap_newest_change_first(self):
        self.cap(2)
        lines = [
            "RIV-3 2026-10-21T12:00:00.000Z",
            "RIV-1 2026-10-21T10:00:00.000Z",
            "RIV-2 2026-10-21T11:00:00.000Z",
        ]
        self.assertEqual(fetched(self.relay.command_check(lines)), ["RIV-3", "RIV-2"])

    def test_the_issues_read_does_not_reach_back_over_the_deferred_backlog(self):
        # list_issues returns newest first, so a read bounded by the batch's
        # oldest change also returns every newer issue. Fetching the newest
        # changes first keeps that window to the batch, however big the backlog.
        self.cap(3)
        hours = range(10)
        lines = [f"RIV-{n} 2026-12-08T{10 + n:02d}:00:00.000Z" for n in hours]
        answer = self.relay.command_check(lines)
        self.assertEqual(fetched(answer), ["RIV-9", "RIV-8", "RIV-7"])
        (issues_line,) = [
            line for line in answer.splitlines() if line.startswith("ISSUES ")
        ]
        bound = json.loads(issues_line.removeprefix("ISSUES "))["updatedAt"]
        newest_deferred = "2026-12-08T16:00:00Z"  # RIV-6, the newest issue left out
        self.assertGreater(bound, newest_deferred)

    def test_deferred_issues_hold_the_cursor_and_relay_on_the_next_run(self):
        before = [
            issue(ident=f"RIV-{n}", updated_at=f"2099-01-01T1{n}:00:00.000Z")
            for n in (1, 2, 3)
        ]
        self.baseline(*before)
        cursor = self.state()["cursor"]
        self.cap(2)
        after = [
            issue(
                ident=f"RIV-{n}",
                updated_at=f"2099-01-02T1{n}:00:00.000Z",
                comments=[
                    comment(f"c{n}", f"phagey: note {n}", f"2099-01-02T1{n}:00:00.000Z")
                ],
            )
            for n in (1, 2, 3)
        ]
        self.run_once(*after)
        self.assertEqual(len(self.mails()), 2)
        self.assertEqual(self.state()["cursor"], cursor)
        self.run_once(*after)
        subjects = self.subjects()
        self.assertEqual(len(subjects), 3)
        self.assertEqual(len(set(subjects)), 3)
        self.assertGreater(self.state()["cursor"], cursor)
        self.assertEqual(self.run_once(*after), "NOTHING_CHANGED")


class RunLease(RelayTest):
    """One run at a time: a second dog's check must not wipe the first dog's
    snapshots while it is still fetching."""

    LINES = ["RIV-9 2026-10-21T10:00:00.000Z"]

    def test_a_second_check_while_a_run_is_open_is_busy_and_keeps_snapshots(self):
        self.assertTrue(self.relay.command_check(self.LINES).startswith("FETCH"))
        snapshot = self.home / "pending" / "RIV-9.json"
        snapshot.write_text(json.dumps({"issue": issue()}))
        self.assertEqual(self.relay.command_check(self.LINES), "BUSY")
        self.assertTrue(snapshot.exists())

    def test_relay_releases_the_lease(self):
        self.run_once(issue())
        self.assertNotEqual(self.relay.command_check(self.LINES), "BUSY")

    def test_fail_releases_the_lease(self):
        self.relay.command_check(self.LINES)
        self.relay.command_fail("GetIssue failed")
        self.assertNotEqual(self.relay.command_check(self.LINES), "BUSY")

    def test_a_stale_lease_from_a_crashed_run_is_taken_over(self):
        self.relay.command_check(self.LINES)
        lease = self.home / "run.lease"
        old = lease.stat().st_mtime - self.relay.RUN_LEASE_TTL.total_seconds() - 60
        os.utime(lease, (old, old))
        self.assertTrue(self.relay.command_check(self.LINES).startswith("FETCH"))


class DeliveryAndFailures(RelayTest):
    def test_dry_run_logs_instead_of_sending_and_replays_history(self):
        # Relayed promptly, so not marked late; LateRelays covers lateness.
        self.set_clock("2026-10-01T00:30:00.000Z")
        self.run_once(
            issue(
                comments=[comment("c1", "phagey: Old news", "2026-10-01T00:00:00.000Z")]
            )
        )
        self.assertEqual(self.gt_calls(), [])
        log = (self.home / "dry-run.log").read_text()
        self.assertIn("WOULD SEND to monorepo/crew/phagey", log)
        self.assertIn("Subject: [RIV-9] River commented: phagey: Old news", log)

    def test_flipping_to_delivery_after_a_dry_run_sends_only_new_events(self):
        self.run_once(
            issue(
                comments=[comment("c1", "phagey: Old news", "2026-10-01T00:00:00.000Z")]
            )
        )
        self.deliver_for_real()
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[
                    comment("c1", "phagey: Old news", "2026-10-01T00:00:00.000Z"),
                    comment("c2", "phagey: Fresh", "2026-10-21T10:59:00.000Z"),
                ],
            )
        )
        self.assertEqual(self.subjects(), ["[RIV-9] River commented: phagey: Fresh"])
        self.assertNotIn(
            "--reply-to",
            self.mails()[0]["args"],
            "a dry-run thread root is not a message ID",
        )

    def test_follow_ups_thread_onto_the_first_mail(self):
        self.baseline(issue())
        first = [comment("c1", "phagey: One", "2026-10-21T10:59:00.000Z")]
        self.run_once(issue(updated_at="2026-10-21T11:00:00.000Z", comments=first))
        self.run_once(
            issue(
                updated_at="2026-10-21T11:05:00.000Z",
                comments=first
                + [comment("c2", "phagey: Two", "2026-10-21T11:04:00.000Z")],
            )
        )
        second = self.mails()[1]["args"]
        self.assertEqual(second[second.index("--reply-to") + 1], "hq-wisp-1")

    def test_state_advances_only_after_a_successful_send(self):
        self.baseline(issue())
        changed = issue(
            updated_at="2026-10-21T11:00:00.000Z",
            comments=[comment("c1", "phagey: Retry me", "2026-10-21T10:59:00.000Z")],
        )
        (self.gt_home / "FAIL").touch()
        with self.assertRaises(self.relay.RelayError):
            self.run_once(changed)
        self.assertEqual(
            self.state()["issues"]["RIV-9"]["updated_at"], "2026-10-21T10:00:00.000Z"
        )
        (self.gt_home / "FAIL").unlink()
        self.run_once(changed)
        self.assertEqual(
            self.subjects(), ["[RIV-9] River commented: phagey: Retry me"] * 2
        )

    def test_five_failures_in_a_row_escalate_once(self):
        for _ in range(7):
            self.relay.command_fail("Linear read failed")
        escalations = [
            call["args"] for call in self.gt_calls() if call["args"][0] == "escalate"
        ]
        self.assertEqual(len(escalations), 1)
        self.assertEqual(
            escalations[0][escalations[0].index("--fingerprint") + 1], "riv-relay"
        )

    def escalations(self):
        return [c["args"] for c in self.gt_calls() if c["args"][0] == "escalate"]

    def test_an_escalation_that_fails_is_retried_on_the_next_failure(self):
        # The outage being escalated can take gt down too; one lost escalation
        # must not silence the rest of the streak.
        for _ in range(4):
            self.relay.command_fail("Linear read failed")
        (self.gt_home / "FAIL").touch()
        with self.assertRaises(self.relay.RelayError):
            self.relay.command_fail("Linear read failed")
        (self.gt_home / "FAIL").unlink()
        self.relay.command_fail("Linear read failed")
        self.assertEqual(len(self.escalations()), 2)

    def test_a_new_failure_streak_escalates_again(self):
        for _ in range(5):
            self.relay.command_fail("Linear read failed")
        self.run_once(issue())
        for _ in range(5):
            self.relay.command_fail("Linear read failed")
        self.assertEqual(len(self.escalations()), 2)

    def test_a_successful_run_resets_the_failure_streak(self):
        for _ in range(4):
            self.relay.command_fail("Linear read failed")
        self.run_once(issue())
        self.assertEqual(self.state()["consecutive_failures"], 0)

    def test_main_counts_an_unexpected_error_as_a_failure(self):
        self.assertEqual(self.relay.main(["relay.py", "relay"]), 1)
        self.assertEqual(self.state()["consecutive_failures"], 1)


class LateRelays(RelayTest):
    """Relays held up by an outage say so, so nobody acts on stale asks as if new."""

    def relay_comment_written_at(self, created_at):
        self.baseline(issue())
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[comment("c1", "phagey: Go ahead and sling it", created_at)],
            )
        )

    def test_a_comment_relayed_hours_late_is_marked_late(self):
        self.set_clock("2026-10-22T12:00:00.000Z")
        self.relay_comment_written_at("2026-10-21T10:59:00.000Z")
        self.assertEqual(
            self.subjects(),
            ["[RIV-9] River commented (25h late): phagey: Go ahead and sling it"],
        )
        body = self.mails()[0]["stdin"]
        self.assertIn(
            "Late: River wrote this at 2026-10-21T10:59:00.000Z, 25h before this relay.",
            body,
        )
        self.assertIn("It may already be handled", body)

    def test_a_relay_days_late_counts_days(self):
        self.set_clock("2026-10-25T11:00:00.000Z")
        self.relay_comment_written_at("2026-10-21T10:59:00.000Z")
        self.assertEqual(
            self.subjects(),
            ["[RIV-9] River commented (4d late): phagey: Go ahead and sling it"],
        )

    def test_an_edit_of_an_old_comment_is_not_marked_late(self):
        # Lateness counts from created_at, which would misread a fresh edit.
        self.relay_comment_written_at("2026-10-21T10:59:00.000Z")
        self.set_clock("2026-10-25T11:00:00.000Z")
        self.run_once(
            issue(
                updated_at="2026-10-25T10:59:00.000Z",
                comments=[
                    comment(
                        "c1",
                        "phagey: Actually, hold off",
                        "2026-10-21T10:59:00.000Z",
                        updated_at="2026-10-25T10:59:00.000Z",
                    )
                ],
            )
        )
        self.assertEqual(
            self.subjects()[-1],
            "[RIV-9] River edited a comment: phagey: Actually, hold off",
        )
        self.assertNotIn("Late:", self.mails()[-1]["stdin"])

    def test_a_comment_relayed_within_the_hour_is_not_marked(self):
        self.set_clock("2026-10-21T11:58:59.000Z")
        self.relay_comment_written_at("2026-10-21T10:59:00.000Z")
        self.assertEqual(
            self.subjects(), ["[RIV-9] River commented: phagey: Go ahead and sling it"]
        )
        self.assertNotIn("Late:", self.mails()[0]["stdin"])


class GatewayShapes(RelayTest):
    """The dog saves Linear.get_issue's result and every Linear.list_comments
    page as the gateway returned them; relay.py reads those shapes itself."""

    def fetch(self, item, **snapshot):
        answer = self.relay.command_check([f"{item['id']} {item['updatedAt']}"])
        self.assertEqual(fetched(answer), [item["id"]])
        self.write_snapshot(item, **snapshot)
        return self.relay.command_relay()

    def changed(self, *comments):
        self.baseline(issue())
        return issue(updated_at="2026-10-21T11:00:00.000Z", comments=list(comments))

    def test_comments_on_several_pages_are_all_read_oldest_first(self):
        later = self.changed(
            comment("c2", "phagey: second", "2026-10-21T10:52:00.000Z"),
            comment("c1", "phagey: first", "2026-10-21T10:51:00.000Z"),
        )
        self.fetch(later, page_size=1)
        self.assertEqual(
            self.subjects(),
            [
                "[RIV-9] River commented: phagey: first",
                "[RIV-9] River commented: phagey: second",
            ],
        )

    def test_results_in_the_gateway_envelope_are_read(self):
        later = self.changed(comment("c1", "phagey: go", "2026-10-21T10:51:00.000Z"))
        self.fetch(later, wrap=lambda result: {"result": json.dumps(result)})
        self.assertEqual(self.subjects(), ["[RIV-9] River commented: phagey: go"])

    def test_the_mail_names_the_issue_status(self):
        later = self.changed(comment("c1", "phagey: go", "2026-10-21T10:51:00.000Z"))
        self.fetch(later)
        self.assertIn(
            "Issue: RIV-9 (Todo) https://linear.app/arcadedev/issue/RIV-9",
            self.mails()[0]["stdin"],
        )

    def test_an_issue_whose_comments_were_not_saved_fails_loudly(self):
        later = self.changed(comment("c1", "phagey: go", "2026-10-21T10:51:00.000Z"))
        self.relay.command_check([f"RIV-9 {later['updatedAt']}"])
        self.write_snapshot(later)
        for page in (self.home / "pending").glob("RIV-9.comments-*.json"):
            page.unlink()
        with self.assertRaises(self.relay.RelayError):
            self.relay.command_relay()
        self.assertEqual(self.mails(), [])
        self.assertEqual(
            self.state()["issues"]["RIV-9"]["updated_at"],
            "2026-10-21T10:00:00.000Z",
        )

    def test_comments_with_pages_left_unread_fail_loudly(self):
        later = self.changed(comment("c1", "phagey: go", "2026-10-21T10:51:00.000Z"))
        self.relay.command_check([f"RIV-9 {later['updatedAt']}"])
        self.write_snapshot(later)
        page = self.home / "pending" / "RIV-9.comments-1.json"
        page.write_text(
            json.dumps({"comments": [], "hasNextPage": True, "cursor": "x"})
        )
        with self.assertRaises(self.relay.RelayError):
            self.relay.command_relay()
        self.assertEqual(self.mails(), [])

    def test_relay_clears_every_saved_page(self):
        later = self.changed(
            comment("c1", "phagey: one", "2026-10-21T10:51:00.000Z"),
            comment("c2", "phagey: two", "2026-10-21T10:52:00.000Z"),
        )
        self.fetch(later, page_size=1)
        self.assertEqual(list((self.home / "pending").glob("*.json")), [])

    def test_a_comment_recorded_by_the_old_tools_is_not_relayed_as_an_edit(self):
        # The old Linear.GetIssue gave edited comments an edit time, which was
        # stored as the comment's key; list_comments has none.
        first = issue(
            comments=[comment("c1", "phagey: go", "2026-10-21T09:00:00.000Z")]
        )
        self.baseline(first)
        state = self.state()
        state["issues"]["RIV-9"]["comments"]["c1"] = "2026-10-21T09:30:00.000Z"
        (self.home / "state.json").write_text(json.dumps(state))
        self.run_once(
            issue(
                updated_at="2026-10-21T11:00:00.000Z",
                comments=[comment("c1", "phagey: go", "2026-10-21T09:00:00.000Z")],
            )
        )
        self.assertEqual(self.mails(), [])


class FreshReads(RelayTest):
    """The gateway caches reads with byte-identical arguments, so no two runs
    may make the same read; each varies an argument without changing what the
    read returns."""

    START = "2026-12-08T20:00:00.000Z"
    MINUTE_LATER = "2026-12-08T20:01:00.000Z"
    LINES = ["RIV-9 2026-12-08T19:58:30.250Z uuid-RIV-9"]

    def listing_at(self, stamp):
        self.set_clock(stamp)
        return json.loads(self.relay.command_listing())

    def reads_at(self, stamp):
        self.set_clock(stamp)
        answer = self.relay.command_check(self.LINES)
        self.relay.command_fail("test: end the run without relaying")
        return reads(answer)

    def test_the_listing_differs_a_minute_apart(self):
        self.assertNotEqual(
            self.listing_at(self.START), self.listing_at(self.MINUTE_LATER)
        )

    def test_the_listing_reaches_back_a_year_so_it_still_covers_all_of_riv(self):
        self.assertEqual(
            self.listing_at(self.START),
            {
                "team": "RIV",
                "updatedAt": "2025-12-08T20:00:00Z",
                "fields": ["id", "uuid", "updatedAt"],
                "limit": 50,
            },
        )

    def test_every_fetch_read_differs_a_minute_apart(self):
        first, second = self.reads_at(self.START), self.reads_at(self.MINUTE_LATER)
        self.assertEqual(
            set(first), {("ISSUES",), ("ISSUE", "RIV-9"), ("COMMENTS", "RIV-9")}
        )
        for key in first:
            self.assertNotEqual(first[key], second[key], key)

    def test_the_issues_read_still_covers_every_issue_fetched(self):
        for stamp in (self.START, self.MINUTE_LATER, "2026-12-08T23:59:00.000Z"):
            bound = self.reads_at(stamp)[("ISSUES",)]["updatedAt"]
            self.assertLess(bound, "2026-12-08T19:58:30.250Z")
            self.assertEqual(self.reads_at(stamp)[("ISSUES",)]["team"], "RIV")

    def test_the_comment_limit_stays_between_25_and_35(self):
        limits = {
            self.reads_at(f"2026-12-08T20:{minute:02d}:00.000Z")[("COMMENTS", "RIV-9")][
                "limit"
            ]
            for minute in range(30)
        }
        self.assertEqual(limits, set(range(25, 36)))

    def test_get_issue_alternates_between_identifier_and_uuid(self):
        ids = {
            self.reads_at(stamp)[("ISSUE", "RIV-9")]["id"]
            for stamp in (self.START, self.MINUTE_LATER)
        }
        self.assertEqual(ids, {"RIV-9", "uuid-RIV-9"})

    def test_listing_lines_without_a_uuid_get_the_identifier(self):
        self.set_clock(self.MINUTE_LATER)
        answer = self.relay.command_check(["RIV-9 2026-12-08T19:58:30.250Z"])
        self.assertEqual(reads(answer)[("ISSUE", "RIV-9")], {"id": "RIV-9"})

    def test_title_status_and_labels_come_from_the_issues_read(self):
        # get_issue may be cached; only its description is used.
        self.baseline(issue())
        later = issue(
            updated_at="2026-10-21T11:00:00.000Z",
            labels=["agent:gigi"],
            comments=[comment("c1", "phagey: go", "2026-10-21T10:51:00.000Z")],
        )
        self.relay.command_check([f"RIV-9 {later['updatedAt']}"])
        self.write_snapshot(later)
        stale = dict(later, labels=[], status="Backlog", title="Old title")
        stale.pop("comments")
        (self.home / "pending" / "RIV-9.json").write_text(json.dumps(stale))
        self.relay.command_relay()
        mail = self.mails()[0]
        self.assertEqual(mail["args"][2], "monorepo/crew/gigi")
        self.assertIn("Title of RIV-9", mail["stdin"])
        self.assertIn("(Todo)", mail["stdin"])

    def test_an_issue_missing_from_the_issues_read_fails_loudly(self):
        self.baseline(issue())
        later = issue(updated_at="2026-10-21T11:00:00.000Z")
        self.relay.command_check([f"RIV-9 {later['updatedAt']}"])
        self.write_snapshot(later)
        (self.home / "pending" / "issues-1.json").write_text(
            json.dumps({"issues": [], "hasNextPage": False})
        )
        with self.assertRaises(self.relay.RelayError):
            self.relay.command_relay()


if __name__ == "__main__":
    unittest.main()
