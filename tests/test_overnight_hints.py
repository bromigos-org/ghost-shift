"""Every widget of the published Overnight page says in its hint when it is empty.

The page guide (prompts/page-guide.md) asks each widget that reads a source to end its hint with a
sentence starting "Empty when" that says when; the ticket asks it of every widget on this page, the
note included. The store keeps a hint to 160 characters (sessions/pages.py `check_widget`), so each
hint must fit whole. The pattern is the page guide's own (scripts/agentlib/pagefile.py EMPTY_WHEN)."""
import json
from pathlib import Path
import re
import unittest

from fake_github import taken_copy  # (also puts scripts/ on the path)
from agentlib import pagefile

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "pages" / "overnight.json"
# The hint's last sentence: "Empty when" and at least one word, to its end.
LAST_SENTENCE = re.compile(r"(?:^|[.!?;]\s+)Empty when\s+[^\W_][^.!?]*[.!?]?$")
STORE_HINT_MOST = 160


class OvernightHints(unittest.TestCase):
    def setUp(self):
        # Whether this checkout ships the business's Overnight page is decided as
        # tests/test_overnight_page.py decides it, never by the page itself: a
        # checkout that ships it and lost the page fails here, it is not skipped.
        ships = ((ROOT / "tests" / "test_this_business.py").is_file() and not taken_copy()
                 or (ROOT / "schedules" / "overnight.md").is_file())
        if not ships:
            self.skipTest("an engine copy: it omits the business's page jobs and their pages")
        self.assertTrue(PAGE.is_file(), f"{PAGE} is missing from a checkout that ships the Overnight page")
        self.widgets = json.loads(PAGE.read_text())["widgets"]

    def test_every_widget_ends_with_empty_when(self):
        self.assertEqual(len(self.widgets), 14)
        for widget in self.widgets:
            with self.subTest(widget=widget["id"]):
                hint = widget.get("hint") or ""
                self.assertRegex(hint, LAST_SENTENCE)
                self.assertLessEqual(len(hint), STORE_HINT_MOST)

    def test_page_guide_finds_no_silent_widget(self):
        page = json.loads(PAGE.read_text())
        self.assertEqual([f for f in pagefile.lint(page) if f["rule"] == "empty-state"], [])


if __name__ == "__main__":
    unittest.main()
