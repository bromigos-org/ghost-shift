"""The lead splits a tracker item that names several repositories into one
part per repository (lead/splitting.py; docs/lead.md, "Grooming the
backlog"): items from the feed's `for_parts`, the parts from the local model
(the frontier when its answer cannot be read), handed to the broker as a
`parts` request in the shape the broker and the tick take. The stand-in
gateway and broker are the lead's tests' own (test_lead.py)."""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import test_lead as T  # noqa: E402
import splitting  # noqa: E402

KEY = "plane/66666666-6666-4666-8666-000000000021"


def item(**changes) -> dict:
    base = {"key": KEY, "ref": "ACME-21", "repos": ["app", "web"], "title": "Show the export field", "what": "The site sends a field the app shows.",
            "why": "People need it.", "if_accepted": "Both change.", "details": "app and web.", "comments": []}
    base.update(changes)
    return base


def answer(*parts, who="local"):
    parts = parts or ({"repo": "app", "title": f"The app shows the field ({who})", "what": "The app reads the export field and shows it on the result screen.",
                       "done_when": "Done when: a test in the app reads the field and the screen shows it."},
                      {"repo": "web", "title": "The site sends the field", "what": "The site's form sends the export field with every upload.",
                       "done_when": "the site's form test sends the field with the upload."})
    return json.dumps({"parts": list(parts)})


CHOICES = [{"repo": "app", "about": "The app people use.", "words": ["phone"], "public": False}, {"repo": "web", "about": "The website.", "public": True},
           {"repo": "tools", "about": "What we run ourselves.", "public": False}]


def checks(body) -> bool:
    """Is this call the second reading (parts-check.md)?"""
    return "BEGIN PARTS" in json.dumps(body)


class Parts(T.Base):
    def setUp(self):
        self.for_parts, self.missing, self.asked = [item()], [], []
        super().setUp()
        self.wrote = lambda body: (200, answer())
        self.local = self.reads
        self.needless: list = []
        self.frontier = lambda model, body: (200, json.dumps({"missing": [], "needless": []}) if checks(body) else answer(who="frontier"))

    per_pass = None

    def reads(self, body):
        self.asked.append(json.dumps(body))
        if checks(body):
            return 200, json.dumps({"missing": self.missing.pop(0) if self.missing else [], "needless": self.needless})
        return self.wrote(body)

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_parts": self.for_parts, "parts_repos": CHOICES}
            if self.per_pass is not None:
                feed["parts_per_pass"] = self.per_pass
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_the_parts_go_to_the_broker_in_the_shape_the_tick_takes(self):
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["repo"], sent["paths"], sent["size"]),
                         ("parts", "parts", KEY, "parts", "", [], 1))
        parts = json.loads(sent["body"])
        self.assertEqual([p["repo"] for p in parts], ["app", "web"])
        self.assertEqual(parts[0]["done_when"], "a test in the app reads the field and the screen shows it.", "\"Done when\" in front is taken off")
        import broker as broker_mod
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(self.lead.splitting.pass_once(), 0, "split once")
        self.assertEqual(self.make().splitting.waiting(), [], "a restart remembers it from the log")

    def test_the_business_says_how_many_a_pass(self):
        """business.yml `limits.lead_parts_per_pass`, through the feed: as
        many as the work slots, not the lead's own 3 (2026-12-11)."""
        self.for_parts = [item(key=f"plane/66666666-6666-4666-8666-{n:012d}", ref=f"ACME-{n}") for n in range(21, 29)]
        self.assertEqual(self.lead.splitting.per_pass(), splitting.MAX_PER_PASS, "the feed says nothing: the lead's own")
        self.per_pass = 6
        self.assertEqual(self.lead.splitting.pass_once(), 6)
        for wrong in (0, 21, True, "6"):
            self.per_pass = wrong
            self.assertEqual(self.lead.splitting.per_pass(), splitting.MAX_PER_PASS, repr(wrong))

    def test_listed_again_after_an_hour_it_is_sent_again_boundedly(self):
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        start = self.lead.splitting.clock()
        self.assertEqual(self.lead.splitting.pass_once(), 0, "listed again at once: the tick's feed is older than the send")
        for n in range(1, splitting.MAX_SENDS):
            self.lead.splitting.clock = lambda n=n: start + n * splitting.RESEND_SECONDS
            self.assertEqual(self.lead.splitting.pass_once(), 1, f"send {n + 1}")
        self.lead.splitting.clock = lambda: start + 10 * splitting.RESEND_SECONDS
        self.assertEqual(self.lead.splitting.pass_once(), 0, "after MAX_SENDS, not every hour")
        self.lead.splitting.clock = lambda: start + (splitting.MAX_SENDS - 1) * splitting.RESEND_SECONDS + splitting.LATER_SECONDS
        self.assertEqual(self.lead.splitting.pass_once(), 1, "but every day: no item is given up")
        self.assertEqual(len({s["request_id"] for s in self.taken}), splitting.MAX_SENDS + 1)

    def test_the_frontier_only_from_the_second_try(self):
        self.wrote = lambda body: (200, answer({"repo": "app", "title": "Only one part here", "what": "x" * 30, "done_when": "y" * 30}))
        self.assertEqual((self.lead.splitting.pass_once(), self.taken, self.frontier_calls()), (0, [], []), "the lab's model first, and nothing is paid")
        self.assertEqual((self.lead.splitting.pass_once(), len(self.asked)), (0, 1), "not again in the next pass")
        start = self.lead.splitting.clock()
        self.lead.splitting.clock = lambda: start + splitting.RESEND_SECONDS
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        self.assertIn("(frontier)", json.loads(self.taken[-1]["body"])[0]["title"])

    def test_nothing_is_sent_when_neither_answer_can_be_read(self):
        self.wrote = lambda body: (200, "Sure! Here are the parts.")
        self.frontier = lambda model, body: (200, "no")
        start = self.lead.splitting.clock()
        for hours in (0, 1):
            self.lead.splitting.clock = lambda: start + hours * splitting.RESEND_SECONDS
            self.assertEqual(self.lead.splitting.pass_once(), 0)
        self.assertEqual(self.taken, [])

    def test_what_no_part_covers_is_written_in_or_goes_with_the_parts(self):
        self.missing = [["The site sends a field", "words the ticket never said"]]
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        write, read, again, last = self.asked
        self.assertNotIn("BEGIN LEFT OUT LAST TIME", write)
        self.assertIn("The site sends a field", again.split("BEGIN LEFT OUT LAST TIME")[1])
        self.assertIn("BEGIN YOUR LAST ANSWER", again)
        self.assertNotIn("left", json.loads(self.taken[-1]["body"])[0])
        self.assertNotIn("never said", again, "only the ticket's own words count")
        self.for_parts, self.missing = [item(key=KEY[:-1] + "2")], [["The site sends a field"], ["The site sends a field"]]
        self.assertEqual((self.lead.splitting.pass_once(), len(self.taken)), (1, 2), "still left out: said with the parts, not a day later")
        self.assertEqual([p.get("left") for p in json.loads(self.taken[-1]["body"])], ['"The site sends a field"', None])
        import broker as broker_mod
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(self.taken[-1]).encode(), self.taken[-1]["business"]))
        # A second writing nobody can read: the first one stands, with what it left out.
        self.for_parts, self.missing, given = [item(key=KEY[:-1] + "4")], [["The site sends a field"]], [answer(), "[]"]
        self.wrote = lambda body: (200, given.pop(0))
        self.assertEqual((self.lead.splitting.pass_once(), json.loads(self.taken[-1]["body"])[0].get("left")), (1, '"The site sends a field"'))
        self.wrote = lambda body: (200, answer())
        self.local = lambda body: (200, "fine!" if checks(body) else answer())
        self.for_parts = [item(key=KEY[:-1] + "3")]
        self.assertEqual((self.lead.splitting.pass_once(), len(self.taken)), (0, 3), "nobody checked it: not sent")

    def test_what_was_said_on_it_since_is_read_with_it_and_by_whom(self):
        """2026-12-23: a ticket whose comment said the forge was built was split into "deploy the forge"."""
        word = {"by": "seat", "at": "2026-12-23", "settles": True, "said": "The form is built: don't build it again. Still missing: the app shows the field."}
        hint = {"by": "ghost", "at": "2026-12-22", "settles": False, "said": "All done, the app shows it too."}
        self.for_parts, self.missing = [item(comments=[hint, word], comments_left_out=2)], [["Still missing: the app shows the field", "All done, the app shows it too"]]
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        write, read, again, _last = self.asked
        said = write.split("BEGIN COMMENTS")[1].split("END COMMENTS")[0]
        self.assertLess(said.index("All done"), said.index("don't build it again"), "the newest last")
        for word_ in ("settles", "seat", "ghost", "older_ones_left_out"):
            self.assertIn(word_, said)
        self.assertIn("don't build it again", read)
        self.assertNotIn("All done", read, "the second reading never hears a hint, so nothing is lost by one")
        left = again.split("BEGIN LEFT OUT LAST TIME")[1]
        self.assertIn("the app shows the field", left, "what is still missing is asked for in the comment's own words")
        self.assertNotIn("All done", left)

    def test_the_ticket_whose_forge_was_built_already(self):
        """The case of 2026-12-23, with the lab's model's own answer of that day: split by its text alone, its first part was
        "deploy the forge in the lab cluster"."""
        said = ("The forge, its runners, its backup test and the engine's forge layer are built: don't build them again. Still missing: the sandbox runs a "
                "full ticket on the forge end to end with its GitHub copy current, and a Dossier with the week's numbers and the cost of moving our own repositories.")
        self.for_parts = [item(repos=["app", "tools"], title="Try our own forge with a copy on GitHub", what="",
                               details="If accepted: a forge deployed in the lab, with backups and monitoring; its workflows on the lab's runners; a first cut of a "
                               "forge layer in the engine. Done when: the sandbox runs a full ticket on the forge end to end and its mirror stays current; a "
                               "Dossier reports the week's numbers.", comments=[{"by": "seat", "at": "2026-12-23", "settles": True, "said": said}])]
        self.wrote = lambda body: (200, answer(
            {"repo": "app", "title": "Run a sandbox ticket on the forge and report metrics", "done_when": "A sandbox ticket completes successfully on the forge with its "
             "GitHub mirror current, and a Dossier report containing the week's metrics and migration cost analysis is generated.",
             "what": "The engine's forge layer is already built. This part requires running a full ticket through the sandbox against the new forge to verify "
             "end-to-end functionality. It also involves generating a Dossier report that captures the week's performance metrics."},
            {"repo": "tools", "title": "Verify the forge deployment and mirror status", "done_when": "The forge is reachable within the lab, the private repository is set "
             "as primary, and the push mirror to GitHub is confirmed active and current.",
             "what": "The forge deployment, runners, and backup tests are already built. This part requires verifying that the private repository is primary in the "
             "lab with a working push mirror to GitHub."}))
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        for reading in self.asked:
            self.assertIn("don't build them again", reading)
            self.assertIn("is built, done or running", reading, "and its rules say what that means")
        for part in json.loads(self.taken[-1]["body"]):
            asks = " ".join(s for s in (part["title"] + ". " + part["what"] + " " + part["done_when"]).split(". ") if "already built" not in s).lower()
            for built in ("deploy the", "deployed", "install", "runner", "backup", "forge layer", "monitoring"):
                self.assertNotIn(built, asks, part["repo"])

    def test_a_ticket_whose_comments_were_not_read_is_not_split(self):
        self.for_parts = [{k: v for k, v in item().items() if k != "comments"}, item(comments=None)]
        self.assertEqual((self.lead.splitting.waiting(), self.lead.splitting.pass_once(), self.asked), ([], 0, []))

    def test_an_answer_a_little_out_of_shape_is_mended_not_lost(self):
        """2026-12-23, the lab's model on eight stuck tickets: two parts for one repository, and a "Done when" too long."""
        app, web = json.loads(answer())["parts"]
        docs = dict(app, title="Say it in the app's documents", what="The documents of the app say how the new field works.", done_when="The page of the app shows it.")
        self.wrote = lambda body: (200, json.dumps({"parts": [app, docs, dict(web, done_when="The form sends it. " + "A test of it passes. " * 20)]}))
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        one, two = json.loads(self.taken[-1]["body"])
        self.assertEqual((one["repo"], one["title"], two["repo"]), ("app", app["title"], "web"))
        self.assertIn(docs["what"], one["what"])
        self.assertIn(app["what"], one["what"])
        self.assertIn("It is done only when this holds too: ", two["what"])
        self.assertLessEqual(len(two["done_when"]), splitting.MAX_DONE)
        import broker as broker_mod
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(self.taken[-1]).encode(), self.taken[-1]["business"]))
        self.for_parts, self.wrote = [item(key=KEY[:-1] + "5")], lambda body: (200, json.dumps({"parts": [app, docs]}))
        self.assertEqual(self.lead.splitting.pass_once(), 0, "one of the item's repositories has no part")

    def test_a_needless_part_of_the_leads_own_choice_is_left_out(self):
        self.needless, self.for_parts = ["web"], [item(repos=[], signs=["app"])]
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        self.assertEqual([p["repo"] for p in json.loads(self.taken[-1]["body"])], ["app"])
        self.for_parts = [item(key=KEY[:-1] + "6")]
        self.assertEqual(self.lead.splitting.pass_once(), 1)
        self.assertEqual([p["repo"] for p in json.loads(self.taken[-1]["body"])], ["app", "web"], "the item's own repositories were somebody's to name")

    def test_an_item_that_names_no_repository(self):
        import broker as broker_mod
        one = json.loads(answer())["parts"][0]
        self.for_parts = [item(repos=[], signs=["app"])]
        for n, given in enumerate(([one], [], json.loads(answer())["parts"]), 1):
            self.for_parts = [item(repos=[], signs=["app"], key=KEY[:-1] + str(n))]
            self.wrote = lambda body, given=given: (200, json.dumps({"parts": given}))
            self.assertEqual(self.lead.splitting.pass_once(), 1)
            self.assertEqual([p["repo"] for p in json.loads(self.taken[-1]["body"])], [p["repo"] for p in given])
            self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(self.taken[-1]).encode(), self.taken[-1]["business"]))
        self.assertIn("What we run ourselves.", self.asked[0], "it is told what each repository is")
        self.assertIn("phone", self.asked[0], "and what is known to be in it")
        self.for_parts = [item(repos=[], key=KEY[:-1] + "9", private=True)]
        self.assertEqual([e["repo"] for e in self.lead.splitting.choices(self.for_parts[0])], ["app", "tools"], "a private subject has no public choice")
        self.assertEqual(self.lead.splitting.pass_once(), 0, "and an answer that names one is not taken")

    def test_an_entry_of_another_shape_is_not_split(self):
        self.for_parts = [item(repos=["app"]), item(key="plane/x"), item(repos="app,web")]
        self.assertEqual(self.lead.splitting.waiting(), [])

    def test_answers_are_read_strictly(self):
        def parse(text, repos=("app", "web")):
            return splitting.parse_parts(text, list(repos), T.lead.strict_object, T.lead.text_ok)
        self.assertEqual([p["repo"] for p in parse(answer())], ["app", "web"])
        one = json.loads(answer())["parts"]
        bad = [answer(one[0]), answer(one[0], dict(one[1], repo="api")), answer(one[0], one[0]), answer(one[0], dict(one[1], extra=1)),
               answer(one[0], dict(one[1], done_when="short")), answer(one[0], dict(one[1], title="")), "not json",
               json.dumps({"parts": one, "more": 1})]
        for text in bad:
            self.assertIsNone(parse(text), text)
        self.assertIsNone(parse(answer(), repos=("app", "web", "api")), "every repository, each once")


if __name__ == "__main__":
    unittest.main()
