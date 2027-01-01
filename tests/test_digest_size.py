"""A digest past what GitHub takes (agentlib/ghbody.py; docs/schedules.md,
"A digest past GitHub's size").

2026-12-11: a 35-minute founders' call's wrap-up (about 38 KB of notes and
transcript) failed to file with GitHub's 422 "body is too long (maximum is
65536 characters)": its footer alone (the carry-forward block, the tracker's
request) was past the limit, and nothing was filed, not even the tracker's
items. These tests hold the fake GitHub to that limit."""

import contextlib
import io
import json
import os
import unittest
from unittest import mock

import fake_github as fx
import schedule
import test_review_and_schedule as suite
from agentlib import ghbody, schedroute, schedules, trackeritems, wrapup
from agentlib.github import GitHubError
from fake_github import FakeGitHub

# Gemini's notes write curly quotes and dashes: more bytes than characters.
WORDS = ("the new onboarding flow needs a check on every step \u2014 so that nobody waits for a reply that never comes and the founders\u2019 "
         "list shows each stalled account the same day with its owner named and the next step written down in plain words for the team")


def held_to_githubs_limit(fake):
    """The fake's writes refuse a body GitHub would refuse."""
    create, comment = fake.create_issue, fake.comment

    def create_issue(owner, name, title, body, labels, assignees=None, milestone=None):
        if len(body) > ghbody.GITHUB_MAX:
            raise GitHubError(422, "POST", f"/repos/{owner}/{name}/issues", "Validation Failed; body is too long (maximum is 65536 characters)")
        return create(owner, name, title, body, labels, assignees, milestone)

    def comment_(owner, name, number, body):
        if len(body) > ghbody.GITHUB_MAX:
            raise GitHubError(422, "POST", f"/repos/{owner}/{name}/issues/{number}/comments", "Validation Failed; body is too long")
        return comment(owner, name, number, body)

    fake.create_issue, fake.comment = create_issue, comment_


class Bodies(unittest.TestCase):
    def test_pieces_join_back_whole_and_each_is_within_the_budget(self):
        text = "\n".join(f"## Section {n}\n\n" + "\n".join(f"- {WORDS} ({n}.{m}) é" for m in range(40)) for n in range(20))
        pieces = ghbody.pieces(text, 9000)
        self.assertGreater(len(pieces), 5)
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(ghbody.size(p) <= 9000 for p in pieces))
        self.assertTrue(all(p.endswith("\n") for p in pieces[:-1]), "cut at a line's end")

    def test_a_request_block_too_large_is_drawn_again_for_fewer_entries_never_cut(self):
        entries = [{"title": f"Item {n}", "text": WORDS * 4, "labels": ["meeting:2026-12-11"], "assignee": "", "identity": f"meeting/2026-12-11/L{n:04d}"}
                   for n in range(1, 31)]

        def render(chosen):
            return ["For the tracker:"] + [f"- {e['title']}" for e in chosen] + [trackeritems.block("call-wrapup", 7, chosen)]
        units = ghbody.split(render, entries, 6000)
        self.assertGreater(len(units), 1)
        back = [e for unit in units for (_sid, _run, wanted) in trackeritems.requests("\n".join(unit)) for e in wanted]
        self.assertEqual([e["identity"] for e in back], [e["identity"] for e in entries])
        self.assertTrue(all(ghbody.size("\n".join(unit)) <= 6000 for unit in units))

    def test_the_last_measure_keeps_what_the_system_reads_whole_and_puts_the_rest_below(self):
        block = trackeritems.block("call-wrapup", 7, [{"title": f"Item {n}", "text": WORDS, "labels": [], "assignee": "", "identity": f"meeting/2026-12-11/L{n:04d}"} for n in range(1, 40)])
        text = "\n".join([f"- line {n}: {WORDS}" for n in range(300)] + [block, "- a ticket: #7 <!-- agent-schedule-ticket app#7 run=1 -->", "The end."])
        self.assertGreater(ghbody.size(text), ghbody.GITHUB_MAX)
        body, rest = ghbody.laid_out(text)
        self.assertTrue(rest)
        self.assertTrue(all(ghbody.size(piece) <= ghbody.BUDGET for piece in [body, *rest]))
        self.assertTrue(body.startswith("- line 0: "))
        self.assertEqual(trackeritems.requests(body), trackeritems.requests(text))
        self.assertIn("- a ticket: #7 <!-- agent-schedule-ticket app#7 run=1 -->", body)
        for line in text.replace(block, "").splitlines():
            self.assertIn(line, "\n".join([body, *rest]))
        self.assertEqual(ghbody.laid_out("short"), ("short", []))
        with self.assertRaises(ghbody.TooLong):
            ghbody.laid_out("x\n" + block + "\ny", 5000)

    def test_the_marks_are_found_in_one_pass_with_the_lines_they_stand_in(self):
        text = "one\n- a <!-- x --> b <!-- y\nz --> c <!-- d -->\ntwo\n<!-- e\nf -->\nthree <!-- never closed\n"
        self.assertEqual(ghbody._marked(text), ("- a <!-- x --> b <!-- y\nz --> c <!-- d -->\n<!-- e\nf -->", "one\n\ntwo\n\nthree <!-- never closed\n"))
        self.assertEqual(ghbody._marked("<!-- a -->"), ("<!-- a -->", ""))
        self.assertEqual(ghbody._marked(""), ("", ""))
        import time
        began = time.monotonic()
        for line in ("x" * 2_000_000, "x <!-- a --> " * 100_000, "<!-- a -->\n" * 100_000):
            marks, prose = ghbody._marked(line)
            self.assertEqual(len(marks) + len(prose), len(line) if "\n" not in line else len(line) - 1 + 100_000)
        self.assertLess(time.monotonic() - began, 5)

    def test_the_tick_reads_every_block_a_part_can_hold(self):
        """The updates' and the comments' readers stopped at 40,000 characters, and a part holds 60,000: a longer one was asked for by nobody."""
        text = "\u201c" * 440                     # six characters each in the block
        for made, read in ((schedroute.update_block("ci-doctor", 7, [{"key": f"finding/{n:016x}/20261223", "text": text, "close": False} for n in range(20)]), schedroute.updates),
                           (trackeritems.comment_block("call-wrapup", 7, [{"ref": f"ABC-{n}", "text": "\u201c" * 900, "identity": f"meeting/2026-12-11/L{n:04d}"} for n in range(1, 10)]),
                            trackeritems.comment_requests)):
            self.assertGreater(len(made), 41_000)
            self.assertTrue(ghbody.fits(made))
            [(_sid, _run, wanted)] = read(made)
            self.assertIn(len(wanted), (9, 20))

    def test_a_filing_step_posts_by_the_two_functions_that_measure_last(self):
        """Anything else added to a body would pass the limit again, as on 2026-12-11 and 2026-12-23."""
        import ast
        with open(schedule.__file__, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        posts = {(function.name, call.func.attr) for function in ast.walk(tree) if isinstance(function, ast.FunctionDef) for call in ast.walk(function)
                 if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in ("create_issue", "comment")
                 and not (isinstance(call.func.value, ast.Name) and call.func.value.id in ("experiments", "planwatch", "defects"))}
        self.assertEqual(posts, {("post_issue", "create_issue"), ("post_issue", "comment"), ("post_comment", "comment")})

    def test_a_ticket_past_the_limit_goes_on_in_comments(self):
        gh = FakeGitHub()
        held_to_githubs_limit(gh)
        issue = schedule.post_issue(gh, "acme", "app", "A ticket", "\n".join(f"{n} {WORDS}" for n in range(600)), ["filed"])
        self.assertEqual({call[2] for call in gh.did("comment")}, {issue["number"]})
        said = gh.did("create_issue")[0][3] + "".join(call[3] for call in gh.did("comment"))
        self.assertTrue(all(f"{n} {WORDS}" in said for n in range(600)))

    def test_the_dashboard_and_one_body_keep_their_head_and_say_what_is_left_out(self):
        text = ghbody.lines_within([f"line {n}" for n in range(20000)], 5000, "- {n} more")
        self.assertTrue(text.startswith("line 0\n"))
        self.assertLessEqual(ghbody.size(text), 5000)
        self.assertRegex(text, r"- \d+ more$")

    def test_the_desks_notes_and_live_line_stay_within_githubs_limit_in_bytes(self):
        from agentlib import desk
        notes = desk.notes_comment("2026-12-11", 7, 1, "2026-12-11T19:00:00Z", ("Founder A said “ship it” — then left.\n" * 4000))
        self.assertLessEqual(ghbody.size(notes), ghbody.GITHUB_MAX)
        [entry] = desk.notes_entries([{"user": {"login": "github-actions[bot]"}, "body": notes}])
        self.assertTrue(entry["text"].startswith("Founder A said “ship it”"))
        items = [{"identity": f"live/7.1/{n}", "type": "action", "title": "Ship it", "quote": "“" * 300, "state": "said"} for n in range(1, 200)]
        self.assertLessEqual(ghbody.size(desk.live_comment("2026-12-11", 7, 1, desk.live_items({"items": items}))), ghbody.GITHUB_MAX)

    def test_the_carry_block_keeps_every_item_within_its_budget(self):
        carried = [{"identity": f"meeting/2026-12-11/L{n:04d}", "type": "action", "automation": None, "title": f"Do the thing number {n} for the team",
                    "owner": "Founder A", "due": "Friday", "ticket": None, "proposed": False, "outward": False, "lines": [n],
                    "quote": (WORDS + " " + WORDS)[:300], "speaker": "Founder A"} for n in range(1, wrapup.MAX_CARRY + 1)]
        made = wrapup.block("0123456789abcdef", "2026-12-11", None, carried)
        self.assertLessEqual(ghbody.size(made), wrapup.CARRY_BUDGET + 200)
        back = wrapup.parse_block(made)
        self.assertEqual([i["identity"] for i in back["items"]], [c["identity"] for c in carried], "every item, whole and parseable")
        small = wrapup.parse_block(wrapup.block("0123456789abcdef", "2026-12-11", None, carried[:3]))
        self.assertEqual(small["items"][0]["quote"], carried[0]["quote"], "a short call keeps its quotes whole")


class LongCall(suite.Base):
    """The wrap-up of a long call, end to end, against GitHub's limit."""
    BUSINESS = fx.BUSINESS + "tickets:\n  plane:\n    workspace: acme\n    projects:\n      ACME:\n        default_repo: \"\"\n"
    TEXT = ("---\nname: Call wrap-up\nwhen: daily 18:00\nkind: wrapup\ntools: [meeting-read, tracker-read]\nmodel: frontier\nfile_to: tracker\n"
            "may_file: 8\n---\nWrap up the founders' call: everything said, overlooking nothing.\n")

    module = schedule
    tickets_step = suite.Schedule.tickets_step
    hand_over = suite.Schedule.hand_over

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="call-wrapup", IN_ACCOUNT="2")
        self.writer = FakeGitHub()
        for patch in (mock.patch.object(schedule, "GitHub", lambda token, api=None: self.writer),
                      mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, self.TEXT))):
            patch.start()
            self.addCleanup(patch.stop)
        clock = mock.patch.object(schedule, "datetime")
        clock.start().now.return_value = fx.NOW
        self.addCleanup(clock.stop)
        from agentlib import config as config_mod, meetingread
        business = mock.patch.object(schedule.config, "load", lambda path=None: config_mod.parse(self.BUSINESS))
        business.start()
        self.addCleanup(business.stop)
        self.meetingread = meetingread
        held_to_githubs_limit(self.control)
        # A 35-minute call: 400 long lines, an ask on most of them.
        lines = [f"Founder {'AB'[n % 2]}: ask {n}: {WORDS} ({n})" for n in range(1, 401)]
        self.record = {"date": "2026-12-11", "title": "Founders call", "ref": "ACME-40", "url": None, "updated_at": "", "text": "\n".join(lines),
                       "truncated": False, "kind": "plane"}
        items = []
        for n in range(1, 121):
            line = lines[n * 3 - 1]
            items.append({"type": ("action", "automation", "open_question", "decision")[n % 4], "title": f"Follow up on ask {n * 3} with the team",
                          "text": f"Someone follows up on ask {n * 3}.", "quote": line.split(": ", 1)[1][:300], "line": n * 3, "speaker": line.split(":")[0],
                          "owner": None, "due": None, "qualifiers": [], "certainty": "explicit", "automation": "monitor" if n % 4 == 1 else None,
                          "ticket": None, "corrects": None, "outward": False, "done_when": "the founders see it done", "about": "product"})
        self.answer = "Part 1:\n```json\n" + json.dumps({"items": items}) + "\n```\n"

    def plan(self):
        with mock.patch.dict(os.environ, {"MEETING_RECORD": self.meetingread.pack(self.record)}):
            plan = self.tickets_step(self.answer)
        self.assertEqual(len(plan["tracker"]), 8)
        footer_alone = len(wrapup.block("0" * 16, "2026-12-11", None, plan["carry"])) + len(trackeritems.block("call-wrapup", 1, plan["tracker"]))
        self.assertGreater(len(plan["digest"]) + footer_alone, ghbody.GITHUB_MAX, "the call is past what one issue takes")
        return plan

    def written(self):
        return [(entry[2], entry[3], entry[4]) for entry in self.control.did("create_issue")], [entry[3] for entry in self.control.did("comment")]

    def test_a_call_past_githubs_limit_files_every_part_within_it(self):
        plan = self.plan()
        with mock.patch.dict(os.environ, {"MEETING_RECORD": self.meetingread.pack(self.record)}):
            self.assertEqual(schedule.file(), 0)
        issues, comments = self.written()
        for body in [b for _t, b, _l in issues] + comments:
            self.assertLessEqual(len(body), ghbody.GITHUB_MAX)
            self.assertLessEqual(ghbody.size(body), ghbody.BUDGET)
        [digest] = [b for _t, b, labels in issues if "schedule:call-wrapup" in labels]
        # The machine block, whole and parseable, in the digest the next brief reads.
        carried = wrapup.parse_block(digest)
        self.assertEqual([i["identity"] for i in carried["items"]], [c["identity"] for c in plan["carry"]])
        self.assertEqual(wrapup.MARKER_RE.findall(digest), [carried["record"]])
        self.assertIn("Wrap-up of the call of 2026-12-11", digest, "the summary opens the digest")
        # Every tracker item, asked in digest-labelled issues the tick reads, filed before the digest.
        asked = [e["identity"] for _t, body, labels in issues if labels == ("digest",) for _s, _r, wanted in trackeritems.requests(body) for e in wanted]
        self.assertEqual(asked, [e["identity"] for e in plan["tracker"]])
        self.assertTrue(all("(part " in title for title, _b, labels in issues if labels == ("digest",)))
        self.assertLess(issues.index(next(i for i in issues if i[2] == ("digest",))), issues.index(next(i for i in issues if "schedule:call-wrapup" in i[2])))
        self.assertTrue(self.control.did("close_issue"), "the parts are filed closed")
        # The rest of the text follows in comments: nothing of it is lost.
        self.assertTrue(comments)
        self.assertTrue(all(c.startswith("**Call wrap-up: ") for c in comments))
        whole = digest + "".join(comments)
        for line in plan["digest"].splitlines():
            if line.startswith("- ") and "[src: L" in line:
                self.assertIn(line, whole)

    def test_a_digest_names_the_ledgers_its_run_had_no_copy_of(self):
        from agentlib import ledgerread, ownersdigest, quiet
        self.plan()
        with mock.patch.dict(os.environ, {"MEETING_RECORD": self.meetingread.pack(self.record)}), \
                mock.patch.object(ledgerread, "lost", lambda cfg: ["runs", "grants"]):
            self.assertEqual(schedule.file(), 0)
        [digest] = [b for _t, b, labels in self.written()[0] if "schedule:call-wrapup" in labels]
        self.assertEqual(quiet.read_lost(digest), ["grants", "runs"])
        self.assertEqual(quiet.read_lost(ownersdigest.stub("cost-guard", [quiet.lost_marker(["grants"])])), ["grants"], "the stub of an owners' digest keeps it")
        self.assertEqual((quiet.lost_marker([]), quiet.read_lost("no mark")), ("", []))

    def test_the_tracker_items_are_filed_when_github_refuses_the_digest(self):
        # A normal call, and a digest GitHub refuses for any reason: its requests are posted on their own first.
        self.answer = "Part 1:\n```json\n" + json.dumps({"items": json.loads(self.answer.split("```json\n")[1].split("\n```")[0])["items"][:12]}) + "\n```\n"
        with mock.patch.dict(os.environ, {"MEETING_RECORD": self.meetingread.pack(self.record)}):
            plan = self.tickets_step(self.answer)
        self.assertTrue(plan["tracker"])
        create = self.control.create_issue

        def refuse_the_digest(owner, name, title, body, labels, assignees=None, milestone=None):
            if "schedule:call-wrapup" in labels:
                raise GitHubError(502, "POST", f"/repos/{owner}/{name}/issues", "Server Error")
            return create(owner, name, title, body, labels, assignees, milestone)
        self.control.create_issue = refuse_the_digest
        said, out = io.StringIO(), {}
        with mock.patch.dict(os.environ, {"MEETING_RECORD": self.meetingread.pack(self.record)}), contextlib.redirect_stdout(said), \
             mock.patch.object(schedule.runtime, "set_output", out.__setitem__):
            self.assertEqual(schedule.file(), 0)
        self.assertEqual(out["unfiled"], "1", "the job after it fails the run")
        self.assertIn("::error::not filed: the digest (502 Server Error)", said.getvalue())
        issues, _comments = self.written()
        asked = [e["identity"] for _t, body, labels in issues if labels == ("digest",) for _s, _r, wanted in trackeritems.requests(body) for e in wanted]
        self.assertEqual(asked, [e["identity"] for e in plan["tracker"]], "the items are asked of the tick all the same")

    def test_a_digest_refused_whole_once_is_posted_again_with_its_requests_apart(self):
        self.answer = "Part 1:\n```json\n" + json.dumps({"items": json.loads(self.answer.split("```json\n")[1].split("\n```")[0])["items"][:12]}) + "\n```\n"
        with mock.patch.dict(os.environ, {"MEETING_RECORD": self.meetingread.pack(self.record)}):
            plan = self.tickets_step(self.answer)
        create, refused = self.control.create_issue, []

        def refuse_once(owner, name, title, body, labels, assignees=None, milestone=None):
            if "schedule:call-wrapup" in labels and not refused:
                refused.append(title)
                raise GitHubError(502, "POST", f"/repos/{owner}/{name}/issues", "Server Error")
            return create(owner, name, title, body, labels, assignees, milestone)
        self.control.create_issue = refuse_once
        with mock.patch.dict(os.environ, {"MEETING_RECORD": self.meetingread.pack(self.record)}):
            self.assertEqual(schedule.file(), 0)
        issues, _comments = self.written()
        [digest] = [b for _t, b, labels in issues if "schedule:call-wrapup" in labels]
        self.assertEqual(trackeritems.requests(digest), [], "asked once, in its part")
        self.assertIn("GitHub refused this digest whole (502)", digest)
        self.assertIsNotNone(wrapup.parse_block(digest))
        asked = [e["identity"] for _t, body, labels in issues if labels == ("digest",) for _s, _r, wanted in trackeritems.requests(body) for e in wanted]
        self.assertEqual(asked, [e["identity"] for e in plan["tracker"]])


if __name__ == "__main__":
    unittest.main()
