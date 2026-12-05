"""A company's own emoji and packs (docs/sessions.md, "Custom emoji";
sessions/emoji.py): an image read from its own bytes (PNG, GIF or WebP,
animated allowed, square, at most 256 KiB), added by owners and members,
removed by its adder or an owner and still named afterwards, a count per
company, packs with their licence and attribution in MSC2545's shape, served
only through the store, and used as a reaction and in words. The database
tests need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import base64
import json
import os
import struct
import sys
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import emoji as E  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send", "ghosts:answer")
READ = ("openid", "lab:read")


def png(side=64, height=None, animated=False) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    height = height or side
    raw = b"".join(b"\x00" + b"\x00\x00\x00\xff" * side for _ in range(height))
    body = chunk(b"IHDR", struct.pack(">IIBBBBB", side, height, 8, 6, 0, 0, 0))
    if animated:
        body += chunk(b"acTL", struct.pack(">II", 2, 0))
    return b"\x89PNG\r\n\x1a\n" + body + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def gif(side=32, frames=2) -> bytes:
    out = b"GIF89a" + struct.pack("<HH", side, side) + b"\x80\x00\x00" + b"\x00\x00\x00\xff\xff\xff"
    for _ in range(frames):
        out += b"\x21\xf9\x04\x04\x05\x00\x00\x00"                     # graphic control
        out += b"\x2c" + struct.pack("<HHHH", 0, 0, side, side) + b"\x00"  # image descriptor
        out += b"\x02\x02\x44\x01\x00"                                   # LZW size 2, one sub-block, end
    return out + b"\x3b"


def webp(side=48, animated=False) -> bytes:
    if animated:
        chunk = b"VP8X" + struct.pack("<I", 10) + bytes([0x02, 0, 0, 0]) + (side - 1).to_bytes(3, "little") + (side - 1).to_bytes(3, "little")
    else:
        bits = (side - 1) | ((side - 1) << 14)
        chunk = b"VP8L" + struct.pack("<I", 5) + b"\x2f" + struct.pack("<I", bits)
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class Images(unittest.TestCase):
    def test_what_an_image_is_read_from_its_bytes(self):
        self.assertEqual(E.inspect(png()), {"mime": "image/png", "width": 64, "height": 64, "animated": False})
        self.assertTrue(E.inspect(png(animated=True))["animated"], "an animated PNG")
        self.assertEqual(E.inspect(gif()), {"mime": "image/gif", "width": 32, "height": 32, "animated": True})
        self.assertFalse(E.inspect(gif(frames=1))["animated"])
        self.assertEqual(E.inspect(webp()), {"mime": "image/webp", "width": 48, "height": 48, "animated": False})
        self.assertTrue(E.inspect(webp(animated=True))["animated"])

    def test_refused(self):
        for data, code in ((png(64, 32), "not_square"), (png(600), "bad_size"), (b"\xff\xd8\xff\xe0 a jpeg", "unsupported"),
                           (b"<svg/>", "unsupported"), (png() + b"\x00" * E.MAX_BYTES, "too_large")):
            with self.subTest(code=code), self.assertRaises(E.Refused) as caught:
                E.inspect(data)
            self.assertEqual(caught.exception.code, code)
        for name in ("Party", "has space", "", "a" * 33, "dot.ted", ":wave:"):
            with self.assertRaises(E.Refused):
                E.check_name(name)
        self.assertEqual(E.check_name("party_parrot-2"), "party_parrot-2")

    def test_a_person_reacts_with_the_companys_own_and_an_agent_never(self):
        message = "dir_" + "a" * 26
        self.assertEqual(S.check_reaction({"item": {"kind": "message", "id": message}, "emoji": "mark:wave"}, agent=False)["emoji"], "mark:wave")
        self.assertIsNone(S.check_reaction({"item": {"kind": "message", "id": message}, "emoji": "mark:wave"}, agent=True))
        self.assertIsNone(S.check_reaction({"item": {"kind": "message", "id": message}, "emoji": "mark:Bad Name"}, agent=False))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class EmojiTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]

    def send(self, method, path, body=None, sub=OWNER, scp=SEND):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer

    def add(self, name, data, sub=OWNER):
        return self.send("POST", "/v1/t/bromigos/emoji", {"schema": 1, "name": name, "image": b64(data)}, sub=sub)

    def test_added_drawn_removed_and_still_named(self):
        status, added = self.add("shipit", gif(), sub=MEMBER)[:2]
        self.assertEqual((status, added["status"], added["animated"], added["side"]), (200, "added", True, 32), added)
        self.assertEqual(self.add("shipit", png())[0], 409, "a name is the company's once")
        self.assertEqual(self.add("viewer-one", png(), sub=VIEWER)[0], 403)
        # The picker: the company's own pack first, names in words, never an address but the store's own route.
        status, picker = self.send("GET", "/v1/t/bromigos/emoji", sub=VIEWER, scp=READ)[:2]
        own = picker["packs"][0]
        self.assertEqual(own["name"], "company")
        entry = [e for e in own["emoji"] if e["name"] == "shipit"][0]
        self.assertEqual(entry["image"], "/v1/t/bromigos/emoji/shipit/image")
        self.assertNotIn("http", json.dumps(picker))
        # The image, served by the store with its type.
        answer = self.send("GET", "/v1/t/bromigos/emoji/shipit/image", sub=VIEWER, scp=READ)
        self.assertEqual((answer[0], answer[1], answer[2]["Content-Type"]), (200, gif(), "image/gif"))
        # Removed: only its adder or an owner; then no image, but its name stays known.
        self.assertEqual(self.send("POST", "/v1/t/bromigos/emoji/shipit/remove", {"schema": 1}, sub=VIEWER)[0], 403)
        self.add("mine", png(), sub=OWNER)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/emoji/mine/remove", {"schema": 1}, sub=MEMBER)[0], 403, "not the member's to remove")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/emoji/shipit/remove", {"schema": 1}, sub=OWNER)[1]["status"], "removed")
        self.assertEqual(self.send("GET", "/v1/t/bromigos/emoji/shipit/image", sub=VIEWER, scp=READ)[0], 404)
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            self.assertEqual(E.used(conn, self.bromigos, ["We :shipit: today, :mine: too, :nothing:"], []),
                             {"shipit": {"removed": True}, "mine": {"image": "/v1/t/bromigos/emoji/mine/image", "animated": False}})
        # The name can be taken again once removed.
        self.assertEqual(self.add("shipit", webp())[0], 200)
        events = self.store.events(self.bromigos, ids.session_id(self.bromigos.id, E.ANCHOR), 0, 500)["events"]
        changed = [e for e in events if e["type"] != "session.opened"]
        self.assertTrue(changed and all(e["type"] == "emoji.changed" for e in changed))
        self.assertEqual([e["payload"]["action"] for e in changed][-1], "added")
        self.assertNotIn("image", json.dumps([e["payload"] for e in changed]), "never an image in an event")

    def test_a_count_per_company(self):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            live = E._live_count(conn, self.bromigos.id)
        import dataclasses

        tenant = dataclasses.replace(self.bromigos, emoji_max=live + 1)
        self.assertEqual(E.add(self.store, tenant, {"kind": "person", "id": OWNER}, "count-one", png(), S.datetime.now(S.timezone.utc), tenant.emoji_max)["status"],
                         "added")
        with self.assertRaises(E.Refused) as caught:
            E.add(self.store, tenant, {"kind": "person", "id": OWNER}, "count-two", png(), S.datetime.now(S.timezone.utc), tenant.emoji_max)
        self.assertEqual(caught.exception.code, "too_many")

    def test_a_pack_with_its_licence_in_matrix_shape(self):
        pack = {"name": "gophers", "display_name": "Go gophers", "licence": "CC0 1.0", "attribution": "Gophers by Egon Elbre", "source": "bundled"}
        body = {"schema": 1, "pack": pack, "images": {"gopher-wave": {"image": b64(png(32))}, "gopher-dance": {"image": b64(gif(32))}}}
        status, installed = self.send("POST", "/v1/t/bromigos/emoji-packs", body, sub=MEMBER)[:2]
        self.assertEqual((status, sorted(installed["added"])), (200, ["gopher-dance", "gopher-wave"]), installed)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/emoji-packs", {**body, "pack": {**pack, "licence": None}})[0], 400, "a pack names its licence")
        again = self.send("POST", "/v1/t/bromigos/emoji-packs", body)[1]
        self.assertEqual((again["added"], sorted(again["skipped"])), ([], ["gopher-dance", "gopher-wave"]))
        picker = self.send("GET", "/v1/t/bromigos/emoji", scp=READ)[1]
        shown = [p for p in picker["packs"] if p["name"] == "gophers"][0]
        self.assertEqual((shown["licence"], shown["attribution"]), ("CC0 1.0", "Gophers by Egon Elbre"))
        exported = self.send("GET", "/v1/t/bromigos/emoji-packs/gophers/export", scp=READ)[1]
        self.assertEqual(exported["pack"]["attribution"], "Gophers by Egon Elbre")
        self.assertEqual(exported["images"]["gopher-dance"]["info"], {"mimetype": "image/gif", "w": 32, "h": 32})
        self.assertEqual(exported["images"]["gopher-dance"]["usage"], ["emoticon"])


if __name__ == "__main__":
    unittest.main()
