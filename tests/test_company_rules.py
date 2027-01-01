"""The company's rules (company-rules.yml; agentlib/companyrules.py;
docs/company-rules.md): the file holds its shape, every coordinator memory
file is sorted, and the tick, the ghosts' work runs and the lead load it.

Until 2026-12-16 these rules lived only in the coordinator's Claude Code
memory on the owner's workstation, and the lab, VECTOR and the lead never
read them (Dossier "Moving the owner off the coordinator chat", ticket 9).
If one of these readers stops reading the file, a test here fails."""

import os
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import companyrules, config, miniyaml, prompts  # noqa: E402


def the_file() -> dict:
    with open(os.path.join(ROOT, companyrules.FILE), encoding="utf-8") as handle:
        return miniyaml.loads(handle.read())


HAS_RULES = os.path.exists(os.path.join(ROOT, companyrules.FILE))
needs_rules = unittest.skipUnless(HAS_RULES, "this business keeps no company rules")


def rule(**changes) -> dict:
    base = {"kind": "rule", "area": "security", "for": ["lead", "vector"], "rule": "Never use the owner's sign-in for a test.",
            "why": "His login was used to prove a route.", "date": "2026-11-30", "source": "the owner, 2026-11-30"}
    base.update(changes)
    return base


@needs_rules
class TheFile(unittest.TestCase):
    def test_every_rule_is_whole(self):
        data = the_file()
        entries, errors = companyrules.check(data)
        self.assertEqual(errors, [])
        self.assertEqual(len(entries), len(data["rules"]), "none left out")
        for audience in companyrules.AUDIENCES:
            self.assertTrue(companyrules.for_audience(entries, audience), f"rules for {audience}")
        self.assertEqual(len(companyrules.for_audience(entries, "vector")), len(entries), "VECTOR's page carries every rule")

    def test_every_memory_file_is_sorted_and_each_rule_or_decision_has_an_entry(self):
        data = the_file()
        index, errors = companyrules.memory_index(data)
        self.assertEqual(errors, [])
        entries, _ = companyrules.check(data)
        cited = {e["memory"] for e in entries if "memory" in e}
        for stem in cited:
            self.assertIn(stem, index, f"{stem}: a rule's memory file is in the index")
            self.assertIn(index[stem][0], "ab", f"{stem}: only a rule or a decision is an entry; facts stay on the company's page")
        for stem, (category, _) in index.items():
            if category in "ab":
                self.assertIn(stem, cited, f"{stem}: sorted as a {companyrules.CATEGORIES[category]} but no entry carries it")

    def test_no_private_contact_details_in_the_file(self):
        """Private facts (the owner's addresses, his lab's addresses) are on the company's page, never here."""
        with open(os.path.join(ROOT, companyrules.FILE), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIsNone(re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", text), "an e-mail address")
        self.assertIsNone(re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text), "an IP address")

    def test_only_a_builder_changes_it(self):
        from agentlib import controlpaths
        self.assertTrue(controlpaths.control_closed(companyrules.FILE), "the rules ghosts work under are never a ghost's own edit")


class TheShape(unittest.TestCase):
    def test_each_field_is_checked(self):
        for changes, words in (({"kind": "maybe"}, "kind is one of"), ({"area": "misc"}, "area is one of"),
                               ({"for": ["owner"]}, "for is a list"), ({"for": []}, "for is a list"), ({"for": ["lead", "lead"]}, "for is a list"),
                               ({"date": "30 Nov"}, "date is"), ({"memory": "Not A Stem"}, "memory is"), ({"rule": "short"}, "rule"),
                               ({"extra": 1}, "needs")):
            with self.subTest(changes=changes):
                entries, errors = companyrules.check({"schema": 1, "rules": {"CR-1": rule(**changes)}})
                self.assertEqual(entries, [], "left out, never half used")
                self.assertTrue(errors and words in errors[0], errors)
        self.assertEqual(companyrules.check({"rules": {}})[1], ["the rules need `schema: 1` and a `rules:` mapping"])
        self.assertIn("an id is CR-<n>", companyrules.check({"schema": 1, "rules": {"R1": rule()}})[1][0])

    def test_by_number_and_for_each_reader(self):
        entries, _ = companyrules.check({"schema": 1, "rules": {"CR-10": rule(), "CR-2": rule(**{"for": ["vector", "ghosts"]})}})
        self.assertEqual([e["id"] for e in entries], ["CR-2", "CR-10"])
        self.assertEqual([e["id"] for e in companyrules.for_audience(entries, "lead")], ["CR-10"])
        text = companyrules.prompt_text(entries, "ghosts")
        self.assertIn("CR-2 (rule, security, 2026-11-30): Never use the owner's sign-in for a test. Why: His login was used", text)
        self.assertNotIn("CR-10", text)
        self.assertIn("stays the founders' whatever a rule says", text, "a rule never widens what the reader may do")
        self.assertIn("the stricter one holds until a founder settles it", text, "two rules that disagree on security")
        self.assertEqual(companyrules.prompt_text(entries, "nobody"), "")
        self.assertEqual(companyrules.entries_of([dict(e) for e in entries]), entries, "what the feed carries is read back whole")
        self.assertEqual(companyrules.entries_of([{"id": "CR-1", "rule": "x"}, "nope"]), [])
        self.assertEqual(companyrules.entries_of(None), [])

    def test_drift_finds_new_changed_and_gone_memory_files(self):
        with tempfile.TemporaryDirectory() as memory:
            for name, text in (("kept.md", "same"), ("edited.md", "now"), ("added.md", "new"), ("MEMORY.md", "the index")):
                with open(os.path.join(memory, name), "w", encoding="utf-8") as handle:
                    handle.write(text)
            index = {"kept": ("a", companyrules.digest(os.path.join(memory, "kept.md"))), "edited": ("b", "0" * 12), "removed": ("d", "1" * 12)}
            self.assertEqual(companyrules.drift(memory, index), {"new": ["added"], "changed": ["edited"], "gone": ["removed"]})


class TheReaders(unittest.TestCase):
    @needs_rules
    def test_the_tick_hands_every_rule_to_the_lead(self):
        """The feed's `rules` (mirror only) carries this checkout's every rule."""
        from agentlib import feed
        built = feed._Feed.__new__(feed._Feed)
        built.warnings = []
        carried = built.rules()
        entries, _ = companyrules.check(the_file())
        self.assertEqual(carried, entries, "the tick reads company-rules.yml whole")
        self.assertEqual(built.warnings, [])
        self.assertIn("rules", feed.MIRROR_ONLY, "only the lead reads it: the Status issue leaves it out when long")

    def test_a_broken_file_is_a_warning_never_half_read(self):
        from agentlib import feed
        built = feed._Feed.__new__(feed._Feed)
        built.warnings = []
        with tempfile.TemporaryDirectory() as root, mock.patch.object(config, "repo_root", lambda: root):
            self.assertIsNone(built.rules(), "a business with no rules")
            with open(os.path.join(root, companyrules.FILE), "w", encoding="utf-8") as handle:
                handle.write('schema: 1\nrules:\n  CR-1:\n    kind: rule\n    area: security\n    for: [lead]\n'
                             '    rule: "Never use the owner\'s sign-in for a test."\n    why: "His login was used."\n'
                             '    date: "2026-11-30"\n    source: "the owner"\n  CR-2:\n    rule: "short"\n')
            (only,) = built.rules()
            self.assertEqual(only["id"], "CR-1")
            self.assertTrue(any("CR-2" in w and "left out" in w for w in built.warnings), built.warnings)
            with open(os.path.join(root, companyrules.FILE), "w", encoding="utf-8") as handle:
                handle.write("schema: 1\nrules:\n\tCR-1: x\n")
            self.assertIsNone(built.rules())
            self.assertTrue(any("is not read" in w for w in built.warnings))

    @needs_rules
    def test_every_ghost_work_run_carries_the_rules_for_ghosts(self):
        entries, _ = companyrules.check(the_file())
        text = prompts.company_rules()
        mine = companyrules.for_audience(entries, "ghosts")
        self.assertTrue(mine)
        for entry in mine:
            self.assertIn(f"- {entry['id']} (", text)
        for entry in entries:
            if "ghosts" not in entry["for"]:
                self.assertNotIn(f"- {entry['id']} (", text)
        with open(os.path.join(ROOT, "scripts", "work.py"), encoding="utf-8") as handle:
            work = handle.read()
        self.assertEqual(work.count("prompts.house_rules() + prompts.company_rules()"), work.count("prompts.house_rules()"),
                         "each work run that loads the house rules loads the company's rules beside them")
        self.assertGreaterEqual(work.count("prompts.company_rules()"), 4, "new work, fix, parked, rebase and review rounds")

    def test_the_file_reaches_the_feed_and_the_ghosts_in_any_business(self):
        """The same, on a file of this test's own: a business's copy keeps none."""
        from agentlib import feed
        with tempfile.TemporaryDirectory() as root, mock.patch.object(config, "repo_root", lambda: root), mock.patch.object(prompts, "repo_root", lambda: root):
            self.assertEqual(prompts.company_rules(), "", "no file, no section")
            with open(os.path.join(root, companyrules.FILE), "w", encoding="utf-8") as handle:
                handle.write(ONE_RULE.replace("for: [lead]", "for: [lead, ghosts]"))
            built = feed._Feed.__new__(feed._Feed)
            built.warnings = []
            self.assertEqual([e["id"] for e in built.rules()], ["CR-1"])
            self.assertIn("- CR-1 (rule, security, 2026-11-30): Never use the owner's sign-in for a test.", prompts.company_rules())

    def test_the_lead_image_carries_the_reader(self):
        with open(os.path.join(ROOT, "lead", "Dockerfile"), encoding="utf-8") as handle:
            self.assertIn("COPY scripts/agentlib/companyrules.py /app/agentlib/companyrules.py", handle.read())


ONE_RULE = ('schema: 1\nrules:\n  CR-1:\n    kind: rule\n    area: security\n    for: [lead]\n'
            '    rule: "Never use the owner\'s sign-in for a test."\n    why: "His login was used."\n'
            '    date: "2026-11-30"\n    source: "the owner"\n    memory: kept\n')


class KeepingInStep(unittest.TestCase):
    """scripts/memory_rules_sync.py: a memory file added or changed since the
    rules were brought in step is proposed into them, once, by its name and
    hash, never its words."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("memory_rules_sync", os.path.join(ROOT, "scripts", "memory_rules_sync.py"))
        self.sync = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.sync)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.memory = os.path.join(self.dir.name, "memory")
        os.mkdir(self.memory)
        for name, text in (("kept.md", "a rule"), ("added.md", "a new rule with a private fact: 555-0100")):
            with open(os.path.join(self.memory, name), "w", encoding="utf-8") as handle:
                handle.write(text)
        self.rules = os.path.join(self.dir.name, companyrules.FILE)
        with open(self.rules, "w", encoding="utf-8") as handle:
            handle.write(ONE_RULE + f'memory:\n  kept: "a {companyrules.digest(os.path.join(self.memory, "kept.md"))}"\n'
                         '  removed: "d 000000000000"\n')
        self.calls = []

    def fake_mcp(self):
        test = self

        class Fake:
            def call(self, tool, arguments):
                test.calls.append((tool, arguments))
                return {"status": "accepted"}

            def close(self):
                pass
        return Fake()

    def test_in_step_files_nothing(self):
        os.remove(os.path.join(self.memory, "added.md"))
        with open(self.rules, "w", encoding="utf-8") as handle:
            handle.write(ONE_RULE + f'memory:\n  kept: "a {companyrules.digest(os.path.join(self.memory, "kept.md"))}"\n')
        self.assertEqual(self.sync.main(["--memory", self.memory, "--rules", self.rules, "--propose", "bromigos"], mcp_factory=self.fake_mcp), 0)
        self.assertEqual(self.calls, [])

    def test_drift_is_proposed_once_each_by_name_and_hash(self):
        code = self.sync.main(["--memory", self.memory, "--rules", self.rules, "--propose", "bromigos"], mcp_factory=self.fake_mcp)
        self.assertEqual(code, 3)
        self.assertEqual([(tool, a["company"], a["key"].split(":")[1]) for tool, a in self.calls],
                         [("propose_ticket", "bromigos", "added"), ("propose_ticket", "bromigos", "removed")])
        added = self.calls[0][1]
        self.assertEqual(added["key"], f"memory-rules:added:{companyrules.digest(os.path.join(self.memory, 'added.md'))}", "the same file again is the same write")
        self.assertNotIn("555-0100", json_of(self.calls), "never the memory's words")
        self.assertEqual(added["size"], "small")
        self.assertLessEqual(len(added["title"]), 120)
        self.assertIn("company-rules.yml's `memory:` lists added", added["done_when"])

    @needs_rules
    def test_vectors_pages_hold_every_entry_once_and_each_is_short_enough_to_read(self):
        """2026-12-16: one page of every rule was 186,000 characters; VECTOR's software keeps 100,000 of an answer and shows
        1,500 of a longer one, so VECTOR could have read none of them. A topic that outgrows PAGE_CHARS fails here: split it
        in PAGE_TOPICS."""
        entries, _ = companyrules.check(the_file())
        topics = self.sync.topic_pages(entries)
        index = self.sync.index_page(entries, {name: "pg_" + "a" * 26 for name in topics})
        whole = "".join(json_of(page) for page in topics.values())
        for entry in entries:
            self.assertEqual(whole.count(f"<h4>{entry['id']} &middot;"), 1, entry["id"])
            self.assertEqual(json_of(index).count(f"<li>{entry['id']}: "), 1, entry["id"])
        self.assertLessEqual(self.sync.PAGE_CHARS * 2, self.sync.READER_CHARS, "well under: room for what the answer adds")
        for name, page in {**topics, "the index": index}.items():
            self.assertLessEqual(len(json_of(page)), self.sync.PAGE_CHARS, f"{name}: split it in PAGE_TOPICS")
            self.assertLessEqual(len(page["widgets"]), 24, "the store's widgets a page")
            self.assertLessEqual(len(page["widgets"][0]["options"]["text"]), 4000, "the store's note")
            for widget in page["widgets"][1:]:
                self.assertLessEqual(len(widget["options"]["html"].encode("utf-8")), 64 * 1024, "the store's HTML a widget")

    def test_every_area_is_on_one_topics_page(self):
        areas = [area for _key, _words, mine in self.sync.PAGE_TOPICS for area in mine]
        self.assertEqual(sorted(areas), sorted(companyrules.AREAS), "a new area has a page, and only one")

    def test_the_topics_are_saved_before_the_index_that_names_them(self):
        entries, _ = companyrules.check({"schema": 1, "rules": {"CR-1": rule()}})
        saved = []

        class Store:
            def call(self, tool, arguments):
                saved.append((tool, arguments))
                name = arguments["page"].get("name")
                return {"status": "saved", "version": 1, "page_id": f"pg_{name}" if name else arguments["page"]["page"]}
        said = self.sync.save_pages(Store(), "acme", "pg_index", entries, now=0)
        self.assertEqual({tool for tool, _ in saved}, {"save_page"})
        self.assertEqual(len(said), len(self.sync.PAGE_TOPICS) + 1)
        last = saved[-1][1]
        self.assertEqual(last["page"]["page"], "pg_index")
        for _tool, arguments in saved[:-1]:
            self.assertIn(f"page pg_{arguments['page']['name']}", json_of(last["page"]), "the index names its id")
        keys = [arguments["key"] for _tool, arguments in saved]
        self.assertEqual(len(set(keys)), len(keys))
        self.assertTrue(all(re.fullmatch(r"[A-Za-z0-9._:/-]{8,120}", key) for key in keys), keys)

    def test_one_refused_ticket_never_holds_back_the_others(self):
        fake = self.fake_mcp()

        def call(tool, arguments):
            self.calls.append(arguments["key"].split(":")[1])
            if self.calls == ["added"]:
                raise RuntimeError("refused")
            return {"status": "accepted"}
        fake.call = call
        self.assertEqual(self.sync.main(["--memory", self.memory, "--rules", self.rules, "--propose", "acme"], mcp_factory=lambda: fake), 1)
        self.assertEqual(self.calls, ["added", "removed"])

    def test_without_propose_it_only_says(self):
        self.assertEqual(self.sync.main(["--memory", self.memory, "--rules", self.rules], mcp_factory=self.fake_mcp), 3)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.sync.main(["--rules", self.rules], mcp_factory=self.fake_mcp), 2, "no memory folder")


def json_of(value) -> str:
    import json
    return json.dumps(value)


if __name__ == "__main__":
    unittest.main()
