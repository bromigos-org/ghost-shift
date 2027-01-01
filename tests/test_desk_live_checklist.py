"""The live-call checklist (docs/desk-live-call-checklist.md, ticket 1282 as
narrowed by ticket 2469): the procedure for the first real call that measures
a spoken ask to its first appearance on the board. It lists the access and
services, shows how to record the ask and its first appearance, and leaves
the result fields empty: nothing is measured until a real call is run, and
offline tests are not live evidence. What it tells the tester to read must be
what the code writes. No network."""

from __future__ import annotations

import inspect
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import livecall  # noqa: E402
from agentlib import wrapup  # noqa: E402

DOC = os.path.join(ROOT, "docs", "desk-live-call-checklist.md")


def read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def section(text: str, heading: str) -> str:
    """The body of a `## ` section, up to the next one."""
    found = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if found is None:
        raise AssertionError(f"no section {heading!r}")
    return found.group(1)


def record(text: str) -> dict:
    """The fields of the record block, as written."""
    block = re.search(r"^## 3\. The record\n.*?```text\n(.*?)```", text, re.M | re.S)
    if block is None:
        raise AssertionError("no record block")
    fields = {}
    for line in block.group(1).splitlines()[1:]:
        name, _, value = line.partition(":")
        fields[name.strip()] = value.strip()
    return fields


class Checklist(unittest.TestCase):
    def setUp(self):
        self.text = read(DOC)

    def test_the_desk_docs_link_it(self):
        self.assertIn("(desk-live-call-checklist.md)", read(os.path.join(ROOT, "docs", "desk.md")))

    def rows(self, heading: str, letter: str) -> list:
        body = section(self.text, "1. Access and services")
        found = re.search(rf"^### {re.escape(heading)}\n(.*?)(?=^### |\Z)", body, re.M | re.S)
        self.assertIsNotNone(found, f"no subsection {heading!r}")
        rows = re.findall(rf"^\| {letter}(\d+) \| (.+?) \| (.+?) \|$", found.group(1), re.M)
        self.assertEqual([int(n) for n, _, _ in rows], list(range(1, len(rows) + 1)), "numbered without gaps")
        for _, _, how in rows:
            self.assertTrue(how.strip(), "each line says how to see it")
        return rows

    def test_access_and_services_are_listed_each_with_how_to_see_it(self):
        rows = self.rows("Before the timed ask", "P") + self.rows("Seen during and after the call", "O")
        needed = " ".join(r[1] for r in rows)
        for service in ("allowed_actors", "seat", "captions", "people", "gateway", "broker", "session store", "tracker",
                        "wrap-up", "live view"):
            self.assertIn(service, needed)

    def test_the_gate_holds_only_what_can_be_checked_before_the_ask(self):
        """The lines that stop the run are checkable before the ask is said:
        a filed ticket, desk.json or the wrap-up's digest exist only once
        the call is on or over, so they are observations, never the gate."""
        gate = self.rows("Before the timed ask", "P")
        self.assertGreaterEqual(len(gate), 6)
        for _, needed, how in gate:
            for later in ("filed card", "desk.json", "digest exists", "after the call", "speaker not matched", "Paused"):
                self.assertNotIn(later, how, needed)
        seen = " ".join(" ".join(r[1:]) for r in self.rows("Seen during and after the call", "O"))
        for later in ("tracker ref", "desk.json", "digest", "speaker not matched", "Paused"):
            self.assertIn(later, seen)
        self.assertIn("never a reason to throw the run away", section(self.text, "1. Access and services"))

    def test_the_gateway_is_checked_apart_from_the_delay_being_measured(self):
        """A slow or missing card must not disqualify the run that measures
        it, and the gate must not wait on the board at all: the gateway's
        line is read from the desk job's own start line, before the call is
        joined. Whether a pass reached the model is an observation."""
        gateway = next(how for _, needed, how in self.rows("Before the timed ask", "P") if "gateway" in needed)
        self.assertIn("live: on", gateway)
        self.assertIn("nothing is extracted", gateway)
        for board in ("card", "board", "Heard in the call", "warm-up", "typed"):
            self.assertNotIn(board, gateway)
        self.assertNotRegex(gateway, r"within (about )?(a|\d+) (minute|second)")
        seen = " ".join(" ".join(r[1:]) for r in self.rows("Seen during and after the call", "O"))
        for read in ("passes.count", "passes.failed", "passes.errors", "a pass failed"):
            self.assertIn(read, seen)

    def observed(self, number: int) -> str:
        return next(" ".join(r[1:]) for r in self.rows("Seen during and after the call", "O") if int(r[0]) == number)

    def test_storing_the_ask_is_shown_by_the_store_not_by_store_sent(self):
        """`live.store` reads `sent` with no session grant and when every
        retry failed (Code below), so it never proves the ask was stored:
        O5 reads the ask's own identity back from the store's record of the
        call, and says "not verified" when that read was not made."""
        stored = self.observed(5)
        for read in ("GET /v1/t/{tenant}/calls/<date>", "`said`", "live/<run>.<attempt>/<n>", "not verified"):
            self.assertIn(read, stored)
        self.assertIn("never shows", stored)

    def test_passes_that_reached_the_model_and_failed_ones_are_recorded_apart(self):
        """One failed pass does not make a run whose other passes came back
        a "no": O7 records the two counts and tells a mixed run from one
        where no pass came back."""
        passes = self.observed(7)
        for outcome in ("all came back", "mixed", "none came back", "passes.count", "passes.failed"):
            self.assertIn(outcome, passes)
        self.assertNotIn("passes.failed` is 0 (else", passes)

    def test_how_to_record_the_spoken_ask_and_its_first_appearance(self):
        body = section(self.text, "2. Recording the spoken ask and its first appearance")
        for step in ("spoken at", "on the board at", "in-call ticket link", "live.json", "Heard in the call, not in the record"):
            self.assertIn(step, body)


class Record(unittest.TestCase):
    def setUp(self):
        self.fields = record(read(DOC))

    def test_fields_for_the_delay_the_ticket_link_and_the_reconciliation(self):
        for name in ("spoken at", "on the board at", "measured delay (seconds)", "in-call ticket link",
                     "wrap-up reconciliation result", "live.json said_to_screen"):
            self.assertIn(name, self.fields)

    def test_no_result_is_claimed_before_a_real_call(self):
        self.assertEqual({v for v in self.fields.values()}, {"<not measured yet>"}, self.fields)
        self.assertIn("not live evidence", read(DOC))


class Code(unittest.TestCase):
    """What the checklist tells the tester to read is what main writes."""

    def test_live_json_has_the_seconds_it_names(self):
        source = inspect.getsource(livecall.LiveCall.summary)
        text = read(DOC)
        for key in ("said_to_screen", "screen_to_filed", "filed_to_started"):
            self.assertIn(f'"{key}"', source)
            self.assertIn(f"seconds.{key}", text)
        for key in ('"quote"', '"line"', '"state"', '"ref"'):
            self.assertIn(key, source)

    def test_the_gateway_lines_it_reads_are_what_the_desk_logs(self):
        """The gate's start line and the observation's failure line are the
        desk's own words (deskd.live_call, livecall.Extractor._failed), and
        live.json carries the passes it names."""
        import deskd  # noqa: E402  (beside livecall)
        text = read(DOC)
        start = inspect.getsource(deskd.live_call)
        self.assertIn('log("live: " + (', start)
        for words in ("on; what is said is turned into items on the lab's own model while the call is on",
                      "the transcript is kept, nothing is extracted ("):
            self.assertIn(words, start)
            self.assertIn("live: " + words, text)
        self.assertIn("live: a pass failed", inspect.getsource(livecall.Extractor._failed))
        self.assertIn('"passes"', inspect.getsource(livecall.LiveCall.summary))
        with tempfile.TemporaryDirectory() as home:
            transcript = livecall.Transcript(os.path.join(home, "live-transcript.md"))
            extractor = livecall.Extractor(transcript, "1.1")
            passes = livecall.LiveCall(transcript, extractor, board=None, date="2026-12-16", background=False).summary()["passes"]
        for key in ("count", "failed", "errors"):
            self.assertIn(key, passes)
        take = inspect.getsource(deskd.take_call)
        self.assertLess(take.index("live_call("), take.index("meet.live = desk.live"), "the line is logged before the call is heard")

    def test_an_empty_call_writes_the_store_field_the_access_list_reads(self):
        with tempfile.TemporaryDirectory() as home:
            transcript = livecall.Transcript(os.path.join(home, "live-transcript.md"))
            extractor = livecall.Extractor(transcript, "1.1")
            live = livecall.LiveCall(transcript, extractor, board=None, date="2026-12-16", background=False)
            summary = live.summary()
        self.assertEqual(summary["store"], "sent")
        self.assertEqual(summary["items"], [])

    def test_store_sent_is_not_proof_the_ask_was_stored(self):
        """What O5 says of `live.store`: `sent` with no session grant, and
        `sent` when the broker never answered (every retry 503), so only the
        store's own record of the call shows the ask; the route O5 reads is
        the store's, and it answers `said`."""
        with tempfile.TemporaryDirectory() as home:
            transcript = livecall.Transcript(os.path.join(home, "live-transcript.md"))
            unsent = livecall.LiveCall(transcript, livecall.Extractor(transcript, "1.1"), board=None, date="2026-12-16", background=False,
                                       send=lambda method, route, body: (503, b""))
            unsent.store({"identity": "live/1.1/1", "type": "action", "title": "An ask", "owner": None, "due": None, "outward": False,
                          "state": "said", "ref": None, "rule": None})
            unsent._send_one(unsent.outbox.get_nowait(), sleep=lambda seconds: None)
            self.assertEqual(unsent.summary()["store"], "sent", "nothing was stored, and it still reads sent")
        with open(os.path.join(ROOT, "sessions", "sessions.py"), encoding="utf-8") as handle:
            store = handle.read()
        self.assertIn("GET /v1/t/{tenant}/calls/{YYYY-MM-DD}", store)
        self.assertIn('"said": said', store)
        self.assertIn("GET /v1/t/{tenant}/calls/<date>", read(DOC))

    def test_each_reconciliation_outcome_reads_as_the_checklist_says(self):
        """Not the wrap-up's source but its output: the real reconcile and
        render (scripts/agentlib/wrapup.py), fed through the real reader of
        live.json (agentlib/desk.py `live_items`), give each outcome the
        checklist tells the tester to look for, in the place it says."""
        from agentlib import desk as desklib  # noqa: E402
        text = read(DOC)
        step = re.search(r"^6\. \*\*After the wrap-up\*\*(.*)$", section(text, "2. Recording the spoken ask and its first appearance"), re.M).group(1)
        record = "Nick: Action for Nick: add a dark mode toggle to the settings page.\nAlex: Fine by me."
        ask = {"identity": "live/1.1/1", "type": "action", "title": "Dark mode toggle", "state": "recorded", "ticket": 1, "ref": "ticket 9",
               "quote": "add a dark mode toggle to the settings page"}
        misheard = {"identity": "live/1.1/2", "type": "action", "title": "Light mode", "state": "recorded", "ticket": 2, "ref": "ticket 10",
                    "quote": "remove the light mode from the billing page"}

        # matched: the ask filed in the call is marked with its ref and not proposed again.
        built = wrapup.reconcile({"items": [], "unverified": [], "uncaptured": []}, desklib.live_items({"items": [ask]}), record)
        digest = wrapup.render({"date": "2026-12-16"}, built, [])
        self.assertEqual(built["uncaptured"], [], "filed in the call: never proposed again")
        self.assertIn("(heard live in the call; handed over then: ticket 9)", digest)
        self.assertIn('"heard live in the call; handed over then: <ref>"', step)
        self.assertIn("not proposed again", step)

        # A repeat proposal, the way to filing twice (offline this shows only the proposal, never a second
        # ticket): an ask the wrap-up does not see as handed over is proposed again, under the call's label,
        # so the checklist has the tester look for a second item with that label on the tracker.
        unfiled = dict(ask, state="said", ticket=None, ref=None)
        again = wrapup.reconcile({"items": [], "unverified": [], "uncaptured": []}, desklib.live_items({"items": [unfiled]}), record)
        self.assertEqual(len(again["uncaptured"]), 1)
        self.assertIn("## Asked for in the call, not captured anywhere", wrapup.render({"date": "2026-12-16"}, again, []))
        [proposed] = wrapup.tracker_entries({"date": "2026-12-16", "lines": record.split("\n")}, again, 3)
        self.assertEqual(proposed["labels"], [wrapup.LABEL.format(date="2026-12-16")])
        self.assertIn("a second ticket was filed for the same ask", step)
        self.assertIn("labelled `meeting:<date>`", step)

        # not in the record: words the record does not have are listed under their heading, never filed.
        built = wrapup.reconcile({"items": [], "unverified": [], "uncaptured": []}, desklib.live_items({"items": [misheard]}), record)
        digest = wrapup.render({"date": "2026-12-16"}, built, [])
        self.assertEqual(built["uncaptured"], [])
        self.assertIn("## Heard in the call, not in the record", digest)
        self.assertIn("(heard live as live/1.1/2; no such words in the record)", digest)
        self.assertIn('under "Heard in the call, not in the record"', step)
        for outcome in ("**matched**", "**filed twice**", "**not in the record**", "**missing**"):
            self.assertIn(outcome, text)

if __name__ == "__main__":
    unittest.main()
