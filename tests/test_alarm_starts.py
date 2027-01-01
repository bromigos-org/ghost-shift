"""An alert's fix starts by itself (docs/events.md, "Lab alerts"; agentlib/policy.py
`Counters.alarm`, planner `alarm_start`, `alarm_room`). The owner: alerts are the agents'
own events and start work without asking. A lab-alert ticket names no files, so `no-paths`
held every one of them for the lead (ticket 4532 sat in Backlog so for days). Now a `fix`
the event bus filed from fixed words, whose alert fires now, starts; critical ones first;
a flood never takes every slot the system's own tickets have; a money alert's
investigation still always asks; an alert that cleared before its run began closes its
ticket. Fixtures only."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import test_ghost_tickets as tg
from agentlib import ghosttickets, markers, planner, policy as policies

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
import tickkeeper  # noqa: E402
import relay  # noqa: E402  (the broker's own ticket for a lab alert)

SOURCE = relay.parse_events_config(json.dumps({"businesses": {"example": {"sources": [
    {"name": "lab-alerts", "kind": "alertmanager", "arrives": "lab", "facts": {"repo": {"from": "alertname", "map": {"*": "app"}}},
     "rules": [{"when": {"type": ["alert.firing", "alert.resolved"]}, "then": ["ticket"]}]}]}}}), {"example"}).businesses["example"]["lab-alerts"]


def lab_alert(name="BackupMissing", severity="warning", job="litellm-postgres-backup", start=True):
    facts = {"alertname": name, "severity": severity, "namespace": "litellm", "job": job, "state": "firing"}
    payload = {"delivery": "am-0d8f4e4c0e1e9639-20261220T125000Z", "subject": "alert/group-0d8f4e4c0e1e9639"}
    return relay.lab_alert_ticket(SOURCE, payload, facts, "app", start)


class TheRepository(unittest.TestCase):
    def test_an_alert_named_in_the_map_goes_there_and_the_rest_to_the_rest_s(self):
        """As the lab has it: Helm writes the map's keys sorted, `*` first."""
        source = dataclasses.replace(SOURCE, repo_map=(("*", "lab"), ("SessionTicksNotStored", "app")))
        self.assertEqual([source.repo_for({"alertname": name}) for name in ("SessionTicksNotStored", "BackupMissing")], ["app", "lab"])


class ThePolicy(unittest.TestCase):
    def request(self, kind="fix"):
        entry = tg.items({**lab_alert(), "kind": kind})[0]
        return ghosttickets.as_request(entry, "ghost/1/event/1", ("control", 0), "acme", markers.iso(NOW))

    def check(self, request, **over):
        counters = dict(autostart=True, today=NOW.date(), repo_in_scope=True, repo_has_checks=True, repo_private=True)
        counters.update(over)
        return policies.check(request, fx.cfg(), policies.parse(tg.POLICY), policies.Counters(**counters))

    def test_a_firing_alerts_fix_needs_no_paths_and_nothing_else_changes(self):
        self.assertEqual(self.check(self.request()), ("propose", "no-paths"), "as before, unless its alert fires now")
        self.assertEqual(self.check(self.request(), alarm=True), ("start", "start_alone.fix"))
        self.assertEqual(self.check(self.request("ops"), alarm=True), ("propose", "kind-unknown"), "a money alert's investigation never starts")
        self.assertEqual(self.check(self.request(), alarm=True, autostart=False), ("propose", "autostart-off"))
        self.assertEqual(self.check(self.request(), alarm=True, open=3), ("propose", "limit.open_at_once"))


class TheTick(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        # As policy.yml has it since 2026-12-21: no count of open starts a repository (the merge queue takes one at a time).
        self.policy = policies.parse(tg.POLICY + "limits:\n  per_repo_at_once: none\n")

    def line(self, *tickets):
        entries = tg.items(*tickets)
        self.gh.state_issue("Reviews", 4, [fx.comment(ghosttickets.request_comment("control", 0, 0, fx.TICK_RUN, "event", entries), user=ACTIONS_BOT,
                                                      at=fx.ago(minutes=5))])
        return [ghosttickets.key(fx.TICK_RUN, "event", n) for n in range(1, len(tickets) + 1)]

    def plan(self, events, lines=()):
        if lines:
            self.gh.state_issue("Ghost tickets", 9, list(lines))
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), event_tickets=events,
                                  ghost_policy={"policy": self.policy, "autostart": True})

    def filed(self, p):
        return {a["key"]: (a["outcome"], a["rule"]) for a in p["actions"] if a["type"] == "file_ghost_ticket"}

    def test_it_starts_while_its_alert_fires_and_waits_for_the_lead_once_it_does_not(self):
        (made,) = self.line(lab_alert())
        firing = self.filed(self.plan({"tickets": [], "closes": [], "open": [made]}))
        self.assertEqual(firing[made], ("start", "start_alone.fix"))
        quiet = self.filed(self.plan({"tickets": [], "closes": [], "open": []}))
        self.assertEqual(quiet[made], ("propose", "no-paths"), "its alert cleared before it was decided: nothing to fix")
        unknown = self.filed(self.plan(None))
        self.assertEqual(unknown[made], ("propose", "no-paths"), "no word from the bus this tick: nothing starts for an alert")

    def test_the_broker_s_own_watches_start_as_a_critical_alert_does(self):
        """2026-12-25: "The session store takes no tick" lay in the Backlog for thirteen hours, a proposal for the lead."""
        stored = tickkeeper.stored_ticket("acme/app", {"last": 0.0, "run": "1", "failing": 60.0, "failed": 1860.0, "batches": 12}, 43, True)
        doctor = tickkeeper.silent_ticket("acme/app", "shift-doctor", 3600, 7, 0.0, 121)
        made = self.line(stored, doctor)
        firing = {"tickets": [], "closes": [], "open": list(made)}
        self.assertEqual([self.filed(self.plan(firing))[m] for m in made], [("start", "start_alone.fix")] * 2)
        self.assertEqual(self.filed(self.plan({**firing, "open": []}))[made[0]], ("propose", "no-paths"), "it is over: the lead's")
        # The issue it is filed as: first in the order, and asked nothing before its first start, while it lasts.
        body = f"### Why it matters\n\n{stored['why']}\n\n---\nFor the system: key {made[0]}"
        maker = planner._Planner.__new__(planner._Planner)
        maker.cfg, maker.event_in, maker.now = fx.cfg(), firing, NOW
        maker.open_issues = {"app": {7: {"number": 7, "user": {"login": fx.BOT}, "body": body, "created_at": fx.ago(minutes=5)},
                                     8: {"number": 8, "user": {"login": "someone"}, "body": body, "created_at": fx.ago(minutes=5)}}}
        self.assertEqual([maker.repairs_alarm("app", n) for n in (7, 8, 9)], [True, False, False], "never by anyone else's words")
        maker.event_in = {**firing, "open": []}
        self.assertFalse(maker.repairs_alarm("app", 7), "it is over")

    def test_a_money_alerts_investigation_always_asks(self):
        (made,) = self.line({**lab_alert("GatewayCreditsLow", "critical", start=False), "kind": "ops"})
        self.assertEqual(self.filed(self.plan({"tickets": [], "closes": [], "open": [made]}))[made][0], "propose")

    def test_a_flood_takes_half_the_system_s_room_and_critical_alerts_go_first(self):
        """Room 3 (policy.yml `open_at_once` here): warnings take at most 1 slot, criticals all 3."""
        made = self.line(lab_alert("BackupMissing"), lab_alert("KubeJobFailed", job="report"), lab_alert("TargetDown", "critical", job="gateway"))
        decided = self.filed(self.plan({"tickets": [], "closes": [], "open": list(made),
                                        "levels": {made[0]: "warning", made[1]: "warning", made[2]: "critical"}}))
        self.assertEqual([decided[m][0] for m in made], ["start", "propose", "start"])
        self.assertEqual(decided[made[1]][1], "event.open_at_once", "held, decided again every tick, starts once there is room")
        self.assertIn("event.open_at_once", ghosttickets.HELD_RULES)

    def test_one_held_starts_once_room_frees(self):
        (made,) = self.line(lab_alert())
        held = tg.ghost_line(made, issue=0, outcome="propose", rule="event.open_at_once", origin=("control", 0), title=lab_alert()["title"])
        decided = self.filed(self.plan({"tickets": [], "closes": [], "open": [made]}, lines=[held]))
        self.assertEqual(decided[made], ("start", "queued.start_alone.fix"))


if __name__ == "__main__":
    unittest.main()


# ---- the tracker's side: a firing alert's fix waiting in Plane is promoted with no person (ticket 4532, 4357, 4347)

import test_groom as groom_t  # noqa: E402
import test_groom_system as groom_s  # noqa: E402
import test_nothing_waits_on_a_session as lane_t  # noqa: E402
import test_plane as tp  # noqa: E402
from unittest import mock  # noqa: E402

ALERT_TEXT = ("<h3>What this is</h3><p>A lab alert fired: {name} in litellm for the job litellm-postgres-backup. The agents look at it and fix what "
              "it points at.</p><h3>Why it matters</h3><p>The lab alert {name} fired (severity warning) in litellm for the job "
              "litellm-postgres-backup. Alertmanager sent it to the agents through lab-alerts.</p>"
              "<h3>If you accept</h3><p>A ghost reads the alert's rule and what it measures, makes the smallest change that fixes it, and opens a "
              "pull request.</p><h3>If you decline</h3><p>Nothing changes: the alert keeps firing in Alertmanager.</p>"
              "<h3>Size and risk</h3><p>Small: a fix by pull request, reviewed and merged on green like any other; nothing spends money.</p>"
              "<h3>Details for whoever does the work</h3><p>Repository: app. Kind: {kind}. Done when: the cause is fixed by a merged pull request "
              "and the alert has resolved.</p>")
OPS_ACCOUNT = {"id": "55555555-5555-4555-8555-555555555555", "ghost": "ops", "bot": True}


class TheTracker(tp.Base):
    filed = lane_t.Lane.filed
    triage = ()

    def alert_row(self, n, name, key, state=("Backlog", "backlog"), assignees=(), kind="fix", labels=("for:lead",), repo="app"):
        text = ALERT_TEXT.format(name=name, kind=kind).replace("Repository: app.", f"Repository: {repo}.")
        if name.startswith("ArgoCD"):
            # As ticket 4532 was filed: every Argo CD app's alert in `argocd`, naming none.
            text = text.replace(" in litellm for the job litellm-postgres-backup", " in argocd")
        return groom_t.row(n, name=f"Fix what the alert {name} points at", labels=[*labels, f"kind:{kind}"], system=True,
                           key=key, state={"name": state[0], "group": state[1]}, assignees=list(assignees), description_html=text)

    def promoted(self, *rows, firing=(), events=True, fill=False, ledger=(), more=None):
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, list(ledger))
        self.gh.state_issue("Triage", 12, list(self.triage))
        self.gh.state_issue("Choices", 30, [])
        # The system's own tickets' share of the slots as policy.yml has it: 6 (24 slots, 25%); warnings take 3.
        policy = groom_t.pol(groom_t.GROOM.replace("per_tick: 2", "per_tick: 3") + ("  fill: true\n" if fill else "")
                             + "limits:\n  open_at_once: 6\n  per_repo_at_once: none\n")
        with mock.patch.object(planner._Planner, "groom_pulls", lambda *_a, **_k: {"ACME": []}):
            p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=groom_t.document(*rows), ghost_policy={"policy": policy, "autostart": True},
                                   event_tickets={"tickets": [], "closes": [], "open": list(firing), **(more or {})} if events else None)
        self.last = p
        # Promoted: filed for a ghost with the start label, as many a tick as the tracker's `per_tick` (2 here), the rest the next.
        promoted = next((line for line in p["groom_report"] if line.startswith("Promoted: ")), "")
        return sorted(re.findall(r"ACME-[0-9]+", promoted.split(" (")[0]))

    def test_the_three_real_tickets_each_start_with_no_person(self):
        """ticket 4532 sat in Backlog for the lead; the watch moved ticket 4357 (Shipping) and ticket 4347 (cancelled by Ops · Otto)
        back to Todo with the ops ghost on them. While their alerts fire, grooming promotes each to a ghost."""
        rows = (self.alert_row(4532, "ArgoCDSyncFailed", "ghost/50898982460/event/2"),
                self.alert_row(4357, "BackupMissing", "ghost/50626964307/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT]),
                self.alert_row(4347, "KubeJobFailed", "ghost/50621988113/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT]))
        keys = ["ghost/50898982460/event/2", "ghost/50626964307/event/1", "ghost/50621988113/event/1"]
        # ticket 4357 and 4347 are one workload (the backup): one run at a time. The first tick takes 4532 and one of them.
        first = self.promoted(*rows, firing=keys)
        self.assertEqual(len(first), 2)
        self.assertIn("ACME-4532", first)
        self.assertIn("a live alarm", next(line for line in self.last["groom_report"] if line.startswith("Promoted: ")))
        # The first backup run ended (its issue closed); the other's alert still fires: it is promoted then.
        rest = [row for row in rows[1:] if f"ACME-{row['sequence_id']}" not in first]
        self.assertEqual(self.promoted(*rest, firing=keys), [f"ACME-{rest[0]['sequence_id']}"])
        self.assertEqual(self.promoted(*rows, firing=()), [], "their alerts cleared: nothing to fix, nothing starts (the watch closes them)")
        self.assertEqual(self.promoted(*rows, events=False), [], "no word from the bus this tick: nothing starts for an alert")

    def test_a_restarted_broker_that_has_not_read_what_fires_holds_them_as_not_known(self):
        """2026-12-22: right after a broker restart the tick counted the alert tickets quiet. Until the broker
        has read what fires (`known: false`) they wait, said as not known; the next tick decides."""
        row = self.alert_row(4347, "KubeJobFailed", "ghost/50621988113/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT])
        self.assertEqual(self.promoted(row, firing=[], more={"known": False}), [])
        report = " ".join(self.last["groom_report"])
        self.assertIn("1 is an alert's fix the bus cannot yet say fires", report)
        self.assertNotIn("alarm-quiet", report)
        self.assertNotIn("Alert tickets the bus does not list as firing", report)
        self.assertEqual(self.promoted(row, firing=["ghost/50621988113/event/1"], more={"known": True}), ["ACME-4347"], "known: it starts")

    def test_one_whose_alert_fires_and_whose_text_was_not_read_is_never_counted_quiet(self):
        """2026-12-26: eight stood so, one for four days, and the line above said the bus keeps no entry of them."""
        row = self.alert_row(5242, "KubeJobFailed", "ghost/51240877609/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT])
        del row["description_html"]
        self.assertEqual(self.promoted(row, firing=["ghost/51240877609/event/1"]), [])
        report = " ".join(self.last["groom_report"])
        self.assertIn("1 its text was not read this tick", report)
        self.assertNotIn("alarm-quiet", report)
        self.assertNotIn("Alert tickets the bus does not list as firing", report)

    def test_the_tick_says_which_alert_tickets_it_counted_quiet_and_why(self):
        rows = (self.alert_row(4347, "KubeJobFailed", "ghost/50621988113/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT]),
                self.alert_row(4545, "NodeDiskIOSaturation", "ghost/50918483758/event/2"),
                self.alert_row(4532, "ArgoCDSyncFailed", "ghost/50898982460/event/2"))
        self.promoted(*rows, firing=[], more={"left_out": {"ghost/50621988113/event/1": {"why": "closed", "at": "2026-12-22T11:45:00Z"},
                                                           "ghost/50918483758/event/2": {"why": "dropped"}}})
        (line,) = [l for l in self.last["groom_report"] if l.startswith("Alert tickets the bus does not list as firing")]
        self.assertEqual(line, "Alert tickets the bus does not list as firing: ghost/50621988113/event/1 closed at 2026-12-22T11:45:00Z; "
                               "ghost/50898982460/event/2 missing (the bus keeps no entry: a week without news, or never recorded); "
                               "ghost/50918483758/event/2 dropped.")

    def test_bromi_4357_is_promoted_again_after_its_merged_fix_did_not_clear_the_alert(self):
        """Its copy app#501 closed at the merge of the wrong fix; the watch moved the item back to Todo while BackupMissing fires.
        A merge that names it is not done for it, and a fresh copy is filed."""
        row = self.alert_row(4357, "BackupMissing", "ghost/50626964307/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT])
        self.assertEqual(self.promoted(row, firing=["ghost/50626964307/event/1"], ledger=[tp.ledger_line(issue=501, n=4357)]), ["ACME-4357"])
        self.assertEqual(len(self.filed(self.last)), 1, "a fresh copy for a ghost")
        self.assertEqual(self.promoted(row, firing=[], ledger=[tp.ledger_line(issue=501, n=4357)]), [], "cleared: nothing starts")

    def test_it_passes_the_tracker_s_door_within_the_alerts_own_room(self):
        """2026-12-26: 47 stood ready under an `open_at_once` of 32, so no alert's fix was promoted at all."""
        keys = [f"ghost/{n}/event/1" for n in range(1, 6)]
        rows = [self.alert_row(n, f"Alert{n}", key, ("Todo", "unstarted"), [OPS_ACCOUNT]) for n, key in enumerate(keys, 1)]
        for n, row in enumerate(rows, 1):
            row["description_html"] = row["description_html"].replace("litellm-postgres-backup", f"job-{n}")
        other = groom_t.row(9)
        with mock.patch.object(planner._Planner, "unstarted_mirrors", lambda *_a: 47):
            self.assertEqual(len(self.promoted(other, *rows, firing=keys)), 3, "half the system's room of 6, and no other item")
            self.assertEqual(len(self.filed(self.last)), 2, "filed for a ghost too, as many a tick as `per_tick`: that door counts the same pile")
            self.assertEqual([u["key"] for u in self.last["plane_updates"] if u["key"].startswith("waiting/")], [])
            self.assertNotIn("ACME-9", " ".join(line for line in self.last["groom_report"] if line.startswith("Promoted: ")))
            self.assertEqual(self.promoted(*rows, firing=[]), [], "over before it started: behind the door again")

    def tried(self, copies, starts=(), triage=(), labels=(), **over):
        """#5242's item, whose alert fires, after these GitHub copies and starts on them."""
        key = "ghost/51240877609/event/1"
        row = self.alert_row(5242, "ForgejoJobHasNoRunner", key, ("Todo", "unstarted"), [OPS_ACCOUNT], labels=labels)
        self.gh.state_issue("Runs", 3, [fx.started("app", issue, at=fx.ago(hours=hours)) for issue, hours in starts])
        self.triage = triage
        lines = [tp.ledger_line(issue=issue, n=5242, at=fx.ago(hours=hours)) for issue, hours in copies]
        promoted = self.promoted(row, firing=[key], ledger=lines, **over)
        moved = [u for u in self.last["plane_updates"] if u["key"].startswith("lane/alarm-tried/")]
        return promoted, moved

    def test_one_tried_as_often_as_a_ticket_is_goes_to_the_lead_and_a_new_spell_starts_nothing(self):
        """ticket 5242: its alert fired 200 times in four days. Each copy whose alert cleared before a run began is one try."""
        self.assertEqual(self.tried([(501, 40), (502, 30), (503, 20)])[0], ["ACME-5242"], "three tries: the fourth")
        for name, copies, starts in (("it came and went", [(501, 40), (502, 30), (503, 20), (504, 10)], ()),
                                     ("one copy, four runs", [(501, 40)], [(501, n) for n in (39, 38, 37, 36)]),
                                     ("two copies", [(501, 40), (502, 20)], [(501, 39), (501, 38), (501, 37), (502, 19)])):
            with self.subTest(name):
                promoted, (moved,) = self.tried(copies, starts)
                self.assertEqual((promoted, moved["lane"]), ([], "for:lead"))
                self.assertIn("it was tried 4 times, and its alert fires again", moved["text"])
                self.assertIn("1 is an alert's fix that was tried as often as a ticket is", " ".join(self.last["groom_report"]))
                self.assertEqual(self.tried(copies, starts, labels=("for:lead",)), ([], []), "on the lead's list: said once, and it starts nothing")

    def test_only_the_lead_s_yes_since_starts_the_count_again(self):
        copies = [(501, 40), (502, 30), (503, 20), (504, 10)]
        for decision, hours, want in (("accept", 5, ["ACME-5242"]), ("accept", 50, []), ("decline", 5, [])):
            with self.subTest(decision=decision, hours=hours):
                said = groom_s.accepted("ghost/51240877609/event/1", decision=decision, at=fx.ago(hours=hours))
                promoted, moved = self.tried(copies, triage=[said])
                self.assertEqual(promoted, want)
                self.assertEqual(len(moved), int(hours == 50), "a word from before its last try is no answer to it")

    def test_one_whose_alert_is_over_and_that_is_not_the_broker_s_to_close_goes_to_the_lead(self):
        key = "ghost/50626964307/event/1"
        said = {"why": "silent", "at": "2026-12-23T07:46:00Z"}
        for kept, want, ledger in (("it has a change of its own, app#7", ["for:lead"], ()), (None, [], ()),
                                   ("it has a change of its own, app#7", ["for:lead"], [tp.ledger_line(issue=501, n=4357)])):
            with self.subTest(kept=kept, copy=bool(ledger)):
                row = self.alert_row(4357, "BackupMissing", key, ("Todo", "unstarted"), [OPS_ACCOUNT], labels=())
                self.assertEqual(self.promoted(row, more={"left_out": {key: {**said, **({"kept": kept} if kept else {})}}}, ledger=ledger), [])
                moved = [u for u in self.last["plane_updates"] if u["key"].startswith("lane/alarm-over/")]
                self.assertEqual([u["lane"] for u in moved], want)
                if moved:
                    self.assertIn("its alert was last seen firing 2026-12-23T07:46:00Z and does not fire now, no word that it resolved came, and it has a "
                                  "change of its own, app#7", moved[0]["text"])

    def test_one_run_per_workload_while_its_fix_is_open(self):
        self.gh.items.setdefault("app", []).append(dict(fx.issue(90, ("agent-filed", "agent-ready"), user=fx.BOT, title="Fix BackupMissing"),
                                                         body="The lab alert BackupMissing fired (severity warning) in litellm for the job "
                                                              "litellm-postgres-backup.\n\n---\nFor the system: key ghost/50626964307/event/1"))
        row = self.alert_row(4347, "KubeJobFailed", "ghost/50621988113/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT])
        self.assertEqual(self.promoted(row, firing=["ghost/50621988113/event/1"]), [])

    def test_an_outsiders_issue_naming_the_workload_holds_nothing(self):
        self.gh.items.setdefault("app", []).append(dict(fx.issue(91, (), user="someone-else", title="Look at this"),
                                                         body="The lab alert BackupMissing fired (severity warning) in litellm for the job "
                                                              "litellm-postgres-backup. key ghost/1/event/1"))
        row = self.alert_row(4347, "KubeJobFailed", "ghost/50621988113/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT])
        self.assertEqual(self.promoted(row, firing=["ghost/50621988113/event/1"]), ["ACME-4347"])

    def test_a_workload_s_first_ticket_held_by_a_person_leaves_the_second_free(self):
        person = {"id": "88888888-8888-4888-8888-888888888888", "ghost": None, "bot": False}
        rows = (self.alert_row(4357, "BackupMissing", "ghost/50626964307/event/1", ("Todo", "unstarted"), [person]),
                self.alert_row(4347, "KubeJobFailed", "ghost/50621988113/event/1", ("Todo", "unstarted"), [OPS_ACCOUNT]))
        self.assertEqual(self.promoted(*rows, firing=["ghost/50626964307/event/1", "ghost/50621988113/event/1"]), ["ACME-4347"])

    def test_an_alert_s_fix_never_starts_any_other_way(self):
        """Not by a free writer, not off the queue: only while its alert fires."""
        row = self.alert_row(4800, "BackupMissing", "ghost/50888888888/event/1", labels=("queued",))
        self.assertEqual(self.promoted(row, firing=(), fill=True), [])

    def test_an_alert_s_fix_in_a_public_repository_never_starts_by_itself(self):
        row = self.alert_row(4700, "TargetDown", "ghost/50777777777/event/1", repo="site")
        self.assertEqual(self.promoted(row, firing=["ghost/50777777777/event/1"]), [])

    def test_a_money_alerts_investigation_is_never_promoted_and_has_somewhere_to_go(self):
        """Filed `for:coordinator` before (kind ops). Since #4900 nothing waits there, and grooming would have handed it to the
        ghosts: it goes to the founders' list instead, where nothing starts by itself."""
        row = self.alert_row(4600, "GatewayCreditsLow", "ghost/50999999999/event/1", kind="ops", labels=("for:coordinator",))
        row["description_html"] = row["description_html"].replace(
            "A lab alert fired: GatewayCreditsLow in litellm for the job litellm-postgres-backup. The agents look at it and fix what it points at.",
            "A lab alert about money or a limit fired: GatewayCreditsLow. Find out what it means; change nothing.").replace(
            "A ghost reads the alert's rule and what it measures, makes the smallest change that fixes it, and opens a pull request.",
            "A ghost reads what the alert measures, says when it runs out and what depends on it, and proposes options.")
        self.assertEqual(self.promoted(row, firing=["ghost/50999999999/event/1"]), [])
        lanes = {u["item"]: u.get("lane") for u in self.last["plane_updates"] if u.get("lane")}
        self.assertEqual(lanes.get(tp.uid(4600)), "needs-owner", self.last["groom_report"])


import test_unstick as unstick_t  # noqa: E402


class AStuckAlertTicket(unittest.TestCase):
    """A started alert's ticket that got stuck: not the founders' kind of decision, so the lead's moves on stopped work take it
    (agentlib/unstickplan.py), never a lane where nothing moves."""
    setUp, stopped, plan = unstick_t.Planned.setUp, unstick_t.Planned.stopped, unstick_t.Planned.plan

    def test_the_lead_is_offered_it(self):
        self.stopped(12, title="Fix BackupMissing: litellm-postgres-backup in litellm")
        self.assertEqual([entry["card"] for entry in self.plan()["unstick_queue"]], ["app#12"])


class TheWorkload(unittest.TestCase):
    def test_a_ticket_s_workload_from_its_words(self):
        said = "The lab alert {} fired (severity warning) in {} for the {}."
        self.assertEqual(planner.alert_workload(said.format("KubeJobFailed", "litellm", "job litellm-postgres-backup")),
                         ("litellm", "job", "litellm-postgres-backup"))
        self.assertEqual(planner.alert_workload(said.format("ArgoCDSyncFailed", "argocd", "app litellm")),
                         planner.alert_workload(said.format("ArgoCDAppStuck", "litellm", "app litellm")), "an Argo CD app is one wherever it was told")
        self.assertIsNone(planner.alert_workload("The lab alert ArgoCDSyncFailed fired (severity warning) in argocd."))
