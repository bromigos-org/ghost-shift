"""A Google connection carries its customer-data marking before first use
(docs/connections.md; docs/google.md, "What holds, and what a business
sets"): the founder names what holds customers' material when connecting
(the receiver writes it beside the sign-in, as the file `customer_data`), and
the desk adds it to what the configuration marks. With neither, every read
and act is refused before Google is asked."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import google_desk  # noqa: E402


class Marking(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "example"))
        self.asked = []

    def desk(self, config: dict) -> google_desk.GoogleDesk:
        sites = google_desk.parse_google_config(json.dumps({"businesses": {"example": config}}), {"example"})

        def send(*args, **kwargs):
            self.asked.append(args)
            raise AssertionError("Google must not be asked")

        return google_desk.GoogleDesk(sites, self.dir.name, send=send)

    def mark(self, value) -> None:
        with open(os.path.join(self.dir.name, "example", "customer_data"), "w", encoding="utf-8") as handle:
            handle.write(value if isinstance(value, str) else json.dumps(value))

    def test_unmarked_is_refused_before_google_is_asked(self):
        desk = self.desk({"own_domains": ["example.com"]})
        for call in (lambda: desk.read("example", "calendar", {}), lambda: desk.act("example", "doc_create", {}, "k1", "run/1")):
            with self.assertRaises(google_desk.GoogleError) as caught:
                call()
            self.assertEqual(caught.exception.reason, "customer_data_not_marked")
        self.assertEqual(self.asked, [])

    def test_none_is_an_answer(self):
        desk = self.desk({"own_domains": ["example.com"]})
        self.mark({"none": True})
        self.assertEqual(desk.site_for("example").customer_folders, frozenset())

    def test_the_founders_marking_adds_to_the_configuration(self):
        desk = self.desk({"own_domains": ["example.com"], "calendars": {"main": "primary", "clients": "c_42@group.calendar.google.com"},
                          "customer_data": {"folders": ["1Configured00"]}})
        self.mark({"folders": ["1FromConnect0"], "calendars": ["c_42@group.calendar.google.com"], "drives": ["0Drive"]})
        site = desk.site_for("example")
        self.assertEqual(site.customer_folders, frozenset({"1Configured00", "1FromConnect0"}))
        self.assertEqual(site.customer_calendars, frozenset({"clients"}), "a calendar named by its id is held by its name")
        self.assertEqual(site.customer_drives, frozenset({"0Drive"}))

    def test_a_marking_of_another_shape_is_no_marking(self):
        desk = self.desk({"own_domains": ["example.com"]})
        for bad in ("not json", {"folders": "x"}, {"other": []}, {"folders": ["../x y"]}, {}):
            self.mark(bad)
            with self.assertRaises(google_desk.GoogleError):
                desk.site_for("example")

    def test_the_configuration_alone_is_enough(self):
        desk = self.desk({"own_domains": ["example.com"], "customer_data": {"folders": ["1Configured00"]}})
        self.assertEqual(desk.site_for("example").customer_folders, frozenset({"1Configured00"}))


if __name__ == "__main__":
    unittest.main()
