"""VECTOR's page search in a call when more pages match than the store returns
(ticket 3285; docs/pages.md, "Searching what pages say"). The store answers at
most 20 matches (sessions/sessions.py `/v1/ghost/pages` with `contents`:
`pages.search(..., 20)`), so the desk cannot know how many matched beyond them:
it still gives the first three, but never reports the pages left over from the
capped reply as a count of matching pages."""

from __future__ import annotations

import unittest
from unittest import mock

import test_desk_find_pages as base


# 25 matching pages of this company, each with a page id the desk takes (ids use the letters `pg_…` allows).
LETTERS = "abcdefghjkmnpqrstvwxyz0123456789"
MANY = [base.page(LETTERS[i], f"Release note {i}", 1, f"2026-11-{i + 1:02d}T12:00:00Z") for i in range(25)]


class CappedSearch(unittest.TestCase):
    # The same fake store and desk as test_desk_find_pages.py, without running its tests again.
    setUpClass = classmethod(base.FindPages.setUpClass.__func__)
    tearDownClass = classmethod(base.FindPages.tearDownClass.__func__)
    setUp = base.FindPages.setUp
    desk = base.FindPages.desk
    search = base.FindPages.search

    def test_a_full_store_reply_gives_three_and_no_count(self):
        desk, _ = self.desk()
        with mock.patch.object(base, "PAGES", MANY):
            answer, _ = self.search(desk, "release note")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(len(answer["pages"]), 3, "the capped results are still shown")
        self.assertNotIn("more", answer, "25 pages matched and the store returned 20: 17 is not how many more matched")
        self.assertIs(answer["more_than_returned"], True)

    def test_a_full_reply_the_desk_filters_to_three_or_fewer_claims_nothing_more(self):
        # The store lists owners' pages opened to ghosts to a reader that should not see them (`leaky`, as in
        # test_desk_find_pages.py); the desk drops them. The store's answer is full, but only two pages are left.
        pages = [base.page(LETTERS[i], f"Release note {i}", 1, f"2026-11-{i + 1:02d}T12:00:00Z", audience="owners", ghosts="open")
                 for i in range(18)]
        pages += [base.page(LETTERS[18 + i], f"Release note {18 + i}", 1, f"2026-11-{19 + i:02d}T12:00:00Z") for i in range(2)]
        desk, _ = self.desk()
        with mock.patch.object(base, "PAGES", pages), mock.patch.object(base.Store, "leaky", True):
            answer, _ = self.search(desk, "release note")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([p["title"] for p in answer["pages"]], ["Release note 19", "Release note 18"])
        self.assertNotIn("more", answer, "a full store answer gives no count")
        self.assertNotIn("more_than_returned", answer, "every page the desk may give is given: nothing eligible was left out")

    def test_a_reply_under_the_cap_keeps_its_exact_count(self):
        desk, _ = self.desk()
        answer, _ = self.search(desk, "release")
        self.assertEqual(answer["more"], 2)
        self.assertNotIn("more_than_returned", answer)


if __name__ == "__main__":
    unittest.main()
