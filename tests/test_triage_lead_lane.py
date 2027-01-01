"""Everything on the lead's lane is the lead's to decide (docs/lead.md, "The
lead's lane"): a tracker item labelled `for:lead` that is not a ghost's fresh
proposal (a job's or the shift doctor's finding, an item a person or VECTOR
put there, a proposal older than the triage window) is listed for the lead's
triage under its own key, `plane/<item id>`, decided by the same two
readings, checked again by code, written down first, then told to the
tracker. Until 2026-12-16 nothing listed such items, and 55 waited on the
lead's lane for up to 21 days.

The shift doctor holds the tracker's lanes to their timeouts too
(`tracker_lanes`, agentlib/statetable.py LANES).

Business-neutral: every fixture here is made up."""

import dataclasses
import json
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

import act
import tickets_tick
from agentlib import choices, doctor, feed, leadproof, markers, planner, policy as policies, trackeritems, triage, workorder

import test_assignment as ta
import test_ghost_tickets as gt
import test_groom as tg
import test_plane as tp
import test_triage_lead as tl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lead"))

import triaging  # noqa: E402


def on_lane(n=31, **over):
    """A finding a job filed onto the lead's lane: the system's own, no fresh ghost line."""
    base = dict(labels=["for:lead", "repo:app"], system=True, key=f"finding/{n:016x}/20261201", name="Shift doctor: the parser drops a line",
                created_at=fx.ago(days=9), updated_at=fx.ago(days=8))
    base.update(over)
    return tg.row(n, **base)


class Keys(unittest.TestCase):
    def test_an_items_own_key_is_a_triage_key_everywhere(self):
        key = f"plane/{tp.uid(31)}"
        made = tl.triage_request(key)
        self.assertEqual(policies.parse_request(made), made)
        self.assertTrue(triaging._KEY_RE.fullmatch(key))
        self.assertTrue(planner.PLANE_LEAD_KEY.fullmatch(key))
        for bad in ("plane/not-an-id", "plane/" + tp.uid(31) + "/x", "lead/" + "a" * 32):
            with self.assertRaises(policies.RequestError):
                policies.parse_request(dict(made, key=bad))
            self.assertIsNone(triaging._KEY_RE.fullmatch(bad))

    def test_the_ledger_takes_the_coordinators_lane(self):
        key = f"plane/{tp.uid(31)}"
        (line,) = triage.lines([fx.comment(triage.comment(key, "coordinator", "c" * 32, fx.TICK_RUN, "Not sure."), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["key"], line["decision"]), (key, "coordinator"))
        self.assertTrue(triage.update_words("coordinator", "Not sure", "LEAD").startswith("LEAD is not sure: Not sure. So the checks every item passes decide it"))

    def test_the_days_allowance_reaches_further(self):
        self.assertEqual(policies.parse(tl.tt.POLICY + tl.tt.TRIAGE.format(lead="true").replace(
            "    enabled: true\n", "    enabled: true\n    per_day: 300\n")).triage.lead_per_day, 300)


class Lane(tp.Base):
    def plan(self, *rows, requests=(), triaged=(), per_day=30):
        self.gh.state_issue("Triage", 10, list(triaged))
        pol = tg.pol()
        pol = dataclasses.replace(pol, triage=dataclasses.replace(pol.triage, lead_per_day=per_day))
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(*rows), ghost_policy={"policy": pol, "autostart": True},
                                  lead={"requests": list(requests), "policy": pol, "autostart": True})

    def test_a_fresh_proposal_whose_request_is_gone_is_listed_from_the_lane(self):
        """Filed yesterday from a request two months old: no ledger that is read holds the request, so the item's own text goes to the lead."""
        from test_triage_backfill import old_line
        key = f"ghost/{fx.work_run('app', 7)}/author/1"
        self.gh.state_issue("Ghost tickets", 9, [old_line(key, kind="refactor", lane="lead", rule="recovered.ghost.per_day", title="Shift doctor: the parser drops a line")])
        self.assertEqual([e["key"] for e in self.plan(on_lane(31, key=key))["lead_queue"]], [f"plane/{tp.uid(31)}"])

    def test_an_item_on_the_lane_is_listed_for_the_lead_oldest_first(self):
        p = self.plan(on_lane(32, created_at=fx.ago(days=2)), on_lane(31), tg.row(33))
        self.assertEqual([e["key"] for e in p["lead_queue"]], [f"plane/{tp.uid(31)}", f"plane/{tp.uid(32)}"])
        entry = p["lead_queue"][0]
        self.assertEqual((entry["repo"], entry["rule"], entry["title"]), ("app", "lane", "Shift doctor: the parser drops a line"))
        self.assertTrue(entry["why"].startswith("People upload such files"), entry)
        shown = feed._Feed(fx.cfg(), None, {"lead_queue": p["lead_queue"]}, (), NOW, True).for_lead()
        self.assertEqual([e["key"] for e in shown], [e["key"] for e in p["lead_queue"]], "the feed carries them to the lead")

    def test_new_proposals_never_keep_the_older_cards_off_the_list(self):
        """2026-12-22: new proposals took all 12 places for eight hours, and 57 older cards were never shown to the lead."""
        # Five runs of three proposals each, newer than every card on the lane.
        lines, asked = [], []
        for n in range(5):
            run = fx.work_run("app", 7 + n)
            asked.append(gt.request_line(gt.items(*[gt.proposal(f"Speed up the parser's part {n}{k}", size=900, paths=["src/parser.py"]) for k in range(3)]), issue=7 + n))
            lines += [tl.lead_line(f"ghost/{run}/author/{k + 1}") for k in range(3)]
        self.gh.state_issue("Reviews", 4, asked)
        self.gh.state_issue("Ghost tickets", 9, lines)
        rows = [on_lane(100 + n, created_at=fx.ago(days=9, minutes=-n)) for n in range(30)]
        found = [e["key"] for e in self.plan(*rows, per_day=policies.NO_LIMIT)["lead_queue"]]
        self.assertEqual(found[:30], [f"plane/{tp.uid(100 + n)}" for n in range(30)], "the oldest first, whoever filed them")
        self.assertEqual(len([k for k in found if k.startswith("ghost/")]), 15, "and every new one behind them")

    def again(self, *rows, triaged=()):
        found = [u for u in self.plan(*rows, triaged=triaged)["plane_updates"] if u["key"].startswith("triage/")]
        return [(u["key"].split("/")[1], u.get("lane"), u.get("state") or "", u["text"]) for u in found]

    def told(self, decision, key=None, **ago):
        run = 1_914_000 + sum(ago.values())             # a tick that ran then
        fx.register(run, "tick.yml", created=fx.ago(**{k: v + (1 if k == "minutes" else 0) for k, v in ago.items()}))
        return fx.comment(triage.comment(key or f"plane/{tp.uid(31)}", decision, "c" * 32, run, "It is worth doing."), user=ACTIONS_BOT, at=fx.ago(**ago))

    def test_a_decision_still_on_the_lane_is_told_again_until_it_is_off(self):
        """2026-12-22: a card accepted on 18 December still stood on the lane; it was told for two days and then never again."""
        ((key, lane, state, text),) = self.again(on_lane(31), triaged=[self.told("accept", days=4)])
        self.assertEqual((key, lane, state), ("again", "none", ""))
        self.assertIn("accepted this on", text)
        self.assertIn("It is worth doing.", text)
        self.assertEqual(self.again(on_lane(31, labels=["repo:app"]), triaged=[self.told("accept", days=4)]), [], "off the lane: told")
        self.assertEqual([k for k, *_ in self.again(on_lane(31), triaged=[self.told("accept", minutes=50)])], ["accept"], "the first telling has its turn")

    def unread(self, key=None, **ago):
        run = 1_915_000 + sum(ago.values())
        fx.register(run, "tick.yml", created=fx.ago(**ago))
        return fx.comment(triage.comment(key or f"plane/{tp.uid(31)}", "coordinator", "c" * 32, run, triage.combine(None, None)[1]), user=ACTIONS_BOT, at=fx.ago(**ago))

    def test_a_card_no_model_answered_about_goes_back_on_the_leads_list(self):
        """2026-12-23: 29 cards were passed on only because no model answered, and most then lay in the backlog with no lane."""
        said = [self.unread(hours=5)]
        ((key, lane, state, text),) = self.again(on_lane(31, labels=["repo:app"]), triaged=said)
        self.assertEqual((key, lane, state), ("unread", "for:lead", ""))
        self.assertIn("so nothing was decided", text)
        p = self.plan(on_lane(31), triaged=said)
        self.assertEqual([e["key"] for e in p["lead_queue"]], [f"plane/{tp.uid(31)}"], "read again")
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("triage/")], [], "on the list already: nothing is said")
        for moved in (dict(labels=["queued"]), dict(labels=["needs-owner"]), dict(labels=[triage.label(triage.OWNER)]), dict(labels=["for:coordinator"]), dict(labels=["agent-ready"]),
                      dict(assignees=[{"id": "x", "name": "Kit"}]), dict(state={"name": "In Progress", "group": "started"})):
            self.assertEqual(self.again(on_lane(31, **{"labels": ["repo:app"], **moved}), triaged=said), [], f"it went on: {moved}")
        self.assertEqual([k for k, *_ in self.again(on_lane(31), triaged=[*said, self.told("accept", minutes=50)])], ["accept"], "decided since: that counts")
        self.assertEqual(self.again(on_lane(31, labels=["repo:app"]), triaged=[self.unread(days=15)]), [], "long ago")

    def test_a_ghosts_proposal_no_model_answered_about_is_offered_again_while_it_rests(self):
        run = fx.work_run("app", 7)
        key = f"ghost/{run}/author/1"
        self.gh.state_issue("Reviews", 4, [gt.request_line(gt.items(gt.proposal("Speed up the parser's reads", size=900, paths=["src/parser.py"])), issue=7)])
        self.gh.state_issue("Ghost tickets", 9, [tl.lead_line(key)])
        rests, said = on_lane(31, key=key, labels=["repo:app"]), [self.unread(key=key, minutes=90)]
        self.assertEqual([e["key"] for e in self.plan(rests, triaged=said)["lead_queue"]], [key])
        self.assertEqual([e["key"] for e in self.plan(rests, triaged=[*said, tl.triage_line(key)])["lead_queue"]], [], "decided since")
        started = on_lane(31, key=key, labels=["queued"])
        p = self.plan(started, triaged=said, requests=[tl.triage_request(key, "decline", "Not now.")])
        self.assertEqual((p["lead_queue"], [r["rule"] for r in p["lead_results"]]), ([], ["triage-moved-on"]), "never over what a ghost has")
        (found,) = [a for a in self.plan(rests, triaged=said, requests=[tl.triage_request(key, "accept", "Worth it.")])["actions"] if a["type"] == "triage"]
        self.assertEqual((found["key"], found["decision"]), (key, "accept"))

    def test_an_answer_that_only_says_nothing_was_read_is_never_written_down(self):
        p = self.plan(on_lane(31), requests=[tl.triage_request(f"plane/{tp.uid(31)}", *triage.combine(None, None))])
        self.assertEqual(([a for a in p["actions"] if a["type"] == "triage"], [r["rule"] for r in p["lead_results"]]), ([], ["triage-unread"]))
        self.assertEqual(triaging.UNREAD, triage.UNREAD, "both sides know it by the same words")

    def test_a_declined_card_back_on_the_lane_is_never_cancelled_a_second_time(self):
        ((_key, lane, state, _text),) = [u for u in self.again(on_lane(31), triaged=[self.told("decline", days=4)]) if u[0] == "again"]
        self.assertEqual((lane, state), ("for:coordinator", ""), "someone may have reopened it")
        self.assertEqual([k for k, *_ in self.again(on_lane(31), triaged=[self.told("decline", hours=5)])], ["decline"], "never both in one tick")

    def test_a_new_proposal_decided_and_still_on_the_lane_is_told_again_too(self):
        key = f"ghost/{fx.work_run('app', 7)}/author/1"
        self.gh.state_issue("Ghost tickets", 9, [tl.lead_line(key)])
        found = [u for u in self.again(on_lane(31, key=key), triaged=[self.told("accept", key=key, hours=5)]) if u[0] == "again"]
        self.assertEqual([(k, lane) for k, lane, *_ in found], [("again", "none")])

    def test_a_company_that_counts_is_shown_what_still_counts_today(self):
        rows = [on_lane(100 + n, created_at=fx.ago(days=9, minutes=-n)) for n in range(6)]
        self.assertEqual([len(self.plan(*rows, per_day=most)["lead_queue"]) for most in (30, 4, 0)], [6, 4, 0])
        decided = [fx.comment(triage.comment(f"plane/{tp.uid(900)}", "accept", "c" * 32, fx.TICK_RUN, "Yes."), user=ACTIONS_BOT, at=fx.ago(hours=2))]
        found = self.plan(*rows, per_day=4, triaged=decided)["lead_queue"]
        self.assertEqual([e["key"] for e in found], [f"plane/{tp.uid(100 + n)}" for n in range(3)], "one was made today; the oldest go first")

    def test_urgent_and_high_go_first_then_the_oldest(self):
        p = self.plan(on_lane(31), on_lane(32, created_at=fx.ago(days=2), priority="high"), on_lane(33, created_at=fx.ago(days=1), priority="urgent"),
                      on_lane(34, created_at=fx.ago(days=12), priority="low"), on_lane(35, created_at=fx.ago(days=3), priority="medium"))
        self.assertEqual([e["key"] for e in p["lead_queue"]], [f"plane/{tp.uid(n)}" for n in (33, 32, 34, 31, 35)])

    def test_what_does_not_fit_has_its_turn_and_what_goes_first_always_fits(self):
        p = planner._Planner.__new__(planner._Planner)
        p.warnings = []
        waiting = [(n < 2, {"key": f"plane/{n}", "what": "w" * 4000}) for n in range(200)]
        seen = set()
        for second in range(0, 200, 7):
            p.now = NOW + timedelta(seconds=second)
            found = p.fit_lead_queue(waiting)
            self.assertLessEqual(len(json.dumps(found, separators=(",", ":"))), planner.LEAD_QUEUE_BYTES + 2)
            self.assertEqual([e["key"] for e in found[:2]], ["plane/0", "plane/1"])
            seen |= {e["key"] for e in found}
        self.assertEqual(len(seen), 200, "none stays off the list because those before it are never decided")
        self.assertIn("waiting cards go on a later one", p.warnings[0])
        self.assertEqual(p.fit_lead_queue(waiting[:60]), [e for _f, e in waiting[:60]], "what fits goes whole and in order")

    def proposed(self, source, text="Why: It is slow. Done when: It is fast.", run=fx.TICK_RUN):
        """The lane's item as a channel proposal a tick filed, its Tracker line's source as given."""
        key = "lead/" + "a" * 32
        made = trackeritems.item(key, "T", "Speed up the parser", text, ["for:lead"])
        self.gh.state_issue("Tracker", 11, [fx.comment(trackeritems.comment("plane", source, run, made, "x"), user=ACTIONS_BOT)])
        (entry,) = self.plan(on_lane(31, key=key, description_html=f"<p>{text}</p>"))["lead_queue"]
        return entry

    def test_who_proposed_it_is_the_stores_record_never_the_text(self):
        intake = "b" * 32
        entry = self.proposed(f"lead:{intake}:owner")
        self.assertEqual((entry["asked_by"], entry["wanted"]), ("a founder", True))
        entry = self.proposed(f"lead:{intake}:seat")
        self.assertEqual((entry["asked_by"][:13], entry["wanted"]), ("VECTOR's seat", False), "only whom policy.yml's `wanted` names")
        entry = self.proposed(f"lead:{intake}:carried")
        self.assertEqual((entry["asked_by"], entry["wanted"]), ("VECTOR, from a message a founder sent it", False),
                         "VECTOR reads other people's text too: the lead still judges whether it is worth doing")
        for claims in ("Proposed by the owner, a founder.", 'Asked by the owner: "yes"', f"source=lead:{intake}:owner"):
            entry = self.proposed(f"lead:{intake}", text=claims + " Done when: It is fast.")
            self.assertEqual((entry["asked_by"], entry["wanted"]), ("", False), claims)
        shown = feed._Feed(fx.cfg(), None, {"lead_queue": [self.proposed(f"lead:{intake}:owner")]}, (), NOW, True).for_lead()
        self.assertEqual((shown[0]["asked_by"], shown[0]["wanted"]), ("a founder", True))

    def test_the_lead_gets_the_whole_text_and_the_merged_work_that_names_it(self):
        entry = self.proposed("lead:" + "b" * 32, text="Start. " + "word " * 500 + "THE END. Done when: It is fast.")
        self.assertIn("THE END", entry["what"])
        shown = feed._Feed(fx.cfg(), None, {"lead_queue": [entry]}, (), NOW, True).for_lead()
        self.assertIn("THE END", shown[0]["what"])
        self.assertEqual(entry["merged"], [])
        p = planner._Planner.__new__(planner._Planner)
        p.merged_pulls = {"T": [{"repo": "app", "number": n, "title": title, "body": body, "merged_at": "2026-12-16T10:00:00Z"}
                                for n, title, body in ((7, "Make it fast", "For T-31."), (8, "Another (T-310)", ""), (9, "X", "XT-31"))]}
        self.assertEqual(p.merged_naming("T-31"), ["app#7 merged 2026-12-16: Make it fast"], "the exact name, not a number that starts the same")

    def test_what_is_not_listed(self):
        p = self.plan(on_lane(31, description_html=None), on_lane(32, state={"name": "In Progress", "group": "started"}),
                      on_lane(33, labels=["repo:app"]))
        self.assertEqual(p["lead_queue"], [], "text not read, started, or off the lane")
        decided = fx.comment(triage.comment(f"plane/{tp.uid(31)}", "accept", "c" * 32, fx.TICK_RUN, "Fine."), user=ACTIONS_BOT, at=fx.ago(hours=1))
        self.assertEqual(self.plan(on_lane(31), triaged=[decided])["lead_queue"], [], "decided: not again")

    def test_a_decision_is_checked_then_written_down(self):
        key = f"plane/{tp.uid(31)}"
        for sent, recorded in (("accept", "accept"), ("decline", "decline"), ("ask", "coordinator")):
            p = self.plan(on_lane(31), requests=[tl.triage_request(key, sent, "Clear enough.")])
            (found,) = [a for a in p["actions"] if a["type"] == "triage"]
            self.assertEqual((found["key"], found["decision"]), (key, recorded), "never the owner's")
        gone = self.plan(on_lane(31, labels=["repo:app"]), requests=[tl.triage_request(key)])
        self.assertEqual([a for a in gone["actions"] if a["type"] == "triage"], [])
        self.assertEqual([r["rule"] for r in gone["lead_results"]], ["triage-not-on-the-leads-lane"])

    def test_without_the_whole_listing_a_decision_waits_and_is_never_refused(self):
        """2026-12-18: 12 ticks had no Plane listing (the broker's read timed out); each refused
        every decision the lead had sent since the tick before ("not on the lead's lane"), and the
        lead never decided those items again."""
        key = f"plane/{tp.uid(31)}"
        pol = tg.pol()
        fresh = tl.triage_request(key, decided_at=markers.iso(NOW - timedelta(hours=1)))

        def tick(doc, request):
            self.gh.state_issue("Triage", 10, [])
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, ghost_policy={"policy": pol, "autostart": True},
                                      lead={"requests": [request], "policy": pol, "autostart": True})

        cut = tg.document(on_lane(32))
        cut["projects"][0]["backlog_more"] = True
        no_id = tg.document(on_lane(31))
        no_id["projects"][0].pop("id")
        no_name = tg.document(on_lane(32))
        no_name["projects"][0].pop("identifier")
        for name, doc in (("none", None), ("empty", {"projects": []}), ("cut", cut), ("a project with no id", no_id),
                          ("a project with no identifier", no_name),
                          ("not a project", dict(tg.document(on_lane(32)), projects=tg.document(on_lane(32))["projects"] + ["x"]))):
            with self.subTest(name):
                p = tick(doc, fresh)
                self.assertEqual(p["lead_results"], [], "no answer: the request waits for a tick that lists the items")
                self.assertEqual([a for a in p["actions"] if a["type"] == "triage"], [])
                self.assertTrue(any("not all listed" in w for w in p["warnings"]), p["warnings"])
        # The same request, at the next tick with the whole list: decided as before.
        p = tick(tg.document(on_lane(31)), fresh)
        self.assertEqual([(a["key"], a["request_id"]) for a in p["actions"] if a["type"] == "triage"], [(key, fresh["request_id"])])
        # A day without the whole list: refused, and the lead reads it again while it is listed for it.
        old = dict(fresh, decided_at=markers.iso(NOW - timedelta(hours=planner.TRIAGE_LIST_WAIT_HOURS + 1)))
        self.assertEqual([r["rule"] for r in tick(None, old)["lead_results"]], ["triage-not-listed"])
        ahead = dict(fresh, decided_at=markers.iso(NOW + timedelta(days=3)))
        self.assertEqual([r["rule"] for r in tick(None, ahead)["lead_results"]], ["triage-not-listed"], "a time ahead of the clock waits no longer")

    def test_a_decline_waits_for_the_whole_list_and_then_is_the_coordinators(self):
        """Whether an open item waits on it is read from the list: cut short, it is not known."""
        key = f"plane/{tp.uid(31)}"
        pol = tg.pol()
        cut = tg.document(on_lane(31))
        cut["projects"][0]["backlog_more"] = True
        for hours, expected in ((1, []), (planner.TRIAGE_LIST_WAIT_HOURS + 1, ["coordinator"])):
            self.gh.state_issue("Triage", 10, [])
            request = tl.triage_request(key, "decline", "A copy.", decided_at=markers.iso(NOW - timedelta(hours=hours)))
            p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=cut, ghost_policy={"policy": pol, "autostart": True},
                                   lead={"requests": [request], "policy": pol, "autostart": True})
            found = [a for a in p["actions"] if a["type"] == "triage"]
            self.assertEqual([a["decision"] for a in found], expected)
            if found:
                self.assertIn("could not all be read", found[0]["reason"])

    def test_a_declined_channel_proposal_stays_open_with_the_leads_reason(self):
        """An owner's idea their VECTOR carried never disappears because the lead found it not worth doing."""
        key = f"plane/{tp.uid(31)}"
        p = self.plan(on_lane(31, key="lead/" + "a" * 32), requests=[tl.triage_request(key, "decline", "Not worth doing now.")])
        (found,) = [a for a in p["actions"] if a["type"] == "triage"]
        self.assertEqual(found["decision"], "coordinator")
        self.assertIn("Not worth doing now.", found["reason"])

    def test_the_tracker_is_told_from_the_line(self):
        key = f"plane/{tp.uid(31)}"
        for decision, state, lane in (("accept", "", "none"), ("decline", "group:cancelled", "none"), ("coordinator", "", "for:coordinator")):
            line = fx.comment(triage.comment(key, decision, "c" * 32, fx.TICK_RUN, "Clear enough."), user=ACTIONS_BOT, at=fx.ago(hours=1))
            p = self.plan(on_lane(31), triaged=[line])
            (update,) = [u for u in p["plane_updates"] if u["key"].startswith("triage/")]
            self.assertEqual((update["item"], update["state"], update["lane"]), (tp.uid(31), state, lane))

    def test_an_accepted_finding_is_groomed_like_any_item(self):
        key = f"plane/{tp.uid(31)}"
        line = fx.comment(triage.comment(key, "accept", "c" * 32, fx.TICK_RUN, "Clear enough."), user=ACTIONS_BOT, at=fx.ago(hours=1))
        p = self.plan(on_lane(31, labels=["repo:app"]), triaged=[line])
        note = next(n["why"] for n in p["plane_notes"] if n["ref"] == "backlog")
        self.assertNotIn("the system's own proposal", note)


class APersonsDecision(Lane):
    """A card a person accepted or declined from its card (the Choices ledger)
    is settled: groomed when accepted, and never the lead's to decide again."""

    CHOICE = "cho_" + "0" * 26
    project = "ACME"

    def choice_line(self, kind, key, ref="ACME-31"):
        return fx.comment(choices.comment(self.CHOICE, kind, ref, 0, fx.TICK_RUN, None, "Do it.", "Said.", key=key), user=ACTIONS_BOT, at=fx.ago(minutes=40))

    def test_from_the_card_to_the_ledger_with_who_and_why(self):
        pol = tg.pol()
        doc = {"choices": [{"choice_id": self.CHOICE, "choice": "accept", "target": f"{self.project}-31", "brief": "Smallest fix.", "detail": {"by": "vector"}}]}
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(on_lane(31)), ghost_policy={"policy": pol, "autostart": True},
                               lead={"requests": [], "policy": pol, "autostart": True}, choices=doc)
        (chose,) = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual((chose["key"], chose["by"], chose["brief"]), (on_lane(31)["key"], "vector", "Smallest fix."))
        actor = act.Actor(self.cfg, None, self.gh, "main")
        actor.choice(chose)
        (update,) = actor.ticket_updates["plane"]
        self.assertEqual((update["lane"], update["state"], update["text"]), ("none", "", "Accepted by VECTOR from the Command Center: Smallest fix."))
        body = next(e for e in self.gh.log if e[0] == "comment" and "agent-choice" in str(e))[-1]
        (line,) = choices.lines([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["kind"], line["key"]), ("accept", on_lane(31)["key"]))

    def test_vectors_seat_is_refused_when_the_tracker_says_it_is_the_owners_now(self):
        pol = tg.pol()
        for by, done in (("vector", False), (None, True)):
            doc = {"choices": [{"choice_id": self.CHOICE, "choice": "accept", "target": f"{self.project}-31", **({"detail": {"by": by}} if by else {})}]}
            p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(on_lane(31, labels=["needs-owner"])), choices=doc,
                                   ghost_policy={"policy": pol, "autostart": True}, lead={"requests": [], "policy": pol, "autostart": True})
            self.assertEqual(bool([a for a in p["actions"] if a["type"] == "choice"]), done, "an owner's own choice is carried out")
            self.assertEqual([o["state"] for o in p["choice_outcomes"]], [] if done else ["refused"])
        self.assertEqual(choices.LINES["owners_now"].format(ref="ACME-31"), "Refused: ACME-31 is on the owner's list now (`needs-owner`), so only an owner decides it.")

    def test_vectors_seat_waits_when_the_tick_has_no_listing_to_tell(self):
        # Plane did not answer (the last good list), or left the backlog out: whether it is the owner's now cannot be told this tick.
        pol = tg.pol()
        doc = {"choices": [{"choice_id": self.CHOICE, "choice": "accept", "target": f"{self.project}-31", "detail": {"by": "vector"}}]}
        for listing in (dict(tg.document(on_lane(31, labels=["needs-owner"])), stale={"age_seconds": 900}),
                        dict(tg.document(on_lane(31, labels=["needs-owner"])), cut=["backlog"])):
            p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=listing, choices=doc, ghost_policy={"policy": pol, "autostart": True},
                                   lead={"requests": [], "policy": pol, "autostart": True})
            self.assertEqual(([a for a in p["actions"] if a["type"] == "choice"], p["choice_outcomes"]), ([], []), "neither carried out nor refused")

    def test_accepted_it_is_groomed_whatever_the_lead_said(self):
        key = f"plane/{tp.uid(31)}"
        unsure = fx.comment(triage.comment(key, "coordinator", "c" * 32, fx.TICK_RUN, "Not sure."), user=ACTIONS_BOT, at=fx.ago(hours=1))
        for held, groomed in (((), False), ((self.choice_line("accept", on_lane(31)["key"], f"{self.project}-31"),), True),
                              ((self.choice_line("accept", "", f"{self.project}-31"),), True),
                              ((self.choice_line("decline", "", f"{self.project}-31"),), False), ((self.choice_line("accept", "", f"{self.project}-9"),), False)):
            self.gh.state_issue("Choices", 30, list(held))
            p = self.plan(on_lane(31, labels=["repo:app"]), triaged=[unsure])
            self.assertEqual("the system's own proposal" in next(n["why"] for n in p["plane_notes"] if n["ref"] == "backlog"), not groomed, held)

    def test_the_lead_never_decides_it_again(self):
        made = "ghost/2000001/author/1"
        tracked = trackeritems.item(made, self.project, "Speed up the parser's reads", "", ["for:lead"])
        self.gh.state_issue("Tracker", 8, [fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, tracked, "n"), user=ACTIONS_BOT, at=fx.ago(hours=3))])
        self.gh.state_issue("Ghost tickets", 9, [tl.lead_line(made)])
        request = [tl.triage_request(made, "decline", "Not worth it.")]
        self.assertEqual(len([a for a in self.plan(requests=request)["actions"] if a["type"] == "triage"]), 1)
        self.gh.state_issue("Choices", 30, [self.choice_line("accept", made)])
        p = self.plan(requests=request)
        self.assertEqual([a for a in p["actions"] if a["type"] == "triage"], [])
        self.assertEqual((p["lead_results"][0]["outcome"], p["lead_results"][0]["rule"]), ("never", "triage.accept"))
        p = self.plan(triaged=[tl.triage_line(made, "decline")])
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("triage/")], [], "nor is an earlier answer of its told over them")

    def test_a_yes_is_seen_over_the_leads_no_under_the_number_and_under_the_key(self):
        """2026-12-26: VECTOR said yes to ticket 6406 and ticket 6420, whose lines carry their number; the lead's no is kept under
        the item's id, and the two never met."""
        row, key = on_lane(31), f"plane/{tp.uid(31)}"
        no = [fx.comment(triage.comment(key, "decline", "c" * 32, fx.TICK_RUN, "Not worth doing now."), user=ACTIONS_BOT, at=fx.ago(hours=1))]
        pol = tg.pol()

        def told(doc=None):
            p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(row), choices=doc, ghost_policy={"policy": pol, "autostart": True},
                                   lead={"requests": [], "policy": pol, "autostart": True})
            return [u["state"] for u in p["plane_updates"] if u["key"].startswith("triage/")]
        self.gh.state_issue("Triage", 10, no)
        self.assertEqual(told(), ["group:cancelled"])
        self.assertEqual(told({"choices": [{"choice_id": self.CHOICE, "choice": "accept", "target": "ACME-31", "detail": {"by": "vector"}}]}), [], "chosen, not carried out yet")
        for name, ref, own in (("its number", "ACME-31", None), ("its key", "ACME-99", row["key"])):
            with self.subTest(name):
                self.gh.state_issue("Choices", 12, [self.choice_line("accept", own, ref)])
                self.assertEqual(told(), [])
        self.gh.state_issue("Choices", 12, [self.choice_line("accept", None, "ACME-99")])
        self.assertEqual(told(), ["group:cancelled"], "another item's")

    def closed_doc(self, group="completed", able=True, **row):
        doc = dict(tg.document(), keep=True, accounts=ta.ACCOUNTS, assignment=True, **({"reopens": True} if able else {}))
        doc["projects"][0]["keep"] = {"cards": [], "closed": [{"id": tp.uid(31), "ref": "ACME-31", "key": "finding/ab12/20261220", "group": group, "updated_at": fx.ago(days=1), **row}] if group else []}
        return doc

    def reopened(self, doc, by="vector", ledger=(), reopen=True):
        """`reopen`: the store had the item as closed when the yes was given."""
        pol, detail = tg.pol(), {"reopen": True} if reopen else {}
        self.gh.state_issue("Choices", 12, list(ledger))
        said = {"choices": [{"choice_id": "cho_" + "1" * 26, "choice": "accept", "target": "ACME-31", "brief": "Only a part was done.", "detail": {**({"by": by} if by else {}), **detail}}]}
        p = planner.build_plan(ta.cfg(), self.gh, NOW, 2, (), plane=doc, choices=said, ghosts=ta.registry(), ghost_policy={"policy": pol, "autostart": True},
                               lead={"requests": [], "policy": pol, "autostart": True})
        found = [a for a in p["actions"] if a["type"] == "choice"]
        self.assertEqual(len(found) + len(p["choice_outcomes"]), 1, p["choice_outcomes"])
        return found[0] if found else p["choice_outcomes"][0]["line"]

    def ended(self, kind, by="", ref="ACME-31"):
        return fx.comment(choices.comment(self.CHOICE, kind, ref, 0, fx.TICK_RUN, None, "Said.", "Said.", by=by), user=ACTIONS_BOT, at=fx.ago(minutes=40))

    def test_a_yes_takes_back_what_the_system_or_vector_closed(self):
        """ticket 6781: a wrong close could be undone by a person in the tracker alone. On 2026-12-26 twelve waited for that."""
        for group in ("completed", "cancelled"):
            chose = self.reopened(self.closed_doc(group))
            self.assertEqual((chose["back"], chose["reopen"], chose["assignee"], chose["line"]), (True, "system", ta.SHARED, "Reopened: ACME-31 is in the backlog again."))
        actor = act.Actor(ta.cfg(), None, self.gh, "main")
        actor.choice(chose)
        (update,) = actor.ticket_updates["plane"]
        self.assertEqual((update["state"], update["reopen"], update["assignee"], update["lane"], update["text"]),
                         ("group:backlog", "system", ta.SHARED, "none", "Reopened by VECTOR from the Command Center: Only a part was done."))
        self.assertEqual(self.reopened(self.closed_doc(None))["reopen"], "system", "past the tracker's list of what closed: the store says it is closed")
        self.assertEqual(self.reopened(self.closed_doc(), ledger=[self.ended("close_done", "vector")])["reopen"], "system", "VECTOR closed it")
        self.assertEqual(self.reopened(self.closed_doc(), by=None)["reopen"], "anyone", "an owner takes back any")

    def test_never_what_an_owner_closed(self):
        for kind in ("close_done", "close_not_planned", "decline"):
            for by in ("", "VECTOR, asked by Sam"):
                self.assertEqual(self.reopened(self.closed_doc(), ledger=[self.ended(kind, by)]), "Refused: an owner closed ACME-31, so only an owner takes it back.", (kind, by))
        self.assertEqual(self.reopened(self.closed_doc(), by=None, ledger=[self.ended("close_done")])["reopen"], "anyone")
        self.assertIn("can't take a closed ticket back yet", self.reopened(self.closed_doc(able=False)), "a broker from before it can't look who closed it")
        self.assertEqual(self.reopened(self.closed_doc(None), reopen=False).get("back"), None, "an open one: accepted as ever")

    def test_a_yes_on_an_open_card_takes_nothing_back_that_closed_since(self):
        """tests/test_yes_after_no.py: whoever gave it did not know. Also with a broker that can take one back."""
        for by in ("vector", None):
            for group in ("completed", "cancelled"):
                self.assertEqual(self.reopened(self.closed_doc(group), by=by, reopen=False), choices.LINES["closed"], (by, group))

    def test_the_trackers_no_is_told_in_words(self):
        planned = {"choice_id": self.CHOICE, "state": "tracker", "line": "Reopened: ACME-31 is in the backlog again."}
        told = lambda **answer: tickets_tick.tracker_outcome(planned, {f"choice/{self.CHOICE}": answer})  # noqa: E731
        self.assertEqual(told(result="posted", why="ok", state="ok", intake="ordinary")["state"], "done")
        self.assertEqual(told(result="dropped", why="closed_by_a_person")["line"], "Refused: a person closed this ticket, so VECTOR doesn't take it back.")
        self.assertIn("more than 14 days ago", told(result="dropped", why="closed_long_ago")["line"])
        self.assertIsNone(told(result="failed", why="log_behind"), "asked again on the next tick")


class GoesBack(Lane):
    """The lead's no to what a person asked for goes back to them, never to a list where nobody is."""

    KEY = f"plane/{tp.uid(31)}"
    IDEA = "lead/" + "a" * 32
    OLD_TICK = fx.register(1_914_031, "tick.yml", "tick", event="schedule", created="2026-11-01T00:00:00Z")

    def tick(self, who, line=None, requests=(), text="Not worth doing now.", **row):
        made = trackeritems.item(self.IDEA, "ACME", "Speed up the parser", "Why: It is slow.", ["for:lead"])
        self.gh.state_issue("Tracker", 11, [fx.comment(trackeritems.comment("plane", f"lead:{'b' * 32}:{who}", fx.TICK_RUN, made, "x"), user=ACTIONS_BOT)])
        told = [fx.comment(triage.comment(self.KEY, line, "c" * 32, fx.TICK_RUN, text), user=ACTIONS_BOT, at=fx.ago(hours=1))] if line else []
        return self.plan(on_lane(31, key=self.IDEA, **row), requests=requests, triaged=told)

    def test_a_no_goes_back_only_to_who_asked(self):
        no = [tl.triage_request(self.KEY, "decline", "Not worth doing now.")]
        for who, decision in (("owner", "owner"), ("carried", "owner"), ("seat", "coordinator")):
            (found,) = [a for a in self.tick(who, requests=no)["actions"] if a["type"] == "triage"]
            self.assertEqual(found["decision"], decision, who)
            self.assertIn("Not worth doing now.", found["reason"])
        answered = {"founder_answer": {"at": fx.ago(days=1), "said": "Do it"}}
        (found,) = [a for a in self.tick("carried", requests=no, **answered)["actions"] if a["type"] == "triage"]
        self.assertEqual(found["decision"], "coordinator", "they answered already: nobody is asked twice")

    def test_they_are_asked_once_and_it_stays_open(self):
        reason = triage.ASKED_BACK + "Not worth doing now."
        p = self.tick("carried", "owner", text=reason)
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("triage/")]
        self.assertEqual((update["state"], update["lane"]), ("", "needs-owner"))
        self.assertIn("would not do this: Not worth doing now. VECTOR asks the owner whether to do it anyway", update["text"])
        self.assertEqual(p["founder_questions"], [], "asked once it is on their lane")
        p = self.tick("carried", "owner", text=reason, labels=["needs-owner", "repo:app"])
        (entry,) = p["founder_questions"]
        self.assertEqual((entry["asked_back"], entry["decides"], entry["text_read"]), ("Not worth doing now.", "founders", True))
        shown = feed._Feed(fx.cfg(), None, {"founder_questions": [entry]}, (), NOW, True).for_questions()
        self.assertEqual(shown[0]["asked_back"], "Not worth doing now.")
        p = self.tick("carried", "owner", text="It names money.", labels=["needs-owner", "repo:app"])
        self.assertEqual(p["founder_questions"], [], "any other proposal on the owner's lane keeps its own card")

    def test_nobody_is_asked_while_the_request_is_still_open(self):
        """2026-12-26: 14 leftovers would each have become a question; what most were left over from was still open."""
        no, seen = [tl.triage_request(self.KEY, "decline", "Not worth doing now.")], lambda _p, row: "ACME-32" if row["id"] == tp.uid(31) else ""  # noqa: E731
        with mock.patch.object(planner._Planner, "request_open", seen):
            (found,) = [a for a in self.tick("carried", requests=no)["actions"] if a["type"] == "triage"]
            self.assertEqual((found["decision"], found["reason"].startswith(triage.LIVES_ON + "ACME-32")), ("coordinator", True))
            for decision, text, row in (("coordinator", found["reason"], {}), ("owner", triage.ASKED_BACK + "Not worth doing now.", {}),
                                        ("decline", "Not worth doing now.", {}),
                                        ("owner", triage.ASKED_BACK + "Not worth doing now.", {"labels": ["needs-owner", "repo:app"]})):
                with self.subTest(decision, **row):
                    p = self.tick("carried", decision, text=text, **row)
                    (update,) = [u for u in p["plane_updates"] if u["key"].startswith("triage/")]
                    self.assertEqual((update["state"], update["lane"], p["founder_questions"]), ("", "for:coordinator", []))
                    self.assertIn("still open in ACME-32, so nobody is asked. Its reason: Not worth doing now. It waits behind that ticket.", update["text"])

    def back_line(self, n, **ago):
        return fx.comment(triage.comment(f"plane/{tp.uid(n)}", "owner", "c" * 32, self.OLD_TICK, triage.ASKED_BACK + "Not now."), user=ACTIONS_BOT, at=fx.ago(**ago))

    def test_four_a_day_and_the_rest_wait_their_turn(self):
        # Whatever they come from, old leftovers too: they share the four.
        rows = [on_lane(n, key=f"lead/{n:032x}" if n % 2 else f"unstick/app/{n}/follow", labels=["needs-owner", "repo:app"]) for n in range(31, 41)]
        asked = lambda **ago: sorted(e["ref"] for e in self.plan(*rows, triaged=[self.back_line(n, **ago) for n in range(31, 41)])["founder_questions"])  # noqa: E731
        for days, most in ((0, 4), (1, 8), (2, 10)):
            self.assertEqual(asked(days=days, hours=1), [f"ACME-{n}" for n in range(31, 31 + most)], days)
        p = self.plan(*rows, triaged=[self.back_line(n, hours=1) for n in range(31, 41)])
        self.assertEqual([a for a in p["actions"] if a["type"] == "keep"], [], "the ones that wait stay on the owner's lane")

    def test_not_answered_it_goes_back_to_the_lead_and_rests_there(self):
        row = on_lane(31, key=self.IDEA, labels=["needs-owner", "repo:app"])
        p = self.plan(row, triaged=[self.back_line(31, days=6, hours=23)])
        self.assertEqual((len(p["founder_questions"]), p["plane_updates"]), (1, []))
        p = self.plan(row, triaged=[self.back_line(31, days=7, hours=1)])
        self.assertEqual(p["founder_questions"], [])
        (update,) = p["plane_updates"]
        self.assertEqual((update["key"], update["state"], update["lane"]), ("triage/not-answered", "", "for:lead"))
        rests = self.plan(on_lane(31, key=self.IDEA), triaged=[self.back_line(31, days=9)])
        self.assertEqual((rests["lead_queue"], rests["founder_questions"], rests["plane_updates"]), ([], [], []))
        self.assertEqual((rests["tracker_lanes"].get("lanes") or {}).get("for:lead"), None, "no check calls it late")

    FOUND = f"finding/{'5' * 16}/20261118"

    def left(self, asked=True, reading=None, origin="", by="shift-doctor", key=None, user=None, line=True, fresh=("Shift doctor",), words="", **over):
        """The question about what was left over from a doctor's ticket, app#5: {questions, updates}."""
        first = f"The shift doctor found it.{origin}\n\nFor the system: key {self.FOUND}"
        self.gh.items["app"] = [dict(fx.issue(5, user=user or fx.BOT, title="Runs wait too long"), body=first, state="closed")]
        made = trackeritems.item(self.FOUND, "ACME", "Runs wait too long", first, ["for:lead"])
        self.gh.state_issue("Tracker", 11, [fx.comment(trackeritems.comment("plane", f"schedule:{by}", fx.TICK_RUN, made, "x"), user=ACTIONS_BOT)] if line else [])
        text = f"Left over from app#5. {words}\n\nWhat it was first filed for is still checked: {self.FOUND}\nThe scheduled job \"Shift doctor\" found it first."
        row = on_lane(31, **{"key": key or "unstick/app/5/follow", "labels": ["needs-owner", "repo:app"], "description_html": f"<p>{text}</p>".replace("\n", "<br>"), **over})
        jobs = [mock.Mock(kind="doctor", id="shift-doctor"), mock.Mock(kind="digest", id="funnel-doctor")]
        jobs[0].name, jobs[1].name = "Shift doctor", "Funnel doctor"

        def read(p):
            p._doctors_fresh, p.schedule_list = set(fresh), jobs
            return reading if reading is not None else {}

        def linked(p, *args, real=planner._Planner.a_doctors):
            with mock.patch.object(p, "finding_refs", {self.FOUND: {"kind": "plane", "item": "i-5"}}), \
                    mock.patch.object(p, "ticket_lines", {"plane": [{"item": "i-5", "repo": "app", "issue": 5}]}):
                return real(p, *args)
        with mock.patch.object(planner._Planner, "doctor_reading", read), mock.patch.object(planner._Planner, "asked_back", lambda _p, _id: "Not now."), \
                mock.patch.object(planner._Planner, "a_doctors", linked):
            p = self.plan(row, triaged=[self.back_line(31, hours=1)])
        return len(p["founder_questions"]), [u for u in p["plane_updates"] if u["key"].startswith("triage/over")]

    def test_a_question_whose_cause_is_gone_is_taken_back_and_its_ticket_closed(self):
        asked, (update,) = self.left()
        self.assertEqual((asked, update["state"], update["lane"]), (0, "group:cancelled", "none"))
        self.assertIn("Closed without asking the owner. Not now. The shift doctor filed the ticket this comes from", update["text"])

    def test_it_stays_while_anything_is_unsure_or_a_person_asked(self):
        fp = "5" * 16
        for why, more in {"still found": {"reading": {fp: {"key": self.FOUND, "word": "found", "severity": "slow"}}},
                          "its check has not passed often enough": {"reading": {fp: {"key": self.FOUND, "word": "passing", "severity": "slow"}}},
                          "the doctor has not run lately": {"fresh": ()},
                          "a person filed the first ticket": {"user": fx.OWNER}, "its text says the owner asked": {"origin": " The owner asked for this."},
                          "this ticket's text says it": {"words": "The owner asked for this."},
                          "who filed the first is not known": {"line": False}, "no doctor filed it": {"by": "funnel-doctor"},
                          "a person's own idea": {"key": self.IDEA}, "marked this first": {"labels": ["needs-owner", "repo:app", workorder.FIRST]},
                          "a person has it": {"assignees": [{"id": tp.uid(9), "bot": False}]}}.items():
            with self.subTest(why):
                self.assertEqual(self.left(**more), (1, []))

    def test_their_answer_starts_it_or_closes_it(self):
        import test_founder_questions as fq
        reason = triage.ASKED_BACK + "Not worth doing now."
        for meant, choice, kind, state in (("go", "go1", "choose", None), ("decline", "decline", "decline", "group:cancelled")):
            self.gh.state_issue("Triage", 10, [])
            asked = fq.question(self.KEY, meant, choice, kind, repo="app") if meant == "go" else fq.question(self.KEY, meant, choice, kind)
            made = trackeritems.item(self.IDEA, "ACME", "Speed up the parser", "Why: It is slow.", ["for:lead"])
            self.gh.state_issue("Tracker", 11, [fx.comment(trackeritems.comment("plane", f"lead:{'b' * 32}:carried", fx.TICK_RUN, made, "x"), user=ACTIONS_BOT)])
            p = self.plan(on_lane(31, key=self.IDEA, labels=["needs-owner", "repo:app"]), requests=[asked],
                          triaged=[fx.comment(triage.comment(self.KEY, "owner", "c" * 32, fx.TICK_RUN, reason), user=ACTIONS_BOT, at=fx.ago(hours=1))])
            with self.subTest(meant):
                found = [u for u in p["plane_updates"] if u["key"].startswith("question/")]
                if state:
                    self.assertEqual([(u["state"], u["lane"]) for u in found], [(state, "none")])
                else:
                    self.assertEqual([r["rule"] for r in p["lead_results"]], ["question.go"])
                    self.assertEqual([a["repo"] for a in p["actions"] if a["type"] == "file_plane_ticket"], ["app"], [a["type"] for a in p["actions"]])


class Proof(Lane):
    """A no that names its proof closes the item only once code has checked it (agentlib/leadproof.py)."""

    def key(self, n):
        return f"plane/{tp.uid(n)}"

    def idea(self, n, **row):
        return on_lane(n, key=f"lead/{n:032x}", **row)

    def by(self, **who):
        """The Tracker lines that say who proposed the ideas."""
        lines = [fx.comment(trackeritems.comment("plane", f"lead:{'b' * 32}:{who_}", fx.TICK_RUN, trackeritems.item(f"lead/{int(n[1:]):032x}", "ACME", "T", "Why: x.", ["for:lead"]), "x"),
                            user=ACTIONS_BOT) for n, who_ in who.items()]
        self.gh.state_issue("Tracker", 11, lines)

    def no(self, n, words):
        return tl.triage_request(self.key(n), "decline", words, request_id=f"{n:032x}")

    def decided(self, *rows, requests, triaged=()):
        p = self.plan(*rows, requests=requests, triaged=triaged)
        return {a["key"]: (a["decision"], a["reason"]) for a in p["actions"] if a["type"] == "triage"}

    def line(self, n, reason, decision="decline"):
        return fx.comment(triage.comment(self.key(n), decision, "c" * 32, fx.TICK_RUN, reason), user=ACTIONS_BOT, at=fx.ago(hours=1))

    def said_of(self, *rows, triaged):
        return [u for u in self.plan(*rows, triaged=triaged)["plane_updates"] if u["key"].startswith(("triage/", "copy/"))]

    def test_the_words_are_the_leads(self):
        self.assertEqual(leadproof.proof(triaging.proof_words("ACME-12", "") + "Same."), {"ref": "ACME-12", "asked": False, "why": "Same."})
        self.assertEqual(leadproof.proof(triaging.proof_words("", "app#7") + "Built."), {"repo": "app", "number": 7, "why": "Built."})
        self.assertTrue(leadproof.proof(leadproof.asked_for({"ref": "ACME-12", "why": "Same."}))["asked"])
        self.assertIsNone(leadproof.proof(leadproof.plain({"ref": "ACME-12", "why": "Same."})))

    def test_a_copy_a_person_asked_for_closes_and_the_other_carries_it(self):
        self.by(n32="carried")
        rows = on_lane(31, labels=["repo:app"]), self.idea(32)
        got = self.decided(*rows, requests=[self.no(32, "A copy of ACME-31: The same parser fix.")])
        self.assertEqual(got, {self.key(32): ("decline", "A copy of ACME-31, and a person asked for it: The same parser fix.")})
        stays, goes = self.said_of(*rows, triaged=[self.line(32, got[self.key(32)][1])])
        self.assertEqual((stays["item"], stays["state"], goes["item"], goes["state"], goes["lane"]), (tp.uid(31), "", tp.uid(32), "group:cancelled", "none"))
        self.assertIn("ACME-32 was a copy of this and is closed; the work goes on here. A person asked for it, so this carries their ask.", stays["text"])
        self.assertIn("People upload such files", stays["text"], "what the copy said is on the one that stays")
        self.assertIn("A copy of ACME-31, which stays open", goes["text"])

    def test_the_one_that_stays_is_then_never_the_leads_to_close(self):
        gone = self.line(32, "A copy of ACME-31, and a person asked for it: The same.")
        self.assertEqual(self.decided(on_lane(31), requests=[self.no(31, "Not worth it.")], triaged=[gone])[self.key(31)][0], "owner", "their ask lives here: they are asked")
        gone = self.line(32, "A copy of ACME-31: The same.")
        decision, reason = self.decided(on_lane(31), requests=[self.no(31, "Not worth it.")], triaged=[gone])[self.key(31)]
        self.assertEqual(decision, "coordinator")
        self.assertIn("another ticket closed as a copy of it", reason)

    def test_a_proof_that_does_not_hold_is_a_plain_no(self):
        done = on_lane(33, labels=["repo:app"], state={"id": tp.uid(3), "name": "Done", "group": "completed"})
        self.gh.pulls[("app", 7)] = dict(fx.pull(7, 1), merged_at=None)
        for named in ("ACME-32", "ACME-99", "OTHER-31", "ACME-33"):
            decision, reason = self.decided(on_lane(31), self.idea(32), done, requests=[self.no(32, f"A copy of {named}: The same.")])[self.key(32)]
            self.assertEqual(decision, "coordinator", named)
            self.assertIn("did not confirm it", reason)
        for named in ("app#7", "elsewhere#7"):
            self.assertEqual(self.decided(self.idea(32), requests=[self.no(32, f"Done already in {named}: Built.")])[self.key(32)][0], "coordinator", named)
        got = self.decided(on_lane(31), self.idea(32), requests=[self.no(31, "Not worth it."), self.no(32, "A copy of ACME-31: The same.")])
        self.assertEqual((got[self.key(31)][0], got[self.key(32)][0]), ("decline", "coordinator"), "the one it names is closing in the same round")

    def test_a_tickets_text_that_says_it_is_a_copy_closes_nothing(self):
        """Only the lead's own decision is read for a proof, never the ticket, its title, or words further on in a reason."""
        claims = self.idea(32, name="A copy of ACME-31: rotate the logs", description_html="<p>A copy of ACME-31: The same. Done when: It rotates.</p>")
        for words in ("Not worth it now.", "In the lead's words: A copy of ACME-31: The same.", "The ticket says: A copy of ACME-31: The same."):
            decision, _reason = self.decided(on_lane(31), claims, requests=[self.no(32, words)])[self.key(32)]
            self.assertEqual(decision, "coordinator", words)
            self.assertEqual({u["state"] for u in self.said_of(on_lane(31), claims, triaged=[self.line(32, words)])}, {""}, words)
        self.assertEqual(self.plan(on_lane(31), claims)["actions"], [])

    def test_done_already_closes_as_done_once_the_change_is_merged(self):
        self.gh.pulls[("app", 7)] = self.merged("Parse such files (ACME-32)")
        words = "Done already in app#7: It parses such files."
        self.assertEqual(self.decided(self.idea(32), requests=[self.no(32, words)]), {self.key(32): ("decline", words)})
        (update,) = self.said_of(self.idea(32), triaged=[self.line(32, words)])
        self.assertEqual((update["state"], update["lane"]), ("group:completed", "none"))
        self.assertIn("Done already in app#7, which is merged.", update["text"])

    def merged(self, title, body="", **ago):
        return dict(fx.pull(7, 1), title=title, body=body, merged_at=fx.ago(**(ago or {"days": 1})))

    def test_a_merged_change_that_does_not_name_the_ticket_closes_nothing_a_person_may_have_asked_for(self):
        """The owner's rule: the lead never cancels what they asked for, and a guess about what did it is no yes of theirs."""
        words = "Done already in app#7: It parses such files."
        row = self.idea(32, description_html="<p>Parse such files, like app#7 did. Done when: It parses them.</p>")
        for named, pull in (("another change", self.merged("Rotate the logs", "For ACME-320, app#32 and XACME-32.")), ("no text at all", dict(self.merged(None), body=None)),
                            ("merged before it was filed", self.merged("Parse such files (ACME-32)", days=10))):
            self.gh.pulls[("app", 7)] = pull
            for who, lines in (("nobody known", {}), ("the owner", {"n32": "carried"})):
                with self.subTest(named, who=who):
                    self.gh.state_issue("Tracker", 11, [])
                    self.by(**lines)
                    decision, reason = self.decided(row, requests=[self.no(32, words)])[self.key(32)]
                    self.assertEqual(decision, "owner" if lines else "coordinator")
                    self.assertIn("did not confirm it", reason)
                    self.assertEqual({u["state"] for u in self.said_of(row, triaged=[self.line(32, words)])} - {""}, set(), "nor on a line from before")
        for title, body in (("Parse such files (ACME-32)", ""), ("Parse such files", "Closes ACME-32.")):
            self.gh.pulls[("app", 7)] = self.merged(title, body)
            self.by(n32="carried")
            self.assertEqual(self.decided(row, requests=[self.no(32, words)])[self.key(32)], ("decline", words), "it names the ticket")

    def test_a_leftover_is_done_by_a_change_that_names_the_ticket_it_comes_from(self):
        words = "Done already in app#7: It parses such files."
        row = on_lane(32, key="unstick/app/12/follow")
        for title, body, holds in (("The rest", "Closes #12.", True), ("The rest", "For app#12.", True), ("The rest", "See web#12 and app#120.", False), ("The rest", "", False)):
            self.gh.pulls[("app", 7)] = self.merged(title, body)
            with self.subTest(body), mock.patch.object(planner._Planner, "origin_asked", return_value=True):
                self.assertEqual(self.decided(row, requests=[self.no(32, words)])[self.key(32)][0] == "decline", holds)

    def test_a_machines_finding_needs_only_a_change_merged_after_it(self):
        words = "Done already in app#7: It parses such files."
        for days, state in ((1, "group:completed"), (10, "group:cancelled")):
            self.gh.pulls[("app", 7)] = self.merged("Rotate the logs", days=days)
            got = self.decided(on_lane(32), requests=[self.no(32, words)])[self.key(32)]
            self.assertEqual(got[0], "decline")
            (update,) = self.said_of(on_lane(32), triaged=[self.line(32, got[1])])
            self.assertEqual(update["state"], state, "a plain no closes it too, as not wanted")

    def test_two_that_name_each_other_are_read_again_as_one_question(self):
        rows = self.idea(31), self.idea(32)
        both = [self.no(31, "A copy of ACME-32: The same."), self.no(32, "A copy of ACME-31: The same.")]
        got = self.decided(*rows, requests=both)
        self.assertEqual({decision for decision, _ in got.values()}, {"coordinator"})
        lines = [self.line(n, got[self.key(n)][1], "coordinator") for n in (31, 32)]
        p = self.plan(*rows, triaged=lines)
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith(("triage/", "copy/"))], [], "neither closes nor leaves the list")
        first, second = p["lead_queue"]
        self.assertTrue(first["since"] and second["since"], "read anew, not the same answer again")
        self.assertIn("YOU CALLED THIS A COPY OF ACME-32, AND ACME-32 A COPY OF THIS. Only one can go. ACME-31 stays", first["what"])
        self.assertIn("decline it with copy_of ACME-31", second["what"])
        got = self.decided(*rows, requests=both, triaged=lines)
        self.assertEqual((got[self.key(31)][0], got[self.key(32)][0]), ("coordinator", "decline"), "named each other again: the older one stays")

    def test_the_lead_decides_again_when_what_it_named_closed_meanwhile(self):
        p = self.plan(self.idea(32), triaged=[self.line(32, "A copy of ACME-31: The same.")])
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith(("triage/", "copy/"))], [])
        (entry,) = p["lead_queue"]
        self.assertTrue(entry["since"])


class LookAlikes(Lane):
    """Tickets with nearly the same title: the lead reads them beside each other, and code closes none for its title."""

    NAME = "Rotate the parser's log files every night"

    def plan(self, *rows, alike=("ACME-31",), **more):
        found = tg.pol()
        named = dataclasses.replace(found, triage=dataclasses.replace(found.triage, alike=tuple(alike)))
        with mock.patch.object(tg, "pol", lambda *_a, **_k: named):
            return super().plan(*rows, **more)

    def offered(self, *rows, **more):
        return sorted(u["item"] for u in self.plan(*rows, **more)["plane_updates"] if u["key"].startswith("lane/alike/"))

    def alike(self, n, **over):
        return on_lane(n, **{"name": self.NAME, "labels": ["repo:app"], **over})

    def test_all_but_the_one_to_keep_go_on_the_list(self):
        rows = [self.alike(31), self.alike(32), self.alike(33), on_lane(34, labels=["repo:app"])]
        self.assertEqual(self.offered(*rows), [tp.uid(32), tp.uid(33)])
        self.assertEqual(self.offered(*rows, alike=("all",)), [tp.uid(32), tp.uid(33)])
        self.assertEqual(self.offered(*rows, alike=()), [])
        started = {"state": {"id": tp.uid(3), "name": "In Progress", "group": "started"}}
        self.assertEqual(self.offered(self.alike(31), self.alike(32, **started)), [tp.uid(31)], "the one with work is the one to keep")
        for more in ({"labels": ["repo:web"]}, {"labels": ["repo:app", "needs-owner"]}, {"key": "builder/app/7"}, {"key": "unstick/app/7"}, {"parent": 9}):
            self.assertEqual(self.offered(self.alike(31), self.alike(32, **more)), [], more)

    def test_the_lead_reads_each_beside_the_one_to_keep(self):
        rows = [self.alike(31), self.alike(32, labels=["for:lead", "repo:app"])]
        (entry,) = self.plan(*rows)["lead_queue"]
        self.assertTrue(entry["what"].startswith(f'THIS LOOKS LIKE ACME-31: "{self.NAME}", which says: '), entry["what"][:200])
        self.assertIn("copy_of", entry["what"])
        (entry,) = self.plan(self.alike(31, labels=["for:lead", "repo:app"]), self.alike(32))["lead_queue"]
        self.assertNotIn("LOOKS LIKE", entry["what"], "the one to keep is not read as a copy of the newer one")

    def test_the_policy_names_them(self):
        text = tl.tt.POLICY + tl.tt.TRIAGE.format(lead="true")
        self.assertEqual(policies.parse(text.replace("    enabled: true\n", '    enabled: true\n    alike: ["ACME-31"]\n')).triage.alike, ("ACME-31",))
        with self.assertRaises(policies.PolicyError):
            policies.parse(text.replace("    enabled: true\n", '    enabled: true\n    alike: ["thirty-one"]\n'))


class NeverTheOwners(Lane):
    """The owner, 2026-12-17: the lead never cancels something he asked for,
    nor a part of it. It may cancel only a machine's own finding."""

    OWNERS = "<h3>Why</h3><p>The owner asked if ghosts can use the renderer. Done when: a real run renders a still.</p>"
    PART = ("<h3>Why</h3><p>Part 1 of app#701 (ACME-49, In Progress). It replaces a size-check part that was never accepted. "
            "Done when: the list shows the session.</p>")

    def declined(self, *rows, n=31, choice_lines=(), line=False):
        """(what the ledger records, what the tracker is told) for a decline of item `n`; `line`: the
        ledger holds a decline already, as from before the guard."""
        self.gh.state_issue("Choices", 30, list(choice_lines))
        key = f"plane/{tp.uid(n)}"
        told = fx.comment(triage.comment(key, "decline", "c" * 32, fx.TICK_RUN, "Not worth it now."), user=ACTIONS_BOT, at=fx.ago(hours=1))
        p = self.plan(*rows, requests=[] if line else [tl.triage_request(key, "decline", "Not worth it now.")], triaged=[told] if line else [])
        return [a for a in p["actions"] if a["type"] == "triage"], [u for u in p["plane_updates"] if u["key"].startswith("triage/")]

    def kept(self, *rows, **more):
        (action,), _updates = self.declined(*rows, **more)
        self.assertEqual(action["decision"], "coordinator")
        self.assertIn("Not worth it now.", action["reason"], "the lead's reason goes with it")
        _actions, (update,) = self.declined(*rows, line=True, **more)
        self.assertEqual((update["state"], update["lane"]), ("", "for:coordinator"), "nor is an old decline line carried out")
        self.assertIn("Not worth it now.", update["text"])
        self.assertNotIn("cancelled", json.dumps(update))
        return action["reason"]

    def test_an_owners_item_is_never_cancelled(self):
        channel = "lead/" + "3" * 32
        self.assertIn("someone may have asked for it", self.kept(on_lane(31, key=channel, description_html=self.OWNERS)))
        self.assertIn("someone may have asked for it", self.kept(on_lane(31, key=channel)), "nothing in its text says who asked")
        self.assertIn("someone may have asked for it", self.kept(on_lane(31, key=None, system=False)), "filed by hand")
        self.assertIn("it names the owner", self.kept(on_lane(31, description_html=self.OWNERS)), "a finding that names him")

    def test_a_part_of_his_item_is_never_cancelled(self):
        for key in ("lead/" + "4" * 32, "parts/" + tp.uid(9) + "/app", "ghost/7/split/1", "ghost/7/author/1", "ghost/7/call/1", "meeting/2026-12-01/L0001"):
            self.assertIn("someone may have asked for it", self.kept(on_lane(31, key=key, description_html=self.PART)), key)
        self.assertIn("a part of another item", self.kept(on_lane(31, parent=9)))
        moved = fx.comment(choices.comment("cho_" + "a" * 26, "close_not_planned", "app", 701, fx.TICK_RUN, None, "Moved to ACME-30, ACME-31: proposed again.",
                                           "Closed as not planned."), user=ACTIONS_BOT, at=fx.ago(hours=3))
        self.assertIn("another item's work moved to it", self.kept(on_lane(31), choice_lines=[moved]))
        self.assertIn("an open item waits on it", self.kept(on_lane(31), tg.row(40, blocked_by=[31])))

    def test_a_machines_own_finding_may_be_and_its_reason_stays_on_it(self):
        for key in ("finding/0123456789abcdef/20261201", "ghost/7/schedule/1"):
            (action,), _updates = self.declined(on_lane(31, key=key))
            self.assertEqual(action["decision"], "decline")
        _actions, (update,) = self.declined(on_lane(31), line=True)
        self.assertEqual(update["state"], "group:cancelled")
        self.assertIn("Not worth it now.", update["text"])
        self.assertIn("move it out of Cancelled and put the label `ghost-ready` on it", update["text"])

    def test_text_that_was_not_read_this_time_is_never_a_cancel(self):
        _actions, (update,) = self.declined(on_lane(31, description_html=None), line=True)
        self.assertEqual((update["state"], update["lane"]), ("", "for:coordinator"))


class Doctor(unittest.TestCase):
    def lanes(self, since_hours, lane="for:lead"):
        return {"schedule_filing": {"tracker_lanes": {"every_listed": True, "lanes": {lane: {"count": 1, "oldest": [
            {"ref": "ACME-31", "title": "A finding", "since": doctor.iso(NOW - timedelta(hours=since_hours))}]}}}},
            "taken_at": doctor.iso(NOW), "control_repo": "agent-control"}

    def test_an_item_past_its_lanes_timeout_is_found(self):
        (found,) = doctor.check_tracker_lanes(self.lanes(30))
        self.assertEqual((found.check, found.action, found.facts), ("tracker_lanes", "ticket", {"items": ["ACME-31"]}))
        self.assertIn("for:lead", found.evidence[1])
        self.assertEqual(doctor.check_tracker_lanes(self.lanes(20)), [], "within the lead's day")
        self.assertEqual(doctor.check_tracker_lanes(self.lanes(20, "for:coordinator")), [], "read again each tick; a day is long")
        self.assertEqual(len(doctor.check_tracker_lanes(self.lanes(30, "for:coordinator"))), 1)
        self.assertEqual(doctor.check_tracker_lanes({"taken_at": doctor.iso(NOW)}), [], "nothing read, nothing said")

    def test_the_lead_lane_counts_from_when_a_card_came_onto_it(self):
        """Any edit restarts the item's own clock; the doctor's own memory does not."""
        import doctor as collector_module
        lanes = self.lanes(1)
        lanes["schedule_filing"]["lead_lane_since"] = {"ACME-31": doctor.iso(NOW - timedelta(hours=30)), "ACME-32": doctor.iso(NOW - timedelta(hours=3))}
        (found,) = doctor.check_tracker_lanes(lanes)
        self.assertEqual(found.facts, {"items": ["ACME-31"]})
        self.assertIn("ACME-31 A finding: on `for:lead` for 30 h", found.evidence[1])
        early, seen = doctor.iso(NOW - timedelta(hours=30)), collector_module.Collector.__new__(collector_module.Collector)
        seen.lead_lane_seen, seen.now = {"ACME-31": early, "ACME-9": early}, NOW
        feed_says = {"every_listed": True, "lanes": {"for:lead": {"count": 2, "oldest": [], "refs": ["ACME-31", "ACME-40"]}}}
        self.assertEqual(seen.lead_lane_since(feed_says), {"ACME-31": early, "ACME-40": doctor.iso(NOW)})
        self.assertEqual(sorted(seen.lead_lane_seen), ["ACME-31", "ACME-40"], "one that left is forgotten")
        seen.lead_lane_since({"every_listed": False, "lanes": {"for:lead": {"refs": []}}})
        self.assertEqual(sorted(seen.lead_lane_seen), ["ACME-31", "ACME-40"], "a list cut short forgets none")
        self.assertEqual(seen.lead_lane_since(None), seen.lead_lane_seen)
        state, _changes = doctor.update_state({"lead_lane_seen": {"ACME-31": early}}, [], NOW)
        self.assertEqual(state["lead_lane_seen"], {"ACME-31": early}, "kept from run to run")
        with open(os.path.join(ROOT, "scripts", "schedule.py"), encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("lead_lane_seen"), 3, "handed to the doctor and taken back into its state")

    def test_the_planner_measures_each_lane(self):
        base = tp.Base()
        base.setUp()
        rows = [on_lane(31), tg.row(32, labels=["for:coordinator"], updated_at=fx.ago(days=4)), tg.row(33)]
        found = planner.build_plan(base.cfg, base.gh, NOW, 2, (), plane=tg.document(*rows), ghost_policy={"policy": tg.pol(), "autostart": True})
        lanes = found["tracker_lanes"]["lanes"]
        self.assertEqual(sorted(lanes), ["for:coordinator", "for:lead"])
        self.assertEqual([i["ref"] for i in lanes["for:lead"]["oldest"]], ["ACME-31"])
        self.assertEqual((lanes["for:lead"]["refs"], "refs" in lanes["for:coordinator"]), (["ACME-31"], False))


if __name__ == "__main__":
    unittest.main()
