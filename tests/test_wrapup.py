"""A call's wrap-up (agentlib/wrapup.py, docs/meetings.md), on a redacted
call record (tests/fixtures/meetings: two founders, placeholders for every
name) and canned answers for two of its parts, as the model job hands them
on. Fixture config only: nothing here reads this repository's own business."""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import schedules, trackeritems, wrapup  # noqa: E402

with open(os.path.join(ROOT, "tests", "fixtures", "meetings", "2026-11-29.txt"), encoding="utf-8") as _handle:
    RECORD_TEXT = _handle.read()
RECORD = {"date": "2026-11-29", "title": "Founders call", "ref": "ABC-40", "url": "https://tracker.example/doc/1", "updated_at": "", "text": RECORD_TEXT,
          "truncated": False, "kind": "linear"}


def item(type_, quote, line, **more):
    return dict({"type": type_, "title": more.pop("title", quote[:60]), "text": quote, "quote": quote, "line": line, "speaker": None, "owner": None,
                 "due": None, "qualifiers": [], "certainty": "explicit", "automation": None, "ticket": None, "corrects": None, "outward": False,
                 "done_when": None}, **more)


PART_1 = [
    # An implied monitor: "it never worked and nobody knew". The model named
    # line 160; the words are on 165.
    item("automation", "It doesn't look like it ever worked", 160, title="Watch comment-to-DM delivery for silent failures", automation="monitor",
         certainty="implied", speaker="Founder B"),
    # A figure the assistant later corrected in the call.
    item("highlight", "So 393 warm signups haven't heard from you at all.", 333, title="393 warm signups never heard from us"),
]
PART_2 = [
    item("highlight", "My earlier read overstated it.", 359, title="Held signups: 422, mostly bots; two drafts unapproved",
         corrects={"line": 333, "quote": "393 warm signups haven't heard from you at all"}),
    # Limits said with a decision stay with it; one the record never says goes.
    item("decision", "we're going to do manual posting on all social accounts but we can automate the salesfunnel side on all accounts", 395,
         title="Post by hand; automate the sales funnel, Instagram first", qualifiers=["for now", "on all accounts", "start with Instagram", "until March"]),
    item("decision", "I always want to have some kind of discount going while we try to get these first customers", 370,
         title="Keep a discount running", qualifiers=["while we try to get these first customers"]),
    item("automation", "compare that post's reach to normal", 401, title="Compare reach on automated posts with the baseline", automation="monitor",
         certainty="implied"),
    item("automation", "follow after this call we need to make sure that we are putting it in motion", 430,
         title="Check every call item is moving a few days after the call", automation="monitor", speaker="Founder A"),
    item("automation", "we need a system that doesn't require like human input every time", 408, title="Detect the pinned trigger word without a person",
         automation="scheduled", speaker="Founder A"),
    # The same ask again from an overlapping part, a shorter quote.
    item("automation", "it ever worked", 165, title="DM monitor", automation="monitor", owner="Founder B's agents", certainty="implied"),
    # Already ticketed (the tracker has ABC-3); a ref the tracker has not.
    item("action", "Build a 27% off offer for trial users that points them to the pro plan", 369, title="Build a 27% trial offer", ticket="ABC-3"),
    item("action", "add it to the trial reminder emails", 369, title="Add the offer to trial reminder emails", ticket="ABC-99", owner="Founder A"),
    # An outward action: listed, never filed.
    item("action", "getting those people that actually say the trigger word to the website", 395, title="Message everyone who said the trigger word",
         outward=True),
    item("suggested", "run it on one post for a few days", 401, title="Trial the automation on one post first"),
    item("manual", "we're going to do manual posting on all social accounts", 395, title="Posting stays manual"),
    # Words that are nowhere in the record: never filed.
    item("action", "We will spend ten thousand on ads tomorrow", 200, title="Spend ten thousand on ads"),
]


def answer(*parts) -> str:
    return "\n\n".join(f"Part {n}:\n```json\n{json.dumps({'items': p})}\n```" for n, p in enumerate(parts, 1))


class Build(unittest.TestCase):
    def setUp(self):
        self.built = wrapup.build(answer(PART_1, PART_2), RECORD_TEXT, {"ABC-3", "ABC-40"})
        self.by_title = {i["title"]: i for i in self.built["items"]}

    def test_a_quote_is_found_at_its_true_line_and_an_invented_one_is_unverified(self):
        dm = next(i for i in self.built["items"] if i["automation"] == "monitor" and "ever worked" in i["quote"])
        self.assertEqual(dm["lines"], [165])
        self.assertEqual([i["title"] for i in self.built["unverified"]], ["Spend ten thousand on ads"])
        self.assertNotIn("Spend ten thousand on ads", self.by_title)

    def test_duplicates_across_parts_merge_by_quote_keeping_what_either_knew(self):
        monitors = [i for i in self.built["items"] if "ever worked" in i["quote"]]
        self.assertEqual(len(monitors), 1)
        self.assertEqual(monitors[0]["quote"], "It doesn't look like it ever worked")
        self.assertEqual(monitors[0]["owner"], "Founder B's agents")

    def test_qualifiers_stay_with_their_decision_only_when_the_record_says_them(self):
        funnel = self.by_title["Post by hand; automate the sales funnel, Instagram first"]
        self.assertEqual(funnel["qualifiers"], ["for now", "on all accounts", "start with Instagram"])
        self.assertEqual(self.by_title["Keep a discount running"]["qualifiers"], ["while we try to get these first customers"])

    def test_a_later_correction_supersedes_the_earlier_statement(self):
        early = self.by_title["393 warm signups never heard from us"]
        self.assertEqual(early["superseded_by"], 359)
        self.assertNotIn("superseded_by", self.by_title["Held signups: 422, mostly bots; two drafts unapproved"])

    def test_a_ticket_counts_only_when_the_tracker_has_it(self):
        self.assertEqual(self.by_title["Build a 27% trial offer"]["ticket"], "ABC-3")
        self.assertIsNone(self.by_title["Add the offer to trial reminder emails"]["ticket"])
        self.assertTrue(any("ABC-99 is not in the tracker" in n for n in self.built["notes"]))

    def test_asked_for_and_not_captured_holds_every_unticketed_ask_and_implied_monitor(self):
        titles = [i["title"] for i in self.built["uncaptured"]]
        for wanted in ("Watch comment-to-DM delivery for silent failures", "Compare reach on automated posts with the baseline",
                       "Check every call item is moving a few days after the call", "Detect the pinned trigger word without a person",
                       "Add the offer to trial reminder emails", "Message everyone who said the trigger word"):
            self.assertIn(wanted, titles)
        self.assertNotIn("Build a 27% trial offer", titles, "already ticketed")
        self.assertNotIn("Trial the automation on one post first", titles, "suggested, not agreed")


class Render(unittest.TestCase):
    def setUp(self):
        self.built = wrapup.build(answer(PART_1, PART_2), RECORD_TEXT, {"ABC-3"})
        self.entries = wrapup.tracker_entries(RECORD, self.built, 4)
        self.text = wrapup.render(RECORD, self.built, self.entries)

    def test_the_digest_opens_with_what_was_asked_for_and_not_captured(self):
        headings = [line for line in self.text.splitlines() if line.startswith("## ")]
        self.assertEqual(headings[0], "## Asked for in the call, not captured anywhere")
        for heading in ("## Decisions", "## Action items", "## Automation asks", "## Open questions", "## Stays manual, or needs a person's yes",
                        "## Suggested, not agreed", "## Highlights", "## Corrected later in the call", "## Handoff brief", "## Unverified"):
            self.assertIn(heading, headings)
        self.assertIn("monitor (implied)", self.text)

    def test_every_line_names_the_record_lines_it_comes_from(self):
        from agentlib import citations
        for line in self.text.splitlines():
            if line.startswith("- ") and not line.startswith("- Unverified:"):
                self.assertRegex(line, r"\[src: L[0-9]{4}\]", line)
        self.assertNotIn("Spend ten thousand", self.text.split("## Unverified")[0])
        self.assertTrue(citations)

    def test_the_wrap_up_says_what_was_corrected_and_keeps_the_limits(self):
        self.assertIn("corrected at L0359: the later statement stands", self.text)
        self.assertIn('"for now"; "on all accounts"; "start with Instagram"', self.text)
        self.assertNotIn("until March", self.text)
        self.assertIn("[owner: owner unclear]", self.text)
        self.assertIn("[founders only: an outward action]", self.text)

    def test_the_handoff_brief_groups_by_owner(self):
        brief = self.text.split("## Handoff brief")[1]
        self.assertIn("**Founder A**", brief)
        self.assertIn("**owner unclear**", brief)
        self.assertLess(brief.index("**Founder A**"), brief.index("**owner unclear**"))


class Proposals(unittest.TestCase):
    def setUp(self):
        self.built = wrapup.build(answer(PART_1, PART_2), RECORD_TEXT, {"ABC-3"})

    def test_proposals_are_keyed_by_the_call_and_line_labelled_and_never_outward(self):
        entries = wrapup.tracker_entries(RECORD, self.built, 10)
        self.assertEqual([e["identity"] for e in entries],
                         ["meeting/2026-11-29/L0165", "meeting/2026-11-29/L0369", "meeting/2026-11-29/L0401", "meeting/2026-11-29/L0408",
                          "meeting/2026-11-29/L0430"])
        self.assertTrue(all(e["labels"] == ["meeting:2026-11-29"] for e in entries))
        self.assertNotIn("Message everyone who said the trigger word", [e["title"] for e in entries])
        from agentlib import ticketstyle, trackeritems
        for entry in entries:
            self.assertEqual(ticketstyle.title_problems(entry["title"]), [], entry["title"])
            # The shared renderer's sections, in its order, and its document
            # for a tracker that renders one (the broker adds the key there).
            headings = [s["heading"] for s in entry["doc"]["sections"]]
            self.assertEqual(headings, ["What this is", "Why it matters", "If you accept", "If you decline", "Size and risk", "Who raised it",
                                        "Where this came from"])
            self.assertEqual(trackeritems.doc_of(entry["doc"]), entry["doc"])
            self.assertEqual([d["label"] for d in entry["doc"]["details"]], ["Evidence", "Done when", "Kind"])
            self.assertIn(ticketstyle.DETAILS_HEADING, entry["text"])
            self.assertTrue("The lead starts a ghost on it once it is ready" in entry["text"] or "no ghost starts it" in entry["text"])
            self.assertNotIn("changed lines", entry["text"], "a call's ask has no size in changed lines")
            self.assertTrue(entry["text"].endswith(f"For the system: key {entry['identity']}"))
            self.assertLessEqual(len(entry["text"]), wrapup.TEXT_BUDGET, "the snapshot keeps the whole text, key line included")
            person = {s["heading"]: s["text"] for s in entry["doc"]["sections"]}
            self.assertEqual(ticketstyle.check({"title": entry["title"], "what": person["What this is"], "why": person["Why it matters"],
                                                "if_accepted": person["If you accept"], "if_declined": person["If you decline"],
                                                "risk": person["Size and risk"]}), [], "the same checks as every other ticket")
        dm = entries[0]
        self.assertIn("Kind: monitor; not sized yet; labels meeting:2026-11-29", dm["text"])
        self.assertIn("the complaint only makes sense with a standing check", dm["text"])
        # Where it came from (docs/ticket-style.md): the call, the line, who
        # said it and their exact words, written by code, not in "Why".
        origin = {s["heading"]: s["text"] for s in dm["doc"]["sections"]}["Where this came from"]
        self.assertIn("founders' call of 2026-11-29, line 165 of its record.", origin)
        self.assertNotIn(" said: ", {s["heading"]: s["text"] for s in dm["doc"]["sections"]}["Why it matters"])

    def test_where_this_came_from_names_the_company_speaker_words_and_record(self):
        record = dict(RECORD, url="https://plane.example/acme/browse/ACME-1/")
        [first] = wrapup.tracker_entries(record, self.built, 1, company="Acme")
        origin = {s["heading"]: s["text"] for s in first["doc"]["sections"]}["Where this came from"]
        item = next(i for i in self.built["uncaptured"] if i["line"] == 165)
        self.assertTrue(origin.startswith("Acme founders' call of 2026-11-29, line 165 of its record."), origin)
        self.assertIn(f"{item['speaker'] or 'Someone on the call'} said: \"", origin)
        self.assertIn(item["quote"][:60], origin)
        self.assertIn("The call's record: https://plane.example/acme/browse/ACME-1/", origin)
        self.assertIn("Where this came from", first["text"])
        self.assertLessEqual(len(first["text"]), wrapup.TEXT_BUDGET)

    def test_a_proposal_that_cannot_meet_the_style_is_not_filed_and_says_why(self):
        bad = dict(self.built, uncaptured=[dict(self.built["uncaptured"][0], title="DM: `check_dm()` in ABC-12", text="`x`")])
        notes = []
        self.assertEqual(wrapup.tracker_entries(RECORD, bad, 5, notes=notes), [])
        self.assertTrue(notes and "no title that meets the ticket style" in notes[0], notes)

    def test_the_cap_holds(self):
        self.assertEqual(len(wrapup.tracker_entries(RECORD, self.built, 2)), 2)

    def test_the_request_block_carries_the_identity_and_the_tick_keys_by_it(self):
        entries = [{k: v for k, v in e.items() if k != "line"} for e in wrapup.tracker_entries(RECORD, self.built, 3)]
        body = "digest\n" + trackeritems.block("meeting-wrapup", 77, entries)
        [(schedule_id, run, wanted)] = trackeritems.requests(body)
        self.assertEqual((schedule_id, run, [w["identity"] for w in wanted]),
                         ("meeting-wrapup", 77, ["meeting/2026-11-29/L0165", "meeting/2026-11-29/L0369", "meeting/2026-11-29/L0401"]))
        bad = json.loads(json.dumps(entries))
        bad[0]["identity"] = "schedule/other/1/1"
        self.assertEqual(len(trackeritems.requests("x\n" + trackeritems.block("meeting-wrapup", 78, bad))[0][2]), 2, "only a meeting identity")

    def test_a_rerun_of_the_same_record_is_marked_and_recognised(self):
        marker = wrapup.marker(RECORD)
        self.assertEqual(wrapup.MARKER_RE.findall("body\n" + marker), [wrapup.fingerprint(RECORD)])
        self.assertNotEqual(wrapup.fingerprint(RECORD), wrapup.fingerprint(dict(RECORD, text=RECORD_TEXT + "\nedited")))


class CarryForward(unittest.TestCase):
    def test_the_block_carries_every_standing_item_and_reads_back(self):
        built = wrapup.build(answer(PART_1, PART_2), RECORD_TEXT, {"ABC-3"})
        entries = wrapup.tracker_entries(RECORD, built, 3)
        carried = wrapup.carry(RECORD, built, entries)
        self.assertTrue(all(c["type"] in ("action", "automation", "open_question") for c in carried))
        by_id = {c["identity"]: c for c in carried}
        self.assertTrue(by_id["meeting/2026-11-29/L0165"]["proposed"])
        self.assertFalse(by_id["meeting/2026-11-29/L0430"]["proposed"], "over this run's cap of 3")
        self.assertEqual(next(c for c in carried if c["ticket"])["ticket"], "ABC-3")
        self.assertTrue(next(c for c in carried if c["outward"])["identity"].endswith("L0395"))
        body = "digest &lt;!-- agent-wrapup record=ffffffffffffffff\n---\n" + wrapup.block("0123456789abcdef", "2026-11-29", "2026-12-06", carried)
        back = wrapup.parse_block(body)
        self.assertEqual((back["record"], back["date"], back["next"]), ("0123456789abcdef", "2026-11-29", "2026-12-06"))
        self.assertEqual([i["identity"] for i in back["items"]], [c["identity"] for c in carried])
        self.assertIsNone(wrapup.parse_block("no block"))
        self.assertIsNone(wrapup.parse_block(wrapup.block("0123456789abcdef", "2026-11-29", None, []))["next"])

    def test_the_next_call_date_is_a_line_in_the_record(self):
        self.assertEqual(wrapup.next_call(RECORD_TEXT), (None, None))
        self.assertEqual(wrapup.next_call("Notes\nNext call: 2026-12-06\nmore"), ("2026-12-06", 2))


class Schedule(unittest.TestCase):
    BODY = "---\nname: Call wrap-up\nwhen: daily 18:00\nkind: wrapup\ntools: [meeting-read, tracker-read]\nmodel: frontier\nfile_to: tracker\nmay_file: 8\n---\nWrap up the call: everything said, overlooking nothing.\n"

    def test_a_wrap_up_reads_the_call_and_never_starts_anything(self):
        job = schedules.parse("call-wrapup", self.BODY)
        self.assertEqual((job.kind, job.file_to, job.auto_start), ("wrapup", "tracker", False))
        for bad in (self.BODY.replace("meeting-read, ", ""), self.BODY.replace("tracker-read", "tracker-read, web"),
                    self.BODY.replace("may_file: 8\n", "may_file: 8\nshape: ticket\n")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("call-wrapup", bad)

    def test_the_part_note_asks_for_every_kind_with_quotes_and_lines(self):
        note = wrapup.part_note(2, 4, 101, 220, "_meeting-part-02.md")
        for needed in ("part 2 of 4", "L0101 to L0220", "`monitor`", "nobody caught it", "putting it in motion", "qualifiers", "corrects",
                       "character for character", "outward"):
            self.assertIn(needed, note)


class Fixture(unittest.TestCase):
    def test_the_fixture_names_no_private_person(self):
        """The call's record is redacted: founders and contacts are
        placeholders; its structure and its asks are kept."""
        self.assertIn("Founder A:", RECORD_TEXT)
        self.assertIn("Founder B:", RECORD_TEXT)
        self.assertGreater(len(RECORD_TEXT.splitlines()), 500)


if __name__ == "__main__":
    unittest.main()
