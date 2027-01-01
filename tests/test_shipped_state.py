"""Shipped after Merged: a merged card of the status feed says
`shipped` only once the planner's Shipping says its change is live (its
deploy, package or release confirmed), and every screen drawn from the feed
(the Status issue, `scripts/status.py`) shows it as "Shipped"; one merged and
still on its way says "Merged". The fleet and the Shipping lines are the
same fake tick tests/test_flow.py builds."""

import unittest

import fake_github as fx  # noqa: F401  (sets up the import path)

from agentlib import feed, feedtext, sessions
from test_flow import SHIPPING, with_shipping
from test_status import built, fleet, plan_of


def merged_cards(document):
    return {e["pr"]: e for e in document["recent"] if e.get("outcome") == "merged"}


class Feed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.feed = with_shipping(fleet())

    def test_the_feed_gives_every_listed_state_and_each_is_shown_by_its_word(self):
        # The states this tick's merged cards carry are the listed options, all of them.
        given = {c["state"] for c in merged_cards(self.feed).values()}
        self.assertEqual(given, set(feed.DONE_STATES))
        # And the Done section draws each state with the word the feed names for it
        # (feedtext keeps its own copy of the word: feed imports feedtext).
        for state in feed.DONE_STATES:
            card = {"repo": "app", "issue": 1, "pr": 2, "lane": "done", "outcome": "merged", "phrase": "Merged", "state": state}
            self.assertEqual(done_rows({"recent": [card]})[0]["tag"], feed.DONE_WORDS[state], state)

    def test_a_merge_confirmed_live_is_shipped_and_one_on_its_way_is_merged(self):
        cards = merged_cards(self.feed)
        # app#2 (pr 18): `live` in the plan's Shipping; app#3 (pr 20): waits for its publish.
        self.assertEqual((cards[18]["flow_step"], cards[18]["state"]), ("live", "shipped"))
        self.assertEqual((cards[20]["flow_step"], cards[20]["state"]), ("publish", "merged"))
        self.assertTrue(all(c["state"] in feed.DONE_STATES for c in cards.values()))

    def test_only_merged_cards_carry_a_state(self):
        others = [e for e in self.feed["recent"] if e.get("outcome") != "merged"]
        self.assertTrue(others, "the fake fleet has cards that were not merged")
        self.assertTrue(all("state" not in e for e in others))

    def test_without_shipping_a_merge_is_never_called_shipped(self):
        gh = fleet()
        plan = plan_of(gh)
        plan["status"].pop("shipping", None)
        cards = merged_cards(built(gh, plan))
        self.assertTrue(cards)
        self.assertEqual({c["state"] for c in cards.values()}, {"merged"})

    def test_the_words_and_the_store_state_keep_their_keys(self):
        # The phrase and plain stay "Merged": the store's state of a card the
        # feed carries and of one only the Shipping lines carry stay one key.
        card = merged_cards(self.feed)[18]
        self.assertEqual((card["phrase"], card["plain"]), ("Merged", "Merged."))
        kept = {e.get("pr"): e for e in feed.fit_file(self.feed)["recent"]}
        self.assertEqual(kept[18]["state"], "shipped", "the tick's file keeps it")

    def test_the_state_of_a_step(self):
        self.assertEqual(feed.done_state("live"), "shipped")
        for step in ("pin", "roll", "publish", "check", None):
            self.assertEqual(feed.done_state(step), "merged", step)


def done_rows(document):
    """The Done section's rows, as the Status issue and the terminal draw them."""
    found = feedtext.outline(document)
    return found["sections"][found["section_ids"].index("done")][1]


class Screens(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.feed = with_shipping(fleet())
        # A ticket can have several events under Done: each by its pull request.
        cls.done = {(row["label"], link): row["tag"] for row in done_rows(cls.feed) for link, _url in row["links"] if link.startswith("PR #")}

    def test_the_status_issue_and_the_terminal_say_shipped(self):
        self.assertEqual(self.done[("app#2", "PR #18")], "Shipped")
        self.assertEqual(self.done[("app#3", "PR #20")], "Merged")
        text = feedtext.render_text(self.feed, width=200)
        self.assertIn("Shipped", text)
        self.assertIn("Shipped", feedtext.render_markdown(self.feed))

    def test_a_card_that_says_shipped_without_being_merged_is_not_shown_so(self):
        document = {"recent": [{"repo": "app", "issue": 9, "pr": 4, "lane": "done", "outcome": "rejected", "phrase": "Not merged", "state": "shipped"},
                               {"repo": "app", "issue": 8, "pr": 5, "lane": "done", "outcome": "merged", "phrase": "Trial · Merged", "state": "shipped"}]}
        rows = {row["label"]: row["tag"] for row in done_rows(document)}
        self.assertEqual(rows, {"app#9": "Not merged", "app#8": "Trial · Shipped"})

    def test_a_feed_from_before_the_state_shows_merged(self):
        document = {"recent": [{"repo": "app", "issue": 2, "pr": 18, "lane": "done", "outcome": "merged", "phrase": "Merged", "flow_step": "live"}]}
        self.assertEqual(done_rows(document)[0]["tag"], "Merged")


class Store(unittest.TestCase):
    def test_the_store_state_is_the_same_for_the_feed_card_and_the_shipping_line(self):
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 11})
        card = merged_cards(with_shipping(fleet()))[18]
        listed = {"generated_at": "2026-11-27T20:00:00Z", "recent": [card]}
        from_feed = [e for e in sessions.feed_events(ctx, listed) if e["type"] == "state.changed"]
        cut = sessions.shipping_events(ctx, [dict(e) for e in SHIPPING if e["pr"] == 18], {"generated_at": "2026-11-27T20:10:00Z", "recent": []})
        self.assertEqual([e["payload"]["flow_step"] for e in from_feed], ["live"])
        self.assertEqual(from_feed[0]["source"]["key"], cut[0]["source"]["key"], "a Shipped card is not written to the store twice")


if __name__ == "__main__":
    unittest.main()
