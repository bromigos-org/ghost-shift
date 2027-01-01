"""A restarted broker knows within a minute which of its alert tickets fire (labalerts.py
`AlertsAtStart`; docs/events.md, "Lab alerts"). The broker restarts several times a day with new
images; Alertmanager tells a group that keeps firing unchanged again only every four hours. On
2026-12-22 the tick counted ticket 4347's and 4545's tickets quiet while their alerts fired. Now the
broker asks Prometheus once at its start what fires, opens again a filed ticket closed while its
group still fires, and until it has asked the tick hears "not known yet", never "quiet". And
each tick's list says which filed tickets it leaves out and why. The real webhook, router and
tickets; Prometheus a stand-in. No network."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import labalerts  # noqa: E402
import relay  # noqa: E402
from eventtickets import EventTickets  # noqa: E402
from test_lab_alerts import LAB_ALERTS, alert, registry, webhook  # noqa: E402
from test_relay import Broker  # noqa: E402
from webhook import WebhookPort  # noqa: E402

NOW = 1_796_000_000.0          # 2026-11-30T00:53:20Z
HOUR = 3600
MADE = "ghost/50621988113/event/1"
NEW_JOB = "litellm-postgres-backup-29964225"


def failed_job(status="firing", job=NEW_JOB, start="2026-11-29T12:01:00Z", fingerprint="bbbbbbbbbbbbbbbb", end=""):
    made = dict(alert(name="KubeJobFailed", status=status, fingerprint=fingerprint, namespace="litellm", job_name=job), startsAt=start)
    if end:
        made["endsAt"] = end
    return made


def prometheus(*alerts):
    """`ALERTS{alertstate="firing"}` as broker.py `shape_series` gives it."""
    return [{"labels": {"__name__": "ALERTS", "alertstate": "firing", **a}, "value": 1.0} for a in alerts]


FIRING = {"alertname": "KubeJobFailed", "severity": "warning", "namespace": "litellm", "job_name": NEW_JOB}


class Lab:
    """One broker's alert path, from its saved state: a restart is a new one from the old one's snapshot."""

    def __init__(self, clock, saved=None):
        self.broker, self.tickets, self.clock = Broker(), EventTickets(), clock
        if saved is not None:
            self.tickets.restore(saved, clock())
        cfg = registry(LAB_ALERTS)
        self.router = relay.Router(self.broker, cfg, self.tickets, clock=clock)
        self.alerts = labalerts.LabAlerts(self.broker, cfg, lambda: self.router, "", ("acme",), log=self.broker.log, clock=clock)
        self.port = WebhookPort(sites={}, secret_dir="", wakes=self.broker.wakes, log=self.broker.log, clock=clock, alerts=self.alerts)

    def post(self, *alerts):
        return self.port.handle("POST", "/v1/alertmanager/acme", {}, "alertmanager-0", webhook(*alerts))

    def file(self):
        """The tick files the group's ticket in Plane."""
        (entry,) = self.tickets._items["acme"].values()
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.clock())
        self.tickets.record("acme", [{"key": entry["key"], "outcome": "proposed", "rule": "no-paths", "ref": None, "url": None, "made": None}], self.clock())

    def at_start(self, read):
        slept = []
        start = labalerts.AlertsAtStart(self.alerts, self.tickets, read, log=self.broker.log, clock=self.clock, sleep=slept.append)
        self.tickets.awaiting(start.businesses())
        return start, slept


class AtStart(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.lab = Lab(lambda: self.now)

    def restart(self):
        self.lab = Lab(lambda: self.now, saved=self.lab.tickets.snapshot(self.now))

    def test_an_alert_firing_for_hours_a_restart_and_the_next_tick_hears_it_fires(self):
        self.lab.post(failed_job())
        self.lab.file()
        self.now += 5 * HOUR
        self.restart()
        start, _slept = self.lab.at_start(lambda: prometheus(FIRING))
        said = self.lab.tickets.pending("acme", self.now)
        self.assertEqual((said["known"], said["open"]), (False, [MADE]), "not known yet: the tick waits rather than calling it quiet")
        self.assertTrue(start.once())
        said = self.lab.tickets.pending("acme", self.now)
        self.assertEqual((said["known"], said["open"], said["left_out"]), (True, [MADE], {}))
        line = next(l for l in self.lab.broker.lines if l.get("event") == "alerts_at_start")
        self.assertEqual((line["result"], line["firing"], line.get("seen")), ("read", 1, 1))

    def test_a_filed_ticket_closed_while_its_group_still_fires_opens_again_at_the_start(self):
        self.lab.post(failed_job())
        self.lab.file()
        # However it came to be closed (a resolve the broker took for the whole group), its group fires now.
        self.lab.post(failed_job(status="resolved", end="2026-11-30T02:00:00Z"))
        said = self.lab.tickets.pending("acme", self.now)
        self.assertEqual((said["open"], said["left_out"]), ([], {MADE: {"why": "closed", "at": "2026-11-30T00:53:20Z"}}), "the tick's line says why")
        self.now += HOUR
        self.restart()
        start, _slept = self.lab.at_start(lambda: prometheus(FIRING))
        self.assertTrue(start.once())
        said = self.lab.tickets.pending("acme", self.now)
        self.assertEqual((said["known"], said["open"]), (True, [MADE]), "open again: the next tick starts it")
        self.assertIn("reopened", [l.get("result") for l in self.lab.broker.lines if l.get("event") == "event_act"])
        # Alertmanager's own repeat later changes nothing: still the one ticket, open.
        self.lab.post(failed_job())
        self.assertEqual(self.lab.tickets.pending("acme", self.now)["open"], [MADE])
        self.assertEqual(len(self.lab.tickets._items["acme"]), 1)

    def test_a_ticket_a_person_or_vector_cancelled_is_never_opened_again_by_the_start_read(self):
        """Prometheus lists an alert Alertmanager silenced as firing, and the broker cannot ask Alertmanager
        for its silences: only a ticket the bus closed by itself opens again at the start."""
        for word in ("person", "vector"):
            with self.subTest(word=word):
                self.lab = Lab(lambda: self.now)
                self.lab.post(failed_job())
                self.lab.file()
                (entry,) = self.lab.tickets._items["acme"].values()
                self.lab.tickets.note_watch("acme", entry["key"], spell=1, word=word)       # as the watch read the item's cancel
                self.lab.post(failed_job(status="resolved", end="2026-11-30T00:40:00Z"))
                self.restart()
                start, _slept = self.lab.at_start(lambda: prometheus(FIRING))
                self.assertTrue(start.once())
                self.assertEqual(self.lab.tickets.pending("acme", self.now)["open"], [], "their word stands")

    def test_the_watch_keeps_who_cancelled_it_a_person_or_vector_but_not_a_ghost(self):
        from test_lab_alert_watch import Desk, item  # beside this file
        for by, word in (({"bot": False, "known": True, "at": NOW, "vector": False}, "person"),
                         ({"bot": True, "known": True, "at": NOW, "vector": True}, "vector"),
                         ({"bot": True, "known": True, "at": NOW, "vector": False}, None),
                         ({"bot": False, "known": False, "at": NOW, "vector": False}, None)):
            with self.subTest(by=by):
                self.lab = Lab(lambda: self.now)
                desk = Desk()
                desk.item = item("cancelled", cancelled_by=by)
                self.lab.broker.plane = desk
                self.lab.post(failed_job())
                self.lab.file()
                self.lab.post(failed_job(status="resolved", end="2026-11-30T00:40:00Z"))
                self.lab.router.alert_watch()
                (entry,) = self.lab.tickets._items["acme"].values()
                self.assertEqual((entry.get("watch") or {}).get("word"), word)

    def test_what_does_not_fire_or_was_never_filed_is_left_to_alertmanager(self):
        self.lab.post(failed_job())                       # not filed yet: Alertmanager's own webhooks file it
        self.lab.post(failed_job(status="resolved", end="2026-11-30T02:00:00Z"))
        self.restart()
        start, _slept = self.lab.at_start(lambda: prometheus({**FIRING, "job_name": "other-backup-29964225"}))
        self.assertTrue(start.once())
        self.assertEqual(self.lab.tickets.pending("acme", self.now)["open"], [])
        self.assertEqual(len(self.lab.tickets._items["acme"]), 1, "nothing filed from the start's read")

    def test_one_that_cleared_while_the_tick_was_filing_it_is_a_filed_one(self):
        """2026-12-26: 34 stood in Backlog for good, their alerts over; three fired again and never started."""
        from test_lab_alert_watch import Desk, item  # beside this file
        for name, saved in (("the tick says so", False), ("one saved before this rule", True)):
            with self.subTest(name):
                self.now = NOW
                self.lab = Lab(lambda: self.now)
                desk = Desk()
                desk.item = item("backlog")
                self.lab.post(failed_job())
                self.lab.post(failed_job(status="resolved", end="2026-11-30T00:40:00Z"))
                (entry,) = self.lab.tickets._items["acme"].values()
                self.assertEqual(entry["state"], "dropped")
                if saved:
                    entry.update(made=MADE, outcome="recorded")
                    self.restart()
                else:
                    self.lab.tickets.record("acme", [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None, "made": MADE}], self.now)
                self.assertEqual([e["state"] for e in self.lab.tickets._items["acme"].values()], ["closed"], "over: it takes no place among those that wait")
                self.lab.broker.plane = desk
                self.lab.router.alert_watch()
                (moved,) = desk.moves
                self.assertIn("cleared by itself", moved["text"])
                self.now += HOUR
                self.lab.post(failed_job(start="2026-11-30T01:50:00Z"))
                self.assertEqual(self.lab.tickets.pending("acme", self.now)["open"], [MADE], "it fires again: the tick hears so")

    OTHER = {**FIRING, "job_name": "other-backup-29964225"}

    def over(self, *firing, after=27 * HOUR, **found):
        """What became of a filed ticket whose resolve never came, at a start `after` seconds after its last news:
        (the tick's list, the watch's moves). `found`: what the item reads."""
        from test_lab_alert_watch import Desk, item  # beside this file
        self.now = NOW
        self.lab = Lab(lambda: self.now)
        self.lab.post(failed_job())
        self.lab.file()
        self.now += after
        self.restart()
        desk = self.lab.broker.plane = Desk()
        desk.item = item(found.pop("group", "unstarted"), changed=self.now, **found)
        start, _slept = self.lab.at_start(lambda: prometheus(*firing))
        self.assertTrue(start.once())
        self.lab.router.alert_watch()
        return self.lab.tickets.pending("acme", self.now), desk.moves

    def test_one_whose_alert_is_over_though_no_resolve_came_closes_at_the_start(self):
        """ticket 4357 stood as firing three days after its alert was gone (2026-12-26)."""
        for group in ("backlog", "unstarted"):
            with self.subTest(group):
                said, (move,) = self.over(self.OTHER, group=group)
                self.assertEqual((said["open"], [c["made"] for c in said["closes"]]), ([], [MADE]), "the tick hears that it is over")
                self.assertEqual(move["state"], "group:cancelled")
                self.assertIn("is over: it was last seen firing at 2026-11-30T00:53:20Z and does not fire at 2026-12-01T03:53:20Z. No word that it resolved "
                              "came. If it fires again", move["text"])
        # Should it fire after all, Alertmanager's repeat opens it again, of the same spell too, but not a late one of a name that resolved.
        (entry,) = self.lab.tickets._items["acme"].values()
        self.assertEqual(entry["state"], "pending")
        holds = lambda: not self.lab.tickets.unheld("acme", "lab-alerts", entry["subject"], {"KubeJobFailed": "warning"}, entry["delivery"])
        self.assertFalse(holds())
        entry["ended"] = {"KubeJobFailed": "20261201T000000Z"}
        self.assertTrue(holds())
        del entry["ended"]
        self.now += HOUR
        self.lab.post(failed_job())
        self.assertEqual(self.lab.tickets.pending("acme", self.now)["open"], [MADE])

    def test_one_with_a_change_of_its_own_or_a_person_s_is_the_lead_s(self):
        by = lambda bot, known=True: {"bot": bot, "known": known, "at": NOW, "vector": False}
        for name, found, kept in (("its own change", {"pull": "app#7"}, "it has a change of its own, app#7"), ("a person moved it", {"moved_by": by(False)}, "a person moved it last"),
                                  ("nobody known", {"moved_by": by(False, False)}, "a person moved it last"), ("a ghost at work", {"group": "started"}, None)):
            with self.subTest(name):
                said, moves = self.over(self.OTHER, **found)
                self.assertEqual((moves, said["closes"], said["open"]), ([], [], []), "nothing closes it, and nothing starts for it")
                self.assertEqual(said["left_out"][MADE], {"why": "silent", "at": "2026-11-30T00:53:20Z", **({"kept": kept} if kept else {})})
        self.assertEqual(len(self.over(self.OTHER, moved_by=by(True))[1]), 1, "the watch's own move")

    def test_one_heard_of_again_is_not_taken_for_silent_until_a_start_says_so_anew(self):
        self.over(self.OTHER, pull="app#7")
        (entry,) = self.lab.tickets._items["acme"].values()
        entry["seen"], entry["watch"] = self.now, {**entry["watch"], "silent": True, "due": True}
        self.lab.router.alert_watch()
        self.lab.broker.plane.item["pull"] = ""
        self.now += 27 * HOUR
        self.lab.router.alert_watch()
        self.assertEqual(self.lab.broker.plane.moves, [])
        self.assertEqual(self.lab.tickets.pending("acme", self.now)["left_out"][MADE]["why"], "silent")
        self.assertNotIn("kept", self.lab.tickets.pending("acme", self.now)["left_out"][MADE])

    def test_it_stays_while_anything_says_it_may_fire(self):
        by_day = ("it fires", (FIRING,), 27 * HOUR), ("heard of within the day", (self.OTHER,), 25 * HOUR)
        for name, firing, after in by_day:
            with self.subTest(name):
                said, _moves = self.over(*firing, after=after)
                self.assertEqual((said["open"], said["closes"]), ([MADE], []))
        cut = tuple({**FIRING, "job_name": f"other{n}-29964225"} for n in range(300))
        for name, firing in (("it fires, and no rule makes it work now", ({**FIRING, "kind": "money"},)), ("an empty answer", ()), ("a list that may be cut", cut)):
            with self.subTest(name):
                said, moves = self.over(*firing)
                self.assertEqual((said["open"], said["closes"], moves), ([], [], []), "a day without news starts nothing, and closes nothing by itself")

    def test_only_a_lab_alert_s_group_goes_silent_and_news_keeps_it_open(self):
        """Alertmanager repeats what fires; no other source of the bus does, so its silence says nothing."""
        self.over(FIRING)
        (entry,) = self.lab.tickets._items["acme"].values()
        tickets = self.lab.tickets
        self.assertIsNone(tickets.close_silent("acme", entry["key"], 1, self.now), "seen firing since the watch was asked")
        self.now += 27 * HOUR
        self.assertIsNone(tickets.close_silent("acme", entry["key"], 2, self.now), "another spell than the one it read")
        self.assertEqual(tickets.pending("acme", self.now)["open"], [])
        entry["firing"] = {}
        self.assertEqual(tickets.pending("acme", self.now)["open"], [MADE])
        self.assertEqual(tickets.ask_silent("acme", "lab-alerts", set(), self.now), 0)

    def test_what_fires_past_the_fiftieth_is_seen_too(self):
        said, _moves = self.over(*({**FIRING, "job_name": f"other{n}-29964225"} for n in range(60)), FIRING)
        self.assertEqual(said["open"], [MADE])

    def test_a_money_alert_never_opens_a_fix_ticket(self):
        self.lab.post(failed_job())
        self.lab.file()
        self.lab.post(failed_job(status="resolved", end="2026-11-30T02:00:00Z"))
        self.restart()
        start, _slept = self.lab.at_start(lambda: prometheus({**FIRING, "kind": "money"}))
        self.assertTrue(start.once())
        self.assertEqual(self.lab.tickets.pending("acme", self.now)["open"], [])

    def test_prometheus_away_is_tried_each_minute_and_after_fifteen_the_saved_state_stands(self):
        self.lab.post(failed_job())
        self.lab.file()
        self.restart()
        start, slept = self.lab.at_start(lambda: None)

        def sleep(seconds):
            slept.append(seconds)
            self.now += seconds
        start.sleep = sleep
        start.run()
        self.assertEqual(len(slept), 15, "once a minute")
        said = self.lab.tickets.pending("acme", self.now)
        self.assertEqual((said["known"], said["open"]), (True, [MADE]), "a broken read never stops alert work: the saved state")
        (line,) = [l for l in self.lab.broker.lines if l.get("event") == "alerts_at_start"]
        self.assertEqual((line["result"], line["finding"], line["minutes"]), ("unreachable", True, 15))

    def test_a_broker_that_never_asks_says_it_knows(self):
        """Tests and a broker with no Prometheus address: as before, what it saved is what it knows."""
        self.assertTrue(EventTickets().pending("acme", NOW)["known"])

    def test_prometheus_s_alerts_as_alertmanager_tells_them(self):
        data = labalerts.alerts_now(prometheus(FIRING, {"alertname": ""}), NOW)
        (one,) = data["alerts"]
        self.assertEqual((one["status"], one["startsAt"], one["labels"].get("alertstate")), ("firing", "2026-11-30T00:53:20Z", None))
        self.assertRegex(one["fingerprint"], r"^[0-9a-f]{16}$")
        self.assertEqual(labalerts.alerts_now(prometheus(FIRING), NOW + 60)["alerts"][0]["fingerprint"], one["fingerprint"], "its labels' alone")


if __name__ == "__main__":
    unittest.main()
