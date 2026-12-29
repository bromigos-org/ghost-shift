"""Grooming does not hand a ghost a ticket it cannot finish (ticket 1243;
docs/lead.md, "What a ghost cannot finish"). On 3 Dec 2026, 46 tickets were
blocked, 20 and more of them "the agent said it cannot be done honestly as
asked", each after a run. The texts here are paraphrased from those tickets:
a "Done when" that runs bromigOS's `bromigos` command in an agents ticket
(control#1310, #1265), and a ticket whose filer says no ghost can take it, or
that says it is a builder's (control#1286, #1309, #1234)."""

import unittest
from unittest import mock

import fake_github as fx

from agentlib import clitools, config, groom, preflight, ticketstyle, trackeritems

import test_groom as tg
import test_plane as tp

# A business's docs/cli.md section, as grooming reads it (agentlib/clitools.py;
# this business's own page is checked in tests/test_this_business.py).
PAGE = """# Commands

## Which command runs what here

| Command | Owned by | Its script here |
|---|---|---|
| `bromigos` (every command) | bromigOS | none of its own |
| `bromigos shift doctor` | bromigOS | `python3 scripts/doctor.py local` |

## Exit codes
"""
TABLE = clitools.parse(PAGE)
CLEAN_UP = "Done when: an operator running the clean-up command. Check: `bromigos agents clean-up`. Pass: stale entries are pruned."
DOCTOR = "Done when: a user running the shift doctor command. Check: `bromigos shift doctor`. Pass: it lists the model each role resolves to."
NOT_READY = ("<p>Files: agents: prompts/; projects.yml Ghost-ready: no, because it touches paths closed to ghosts (prompts/). "
             "Source: the coordinator's report.</p>")


def ticket(done: str, repo: str = "app", extra: str = "") -> str:
    return tg.GOOD.replace("Repository: app.", f"Repository: {repo}.").replace(
        "Done when: a test reads a file without a final newline and gets every line.", done) + extra


def fields(html: str) -> dict:
    return groom.parse_text("Stop the parser from dropping a file's last line", html)


class Commands(unittest.TestCase):
    def test_another_repositorys_command_is_found_in_the_done_when(self):
        found = groom.other_repo_commands(fields(ticket(CLEAN_UP, "agents")), "agents", "agents", TABLE)
        self.assertEqual(found, [{"command": "bromigos agents clean-up", "owner": "bromigOS", "run": ""}])
        self.assertEqual(groom.other_repo_commands(fields(ticket(CLEAN_UP, "bromigOS")), "bromigOS", "agents", TABLE), [], "its own repository's command")
        self.assertEqual(groom.other_repo_commands(fields(tg.GOOD), "app", "agents", TABLE), [], "a normal ticket")
        options = groom.other_repo_commands(fields(ticket("Done when: the owner logs in. Check: `bromigos ghosts list --owner`.")), "app", "agents", TABLE)
        self.assertEqual([f["command"] for f in options], ["bromigos ghosts list --owner"])
        self.assertEqual(groom.other_repo_commands(fields(ticket("Done when: the bromigos-org page lists it, and a test checks it.")), "app", "agents", TABLE),
                         [], "the organisation's name is no command")

    def test_the_filer_is_told_what_is_missing(self):
        found = groom.other_repo_commands(fields(ticket(CLEAN_UP, "agents")), "agents", "agents", TABLE)
        words = groom.other_repo_words(found, "agents")
        self.assertTrue(words.startswith("Its Done-when runs `bromigos agents clean-up`, which belongs to bromigOS; rewrite it to this repository's own "
                                         "entry point (e.g. the script the CLI calls), or file it in bromigOS."), words)

    def test_a_command_whose_script_is_here_is_rewritten(self):
        found = groom.other_repo_commands(fields(ticket(DOCTOR, "agents")), "agents", "agents", TABLE)
        self.assertEqual(found, [{"command": "bromigos shift doctor", "owner": "bromigOS", "run": "python3 scripts/doctor.py local"}])
        self.assertEqual(groom.other_repo_commands(fields(ticket(DOCTOR)), "app", "agents", TABLE)[0]["run"], "",
                         "the doctor's script is the control repository's, not app's")
        text = groom.rewrite_commands(f"Intro.\n\n{DOCTOR}", found, "ACME-21", "Wire up the shift doctor command")
        self.assertIn("Check: `python3 scripts/doctor.py local`.", text)
        self.assertNotIn("Check: `bromigos shift doctor`", text)
        self.assertIn("filed for bromigOS as its own item (\"Wire up the shift doctor command\"), from ACME-21.", text)

    def test_the_wiring_item_keeps_where_it_came_from(self):
        html = ticket(DOCTOR, "agents", "<h3>Who raised it</h3><p>The coordinator, from the report on agent fleets.</p>")
        found = groom.other_repo_commands(fields(html), "agents", "agents", TABLE)
        made = groom.wiring_item(dict(tg.row(), ref="ACME-21", project="ACME"), fields(html), found, "agents")
        self.assertEqual((made["key"], made["labels"], made["project"]), (f"cliwire/{tp.uid(21)}/bromigOS", ["repo:bromigOS"], "ACME"))
        self.assertIn("Filed by the lead from ACME-21", made["text"])
        self.assertIn("in Plane, raised by The coordinator, from the report on agent fleets.", made["text"])
        self.assertIn("typing `bromigos shift doctor` runs agents's `python3 scripts/doctor.py local`", made["text"])
        back = groom.parse_text(made["title"], made["text"])
        self.assertEqual(ticketstyle.check({k: back.get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}), [],
                         "it is groomed like any item: it meets the standard")
        self.assertEqual(groom.other_repo_commands(back, "bromigOS", "agents", TABLE), [], "in bromigOS the command is its own")
        self.assertIsNone(groom.wiring_item(dict(tg.row(), ref="ACME-21", project="ACME"), fields(html), [dict(found[0], run="")], "agents"))

    def test_the_table_is_read_from_the_page(self):
        self.assertEqual((TABLE.tools, TABLE.entries), ({"bromigos": "bromigOS"}, (("bromigos shift doctor", "control", "python3 scripts/doctor.py local"),)))
        self.assertEqual(clitools.entry("bromigos shift doctor --json", TABLE)[2], "python3 scripts/doctor.py local --json", "its own further words carried")
        self.assertIsNone(clitools.entry("bromigos shift", TABLE))
        empty = clitools.parse("# Commands\n\n| `bromigos run` | bromigOS | `python3 x.py` |\n")
        self.assertEqual((empty.tools, empty.entries), ({}, ()), "only the section's rows")
        self.assertEqual(groom.other_repo_commands(fields(ticket(CLEAN_UP, "agents")), "agents", "agents", clitools.Table()), [],
                         "a business with no such page holds nothing")


class Builders(unittest.TestCase):
    def test_the_filers_own_word_or_a_builders_phrase_sends_it_to_a_builder(self):
        self.assertIn("not ghost-ready (it touches paths closed to ghosts (prompts/))", groom.builder_why(fields(tg.GOOD + NOT_READY), "agents", "agents"))
        gated = ("<p>Files: agents: scripts/work.py; .github/workflows/ Ghost-ready: no, because it touches paths closed to ghosts (.github/) and it "
                 "touches gated paths: ghosts may author them only once a person adds the agent-may-edit line, and a person merges.</p>")
        self.assertIn("not ghost-ready", groom.builder_why(fields(tg.GOOD + gated), "app", "agents"), "in any repository")
        said = "<p>Gated and closed files (sizecheck.py is closed, sizeplan.py and planner.py gated): a builder's.</p>"
        self.assertEqual(groom.builder_why(fields(tg.GOOD + said), "agents", "agents"), "its own text says it is a builder's")
        workstation = "<p>The file is on the owner's workstation only: this is a builder's, not a ghost's.</p>"      # memory_rules_sync.py's own words
        self.assertEqual(groom.builder_why(fields(tg.GOOD + workstation), "agents", "agents"), "its own text says it is a builder's")
        self.assertEqual(groom.builder_why(fields(tg.GOOD + "<p>This needs a builder with the lab's keys.</p>"), "app", "agents"),
                         "its own text says it is a builder's")

    def test_what_is_not_a_builders(self):
        for extra in ("", "<p>Files: agents: schedules/ Ghost-ready: yes.</p>",
                      "<p>Not in scope: the held-out check itself (its own ticket, a builder's).</p>",
                      "<p>Not in scope: closing the old issues (a one-time pass that needs a builder).</p>",
                      "<p>Being built by the Pages builder after the page rights change.</p>",
                      "<p>It reads scripts/agentlib/sizecheck.py's ledger.</p>"):
            self.assertEqual(groom.builder_why(fields(tg.GOOD + extra), "agents", "agents"), "", extra)

    def test_a_workflow_folder_or_the_shared_brief_in_the_control_repository(self):
        for named, what in (("the workflows in .github/workflows/", "`.github/workflows/`"),
                            ("the brief in prompts/house-rules.md", "`prompts/house-rules.md`"), ("the forms in .github/", "`.github/`"),
                            ("the bots in .github/bots/", "`.github/bots/`")):
            f = fields(tg.GOOD + f"<p>It changes {named}.</p>")
            wait = groom.file_wait(f["plain"], "agents", "agents")
            self.assertIn(what.strip("`/"), wait["line"], named)
            self.assertEqual(groom.builder_why(f, "agents", "agents"), "", "a file is a wait, not a builder's work")
            self.assertEqual(bool(groom.file_wait(f["plain"], "app", "agents")), "workflows" in what, "a workflow anywhere, the rest only there")
        for named in ("tests/ and docs/", "the broker/ service", "broker/broker.py and scripts/agentlib/controlpaths.py"):
            self.assertIsNone(groom.file_wait(fields(tg.GOOD + f"<p>It changes {named}.</p>")["plain"], "agents", "agents"), named)

    def test_a_stop_that_asks_for_a_builder_names_its_closed_file(self):
        """preflight.said_closed: a blocked ticket's own stop, read for the closed file that stopped it."""
        stop = ("Issue #1234 needs a builder under decision 20261202-180000. The judge is closed: sizecheck.py:360 decides it, "
                "and markers.py keeps the ledger.")
        self.assertEqual(preflight.said_closed(stop), ["scripts/agentlib/sizecheck.py", "scripts/agentlib/markers.py"])
        self.assertEqual(preflight.said_closed("It reads sizecheck.py and stops."), [], "no word that a builder or the closed list stopped it")
        self.assertEqual(preflight.said_closed("Not in scope (a builder's). It reads sizecheck.py."), [])
        self.assertEqual(preflight.said_closed("It needs a builder: it changes config.py."), [], "a name the closed list does not hold is no path")
        self.assertEqual(preflight.said_closed("It needs a builder: it changes state.py."), ["broker/state.py"], "one closed file of that name")


class Planned(tp.Base):
    note = tg.Planned.note

    def plan(self, *rows, **kwargs):
        with mock.patch.object(clitools, "table", lambda *_a: TABLE):
            return tg.Planned.plan(self, *rows, **kwargs)

    def control(self):
        self.cfg = config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n")
                                + tp.PLANE)
        self.gh.add_repo(self.cfg.control_repo)
        return self.cfg.control_repo

    def test_a_done_when_in_another_repository_is_sent_back_to_its_filer(self):
        p = self.plan(tg.row(description_html=ticket(CLEAN_UP)))
        self.assertEqual(self.filed(p), [])
        (asked,) = [u for u in p["plane_updates"] if u["key"].startswith("otherrepo/")]
        self.assertEqual(asked.get("lane") or "", "", "it stays where its filer has it")
        self.assertTrue(asked["text"].startswith("Its Done-when runs `bromigos agents clean-up`, which belongs to bromigOS; rewrite it"))
        self.assertIn("1 its \"Done when\" runs another repository's command", self.note(p))
        line = next(line for line in p["groom_report"] if line.startswith("Grooming:"))
        self.assertIn("asked about 1", line)
        self.assertIn("1 its \"Done when\" runs another repository's command", line)

    def test_a_ticket_its_filer_says_is_not_ghost_ready_goes_to_the_lead(self):
        p = self.plan(tg.row(description_html=tg.GOOD + NOT_READY))
        self.assertEqual(self.filed(p), [])
        (lane,) = [u for u in p["plane_updates"] if u.get("lane")]
        self.assertEqual((lane["lane"], lane["key"][:13]), ("for:lead", "lane/builder/"))
        self.assertIn("its own text says it is not ghost-ready", lane["text"])
        self.assertIn("1 its own text says no ghost can take it", self.note(p))

    def test_a_normal_ticket_is_still_promoted(self):
        p = self.plan(tg.row())
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-21"])
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith(("otherrepo/", "lane/builder/", "rewrote/"))], [])

    def test_a_command_whose_script_is_here_is_filed_rewritten_and_its_wiring_filed_for_its_owner(self):
        control = self.control()
        html = ticket(DOCTOR, control, "<h3>Who raised it</h3><p>The coordinator, from the report on agent fleets.</p>")
        p = self.plan(tg.row(description_html=html))
        (action,) = self.filed(p)
        self.assertEqual(action["repo"], control)
        self.assertIn("Check: `python3 scripts/doctor.py local`", action["body"])
        self.assertIn("The lead rewrote this ticket's Done-when", action["body"])
        (wire,) = [a for a in p["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual((wire["source"], wire["item"]["key"], wire["item"]["labels"]), ("lead:cliwire", f"cliwire/{tp.uid(21)}/bromigOS", ["repo:bromigOS"]))
        self.assertIn("Filed by the lead from ACME-21", wire["item"]["text"])
        self.assertIn("raised by The coordinator", wire["item"]["text"])
        (said,) = [u for u in p["plane_updates"] if u["key"].startswith("rewrote/")]
        self.assertIn("Wiring the command itself is filed for bromigOS", said["text"])
        self.assertTrue(any(line.startswith("Done-when rewritten") and "ACME-21" in line for line in p["groom_report"]))
        # Written down once: the next tick finds its line in the Tracker ledger.
        made = wire["item"]
        self.gh.state_issue(trackeritems.TITLE, 77, [fx.comment(trackeritems.comment("plane", "lead:cliwire", fx.TICK_RUN, made, "n"),
                                                                user=fx.ACTIONS_BOT, at=fx.ago(minutes=5))])
        p = self.plan(tg.row(description_html=html))
        self.assertEqual(len(self.filed(p)), 1)
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_tracker_item"], [])

    def test_a_command_with_no_script_here_is_sent_back_even_in_the_control_repository(self):
        control = self.control()
        p = self.plan(tg.row(description_html=ticket(CLEAN_UP, control)))
        self.assertEqual(self.filed(p), [])
        self.assertEqual(len([u for u in p["plane_updates"] if u["key"].startswith("otherrepo/")]), 1)
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_tracker_item"], [])


if __name__ == "__main__":
    unittest.main()
