"""Builders read the broker's alert-ticket entries (control#5668).

2026-12-22: ticket 4347, 4532 and 4545 were counted alarm-quiet while their
alerts fired, and nobody without the owner's access could see the bus's
entries, which lived only in the broker's memory and state file. The broker
now writes them, by bus key, in one log line (`alert_ticket_entries`) when
the tick reads its tickets; builders-read reads the broker's log (pods/log,
Loki). The entries carry state and times only: never the ticket's text,
the subject, the delivery or the facts.

The real EventTickets, the real events-config parser and the real broker
request handler, no stand-ins:

    python3 -m unittest discover -s tests -p test_alert_ticket_entries.py -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for where in (os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests")):
    if where not in sys.path:
        sys.path.insert(0, where)

import eventtickets  # noqa: E402  (broker/eventtickets.py)
from test_alerts import ALERTS, parsed  # noqa: E402  (broker/tests/test_alerts.py: the real events config parser)

NOW = 1_766_400_000.0          # 2025-12-22T10:40:00Z
SOURCE = parsed(ALERTS).businesses["acme"]["gcp-alerts"]
SECRET_TITLE = "Fix BackupFailedTwice: litellm-postgres-backup in litellm"
FIRST = "am-0123456789abcdef-20251222T103000Z-a1b2c3"
SECOND = "am-0123456789abcdef-20251222T103500Z-d4e5f6"


def filed(tickets: eventtickets.EventTickets, business: str = "acme", at: float = NOW) -> str:
    """One lab-alert group with two names firing, written down by the tick as ghost/77/event/1."""
    _word, entry = tickets.add(business, SOURCE, "alert/group-0123456789abcdef", FIRST, {"title": SECRET_TITLE}, at,
                               names={"BackupFailedTwice": "critical"}, facts={"namespace": "litellm"})
    tickets.add(business, SOURCE, "alert/group-0123456789abcdef", SECOND, {"title": SECRET_TITLE}, at + 60,
                names={"BackupMissing": "warning"})
    tickets.record(business, [{"key": entry["key"], "outcome": "recorded", "rule": None, "ref": None, "url": None,
                             "made": "ghost/77/event/1"}], at + 120)
    return entry["key"]


class Entries(unittest.TestCase):

    def test_each_entry_by_bus_key_with_its_state_and_times(self):
        tickets = eventtickets.EventTickets()
        key = filed(tickets)
        [entry] = tickets.entries("acme", NOW + 180)
        self.assertEqual(entry["key"], key)
        self.assertEqual(entry["made"], "ghost/77/event/1")
        self.assertEqual(entry["state"], "pending")
        self.assertEqual(entry["firing"], {"BackupFailedTwice": "critical", "BackupMissing": "warning"})
        self.assertEqual(entry["since"], {"BackupFailedTwice": "20251222T103000Z", "BackupMissing": "20251222T103500Z"})
        self.assertEqual(entry["seen"], "2025-12-22T10:41:00Z")
        self.assertEqual((entry["closed"], entry["close"], entry["ended"]), ("", None, {}))
        self.assertEqual(entry["source"], "gcp-alerts")

    def test_a_resolve_shows_when_it_ended_and_closed(self):
        tickets = eventtickets.EventTickets()
        filed(tickets)
        subject = "alert/group-0123456789abcdef"
        word, _ = tickets.close("acme", "gcp-alerts", subject, "am-x-resolved", NOW + 300, names=("BackupMissing",), ended="20251222T104400Z")
        self.assertEqual(word, "firing")
        [entry] = tickets.entries("acme", NOW + 300)
        self.assertEqual(entry["firing"], {"BackupFailedTwice": "critical"}, "one name still fires")
        self.assertEqual(entry["ended"], {"BackupMissing": "20251222T104400Z"})
        self.assertEqual(entry["closed"], "")
        tickets.close("acme", "gcp-alerts", subject, "am-y-resolved", NOW + 360, names=("BackupFailedTwice",), ended="20251222T104500Z")
        [entry] = tickets.entries("acme", NOW + 360)
        self.assertEqual((entry["firing"], entry["closed"]), ({}, "2025-12-22T10:46:00Z"))

    def test_no_ticket_text_subject_delivery_or_facts(self):
        tickets = eventtickets.EventTickets()
        filed(tickets)
        [entry] = tickets.entries("acme", NOW + 180)
        said = json.dumps(entry)
        for word in (SECRET_TITLE, "alert/group-", FIRST, SECOND, "litellm"):
            self.assertNotIn(word, said)
        self.assertEqual(set(entry), set(eventtickets.ENTRY_FIELDS))

    def test_another_business_and_a_week_old_entry_are_not_listed(self):
        tickets = eventtickets.EventTickets()
        filed(tickets)
        self.assertEqual(tickets.entries("other", NOW), [])
        self.assertEqual(tickets.entries("acme", NOW + eventtickets.KEEP_SECONDS + 200), [])

    def test_every_kept_entry_is_listed_newest_first(self):
        tickets = eventtickets.EventTickets()
        count = eventtickets.MAX_LOGGED + 5
        add_dropped(tickets, "acme", count, NOW)
        listed = tickets.entries("acme", NOW + count)
        self.assertEqual(len(listed), count, "past MAX_LOGGED too: every entry the bus keeps")
        self.assertEqual([e["key"] for e in listed[-2:]], [eventtickets.ticket_key("gcp-alerts", "incident/1"),
                                                           eventtickets.ticket_key("gcp-alerts", "incident/0")], "the oldest stay readable")
        newest = tickets.entries("acme", NOW + count, limit=1)
        self.assertEqual(newest[0]["key"], eventtickets.ticket_key("gcp-alerts", f"incident/{count - 1}"))


def add_dropped(tickets: eventtickets.EventTickets, business: str, count: int, at: float) -> None:
    """`count` incidents, one a second from `at`, each closed before the tick took it: dropped, still kept, and no
    longer counted towards MAX_PENDING."""
    for n in range(count):
        tickets.add(business, SOURCE, f"incident/{n}", f"d{n}", {"title": "x"}, at + n)
        assert tickets.close(business, "gcp-alerts", f"incident/{n}", f"c{n}", at + n)[0] == "dropped"


class LogLine(unittest.TestCase):
    """The tick's read of /v1/events/tickets writes the line, once per change."""

    def setUp(self):
        import test_broker
        if "github" not in test_broker.KEYS:
            test_broker.setUpModule()
        self.test_broker = test_broker
        self.case = test_broker.Case("setUp")
        self.case.setUp()
        self.addCleanup(self.case.dir.cleanup)
        self.jti = 0

    def read(self):
        self.jti += 1
        token = self.test_broker.sign(self.test_broker.tick_claims(jti=f"entries-{self.jti}"))
        status, _ = self.case.broker.handle("POST", "/v1/events/tickets", {"authorization": f"Bearer {token}"}, "192.0.2.11", b"{}")
        self.assertEqual(status, 200, self.case.lines[-1])
        return [line for line in self.case.lines if line.get("event") == "alert_ticket_entries"]

    def test_the_line_names_each_entry_and_is_written_again_only_on_change(self):
        # The tick's token is for the business `example` (test_broker).
        key = filed(self.case.broker.event_tickets, "example", self.case.now - 300)
        [line] = self.read()
        self.assertEqual(line["business"], "example")
        self.assertEqual([e["key"] for e in line["entries"]], [key])
        self.assertEqual(line["entries"][0]["made"], "ghost/77/event/1")
        self.assertEqual((line["count"], line["part"], line["parts"]), (1, 1, 1))
        self.assertNotIn(SECRET_TITLE, json.dumps(line))
        self.assertEqual(len(self.read()), 1, "nothing changed: no second line")
        self.case.broker.event_tickets.still_firing("example", "gcp-alerts", "alert/group-0123456789abcdef", self.case.now + 999,
                                                    names={"BackupMissing": "warning"}, delivery=SECOND)
        lines = self.read()
        self.assertEqual(len(lines), 2, "seen firing again: a new line")

    def test_more_than_one_lines_worth_is_written_in_parts_and_none_is_left_out(self):
        count = eventtickets.MAX_LOGGED + 5
        add_dropped(self.case.broker.event_tickets, "example", count, self.case.now - 3600)
        lines = self.read()
        self.assertEqual([(line["count"], line["part"], line["parts"], len(line["entries"])) for line in lines],
                         [(count, 1, 2, eventtickets.MAX_LOGGED), (count, 2, 2, 5)])
        keys = [e["key"] for line in lines for e in line["entries"]]
        self.assertEqual(sorted(keys), sorted(eventtickets.ticket_key("gcp-alerts", f"incident/{n}") for n in range(count)))
        self.assertEqual(keys[-1], eventtickets.ticket_key("gcp-alerts", "incident/0"), "the oldest is in the last part")

    def test_an_older_entry_expiring_writes_a_new_line(self):
        # Past the first line's worth: the oldest entry is in the second part, and a week after its last news it goes.
        tickets = self.case.broker.event_tickets
        count = eventtickets.MAX_LOGGED + 5
        add_dropped(tickets, "example", count, self.case.now - eventtickets.KEEP_SECONDS + 30)
        self.assertEqual(self.read()[-1]["count"], count)
        self.case.now += 30          # incident/0's last news is now exactly a week old (KEEP_SECONDS); the newest 100 are unchanged
        lines = self.read()
        self.assertEqual(len(lines), 4, "the bus dropped one: written again, both parts")
        self.assertEqual([line["count"] for line in lines[2:]], [count - 1, count - 1])
        keys = [e["key"] for line in lines[2:] for e in line["entries"]]
        self.assertNotIn(eventtickets.ticket_key("gcp-alerts", "incident/0"), keys)
        self.assertEqual(len(keys), count - 1)

    def test_no_entries_is_said_once(self):
        lines = self.read()
        self.assertEqual([(line["count"], line["entries"]) for line in lines], [(0, [])])
        self.assertEqual(len(self.read()), 1)


if __name__ == "__main__":
    unittest.main()
