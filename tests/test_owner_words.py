"""The owner's lane by a stated reason, never by a word (docs/lead.md, "The
owner's lane"; decided 1 Dec 2026).

On 1 Dec 2026 the owner's Needs you held ACME-348, an ordinary feature, "the
owner's to decide (it is about legal terms)": its description lists what its
screen's "Only you" section will show (money, a sign-in, legal, ...). Ten more
items waited on the coordinator for the same kind of match: eight colour
themes whose palette is "the Catppuccin family" (read as a person's family),
and features that name a "pages contract", a reply "through the person's own
sign-in" or "references to secrets". The texts below are theirs."""

import unittest

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

from agentlib import groom, ownerlane, triage

import test_triage as tt

ITEM_348 = (
    "<h3>What this is</h3><p>The desktop's Command Center becomes Home: each faction's lines with what moved since last night, \"Only you\" "
    "(reserved items only: money, a sign-in, legal, sending in the company's name, each with exact steps), what the lead decided overnight with "
    "Undo, today's calls and the last call's outcome, pages that changed, and everyone online.</p><h3>Why it matters</h3><p>The owner starts the "
    "day wanting to know what moved, what only he can do, and what is on today, across every company, without opening each one.</p>"
    "<h3>If you accept</h3><p>A ghost builds this slice in brodec and opens a pull request with dark and light renders.</p><h3>If you decline</h3>"
    "<p>This part of the company faction stays unbuilt.</p><h3>Size and risk</h3><p>3 builder-days. Low risk: brodec code only.</p>"
    "<h3>Details for whoever does the work</h3><p>Repository: brodec. Kind: feature.</p><p><b>Done when:</b> Home shows the sandbox company's "
    "night; nothing outside reserved reasons is under Only you</p>")
ITEM_349 = ("<h3>What this is</h3><p>A Pages view per line of work.</p><h3>Why it matters</h3><p>The page engine exists; the desktop does not "
             "show pages yet.</p><h3>Details for whoever does the work</h3><p>Repository: brodec. Kind: feature.</p>"
             "<p>Done when: Draws every widget kind in the pages contract with the renderer's rules.</p>")
ITEM_352 = ("<h3>What this is</h3><p>A first-party bridge posts each rendered event into the line's channel as its ghost. Card buttons in the "
             "channel answer through the person's own sign-in.</p><h3>Why it matters</h3><p>The ghosts' messages must be real faction messages."
             "</p><h3>Details for whoever does the work</h3><p>Repository: brodec. Kind: feature.</p><p>Done when: the bridge's kill switch stops "
             "every ghost's posting.</p>")
ITEM_70 = ("<h3>What this is</h3><p>A member's Stop or Pause becomes a request the owner approves.</p><h3>If you accept</h3><p>A member's stop "
            "becomes a request the owner can approve, a personal access token is refused, each order record carries a signature.</p>"
            "<p>Repository: agents. Kind: feature.</p><p>Done when: a member's Stop is a request card.</p>")
REAL_STEP = ("<h3>What this is</h3><p>Approve the ghosts' app's new permission.</p><h3>Why it matters</h3><p>Stop needs it.</p>"
             "<p>Who can start it: only you: an organisation owner approves an app's permissions on GitHub.</p>"
             "<p>1. Open the organisation's installed apps. 2. Approve the request.</p><p>Done when: the permission shows as granted.</p>")
BUY_WORDS = ("<h3>What this is</h3><p>Show the price of each plan on the pricing page and a link to billing.</p>"
             "<p>Repository: site. Kind: feature.</p><p>Done when: the pricing page shows each plan's price.</p>")


def policy(lane: bool = True):
    return tt.policy(lead=True, extra="owner_lane:\n  enabled: true\n  logins: [GitHub account, organisation owner]\n" if lane else "")


def fields(html: str, title: str = "A feature") -> dict:
    return groom.parse_text(title, html)


class WordsAreNotAReason(unittest.TestCase):
    def test_tonights_features_are_not_the_owners(self):
        for name, html, title in (("ACME-348", ITEM_348, "One home screen for every company's night"),
                                  ("ACME-349", ITEM_349, "Show live pages in each line of work"),
                                  ("ACME-352", ITEM_352, "Make the ghosts real, encrypted members of the company faction"),
                                  ("ACME-70", ITEM_70, "Record your Stop and Pause orders as signed orders"),
                                  ("a pricing page", BUY_WORDS, "Show each plan's price")):
            self.assertFalse(groom.owner_words(fields(html, title), policy()), name)
            self.assertTrue(groom.owner_words(fields(html, title), policy(lane=False)), f"{name}: without owner_lane, words still count")

    def test_a_stated_reason_is(self):
        self.assertTrue(groom.owner_words(fields(REAL_STEP, "Approve the app's permission"), policy()))
        self.assertTrue(groom.owner_words(fields("<p>Who can start it: only you can sign the contract.</p>", "Sign the contract"), policy()))

    def test_a_quoted_label_is_not_a_why_line(self):
        lines = ownerlane.why_lines(groom._plain(ITEM_348))
        self.assertFalse(any("reserved items only" in line for line in lines), lines)
        self.assertEqual(ownerlane.reserved_reason(lines), "", "its unquoted \"under Only you\" names no reason")
        self.assertEqual(ownerlane.why_lines("The tab is called “Only you” and lists money and legal items."), [])
        self.assertEqual(ownerlane.why_lines("Only you can approve it: it charges $40 a month."), ["Only you can approve it: it charges $40 a month."])

    def test_the_reasons_list_has_no_owner_for_bromi_348(self):
        found = groom.reasons(fields(ITEM_348, "One home screen for every company's night"), {"written_by": [{"role": 20}]}, "brodec",
                              {"name": "brodec", "private": True}, policy(), set(), 20000)
        self.assertNotIn("owner", found)


class TheOwnersLaneSendsItemsToTheQueue(unittest.TestCase):
    def test_an_item_with_no_reason_leaves_for_the_queue(self):
        card = {"card": "ACME-348", "title": "One home screen", "text": "\n".join(ownerlane.why_lines(groom._plain(ITEM_348))),
                "labels": ["needs-owner"], "lane_now": "needs_you", "source": "plane", "intake": False, "kind": ""}
        decided = ownerlane.decide(card, ("GitHub account",))
        self.assertEqual(decided["lane"], "queue")
        self.assertIn("ghosts' queue", ownerlane.lane_words(decided))

    def test_a_proposal_still_goes_to_the_lead_and_a_stopped_ticket_to_the_coordinator(self):
        self.assertEqual(ownerlane.decide({"title": "x", "text": "", "lane_now": "proposed", "intake": True, "labels": []})["lane"], "lead")
        self.assertEqual(ownerlane.decide({"title": "x", "text": "", "lane_now": "needs_you", "source": "github", "labels": []})["lane"],
                         "coordinator")


class Triage(unittest.TestCase):
    def test_a_proposal_naming_money_without_a_reason_goes_to_the_lead(self):
        item = tt.ticket(kind="feature", title="Show each plan's price", what="The pricing page shows each plan's price and a billing link.")
        self.assertEqual(triage.proposal_lane(policy(), item, "kind-not-allowed", False)[0], triage.LEAD)

    def test_one_that_says_only_he_can_stays_his(self):
        item = tt.ticket(kind="feature", title="Sign the reseller contract", what="Only you can sign the reseller contract.")
        self.assertEqual(triage.proposal_lane(policy(), item, "kind-not-allowed", False)[0], triage.OWNER)

    def test_a_reserved_kind_stays_his(self):
        self.assertEqual(triage.stuck_lane(policy(), "message-out", "Send the newsletter", "app")[0], triage.OWNER)


class APersonsDetails(unittest.TestCase):
    def test_a_palette_or_a_model_family_is_not_a_person(self):
        for text in ("A bromigOS colour theme in the Catppuccin family.", "Catppuccin is one of the palette families the scene uses most.",
                     "A vision model from a different family scores them against the brief."):
            self.assertEqual(groom.private_subject({"what": text}), "", text)

    def test_a_persons_family_and_home_town_still_are(self):
        for text in ("Photos of the owner's family on the lock screen.", "Keep the owner's home town out of the docs.",
                     "Show their family members' birthdays."):
            self.assertEqual(groom.private_subject({"what": text}), "a person's details", text)


if __name__ == "__main__":
    unittest.main()
