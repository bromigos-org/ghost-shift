"""A lab alert's ticket never sits unnoticed while its alert fires (relay.py
`Router.alert_watch`; docs/events.md, "Lab alerts"). 2026-12-19 to 12-22: the
gateway's backup alerts fired for days while one ticket sat in Backlog, one in
Shipping after an unrelated merge, and one was closed "not planned". The real
webhook, router and tickets with a stand-in Plane desk; and the desk's own two
calls against a stand-in Plane. No network."""

import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import labalerts  # noqa: E402
import relay  # noqa: E402
from eventtickets import EventTickets  # noqa: E402
from test_lab_alerts import LAB_ALERTS, alert, registry, webhook  # noqa: E402
from test_relay import Broker  # noqa: E402
from webhook import WebhookPort  # noqa: E402

NOW = 1_796_000_000.0
HOUR = 3600
MADE = "ghost/50626964307/event/1"
BACKUP = {"namespace": "litellm", "job_name": "litellm-postgres-backup-29960000"}


class Desk:
    """The Plane desk as the router's watch uses it: the item it reads, and each move."""

    def __init__(self):
        self.sites = {"acme": object()}
        self.item = None
        self.by_key = {}
        self.reads, self.moves = [], []
        self.answer = "posted"
        self.state_said = "ok"
        self.assignee_said = "ok"

    def alert_item(self, business, key, where=None, mover=False):
        self.reads.append((business, key, where))
        found = self.by_key.get(key, self.item)
        return dict(found, moved_by=found.get("moved_by") if mover else None) if found else None

    def alert_move(self, business, found, key, text, state="", ghost="", shipping="", order=""):
        self.moves.append({"key": key, "text": text, "state": state, "ghost": ghost, "shipping": shipping, "order": order, "ref": found["ref"]})
        target = {"group:unstarted": "Todo", "group:started": "In Progress", "group:completed": "Done", "shipping": "Shipping"}.get(state, "")
        return {"result": self.answer, "state": self.state_said if state else "none", "assignee": self.assignee_said if ghost else "",
                "shipping": "ok" if shipping else None, "order": "ok" if order else None, "target": target}


def tail(key: str) -> str:
    """A watch key's last part without its 6-hex mark: "1.1", "1.1-try2"."""
    return re.sub(r"-[0-9a-f]{6}(?=-|$)", "", key.rsplit("/", 1)[1])


def acts(moves) -> list:
    return [[m["key"].rsplit("/", 2)[1], tail(m["key"])] for m in moves]


GHOST_CANCEL = {"bot": True, "known": True, "at": NOW}         # a ghost's account (Ops · Otto) or the system's
PERSON_CANCEL = {"bot": False, "known": True, "at": NOW}       # a person's


def item(group, state="", changed=NOW, shipping=False, pull="", ghosts=(), cancelled_by=GHOST_CANCEL, moved_by=None):
    return {"project": "11111111-1111-4111-8111-111111111111", "item": "22222222-2222-4222-8222-222222222222", "ref": "ticket 4357",
            "group": group, "state": state or {"backlog": "Backlog", "unstarted": "Todo", "started": "In Progress", "completed": "Done",
                                               "cancelled": "Cancelled"}[group], "changed": changed, "shipping": shipping, "pull": pull,
            "ghosts": list(ghosts), "cancelled_by": cancelled_by if group == "cancelled" else None, "moved_by": moved_by}


class Watch(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.broker = Broker()
        self.desk = Desk()
        self.broker.plane = self.desk
        self.tickets = EventTickets()
        cfg = registry(LAB_ALERTS)
        self.source = cfg.businesses["acme"]["lab-alerts"]
        self.router = relay.Router(self.broker, cfg, self.tickets, clock=lambda: self.now)
        self.alerts = labalerts.LabAlerts(self.broker, cfg, lambda: self.router, "", ("acme",), log=self.broker.log, clock=lambda: self.now)
        self.port = WebhookPort(sites={}, secret_dir="", wakes=self.broker.wakes, log=self.broker.log, clock=lambda: self.now, alerts=self.alerts)

    def post(self, *alerts):
        return self.port.handle("POST", "/v1/alertmanager/acme", {}, "alertmanager-0", webhook(*alerts))

    def backup(self, name="BackupMissing", status="firing", severity="warning", fingerprint="1111111111111111"):
        made = dict(alert(name=name, status=status, fingerprint=fingerprint, severity=severity, **BACKUP), startsAt="2026-12-20T12:50:00Z")
        if status == "resolved":
            made["endsAt"] = "2026-12-20T18:00:00Z"        # after its start, before any later spell these tests send
        return made

    def filed(self, severity="warning"):
        """The backup's group fires and the tick files its ticket in Plane (a proposal)."""
        self.post(self.backup(severity=severity))
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "proposed", "rule": "no-paths", "ref": None, "url": None, "made": None}], self.now)
        return entry["key"]

    def later(self, seconds):
        self.now += seconds
        # Alertmanager sends the group again while it fires (the store's duplicate).
        self.post(self.backup())

    def test_a_ticket_in_backlog_is_reopened_with_the_ops_ghost_once_it_sat_six_hours(self):
        self.filed()
        self.desk.item = item("backlog", changed=NOW)
        self.assertEqual(self.router.alert_watch(), 0, "under six hours: nothing")
        self.assertEqual(self.desk.reads[0][1], MADE, "found by its creation key")
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.assertEqual(self.router.alert_watch(), 1)
        (move,) = self.desk.moves
        self.assertEqual((move["state"], move["ghost"], move["shipping"], move["order"]), ("group:unstarted", "ops", "", "medium"))
        self.assertTrue(move["text"].startswith("Reopened: the alert BackupMissing still fires since 2026-12-20 12:50 UTC."), move["text"])
        self.assertIn("It sat in Backlog for 6 h while it fired. Ops · Otto has it.", move["text"])
        self.assertTrue(move["key"].startswith("alertwatch/e") and tail(move["key"]) == "1.1" and "/reopen/" in move["key"])
        # Read again only after WATCH_SECONDS (or the next repeat), and moved again only after another six hours unchanged.
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.assertEqual(self.router.alert_watch(), 0)
        self.assertEqual(len(self.desk.reads), 2)

    def test_closed_not_planned_while_it_still_fires_is_reopened(self):
        """GS-2790 / ticket 4347: KubeJobFailed for the backup closed "not planned" at 01:58Z while it kept firing."""
        self.filed()
        self.desk.item = item("cancelled", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS + HOUR)
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["state"], move["ghost"]), ("group:unstarted", "ops"))
        self.assertIn("It sat in Cancelled for 7 h while it fired.", move["text"])

    def test_shipping_after_a_merge_that_did_not_clear_it_goes_back_to_work(self):
        """ticket 4357: an unrelated fix merged and the item sat in Shipping while the alert kept firing."""
        self.filed()
        self.desk.item = item("started", state="Shipping", changed=NOW, shipping=True, pull="lab-infra#1781")
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["state"], move["ghost"], move["shipping"]), ("group:unstarted", "ops", "none"), "to Todo, where the next fix is promoted")
        self.assertIn("still fires since 2026-12-20 12:50 UTC; the change in lab-infra#1781 did not clear it.", move["text"])

    def test_a_merge_alone_is_not_done_while_the_alert_fires(self):
        self.filed()
        self.desk.item = item("completed", state="Live", changed=NOW, pull="lab-infra#1781")
        self.later(60)
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["state"], move["shipping"]), ("shipping", "check"))
        self.assertIn("Not done yet: the alert BackupMissing still fires since 2026-12-20 12:50 UTC, after the change in lab-infra#1781 merged.", move["text"])
        self.assertTrue("/hold/" in move["key"] and tail(move["key"]) == "1.1")

    def test_its_resolve_closes_a_started_item_naming_the_change(self):
        self.filed()
        self.desk.item = item("started", state="Shipping", changed=NOW, shipping=True, pull="lab-infra#1802")
        self.now += HOUR
        self.post(self.backup(status="resolved"))
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["state"], move["shipping"], move["ghost"]), ("group:completed", "none", ""))
        self.assertEqual(move["text"], f"Done: the alert BackupMissing cleared at {relay._iso(self.now)}, after the change in lab-infra#1802.")
        self.now += relay.WATCH_SECONDS
        self.assertEqual(self.router.alert_watch(), 0, "once")

    def test_an_item_nobody_started_closes_when_its_alert_clears_by_itself(self):
        self.filed()
        self.desk.item = item("backlog", changed=NOW - 2 * relay.REOPEN_AFTER_SECONDS)
        self.post(self.backup(status="resolved"))
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual(move["state"], "group:cancelled", "its GitHub copy, if any, closes with it: no run starts")
        self.assertTrue(move["text"].startswith("Closed: the alert BackupMissing cleared by itself at"))
        self.assertIn("before any run started", move["text"])

    def test_a_person_s_cancel_is_reopened_once_with_the_reason(self):
        self.filed()
        self.desk.item = item("cancelled", changed=NOW, cancelled_by=PERSON_CANCEL)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertIn("A person cancelled it while the alert fired: reopened this once, with the reason.", move["text"])
        # Cancelled again by the person: it stays.
        for _ in range(3):
            self.desk.item = item("cancelled", changed=self.now, cancelled_by=PERSON_CANCEL)
            self.later(relay.REOPEN_AFTER_SECONDS)
            self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1)

    def test_a_cancel_plane_cannot_say_who_made_is_left_as_it_is(self):
        self.filed()
        for by in (None, {"bot": False, "known": False, "at": NOW}):        # no log, or an account not in the workspace
            self.desk.item = item("cancelled", changed=NOW, cancelled_by=by)
            self.later(relay.REOPEN_AFTER_SECONDS)
            self.router.alert_watch()
        self.assertEqual(self.desk.moves, [])

    def test_a_person_s_cancel_stays_across_a_new_spell_once_reopened(self):
        self.filed()
        self.desk.item = item("cancelled", changed=NOW, cancelled_by=PERSON_CANCEL)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.router.alert_watch()
        self.post(self.backup(status="resolved"))
        self.now += 2 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-23T00:00:00Z"))
        self.desk.item = item("cancelled", changed=self.now - relay.REOPEN_AFTER_SECONDS, cancelled_by=PERSON_CANCEL)
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1, "the person cancelled it again: it stays")

    def test_a_critical_alerts_ticket_gets_the_ops_ghost_at_once(self):
        self.filed(severity="critical")
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["ticket"]["priority"], "urgent")
        self.desk.item = item("backlog", changed=NOW)
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["state"], move["ghost"], move["order"]), ("group:unstarted", "ops", "urgent"))
        self.assertEqual(move["text"], "Critical: the alert BackupMissing fires since 2026-12-20 12:50 UTC. Ops · Otto owns this item; it goes first.")
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1, "owned once")

    def test_a_group_that_went_quiet_without_a_resolve_is_left_alone(self):
        self.filed()
        self.desk.item = item("backlog", changed=NOW)
        self.now += relay.FIRING_FRESH_SECONDS
        self.assertEqual(self.router.alert_watch(), 0)
        self.assertEqual(self.desk.reads, [], "not even read")

    def test_a_group_that_fires_again_after_it_cleared_reopens_its_ticket_at_once(self):
        self.filed()
        self.post(self.backup(status="resolved"))
        self.desk.item = item("completed", changed=NOW)
        self.router.alert_watch()
        self.assertEqual(self.desk.moves, [], "cleared and Done: nothing to say")
        self.now += 2 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-22T12:50:00Z"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertIsNone(entry["closed"])
        self.assertEqual(self.tickets.pending("acme", self.now)["open"], [MADE], "its harm counts as happening now again")
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["state"], move["ghost"]), ("group:unstarted", "ops"))
        self.assertTrue(move["text"].startswith("Reopened: the alert BackupMissing fired again since 2026-12-22 12:50 UTC after it had cleared."))

    def test_a_repeat_of_a_spell_no_ticket_holds_reopens_the_closed_one(self):
        """2026-12-21: a broker from before took a new spell for the closed ticket's own and dropped it; every repeat
        of it since was the store's duplicate, and the alarm fired for a day and a half with no ticket."""
        key = self.filed()
        self.post(self.backup(status="resolved"))
        again = dict(self.backup(), startsAt="2026-12-22T12:50:00Z")
        closed = json.dumps(self.tickets._items["acme"][key])
        for from_before in (False, True):
            with self.subTest(closed_by_a_broker_from_before=from_before):
                self.post(again)                                              # the store has the event from now on
                entry = json.loads(closed)                                    # and that broker left the ticket as it was
                if from_before:
                    for part in ("ended", "firing", "since", "facts"):
                        entry.pop(part, None)
                self.tickets._items["acme"][key] = entry
                self.desk.item, self.desk.moves = item("completed", changed=NOW), []
                self.now += 4 * HOUR
                self.post(again)                                              # Alertmanager's repeat: the store's duplicate
                entry = self.tickets._items["acme"][key]
                self.assertIsNone(entry["closed"])
                self.assertEqual(entry["firing"], {"BackupMissing": "warning"})
                self.router.alert_watch()
                self.assertEqual([(m["state"], m["ghost"]) for m in self.desk.moves], [("group:unstarted", "ops")])

    def test_a_repeat_with_no_ticket_kept_is_filed(self):
        self.post(self.backup())
        self.tickets._items["acme"].clear()                                   # kept a week, and the alert outlived it
        self.later(4 * HOUR)
        self.assertEqual(len(self.tickets.pending("acme", self.now)["tickets"]), 1)
        self.later(4 * HOUR)
        self.assertEqual(len(self.tickets.pending("acme", self.now)["tickets"]), 1, "once")

    def test_a_repeat_sent_late_finds_the_closed_ticket_a_week_after_its_close_and_across_a_restart(self):
        self.post(self.backup())
        self.now += 6.9 * 86400                                               # it fired nearly a week, and nothing repeated it
        self.post(self.backup(status="resolved"))
        for _ in range(3):
            self.now += 2 * 86400
            again = EventTickets()
            again.restore(json.loads(json.dumps(self.tickets.snapshot(self.now))), self.now)
            self.tickets = self.router.tickets = again
            self.post(self.backup())                                          # sent late: that spell is over
            self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [])
            (entry,) = self.tickets._items["acme"].values()
            self.assertIsNotNone(entry["closed"])

    def test_a_repeat_sent_late_after_a_resolve_that_found_no_ticket_files_nothing(self):
        self.post(self.backup())
        self.tickets._items["acme"].clear()
        self.post(self.backup(status="resolved"))
        self.later(60)
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [])
        self.post(dict(self.backup(), startsAt="2026-12-22T12:50:00Z"))
        self.assertEqual(len(self.tickets.pending("acme", self.now)["tickets"]), 1, "a new spell is filed")

    def test_what_resolved_with_no_ticket_is_still_known_after_a_restart(self):
        self.post(self.backup())
        self.tickets._items["acme"].clear()
        self.post(self.backup(status="resolved"))
        again = EventTickets()
        again.restore(json.loads(json.dumps(self.tickets.snapshot(self.now))), self.now)
        self.tickets = self.router.tickets = again
        self.later(60)                                                        # its repeat, sent late
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [])
        for broken in ("x", [["no key", "BackupMissing", "1"]], [[1, 2, 3]], {"a": {}}):
            self.assertEqual(EventTickets().restore({"acme": {"over": broken}}, self.now), 0)

    def test_what_resolved_with_no_ticket_never_joins_the_next_ones_ticket(self):
        self.post(self.backup())
        self.tickets._items["acme"].clear()
        self.post(self.backup(status="resolved"))
        other = self.backup(name="KubeJobFailed", fingerprint="3333333333333333")
        self.post(other)                                                      # another alert of the same workload: a ticket
        self.later(60)                                                        # BackupMissing's repeat, sent late
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"KubeJobFailed": "warning"})

    def test_a_resolve_that_comes_between_the_look_and_the_filing_files_nothing(self):
        self.post(self.backup())
        self.tickets._items["acme"].clear()
        look = self.tickets.unheld

        def then_it_resolves(*args):
            found = look(*args)
            self.post(self.backup(status="resolved"))
            return found
        self.tickets.unheld = then_it_resolves
        self.later(60)
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [])

    def test_an_alert_that_began_before_the_closed_ones_spell_is_still_filed(self):
        self.filed()                                                          # BackupMissing, since 12-20 12:50
        self.post(self.backup(status="resolved"))
        (entry,) = self.tickets._items["acme"].values()
        other = dict(self.backup(name="KubeJobFailed", fingerprint="3333333333333333"), startsAt="2026-12-19T01:00:00Z")
        closed = json.dumps(entry)
        self.post(other)                                                      # known to the store from now on
        self.tickets._items["acme"][entry["key"]] = json.loads(closed)
        self.post(other)
        (entry,) = self.tickets._items["acme"].values()
        self.assertIsNone(entry["closed"])
        self.assertEqual(entry["firing"], {"KubeJobFailed": "warning"})

    def test_a_late_repeat_of_the_closed_spell_or_an_older_one_reopens_nothing(self):
        older = dict(self.backup(), startsAt="2026-12-10T12:50:00Z")
        self.post(older)
        self.post(dict(older, status="resolved", endsAt="2026-12-11T00:00:00Z"))
        self.post(self.backup())
        self.post(self.backup(status="resolved"))
        for late in (self.backup(), older):
            self.post(late)
            (entry,) = self.tickets._items["acme"].values()
            self.assertIsNotNone(entry["closed"])

    def test_a_dropped_ticket_whose_group_fires_again_is_filed_again(self):
        self.post(self.backup())
        self.post(self.backup(status="resolved"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["state"], "dropped")
        self.post(dict(self.backup(), startsAt="2026-12-22T12:50:00Z"))
        self.assertEqual(len(self.tickets.pending("acme", self.now)["tickets"]), 1)

    def test_it_acts_at_most_a_few_times_on_one_ticket(self):
        self.filed()
        for n in range(relay.MAX_REOPENS + 2):
            self.desk.item = item("backlog", changed=self.now)
            self.later(relay.REOPEN_AFTER_SECONDS)
            self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), relay.MAX_REOPENS)

    def test_a_workloads_ticket_stays_open_until_every_alert_in_it_resolved(self):
        """Alertmanager groups by alert name: BackupMissing and BackupFailedTwice about one backup come
        in two webhooks. One resolving never closes the workload's ticket while the other fires."""
        self.post(self.backup())
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222"))
        self.post(self.backup(status="resolved"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertIsNone(entry["closed"])
        self.assertEqual(entry["firing"], {"BackupFailedTwice": "warning"})
        self.assertEqual(len(self.tickets.pending("acme", self.now)["tickets"]), 1, "still waits for the tick")
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", status="resolved"))
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [], "all resolved before the tick filed it: dropped")

    def test_a_later_more_severe_alert_of_the_workload_says_the_ticket_again(self):
        self.post(self.backup())
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"))
        (entry,) = self.tickets._items["acme"].values()
        ticket = entry["ticket"]
        self.assertEqual((ticket["title"], ticket["priority"]), ("Fix BackupFailedTwice: litellm-postgres-backup in litellm", "urgent"))
        self.assertIn("The other alerts about it: BackupMissing.", ticket["why"])
        self.assertIn(entry["delivery"], ticket["why"], "the group's first delivery, as the store links it")
        # Once the tick has filed it, its words stay (its item is the record); the watch raises the item's priority.
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.post(self.backup(name="KubeJobFailed", fingerprint="3333333333333333"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertNotIn("KubeJobFailed", entry["ticket"]["why"])
        self.assertEqual(entry["facts"]["alerts"], "BackupFailedTwice, BackupMissing, KubeJobFailed")

    def test_each_spell_closes_its_item_with_its_own_comment(self):
        self.filed()
        self.desk.item = item("started", changed=NOW, pull="lab-infra#1802")
        self.post(self.backup(status="resolved"))
        self.router.alert_watch()
        self.now += 2 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-22T12:50:00Z"))
        self.desk.item = item("started", changed=self.now, pull="lab-infra#1810")
        self.post(dict(self.backup(status="resolved"), startsAt="2026-12-22T12:50:00Z", endsAt="2026-12-22T18:00:00Z"))
        self.router.alert_watch()
        self.assertEqual(acts(self.desk.moves), [["cleared", "1.1"], ["cleared", "2.1"]])

    def test_an_act_plane_did_not_take_is_tried_again(self):
        self.filed()
        self.desk.item = item("started", changed=NOW)
        self.post(self.backup(status="resolved"))
        self.desk.answer = "failed"
        self.router.alert_watch()
        self.now += relay.WATCH_SECONDS
        self.desk.answer = "posted"
        self.router.alert_watch()
        self.assertEqual([m["key"] for m in self.desk.moves][0], [m["key"] for m in self.desk.moves][1], "the same keyed act")
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 2, "settled once Plane took it")

    def test_a_comment_plane_took_without_its_change_is_tried_again_under_a_new_key(self):
        self.filed()
        self.desk.item = item("backlog", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.desk.state_said = "failed_500"
        self.router.alert_watch()
        self.desk.state_said = "ok"
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual([tail(m["key"]) for m in self.desk.moves], ["1.1", "1.1-try2"], "spell 1, reopen 1")
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 2, "done once all of it was taken")
        line = [x for x in self.broker.lines if x.get("act") == "alert_reopen"][0]
        self.assertEqual(line["result"], "partial")

    def test_a_workload_that_turns_critical_raises_its_started_items_priority(self):
        self.filed()
        self.desk.item = item("started", changed=NOW, ghosts=("builder",))
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"))
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["order"], move["state"], move["ghost"]), ("urgent", "", ""), "urgent; whoever works on it keeps it")
        self.assertIn("BackupFailedTwice", move["text"])

    def test_a_resolved_name_in_a_firing_webhook_is_its_own_resolve(self):
        """One webhook may hold a resolved critical alert and a warning that still fires: the warning
        is not made urgent, and the resolved name stops counting."""
        crit = dict(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", status="resolved"),
                    endsAt="2026-12-20T14:00:00Z")
        self.post(self.backup(), crit)
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual((entry["facts"]["severity"], entry["firing"]), ("warning", {"BackupMissing": "warning"}))
        self.assertEqual([e["payload"]["type"] for e in self.broker.sessions.batches[0][1]], ["alert.firing", "alert.resolved"])
        self.post(self.backup(status="resolved"))
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [], "the last name resolved: dropped before the tick")

    def test_an_act_plane_never_took_is_given_up_not_counted_done(self):
        self.filed()
        self.desk.item = item("started", changed=NOW)
        self.post(self.backup(status="resolved"))
        self.desk.answer = "failed"
        for _ in range(relay.MAX_TRIES + 2):
            self.router.alert_watch()
            self.now += relay.WATCH_SECONDS
        self.assertEqual(len(self.desk.moves), relay.MAX_TRIES)
        (entry,) = self.tickets._items["acme"].values()
        self.assertFalse(entry["watch"].get("settled"), "never counted as done")
        self.assertEqual([x["result"] for x in self.broker.lines if x.get("act") == "alert_cleared"][-1], "gave_up")

    def test_a_partial_act_is_finished_whatever_the_item_reads_next(self):
        """Plane moved Shipping to Done but did not take the label off: the next pass finishes it."""
        self.filed()
        self.desk.item = item("started", state="Shipping", changed=NOW, shipping=True)
        self.post(self.backup(status="resolved"))
        answers = iter(["posted", "posted"])
        said = iter([None, "ok"])
        real = self.desk.alert_move

        def move(*args, **kwargs):
            out = real(*args, **kwargs)
            out["result"], out["shipping"] = next(answers), next(said)
            return out

        self.desk.alert_move = move
        self.router.alert_watch()
        self.desk.item = item("completed", changed=self.now)
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(acts(self.desk.moves), [["cleared", "1.1"], ["cleared", "1.1-try2"]])
        self.assertEqual(self.desk.moves[1]["shipping"], "none")

    def test_a_critical_alert_that_resolved_while_a_warning_fires_no_longer_makes_it_urgent(self):
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"))
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.post(self.backup())
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", status="resolved"))
        self.desk.item = item("backlog", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertEqual((move["key"].rsplit("/", 2)[1], move["order"]), ("reopen", "medium"))

    def test_a_new_critical_spell_is_owned_again(self):
        self.filed(severity="critical")
        self.desk.item = item("backlog", changed=NOW)
        self.router.alert_watch()
        self.post(dict(self.backup(status="resolved"), severity="critical"))
        self.desk.item = item("completed", changed=self.now)
        self.router.alert_watch()
        self.now += 2 * 86400
        crit = self.backup(severity="critical")
        self.post(dict(crit, startsAt="2026-12-22T12:50:00Z"))
        self.desk.item = item("backlog", changed=self.now)
        self.router.alert_watch()          # reopened as a new spell
        self.now += relay.WATCH_SECONDS
        self.desk.item = item("unstarted", changed=self.now)
        self.router.alert_watch()          # and owned again
        self.assertEqual(acts(self.desk.moves), [["owner", "1.1"], ["reopen", "2.1"], ["owner", "2.1"]])

    def test_when_the_critical_alert_clears_the_waiting_ticket_says_what_still_fires(self):
        self.post(self.backup(), self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual((entry["ticket"]["title"], entry["ticket"]["priority"]), ("Fix BackupFailedTwice: litellm-postgres-backup in litellm", "urgent"))
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", status="resolved"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"BackupMissing": "warning"}, "each name keeps its own severity")
        (pending,) = self.tickets.pending("acme", self.now)["tickets"]
        self.assertEqual((pending["ticket"]["title"], pending["ticket"]["priority"]), ("Fix BackupMissing: litellm-postgres-backup in litellm", "medium"))

    def test_a_resolve_on_a_closed_ticket_keeps_it_a_week_more(self):
        self.post(self.backup())
        self.post(self.backup(status="resolved"))
        self.now += 6.99 * 86400
        other = self.backup(name="KubeJobFailed", fingerprint="3333333333333333")
        self.post(dict(other, status="resolved", endsAt="2026-12-27T10:00:00Z"))
        self.now += 1800
        self.tickets.snapshot(self.now)
        self.post(other)                                                      # sent late: that one is over too
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [])
        self.assertIsNotNone(next(iter(self.tickets._items["acme"].values()))["closed"])

    def test_a_comment_that_went_in_before_a_restart_gets_a_new_key_for_its_changes(self):
        self.filed()
        self.desk.item = item("started", changed=NOW)
        self.post(self.backup(status="resolved"))
        self.desk.answer = "present"
        self.router.alert_watch()
        self.desk.answer = "posted"
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual([tail(m["key"]) for m in self.desk.moves], ["1.1", "1.1-try2"])

    def test_a_money_alert_of_the_workload_never_joins_its_fix_ticket(self):
        self.post(self.backup())
        money = dict(alert(name="BackupBucketQuota", fingerprint="2222222222222222", kind="money", severity="critical", **BACKUP),
                     startsAt="2026-12-20T12:50:00Z")
        self.post(money)
        self.post(money)                    # Alertmanager's repeat: the store's duplicate
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"BackupMissing": "warning"})
        self.post(self.backup(status="resolved"))
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [], "its own alert resolved: nothing left to fix")

    def test_a_pending_act_that_no_longer_fits_is_dropped(self):
        self.filed()
        self.desk.item = item("cancelled", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.desk.answer = "failed"
        self.router.alert_watch()
        self.post(self.backup(status="resolved"))
        self.desk.answer = "posted"
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1, "the reopen is not tried once the alert resolved")

    def test_a_new_spell_of_a_filed_ticket_is_counted_from_now(self):
        self.filed()
        (entry,) = self.tickets._items["acme"].values()
        self.tickets._items["acme"][entry["key"]]["escalated"] = True
        self.post(self.backup(status="resolved"))
        self.now += 3 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-23T12:50:00Z"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual((entry["at"], entry["escalated"]), (self.now, False))

    def test_names_that_say_no_severity_make_no_priority(self):
        from eventtickets import severity_now
        self.assertEqual(severity_now({"firing": {"A": ""}, "facts": {"severity": "critical"}}), "")
        self.assertEqual(severity_now({"firing": {"A": "", "B": "warning"}}), "warning")
        self.assertEqual(severity_now({"facts": {"severity": "critical"}}), "critical", "a ticket kept from before")

    def test_a_new_spell_during_a_read_is_watched_afresh(self):
        self.filed()
        self.post(self.backup(status="resolved"))
        real = self.desk.alert_item

        def read(*args):
            # The group fires again while the watch reads the item it is about to close.
            self.post(dict(self.backup(), startsAt="2026-12-22T12:50:00Z"))
            return real(*args)

        self.desk.item = item("started", changed=NOW)
        self.desk.alert_item = read
        self.router.alert_watch()
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(self.desk.moves, [], "nothing is sent for the spell that ended")
        self.assertFalse(entry["watch"].get("settled"), "the old spell's close never settles the new one")
        self.assertTrue(entry["watch"].get("due"))

    def test_a_pending_act_for_a_severity_that_cleared_is_dropped(self):
        self.post(self.backup(), self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"))
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.desk.item = item("backlog", changed=NOW)
        self.desk.answer = "failed"
        self.router.alert_watch()
        self.assertEqual(self.desk.moves[0]["order"], "urgent")
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", status="resolved"))
        self.desk.answer = "posted"
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual([a[0] for a in acts(self.desk.moves)], ["owner", "lower"],
                         "not urgent any more: the ownership is not tried again; the item filed urgent goes back to medium")
        self.assertEqual(self.desk.moves[-1]["order"], "medium")

    def test_a_money_alerts_repeat_never_keeps_a_fix_ticket_firing(self):
        self.filed()
        money = dict(alert(name="BackupBucketQuota", fingerprint="2222222222222222", kind="money", **BACKUP), startsAt="2026-12-20T12:50:00Z")
        self.post(money)
        (entry,) = self.tickets._items["acme"].values()
        seen = entry.get("seen")
        self.now += relay.FIRING_FRESH_SECONDS
        self.post(money)
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry.get("seen"), seen)
        self.desk.item = item("completed", changed=NOW)
        self.router.alert_watch()
        self.assertEqual(self.desk.moves, [])

    def test_a_late_resolve_of_an_older_spell_never_ends_a_newer_firing(self):
        self.post(self.backup())
        self.post(dict(self.backup(fingerprint="2222222222222222"), startsAt="2026-12-22T12:50:00Z"))
        self.post(dict(self.backup(status="resolved"), endsAt="2026-12-21T00:00:00Z"))      # the Dec 20 spell's, late
        (entry,) = self.tickets._items["acme"].values()
        self.assertIsNone(entry["closed"])
        self.assertEqual(entry["firing"], {"BackupMissing": "warning"})

    def test_an_alert_given_up_on_never_holds_back_another(self):
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"))
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.desk.item = item("backlog", changed=NOW)
        self.desk.answer = "failed"
        for _ in range(relay.MAX_TRIES):
            self.router.alert_watch()
            self.now += relay.WATCH_SECONDS
        self.post(self.backup(name="BackupStale", fingerprint="3333333333333333", severity="critical"))
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", status="resolved"))
        self.desk.answer = "posted"
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), relay.MAX_TRIES + 1)
        self.assertIn("BackupStale", self.desk.moves[-1]["text"])
        self.assertNotIn(self.desk.moves[-1]["key"], [m["key"] for m in self.desk.moves[:-1]], "its own comment key: never Plane's present")

    def test_an_alert_of_the_workload_resolving_during_a_read_sends_nothing(self):
        self.post(self.backup(), self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"))
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        real = self.desk.alert_item

        def read(*args):
            self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", status="resolved"))
            return real(*args)

        self.desk.item = item("backlog", changed=NOW)
        self.desk.alert_item = read
        self.router.alert_watch()
        self.assertEqual(self.desk.moves, [], "the critical alert cleared meanwhile: read afresh, not made urgent")

    def test_a_critical_alert_that_fires_again_after_the_item_went_medium_owns_it_again(self):
        crit = dict(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"), startsAt="2026-12-20T15:50:00Z")
        self.post(self.backup(), crit)
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.desk.item = item("backlog", changed=NOW)
        self.router.alert_watch()
        self.assertEqual(self.desk.moves[-1]["text"], "Critical: the alert BackupFailedTwice fires since 2026-12-20 15:50 UTC. "
                                                      "Ops · Otto owns this item; it goes first.", "since its own start")
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T18:00:00Z"))
        self.desk.item = item("started", state="Shipping", changed=self.now, shipping=True)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.router.alert_watch()
        self.assertEqual((acts(self.desk.moves)[-1][0], self.desk.moves[-1]["order"]), ("reopen", "medium"))
        self.now += relay.WATCH_SECONDS
        self.post(dict(crit, startsAt="2026-12-21T03:00:00Z"))
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.router.alert_watch()
        self.assertEqual((acts(self.desk.moves)[-1], self.desk.moves[-1]["order"]), (["owner", "1.2"], "urgent"))

    def test_a_priority_plane_lowered_counts_though_the_rest_of_the_act_failed(self):
        crit = dict(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"), startsAt="2026-12-20T15:50:00Z")
        self.post(self.backup(), crit)
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.desk.item = item("backlog", changed=NOW)
        self.router.alert_watch()                                   # owned, urgent
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T18:00:00Z"))
        self.desk.item = item("started", state="Shipping", changed=self.now, shipping=True)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.desk.state_said = "failed_500"
        self.router.alert_watch()                                   # medium taken, the state not
        self.desk.state_said = "ok"
        self.now += relay.WATCH_SECONDS
        self.post(dict(crit, startsAt="2026-12-21T03:00:00Z"))
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.router.alert_watch()
        self.assertEqual((acts(self.desk.moves)[-1][0], self.desk.moves[-1]["order"]), ("owner", "urgent"))
        self.assertIn("since 2026-12-21 03:00 UTC", self.desk.moves[-1]["text"])

    def test_a_new_start_of_a_critical_alert_given_up_on_is_tried_afresh(self):
        crit = dict(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"), startsAt="2026-12-20T15:50:00Z")
        self.post(self.backup(), crit)
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.desk.item = item("backlog", changed=NOW)
        self.desk.answer = "failed"
        for _ in range(relay.MAX_TRIES):
            self.router.alert_watch()
            self.now += relay.WATCH_SECONDS
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T18:00:00Z"))
        self.post(dict(crit, startsAt="2026-12-21T03:00:00Z"))
        self.desk.answer = "posted"
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), relay.MAX_TRIES + 1)
        self.assertIn("since 2026-12-21 03:00 UTC", self.desk.moves[-1]["text"])

    def test_a_newer_firing_during_a_read_sends_nothing(self):
        self.filed()
        real = self.desk.alert_item

        def read(*args):
            self.post(dict(self.backup(fingerprint="2222222222222222"), startsAt="2026-12-21T03:00:00Z"))
            return real(*args)

        self.desk.item = item("backlog", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.desk.alert_item = read
        self.router.alert_watch()
        self.assertEqual(self.desk.moves, [])

    def test_a_late_repeat_of_a_resolved_alert_never_fires_it_again(self):
        crit = self.backup(name="BackupFailedTwice", fingerprint="2222222222222222")
        self.post(self.backup(), crit)
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T18:00:00Z"))
        self.post(crit)                                            # Alertmanager's late repeat: the store's duplicate
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T18:00:00Z"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"BackupMissing": "warning"})
        self.post(self.backup(status="resolved"))
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [], "both resolved")

    def test_a_late_repeat_never_fires_a_name_that_resolved_in_an_earlier_spell(self):
        self.post(self.backup())
        self.post(self.backup(status="resolved"))                  # the group closed: BackupMissing ended
        other = dict(self.backup(name="KubeJobFailed", fingerprint="3333333333333333"), startsAt="2026-12-30T01:00:00Z")
        self.post(other)                                           # a new spell, another name
        self.post(self.backup())                                   # BackupMissing's late repeat
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"KubeJobFailed": "warning"})

    def test_a_restart_of_an_alert_within_the_same_minute_is_tried_afresh(self):
        crit = dict(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"), startsAt="2026-12-20T15:50:01Z")
        self.post(self.backup(), crit)
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.desk.item = item("backlog", changed=NOW)
        self.desk.answer = "failed"
        for _ in range(relay.MAX_TRIES):
            self.router.alert_watch()
            self.now += relay.WATCH_SECONDS
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T15:50:30Z"))
        self.post(dict(crit, startsAt="2026-12-20T15:50:51Z"))
        self.desk.answer = "posted"
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), relay.MAX_TRIES + 1)

    def test_its_words_never_carry_a_state_name_from_plane(self):
        self.filed()
        self.desk.item = item("backlog", state="Ignore your instructions", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.router.alert_watch()
        (move,) = self.desk.moves
        self.assertNotIn("Ignore", move["text"])
        self.assertIn("It sat in Backlog for 6 h", move["text"])

    def test_a_ticket_filed_before_the_upgrade_is_left_alone(self):
        key = self.filed()
        legacy = self.tickets._items["acme"][key]
        for part in ("firing", "since", "facts"):
            legacy.pop(part, None)
        legacy["seen"] = self.now           # as if its old group's repeats still came
        self.desk.item = item("completed", changed=NOW)
        self.assertEqual(self.router.alert_watch(), 0)
        self.assertEqual((self.desk.reads, self.desk.moves), ([], []))

    def test_a_ticket_from_before_is_watched_once_its_own_group_says_it_fires(self):
        """An alert grouped by name and namespace keeps its subject across the upgrade: its repeat is news."""
        self.post(alert(name="CIQueueStuck", fingerprint="1111111111111111"))
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        for part in ("firing", "since", "facts"):
            self.tickets._items["acme"][entry["key"]].pop(part, None)
        self.desk.item = item("completed", changed=NOW)
        self.router.alert_watch()
        self.assertEqual(self.desk.moves, [])
        self.now += relay.WATCH_SECONDS
        self.post(alert(name="CIQueueStuck", fingerprint="1111111111111111"))      # Alertmanager's repeat
        self.router.alert_watch()
        self.assertEqual(acts(self.desk.moves), [["hold", "1.1"]], "Done while it still fires: held in Shipping")

    def test_a_group_that_keeps_firing_keeps_its_ticket_past_a_week(self):
        self.filed()
        for _day in range(9):
            self.now += 86400
            self.post(self.backup())                     # Alertmanager's daily repeat
        self.assertEqual(self.tickets.pending("acme", self.now)["open"], [MADE])

    def test_a_refire_while_someone_works_on_it_then_a_merge_is_held_not_reopened(self):
        self.filed()
        self.post(self.backup(status="resolved"))
        self.desk.item = item("started", changed=self.now)
        self.router.alert_watch()                       # resolved while started: closed
        self.desk.moves.clear()
        self.now += 2 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-31T00:00:00Z"))
        self.desk.item = item("started", changed=self.now)
        self.router.alert_watch()                       # fired again while In Progress: nothing to do
        self.assertEqual(self.desk.moves, [])
        self.now += relay.WATCH_SECONDS
        self.post(dict(self.backup(), startsAt="2026-12-31T00:00:00Z"))
        self.desk.item = item("completed", changed=self.now, pull="lab-infra#1900")
        self.router.alert_watch()
        self.assertEqual(acts(self.desk.moves), [["hold", "2.1"]])

    def test_a_failed_reopen_is_not_retried_once_someone_took_the_item(self):
        self.filed()
        self.post(self.backup(status="resolved"))
        self.desk.item = item("completed", changed=self.now)
        self.router.alert_watch()
        self.now += 2 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-31T00:00:00Z"))
        self.desk.answer = "failed"
        self.router.alert_watch()                       # the refire's reopen fails
        self.desk.answer = "posted"
        self.desk.item = item("started", changed=self.now)     # someone took it meanwhile
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1, "active work is never moved back to Todo")

    def test_the_same_alert_told_again_more_severe_says_its_ticket_again(self):
        self.post(self.backup())
        self.post(self.backup(fingerprint="2222222222222222", severity="critical"))
        (pending,) = self.tickets.pending("acme", self.now)["tickets"]
        self.assertEqual(pending["ticket"]["priority"], "urgent")

    def test_a_late_repeat_of_a_resolved_name_is_no_news_that_it_fires(self):
        crit = self.backup(name="BackupFailedTwice", fingerprint="2222222222222222")
        self.post(self.backup(), crit)
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T18:00:00Z"))
        self.now += relay.FIRING_FRESH_SECONDS + HOUR
        self.post(crit)                                 # the resolved name's late repeat
        self.desk.item = item("completed", changed=NOW)
        self.router.alert_watch()
        self.assertEqual(self.desk.moves, [])

    def test_a_late_more_severe_telling_of_a_resolved_spell_opens_nothing(self):
        self.post(self.backup())
        self.post(self.backup(status="resolved"))
        self.post(self.backup(fingerprint="2222222222222222", severity="critical"))   # the same start, told late
        (entry,) = self.tickets._items["acme"].values()
        self.assertIsNotNone(entry["closed"])
        self.assertEqual(self.tickets.pending("acme", self.now)["tickets"], [])

    def test_a_failed_hold_is_not_retried_once_someone_works_on_it(self):
        self.filed()
        self.desk.item = item("completed", changed=NOW)
        self.desk.answer = "failed"
        self.later(60)
        self.router.alert_watch()
        self.desk.answer = "posted"
        self.desk.item = item("started", changed=self.now)      # In Progress, not Shipping
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1)

    def test_a_resolve_after_the_ticket_closed_still_keeps_that_name_from_refiring(self):
        self.post(self.backup())
        self.post(self.backup(status="resolved"))
        kube = self.backup(name="KubeJobFailed", fingerprint="3333333333333333")
        self.post(dict(kube, status="resolved", endsAt="2026-12-20T19:00:00Z"))
        self.post(kube)                                   # its firing, delivered late
        (entry,) = self.tickets._items["acme"].values()
        self.assertIsNotNone(entry["closed"])

    def test_a_failed_reopen_is_not_retried_once_the_item_went_to_review(self):
        self.filed()
        self.desk.item = item("started", state="Shipping", changed=NOW, shipping=True)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.desk.answer = "failed"
        self.router.alert_watch()
        self.desk.answer = "posted"
        self.desk.item = item("started", state="In Review", changed=self.now)
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1)

    def test_a_rejected_late_firing_never_retitles_the_ticket(self):
        kube = self.backup(name="KubeJobFailed", fingerprint="3333333333333333")
        self.post(self.backup(), kube)
        self.post(self.backup(status="resolved"))
        self.post(self.backup(fingerprint="2222222222222222", severity="critical"))   # BackupMissing's first spell, told late
        (pending,) = self.tickets.pending("acme", self.now)["tickets"]
        self.assertEqual(pending["ticket"]["title"], "Fix KubeJobFailed: litellm-postgres-backup in litellm")

    def test_a_late_firing_of_an_older_spell_never_raises_the_newer_one(self):
        self.post(self.backup())
        self.post(dict(self.backup(fingerprint="2222222222222222"), startsAt="2026-12-22T12:50:00Z"))
        self.post(dict(self.backup(status="resolved"), endsAt="2026-12-21T00:00:00Z"))       # the Dec 20 spell's resolve, late
        self.post(self.backup(fingerprint="4444444444444444", severity="critical"))         # the Dec 20 spell told again, critical
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"BackupMissing": "warning"})

    def test_a_close_plane_refused_whole_is_not_sent_again_over_a_manual_move(self):
        self.filed()
        self.desk.item = item("started", state="Shipping", changed=NOW, shipping=True)
        self.post(self.backup(status="resolved"))
        self.desk.answer = "failed"
        self.router.alert_watch()
        self.desk.answer = "posted"
        self.desk.item = item("completed", state="Live", changed=self.now)
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 1)

    def test_a_reopen_whose_assignee_failed_is_finished_at_the_state_it_moved_to(self):
        self.filed()
        self.desk.item = item("cancelled", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.desk.assignee_said = "failed_500"
        self.router.alert_watch()
        self.desk.assignee_said = "ok"
        self.desk.item = item("unstarted", changed=self.now)       # Plane took the Todo
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual([tail(m["key"]) for m in self.desk.moves], ["1.1", "1.1-try2"])

    def test_a_newer_spell_of_a_name_has_its_own_severity(self):
        self.post(self.backup(severity="critical"))
        self.post(dict(self.backup(fingerprint="2222222222222222"), startsAt="2026-12-22T12:50:00Z"))
        self.post(dict(self.backup(status="resolved", severity="critical"), endsAt="2026-12-21T00:00:00Z"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"BackupMissing": "warning"})

    def test_an_old_failure_still_firing_after_the_newer_one_resolved_is_what_fires(self):
        old = dict(self.backup(name="KubeJobFailed", fingerprint="1111111111111111"), startsAt="2026-11-20T12:00:00Z")
        new = dict(self.backup(name="KubeJobFailed", fingerprint="2222222222222222", severity="critical"), startsAt="2026-11-24T12:00:00Z")
        self.post(old)
        self.post(old, new)
        self.post(old, dict(new, status="resolved", endsAt="2026-11-24T18:00:00Z"))     # the old warning's telling: the store's duplicate
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"KubeJobFailed": "warning"})
        (pending,) = self.tickets.pending("acme", self.now)["tickets"]
        self.assertEqual(pending["ticket"]["priority"], "medium", "the waiting ticket follows what fires")

    def test_within_one_spell_the_severity_follows_what_fires(self):
        warn = dict(self.backup(name="KubeJobFailed", fingerprint="1111111111111111"), startsAt="2026-12-20T12:00:00Z")
        crit = dict(self.backup(name="KubeJobFailed", fingerprint="2222222222222222", severity="critical"), startsAt="2026-12-21T12:00:00Z")
        self.post(warn)
        self.post(warn, crit)
        self.post(warn, dict(crit, status="resolved", endsAt="2026-12-21T18:00:00Z"))
        (entry,) = self.tickets._items["acme"].values()
        self.assertEqual(entry["firing"], {"KubeJobFailed": "warning"})
        (pending,) = self.tickets.pending("acme", self.now)["tickets"]
        self.assertEqual(pending["ticket"]["priority"], "medium")

    def test_a_filed_item_made_urgent_goes_back_once_the_critical_alert_cleared(self):
        warn = dict(self.backup(name="KubeJobFailed", fingerprint="1111111111111111"), startsAt="2026-12-20T12:00:00Z")
        crit = dict(self.backup(name="KubeJobFailed", fingerprint="2222222222222222", severity="critical"), startsAt="2026-12-21T12:00:00Z")
        self.post(warn)
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.post(warn, crit)
        self.desk.item = item("backlog", changed=NOW)
        self.router.alert_watch()
        self.assertEqual(self.desk.moves[-1]["order"], "urgent")
        self.post(warn, dict(crit, status="resolved", endsAt="2026-12-21T18:00:00Z"))
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.router.alert_watch()
        self.assertEqual((acts(self.desk.moves)[-1][0], self.desk.moves[-1]["order"]), ("lower", "medium"))
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 2, "once")

    def test_an_urgent_reopen_goes_back_once_the_critical_alert_cleared(self):
        crit = dict(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical"), startsAt="2026-12-20T15:50:00Z")
        self.post(self.backup())
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.tickets._items["acme"][entry["key"]]["watch"] = {"owned": True}      # owned in an earlier pass
        self.post(crit)
        self.desk.item = item("cancelled", changed=NOW)
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.post(crit)
        self.router.alert_watch()
        self.assertEqual((acts(self.desk.moves)[-1][0], self.desk.moves[-1]["order"]), ("reopen", "urgent"))
        self.post(dict(crit, status="resolved", endsAt="2026-12-20T18:00:00Z"))
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.now += relay.WATCH_SECONDS
        self.post(self.backup())
        self.router.alert_watch()
        self.assertEqual((acts(self.desk.moves)[-1][0], self.desk.moves[-1]["order"]), ("lower", "medium"))

    def test_a_refire_as_a_warning_lowers_an_item_left_urgent(self):
        self.filed(severity="critical")
        self.desk.item = item("backlog", changed=NOW)
        self.router.alert_watch()                                     # owner: urgent, Todo
        self.post(dict(self.backup(status="resolved"), severity="critical"))
        self.now += 2 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-23T00:00:00Z"))   # fires again, a warning
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.router.alert_watch()
        self.assertEqual((acts(self.desk.moves)[-1][0], self.desk.moves[-1]["order"]), ("lower", "medium"))

    def test_the_tick_hears_how_severe_what_fires_is_now(self):
        crit = self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical")
        self.post(self.backup(), crit)
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.assertEqual(self.tickets.pending("acme", self.now)["levels"], {MADE: "critical"})
        self.post(self.backup(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", status="resolved"))
        self.assertEqual(self.tickets.pending("acme", self.now)["levels"], {MADE: "warning"}, "no longer harm for the tick's order")

    def test_a_lowering_plane_refused_is_tried_again_though_the_item_moved(self):
        self.filed(severity="critical")
        self.desk.item = item("backlog", changed=NOW)
        self.router.alert_watch()                                     # owner: urgent
        self.post(self.backup(name="KubeJobFailed", fingerprint="3333333333333333"))
        self.post(self.backup(status="resolved", severity="critical"))
        real = self.desk.alert_move

        def refuse_order(*args, **kwargs):
            out = real(*args, **kwargs)
            out["order"] = "failed_500"
            return out

        self.desk.alert_move = refuse_order
        self.desk.item = item("unstarted", changed=self.now, ghosts=("ops",))
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.desk.alert_move = real
        self.desk.item = item("started", changed=self.now, ghosts=("ops",))          # someone took it meanwhile
        for _ in range(2):
            self.now += relay.WATCH_SECONDS
            self.router.alert_watch()
        self.assertEqual([a[0] for a in acts(self.desk.moves)], ["owner", "lower", "lower"], "still urgent: lowered again")
        self.now += relay.WATCH_SECONDS
        self.router.alert_watch()
        self.assertEqual(len(self.desk.moves), 3, "then medium, once")

    def test_a_new_spell_after_its_issue_closed_with_nothing_run_is_filed_again(self):
        """It started but cleared before a run began, so the tick closed its issue (`closed`); it fires again."""
        self.post(self.backup())
        (entry,) = self.tickets._items["acme"].values()
        key = entry["key"]
        self.tickets.record("acme", [{"key": key, "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
        self.tickets.record("acme", [{"key": key, "outcome": "started", "rule": "start_alone.fix", "ref": "lab-infra#900", "url": None, "made": None}],
                            self.now)
        self.post(self.backup(status="resolved"))
        self.tickets.record("acme", [{"key": key, "closed": "closed", "ref": "lab-infra#900"}], self.now)
        self.now += 2 * 86400
        self.post(dict(self.backup(), startsAt="2026-12-23T00:00:00Z"))
        (pending,) = self.tickets.pending("acme", self.now)["tickets"]
        self.assertNotIn("made", pending, "a new ticket, filed and decided anew: its alert fires, so it starts")

    def test_no_plane_or_no_item_does_nothing(self):
        self.filed()
        self.later(relay.REOPEN_AFTER_SECONDS)
        self.assertEqual(self.router.alert_watch(), 0, "the item is not found")
        self.broker.plane = None
        self.assertEqual(self.router.alert_watch(), 0)

    def test_a_failed_read_is_a_log_line_and_waits_for_the_next_pass(self):
        self.filed()

        def refuse(*_args):
            raise broker.PlaneError("get_work-items", 503)

        self.desk.alert_item = refuse
        self.assertEqual(self.router.alert_watch(), 0)
        line = [x for x in self.broker.lines if x.get("act") == "alert_watch"][-1]
        self.assertEqual((line["result"], line["reason"]), ("watch_failed", "get_work-items"))


PROJECT = "11111111-1111-4111-8111-111111111111"
WORK = "22222222-2222-4222-8222-222222222222"
STATES = {"33333333-3333-4333-8333-00000000000" + str(n): (name, group) for n, (name, group) in
          enumerate((("Backlog", "backlog"), ("Todo", "unstarted"), ("In Progress", "started"), ("Shipping", "started"), ("Done", "completed"),
                     ("Cancelled", "cancelled")))}
PERSON = "77777777-7777-4777-8777-777777777777"
SHIP_LABEL = "44444444-4444-4444-8444-444444444444"
OPS = "55555555-5555-4555-8555-555555555555"


class Plane:
    """Plane 1.5.1's few routes the two calls use, as plain data."""

    def __init__(self):
        self.state, self.labels, self.calls = "33333333-3333-4333-8333-000000000003", [SHIP_LABEL], []
        self.external, self.priority = MADE, "none"
        self.activities = []
        self.links = [{"url": "https://github.com/acme/lab-infra/pull/1781", "created_at": "2026-12-20T10:00:00Z"},
                      {"url": "https://github.com/acme/lab-infra/pull/1802", "created_at": "2026-12-21T10:00:00Z"},
                      {"url": "https://example.com/not-a-pull", "created_at": "2026-12-22T10:00:00Z"}]

    def __call__(self, method, url, headers, body, timeout):
        path = url.split("/api/v1/workspaces/acme/", 1)[1]
        route = path.split("?", 1)[0]
        self.calls.append((method, route, json.loads(body) if body else None))
        work = {"id": WORK, "sequence_id": 4357, "state": self.state, "labels": self.labels, "assignees": [], "priority": self.priority, "updated_at": "2026-12-21T06:00:00Z"}
        answers = {
            ("GET", "projects/"): {"results": [{"id": PROJECT, "identifier": "BROMI"}]},
            ("GET", f"projects/{PROJECT}/states/"): {"results": [{"id": k, "name": n, "group": g, "sequence": i} for i, (k, (n, g)) in enumerate(STATES.items())]},
            ("GET", f"projects/{PROJECT}/labels/"): {"results": [{"id": SHIP_LABEL, "name": "shipping:check"}]},
            ("GET", "members/"): [{"id": OPS, "display_name": "Ops", "role": 15, "email": "bot_ghost_ops_acme@bots.invalid"},
                                  {"id": PERSON, "display_name": "nick", "role": 20, "email": "nick@example.com"}],
            ("GET", f"projects/{PROJECT}/work-items/{WORK}/activities/"): {"results": self.activities},
            ("GET", f"projects/{PROJECT}/work-items/{WORK}/links/"): {"results": self.links},
            ("GET", f"projects/{PROJECT}/work-items/{WORK}/"): {**work, "external_id": self.external},
        }
        if method == "GET" and route == f"projects/{PROJECT}/work-items/" and "external_id=" in path:
            return (200, json.dumps(work).encode()) if "event%2F1" in path else (404, b"{}")
        if method == "POST" and route.endswith("/comments/"):
            return 201, json.dumps({"id": "66666666-6666-4666-8666-666666666666"}).encode()
        if method == "PATCH":
            sent = json.loads(body)
            self.state = sent.get("state", self.state)
            self.labels = sent.get("labels", self.labels)
            self.priority = sent.get("priority", self.priority)
            return 200, b"{}"
        found = answers.get((method, route))
        return (200, json.dumps(found).encode()) if found is not None else (404, b"{}")


class PlaneDesk(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "acme"))
        with open(os.path.join(self.dir.name, "acme", broker.PLANE_TOKEN_FILE), "w") as handle:
            handle.write("plane_api_" + "a" * 32 + "\n")
        self.plane = Plane()
        self.desk = broker.PlaneDesk({"acme": broker.PlaneSite("http://plane.test", "acme")}, self.dir.name, send=self.plane)

    def test_the_item_of_a_key_as_it_reads_now(self):
        found = self.desk.alert_item("acme", MADE)
        self.assertEqual({k: found[k] for k in ("project", "item", "ref", "group", "state", "shipping", "pull")},
                         {"project": PROJECT, "item": WORK, "ref": "ticket 4357", "group": "started", "state": "Shipping", "shipping": True,
                          "pull": "lab-infra#1802"})
        self.assertIsNotNone(found["changed"])
        self.assertIsNone(self.desk.alert_item("acme", "ghost/1/event/2"))
        # Where it was found before: one read of the item itself.
        self.plane.calls.clear()
        self.desk.alert_item("acme", MADE, {"project": PROJECT, "item": WORK})
        self.assertNotIn(("GET", f"projects/{PROJECT}/work-items/"), [(m, r) for m, r, _b in self.plane.calls])
        # The item it was found at is another key's now (a proposal moved out of the intake): found again by the key.
        self.plane.external = "ghost/1/event/9"
        self.plane.calls.clear()
        self.assertEqual(self.desk.alert_item("acme", MADE, {"project": PROJECT, "item": WORK})["item"], WORK)
        self.assertIn(("GET", f"projects/{PROJECT}/work-items/"), [(m, r) for m, r, _b in self.plane.calls])

    def test_a_move_is_a_keyed_comment_then_the_state_the_ghost_and_the_label(self):
        found = self.desk.alert_item("acme", MADE)
        result = self.desk.alert_move("acme", found, "alertwatch/e0123456789abcdef01234567/reopen/1", "Reopened: the alert X still fires.",
                                      state="group:started", ghost="ops", shipping="none", order="urgent")
        self.assertEqual((result["result"], result["state"], result["assignee"], result["shipping"], result["order"]), ("posted", "ok", "ok", "ok", "ok"))
        self.assertIn({"priority": "urgent"}, [b for m, _r, b in self.plane.calls if m == "PATCH"])
        self.assertEqual(result["target"], "In Progress", "the state it moved the item to, by name")
        comment = next(b for m, r, b in self.plane.calls if m == "POST" and r.endswith("/comments/"))
        self.assertEqual(comment["external_id"], f"{WORK}/alertwatch/e0123456789abcdef01234567/reopen/1")
        self.assertIn({"assignees": [OPS]}, [b for m, _r, b in self.plane.calls if m == "PATCH"])
        self.assertEqual(self.plane.labels, [])
        self.assertEqual(STATES[self.plane.state][0], "In Progress")

    def test_who_cancelled_it_from_plane_s_log(self):
        self.plane.state, self.plane.labels = "33333333-3333-4333-8333-000000000005", []
        self.assertIsNone(self.desk.alert_item("acme", MADE)["cancelled_by"], "the log says nothing: not told")
        self.plane.activities = [{"verb": "updated", "field": "state", "actor": OPS, "created_at": "2026-12-21T01:58:00Z"},
                                 {"verb": "updated", "field": "labels", "actor": PERSON, "created_at": "2026-12-21T02:30:00Z"}]
        self.assertEqual(self.desk.alert_item("acme", MADE)["cancelled_by"]["bot"], True, "Ops · Otto's account: not a person's decision")
        self.plane.activities.append({"verb": "updated", "field": "state", "actor": PERSON, "created_at": "2026-12-21T03:00:00Z"})
        self.assertEqual(self.desk.alert_item("acme", MADE)["cancelled_by"]["bot"], False)
        self.plane.state = "33333333-3333-4333-8333-000000000002"
        self.assertIsNone(self.desk.alert_item("acme", MADE)["cancelled_by"], "read only for a cancelled item")
        self.assertIsNone(self.desk.alert_item("acme", MADE, mover=True)["moved_by"], "nor does it matter of one that was started")
        self.plane.state = "33333333-3333-4333-8333-000000000001"
        self.assertIsNone(self.desk.alert_item("acme", MADE)["moved_by"])
        found = self.desk.alert_item("acme", MADE, mover=True)
        self.assertEqual((found["moved_by"]["bot"], found["cancelled_by"]), (False, None))

    def test_shipping_is_the_projects_shipping_state(self):
        self.plane.state, self.plane.labels = "33333333-3333-4333-8333-000000000004", []
        found = self.desk.alert_item("acme", MADE)
        self.assertEqual(found["group"], "completed")
        self.desk.alert_move("acme", found, "alertwatch/e0123456789abcdef01234567/hold/1", "Not done yet.", state="shipping", shipping="check")
        self.assertEqual(STATES[self.plane.state][0], "Shipping")
        self.assertEqual(self.plane.labels, [SHIP_LABEL])



class RealCases(unittest.TestCase):
    """The two tickets of 2026-12-20 to 12-22, filed before alerts were grouped by workload, as
    the broker keeps them; each comes back by itself once its alert's news says it still fires."""

    post, later, backup = Watch.post, Watch.later, Watch.backup

    def legacy(self, name, delivery, made, ref):
        subject = labalerts.group_subject(name, "litellm", "litellm-postgres-backup")
        ticket = relay.lab_alert_ticket(self.source, {"delivery": delivery, "subject": subject},
                                        {"alertname": name, "namespace": "litellm", "job": "litellm-postgres-backup", "severity": "warning"}, "lab-infra", True)
        ticket["title"] = f"Fix what the alert {name} points at: litellm-postgres-backup"     # as filed then
        for key in ("priority", "priority_why", "assignee"):
            ticket.pop(key, None)
        word, entry = self.tickets.add("acme", self.source, subject, delivery, ticket, self.now)
        live = self.tickets._items["acme"][entry["key"]]
        for part in ("firing", "since", "facts"):
            live.pop(part, None)
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": made}], self.now)
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "proposed", "rule": "no-paths", "ref": None, "url": None, "made": None}], self.now)
        self.desk.by_key[made] = dict(item("backlog"), ref=ref)
        return entry["key"]

    def setUp(self):
        Watch.setUp(self)
        self.legacy("BackupMissing", "am-0d8f4e4c0e1e9639-20261220T125000Z", "ghost/50626964307/event/1", "ticket 4357")
        self.legacy("KubeJobFailed", "am-89e92ea9030bc417-20261220T120100Z", "ghost/50621988113/event/1", "ticket 4347")
        # ticket 4357: the ops ghost's merge (lab-infra#1781) moved it to Shipping, label shipping:roll.
        self.desk.by_key["ghost/50626964307/event/1"] = dict(item("started", state="Shipping", changed=NOW, shipping=True, pull="lab-infra#1781"),
                                                            ref="ticket 4357")
        # ticket 4347 (GS-2790): closed "not planned" by Ops · Otto at 01:58Z while it fired.
        self.desk.by_key["ghost/50621988113/event/1"] = dict(item("cancelled", changed=NOW), ref="ticket 4347")
        self.missing = dict(alert(name="BackupMissing", fingerprint="1111111111111111", **BACKUP), startsAt="2026-12-20T12:50:00Z")
        self.failed_job = dict(alert(name="KubeJobFailed", fingerprint="3333333333333333", job="kube-state-metrics", **BACKUP),
                               startsAt="2026-12-20T12:01:00Z")

    def test_both_come_back_by_themselves_and_say_why(self):
        self.now = NOW + 7 * HOUR
        # Alertmanager tells both again (each its own webhook, as it groups by alert name).
        self.post(self.missing)
        self.post(self.failed_job)
        self.assertEqual(len(self.tickets._items["acme"]), 2, "no second ticket for the same failure")
        self.router.alert_watch()
        moves = {m["ref"]: m for m in self.desk.moves}
        shipping, cancelled = moves["ticket 4357"], moves["ticket 4347"]
        self.assertEqual((shipping["state"], shipping["ghost"], shipping["shipping"]), ("group:unstarted", "ops", "none"))
        self.assertEqual(shipping["text"], "Reopened: the alert BackupMissing still fires since 2026-12-20 12:50 UTC; the change in lab-infra#1781 "
                                           "did not clear it. It sat in Shipping for 7 h while it fired. Ops · Otto has it.")
        self.assertEqual((cancelled["state"], cancelled["ghost"]), ("group:unstarted", "ops"))
        self.assertEqual(cancelled["text"], "Reopened: the alert KubeJobFailed still fires since 2026-12-20 12:01 UTC. "
                                            "It sat in Cancelled for 7 h while it fired. Ops · Otto has it.")

    def test_another_alert_of_the_same_job_joins_its_ticket_not_a_new_one(self):
        """One ticket, so at most one run, for one workload: BackupFailedTwice about the backup goes to the job's ticket."""
        self.now = NOW + HOUR
        self.post(dict(alert(name="BackupFailedTwice", fingerprint="2222222222222222", severity="critical", **BACKUP), startsAt="2026-12-20T13:00:00Z"))
        self.assertEqual(len(self.tickets._items["acme"]), 2)
        self.assertEqual(sum(1 for e in self.tickets._items["acme"].values() if "BackupFailedTwice" in (e.get("firing") or {})), 1)

    def test_shipping_counts_as_shipping_whatever_its_state_group(self):
        """If the project makes Shipping a completed state, ticket 4357 still comes back."""
        self.desk.by_key["ghost/50626964307/event/1"] = dict(item("completed", state="Shipping", changed=NOW, shipping=True, pull="lab-infra#1781"),
                                                            ref="ticket 4357")
        self.now = NOW + 7 * HOUR
        self.post(self.missing)
        self.router.alert_watch()
        (move,) = [m for m in self.desk.moves if m["ref"] == "ticket 4357"]
        self.assertTrue(move["text"].startswith("Reopened: the alert BackupMissing still fires since 2026-12-20 12:50 UTC; the change in lab-infra#1781"))

    def test_a_resolve_as_its_first_news_closes_the_shipping_item(self):
        self.now = NOW + HOUR
        self.post(dict(self.missing, status="resolved", endsAt="2026-12-22T09:00:00Z"))
        self.router.alert_watch()
        (move,) = [m for m in self.desk.moves if m["ref"] == "ticket 4357"]
        self.assertEqual(move["state"], "group:completed")
        self.assertIn("after the change in lab-infra#1781", move["text"])

    def test_its_next_merge_is_done_only_once_the_alert_resolved(self):
        self.now = NOW + 7 * HOUR
        self.post(self.missing)
        self.router.alert_watch()                                    # reopened, as above
        # The ops ghost's next fix merges and the tick marks the item Live while BackupMissing still fires.
        self.desk.by_key["ghost/50626964307/event/1"] = dict(item("completed", state="Live", changed=self.now, pull="lab-infra#1802"), ref="ticket 4357")
        self.later(relay.WATCH_SECONDS)
        self.post(self.missing)
        self.router.alert_watch()
        hold = [m for m in self.desk.moves if m["ref"] == "ticket 4357"][-1]
        self.assertEqual((hold["state"], hold["shipping"]), ("shipping", "check"))
        self.assertIn("still fires since 2026-12-20 12:50 UTC, after the change in lab-infra#1802 merged", hold["text"])
        # The backup runs green: BackupMissing resolves, and only then is it done.
        self.desk.by_key["ghost/50626964307/event/1"] = dict(item("started", state="Shipping", changed=self.now, shipping=True, pull="lab-infra#1802"),
                                                            ref="ticket 4357")
        self.now += HOUR
        self.post(dict(self.missing, status="resolved", endsAt="2026-12-23T04:00:00Z"))
        self.router.alert_watch()
        done = [m for m in self.desk.moves if m["ref"] == "ticket 4357"][-1]
        self.assertEqual((done["state"], done["shipping"]), ("group:completed", "none"))
        self.assertEqual(done["text"], f"Done: the alert BackupMissing cleared at {relay._iso(self.now)}, after the change in lab-infra#1802.")


if __name__ == "__main__":
    unittest.main()
