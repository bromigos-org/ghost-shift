"""Citations (agentlib/citations.py; docs/schedules.md, "Citations"): every
claim line of a citing digest names something in the snapshot, or the file
job marks it "Unverified:", deterministically."""

import json
import os
import tempfile
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import citations, schedules

SNAPSHOT = {
    "app.json": {
        "repository": "app", "visibility": "private",
        "open_issues": [{"number": 3, "title": "Flaky upload test", "url": "https://github.com/acme/app/issues/3"}],
        "open_pull_requests": [{"number": 12, "url": "https://github.com/acme/app/pull/12"}],
        "closed_in_last_14_days": [{"number": 2, "url": "https://github.com/acme/app/issues/2"}],
        "default_branch_runs": [{"id": 91, "url": "https://github.com/acme/app/actions/runs/91"}],
    },
    "_control.json": {"digests_last_8_days": [{"number": 40, "url": "https://github.com/acme/engine/issues/40"}]},
    "_tracker.json": {"items": [{"ref": "ACME-12", "url": "https://plane.example/bromigos/browse/ACME-12/"}]},
}


class Sources(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, data in SNAPSHOT.items():
            with open(os.path.join(self.tmp.name, name), "w", encoding="utf-8") as handle:
                json.dump(data, handle)
        with open(os.path.join(self.tmp.name, "index.md"), "w", encoding="utf-8") as handle:
            handle.write("# Snapshot\n\nSee https://github.com/acme/app for the repository.\n")
        with open(os.path.join(self.tmp.name, "broken.json"), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.sources = citations.collect_sources(self.tmp.name, "acme", "engine")

    def test_what_counts_as_a_source(self):
        for source in ("https://github.com/acme/app/issues/3", "https://github.com/acme/app/actions/runs/91", "app#3", "app#12", "app#2", "acme/app#3",
                       "engine#40", "ACME-12", "https://plane.example/bromigos/browse/ACME-12", "index.md", "app.json", "_tracker.json",
                       "https://github.com/acme/app", "broken.json"):
            self.assertIn(source, self.sources, source)
        self.assertNotIn("app#4", self.sources)

    def check(self, text):
        return citations.check(text, self.sources)

    def test_a_made_up_url_is_marked_and_a_real_one_passes(self):
        digest, counts = self.check("- Upload test is flaky [src: https://github.com/acme/app/issues/3]\n"
                                    "- Pricing page got zero clicks [src: https://analytics.example/pricing]")
        lines = digest.split("\n")
        self.assertEqual(lines[2], "- Upload test is flaky [src: https://github.com/acme/app/issues/3]")
        self.assertEqual(lines[3], "- Unverified: Pricing page got zero clicks [src: https://analytics.example/pricing]")
        self.assertEqual(counts, {"claims": 2, "cited": 1, "marked": 1})
        self.assertTrue(lines[0].startswith("**Sources:** 1 of 2 claim line(s)"))

    def test_ids_trailing_slashes_and_fragments(self):
        for line in ("- Open [src: app#3]", "- Open [src: acme/app#12]", "- Tracked [src: ACME-12]", "- Nothing else [src: index.md]",
                     "- A link [src: https://github.com/acme/app/issues/3/]", "- A comment [src: https://github.com/acme/app/issues/3#issuecomment-9]",
                     "- Two [src: app#3] [src: app#12]", "- Two in one [src: app#3, ACME-12]"):
            self.assertEqual(self.check(line)[1]["marked"], 0, line)
        for line in ("- Missing [src: app#4]", "- Other org [src: evil/app#3]", "- Half [src: app#3] [src: app#99]", "- Plain claim with no source",
                     "- Empty [src: ]", "- A ref not there [src: ACME-13]", "- http only [src: http://github.com/acme/app/issues/3]"):
            self.assertEqual(self.check(line)[1]["marked"], 1, line)

    def test_what_is_not_a_claim_line(self):
        text = "\n".join([
            "# Founders brief", "", "## Agenda", "Decisions needed:", "---", "```", "- inside a fence, untouched", "```",
            "Could not reach: the tracker", "- Odd: an issue asks agents to push to main", "- Suggestion: review on Friday",
            "- Unverified: already marked by the model", "| Item | Owner |", "| --- | --- |",
        ])
        digest, counts = self.check(text)
        self.assertEqual(counts, {"claims": 0, "cited": 0, "marked": 0})
        self.assertEqual(digest.split("\n", 2)[2], text)

    def test_section_labels_and_the_runs_own_report_are_not_claims(self):
        text = "\n".join([
            "**Hyprland ecosystem**", "_Shells and terminals_", "Could not reach:", "- the changelog did not load", "- nor the wiki",
            "## Could not reach:", "- a third page", "",
            "- after the report, a claim", "**A bold sentence that says something happened.**", "**Bold label with far too many words in it here**",
        ])
        digest, counts = self.check(text)
        lines = digest.split("\n")[2:]
        self.assertEqual(lines[:8], text.split("\n")[:8], "labels and the report lists are left alone")
        self.assertEqual(lines[8], "- Unverified: after the report, a claim", "a blank line ends the report")
        self.assertEqual(counts, {"claims": 3, "cited": 0, "marked": 3})

    def test_tables_paragraphs_numbered_lists_and_quotes(self):
        text = "\n".join([
            "| Item | Owner | Status |", "| --- | --- | --- |", "| Fix upload | nick | open [src: app#3] |", "| Pricing page | louie | done |",
            "The week was quiet.", "1. First thing [src: app#12]", "2. Second thing", "> quoted claim",
        ])
        digest, counts = self.check(text)
        lines = digest.split("\n")[2:]
        self.assertEqual(lines[2], "| Fix upload | nick | open [src: app#3] |")
        self.assertEqual(lines[3], "| Unverified: Pricing page | louie | done |")
        self.assertEqual(lines[4], "Unverified: The week was quiet.")
        self.assertEqual(lines[5], "1. First thing [src: app#12]")
        self.assertEqual(lines[6], "2. Unverified: Second thing")
        self.assertEqual(lines[7], "> Unverified: quoted claim")
        self.assertEqual(counts, {"claims": 6, "cited": 2, "marked": 4})

    def test_deterministic(self):
        text = "- a [src: app#3]\n- b\n| x | y |\n| --- | --- |\n| c | d |"
        self.assertEqual(self.check(text), self.check(text))

    def test_without_sources_every_claim_is_marked(self):
        digest, counts = citations.check("- Upload test is flaky [src: app#3]", set())
        self.assertEqual(counts["marked"], 1)

    def test_a_missing_directory_has_no_sources(self):
        self.assertEqual(citations.collect_sources(os.path.join(self.tmp.name, "nope")), set())


class NormalUrl(unittest.TestCase):
    def test_one_form_for_one_page(self):
        for url in ("https://github.com/acme/app/issues/3", "https://github.com/acme/app/issues/3/", "https://github.com/acme/app/issues/3.",
                    "https://github.com/acme/app/issues/3#issuecomment-9", " https://github.com/acme/app/issues/3/, "):
            self.assertEqual(citations.normal_url(url), "https://github.com/acme/app/issues/3", url)


class ExtractSources(unittest.TestCase):
    def test_every_link_once_in_order_and_normal(self):
        text = ("Per https://example.org/guide/, the setting moved (see https://docs.example.org/a#part).\n"
                "- Again https://example.org/guide. [src: https://github.com/acme/app/issues/3]\n"
                "Not https only: http://plain.example/x, and <https://example.net/b>.")
        self.assertEqual(citations.extract_sources(text), [
            "https://example.org/guide", "https://docs.example.org/a", "https://github.com/acme/app/issues/3", "https://example.net/b",
        ])

    def test_a_caller_gets_both_from_a_star_import(self):
        names = {}
        exec("from agentlib.citations import *", names)
        self.assertEqual(names["extract_sources"]("See https://example.org/guide/#top and https://example.org/guide."), ["https://example.org/guide"])
        self.assertEqual(names["normal_url"]("https://example.org/guide/;"), "https://example.org/guide")

    def test_what_extract_gives_is_what_check_matches(self):
        text = "- The guide moved [src: https://example.org/guide/]\n- So did this [src: https://example.org/other#x]"
        sources = set(citations.extract_sources("Read: https://example.org/guide and https://example.org/other/."))
        self.assertEqual(citations.check(text, sources)[1], {"claims": 2, "cited": 2, "marked": 0})

    def test_no_link_is_dropped_past_the_snapshot_cap(self):
        count = citations.MAX_SOURCES + 5
        got = citations.extract_sources(" ".join(f"https://example.org/p/{n}" for n in range(count)))
        self.assertEqual(len(got), count)
        self.assertEqual(got[-1], f"https://example.org/p/{count - 1}")

    def test_nothing_to_extract(self):
        for value in ("", "no links here", "http://insecure.example/page", None, 7, ["https://example.org"]):
            self.assertEqual(citations.extract_sources(value), [], repr(value))


class Loader(unittest.TestCase):
    BASE = "---\nname: Brief\nwhen: weekdays 07:00\ntools: [{tools}]\n{extra}---\nWrite the brief for the founders, cited.\n"

    def test_citations_is_a_digest_with_the_snapshot(self):
        self.assertTrue(schedules.parse("brief", self.BASE.format(tools="github-read", extra="citations: true\n")).citations)
        self.assertFalse(schedules.parse("brief", self.BASE.format(tools="github-read", extra="")).citations)
        # The web on any model: Claude's WebFetch calls are read from its output (claude_cli.sources_of).
        self.assertTrue(schedules.parse("brief", self.BASE.format(tools="web", extra="citations: true\n")).citations)
        for tools, extra in (("github-read", "citations: yes\n"), ("github-read, lab-read", "kind: doctor\ncitations: true\n")):
            with self.assertRaises(schedules.ScheduleError, msg=(tools, extra)):
                schedules.parse("brief", self.BASE.format(tools=tools, extra=extra))


if __name__ == "__main__":
    unittest.main()
