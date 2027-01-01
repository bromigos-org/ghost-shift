"""Nothing waits on a session (docs/lead.md, "Nothing waits on a session"):
an item on `for:coordinator` is read again every tick as if the label were
not there, and goes to the ghosts, the lead or the owner. Only one that waits
for a file ghosts cannot open stays, its wait named, and it goes the tick
that file opens. No start is loosened: what comes off the lane passes every
check an item passes, and a kind that needs a yes still needs one."""

import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

from agentlib import choices, config, controlpaths, feed, groom, outsidelane, planner, preflight, sessions, trackeritems, triage

import test_groom as tg
import test_plane as tp
import test_unstick as tu

ON = ["for:coordinator"]
NO = "<p>Ghost-ready: no, because {why}.</p>"


def decided(n, decision):
    return fx.comment(triage.comment(f"plane/{tp.uid(n)}", decision, "c" * 32, fx.TICK_RUN, "Read."), user=ACTIONS_BOT, at=fx.ago(hours=2))


def chosen(ref, kind="accept", by=""):
    cid = "cho_" + "a" * 26
    return fx.comment(choices.comment(cid, kind, ref, 0, fx.TICK_RUN, None, None, "Accepted.", by=by), user=ACTIONS_BOT, at=fx.ago(hours=2))


class Lane(tp.Base):
    def setUp(self):
        super().setUp()
        self.control = self.cfg.control_repo

    def gated(self, extra=""):
        self.cfg = config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n")
                                + tp.PLANE + extra)
        self.gh.add_repo(self.control)

    def plan(self, *rows, policy=None, triaged=(), chose=(), autostart=True):
        self.gh.state_issue("Triage", 12, list(triaged))
        self.gh.state_issue("Choices", 30, list(chose))
        with mock.patch.object(planner._Planner, "groom_pulls", lambda *_a, **_k: {"ACME": []}):
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(*rows), ghost_policy={"policy": policy or tg.pol(), "autostart": autostart})

    def lanes(self, p):
        return {u["item"]: u["lane"] for u in p["plane_updates"] if u.get("lane")}

    def words(self, p, n):
        return next(u["text"] for u in p["plane_updates"] if u["item"] == tp.uid(n) and u.get("lane"))

    def filed(self, p):
        return [a["item"]["ref"] for a in p["actions"] if a["type"] == "file_plane_ticket"]

    def engine(self, path):
        return tg.GOOD.replace("Repository: app.", f"Repository: {self.control}.").replace("People upload", f"It changes {path}. People upload")

    def test_a_ready_item_is_promoted_and_its_label_comes_off(self):
        p = self.plan(tg.row(21, labels=ON))
        self.assertEqual(self.filed(p), ["ACME-21"])
        self.assertEqual(self.lanes(p), {tp.uid(21): "none"})
        self.assertIn("nothing waits on a session", self.words(p, 21))

    def test_the_label_alone_never_starts_what_grooming_holds(self):
        """The same item with and without the label ends the same way: held for what its text lacks."""
        text = tg.GOOD.replace("Done when:", "Then:")
        with_, without = self.plan(tg.row(21, labels=ON, description_html=text)), self.plan(tg.row(21, description_html=text))
        self.assertEqual((self.filed(with_), self.filed(without)), ([], []))
        self.assertEqual([w["key"] for w in with_["groom_words"]], [w["key"] for w in without["groom_words"]], "the lead writes its Done when")
        self.assertEqual(self.lanes(with_), {tp.uid(21): "none"})

    def test_at_most_twenty_a_tick_highest_priority_first(self):
        rows = [tg.row(100 + n, labels=ON, priority="urgent" if n == 24 else "none", created_at=fx.ago(days=40 - n)) for n in range(25)]
        lanes = self.lanes(self.plan(*rows, autostart=False))
        self.assertEqual(len(lanes), planner.GROOM_BACK_PER_TICK)
        self.assertIn(tp.uid(124), lanes, "the urgent one, though it is the newest")
        self.assertNotIn(tp.uid(123), lanes)

    def test_the_keeper_takes_half_in_the_same_order_and_still_names_every_wait(self):
        """Items whose `waits-on:` lines hold now are handed back first, at most half of what may leave the lane."""
        met, unmet = tg.GOOD + "<p>waits-on: ticket ACME-900 done</p>", tg.GOOD + "<p>waits-on: pr app#999 merged</p>"
        rows = [tg.row(n, labels=ON, priority="low", created_at=fx.ago(days=100 - n), description_html=met) for n in range(21, 41)]
        rows += [tg.row(50, labels=ON, priority="urgent", created_at=fx.ago(days=1), description_html=met),
                 tg.row(51, labels=ON, priority="none", created_at=fx.ago(days=1), description_html=unmet)]
        rows += [tg.row(n, labels=ON, priority="high") for n in range(60, 66)]
        p = self.plan(*rows)
        met_first = [u["item"] for u in p["plane_updates"] if "waitsmet/" in u["key"]]
        self.assertEqual((len(met_first), met_first[0]), (planner.GROOM_BACK_PER_TICK // 2, tp.uid(50)))
        self.assertEqual(len(self.lanes(p)), planner.GROOM_BACK_PER_TICK)
        self.assertLessEqual({tp.uid(n) for n in range(60, 66)}, set(self.lanes(p)), "grooming's half goes to the high ones")
        self.assertIn("ACME-51", [w["ref"] for w in p["waiting_on"]], "the lines past the share are still said")

    def test_an_item_whose_text_was_not_read_stays_for_a_later_tick(self):
        self.assertEqual(self.lanes(self.plan(tg.row(21, labels=ON, description_html=None))), {})

    def test_a_file_only_a_person_opens_parks_it_until_their_line_does(self):
        self.gated()
        row = tg.row(21, labels=ON, description_html=self.engine("prompts/house-rules.md"))
        p = self.plan(row)
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {}), "it stays, and nothing is said again")
        (wait,) = p["waiting_on"]
        self.assertEqual((wait["ref"], wait["waits"], wait["lines"]), ("ACME-21", ["closed-file"], ["file a person, for a file ghosts cannot open (prompts/house-rules.md)"]))
        p = self.plan(dict(row, description_html=row["description_html"] + "<p>agent-may-edit: prompts/house-rules.md</p>"))
        self.assertEqual((self.filed(p), p["waiting_on"]), (["ACME-21"], []), "the same tick a line opens it; whose line it is, the check before the start asks")

    def test_a_workflow_file_waits_for_the_permission_in_any_repository(self):
        text = tg.GOOD.replace("People upload", "It changes .github/workflows/ci.yml. People upload")
        for labels, lanes in ((ON, {}), ([], {tp.uid(21): "for:coordinator"})):
            p = self.plan(tg.row(21, labels=labels, description_html=text))
            self.assertEqual((self.filed(p), self.lanes(p)), ([], lanes))
            self.assertEqual(p["waiting_on"][0]["waits"], ["permission"])
            self.assertIn("a GitHub permission the ghosts' app doesn't have", p["waiting_on"][0]["lines"][0])

    def test_every_ticket_parked_on_a_closed_or_gated_file_goes_by_itself(self):
        """2026-12-22: 62 tickets waited on the closed list, and guarded ones came off two a tick. A ghost writes the
        change now; who merges it is asked when it is there. Nobody relabels one."""
        self.gated()
        paths = ("broker/broker.py", "company-rules.yml", "scripts/review.py", "scripts/agentlib/controlpaths.py", "scripts/agentlib/approvals.py",
                 "scripts/agentlib/planner.py", "scripts/work.py")
        rows = [tg.row(21 + n, labels=ON, description_html=self.engine(path)) for n, path in enumerate(paths)]
        p = self.plan(*rows, autostart=False)
        self.assertEqual((set(self.lanes(p)), p["waiting_on"]), ({tp.uid(21 + n) for n in range(len(paths))}, []))
        self.assertEqual(self.filed(self.plan(rows[0])), ["ACME-21"], "with a free writer it starts the same tick")

    def test_words_that_say_a_builder_go_to_the_lead_once(self):
        row = tg.row(21, labels=ON, description_html=tg.GOOD + NO.format(why="it wants a careful hand"))
        p = self.plan(row)
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:lead"}))
        # Not sure: its list never offers an item twice, so it goes on to the ghosts, under every other check.
        p = self.plan(row, triaged=[decided(21, "coordinator")])
        self.assertEqual((self.filed(p), self.lanes(p)), (["ACME-21"], {tp.uid(21): "none"}))

    def test_no_repository_is_the_leads_to_name(self):
        row = tg.row(21, labels=ON, name="Keep the last line", description_html=tg.GOOD.replace("Repository: app. ", ""))
        for triaged in ([], [decided(21, "coordinator")]):
            p = self.plan(row, triaged=triaged)
            self.assertEqual([e["ref"] for e in p["groom_parts"]], ["ACME-21"], "it reads which, and nobody is asked")
            self.assertEqual(self.lanes(p), {tp.uid(21): "none"}, "on no list meanwhile")

    def test_a_kind_that_needs_a_yes_still_needs_one(self):
        """policy.yml `triage.roles.coordinator.kinds`: off the lane, it starts by the lead's yes and nobody else's silence."""
        for labels in (ON, []):
            row = tg.row(21, labels=labels, description_html=tg.GOOD.replace("Kind: fix.", "Kind: release."))
            p = self.plan(row)
            self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:lead"}), labels)
            self.assertEqual(self.filed(self.plan(dict(row, labels=[]), triaged=[decided(21, "accept")])), ["ACME-21"])
            p = self.plan(row, triaged=[decided(21, "coordinator")])
            self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "needs-owner"}), "not sure of it: a person's")

    def test_the_owners_own_step_goes_to_him_and_never_twice(self):
        row = tg.row(21, labels=ON, description_html=tg.GOOD + NO.format(why="a paid API key is the owner's own step"))
        p = self.plan(row)
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "needs-owner"}))
        self.assertIn("Your step: ", self.words(p, 21))
        # VECTOR's yes from its seat is not his; his own is.
        self.assertEqual(self.lanes(self.plan(row, chose=[chosen("ACME-21", by="vector")])), {tp.uid(21): "needs-owner"})
        self.assertNotIn("needs-owner", self.lanes(self.plan(row, chose=[chosen("ACME-21")])).values())

    def test_an_answer_of_his_is_carried_on_by_the_lead_not_asked_again(self):
        row = tg.row(21, labels=ON, founder_answer={"id": "x", "at": fx.ago(hours=30), "said": "Alice chose: Not now.", "followed": True},
                     description_html=tg.GOOD + NO.format(why="money is the owner's decision"))
        p = self.plan(row)
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:lead"}))
        p = self.plan(dict(row, labels=["for:lead"]))
        self.assertIn('THE OWNER ANSWERED THIS on 2026-11-', p["lead_queue"][0]["what"])
        self.assertIn('"Alice chose: Not now."', p["lead_queue"][0]["what"])
        # An answer is never a yes: read once and not sure, it is his again with his words; it starts nothing.
        p = self.plan(row, triaged=[decided(21, "coordinator")])
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "needs-owner"}))
        self.assertIn('"Alice chose: Not now."', self.words(p, 21))
        p = self.plan(dict(row, labels=["needs-owner"]), triaged=[decided(21, "coordinator")])
        self.assertEqual(self.lanes(p), {}, "and stays there")

    def test_an_answer_that_says_no_starts_nothing(self):
        for text in (tg.GOOD.replace("Kind: fix.", "Kind: release."), tg.GOOD + NO.format(why="a paid API key is the owner's own step")):
            for hours, said in ((1, "accept"), (1, "coordinator"), (30, "coordinator")):        # the lead's reading, two hours ago: before the answer, or after it
                row = tg.row(21, labels=ON, description_html=text, founder_answer={"id": "x", "at": fx.ago(hours=hours), "said": "Alice chose: Not now."})
                for by in ("", "vector"):
                    p = self.plan(row, triaged=[decided(21, said)], chose=[chosen("ACME-21", by=by)] if by else [])
                    self.assertEqual(self.filed(p), [], (hours, said, by))

    def test_a_yes_that_crossed_his_answer_is_not_carried_out(self):
        text = tg.GOOD.replace("Kind: fix.", "Kind: release.")
        row = tg.row(21, labels=["for:lead"], description_html=text, founder_answer={"id": "x", "at": fx.ago(minutes=130), "said": "Alice chose: Not now."})
        p = self.plan(row, triaged=[decided(21, "accept")])            # written ten minutes after he answered
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "needs-owner"}))
        self.assertIn("that decision is not carried out", self.words(p, 21))
        p = self.plan(dict(row, founder_answer=dict(row["founder_answer"], at=fx.ago(hours=5))), triaged=[decided(21, "accept")])
        self.assertEqual(self.lanes(p), {tp.uid(21): "none"}, "one that knew it is")

    def test_an_answered_ticket_still_waits_for_its_file(self):
        self.gated()
        row = tg.row(21, labels=ON, description_html=self.engine("prompts/house-rules.md"), founder_answer={"id": "x", "at": fx.ago(hours=30), "said": "Go."})
        p = self.plan(row)
        self.assertEqual((self.lanes(p), [w["waits"] for w in p["waiting_on"]]), ({}, [["closed-file"]]))
        unread = {k: v for k, v in row.items() if k != "description_html"}
        self.assertEqual(self.lanes(self.plan(unread)), {}, "its text not read: not moved")
        wordless = tg.row(21, labels=ON, founder_answer={"id": "x", "at": fx.ago(hours=30)})
        p = self.plan(wordless)
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {}), "a broker that gives no words of his: the lead is never asked blind")

    def test_an_answered_ticket_whose_wait_ended_is_read_by_the_lead_first(self):
        text = tg.GOOD + "<p>waits-on: ticket ACME-900 done</p>"
        self.assertEqual(self.lanes(self.plan(tg.row(21, labels=ON, description_html=text))), {tp.uid(21): "none"})
        p = self.plan(tg.row(21, labels=ON, description_html=text, founder_answer={"id": "x", "at": fx.ago(hours=30), "said": "Alice chose: Not now."}))
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:lead"}))

    def test_vectors_seat_is_no_yes_for_a_kind_that_needs_one(self):
        row = tg.row(21, description_html=tg.GOOD.replace("Kind: fix.", "Kind: release."))
        self.assertEqual(self.filed(self.plan(row, chose=[chosen("ACME-21", by="vector")])), [])
        self.assertEqual(self.filed(self.plan(row, chose=[chosen("ACME-21")])), ["ACME-21"])

    def test_a_systems_own_proposal_is_never_started_by_coming_off(self):
        """With no writer standing free, it is only off the lane. Its guard holds as before."""
        p = self.plan(tg.row(21, labels=ON, system=True, key="finding/x/1"))
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "none"}))
        money = tg.GOOD.replace("A ghost fixes the parser", "A ghost buys a parser licence for $40 and fixes the parser")
        p = self.plan(tg.row(21, labels=ON, system=True, key="finding/x/1", description_html=money))
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:lead"}))

    def test_public_words_hold_only_a_public_pages_ticket(self):
        text = tg.GOOD.replace("People upload", "This flaky test breaks our promise. People upload")
        self.cfg = config.parse(fx.BUSINESS + tp.PLANE + "\npublic_words:\n  start: false\n  sites:\n    site:\n      paths: [\"**\"]\n")
        self.assertEqual(self.filed(self.plan(tg.row(21, labels=ON, description_html=text))), ["ACME-21"], "its repository has no public page")
        p = self.plan(tg.row(21, labels=ON, description_html=text.replace("Repository: app.", "Repository: site.")))
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:lead"}))
        p = self.plan(tg.row(21, labels=ON, description_html=text.replace("Repository: app.", "Repository: site.")), triaged=[decided(21, "coordinator")])
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "needs-owner"}), "not sure of it: his to say")

    def test_a_file_only_a_person_opens_outranks_what_its_words_say_of_who_does_it(self):
        self.gated()
        for words in ("Not a ghost ticket.", "For a builder: do it by hand."):
            text = self.engine("prompts/house-rules.md") + f"<p>{words}</p>"
            p = self.plan(tg.row(21, labels=ON, description_html=text))
            self.assertEqual((self.lanes(p), [w["waits"] for w in p["waiting_on"]]), ({}, [["closed-file"]]), words)

    def test_a_handoff_whose_file_opened_goes_to_the_lead(self):
        """A builder's hand-off never starts by itself: its file open to ghosts, the lead decides. One filed before
        2026-12-22 says "no ghost may change it"; a later one says "a ghost cannot open it"."""
        self.gated()
        self.ticket("agent-builder")
        for path, said in (("scripts/work.py", "no ghost may change it (gated)"),
                           ("scripts/work.py", "its run could not. That run did the rest and wrote this part as a ready patch")):
            self.assert_the_lead_reads_it(f"<p>{self.control}#7 needs {path} changed, and {said}. A builder does it.</p>")
        text = f"<p>{self.control}#7 needs prompts/house-rules.md changed, and a ghost cannot open it (it tells agents how to work). A builder does it.</p>"
        p = self.plan(self.handoff(text))
        self.assertEqual((self.filed(p), self.lanes(p), [w["waits"] for w in p["waiting_on"]]), ([], {}, [["closed-file"]]))

    BROKER = ("needs broker/broker.py changed, and no ghost may change it (it is on the control repository's closed list (a workflow, a file that "
              "instructs agents, or code that handles a credential), which no line opens). A builder does it.")

    def ticket(self, *labels, state="open", reason=None, body=None):
        """The ticket the hand-off below is for."""
        self.gh.items[self.control] = []
        closed = {"number": 7, "state": state, "state_reason": reason, "labels": []}
        if state == "open":
            self.gh.add_issue(self.control, 7, labels=labels)
            if body is not None:
                self.gh.items[self.control][-1].update(body=body, user={"login": fx.BOT})
        else:
            read = type(self.gh).issue
            self.gh.issue = lambda org, name, number: closed if (name, number) == (self.control, 7) else read(self.gh, org, name, number)

    def test_the_leads_yes_starts_a_handoff_for_a_closed_file(self):
        """Who merges the change is asked when it is there. The engine's own words on why the file was closed make it no
        matter of a secret; whatever else stands on the card is read by the guard, before those words and after them."""
        self.gated()
        self.ticket("agent-builder")
        self.assertTrue(controlpaths.control_closed("broker/broker.py"))
        good, yes = tg.GOOD.replace("Repository: app.", f"Repository: {self.control}."), [decided(21, "accept")]
        card = f"<p>{self.control}#7 {self.BROKER}</p>"
        self.assertEqual(self.lanes(self.plan(self.handoff(card))), {tp.uid(21): "for:lead"})
        self.assertEqual(self.lanes(self.plan(self.handoff(card + good), triaged=yes)), {tp.uid(21): "none"}, "never the owner's: the lead was sure")
        p = self.plan(self.handoff(card + good, []), triaged=yes)
        self.assertEqual(self.filed(p), ["ACME-21"], p["groom_report"])
        (made,) = [a for a in p["actions"] if a["type"] == "file_plane_ticket"]
        self.assertEqual(made["title"].split(" (")[0], "Fix the parser of the uploads", "its title comes up to the standard, as filed in its text")
        self.assertIn("Its title as filed: Builder: Fix the parser of the uploads (ACME-7)", made["body"])
        for held in ("<p>It buys a licence for $40.</p>" + card, card + "<p>Why: the desk needs a new Vault policy and its secret rotated.</p>",
                     card.replace("handles a credential", "rotates a credential")):
            for text, stopped in ((card, False), (held, True)):
                p = self.plan(self.handoff(text, []), triaged=yes)
                self.assertEqual(groom.REASON_WORDS["system-guard"] in " ".join(p["groom_report"]), stopped, (text, p["groom_report"]))
            self.assertEqual(self.filed(p), [], held)

    FIRST = ("### What this is\n\nThe parser drops the last line of a file. Done when: every command here succeeds:\n\n```\npython3 -m unittest <name>\n"
             "make check\n```\n\nIts tests stay green.\n\n---\nFiled for a ghost from Plane.\nPlane item: [ACME-3](https://plane.example/x) (" + tp.uid(3) + ")\nOld.")

    def test_a_handoff_is_done_when_its_first_ticket_was(self):
        """That ticket's own "Done when" word for word, never one made up from the card's title."""
        self.gated()
        yes, card = [decided(21, "accept")], f"<p>{self.control}#7 {self.BROKER}</p>"
        self.ticket("agent-builder", body=self.FIRST)
        for text in (card, card + "<p><strong>Done when:</strong> the parser looks better to everybody.</p>"):
            p = self.plan(self.handoff(text, []), triaged=yes)
            (made,) = [a for a in p["actions"] if a["type"] == "file_plane_ticket"]
            self.assertEqual(p["groom_words"], [], "nobody writes one")
            self.assertIn("Done when: every command here succeeds:\n\n```\npython3 -m unittest <name>\nmake check\n```\n\nIts tests stay green.", made["body"])
            self.assertEqual((made["body"].count("Done when:"), made["body"].count("Plane item:")), (1, 1), made["body"])
            self.assertNotIn(tp.uid(3), made["body"], "never the first ticket's footer")
            self.assertIn("needs broker/broker.py changed", made["body"])

    def test_the_lead_writes_a_missing_done_when_from_the_first_tickets_text(self):
        self.gated()
        yes, card = [decided(21, "accept")], f"<p>{self.control}#7 {self.BROKER}</p>"
        quoted = "Narrowed to the parser and its test; the upload page is a follow-up. That \"Done when\" is the narrowed ticket's, not this item's."
        for body, seen in ((quoted, "Narrowed to the parser and its test"), (None, "needs broker/broker.py changed")):
            self.ticket("agent-builder", body=body)
            p = self.plan(self.handoff(card, []), triaged=yes)
            self.assertEqual(self.filed(p), [], body)
            (asked,) = p["groom_words"]
            self.assertIn(seen, asked["what"] + asked["details"], body)

    def test_the_guard_reads_the_first_ticket_too(self):
        self.gated()
        self.ticket("agent-builder", body="### What this is\n\nBuy a licence for $40 and rotate its secret.\n\nDone when: it is bought.")
        p = self.plan(self.handoff(f"<p>{self.control}#7 {self.BROKER}</p>", []), triaged=[decided(21, "accept")])
        self.assertEqual(self.filed(p), [])
        self.assertIn(groom.REASON_WORDS["system-guard"], " ".join(p["groom_report"]))

    def test_the_guard_is_not_held_by_the_engines_own_words_of_today(self):
        for path in (".github/workflows/x.yml", ".github/bots/x.py", "broker/broker.py", "scripts/work.py", "prompts/house-rules.md"):
            why, _open = preflight.guarded(path, "agents", "agents")
            self.assertTrue(why, path)
            self.assertEqual(groom.system_guard("Fix it", groom.handoff_ask(f"control#7 needs a file changed, and a ghost cannot open it ({why}).")), "", path)

    def test_a_handoff_ends_when_its_patch_is_for_a_file_vector_opens(self):
        self.gated()
        text = f"<p>{self.control}#7 needs scripts/work.py changed, and its run could not.</p>" + tg.GOOD
        for paths, over in ((("scripts/work.py",), True), (("broker/broker.py", "tests/test_x.py"), True), ((".github/workflows/x.yml",), False),
                            (("scripts/work.py", "AGENTS.md"), False), ((), False)):
            for labels in ("agent-ready", "agent-builder"):
                self.ticket(labels)
                left = [{"path": path} for path in paths]
                with mock.patch.object(planner._Planner, "ready_patches_of", lambda p, name, number: [{"patches": left, "pr": 0, "at": fx.NOW}] if left else []):
                    p = self.plan(self.handoff(text, ON), policy=tg.pol(tg.GROOM + tu.UNSTICK))
                said = [u for u in p["plane_updates"] if u["key"].startswith("handoffgoes/")]
                self.assertEqual(len(said), int(over and labels == "agent-ready"), (paths, labels))
                if said:
                    self.assertEqual(said[0]["state"], "group:cancelled")
                    self.assertIn(paths[0], said[0]["text"])

    def test_a_handoff_ends_with_its_ticket(self):
        with mock.patch.object(sys, "path", [os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"), *sys.path]):
            import broker
        self.gated()
        text = f"<p>{self.control}#7 needs scripts/work.py changed, and no ghost may change it (gated). A builder does it.</p>" + tg.GOOD
        for reason, state in (("completed", "group:completed"), ("not_planned", "group:cancelled")):
            self.ticket("agent-builder", state="closed", reason=reason)
            for labels in (ON, ["for:lead"], []):
                p = self.plan(self.handoff(text, labels), triaged=[decided(21, "accept")])
                self.assertEqual((self.filed(p), [u["state"] for u in p["plane_updates"] if u["item"] == tp.uid(21) and u["state"]]), ([], [state]), (reason, labels))
                self.assertIsNotNone(broker.parse_plane_updates(json.dumps({"updates": p["plane_updates"]}).encode("ascii")),
                                     "the broker takes the whole batch: a link has its server (2026-12-23)")
                self.assertEqual([u["links"] for u in p["plane_updates"] if u["key"].startswith("handoffover/")],
                                 [[{"title": f"GitHub: {self.control}#7", "url": f"https://github.com/acme/{self.control}/issues/7"}]])

    def test_a_handoff_whose_ticket_the_ghosts_have_again_starts_no_second_one(self):
        self.gated()
        text = f"<p>{self.control}#7 needs scripts/work.py changed, and no ghost may change it (gated). A builder does it.</p>" + tg.GOOD
        for label in ("agent-ready", "agent-working"):
            self.ticket(label)
            p = self.plan(self.handoff(text, []), triaged=[decided(21, "accept")])
            self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:coordinator"}), label)
            p = self.plan(dict(self.handoff(text), updated_at=fx.ago(days=3)), policy=tg.pol(tg.GROOM + "\nkeep:\n  enabled: true\n"))
            self.assertEqual((self.lanes(p), [w["lines"] for w in p["waiting_on"]]), ({}, [[f"issue {self.control}#7 closed"]]))
            self.assertEqual(p["keeper_queue"], [], "code asks every tick, no reading does")

    def test_a_ticket_nobody_could_read_closes_and_starts_nothing(self):
        self.gated()
        self.gh.missing.add((self.control, 7))
        text = f"<p>{self.control}#7 needs scripts/work.py changed, and no ghost may change it (gated). A builder does it.</p>" + tg.GOOD
        for labels in (ON, []):
            p = self.plan(self.handoff(text, labels), triaged=[decided(21, "accept")])
            self.assertEqual((self.filed(p), [u for u in p["plane_updates"] if u["item"] == tp.uid(21) and not u["key"].startswith("triage/")]), ([], []), labels)
            self.assertEqual(p["waiting_on"], [], "no wait is said on its card either")
        p = self.plan(dict(self.handoff(text), updated_at=fx.ago(days=3)), policy=tg.pol(tg.GROOM + "\nkeep:\n  enabled: true\n"))
        self.assertEqual((p["waiting_on"], p["keeper_queue"], [u for u in p["plane_updates"] if u["item"] == tp.uid(21)]), ([], [], []))

    def handoff(self, text, labels=ON):
        return tg.row(21, labels=list(labels) + [f"repo:{self.control}"], system=True, key=f"builder/{self.control}/7", name="Builder: Fix the parser of the uploads (ACME-7)", description_html=text)

    def assert_the_lead_reads_it(self, text):
        row = self.handoff(text)
        p = self.plan(row)
        unsure = self.plan(row, triaged=[decided(21, "coordinator")])
        self.assertEqual((self.filed(p), self.lanes(p)), ([], {tp.uid(21): "for:lead"}))
        self.assertEqual((self.filed(unsure), self.lanes(unsure)), ([], {tp.uid(21): "needs-owner"}), "the lead reads it once")

    def test_a_waits_on_line_that_holds_lets_go_only_what_no_file_holds(self):
        self.gated()
        for path, held in (("scripts/agentlib/planner.py", False), ("broker/broker.py", False), ("prompts/house-rules.md", True)):
            p = self.plan(tg.row(21, labels=ON, description_html=self.engine(path) + "<p>waits-on: ticket ACME-900 done</p>"))
            self.assertEqual(self.lanes(p), {} if held else {tp.uid(21): "none"}, path)

    def test_a_stalled_merge_names_its_pull_request(self):
        key = "stall/app/7/70/" + "d" * 12
        self.gh.pulls[("app", 70)] = fx.pull(70, 7, "app", sha="d" * 40)
        p = self.plan(tg.row(21, labels=ON, system=True, key=key))
        self.assertEqual(self.lanes(p), {})
        self.assertEqual([(w["waits"], w["lines"]) for w in p["waiting_on"]], [(["pr"], ["pr app#70 merged"])])

    def test_every_new_route_leaves_the_lane_alone(self):
        from agentlib import schedroute, systemwork
        for repo in ("app", self.control, ""):
            for lane in ("", "lead", "owner", "coordinator", "queued"):
                self.assertNotIn("for:coordinator", schedroute.route(repo, "Change broker/broker.py.", self.control, lane=lane)[1])
        self.assertEqual(systemwork.LANE, "for:lead")


class Card(unittest.TestCase):
    def test_the_store_takes_the_wait_and_every_event_holds_sixty(self):
        import types
        waiting = [{"ref": f"ACME-{n}", "created_at": fx.ago(days=1), "waits": ["closed-file"], "lines": ["file a person, for a file ghosts cannot open (prompts/house-rules.md)"]}
                   for n in range(1, 131)]
        events = sessions.keeper_waiting_event(types.SimpleNamespace(tenant="acme"), waiting, {"readied": ["ACME-900"], "closed": []}, "2026-12-01T05:00:00Z",
                                               "2026-11-30")
        self.assertEqual([len(e["payload"]["items"]) for e in events], [60, 60, 10])
        self.assertEqual([len(e["payload"]["readied"]) for e in events], [1, 0, 0])
        self.assertEqual(len({e["source"]["key"] for e in events}), 3)
        self.assertEqual({i["kind"] for e in events for i in e["payload"]["items"]}, {"pr"}, "a kind the store names")
        self.assertIn("ghosts cannot open", events[0]["payload"]["items"][0]["line"])


class Outside(unittest.TestCase):
    """What the system itself had sent to an outside lane comes back; what a person sent stays."""
    LANES = 'writers:\n  outside:\n    founders:\n      label: "outside:founders"\n      who: "the founders\' own agents"\n'

    def back(self, who, extra="", labels=("for:coordinator", "outside:founders"), lane_by=None):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_repo(fx.CONTROL)
        gh.add_issue("app", 40, labels=labels)
        for label, login in (("outside:founders", who), ("for:coordinator", lane_by or who)):
            gh.events[("app", 40)].append({"event": "labeled", "label": {"name": label}, "actor": {"login": login}, "created_at": fx.ago(hours=2)})
        plan = planner.build_plan(config.parse(fx.BUSINESS + self.LANES + extra), gh, NOW, 2, [], facts=feed.collect)
        return plan, [a for a in plan["actions"] if a["type"] == "outside_back"]

    def test_only_what_the_bot_sent_and_only_without_a_send_rule(self):
        bot = config.parse(fx.BUSINESS).bot_login
        plan, (found,) = self.back(bot)
        self.assertEqual((found["repo"], found["issue"], sorted(found["labels"])), ("app", 40, ["for:coordinator", "outside:founders"]))
        self.assertIn("app", plan["write_repos"])
        self.assertNotIn("agent-ready", json.dumps(found), "it starts nothing")
        self.assertEqual(self.back("someone")[1], [], "a person's own send stays")
        self.assertEqual(self.back(bot, lane_by="someone")[1], [], "and a lane a person put it on")
        self.assertEqual(self.back(bot, labels=("outside:founders",))[1], [])
        self.assertEqual(self.back(bot, "      send:\n        words: [x]\n")[1], [], "a lane that is still sent to")
        self.assertGreaterEqual(outsidelane.MAX_SENDS, 1)


if __name__ == "__main__":
    unittest.main()
