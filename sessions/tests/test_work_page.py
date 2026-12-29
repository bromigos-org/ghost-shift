"""A ticket's finished work as one members' page (scripts/agentlib/workpage.py), through the real broker and store handlers: the builder's save lands as one page
for members in the ticket's session; the same work sent again is a duplicate
with no new version and no second page; new proof is the next version of the
same page. The database tests need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from urllib.parse import unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import broker as B  # noqa: E402
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import pagefile, proof, sessionids as ids, workpage  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER  # noqa: E402

READ = ("openid", "lab:read")
SHA = "cd" * 32
TICKET = {"owner": "bromigos-org", "repo": "agents", "number": 4133, "title": "Give each finished piece of ghost work one members' page", "ref": "ticket 1933"}
PULL = {"number": 4140, "title": "A members' page for each ticket's finished work", "url": "https://github.com/example-org/control/pull/4140",
        "merged_at": "2026-12-18T10:04:00Z", "summary": "Each ticket now has one page with what was done and its proof."}
MEDIA = [
    {"key": "bromigos/50296201-1/frame-before.png", "sha256": SHA, "kind": "image", "bytes": 2048, "state": "before", "caption": "The board before"},
    {"key": "bromigos/50296201-1/frame-after.png", "sha256": SHA, "kind": "image", "bytes": 2048, "state": "after", "caption": "The board after"},
]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class WorkPage(T.DatabaseCase):
    def setUp(self):
        super().setUp()
        self.bromigos = self.config.tenants["bromigos"]
        # Exercise broker/broker.py SessionPort.handle and pages with the real
        # grant table. Only the HTTP hop to sessions/sessions.py is in-process.
        store = "http://store.example"
        config = B.SessionsConfig(store, os.path.join(self.dir.name, "writer_broker_ghosts"), 60, {})
        desk = B.SessionDesk(config=config, append_url=store, send=self.send_to_store)
        self.broker = B.SessionPort(desk, clock=lambda: 1, log=lambda **_: None)

    def send_to_store(self, method, url, headers, body, timeout):
        status, answer = self.writer.handle(method, urlsplit(url).path, {k.lower(): v for k, v in headers.items()},
                                            "192.0.2.5", body)[:2]
        return status, json.dumps(answer).encode()

    def grant(self, anchor: str, run: str) -> dict:
        run_id, attempt = run.split(".")
        return {"grant": self.broker.desk.grants.issue("bromigos", run_id, attempt, anchor, 60, 1)}

    def send(self, grant, method, path, body):
        headers = {"authorization": f"Bearer {grant['grant']}"} if grant.get("grant") else {}
        return self.broker.handle(method, path, headers, "192.0.2.5", json.dumps(body).encode())

    def read(self, path, sub=OWNER):
        answer = self.reader.handle("GET", path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=READ)}"}, "192.0.2.4", b"")
        return answer[0], answer[1]

    def named(self, name):
        with self.pool.connection() as conn:
            P._as_tenant(conn, self.bromigos.id)
            return conn.execute("SELECT id, audience FROM page WHERE tenant_id = %s AND name = %s", (self.bromigos.id, name)).fetchall()

    def test_one_page_per_ticket_made_once_and_overwritten_without_duplicates(self):
        anchor = "github:42#4133"
        first = workpage.body(TICKET, PULL, None)
        made = workpage.write(self.grant(anchor, "501.1"), first, send=self.send)
        self.assertEqual((made["written"], made["status"], made["version"]), (True, "saved", 1), made)
        pid = made["page_id"]
        home = ids.session_id(self.bromigos.id, anchor)
        self.assertEqual(pid, P.page_id(self.bromigos.id, P.anchor_of({"kind": "session", "ref": home}, "work-agents-4133")))

        # The same work again, from a later run of the same ticket: the same page and version, no new one.
        again = workpage.write(self.grant(anchor, "502.1"), workpage.body(TICKET, PULL, None), send=self.send)
        self.assertEqual((again["written"], again["status"], again["page_id"], again["version"]), (True, "duplicate", pid, 1), again)

        # Its proof came later: the next version of the same page.
        with_proof = workpage.body(TICKET, PULL, proof.build("company-media", MEDIA))
        second = workpage.write(self.grant(anchor, "503.1"), with_proof, send=self.send)
        self.assertEqual((second["status"], second["page_id"], second["version"]), ("saved", pid, 2), second)
        self.assertEqual(workpage.write(self.grant(anchor, "504.1"), with_proof, send=self.send)["status"], "duplicate")

        # The after picture replaced under the same name and caption: the next version, not a duplicate.
        replaced = [dict(item, sha256="ef" * 32) if item["state"] == "after" else item for item in MEDIA]
        third = workpage.write(self.grant(anchor, "505.1"), workpage.body(TICKET, PULL, proof.build("company-media", replaced)), send=self.send)
        self.assertEqual((third["status"], third["page_id"], third["version"]), ("saved", pid, 3), third)
        # The after picture replaced again by a file whose checksum begins the same (same name and caption): the next
        # version, not `unchanged`.
        prefix = [dict(item, sha256="ef" * 6 + "0" * 52) if item["state"] == "after" else item for item in MEDIA]
        again_prefix = [dict(item, sha256="ef" * 6 + "1" * 52) if item["state"] == "after" else item for item in MEDIA]
        p1 = workpage.write(self.grant(anchor, "505.2"), workpage.body(TICKET, PULL, proof.build("company-media", prefix)), send=self.send)
        p2 = workpage.write(self.grant(anchor, "505.3"), workpage.body(TICKET, PULL, proof.build("company-media", again_prefix)), send=self.send)
        self.assertEqual([(r["status"], r["page_id"], r["version"]) for r in (p1, p2)], [("saved", pid, 4), ("saved", pid, 5)], (p1, p2))
        # And by one whose checksum differs only in its last character: the next version again.
        last = [dict(item, sha256="ef" * 6 + "1" * 51 + "2") if item["state"] == "after" else item for item in MEDIA]
        p3 = workpage.write(self.grant(anchor, "505.4"), workpage.body(TICKET, PULL, proof.build("company-media", last)), send=self.send)
        self.assertEqual((p3["status"], p3["page_id"], p3["version"]), ("saved", pid, 6), p3)
        # Merged again later the same day: the next version too.
        later = workpage.body(TICKET, {**PULL, "merged_at": "2026-12-18T21:30:05Z"}, proof.build("company-media", replaced))
        fourth = workpage.write(self.grant(anchor, "506.1"), later, send=self.send)
        self.assertEqual((fourth["status"], fourth["page_id"], fourth["version"]), ("saved", pid, 7), fourth)

        self.assertEqual(self.named("work-agents-4133"), [(pid, "members")], "one page for the ticket, for members")
        status, page = self.read(f"/v1/t/bromigos/pages/{pid}", sub=MEMBER)
        self.assertEqual(status, 200, page)
        self.assertEqual([v["version"] for v in page["versions"]], [7, 6, 5, 4, 3, 2, 1])
        self.assertEqual({v["by"]["kind"] for v in page["versions"]}, {"ghost"})
        status, version = self.read(f"/v1/t/bromigos/pages/{pid}/versions/2", sub=MEMBER)
        rows = {w["id"]: w for w in version["declaration"]["widgets"]}["proof"]["options"]["rows"]
        self.assertEqual([r[0] for r in rows], ["Before, pair 1", "After, pair 1"])

    def test_another_tickets_work_is_its_own_page(self):
        one = workpage.write(self.grant("github:42#4200", "601.1"), workpage.body({**TICKET, "number": 4200}, PULL, None), send=self.send)
        two = workpage.write(self.grant("github:42#4201", "602.1"), workpage.body({**TICKET, "number": 4201}, PULL, None), send=self.send)
        self.assertEqual((one["status"], two["status"]), ("saved", "saved"))
        self.assertNotEqual(one["page_id"], two["page_id"])

    def test_no_grant_or_one_never_issued_writes_nothing(self):
        body = workpage.body({**TICKET, "number": 4400}, PULL, None)
        for grant in ({}, {"grant": "never-issued"}):
            refused = workpage.write(grant, body, send=self.send)
            self.assertEqual((refused["written"], refused["status"]), (False, 403), grant)
        self.assertEqual(self.named("work-agents-4400"), [])

    def test_an_id_shaped_repository_makes_no_page(self):
        # A repository name the store would take as part of a page name, but that reads as an id: the builder refuses it, so
        # nothing reaches the store and no page shows it (CR-132).
        self.assertTrue(P.NAME_RE.fullmatch("work-deadbeef1-4500"), "the store alone would take it")
        with self.assertRaises(workpage.WorkPageError):
            workpage.body({**TICKET, "repo": "deadbeef1", "number": 4500, "title": ""},
                          {**PULL, "title": "", "url": "https://github.com/bromigos-org/deadbeef1/pull/4140"}, None)
        self.assertEqual(self.named("work-deadbeef1-4500"), [])
        # A name with digits that is not id-shaped is saved, and no id-shaped word is on the stored page.
        made = workpage.write(self.grant("github:42#4501", "801.1"),
                              workpage.body({**TICKET, "repo": "brodec2", "number": 4501, "title": ""},
                                            {**PULL, "title": "", "url": "https://github.com/bromigos-org/brodec2/pull/4140"}, None), send=self.send)
        self.assertEqual((made["written"], made["status"]), (True, "saved"), made)
        status, version = self.read(f"/v1/t/bromigos/pages/{made['page_id']}/versions/1", sub=MEMBER)
        self.assertEqual(status, 200, version)
        shown = version["declaration"]
        self.assertEqual(shown["title"], "brodec2#4501")
        self.assertEqual(pagefile.id_shaped(json.dumps({k: shown.get(k) for k in ("title", "about", "widgets")})), [])

    def test_id_shaped_owner_is_encoded_in_the_stored_pr_link(self):
        owner = "a1b2c3d4"
        url = f"https://github.com/{owner}/agents/pull/4140"
        save = workpage.body({**TICKET, "owner": owner, "number": 4600}, {**PULL, "url": url})
        made = workpage.write(self.grant("github:42#4600", "901.1"), save, send=self.send)
        self.assertEqual((made["status"], made["version"]), ("saved", 1), made)
        status, version = self.read(f"/v1/t/bromigos/pages/{made['page_id']}/versions/1", sub=MEMBER)
        self.assertEqual(status, 200, version)
        widgets = version["declaration"]["widgets"]
        self.assertEqual(pagefile.id_shaped(json.dumps(widgets)), [])
        self.assertNotIn(owner, json.dumps(widgets))
        text = next(widget["options"]["text"] for widget in widgets if widget["id"] == "done")
        target = text.split("[control#4140](", 1)[1].split(")", 1)[0]
        self.assertEqual(unquote(target), url)

    def test_pr_edits_beyond_display_limits_save_new_versions(self):
        pull = {**PULL, "title": "Original title " * 20, "summary": "Original summary " * 100}
        ticket = {**TICKET, "number": 4601}
        pid = None
        for n, change in enumerate(({}, {"title": pull["title"] + "edited"},
                                     {"title": pull["title"] + "edited", "summary": pull["summary"] + "edited"}), 1):
            save = workpage.body(ticket, {**pull, **change})
            result = workpage.write(self.grant("github:42#4601", f"902.{n}"), save, send=self.send)
            self.assertEqual((result["status"], result["version"]), ("saved", n), result)
            pid = pid or result["page_id"]
            self.assertEqual(result["page_id"], pid)
        self.assertEqual(self.named("work-agents-4601"), [(pid, "members")])

    def test_replacement_beyond_the_proof_table_saves_a_new_version(self):
        ticket = {**TICKET, "number": 4602}
        supplied = proof.build("company-media", [])
        supplied["videos"] = [
            {"kind": "video", "key": f"sample/123-1/clip-{n}.mp4", "name": f"clip-{n}.mp4",
             "bytes": 2048, "sha256": SHA}
            for n in range(pagefile.MAX_ROWS + 1)
        ]
        first = workpage.write(self.grant("github:42#4602", "903.1"), workpage.body(ticket, PULL, supplied), send=self.send)
        self.assertEqual((first["status"], first["version"]), ("saved", 1), first)
        supplied["videos"][-1]["sha256"] = "ef" * 32
        save = workpage.body(ticket, PULL, supplied)
        second = workpage.write(self.grant("github:42#4602", "903.2"), save, send=self.send)
        self.assertEqual((second["status"], second["page_id"], second["version"]), ("saved", first["page_id"], 2), second)
        replay = workpage.write(self.grant("github:42#4602", "903.3"), save, send=self.send)
        self.assertEqual((replay["status"], replay["page_id"], replay["version"]), ("duplicate", first["page_id"], 2), replay)
        self.assertEqual(self.named("work-agents-4602"), [(first["page_id"], "members")])

    def test_the_broker_refuses_non_object_and_invalid_unicode_page_bodies(self):
        grant = self.grant("github:42#4301", "701.2")
        save = workpage.body({**TICKET, "number": 4301}, PULL)
        for body in ([], {**save, "title": "Invalid " + chr(0xD800)}):
            with self.subTest(body_type=type(body).__name__):
                status, answer = self.send(grant, "POST", "/v1/session/page", body)
                self.assertEqual((status, answer["error"]), (400, "bad_request"))
        self.assertEqual(self.named("work-agents-4301"), [])

    def test_the_broker_refuses_a_save_that_names_its_maker(self):
        body = {**workpage.body({**TICKET, "number": 4300}, PULL, None), "by": "vector"}
        refused = workpage.write(self.grant("github:42#4300", "701.1"), body, send=self.send)
        self.assertEqual((refused["written"], refused["status"]), (False, 400))
        self.assertEqual(self.named("work-agents-4300"), [])


if __name__ == "__main__":
    unittest.main()
