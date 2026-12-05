"""Filters the mail desk makes (mail slice 8; mail_desk.py `filter_create`;
docs/mail.md, "Filters"): for one sender, only a `Ghosts/` label, archive and
mark read, built by code; a forward refused by code (decision 6); kept with
its reverse, which deletes only a filter this desk made. Gmail is a
stand-in; nothing here reaches Google.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import mail_desk as md  # noqa: E402
from test_mail_acts import ActGmail  # noqa: E402
from test_mail_desk import mailbox, make  # noqa: E402


class FilterGmail(ActGmail):
    def __init__(self):
        super().__init__()
        self.made_filters = {}

    def __call__(self, method, url, headers, body, timeout):
        path = url[len(gd.GMAIL) + 1:] if url.startswith(gd.GMAIL) else ""
        if method == "POST" and path == "settings/filters":
            self.calls.append((method, url, dict(headers), body))
            filter_id = f"ANe1Bm{len(self.made_filters):04d}"
            self.made_filters[filter_id] = json.loads(body)
            return self.ok({"id": filter_id, **json.loads(body)})
        if method == "DELETE" and path.startswith("settings/filters/"):
            self.calls.append((method, url, dict(headers), body))
            self.made_filters.pop(path.rsplit("/", 1)[1], None)
            return 204, {}, b""
        return super().__call__(method, url, headers, body, timeout)


class Filters(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mailbox(self.tmp.name)
        self.fake = FilterGmail()
        self.desk = make(self.tmp.name, self.fake)
        self.desk.act("example", "label_create", {"label": "Ghosts/Receipts", "key": "flt/label/1"})
        self.n = 0

    def make_filter(self, **args):
        self.n += 1
        return self.desk.act("example", "filter_create", {"key": f"flt/{self.n:04d}", **args})

    def refused(self, why, **args):
        with self.assertRaises(gd.Refusal) as caught:
            self.make_filter(**args)
        self.assertIn(why, caught.exception.why)

    def test_a_label_and_archive_for_one_sender_built_by_code(self):
        made = self.make_filter(**{"from": "billing@shop.example", "label": "Ghosts/Receipts", "archive": True})
        self.assertEqual(self.fake.made_filters[made["filter_id"]],
                         {"criteria": {"from": "billing@shop.example"}, "action": {"addLabelIds": ["Label_900"], "removeLabelIds": ["INBOX"]}})
        self.assertTrue(made["takes_out_of_inbox"])
        self.assertFalse(self.make_filter(**{"from": "shop.example", "label": "Ghosts/Receipts"})["takes_out_of_inbox"], "label only")

    def test_never_a_forward_and_only_these_actions(self):
        self.refused("never forwards", **{"from": "a@b.example", "archive": True, "forward": "me@elsewhere.example"})
        self.refused("not an argument", **{"from": "a@b.example", "archive": True, "trash": True})
        self.refused("at least one", **{"from": "a@b.example"})
        self.refused("a label under Ghosts/", **{"from": "a@b.example", "label": "INBOX"})
        self.refused("one sender", **{"from": "a@b.example OR c@d.example", "archive": True})
        with self.assertRaises(gd.GoogleError):
            self.desk._write("example", "POST", "settings/filters", {"criteria": {"from": "a@b.example"}, "action": {"forward": "x@y.example"}})
        self.assertEqual(md.filter_body("a@b.example", None, True, True)["action"], {"addLabelIds": [], "removeLabelIds": ["INBOX", "UNREAD"]})
        with open(md.__file__, encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn('"forward":', source.split("def filter_body")[1].split("def ")[0], "the body code builds has no forward")

    def test_undo_deletes_only_its_own_filter(self):
        made = self.make_filter(**{"from": "news@list.example", "archive": True, "mark_read": True})
        self.desk.act("example", "undo", {"act_id": made["act_id"], "key": "flt/undo/1"})
        self.assertEqual(self.fake.made_filters, {}, "taken back")
        self.desk._made_filters.clear()
        with self.assertRaises(gd.Refusal):
            self.desk._apply("example", "filter_delete", None, "ANe1Bm9999")

    def test_the_filters_made_outlive_a_restart(self):
        made = self.make_filter(**{"from": "news@list.example", "archive": True})
        kept = json.loads(json.dumps(self.desk.snapshot(0)))
        self.assertEqual(kept["filters"], {"example": [made["filter_id"]]})
        fresh = make(self.tmp.name, self.fake)
        fresh.restore(kept, 0)
        fresh.act("example", "undo", {"act_id": made["act_id"], "key": "flt/undo/2"})
        self.assertEqual(self.fake.made_filters, {})


if __name__ == "__main__":
    unittest.main()
