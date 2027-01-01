"""Public wording a person reads before it goes live (docs/security.md, "A
promise, a price or a legal page"; agentlib/publicwords.py).

The lines are the ones three pages merged with on 2026-12-17."""

import unittest

import fake_github as fx

import session_tick
from agentlib import config, publicwords

SITE = {"paths": ("app/**",), "always": ("app/terms/**", "app/plans/**")}


def changed(path, *lines, **more):
    return {"filename": path, "status": "modified", "changes": len(lines), "patch": "@@ -1 +1 @@\n" + "\n".join(lines), **more}


class Waits(unittest.TestCase):
    def waits(self, *files):
        return publicwords.waits(SITE, list(files))

    def test_the_three_that_went_out_unread(self):
        for line in ("+      <p>Lenders will be paid only in credits from customers&apos; paid jobs.</p>",
                     '+  { label: "Features", text: "No local feature moves behind payment, and it stays free." },',
                     '+export const NOTICE = "Hosted labs are sold in the United States only for now.";', '+  text: "No licence is tied to your hardware."'):
            self.assertIn("a person merges it", self.waits(changed("app/os/page.tsx", line)), line)

    def test_a_promise_taken_away_counts_too(self):
        self.assertIn("a promise", self.waits(changed("app/os/page.tsx", "-<p>It never stops working.</p>")))

    def test_what_a_visitor_does_not_read_goes_through(self):
        for line in ("+// never call this twice", "+import { free } from './x'", '+<div className="never-free price">', "+  return new Promise((resolve) => resolve(1));",
                     "+async function ping(): Promise<number> {", "+  const total = a + b;", " unchanged: it is free forever"):
            self.assertEqual(self.waits(changed("app/labs/ping.ts", line)), "", line)
        self.assertEqual(self.waits(changed("app/os/page.test.tsx", "+expect('free forever')"), changed("docs/x.md", "+It is free forever."),
                                    changed("app/labs/labs.css", "+.price{color:red}"), {"filename": "app/os/a.png", "status": "added", "changes": 0}), "")

    def test_a_legal_or_pricing_page_always_waits(self):
        self.assertIn("legal or pricing page", self.waits(changed("app/terms/page.tsx", "+<p>Hello.</p>")))
        self.assertIn("legal or pricing page", self.waits(changed("app/other.tsx", "+x", previous_filename="app/plans/page.tsx")))

    def test_what_cannot_be_read_waits(self):
        self.assertIn("could not be read", publicwords.waits(SITE, None))
        self.assertIn("does not show", self.waits({"filename": "app/os/page.tsx", "status": "modified", "changes": 900}))
        self.assertEqual(publicwords.waits(None, None), "", "a repository with no public pages")


class Ticket(unittest.TestCase):
    def test_a_price_a_promise_or_legal_wording_in_the_title_or_the_text(self):
        for title, text in (("Say in the docs what stays free in bromigOS", ""), ("Draft the refund policy", ""), ("Set the Go plan to $20", ""),
                            ("Update the plans page", "The Go plan's price changes."), ("Tell lenders", "We promise them credits."), ("New text", "Rewrite the terms of service.")):
            self.assertTrue(publicwords.ticket(title, text), title)

    def test_every_other_ticket_may_start_a_websites_too(self):
        for title, text in (("Add VECTOR product page", "Sections for desktop, phone and watch. Visiting /vector answers 200."),
                            ("Write the guide: Let VECTOR act as you", "One new Markdown file."), ("Show fit badges on model packs", "Runs well, runs slowly."),
                            ("The store answers one member, never two", "It waited a day; the run refunds the start.")):
            self.assertEqual(publicwords.ticket(title, text), "", title)
        self.assertIn('a price ("$53,088")', publicwords.ticket("A removal desk", "penalties up to $53,088, per violation"), "the whole amount, not its first digit")


class OlderStore(unittest.TestCase):
    def test_a_store_older_than_the_class_still_hears_of_the_card(self):
        """The tick is live at the merge, the store once its image is pinned: until then it refuses the class."""
        event = {"type": "state.changed", "source": {"adapter": "feed", "key": "state/s/old"},
                 "payload": {"repo": "app", "issue": 7, "lane": "waiting", "held": {"class": "public-words", "who": "builder"}}}
        older = session_tick.older_store_copy(event, "payload.held.class_not_known")
        self.assertEqual(older["payload"], {"repo": "app", "issue": 7, "lane": "waiting"})
        self.assertNotEqual(older["source"]["key"], event["source"]["key"], "a record of its own")
        self.assertIsNone(session_tick.older_store_copy(event, "anchor_not_valid"))


class Settings(unittest.TestCase):
    def test_strict_and_off_by_default(self):
        self.assertEqual((fx.cfg().public_words, fx.cfg().public_words_start, fx.cfg().public_words_reader), ({}, True, "beside"))
        base = fx.BUSINESS if hasattr(fx, "BUSINESS") else None
        if base is None:
            self.skipTest("no business text in the fixture")
        good = base + "\npublic_words:\n  start: false\n  sites:\n    app:\n      paths: [\"app/**\"]\n"
        self.assertEqual(config.parse(good).public_words["app"]["paths"], ("app/**",))
        self.assertEqual(config.parse(good + "  reader: decides\n").public_words_reader, "decides")
        for bad in ("public_words:\n  start: 3\n", "public_words:\n  reader: true\n", "public_words:\n  sites:\n    app:\n      path: []\n", "public_words:\n  site: {}\n"):
            with self.assertRaises(config.ConfigError):
                config.parse(base + "\n" + bad)


if __name__ == "__main__":
    unittest.main()
