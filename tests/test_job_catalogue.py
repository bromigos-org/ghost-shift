"""The catalogue of scheduled-job templates (agentlib/jobcatalogue.py): every
template with its schedule, tools, outputs and word limits, and the
business's own job it matches."""

import os
import tempfile
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import jobcatalogue, schedules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# id: (when, tools, model, outputs, words, page_words). Which of them a business runs, under which job, is that
# business's own (tests/test_this_business.py holds ours): a copy for another business keeps other jobs.
EXPECTED = {
    "agent-summary": ("daily 18:15", ("github-read",), "local", ("digest",), 200, 0),
    "call-demo": ("weekdays 06:45", ("github-read", "tracker-read"), "local", ("digest", "page"), 0, 120),
    "call-prep": ("monthly 1 05:00", ("github-read", "tracker-read"), "frontier", ("digest", "page"), 600, 350),
    "claude-intake": ("daily 07:10", ("drive-read", "tracker-read", "goals-read"), "frontier", ("digest", "page", "tracker-items"), 300, 250),
    "competitor-watch": ("mon,wed,fri 08:20", ("web",), "local", ("digest",), 300, 0),
    "goal-keeper": ("daily 06:20", ("github-read", "tracker-read", "goals-read"), "local", ("digest", "tracker-items"), 200, 0),
    "morning-brief": ("daily 07:25", ("github-read",), "gateway", ("digest",), 250, 0),
    "progress-highlights": ("daily 05:40", (), "local", ("highlights",), 0, 0),
    "release-watch": ("weekdays 07:50", ("web",), "local", ("digest",), 300, 0),
    "stale-tickets": ("mon 09:05", ("github-read",), "local", ("digest",), 300, 0),
    "standards-watch": ("daily 06:05", ("web",), "local", ("digest", "page", "tracker-items"), 0, 200),
    "weekly-recap": ("mon,thu 16:10", ("github-read",), "local", ("digest",), 300, 0),
}


def job_text(name="Job", template=""):
    extra = f"template: {template}\n" if template else ""
    return f"---\nname: {name}\nwhen: daily 07:00\ntools: [github-read]\n{extra}---\nSay what happened. Under 100 words.\n"


class Catalogue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entries = {e.id: e for e in jobcatalogue.load(ROOT)}

    def test_lists_the_expected_templates_in_id_order(self):
        # The pinned list, not the directory: a template dropped, renamed or skipped by the catalogue fails here.
        self.assertEqual([e.id for e in jobcatalogue.load(ROOT)], sorted(EXPECTED))

    def test_metadata_of_each_template(self):
        for template_id, (when, tools, model, outputs, words, page_words) in EXPECTED.items():
            with self.subTest(template=template_id):
                e = self.entries[template_id]
                self.assertEqual((e.when, e.tools, e.model, e.outputs, e.words, e.page_words),
                                 (when, tools, model, outputs, words, page_words))
                self.assertTrue(e.name and e.purpose)
                self.assertIn(e.category, schedules.CATEGORIES)

    def test_name_purpose_category_and_may_file_of_each_template(self):
        expected = {
            "agent-summary": ("Ghost summary", "What the ghosts did today", "brief", 0),
            "call-demo": ("Since last call", "Before each call: what shipped since the last one, by feature, with links and previews", "brief", 0),
            "call-prep": ("Call prep", "Before each call: the agenda and brief VECTOR opens with, every line cited", "brief", 0),
            "claude-intake": ("Claude intake", "Turns what the founders made with Claude in claude.ai into tickets, goals and started work", "keeper", 6),
            "competitor-watch": ("Competitor watch", "What similar products shipped", "watcher", 0),
            "goal-keeper": ("Goal keeper", "Works toward this quarter's goals every day, aiming at the biggest gap", "keeper", 3),
            "morning-brief": ("Morning brief", "What moved overnight and what waits on you", "brief", 0),
            "progress-highlights": ("Progress highlights", "Writes up to three plain highlights per piece of work that moved, for the Progress screen", "keeper", 0),
            "release-watch": ("Release watch", "New releases of the tools we depend on", "watcher", 0),
            "stale-tickets": ("Stale tickets", "Lists the tickets nobody touched in 14 days", "keeper", 0),
            "standards-watch": ("Standards watch", "Watches the standards, platforms and APIs we build on; changes that affect us become tickets", "watcher", 10),
            "weekly-recap": ("Weekly recap", "What shipped in the last seven days", "brief", 0),
        }
        self.assertEqual(sorted(expected), sorted(EXPECTED))
        for template_id, (name, purpose, category, may_file) in expected.items():
            with self.subTest(template=template_id):
                e = self.entries[template_id]
                self.assertEqual((e.name, e.purpose, e.category, e.may_file), (name, purpose, category, may_file))

    def test_an_entry_carries_its_own_file_values(self):
        # Distinct values in a template of our own, so an entry that took them from anywhere else fails.
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "templates", "schedules"))
            with open(os.path.join(tmp, "templates", "schedules", "night-notes.md"), "w", encoding="utf-8") as handle:
                handle.write("---\nname: Night notes\npurpose: What the night did\ncategory: watcher\nwhen: tue,sat 03:40\n"
                             "tools: [github-read, tracker-read]\nmay_file: 2\nfile_to: tracker\nshape: ticket\nmodel: gateway\npage: true\n---\n"
                             "Write, in under 140 words: the night.\n\nEnd your answer with a section headed exactly `## For the page`, at most 60 words: x.\n")
            with open(os.path.join(tmp, "templates", "schedules", "README.txt"), "w", encoding="utf-8") as handle:
                handle.write("not a template\n")
            (e,) = jobcatalogue.load(tmp)
        self.assertEqual((e.id, e.name, e.purpose, e.category, e.when, e.tools, e.model, e.may_file, e.outputs, e.words, e.page_words, e.job),
                         ("night-notes", "Night notes", "What the night did", "watcher", "tue,sat 03:40", ("github-read", "tracker-read"), "gateway", 2,
                          ("digest", "page", "tracker-items"), 140, 60, ""))

    def test_every_template_that_writes_words_states_a_word_limit(self):
        for template_id, e in self.entries.items():
            with self.subTest(template=template_id):
                if e.outputs == ("highlights",):
                    # Held to characters per highlight by its prompt, and by agentlib/highlights.py.
                    self.assertEqual((e.words, e.page_words), (0, 0))
                else:
                    self.assertTrue(e.words or e.page_words, f"{template_id} states no word limit")

    def test_each_matched_job_is_a_job_file_that_loads(self):
        matched = {template_id: e.job for template_id, e in self.entries.items() if e.job}
        for template_id, job in matched.items():
            with self.subTest(template=template_id):
                path = os.path.join(ROOT, "schedules", f"{job}.md")
                self.assertTrue(os.path.isfile(path), path)
                schedules.load_one(os.path.join(ROOT, "schedules"), job)

    def test_unmatched_templates_have_no_job_of_their_id(self):
        for template_id, e in self.entries.items():
            if not e.job:
                with self.subTest(template=template_id):
                    self.assertFalse(os.path.exists(os.path.join(ROOT, "schedules", f"{template_id}.md")))


class Matching(unittest.TestCase):
    def jobs(self, *pairs):
        return [schedules.parse(job_id, job_text(template=template)) for job_id, template in pairs]

    def test_job_made_from_the_template_wins_over_the_same_id(self):
        jobs = self.jobs(("weekly-recap", ""), ("recap-for-sales", "weekly-recap"))
        self.assertEqual(jobs[1].template, "weekly-recap")
        self.assertEqual(jobs[0].template, "")
        self.assertEqual(jobcatalogue.matching_job("weekly-recap", jobs), ("recap-for-sales", "template"))

    def test_same_id_job_when_none_was_made_from_it(self):
        self.assertEqual(jobcatalogue.matching_job("weekly-recap", self.jobs(("weekly-recap", ""))), ("weekly-recap", "id"))

    def test_no_job(self):
        self.assertEqual(jobcatalogue.matching_job("morning-brief", self.jobs(("weekly-recap", ""))), ("", ""))

    def test_a_company_without_jobs_matches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "templates", "schedules"))
            with open(os.path.join(tmp, "templates", "schedules", "weekly-recap.md"), "w", encoding="utf-8") as handle:
                handle.write(job_text("Weekly recap"))
            (entry,) = jobcatalogue.load(tmp)
            self.assertEqual((entry.id, entry.job, entry.job_by, entry.words), ("weekly-recap", "", "", 100))

    def test_a_template_that_would_not_load_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "templates", "schedules"))
            with open(os.path.join(tmp, "templates", "schedules", "bad.md"), "w", encoding="utf-8") as handle:
                handle.write("---\nname: Bad\nwhen: daily 07:00\ntools: [github-read]\nwords: 300\n---\nSay it.\n")
            with self.assertRaises(schedules.ScheduleError):
                jobcatalogue.load(tmp)


class WordLimits(unittest.TestCase):
    def test_answer_and_page_word_limits(self):
        prompt = "Write, in under 200 words: the gaps.\n\nEnd your answer with a section headed exactly `## For the page`, at most 120 words: the rest."
        self.assertEqual(jobcatalogue.word_limits(prompt), (200, 120))

    def test_a_page_limit_alone_is_not_the_answer_word_limit(self):
        self.assertEqual(jobcatalogue.word_limits("End with a section headed exactly `## For the page`, at most 200 words: x."), (0, 200))

    def test_no_stated_word_limit(self):
        self.assertEqual(jobcatalogue.word_limits("Each highlight is at most 120 characters."), (0, 0))


if __name__ == "__main__":
    unittest.main()
