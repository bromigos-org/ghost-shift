"""Decision-record clauses with stable ids and the gate's helped and misled
counts (control#1298, GS-473, ticket 967; agentlib/decisions.py `clauses`,
`tally`, `render_html`, `delta`; scripts/decision_records.py;
docs/decisions/README.md, "Clauses")."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from html.parser import HTMLParser

import fake_github as fx

from agentlib import config, corrections, decisions, markers

ROOT = config.repo_root()
FOLDER = os.path.join(ROOT, "docs", "decisions")
NOW = fx.markers.parse_time(fx.ago(minutes=0))

BODY = """The owner: "stuck is never the end." Each stop climbs one rung:

1. The same writer once more.
2. A writer of another family,
   with a hand-off note.
- VECTOR narrows it.

```
a fenced line

still the same clause
```

Where it lives: `scripts/agentlib/ladder.py`."""
RECORD = f"# 20261202-210000 — Stuck is never the end\n\nStatus: accepted (the coordinator, 2026-12-02)\nApplies to: repos agents; kinds fix\n\n{BODY}\n"


def parsed(text=RECORD, name="20261202-210000-stuck.md"):
    return decisions.parse(name, text)


def review(sha, verdict, reasons, days_ago=1, engine="gate", error=""):
    return markers.ReviewEntry("app", 7, sha, verdict, "low", error=error, reasons=reasons, at=NOW - timedelta(days=days_ago), engine=engine)


class Clauses(unittest.TestCase):
    def test_items_paragraphs_and_fences_each_one_clause_with_a_stable_id(self):
        found = decisions.clauses(parsed())
        self.assertEqual([c["id"] for c in found], [f"20261202-210000.{n}" for n in range(1, 7)])
        self.assertEqual(found[0]["text"], 'The owner: "stuck is never the end." Each stop climbs one rung:')
        self.assertEqual(found[2]["text"], "2. A writer of another family,\n   with a hand-off note.", "a continued item is one clause")
        self.assertEqual(found[3]["text"], "- VECTOR narrows it.")
        self.assertIn("still the same clause", found[4]["text"], "a blank line in a fence does not end the clause")
        self.assertTrue(found[5]["text"].startswith("Where it lives"))

    def test_every_record_here_has_clauses_with_ids_of_its_own(self):
        records = decisions.read_folder(FOLDER)
        ids = [c["id"] for r in records for c in decisions.clauses(r)]
        self.assertTrue(all(decisions.clauses(r) for r in records))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(decisions.CLAUSE_ID_RE.fullmatch(i) for i in ids))

    def test_the_runs_read_each_clause_with_its_number(self):
        text, shown = decisions.sources_block([parsed()], [])
        self.assertEqual(shown, ["20261202-210000"])
        for n, start in ((1, '[c1] The owner: "stuck'), (2, "[c2] 1. The same writer"), (4, "[c4] - VECTOR"), (6, "[c6] Where it lives")):
            self.assertIn(start, text, n)
        self.assertNotIn("[c7]", text)
        self.assertIn("   with a hand-off note.", text, "a clause's other lines as they were")
        self.assertIn("[c1]", decisions.prompt_block([parsed()])[0])
        with open(os.path.join(ROOT, "prompts", "review-decisions.md"), encoding="utf-8") as handle:
            prompt = handle.read()
        self.assertIn("`[<clause id> helped]`", prompt)
        self.assertIn("`[<clause id> misled]`", prompt)


class Counts(unittest.TestCase):
    def test_marks_are_counted_once_a_verdict_and_only_for_clauses_that_are_there(self):
        records = [parsed()]
        entries = [review("a" * 40, "approve", ["Follows the ladder [20261202-210000.2 helped]; again [20261202-210000.2 helped]."]),
                   review("b" * 40, "request_changes", ["The hand-off skipped a rung [20261202-210000.3 MISLED].", "[20261202-210000.2 helped] fine"]),
                   review("c" * 40, "approve", ["[20261202-210000.9 helped] no such clause", "[19990101-000000.1 misled] no such record",
                                                "20261202-210000.4 helped (not a mark: no brackets)"])]
        self.assertEqual(decisions.tally(entries, records), {"20261202-210000.2": {"helped": 2, "misled": 0},
                                                            "20261202-210000.3": {"helped": 0, "misled": 1}})
        self.assertIn("20261202-210000.9", decisions.tally(entries), "without the records every mark is counted")

    def test_the_corrections_job_gets_the_weeks_counts_the_most_misled_first(self):
        records = [parsed()]
        entries = [review("a" * 40, "approve", ["[20261202-210000.2 helped]"]),
                   review("b" * 40, "request_changes", ["[20261202-210000.3 misled] the note was missing"]),
                   review("c" * 40, "request_changes", ["[20261202-210000.3 misled] again"], days_ago=12),
                   review("d" * 40, "request_changes", ["[20261202-210000.4 misled]"], error="checks")]
        found = corrections.collect(entries, {}, "bot", NOW, records=records)
        self.assertEqual([(c["id"], c["helped"], c["misled"]) for c in found["clauses"]],
                         [("20261202-210000.3", 0, 1), ("20261202-210000.2", 1, 0)], "the window, and no system error's verdict")
        self.assertTrue(found["clauses"][0]["text"].startswith("2. A writer"))
        self.assertNotIn("clauses", corrections.collect(entries, {}, "bot", NOW), "only when the records are given")


class Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.clauses = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "li" and attrs.get("class") == "clause":
            self.clauses[attrs["id"]] = (attrs["data-helped"], attrs["data-misled"])


class Page(unittest.TestCase):
    def test_each_clause_has_its_id_and_shows_its_counters(self):
        page = decisions.render_html([parsed()], {"20261202-210000.3": {"helped": 2, "misled": 5}}, window="from 2026-12-03 to 2026-12-10")
        found = Ids()
        found.feed(page)
        self.assertEqual(list(found.clauses), [f"20261202-210000.{n}" for n in range(1, 7)])
        self.assertEqual(found.clauses["20261202-210000.3"], ("2", "5"))
        self.assertEqual(found.clauses["20261202-210000.1"], ("0", "0"))
        self.assertIn("helped 2</span>", page)
        self.assertIn("misled 5</span>", page)
        self.assertEqual(page.count("helped 0</span>"), 5)
        self.assertIn("&quot;stuck is never the end.&quot;", page, "the words are escaped")
        self.assertNotIn("<script", page)

    def test_a_superseded_record_is_not_on_the_page(self):
        old = parsed(RECORD.replace("Status: accepted", "Status: superseded by 20261210-000000"))
        self.assertNotIn("20261202-210000.1", decisions.render_html([old]))


class Delta(unittest.TestCase):
    def test_one_clause_changes_and_every_other_line_stays(self):
        old = parsed()
        text = decisions.delta(old, "20261202-210000.4", "- VECTOR narrows, splits or re-scopes it, once.", "20261210-150000", "the coordinator", "2026-12-10")
        new = decisions.parse("20261210-150000-stuck-is-never-the-end.md", text)
        self.assertIsNotNone(new, text)
        self.assertEqual(new["applies"], old["applies"], "the routing is kept")
        self.assertEqual([r["id"] for r in decisions.in_force([old, new])], ["20261210-150000"])
        before, after = decisions.clauses(old), decisions.clauses(new)
        self.assertEqual(len(before), len(after), "the numbers do not move: the Supersedes line is no clause")
        for b, a in zip(before, after):
            self.assertEqual(a["text"], "- VECTOR narrows, splits or re-scopes it, once." if b["n"] == 4 else b["text"], b["n"])
        self.assertEqual(decisions.lint([old, new]), [])

    def test_what_it_refuses(self):
        old = parsed()
        for args in (("20261202-210000.9", "x", "20261210-150000"), ("20261201-000000.1", "x", "20261210-150000"),
                     ("20261202-210000.1", " ", "20261210-150000"), ("20261202-210000.1", "x", "20261201-000000"), ("20261202-210000.1", "x", "soon")):
            with self.subTest(args), self.assertRaises(ValueError):
                decisions.delta(old, args[0], args[1], args[2], "the coordinator", "2026-12-10")
        with self.assertRaises(ValueError):
            decisions.delta(old, "20261202-210000.1", "x", "20261210-150000", "", "2026-12-10")


class Command(unittest.TestCase):
    def run_it(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "decision_records.py"), *args], capture_output=True, text=True, timeout=60)

    def test_delta_writes_the_new_record_and_supersedes_the_old_by_its_status_line(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "20261202-210000-stuck.md"), "w", encoding="utf-8") as handle:
                handle.write(RECORD)
            words = os.path.join(folder, "words.txt")
            with open(words, "w", encoding="utf-8") as handle:
                handle.write("1. The same writer once more, with the findings.\n")
            done = self.run_it("--folder", folder, "delta", "20261202-210000.2", "--text-file", words, "--id", "20261210-150000",
                               "--who", "the coordinator", "--date", "2026-12-10")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(done.stdout.strip().endswith("20261210-150000-stuck-is-never-the-end.md"))
            records = decisions.read_folder(folder)
            self.assertEqual([r["id"] for r in decisions.in_force(records)], ["20261210-150000"])
            with open(os.path.join(folder, "20261202-210000-stuck.md"), encoding="utf-8") as handle:
                old = handle.read()
            self.assertEqual(old, RECORD.replace("Status: accepted (the coordinator, 2026-12-02)", "Status: superseded by 20261210-150000 (the coordinator, 2026-12-10)"),
                             "only the old record's status line changes")
            self.assertEqual(decisions.lint(records), [])
            again = self.run_it("--folder", folder, "delta", "20261202-210000.2", "--text-file", words, "--id", "20261210-160000",
                                "--who", "the coordinator", "--date", "2026-12-10")
            self.assertEqual(again.returncode, 2, "a superseded record is not changed again")

    def test_page_reads_the_corrections_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "20261202-210000-stuck.md"), "w", encoding="utf-8") as handle:
                handle.write(RECORD)
            counts = os.path.join(folder, "_corrections.json")
            with open(counts, "w", encoding="utf-8") as handle:
                json.dump({"window": {"since": "2026-12-03", "until": "2026-12-10"}, "clauses": [{"id": "20261202-210000.5", "helped": 3, "misled": 1}]}, handle)
            out = os.path.join(folder, "page.html")
            done = self.run_it("--folder", folder, "page", "--counts", counts, "--out", out)
            self.assertEqual(done.returncode, 0, done.stderr)
            with open(out, encoding="utf-8") as handle:
                page = handle.read()
            self.assertRegex(page, re.escape('id="20261202-210000.5" data-helped="3" data-misled="1"'))
            self.assertIn("from 2026-12-03 to 2026-12-10", page)


if __name__ == "__main__":
    unittest.main()
