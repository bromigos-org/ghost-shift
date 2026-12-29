"""A review card's media (ticket 5780, a part of ticket 734; docs/sessions.md, "What to look at"): besides pictures,
clips and pages, a card carries a palette (a theme's swatches, as data) and a diff (a stored `.diff` or `.patch` of
the company's own, with the files and lines in question). The read gives each as a surface draws it; the store serves
the diff file, like a picture, only to the company's owners and members (`renders/<id>`), never to a viewer; a card
with nothing to look at reads `look: []`. The shape tests need no database; the rest needs a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import dataclasses
import http.server
import json
import os
import tempfile
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import objstore  # noqa: E402
import test_requests as R  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER, fleet_event  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
# The agent-media bucket as the repository's store tests already stand it in (GET only: any other verb is refused by
# BaseHTTPRequestHandler with 501; an unknown key is 404, as the bucket answers), so the renders route reads real bytes.
from test_slice2b import FakeS3  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
import ghosts_mcp  # noqa: E402  (the ghosts tool a work run asks with)
import broker  # noqa: E402  (the real account broker between the tool and the store, as in test_ghost_page_tools.py)

ANCHOR = "github:42#5780"
OPTIONS = [{"id": "ship", "label": "Ship it", "effect": "merge the new theme", "kind": "choose"},
           {"id": "change", "label": "Change it", "effect": "send it back with notes", "kind": "decline"}]
PALETTE = {"kind": "palette", "caption": "The Wick theme", "option": "ship",
           "swatches": [{"hex": "#0B0F14", "name": "Night"}, {"hex": "#39ff14", "name": "Phosphor"}, {"hex": "#e6edf3"}]}
DIFF = {"kind": "diff", "key": "bromigos/578-1/changes.diff", "caption": "The theme's colours",
        "files": [{"path": "themes/wick/colors.toml", "lines": "12-40"}, {"path": "themes/wick/README.md"}]}
RENDER = {"kind": "picture", "key": "bromigos/578-1/render-after.png", "caption": "The bar, after", "option": "ship"}
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
DIFF_BYTES = b"--- a/themes/wick/colors.toml\n+++ b/themes/wick/colors.toml\n@@ -12,1 +12,1 @@\n-accent = \"#00ff00\"\n+accent = \"#39ff14\"\n"


def payload(look, options=OPTIONS):
    S._request_payload("request.opened", {"category": "design", "question": "Ship the Wick theme?", "options": options,
                                          "expires_at": "2026-12-30T00:00:00Z", "look": look})


class Shape(unittest.TestCase):
    def test_a_palette_and_a_diff_are_things_to_look_at(self):
        payload([RENDER, PALETTE, DIFF])
        payload([{"kind": "diff", "key": "bromigos/578-1/fix.patch", "caption": "The fix"}])   # the files are optional

    def test_what_a_palette_or_a_diff_refuses(self):
        for look, why in (([{**PALETTE, "swatches": [{"hex": "green"}]}], "a colour by name"),
                          ([{**PALETTE, "swatches": [{"hex": "#39ff1"}]}], "a short hex"),
                          ([{**PALETTE, "swatches": [{"hex": "url(https://example.com/x)"}]}], "an address as a colour"),
                          ([{**PALETTE, "swatches": []}], "no swatches"),
                          ([{**PALETTE, "swatches": [{"hex": "#000000"}] * (S.LOOK_SWATCHES + 1)}], "too many swatches"),
                          ([{**PALETTE, "key": "bromigos/578-1/a.png"}], "a palette with a file"),
                          ([{"kind": "palette", "caption": "x"}], "a palette with no swatches"),
                          ([{**DIFF, "key": "https://example.com/a.diff"}], "a web address"),
                          ([{**DIFF, "key": "bromigos/578-1/changes.html"}], "not a diff file"),
                          ([{**DIFF, "key": "bromigos/578-1/a.png"}], "a picture named a diff"),
                          ([{**DIFF, "files": [{"path": "../../etc/passwd"}]}], "a path that climbs out"),
                          ([{**DIFF, "files": [{"path": "/etc/passwd"}]}], "an absolute path"),
                          ([{**DIFF, "files": [{"path": "a.py", "lines": "all of them"}]}], "lines that are not lines"),
                          ([{**DIFF, "files": [{"path": "a.py"}] * (S.LOOK_DIFF_FILES + 1)}], "too many files"),
                          ([{**RENDER, "swatches": PALETTE["swatches"]}], "swatches on a picture"),
                          ([{**RENDER, "files": DIFF["files"]}], "files on a picture")):
            with self.subTest(why=why), self.assertRaises(S.Invalid):
                payload(look)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Card(R.RequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Company storage, read through the store's read-only bucket user (objstore.Bucket.get), as the renders route reads it.
        cls.s3 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeS3)
        cls.addClassCleanup(cls.s3.server_close)
        threading.Thread(target=cls.s3.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.s3.shutdown)
        for name in ("media_access", "media_secret"):
            with open(os.path.join(cls.dir.name, name), "w") as handle:
                handle.write(name * 4)
        media = objstore.Bucket(f"http://127.0.0.1:{cls.s3.server_address[1]}", "agent-media", "us-east-1", os.path.join(cls.dir.name, "media_access"),
                                os.path.join(cls.dir.name, "media_secret"), timeout=5)
        cls.config = dataclasses.replace(cls.config, media=media)
        for holder in (cls.store, cls.reader, cls.service, cls.writer):
            holder.config = cls.config
        for path, data in (("/agent-media/bromigos/578-1/changes.diff", DIFF_BYTES), ("/agent-media/bromigos/578-1/unrelated.diff", DIFF_BYTES),
                           ("/agent-media/bromigos/578-1/owners.patch", DIFF_BYTES), ("/agent-media/bromigos/5780-1/render-1.png", PNG_BYTES),
                           ("/agent-media/bromigos/5780-1/render-2.png", PNG_BYTES)):
            FakeS3.objects[path] = data
            cls.addClassCleanup(FakeS3.objects.pop, path, None)

    def recorded(self, n, key, name, kind, size=len(DIFF_BYTES)):
        status, answer = self.post([fleet_event(type_="artifact.recorded", key=f"5780/{n}", anchor=ANCHOR, **{"class": "work"},
                                                payload={"repo": "app", "issue": 5780, "bucket": "agent-media", "key": key, "name": name,
                                                         "kind": kind, "bytes": size, "sha256": "d" * 64})])
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)

    def serve(self, art, sub):
        return self.reader.handle("GET", f"/v1/t/bromigos/renders/{art}", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=('openid', 'lab:read'))}"},
                                  "192.0.2.4", b"")

    def test_a_card_with_a_palette_and_a_diff_serves_them_to_its_readers(self):
        receipt = self.open_request("media1", anchor=ANCHOR, category="design", options=OPTIONS, look=[RENDER, PALETTE, DIFF])
        ref = receipt["short_id"] if "short_id" in receipt else receipt["request"]["short_id"]
        self.recorded(9, DIFF["key"], "changes.diff", "file")
        self.recorded(10, RENDER["key"], "render-after.png", "render")
        status, req = self.get_as(f"/v1/t/bromigos/requests/{ref}")
        self.assertEqual(status, 200, req)
        picture, palette, diff = req["look"]
        self.assertEqual(req["card"]["look"], req["look"], "the card carries them above its choices")
        self.assertTrue(picture["ready"] and picture["url"] == f"/v1/t/bromigos/renders/{picture['artifact_id']}", picture)
        self.assertEqual((palette["kind"], palette["caption"], palette["option"], palette["ready"]), ("palette", "The Wick theme", "ship", True))
        self.assertEqual(palette["swatches"], [{"hex": "#0b0f14", "name": "Night"}, {"hex": "#39ff14", "name": "Phosphor"}, {"hex": "#e6edf3", "name": None}])
        self.assertNotIn("url", palette, "a palette is the card's own data: nothing to fetch")
        self.assertEqual((diff["kind"], diff["name"], diff["ready"]), ("diff", "changes.diff", True), diff)
        self.assertEqual(diff["files"], [{"path": "themes/wick/colors.toml", "lines": "12-40"}, {"path": "themes/wick/README.md", "lines": None}])
        self.assertEqual(diff["url"], f"/v1/t/bromigos/renders/{diff['artifact_id']}")
        # The diff is served by the store, as text, to a member; a viewer reads nothing.
        FakeS3.seen.clear()
        served = self.serve(diff["artifact_id"], MEMBER)
        self.assertIsInstance(served, S.Download, served)
        try:
            self.assertEqual((served.status, served.headers["Content-Type"], b"".join(served.chunks)), (200, "text/plain; charset=utf-8", DIFF_BYTES))
        finally:
            served.close()
        self.assertEqual([p for p, _auth, _range in FakeS3.seen], ["/agent-media/bromigos/578-1/changes.diff"])
        self.assertEqual(self.serve(diff["artifact_id"], VIEWER)[0], 404, "a viewer reads no card's diff")

    def listen(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def work_run(self, anchor):
        """A work run's session grant on the real account broker, which hands its asks to the real session store over
        HTTP (as sessions/tests/test_ghost_page_tools.py wires them): nothing stands in between the tool and the card."""
        store_url = self.listen(S.Server(("127.0.0.1", 0), self.writer, 5, 5, 8, 8))
        desk = broker.SessionDesk(broker.SessionsConfig("", str(Path(self.dir.name) / "writer_broker_ghosts"), 3600, {"bromigos": ("author",)}),
                                  store_url + "/v1/append")
        status, answer = self.post([fleet_event(anchor=anchor, key=f"5780/open-{anchor.rsplit('#', 1)[1]}")])
        self.assertEqual(status, 200, answer)
        now = time.time()
        grant = desk.grants.issue("bromigos", "5780", "1", anchor, now + 3600, now)
        return {"grant": grant, "url": self.listen(broker.Server(("127.0.0.1", 0), broker.SessionPort(desk, log=lambda **fields: None)))}

    def ask(self, grant, out, **arguments):
        """The ghosts tool's ask, as the run's model calls it, with the run's output folder ($AGENT_OUT)."""
        question = {"key": "theme", "category": "design", "question": "Ship the Wick theme?", "expires_in": 3600,
                    "options": [{"id": "ship", "label": "Ship it", "kind": "choose"}, {"id": "change", "label": "Change it", "kind": "decline"}],
                    **arguments}
        with mock.patch.dict(os.environ, {"AGENT_OUT": out}):
            failed, text = ghosts_mcp.tool_call(grant, "ask", question, sleep=lambda _: None)
        self.assertFalse(failed, text)
        return json.loads(text)

    @staticmethod
    def manifest(out, text=None):
        """The media kit's $AGENT_OUT/media.json (shell/shellmedia/manifest.py) for a run that stored a before and an after."""
        with open(os.path.join(out, "media.json"), "w", encoding="utf-8") as handle:
            handle.write(text if text is not None else json.dumps({"schema": 1, "store": "broker", "bucket": "agent-media", "items": [
                {"name": name, "kind": "image", "key": f"bromigos/5780-1/{name}", "bytes": len(PNG_BYTES), "sha256": "d" * 64,
                 "content_type": "image/png", "state": state, "caption": caption}
                for name, state, caption in (("render-1.png", "before", "The bar, before"), ("render-2.png", "after", "The bar, after"))]}))

    def test_a_work_runs_design_question_carries_its_renders_and_the_store_serves_them_to_its_readers(self):
        # The run stored a before and an after with the media kit, then asked a design question naming nothing to look
        # at with its ghosts tool: through the real broker, the store keeps the two renders on the card, and serves each
        # picture to a member and nothing to a viewer.
        grant = self.work_run("github:42#5782")
        with tempfile.TemporaryDirectory() as out:
            self.manifest(out)
            asked = self.ask(grant, out, key="theme-renders")
        self.assertNotIn("renders_not_attached", asked)
        self.recorded(11, "bromigos/5780-1/render-1.png", "render-1.png", "render", len(PNG_BYTES))
        self.recorded(12, "bromigos/5780-1/render-2.png", "render-2.png", "render", len(PNG_BYTES))
        status, req = self.get_as(f"/v1/t/bromigos/requests/{asked['asked']}", sub=MEMBER)
        self.assertEqual(status, 200, req)
        self.assertEqual(req["question"], "Ship the Wick theme?")
        self.assertEqual([(i["kind"], i["name"], i["caption"], i["ready"]) for i in req["card"]["look"]],
                         [("picture", "render-1.png", "The bar, before", True), ("picture", "render-2.png", "The bar, after", True)])
        for item in req["card"]["look"]:
            self.assertEqual(item["url"], f"/v1/t/bromigos/renders/{item['artifact_id']}")
            served = self.serve(item["artifact_id"], MEMBER)
            self.assertIsInstance(served, S.Download, served)
            try:
                self.assertEqual((served.status, served.headers["Content-Type"], b"".join(served.chunks)), (200, "image/png", PNG_BYTES))
            finally:
                served.close()
            self.assertEqual(self.status(self.serve(item["artifact_id"], VIEWER)), 404, "a viewer reads no card's render")

    def test_a_question_with_its_own_palette_and_diff_reaches_the_card_as_written(self):
        # A theme's swatches and a diff named by hand go through the real broker to the card as written, never swapped
        # for the run's renders; a colour by name is refused by the store, and the tool says nothing was asked.
        grant = self.work_run("github:42#5783")
        hand = [{"kind": "palette", "caption": "Wick", "option": "ship", "swatches": [{"hex": "#39FF14", "name": "Phosphor"}, {"hex": "#0b0f14"}]},
                {"kind": "diff", "key": "bromigos/578-1/changes.diff", "caption": "The colours", "files": [{"path": "themes/wick/colors.toml", "lines": "12-40"}]}]
        with tempfile.TemporaryDirectory() as out:
            self.manifest(out)
            asked = self.ask(grant, out, key="theme-hand", look=hand)
            with mock.patch.dict(os.environ, {"AGENT_OUT": out}):
                failed, text = ghosts_mcp.tool_call(grant, "ask", {"key": "theme-bad", "category": "design", "question": "Ship it?", "expires_in": 3600,
                                                                   "options": [{"id": "ship", "label": "Ship it", "kind": "choose"},
                                                                               {"id": "change", "label": "Change it", "kind": "decline"}],
                                                                   "look": [{**hand[0], "swatches": [{"hex": "green"}]}]}, sleep=lambda _: None)
        self.assertTrue(failed, text)
        self.assertIn("request_look_palette_not_valid", text, "the store's own refusal, passed on by the broker")
        status, req = self.get_as(f"/v1/t/bromigos/requests/{asked['asked']}", sub=MEMBER)
        self.assertEqual(status, 200, req)
        palette, diff = req["card"]["look"]
        self.assertEqual((palette["kind"], palette["swatches"]), ("palette", [{"hex": "#39ff14", "name": "Phosphor"}, {"hex": "#0b0f14", "name": None}]))
        self.assertEqual((diff["kind"], diff["name"], diff["files"]), ("diff", "changes.diff", [{"path": "themes/wick/colors.toml", "lines": "12-40"}]))

    def test_a_manifest_that_cannot_be_read_is_said_and_the_question_still_asked(self):
        # A media.json that is there but is not JSON: the question still reaches the card, with nothing to look at, and the
        # tool's answer says why its renders are not on it (never silently lost).
        grant = self.work_run("github:42#5784")
        with tempfile.TemporaryDirectory() as out:
            self.manifest(out, "{not json")
            asked = self.ask(grant, out, key="theme-unread")
        self.assertIn("media.json could not be read", asked.get("renders_not_attached", ""), asked)
        status, req = self.get_as(f"/v1/t/bromigos/requests/{asked['asked']}", sub=MEMBER)
        self.assertEqual((status, req["card"]["look"]), (200, []))

    def test_a_diff_is_served_only_through_a_card_its_reader_may_read(self):
        # A stored diff no card names is never served, not even to an owner: the renders route serves a diff only
        # through a card. One on a card for owners only is served to an owner and not to a member.
        self.recorded(13, "bromigos/578-1/unrelated.diff", "unrelated.diff", "file")
        art = self.artifact_id("bromigos/578-1/unrelated.diff")
        for sub in (MEMBER, OWNER):
            with self.subTest(sub=sub):
                self.assertEqual(self.status(self.serve(art, sub)), 404, "a diff no card names")
        anchor = "github:42#5781"
        owners_diff = {**DIFF, "key": "bromigos/578-1/owners.patch"}
        self.open_request("media6", anchor=anchor, category="design", options=OPTIONS, look=[owners_diff])
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, ids.tenant_id("bromigos"))
            conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = %s",
                         (ids.tenant_id("bromigos"), ids.session_id(ids.tenant_id("bromigos"), anchor)))
        self.recorded(14, owners_diff["key"], "owners.patch", "file")
        art = self.artifact_id(owners_diff["key"])
        self.assertEqual(self.status(self.serve(art, MEMBER)), 404, "a member reads no owners' card, so not its diff")
        served = self.serve(art, OWNER)
        self.assertIsInstance(served, S.Download, served)
        try:
            self.assertEqual((served.status, b"".join(served.chunks)), (200, DIFF_BYTES))
        finally:
            served.close()

    @staticmethod
    def status(answer):
        """The answer's status: a served file (a Download) or a refusal (status, body)."""
        if isinstance(answer, S.Download):
            answer.close()
            return answer.status
        return answer[0]

    def artifact_id(self, key):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, ids.tenant_id("bromigos"))
            (art,) = conn.execute("SELECT id FROM artifact WHERE tenant_id = %s AND key = %s", (ids.tenant_id("bromigos"), key)).fetchone()
        return art

    def test_a_diff_not_yet_recorded_says_so_and_a_card_without_media_is_empty(self):
        receipt = self.open_request("media2", anchor=ANCHOR, category="design", options=OPTIONS,
                                    look=[{**DIFF, "key": "bromigos/578-1/later.diff"}])
        ref = receipt["short_id"] if "short_id" in receipt else receipt["request"]["short_id"]
        (item,) = self.get_as(f"/v1/t/bromigos/requests/{ref}")[1]["look"]
        self.assertEqual((item["ready"], item["artifact_id"], item["url"]), (False, None, None), "no address until the store recorded the file")
        plain = self.open_request("media3", anchor=ANCHOR, category="design", options=OPTIONS)
        ref = plain["short_id"] if "short_id" in plain else plain["request"]["short_id"]
        status, req = self.get_as(f"/v1/t/bromigos/requests/{ref}")
        self.assertEqual((status, req["look"], req["card"]["look"]), (200, [], []))

    def test_another_companys_diff_is_refused(self):
        status, answer = self.ghost_post([R.ask(key="media4", anchor=ANCHOR, category="design", options=OPTIONS,
                                                look=[{**DIFF, "key": "example-co/1-1/theirs.diff"}])], anchor=ANCHOR)
        self.assertEqual(answer["receipts"][0]["status"], "refused", answer)


if __name__ == "__main__":
    unittest.main()
