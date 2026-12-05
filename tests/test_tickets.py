"""Tickets a scheduled job asks for: taken out of the digest, checked,
deduplicated, capped."""

import json
import unittest

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import tickets


def block(items):
    return "```json\n" + json.dumps(items) + "\n```"


def ticket(repo="app", title="Fix the flaky upload test", body="The upload test fails one run in five. Done when it passes 20 times in a row."):
    return {"repo": repo, "title": title, "body": body}


class SplitAnswer(unittest.TestCase):
    def test_no_block_means_no_tickets(self):
        digest, raw, notes = tickets.split_answer("# Digest\n\nNothing to file.")
        self.assertEqual((digest, raw, notes), ("# Digest\n\nNothing to file.", [], []))

    def test_the_block_is_taken_out_of_the_digest(self):
        digest, raw, _ = tickets.split_answer("# Digest\n\nTwo things.\n\n" + block([ticket()]) + "\n")
        self.assertEqual(digest, "# Digest\n\nTwo things.")
        self.assertEqual(raw, [ticket()])

    def test_other_code_fences_stay_in_the_digest(self):
        answer = "# Digest\n\n```json\n{\"not\": \"tickets\"}\n```\n\n```\nlog line\n```\n\n" + block([ticket()])
        digest, raw, _ = tickets.split_answer(answer)
        self.assertIn('{"not": "tickets"}', digest)
        self.assertIn("log line", digest)
        self.assertEqual(len(raw), 1)

    def test_the_last_ticket_block_wins(self):
        answer = block([ticket(title="An earlier draft block")]) + "\n\ntext\n\n" + block([ticket(title="The final ticket block")])
        _, raw, _ = tickets.split_answer(answer)
        self.assertEqual(raw[0]["title"], "The final ticket block")

    def test_broken_json_is_left_alone(self):
        digest, raw, _ = tickets.split_answer("# D\n\n```json\n[{\"repo\": \n```")
        self.assertEqual(raw, [])
        self.assertIn("```json", digest)

    def test_an_empty_answer(self):
        self.assertEqual(tickets.split_answer(""), ("", [], []))
        self.assertEqual(tickets.split_answer(None), ("", [], []))


class NormaliseTitle(unittest.TestCase):
    def test_case_punctuation_spacing_and_accents_do_not_matter(self):
        same = ["CI: tests fail on main", "ci tests fail on main", "  CI — Tests   FAIL on `main`!! ", "CI: tests fail on máin"]
        self.assertEqual(len({tickets.normalise_title(t) for t in same}), 1)

    def test_different_words_are_different(self):
        self.assertNotEqual(tickets.normalise_title("CI: tests fail on main"), tickets.normalise_title("CI: lint fails on main"))


class Select(unittest.TestCase):
    ALLOWED = {"app", "site"}

    def select(self, raw, open_titles=None, may_file=3):
        return tickets.select(raw, self.ALLOWED, open_titles or {}, may_file)

    def test_files_valid_tickets(self):
        chosen, notes = self.select([ticket(), ticket(repo="site", title="Update the pricing page footer")])
        self.assertEqual([t["repo"] for t in chosen], ["app", "site"])
        self.assertEqual(notes, [])

    def test_skips_a_ticket_an_open_issue_already_covers(self):
        open_titles = {"app": {tickets.normalise_title("fix the FLAKY upload test!")}}
        chosen, notes = self.select([ticket()], open_titles)
        self.assertEqual(chosen, [])
        self.assertIn("already has this title", notes[0])

    def test_the_same_title_in_another_repository_is_not_a_duplicate(self):
        open_titles = {"site": {tickets.normalise_title("Fix the flaky upload test")}}
        chosen, _ = self.select([ticket()], open_titles)
        self.assertEqual(len(chosen), 1)

    def test_skips_a_ticket_listed_twice(self):
        chosen, notes = self.select([ticket(), ticket(title="FIX the flaky upload test.")])
        self.assertEqual(len(chosen), 1)
        self.assertIn("listed twice", notes[0])

    def test_never_files_more_than_may_file(self):
        raw = [ticket(title=f"Ticket number {n} about something") for n in range(6)]
        chosen, notes = self.select(raw, may_file=2)
        self.assertEqual(len(chosen), 2)
        self.assertEqual(len([n for n in notes if "limit of 2" in n]), 4)

    def test_duplicates_do_not_use_up_the_limit(self):
        open_titles = {"app": {tickets.normalise_title("Ticket number 0 about something")}}
        raw = [ticket(title=f"Ticket number {n} about something") for n in range(3)]
        chosen, _ = self.select(raw, open_titles, may_file=2)
        self.assertEqual([t["title"] for t in chosen], ["Ticket number 1 about something", "Ticket number 2 about something"])

    def test_drops_tickets_for_repositories_out_of_scope(self):
        chosen, notes = self.select([ticket(repo="paused"), ticket(repo="acme/app"), ticket(repo="../x")])
        self.assertEqual(chosen, [])
        self.assertEqual(len(notes), 3)

    def test_drops_malformed_tickets(self):
        raw = [
            "not an object",
            {"repo": "app", "title": "No body here at all"},
            {"repo": "app", "title": 5, "body": "x"},
            dict(ticket(), labels=["agent-ready"]),
            ticket(title="short"),
            ticket(title="x" * 121),
            ticket(body="   "),
            ticket(body="x" * 8001),
            ticket(title="!!! ??? ... ---"),
        ]
        chosen, notes = self.select(raw, may_file=10)
        self.assertEqual(chosen, [])
        self.assertEqual(len(notes), len(raw))

    def test_titles_are_made_one_line(self):
        chosen, _ = self.select([ticket(title="Fix the\nflaky   upload test")])
        self.assertEqual(chosen[0]["title"], "Fix the flaky upload test")


if __name__ == "__main__":
    unittest.main()
