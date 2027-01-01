"""The page guide and the check a ghost's page is held to before it is saved
(ticket 2916; prompts/page-guide.md, scripts/agentlib/pagefile.py `lint`,
scripts/ghosts_mcp.py `page_make` and `page_edit`).

A deliberately bad page breaks all four of the guide's rules: it overflows one
screen, its note is figures written as prose, a sourced widget's hint says
nothing of when it is empty, and its words carry ids. The check names every
rule; a good page passes. Both pages are first held to the store's own check
(sessions/pages.py `check_declaration`, loaded by its path as
tests/test_pagefile.py does), so the good page is one the real store saves,
and the bad one is one the store would save too: only the guide's check
stops it. The broker is the stand-in of tests/test_ghosts_mcp.py, which
answers what the test queues; the refused page never reaches it."""
import importlib.util
import json
import os
import re
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import pagefile

import ghosts_mcp
from scratch import mkdtemp, tearDownModule  # noqa: F401  (temp folders the module removes when it ends)
from test_ghosts_mcp import GRANT, Broker

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE = os.path.join(ROOT, "prompts", "page-guide.md")
# What the store keeps from the name screen for any company (tests/test_pagefile.py STORE_KEEPS).
STORE_KEEPS = ("Bromigos",)

GOOD = {
    "title": "Review week", "about": "What the review loop did this week, and what waits", "layout": "grid",
    "widgets": [
        {"id": "merged", "kind": "number", "title": "Merged", "size": "compact",
         "hint": "Pull requests merged in 7 days. Empty when nothing merged this week.",
         "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"select": "landed.merged", "value": "count"}},
        {"id": "by-project", "kind": "bars", "title": "Merged by project", "size": "wide",
         "hint": "Merged in 7 days, per project. Empty when nothing merged this week.",
         "source": {"name": "store.prs", "params": {"days": 7}}, "map": {"select": "by_repo", "label": "key", "value": "merged"}},
        {"id": "stuck", "kind": "list", "title": "Stuck", "size": "large",
         "hint": "Work stopped for a reason. Empty when nothing is stuck.",
         "source": {"name": "store.work", "params": {"days": 7}}, "map": {"select": "stuck", "title": "title", "detail": "plain"}},
        {"id": "what-changed", "kind": "note", "title": "What changed",
         "options": {"text": "Three pull requests stalled on the same review rule (Write the page guide).\n\n"
                             "The fix is in review; until it merges, expect more of the same."}},
        {"id": "next", "kind": "checklist", "title": "Next",
         "options": {"items": [{"text": "Land the review-rule fix", "done": False, "who": "Paige"}]}},
    ]}

# 6 large widgets: 96 cells of a 72-cell screen.
BAD = {
    "title": "Review week", "layout": "grid",
    "widgets": [
        {"id": "merged", "kind": "number", "title": "Merged", "size": "large", "hint": "Pull requests merged in 7 days",
         "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"select": "landed.merged", "value": "count"}},
        {"id": "figures", "kind": "note", "title": "The week in numbers", "size": "large",
         "options": {"text": "## This week\n- **Merged:** 12\n- Open: 4 pull requests\n- Pass rate - 87%\n| Stuck | 3 |\nMore next week."}},
        {"id": "run", "kind": "note", "title": "Session ses_a5cq2eefatjb36e6c15s2pkafh", "size": "large",
         "options": {"text": "Commit 3ff8c7fe306435f8 made it pass."}},
        {"id": "more-1", "kind": "checklist", "title": "Next", "size": "large", "options": {"items": [{"text": "Land the fix", "done": False}]}},
        {"id": "more-2", "kind": "checklist", "title": "Later", "size": "large", "options": {"items": [{"text": "Look again", "done": False}]}},
        {"id": "more-3", "kind": "checklist", "title": "After", "size": "large", "options": {"items": [{"text": "Tidy up", "done": False}]}},
    ]}


def store_pages():
    """The store's own page check (sessions/pages.py), loaded by its path."""
    modules = {}
    for name in ("screen", "pages"):
        spec = importlib.util.spec_from_file_location(f"store_{name}", os.path.join(ROOT, "sessions", f"{name}.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[name] = module
    return modules["pages"], modules["screen"].Screen(STORE_KEEPS)


class Guide(unittest.TestCase):
    """prompts/page-guide.md says when to use each widget kind the store knows, and states each rule the check names."""

    def setUp(self):
        with open(GUIDE, encoding="utf-8") as handle:
            self.text = handle.read()

    def test_it_says_when_to_use_every_widget_kind_the_store_knows(self):
        pages, _screen = store_pages()
        table = [line for line in self.text.splitlines() if line.startswith("| ")]
        for kind in pages.KINDS:
            with self.subTest(kind=kind):
                self.assertTrue(any(re.search(rf"\| `{kind}`", line) for line in table), f"no row of the guide's table says when to use `{kind}`")

    def test_it_states_each_rule_the_check_names(self):
        for rule in pagefile.RULES:
            self.assertIn(f"### {rule}", self.text, rule)
        for words in ("Empty when", "Lead with what changed", "72 cells", "names things as people do", "Pictures go on a page only when"):
            self.assertIn(words, self.text)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, pagefile.PAGE_GUIDE)), "the refusal's pointer is this file")

    def test_its_size_classes_are_the_desktops(self):
        with open(os.path.join(ROOT, "deskview", "static", "pages.css"), encoding="utf-8") as handle:
            css = handle.read()
        self.assertIn("grid-template-columns: repeat(12,", css)
        spans = {"standard": (4, 1)}
        for size, rule in re.findall(r"\.w\.(compact|wide|tall|large) \{([^}]*)\}", css.split("\n.layout-column")[0]):
            columns = re.search(r"grid-column: span (\d+)", rule)
            rows = re.search(r"grid-row: span (\d+)", rule)
            spans[size] = (int(columns.group(1)) if columns else 4, int(rows.group(1)) if rows else 1)
        self.assertEqual({size: c * r for size, (c, r) in spans.items()}, pagefile.SIZE_AREA)
        self.assertEqual(pagefile.GRID_COLUMNS, 12)


class Lint(unittest.TestCase):
    """`pagefile.lint` names every rule a page breaks, and none of a good one."""

    def test_both_pages_are_ones_the_store_itself_would_save(self):
        pages, screen = store_pages()
        for page in (GOOD, BAD):
            pages.check_declaration(page, screen)

    def test_a_good_page_keeps_every_rule(self):
        self.assertEqual(pagefile.lint(GOOD), [])

    def test_a_bad_page_is_refused_naming_every_rule(self):
        found = {f["rule"]: f for f in pagefile.lint(BAD)}
        self.assertEqual(list(found), list(pagefile.RULES))
        self.assertEqual(found["one-screen"]["where"], ["area 96"])
        self.assertEqual(found["numbers-as-widgets"]["where"], ["widget figures: 4 of 5 lines are a label and a number"])
        self.assertEqual(found["empty-state"]["where"], ["widget merged"])
        self.assertEqual(found["names-not-ids"]["where"], ["widget run title: 'ses_a5cq2eefatjb36e6c15s2pkafh'",
                                                           "widget run text: '3ff8c7fe306435f8'"])
        for finding in found.values():
            self.assertTrue(finding["why"])

    def test_one_screen_counts_only_a_grid(self):
        self.assertEqual(pagefile.lint({**GOOD, "widgets": GOOD["widgets"] + [dict(GOOD["widgets"][2], id=f"l{n}") for n in range(3)]})[0]["rule"],
                         "one-screen", "16 + 3 + 8 + 16 + 4 + 4 + 48 = 99 cells")
        self.assertEqual([f["rule"] for f in pagefile.lint({**BAD, "layout": "document"})], ["numbers-as-widgets", "empty-state", "names-not-ids"])
        exactly = {"title": "Full", "widgets": [{"id": f"w{n}", "kind": "note", "title": "W", "size": "standard", "options": {"text": "x"}}
                                                 for n in range(18)]}
        self.assertEqual(pagefile.lint(exactly), [], "72 cells is one screen")
        exactly["widgets"].append({"id": "w18", "kind": "note", "title": "W", "size": "compact", "options": {"text": "x"}})
        self.assertEqual([f["rule"] for f in pagefile.lint(exactly)], ["one-screen"])

    def test_a_note_of_prose_with_a_figure_or_two_is_a_note(self):
        for text in ("Merged: 12\nOpen: 4\nThree stalled on the same rule, and the fix is in review.",
                     "We merged 12 pull requests this week; 4 are open.\nStep 1: land the fix.\nStep 2: watch the queue.",
                     "Merged: {{merged}}\nOpen: {{open}}\nStuck: {{stuck}}"):
            with self.subTest(text=text):
                self.assertEqual(pagefile.lint({"title": "T", "widgets": [{"id": "n", "kind": "note", "title": "N", "options": {"text": text}}]}), [])

    def test_empty_when_is_a_sentence_of_the_hint(self):
        widget = dict(GOOD["widgets"][0])
        for hint, rules in (("Empty when nothing merged.", []), ("Merged in 7 days. Empty when nothing merged.", []),
                            ("Merged in 7 days; empty when nothing merged", ["empty-state"]), ("Merged in 7 days", ["empty-state"]), (None, ["empty-state"])):
            with self.subTest(hint=hint):
                w = {k: v for k, v in dict(widget, hint=hint).items() if v is not None}
                self.assertEqual([f["rule"] for f in pagefile.lint({"title": "T", "widgets": [w]})], rules)

    def test_empty_when_says_why(self):
        """"Empty when" alone, or with nothing but stops after it, gives no reason: refused like no hint."""
        widget = dict(GOOD["widgets"][0])
        for hint in ("Empty when", "Empty when.", "Merged in 7 days. Empty when.", "Empty when ...", "Merged in 7 days. Empty when  "):
            with self.subTest(hint=hint):
                self.assertEqual([f["rule"] for f in pagefile.lint({"title": "T", "widgets": [dict(widget, hint=hint)]})], ["empty-state"])

    def test_ids_are_found_in_every_word_a_person_reads_and_not_in_paths_or_links(self):
        uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
        page = {"title": "T", "about": f"About {uuid}", "widgets": [
            {"id": "c", "kind": "checklist", "title": "C", "options": {"items": [{"text": "Run 46837631925 failed", "done": False}]}},
            {"id": "b", "kind": "board", "title": "B", "options": {"lanes": [{"name": "Doing", "cards": [{"text": "Fix", "who": "GS-126"}]}]}},
            {"id": "t", "kind": "table", "title": "T", "options": {"columns": ["Page"], "rows": [["pg_0123456789abcdefghjkmnpqrs"]]}},
            {"id": "e", "kind": "embed", "title": "Plan", "options": {"page": "pg_0123456789abcdefghjkmnpqrs"}},
            {"id": "m", "kind": "timeline", "title": "M", "options": {"moments": [{"at": "2026-12-01", "title": "Merged", "link": "https://example.com/3ff8c7fe306435f8"}]}},
        ]}
        found = pagefile.lint(page)
        self.assertEqual([f["rule"] for f in found], ["names-not-ids"])
        self.assertEqual(found[0]["where"], [f"page about: {uuid!r}", "widget c items.text: '46837631925'", "widget b lanes.cards.who: 'GS-126'",
                                             "widget t rows: 'pg_0123456789abcdefghjkmnpqrs'"])
        self.assertEqual(pagefile.lint({"title": "Write the page guide", "widgets": []}), [], "a ticket's key beside its title stays")

    def test_what_is_not_shaped_as_a_page_is_left_to_the_store(self):
        for page in (None, [], {"widgets": None}, {"widgets": [None, 3, {"id": "x"}]}):
            self.assertEqual(pagefile.lint(page), [])

    def test_a_size_that_is_not_a_name_is_left_to_the_store(self):
        """A list or object given as a widget's size is the store's to refuse (sessions/pages.py check_widget,
        `widget_<id>_size_not_valid`); the lint counts it as the default size rather than failing."""
        for size in (["wide"], {"large": True}, 3, None):
            with self.subTest(size=size):
                page = {"title": "T", "widgets": [{"id": "n", "kind": "note", "title": "N", "size": size, "options": {"text": "x"}}]}
                self.assertEqual(pagefile.lint(page), [])
        crowded = {"title": "T", "widgets": [{"id": f"n{i}", "kind": "note", "title": "N", "size": ["large"], "options": {"text": "x"}}
                                             for i in range(19)]}
        self.assertEqual([f["rule"] for f in pagefile.lint(crowded)], ["one-screen"], "19 widgets at the default 4 cells: 76")


class Tools(unittest.TestCase):
    """`page_make` and `page_edit` send a good page and refuse the bad one, naming every rule and the guide, before the broker."""

    PAGE = "pg_0123456789abcdefghjkmnpqrs"

    def setUp(self):
        self.broker = Broker(self)
        folder = mkdtemp()
        previous = os.environ.get("GHOSTS_GRANT_FILE")
        os.environ["GHOSTS_GRANT_FILE"] = os.path.join(folder, "grant.json")
        self.addCleanup(lambda: os.environ.pop("GHOSTS_GRANT_FILE") if previous is None else os.environ.__setitem__("GHOSTS_GRANT_FILE", previous))
        self.grant = {"grant": GRANT, "url": self.broker.url, "expires_at": 1, "anchor": "github:1#7"}

    def call(self, name, arguments):
        return ghosts_mcp.tool_call(self.grant, name, arguments, sleep=lambda s: None)

    def arguments(self, name, page):
        if name == "page_make":
            return {"name": "review-week", "key": "make-1", "why": "First cut", **page}
        return {"page": self.PAGE, "key": "edit-1", "base": 3, "why": "Lead with what changed", **page}

    def test_a_good_page_is_sent(self):
        for name in ("page_make", "page_edit"):
            with self.subTest(tool=name):
                self.broker.answers.append((200, {"status": "saved", "version": 1 if name == "page_make" else 4, "page_id": self.PAGE}))
                failed, text = self.call(name, self.arguments(name, GOOD))
                self.assertFalse(failed, text)
                self.assertEqual(json.loads(self.broker.seen[-1]["body"])["widgets"], GOOD["widgets"], "sent as the ghost wrote it")
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/session/page", "/v1/session/page"])

    def test_a_bad_page_is_refused_naming_every_rule_and_the_guide(self):
        for name in ("page_make", "page_edit"):
            with self.subTest(tool=name):
                failed, text = self.call(name, self.arguments(name, BAD))
                self.assertTrue(failed)
                said = json.loads(text)
                self.assertEqual([r["rule"] for r in said["rules"]], ["one-screen", "numbers-as-widgets", "empty-state", "names-not-ids"])
                for rule in pagefile.RULES:
                    self.assertIn(rule, said["refused"])
                self.assertIn("nothing was saved", said["refused"])
                self.assertEqual(said["guide"], "prompts/page-guide.md")
                self.assertIn("prompts/page-guide.md", said["note"])
                result = ghosts_mcp.call_result(name, failed, text)
                self.assertTrue(result["isError"])
        self.assertEqual(self.broker.seen, [], "a refused page never reaches the broker")

    def test_a_bare_empty_when_is_refused_by_both_tools(self):
        page = {**GOOD, "widgets": [dict(GOOD["widgets"][0], hint="Empty when.")] + GOOD["widgets"][1:]}
        for name in ("page_make", "page_edit"):
            with self.subTest(tool=name):
                failed, text = self.call(name, self.arguments(name, page))
                self.assertTrue(failed)
                said = json.loads(text)
                self.assertEqual([(r["rule"], r["where"]) for r in said["rules"]], [("empty-state", ["widget merged"])])
                self.assertEqual(said["guide"], "prompts/page-guide.md")
        self.assertEqual(self.broker.seen, [], "neither reached the broker")

    def test_a_malformed_size_reaches_the_broker_to_be_refused_there(self):
        """The lint does not crash on a size that is a list: the save goes on to the broker, whose store refuses it.
        The real store's check raises `widget_merged_size_not_valid` (shown here), and its writers' port answers an
        Invalid as 400 {"error": {"code": "bad_request", "message": <reason>}} (sessions/sessions.py:11671-11672,
        sessions/pages.py:1360 `_error`): the stand-in answers exactly that."""
        page = {**GOOD, "widgets": [dict(GOOD["widgets"][0], size=["wide"])] + GOOD["widgets"][1:]}
        pages, screen = store_pages()
        with self.assertRaises(pages.Invalid) as refused:
            pages.check_declaration(page, screen)
        self.assertEqual(refused.exception.reason, "widget_merged_size_not_valid")
        for name in ("page_make", "page_edit"):
            with self.subTest(tool=name):
                self.broker.answers.append((400, {"error": {"code": "bad_request", "message": refused.exception.reason}}))
                failed, text = self.call(name, self.arguments(name, page))
                self.assertTrue(failed)
                self.assertEqual(json.loads(text)["refused"], "widget_merged_size_not_valid")
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/session/page", "/v1/session/page"])

    def test_one_broken_rule_is_named_alone(self):
        page = {**GOOD, "widgets": [dict(GOOD["widgets"][0], hint="Pull requests merged in 7 days")] + GOOD["widgets"][1:]}
        failed, text = self.call("page_edit", self.arguments("page_edit", page))
        self.assertTrue(failed)
        said = json.loads(text)
        self.assertEqual([(r["rule"], r["where"]) for r in said["rules"]], [("empty-state", ["widget merged"])])
        self.assertEqual(self.broker.seen, [])

    def test_a_fork_copies_its_page_as_it_is(self):
        self.broker.answers += [(200, {"declaration": {"title": "Review week", "widgets": BAD["widgets"]}}),
                                (200, {"status": "saved", "version": 1, "page_id": self.PAGE})]
        failed, text = self.call("page_fork", {"page": self.PAGE, "name": "review-copy", "title": "Review copy", "key": "fork-1"})
        self.assertFalse(failed, text)
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/session/page/get", "/v1/session/page"])

    def test_the_tools_say_the_guide_before_a_save(self):
        tools = {t["name"]: t for t in ghosts_mcp.PAGE_TOOLS}
        for name in ("page_make", "page_edit"):
            self.assertIn("prompts/page-guide.md", tools[name]["description"])
            self.assertIn("Empty when", tools[name]["description"])


if __name__ == "__main__":
    unittest.main()
