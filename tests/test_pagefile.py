"""A scheduled job's own page (scripts/agentlib/pagefile.py, docs/pages.md
"A job's own page"): its file is checked, its widgets come from the file and
never from the model, the model writes only the note, and no id-shaped text
reaches a widget's title, hint or note.

The mechanism is tested on a job and a page file of its own, in a
temporary tree: a business's own jobs (schedules/, pages/) are its own and a
copy has none of them. Only one test reads this repository's own, and holds
whatever page jobs it ships to the rules (none is fine)."""
import json
import os
import shutil
import sys
import unittest
from unittest import mock

import fake_github as fx  # (puts scripts/ on the path)
from agentlib import pagefile, planner, schedules

# Its tests that build a plan, the only ones tests/test_batched_reads.py runs again with batched reads
# (fake_github.py: one that builds a plan and is not named here fails).
BATCHED_READS_ONLY = (
    "Anchor",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import schedule as schedule_script  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

ANSWER = """Read the digests of the agent summary and the shift doctor.

## For the page
- Merged: "theme: recolour the prompt from the active world" (app#342), by Night Owl.
- The shift doctor saw run 46837631925 fail on ses_a5cq2eefatjb36e6c15s2pkafh (GS-126), commit 3ff8c7fe306435f8, then pass.
- ABC-425 is still stuck: too large to review.
"""

PAGE_JOB = """---
name: Overnight
when: weekdays 10:00
tools: [github-read]
page: true
---
The night, for the company's page.
"""
DIGEST_JOB = PAGE_JOB.replace("page: true\n", "").replace("Overnight", "Evening")

PAGE = {
    "schema": 1, "title": "Overnight", "about": "What needs you, what is going on, what was done, each morning",
    "topics": ["overnight", "morning"], "pinned": True, "time_zone": "America/Los_Angeles", "layout": "grid",
    "widgets": [
        {"id": "needs-you", "kind": "list", "title": "Needs you", "hint": "What only a person can decide. Empty when nothing waits on a person.",
         "source": {"name": "store.work", "params": {"days": 1}}, "map": {"select": "needs_you", "title": "title", "detail": "plain", "link": "open"}},
        {"id": "merged-by-project", "kind": "bars", "title": "Merged this week, by project", "hint": "Pull requests merged in 7 days. Empty when nothing merged this week.",
         "source": {"name": "store.prs", "params": {"days": 7}}, "map": {"select": "by_repo", "label": "key", "value": "merged"}},
        {"id": "waiting", "kind": "number", "title": "Waiting on you", "hint": "How many things wait on a person. Empty when the store has not counted them yet.",
         "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"select": "waiting_on_you", "value": "count"}},
        {"id": "note", "kind": "note", "title": "The night, in words", "hint": "Written each morning from the night's digests"},
    ],
}


FIXED = {
    **PAGE, "title": "Fleet plan", "about": "How the fleet works and what we change next",
    "widgets": [
        {"id": "how-it-works", "kind": "note", "title": "How it works", "size": "wide",
         "options": {"text": "## The loop\n```\ntracker --> planner --> ghost\n```\nThe planner starts the work; a ghost does it."}},
        {"id": "steps", "kind": "checklist", "title": "The changes", "hint": "Each change, its ticket and where it stands",
         "options": {"items": [{"text": "Review findings in round one (ABC-726)", "done": False, "who": "Todo"},
                               {"text": "A replay suite from real tickets (ABC-717)", "done": True}]}},
        PAGE["widgets"][2],
        {"id": "note", "kind": "note", "title": "Where it stands", "hint": "Written by the job's run each week"},
    ],
}
# What the store keeps from the name screen for any company: its name and VECTOR.
STORE_KEEPS = ("Bromigos",)


def _store_module(name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(f"store_{name}", os.path.join(ROOT, "sessions", f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def store_pages():
    return _store_module("pages")


def store_screen():
    return _store_module("screen")


def fixed_words(body: dict) -> list:
    """Every fixed text a run's body carries: the page's lines, each widget's
    title and hint, a fixed note's text and a fixed checklist's lines."""
    out = [body["title"], body.get("about") or ""]
    for widget in body["widgets"]:
        out += [widget.get("title") or "", widget.get("hint") or ""]
        if widget["id"] != pagefile.NOTE_ID:
            options = widget.get("options") or {}
            out.append(options.get("text") or "")
            out += [line for item in options.get("items") or [] for line in (item["text"], item.get("who") or "")]
            out += list(options.get("columns") or []) + [c for row in options.get("rows") or [] for c in row if isinstance(c, str)]
    return [text for text in out if text]


def tree(page: dict | None = PAGE, job_id: str = "overnight") -> str:
    """A control repository of one page job: schedules/<id>.md and pages/<id>.json."""
    root = mkdtemp()
    os.makedirs(os.path.join(root, "schedules"))
    os.makedirs(os.path.join(root, "pages"))
    with open(os.path.join(root, "schedules", f"{job_id}.md"), "w", encoding="utf-8") as handle:
        handle.write(PAGE_JOB)
    if page is not None:
        with open(os.path.join(root, "pages", f"{job_id}.json"), "w", encoding="utf-8") as handle:
            json.dump(page, handle)
    return root


class PageFile(unittest.TestCase):
    def setUp(self):
        self.root = tree()
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_every_page_job_this_repository_ships_has_a_page_file_that_checks(self):
        # This business's own jobs, whatever they are: none is fine.
        for job in [s for s in schedules.load_all(os.path.join(ROOT, "schedules")) if s.page]:
            with self.subTest(job=job.id):
                page = pagefile.load(ROOT, job.id)
                self.assertEqual(sum(1 for w in page["widgets"] if w["id"] == pagefile.NOTE_ID), 1)
                # What its run sends is a save the store takes, and its fixed words
                # lose nothing to the store's name screen.
                body = pagefile.save_body(page, job.id, "The run's note.", f"{job.id}-1-1", "this run")
                store_pages().check_declaration(body, store_screen().Screen(STORE_KEEPS))
                for text in fixed_words(body):
                    screen = store_screen().Screen(STORE_KEEPS)
                    screen(text)
                    self.assertEqual(screen.taken, [], f"the store's name screen would take words out of {text[:60]!r}")

    def test_a_page_job_and_its_file_load(self):
        job = schedules.load_one(os.path.join(self.root, "schedules"), "overnight")
        self.assertTrue(job.page)
        page = pagefile.load(self.root, "overnight")
        self.assertEqual((page["title"], page["pinned"]), ("Overnight", True))
        self.assertEqual([w["id"] for w in page["widgets"]], ["needs-you", "merged-by-project", "waiting", "note"])

    def test_a_file_that_would_let_things_run_away_is_refused(self):
        good = PAGE
        bad = [
            {**good, "audience": "owners"},                                                        # unknown key: always members
            {**good, "widgets": good["widgets"] + [{"id": "note2", "kind": "note", "title": "More"}]},  # a second note
            {**good, "widgets": [w for w in good["widgets"] if w["kind"] != "note"]},               # no note
            {**good, "widgets": [{**good["widgets"][0], "source": {"name": "Admin.signups"}}] + good["widgets"][1:]},  # not a source's name
            {**good, "widgets": [{**good["widgets"][0], "source": {"name": "signups"}}] + good["widgets"][1:]},        # no connection
            {**good, "widgets": [dict(good["widgets"][-1], options={"text": "typed in the file"})] + good["widgets"][:-1]},
            {**good, "widgets": good["widgets"] * 4},
        ]
        for data in bad:
            with self.assertRaises(pagefile.PageFileError):
                pagefile.check(data, "overnight")


class AdminSources(unittest.TestCase):
    """A job's page binds the business's own reads (ticket 1166, NORTHWIND's pipeline page): `admin.<query>` like any source;
    the store says when the page is read whether the business's broker lists it for pages."""

    def test_a_page_of_the_pipelines_counts(self):
        widgets = [{"id": "open", "kind": "bars", "title": "Open, by stage", "source": {"name": "admin.sales_counts"},
                    "map": {"select": "stages", "label": "stage", "value": "open"}},
                   {"id": "won", "kind": "number", "title": "Won, 7 days", "source": {"name": "admin.sales_counts"}, "map": {"value": "won_7d"}},
                   {"id": "note", "kind": "note", "title": "This week"}]
        page = pagefile.check({**PAGE, "title": "Pipeline", "widgets": widgets}, "sales-pipeline")
        self.assertEqual([w["source"]["name"] for w in page["widgets"] if w.get("source")], ["admin.sales_counts", "admin.sales_counts"])
        body = pagefile.save_body(page, "sales-pipeline", "Two deals moved.", "sales-pipeline-1", "the week's pipeline")
        self.assertEqual((body["audience"], body["widgets"][0]["source"]["name"]), ("members", "admin.sales_counts"),
                         "a job's page is for members: a source for owners only is never read on it")


class EmailAndProgress(unittest.TestCase):
    """A job's page holds email cards and goals (NORTHWIND's Email and Money Dossiers): the same map and options the store
    takes for them, so a file the store would refuse is refused before a run sends it."""

    EMAIL = {"id": "emails", "kind": "email", "title": "Lifecycle emails", "source": {"name": "admin.lifecycle_messages", "params": {"days": 30}},
             "map": {"select": "messages"}, "options": {"pictures": {"winback-3": "northwind/77-1/winback-3.png"}, "changes": {"winback-3": "A shorter subject"}}}
    GOAL = {"id": "o1", "kind": "progress", "title": "New paying customers", "source": {"name": "admin.money_counts"},
            "map": {"value": "new_paying_30d", "target": "visitors_30d"},
            "options": {"target_scale": 0.02, "agreed": True, "milestones": [5, 10, 20], "look": "coins", "goal": "2% of visitors pay",
                        "format": "count"}}

    def page(self, *widgets):
        return {**PAGE, "title": "Money", "widgets": [*widgets, {"id": "note", "kind": "note", "title": "This week"}]}

    def test_the_maps_are_the_stores(self):
        store = store_pages()
        for kind in ("email", "progress"):
            self.assertEqual(pagefile.MAP_FIELDS[kind], store.MAP_FIELDS[kind], kind)
            self.assertIn(kind, store.KINDS)
            self.assertIn(kind, store.NEEDS_SOURCE)

    def test_email_cards_and_a_goal_on_a_jobs_page(self):
        page = pagefile.check(self.page(self.EMAIL, self.GOAL), "money-week")
        widgets = {w["id"]: w for w in page["widgets"]}
        self.assertEqual(widgets["o1"]["options"]["milestones"], [5, 10, 20])
        self.assertEqual(widgets["emails"]["options"]["pictures"], {"winback-3": "northwind/77-1/winback-3.png"})
        body = pagefile.save_body(page, "money-week", "Margins held.", "money-week-1", "this run")
        # The store takes it as it takes any save.
        declaration = store_pages().check_declaration(body, store_screen().Screen(STORE_KEEPS))
        self.assertEqual([w["kind"] for w in declaration["widgets"]], ["email", "progress", "note"])

    def test_what_the_store_would_refuse_refuses_the_file(self):
        bad = [({**self.EMAIL, "map": {"subject": "title"}}, "map names select"),
               ({**self.EMAIL, "map": {"select": "messages", "colour": "x"}}, "map names"),
               ({**self.EMAIL, "map": {"select": "../etc"}}, "dotted path"),
               ({**self.EMAIL, "options": {"pictures": {"winback-3": "https://example.com/a.png"}}}, "stored file"),
               ({**self.EMAIL, "options": {"goal": "x"}}, "not taken here"),
               ({**self.GOAL, "map": {"target": "visitors"}}, "map names value"),
               ({**self.GOAL, "options": {"look": "dial"}}, "meter or coins"),
               ({**self.GOAL, "options": {"milestones": [10, 5]}}, "rising"),
               ({**self.GOAL, "options": {"milestones": list(range(1, 10))}}, "1 to 8"),
               ({**self.GOAL, "options": {"target": 0}}, "a number above"),
               ({**self.GOAL, "options": {"decimals": 7}}, "0 to 4"),
               ({**self.GOAL, "options": {"pictures": {}}}, "not taken here"),
               ({**self.GOAL, "source": None}, "its source")]
        for widget, words in bad:
            with self.subTest(words=words), self.assertRaises(pagefile.PageFileError) as caught:
                pagefile.check(self.page(widget), "money-week")
            self.assertIn(words, str(caught.exception))


class OwnersPage(unittest.TestCase):
    """`page_audience: owners`: an owners-only job's page is for owners, so its owners-only reads read on it; only a job
    that is owners-only itself may say it (the store checks the same against the job's own session)."""

    JOB = """---
name: Money week
when: mon 09:00
tools: [github-read]
audience: owners
page: true
page_audience: owners
---
The week's money, for the owners' page.
"""

    def test_an_owners_only_job_keeps_an_owners_page(self):
        job = schedules.parse("money-week", self.JOB)
        self.assertEqual((job.audience, job.page_audience), ("owners", "owners"))
        page = pagefile.check({**PAGE, "title": "Money", "widgets": [
            {"id": "mrr", "kind": "number", "title": "Revenue", "source": {"name": "admin.money_counts"}, "map": {"value": "mrr"}},
            {"id": "note", "kind": "note", "title": "This week"}]}, "money-week")
        body = pagefile.save_body(page, "money-week", "Held.", "money-week-1", "this run", audience=job.page_audience)
        self.assertEqual(body["audience"], "owners")
        self.assertEqual(schedules.parse("overnight", PAGE_JOB).page_audience, "members", "a job's page is the members' by default")

    def test_only_an_owners_only_job_may_say_it(self):
        for text, why in ((self.JOB.replace("audience: owners\npage: true", "page: true"), "a job members see"),
                          (self.JOB.replace("page: true\n", ""), "no page"),
                          (self.JOB.replace("page_audience: owners", "page_audience: everyone"), "not an audience")):
            with self.subTest(why=why), self.assertRaises(schedules.ScheduleError):
                schedules.parse("money-week", text)


class FixedParts(unittest.TestCase):
    """A file's fixed parts (docs/pages.md, "Fixed parts"): a note with its
    own text and a checklist with its items, sent as the file says them
    beside the run's note, so a written plan is a page from one file."""

    def test_a_fixed_note_and_checklist_are_sent_as_the_file_says_them(self):
        root = tree(FIXED)
        self.addCleanup(shutil.rmtree, root, True)
        page = pagefile.load(root, "overnight")
        body = pagefile.save_body(page, "overnight", pagefile.note_of(ANSWER, schedules.markdown_section), "overnight-1-1", "this run")
        widgets = {w["id"]: w for w in body["widgets"]}
        self.assertEqual(widgets["how-it-works"]["options"]["text"], FIXED["widgets"][0]["options"]["text"])
        self.assertEqual(widgets["steps"]["options"]["items"], FIXED["widgets"][1]["options"]["items"])
        self.assertNotIn("source", widgets["steps"])
        self.assertIn("Night Owl", widgets["note"]["options"]["text"], "the run still writes its own note")
        # The store takes it as it takes any save.
        declaration = store_pages().check_declaration(body, store_screen().Screen(STORE_KEEPS))
        stored = {w["id"]: w for w in declaration["widgets"]}
        self.assertEqual(stored["steps"]["options"]["items"][0], {"text": "Review findings in round one (ABC-726)", "done": False, "who": "Todo"})
        self.assertIn("```", stored["how-it-works"]["options"]["text"])

    def test_a_fixed_table_is_sent_as_the_file_says_it_and_the_store_takes_it(self):
        table = {"id": "compare", "kind": "table", "title": "Compared", "size": "wide",
                 "options": {"columns": ["Product", "Cost"], "rows": [["Alpha", 3], ["Beta", None], ["Gamma", "free"]]}}
        data = {**FIXED, "widgets": FIXED["widgets"][:2] + [table] + FIXED["widgets"][2:]}
        root = tree(data)
        self.addCleanup(shutil.rmtree, root, True)
        page = pagefile.load(root, "overnight")
        body = pagefile.save_body(page, "overnight", "The run's note.", "overnight-1-1", "this run")
        sent = {w["id"]: w for w in body["widgets"]}["compare"]
        self.assertEqual(sent["options"], table["options"])
        self.assertNotIn("source", sent)
        declaration = store_pages().check_declaration(body, store_screen().Screen(STORE_KEEPS))
        stored = {w["id"]: w for w in declaration["widgets"]}["compare"]
        self.assertEqual(stored["options"]["rows"][0], ["Alpha", 3])
        for options in ({}, {"columns": ["A"]}, {"columns": [], "rows": []}, {"columns": ["A"] * 9, "rows": []},
                        {"columns": ["A"], "rows": [["x", "y"]]}, {"columns": ["A"], "rows": [["two\nlines"]]},
                        {"columns": ["A"], "rows": [["ses_a5cq2eefatjb36e6c15s2pkafh"]]}, {"columns": ["A"], "rows": [[True]]},
                        {"columns": ["A"], "rows": [], "extra": 1}):
            with self.subTest(options=options):
                with self.assertRaises(pagefile.PageFileError):
                    pagefile.check({**data, "widgets": [dict(table, options=options)] + FIXED["widgets"][3:]}, "overnight")

    def test_fixed_parts_that_break_the_rules_refuse_the_file(self):
        note, steps = FIXED["widgets"][0], FIXED["widgets"][1]

        def with_widget(index: int, widget: dict) -> dict:
            widgets = list(FIXED["widgets"])
            widgets[index] = widget
            return {**FIXED, "widgets": widgets}

        bad = [
            with_widget(0, dict(note, options={})),                                           # a fixed note with no text
            with_widget(0, dict(note, options={"text": "  "})),                               # or empty text
            with_widget(0, dict(note, options={"text": "x" * (pagefile.MAX_NOTE + 1)})),       # or too long
            with_widget(0, dict(note, options={"text": "Fixed at 3ff8c7fe306435f8"})),         # an id in it
            with_widget(0, dict(note, options={"text": "ok", "items": []})),                   # anything beside the text
            with_widget(0, dict(note, source={"name": "store.work"})),                        # a source
            with_widget(1, dict(steps, options={})),                                          # a checklist with neither items nor a source
            with_widget(1, dict(steps, options={"items": []})),                               # no items
            with_widget(1, dict(steps, options={"items": steps["options"]["items"] * 16})),   # more than 30
            with_widget(1, dict(steps, options={"items": [{"text": "two\nlines"}]})),
            with_widget(1, dict(steps, options={"items": [{"text": "x" * 201}]})),
            with_widget(1, dict(steps, options={"items": [{"text": "ok", "done": "yes"}]})),
            with_widget(1, dict(steps, options={"items": [{"text": "ok", "owner": "Nick"}]})),
            with_widget(1, dict(steps, options={"items": [{"text": "Session ses_a5cq2eefatjb36e6c15s2pkafh"}]})),
            with_widget(1, dict(steps, options={"items": [{"text": "ok", "who": "x" * 61}]})),
            with_widget(1, dict(steps, map={"select": "x", "text": "t", "done": "d"})),       # a map with nothing to read
            with_widget(1, dict(steps, options="items")),
            {**FIXED, "widgets": [w for w in FIXED["widgets"] if w["id"] != "note"]},        # the run's note is still required
        ]
        for data in bad:
            with self.subTest(data=json.dumps(data)[:160]):
                with self.assertRaises(pagefile.PageFileError):
                    pagefile.check(data, "overnight")

    def test_a_fixed_diagram_is_sent_as_the_file_says_it_and_the_store_takes_it(self):
        drawing = {"id": "how", "kind": "diagram", "title": "How it works", "size": "large",
                   "options": {"lang": "d2", "source": "in -> planner -> vector", "caption": "The flow", "hints": {"vector": "The lead"},
                               "links": {"vector": {"kind": "card", "ref": "ABC-1"}}}}
        data = {**FIXED, "widgets": [drawing] + FIXED["widgets"][1:]}
        page = pagefile.check(data, "overnight")
        body = pagefile.save_body(page, "overnight", "the night", "overnight-1-1", "this run")
        sent = {w["id"]: w for w in body["widgets"]}["how"]
        self.assertEqual(sent["options"], drawing["options"])
        stored = {w["id"]: w for w in store_pages().check_declaration(body, store_screen().Screen(STORE_KEEPS))["widgets"]}
        self.assertEqual((stored["how"]["kind"], stored["how"]["options"]["source"]), ("diagram", "in -> planner -> vector"))
        for bad in (dict(drawing, options={"source": "a -> b"}),                                  # no language
                    dict(drawing, options={"lang": "dot", "source": "a -> b"}),                   # not one we draw
                    dict(drawing, options={"lang": "d2", "source": "a -> 3ff8c7fe306435f8"}),     # an id in it
                    dict(drawing, options={"lang": "d2", "source": "a", "text": "x"}),            # a note's field
                    dict(drawing, source={"name": "store.work"})):                                # a source
            with self.subTest(bad=json.dumps(bad)[:120]), self.assertRaises(pagefile.PageFileError):
                pagefile.check({**FIXED, "widgets": [bad] + FIXED["widgets"][1:]}, "overnight")

    def test_a_checklist_that_reads_the_store_is_as_before(self):
        sourced = {"id": "open", "kind": "checklist", "title": "Open", "source": {"name": "store.tracker", "params": {"open": True}},
                   "map": {"select": "items", "text": "title", "done": "done"}}
        page = pagefile.check({**PAGE, "widgets": [sourced] + PAGE["widgets"]}, "overnight")
        self.assertEqual(page["widgets"][0]["source"]["name"], "store.tracker")
        with self.assertRaises(pagefile.PageFileError):
            pagefile.check({**PAGE, "widgets": [dict(sourced, source={"name": "tracker"})] + PAGE["widgets"]}, "overnight")


class ShelfOrder(unittest.TestCase):
    def test_a_pinned_page_file_says_where_it_sits(self):
        page = pagefile.check({**PAGE, "order": 1}, "overnight")
        body = pagefile.save_body(page, "overnight", "note", "k", "why")
        self.assertEqual(body["order"], 1)
        store_pages().check_save({**body, "key": "a" * 32}, store_screen().Screen(STORE_KEEPS))
        self.assertNotIn("order", pagefile.save_body(pagefile.check(PAGE, "overnight"), "overnight", "note", "k", "why"))
        for bad in ({**PAGE, "order": 0}, {**PAGE, "order": 100}, {**PAGE, "order": True}, {**PAGE, "order": "1"}, {**PAGE, "pinned": False, "order": 1}):
            with self.subTest(bad={k: bad[k] for k in ("pinned", "order")}), self.assertRaises(pagefile.PageFileError):
                pagefile.check(bad, "overnight")


class Names(unittest.TestCase):
    def test_a_title_or_hint_that_reads_as_an_id_refuses_the_file(self):
        good = PAGE
        for title in ("Work of GS-126", "Session ses_a5cq2eefatjb36e6c15s2pkafh", "At 3ff8c7fe306435f8", "Run 46837631925",
                      "Item 3a686783-5499-4039-a8b8-00ee7dc40741"):
            with self.subTest(title=title):
                with self.assertRaises(pagefile.PageFileError):
                    pagefile.check({**good, "widgets": [{**good["widgets"][0], "title": title}] + good["widgets"][1:]}, "overnight")
                with self.assertRaises(pagefile.PageFileError):
                    pagefile.check({**good, "widgets": [{**good["widgets"][0], "hint": title}] + good["widgets"][1:]}, "overnight")

    def test_the_note_has_its_ids_taken_out_and_keeps_names_and_ticket_keys(self):
        note = pagefile.note_of(ANSWER, schedules.markdown_section)
        self.assertEqual(pagefile.id_shaped(note), [])
        self.assertIn("Night Owl", note)
        self.assertIn("app#342", note)
        self.assertIn("ABC-425", note)
        self.assertNotIn("For the page", note, "the heading is the page's, not the note's")
        self.assertNotIn("()", note)

    def test_no_id_shaped_text_reaches_a_widgets_title_hint_or_note(self):
        root = tree()
        self.addCleanup(shutil.rmtree, root, True)
        page = pagefile.load(root, "overnight")
        body = pagefile.save_body(page, "overnight", pagefile.note_of(ANSWER, schedules.markdown_section), "overnight-1-1", "this run")
        for widget in body["widgets"]:
            for text in (widget.get("title"), widget.get("hint"), (widget.get("options") or {}).get("text")):
                self.assertEqual(pagefile.id_shaped(text or ""), [], (widget["id"], text))
        self.assertEqual(pagefile.id_shaped(body["title"] + " " + body.get("about", "")), [])

    def test_an_answer_without_the_section_still_says_so(self):
        self.assertEqual(pagefile.note_of("Nothing here.", schedules.markdown_section), "This run wrote nothing for the page.")


class Written(unittest.TestCase):
    def setUp(self):
        self.root = tree()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.job = schedules.load_one(os.path.join(self.root, "schedules"), "overnight")

    def test_the_run_sends_the_files_widgets_and_the_models_note_under_the_jobs_name(self):
        sent = []

        def broker(grant, method, path, body, sleep=None):
            sent.append((method, path, body))
            if path == "/v1/session/page/live":
                return 200, {"widgets": [{"id": w["id"], "reading": {"state": "ok"}} for w in sent[0][2]["widgets"]]}
            return 200, {"status": "saved", "version": 1, "page_id": "pg_" + "a" * 26}

        with mock.patch("ghosts_mcp.with_retries", broker):
            record = schedule_script.write_page(self.job, ANSWER, {"grant": "S" * 43, "url": "http://127.0.0.1:1"}, root=self.root, run="7-1")
        self.assertEqual((record["written"], record["version"], record["page_id"]), (True, 1, "pg_" + "a" * 26))
        (method, path, body), (_m, read_path, read_body) = sent
        # The page just written is read back through the same grant, by its id.
        self.assertEqual((read_path, read_body), ("/v1/session/page/live", {"page": "pg_" + "a" * 26}))
        self.assertEqual(record["read_back"], {"widgets": 4, "sent": 4, "states": {"ok": 4}})
        self.assertIn("pg_" + "a" * 26, record["why"], "the run's log names the page it wrote")
        self.assertEqual((method, path, body["name"], body["key"], body["audience"], body["pinned"]),
                         ("POST", "/v1/session/page", "overnight", "overnight-7-1", "members", True))
        self.assertNotIn("by", body, "who it is, is the broker's to say")
        self.assertNotIn("page", body)
        file_widgets = pagefile.load(self.root, "overnight")["widgets"]
        self.assertEqual([{k: v for k, v in w.items() if k != "options"} for w in body["widgets"]],
                         [{k: v for k, v in w.items() if k != "options"} for w in file_widgets], "the widgets are the file's")
        self.assertIn("Night Owl", body["widgets"][-1]["options"]["text"])

    def test_the_read_back_says_what_it_found_and_never_fails_the_run(self):
        grant = {"grant": "S" * 43, "url": "http://127.0.0.1:1"}

        def answers(live):
            def broker(grant, method, path, body, sleep=None):
                if path == "/v1/session/page/live":
                    if isinstance(live, Exception):
                        raise live
                    return live
                return 200, {"status": "saved", "version": 2, "page_id": "pg_" + "b" * 26}
            return broker

        half = (200, {"widgets": [{"id": "needs-you", "reading": {"state": "waiting"}}, {"id": "note"}]})
        for live, want in ((half, {"widgets": 2, "sent": 4, "states": {"waiting": 1, "written": 1}}),
                           ((404, {"error": "not_found"}), {"failed": "status 404"}),
                           (OSError("down"), {"failed": "OSError"})):
            with self.subTest(live=str(live)[:40]), mock.patch("ghosts_mcp.with_retries", answers(live)):
                record = schedule_script.write_page(self.job, ANSWER, grant, root=self.root, run="7-1")
                self.assertTrue(record["written"], "a read back that fails or finds less is said, and the page still counts as written")
                self.assertEqual(record["read_back"], want)

        def no_id(grant, method, path, body, sleep=None):
            self.assertNotEqual(path, "/v1/session/page/live", "no id, nothing to read back")
            return 200, {"status": "saved", "version": 1}

        with mock.patch("ghosts_mcp.with_retries", no_id):
            record = schedule_script.write_page(self.job, ANSWER, grant, root=self.root, run="7-1")
        self.assertNotIn("read_back", record)

    def test_no_grant_or_no_file_writes_nothing_and_fails_nothing(self):
        with mock.patch("ghosts_mcp.with_retries") as broker:
            self.assertFalse(schedule_script.write_page(self.job, ANSWER, None, root=self.root, run="7-1")["written"])
            missing = schedule_script.write_page(self.job, ANSWER, {"grant": "x"}, root=mkdtemp(), run="7-1")
            self.assertEqual((missing["written"], missing["why"][:40]), (False, "No page this run: its page file is wrong"))
        broker.assert_not_called()


class Anchor(unittest.TestCase):
    """The run's session grant is what the page is written through, and the
    planner gives one only with the job's anchor: its own issue."""

    def plan(self, gh, *jobs):
        p = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, list(jobs))
        return {a["id"]: a for a in p["actions"] if a["type"] == "schedule"}

    def gh(self, *titled):
        gh = fx.FakeGitHub()
        gh.repos.append({**fx.repo(fx.CONTROL), "id": 4242})
        for number, title in titled:
            gh.state_issue(title, number, month=None)
        return gh

    def test_a_page_job_with_its_own_issue_is_started_with_its_anchor(self):
        started = self.plan(self.gh((31, "Overnight"), (32, "Evening")), schedules.parse("overnight", PAGE_JOB), schedules.parse("evening", DIGEST_JOB))
        self.assertEqual(started["overnight"].get("session_anchor"), "github:4242#31")
        self.assertNotIn("session_anchor", started["evening"], "a digest job without a page gets no grant, as before")

    def test_a_page_job_before_its_first_run_has_no_anchor_yet(self):
        started = self.plan(self.gh(), schedules.parse("overnight", PAGE_JOB))
        self.assertNotIn("session_anchor", started["overnight"])

    def test_the_file_job_opens_the_page_jobs_own_issue(self):
        gh = self.gh()
        self.assertIsNone(schedule_script.runtime.titled_issue(gh, fx.cfg(), "Overnight", "", create=False))
        issue = schedule_script.runtime.titled_issue(gh, fx.cfg(), "Overnight", schedule_script.ownissue.BODY)
        found = schedule_script.runtime.titled_issue(gh, fx.cfg(), "Overnight", "", create=False)
        self.assertEqual((found["number"], found["title"]), (issue["number"], "Overnight"), "the planner finds it on the next run")
        self.assertEqual(self.plan(gh, schedules.parse("overnight", PAGE_JOB))["overnight"].get("session_anchor"), f"github:4242#{issue['number']}")


class NoGrant(unittest.TestCase):
    """The failure this slice nearly shipped: a page job run with no anchor
    has no grant. Its record says so in plain words, and it does not count
    as having written its page."""

    def test_no_grant_is_recorded_as_no_page_with_why(self):
        root = tree()
        self.addCleanup(shutil.rmtree, root, True)
        job = schedules.load_one(os.path.join(root, "schedules"), "overnight")
        with mock.patch("ghosts_mcp.with_retries") as broker:
            record = schedule_script.write_page(job, ANSWER, None, root=root, run="7-1")
        broker.assert_not_called()
        self.assertFalse(record["written"])
        self.assertIsNone(record["version"])
        self.assertIn("No page this run: it had no session grant", record["why"])
        kept = schedule_script.page_record(json.loads(json.dumps(record)))
        self.assertEqual((kept["written"], kept["why"][:20]), (False, "No page this run: it"))

    def test_a_record_that_claims_more_than_it_shows_is_not_a_written_page(self):
        for raw in (None, {}, {"written": "yes", "version": 1}, {"written": 1}):
            kept = schedule_script.page_record(raw)
            self.assertFalse(kept and kept["written"], raw)


if __name__ == "__main__":
    unittest.main()
