"""The owner's lines on public pages the page reader let through
(agentlib/letthrough.py), in the day's and the week's summary."""
import dataclasses
import os
import sys
import types
import unittest
from datetime import datetime, timezone

import fake_github as fx

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
from agentlib import letthrough, week  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

NOW = datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc)
SITE = {"paths": ["app/**", "content/**"], "always": ["app/terms/**"]}
URL = "https://github.com/acme/site/pull/"


def cfg(reader="decides"):
    return dataclasses.replace(fx.cfg(), public_words={"site": SITE}, public_words_reader=reader)


def file(name, *lines):
    return {"filename": name, "status": "modified", "changes": len(lines), "patch": "@@ -1 +1 @@\n" + "\n".join(lines)}


class LetThrough(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.files = {5: [file("content/guides/keys.md", "+Your keys never leave [this](x) computer.", "+It is free."), file("app/page.tsx", "+<p>Hello</p>"),
                          file("app/gift.ts", "-  return 'free for a month'")],
                      6: [file("content/blog/news.md", "+What changed this week.")], 7: [file("content/blog/free.md", "+It is free.")], 8: [file("app/x.tsx", "+<p>Always free</p>")]}

    def pull_files(self, org, repo, number):
        self.asked.append(number)
        if self.files.get(number) is None:
            raise GitHubError(502, "GET", "files", "bad gateway")
        return self.files[number]

    def found(self, reader="decides", lines=({"repo": "site", "pr": 7, "by": "person"}, {"repo": "site", "pr": 5, "by": "tick"})):
        merged = [{"number": n, "title": f"Change [{n}]", "url": URL + str(n), "merged_at": "2026-12-26T20:00:00Z"} for n in (5, 6, 7, 8, 9)]
        self.week = week.compute({"site": {"closed_in_last_14_days": merged}, "app": {"closed_in_last_14_days": merged}}, NOW, 1, "bot",
                                 ghost_prs={("site", n) for n in (5, 6, 7, 9)} | {("app", 5)})
        return letthrough.found(cfg(reader), types.SimpleNamespace(pull_files=self.pull_files), self.week, lambda: lines)

    def test_a_page_the_word_rule_would_have_held_is_said_with_its_line(self):
        found = self.found()
        self.assertEqual([(c["number"], c["pages"] and [p["page"] for p in c["pages"]]) for c in found],
                         [(5, ["content/guides/keys.md", "app/gift.ts"]), (9, None)])
        # Not 6 (no such word), 7 (a person merged it), 8 (no ghost's), nor another repository's.
        self.assertEqual(self.asked, [5, 6, 9])
        text = week.render(dict(self.week, let_through=found))
        self.assertIn("### Public pages that went live without a person reading them\n"
                      "- `content/guides/keys.md`, a promise (\"never\"): now: \"Your keys never leave [this] (x) computer.\". In [Change (5)](" + URL + "5).\n", text)
        self.assertIn("- `app/gift.ts`, a price (\"a month\"): was: \"return 'free for a month'\". In [Change (5)](" + URL + "5).", text)
        self.assertIn(f"- [Change (9)]({URL}9): which pages it changed could not be read", text)
        self.assertIn("To take one back: open its change, press Revert, and merge the pull request that makes.", text)
        self.assertLess(text.index("went live"), text.index("### app"))

    def test_of_a_long_line_the_part_with_the_word_is_shown(self):
        text = letthrough.render([{"title": "T", "url": URL + "1", "pages": [{"page": "a.md", "what": "a promise", "word": "never", "line": "+" + "word " * 90 + "it never leaves " + "tail " * 90}]}])[1]
        self.assertIn('now: "... word', text)
        self.assertIn("it never leaves", text)
        self.assertLess(len(text), 330)

    def test_while_the_reader_decides_nothing_nothing_is_read_or_said(self):
        self.assertEqual(self.found("beside"), [])
        self.assertEqual(self.asked, [])
        self.assertNotIn("went live", week.render(self.week))


if __name__ == "__main__":
    unittest.main()
