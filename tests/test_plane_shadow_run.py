"""The work run's shadow of starting from the Plane item itself (docs/plane.md,
"Starting from the item", P4b 3a): its `ledgers` job reads the item its issue
was copied from through the broker (`POST /v1/plane/item`), with its identity
token alone, and hands it on in the ledgers file; the prepare job says whether
a start from the item would take the copy's task. Nothing is decided from it.

Run: python3 -m unittest discover -s tests -p test_plane_shadow_run.py
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import fake_github as fx

import ledgers_fetch
import work
from agentlib import config, ledgerread, trackers

from test_plane import PLANE, PROJECT, document, item, ledger_line, uid

BROKER = "http://broker:8080"
RUN = 4242


def cfg():
    return config.parse(fx.BUSINESS + PLANE)


def plane_part(*bodies, author="github-actions[bot]"):
    return {"plane": {"lines": [{"key": f"gh-{i + 1}", "author": author, "at": fx.ago(hours=2), "body": body} for i, body in enumerate(bodies)]}}


def copy_of(raw, url=None):
    (one,), _ = trackers.PLANE.parse_items(document(raw), cfg().plane)
    body, _hidden = trackers.PLANE.ticket_body(one, url if url is not None else cfg().plane.item_url(one["ref"]), trackers.vouched(one))
    return {"number": 501, "title": trackers.ticket_title(one), "body": body}


class Fetch(unittest.TestCase):
    def fetch(self, parts, answer=(200, None), env=None):
        sent = []
        env = {"IN_REPO": "app", "IN_ISSUE": "501", **(env or {})}

        def reply(request, max_bytes, timeout):
            sent.append((request.full_url, json.loads(request.data), request.headers.get("Authorization")))
            status, doc = answer
            return status, doc if doc is not None else document(item())

        with mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="": env.get(name, default)), \
                mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=reply):
            return ledgers_fetch.fetch_plane_item(BROKER, cfg(), parts) + (sent,)

    def test_the_item_the_ledger_names_is_read_by_its_reference(self):
        found, words, sent = self.fetch(plane_part(fx_body(ledger_line())))
        self.assertEqual((found["item"], found["ref"], words), (uid(7), "ACME-7", "Plane item ACME-7: fetched"))
        self.assertEqual(found["document"]["projects"][0]["items"][0]["id"], uid(7))
        (url, ask, auth), = sent
        self.assertEqual((url, ask, auth), (f"{BROKER}/v1/plane/item", {"ref": "ACME-7", "label": "ghost-ready"}, "Bearer a.b.c"))

    def test_nothing_without_a_line_for_this_issue_or_by_another_author(self):
        for parts, env in ((plane_part(fx_body(ledger_line(issue=502))), None), (plane_part(fx_body(ledger_line()), author="someone"), None),
                           ({}, None), (plane_part(fx_body(ledger_line())), {"IN_ISSUE": ""})):
            with self.subTest(parts=parts, env=env):
                found, _words, sent = self.fetch(parts, env=env)
                self.assertEqual((found, sent), (None, []))

    def test_a_broker_from_before_the_route_is_no_item(self):
        found, words, _sent = self.fetch(plane_part(fx_body(ledger_line())), answer=(404, {"error": "not found"}))
        self.assertIsNone(found)
        self.assertIn("answered 404", words)


def fx_body(comment: dict) -> str:
    return comment["body"]


class Shadow(unittest.TestCase):
    def shadow(self, issue, raw=None, run=RUN, data=None):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ledgers.json")
            doc = document(raw if raw is not None else item())
            with open(path, "w", encoding="ascii") as out:
                json.dump(data or {"schema": 2, "run": RUN, "job": "ledgers", "ledgers": {},
                                   "plane_item": {"item": uid(7), "ref": "ACME-7", "document": doc}}, out)
            said = io.StringIO()
            with redirect_stdout(said), mock.patch.object(work.runtime, "summary"):
                word = work.plane_shadow(cfg(), {"repo": "app", "issue": 501}, issue, path=path, run=run)
            return word, said.getvalue()

    def test_same_edited_other_and_gone(self):
        copy = copy_of(item())
        word, said = self.shadow(copy)
        self.assertEqual(word, "same")
        self.assertIn("::notice::Plane item shadow: ACME-7 same", said)
        self.assertEqual(self.shadow(copy, item(description_html="<p>It crashes on a lone quote.</p>"))[0], "edited")
        self.assertEqual(self.shadow({"number": 501, "body": "someone's own issue"})[0], "other")
        self.assertEqual(self.shadow(copy, item(n=8))[0], "gone", "not the item the ledger names")

    def test_another_run_s_file_or_none_is_no_shadow(self):
        self.assertEqual(self.shadow(copy_of(item()), run=RUN + 1)[0], "")
        self.assertEqual(self.shadow(copy_of(item()), data={"schema": 2, "run": RUN, "job": "ledgers", "ledgers": {}})[0], "")
        self.assertIsNone(ledgerread.plane_item("", RUN))


if __name__ == "__main__":
    unittest.main()
