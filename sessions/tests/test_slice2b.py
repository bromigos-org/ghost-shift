"""Slice 2b of the session store: owners' devices as writers (registrations
with a generation per pane, the `device` profile, PATs through the account
system), messages between a company's sessions (caps, threads, hops, holds,
stale panes), proof editions (artifacts, audiences that may name a
non-member, preview, seal, revoke, items streamed from object storage, the
off-lab copy and its publisher), and the writer lease's data model.
docs/sessions.md; the acceptance checks 11 to 18 of the slice's design.

Like the others: the first part needs only the store's dependencies, the
second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import dataclasses
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import objstore  # noqa: E402
import publisher  # noqa: E402
import sessions as S  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_requests import ANSWER, RequestCase, ask, tenant_of  # noqa: E402
from test_sessions import COFOUNDER, KEYS, MEMBER, OUTSIDER, OWNER, STRANGER, VIEWER, config, fleet_event  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send")
SHARE = ("openid", "lab:read", "ghosts:share")
EVERYTHING = ("openid", "lab:read", "ghosts:answer", "ghosts:send", "ghosts:share")
MACHINE = "forge"
TENANT = ids.tenant_id("bromigos")


def uuid_of(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-{n:012x}"


def device_event(type_, n, key_word, payload=None, share_titles=None, title=None, engine="claude", machine=MACHINE):
    """An interactive session's event, as a device's hook sends it."""
    anchor = f"{engine}:{machine}/{uuid_of(n)}"
    session = {"anchor": anchor, "kind": "interactive"}
    if share_titles is not None:
        session["share_titles"] = share_titles
    if title is not None:
        session["title"] = title
    return {"type": type_, "session": session, "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)),
            "actor": {"kind": "person", "id": "me"}, "source": {"adapter": "interactive", "key": f"{engine}/{machine}/{uuid_of(n)}/{key_word}"},
            "class": "index", "payload": payload or {}}


def register_event(n, pane, key_word="registered", engine="claude"):
    return device_event("session.registered", n, key_word, {"engine": engine, "engine_session": uuid_of(n),
                                                           "endpoint": {"adapter": "herdr", "machine_id": MACHINE, "pane_id": pane}}, engine=engine)


# ------------------------------------------------------------------ no database

class ShapesTest(unittest.TestCase):
    def test_a_design_judges_pass_is_a_point_of_its_own(self):
        """A pass reads as a pass on the board, never as a fixed finding: status
        `passed`, no severity (agents agentlib/verdict.py `points`)."""
        payload = {"repo": "app", "issue": 7, "verdict": "approve", "points": [
            {"status": "passed", "severity": None, "plain": "Design judge: passed, 7 of 7 criteria met.", "where": None, "detail": "x"}]}
        self.assertEqual(S._payload("review.verdict", payload)["points"][0]["status"], "passed")

    def test_a_render_carries_its_state_and_caption(self):
        """The board's "What it looks like" (a visual ticket's renders,
        `media render`): kind `render`, `state` before, after or other, and a
        one-line `caption`."""
        payload = {"repo": "app", "issue": 7, "bucket": "agent-media", "key": "acme/77-1/render-1-after.png", "name": "render-1-after.png", "kind": "render",
                   "bytes": 4000, "sha256": "a" * 64, "state": "after", "caption": "The room with cards"}
        self.assertEqual(S._payload("artifact.recorded", payload)["state"], "after")
        with self.assertRaises(S.Invalid):
            S._payload("artifact.recorded", {**payload, "state": "sideways"})

    def test_ids_and_anchors(self):
        self.assertTrue(ids.valid_anchor(f"codex:{MACHINE}/{uuid_of(1)}"))
        for kind in ("msg", "edn", "art"):
            self.assertTrue(ids.ID_RE.fullmatch(ids.anchored(kind, TENANT, "x")))
        self.assertEqual(ids.message_id(TENANT, "person:a", "k"), ids.message_id(TENANT, "person:a", "k"))
        self.assertNotEqual(ids.message_id(TENANT, "person:a", "k"), ids.message_id(TENANT, "person:b", "k"))

    def test_a_ghost_session_is_a_device_anchor(self):
        """ghost, the coding harness, writes its own sessions as a device
        (GS-650): `ghost:<machine>/<uuid>`, the engine and endpoint `ghost`."""
        anchor = f"ghost:{MACHINE}/{uuid_of(5)}"
        self.assertTrue(ids.valid_anchor(anchor))
        self.assertFalse(ids.valid_anchor(f"ghost:{MACHINE}/ses_0123"), "the uuid, never ghost's own session id")
        device = S.Writer(name="device", profile="device", token_file="", tenants=("bromigos",))
        tenant = S.Tenant(slug="bromigos", id=TENANT, members=(), retention={})
        event = S.check_event(register_event(5, "ses_abc", engine="ghost"), tenant, device)
        self.assertEqual((event.anchor, event.payload["engine"], event.payload["endpoint"]["adapter"]), (anchor, "ghost", "herdr"))
        ghost = register_event(5, "ses_abc", engine="ghost")
        ghost["payload"]["endpoint"]["adapter"] = "ghost"
        self.assertEqual(S.check_event(ghost, tenant, device).payload["endpoint"]["adapter"], "ghost")
        wrong = device_event("state.changed", 5, "s1", {"lane": "working"}, engine="ghost")
        wrong["source"]["key"] = f"claude/{MACHINE}/{uuid_of(5)}/s1"
        with self.assertRaises(S.Invalid):
            S.check_event(wrong, tenant, device)

    def test_messages_and_editions_are_checked(self):
        hexkey = re.compile(r"[0-9a-f]{32}")
        good = {"key": "a" * 32, "kind": "note", "text": "the build is green\x07"}
        self.assertEqual(S.check_message(good, hexkey)["text"], "the build is green", "cleaned")
        self.assertEqual(S.check_message(good, hexkey)["expires_in"], 3600)
        for bad in ({**good, "kind": "order"}, {**good, "text": ""}, {**good, "expires_in": 86401}, {**good, "key": "x"}, {**good, "reply_to": "msg_x"},
                    {**good, "refs": [{"kind": "url", "ref": "x"}]}, {**good, "keys": "send-keys"}):
            self.assertIsNone(S.check_message(bad, hexkey), bad)
        self.assertIn("[REDACTED", S.check_message({**good, "text": "token=ghp_" + "a" * 36}, hexkey)["text"])
        now = datetime.now(timezone.utc)
        art = "art_" + "0" * 26
        edition = {"key": "b" * 32, "items": [{"artifact_id": art, "clip": {"from_ms": 1000, "to_ms": 5000}}], "audience": {"roles": ["owner"]}}
        self.assertEqual(S.check_edition(edition, now)["audience"], {"subs": [], "roles": ["owner"]})
        for bad in ({**edition, "audience": {}}, {**edition, "items": []}, {**edition, "items": [{"artifact_id": art, "clip": {"from_ms": 5, "to_ms": 1}}]},
                    {**edition, "audience": {"roles": ["viewer"]}}, {**edition, "expires_at": S.iso(now + timedelta(days=91))},
                    {**edition, "items": [{"artifact_id": art, "hunk": {"file": "a.py", "from": 9, "to": 3}}]}):
            self.assertIsNone(S.check_edition(bad, now), bad)

    def test_scopes_by_route(self):
        cfg = config("/tmp")
        self.assertEqual(S._scope_of(cfg, "POST", ["t", "x", "own", "append"]), "ghosts:send")
        self.assertEqual(S._scope_of(cfg, "POST", ["t", "x", "sessions", "ses_x", "messages"]), "ghosts:send")
        self.assertEqual(S._scope_of(cfg, "GET", ["t", "x", "sessions", "ses_x", "messages"]), "lab:read")
        self.assertEqual(S._scope_of(cfg, "GET", ["t", "x", "sessions", "ses_x", "mailbox"]), "ghosts:send")
        self.assertEqual(S._scope_of(cfg, "POST", ["t", "x", "messages", "msg_x", "release"]), "ghosts:answer", "a hold is the owner's decision")
        self.assertEqual(S._scope_of(cfg, "POST", ["t", "x", "editions", "edn_x", "publish"]), "ghosts:share")
        self.assertEqual(S._scope_of(cfg, "GET", ["t", "x", "editions", "edn_x", "items", "1"]), "lab:read")

    def test_a_pat_never_answers_or_shares(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        key = os.path.join(directory.name, "introspect_key")
        with open(key, "w") as handle:
            handle.write("k" * 64)
        cfg = dataclasses.replace(config(directory.name), introspect_key_file=key)
        calls = []

        def fetch(url, service_key, token):
            calls.append((url, service_key, token))
            if token.endswith("dead"):
                return {"active": False}
            if token.endswith("down"):
                raise OSError("unreachable")
            return {"active": True, "sub": OWNER, "scopes": ["lab:read", "ghosts:send", "ghosts:answer", "ghosts:share"], "exp": 9999999999,
                    "token_type": "personal_access_token"}

        checker = S.Introspector(cfg, fetch=fetch)
        claims = checker.check("bmg_pat_" + "a" * 40)
        self.assertEqual((claims["sub"], claims["scp"]), (OWNER, ["lab:read", "ghosts:send"]))
        checker.check("bmg_pat_" + "a" * 40)
        self.assertEqual(len(calls), 1, "kept a minute")
        self.assertEqual(calls[0][:2], ("https://account.bromigos.org/api/tokens/introspect", "k" * 64))
        with self.assertRaises(S.Refused):
            checker.check("bmg_pat_" + "a" * 36 + "dead")
        with self.assertRaises(S.Unavailable):
            checker.check("bmg_pat_" + "a" * 36 + "down")
        with self.assertRaises(S.Refused):
            S.Introspector(dataclasses.replace(cfg, introspect_key_file=""), fetch=fetch).check("bmg_pat_" + "b" * 40)

    def test_config(self):
        base = {"tenants": {"a": {"members": []}}, "writers": {}}
        cfg = S.parse_config(json.dumps({**base, "media": {"endpoint": "http://rustfs:9000", "bucket": "agent-media", "region": "us-east-1",
                                                           "access_key_file": "/m/a", "secret_key_file": "/m/s"},
                                         "publish": {"public_base": "https://proof.example.org"}, "introspect": {"key_file": "/i/k"}}))
        self.assertEqual((cfg.media.bucket, cfg.publish_base, cfg.introspect_key_file), ("agent-media", "https://proof.example.org", "/i/k"))
        for bad in ({"media": {"endpoint": "ftp://x"}}, {"publish": {"public_base": "http://x"}}, {"introspect": {}},
                    {"writers": {"d": {"profile": "device", "token_file": "/d", "tenants": ["a"]}}}):
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps({**base, **bad}))


class NoSendKeysTest(unittest.TestCase):
    """Check 11: delivery happens between turns, never as keystrokes. No
    code that delivers a note types into a terminal."""

    def test_no_send_keys_path(self):
        root = os.path.dirname(os.path.dirname(HERE))
        files = [os.path.join(root, "sessions", name) for name in ("sessions.py", "publisher.py", "objstore.py", "cfkeys.py")]
        files += [os.path.join(root, p) for p in ("broker/broker.py", "scripts/ghosts_mcp.py", "scripts/ghosts_notes_hook.py", "scripts/work.py")
                  if os.path.isfile(os.path.join(root, p))]
        pattern = re.compile(r"send[-_ ]?keys|tmux|paste-buffer|herdr\s+(?:send|type|input)|xdotool|wtype|ydotool|TIOCSTI", re.IGNORECASE)
        for path in files:
            with open(path, encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    if pattern.search(line) and "noqa: send-keys-word" not in line:
                        self.fail(f"{os.path.relpath(path, root)}:{number}: {line.strip()[:120]}")


class PublisherTest(unittest.TestCase):
    """Check 15 (the copy's side): the publisher copies only items that
    match their seal, writes a page that reaches nothing but its own files,
    and removes every object of a path."""

    class Fake:
        def __init__(self, objects=None):
            self.objects = dict(objects or {})

        def get(self, key, byte_range=None):
            data = self.objects.get(key)

            class Response:
                status = 200 if data is not None else 404

                def read(self, _n=None):
                    return data or b""
            return type("C", (), {"close": lambda self: None})(), Response()

        def put(self, key, data, content_type, extra=None):
            self.objects[key] = data

        def delete(self, key):
            self.objects.pop(key, None)

        def list(self, prefix, limit=1000):
            return [k for k in self.objects if k.startswith(prefix)]

    def job(self, data=b"video bytes"):
        import hashlib

        return {"tenant": "bromigos", "edition_id": "edn_" + "0" * 26, "path": "a" * 32, "expires_at": "2026-12-20T00:00:00Z", "number": 2,
                "short_session": "GS-214", "note": "<script>alert(1)</script> the fix", "sealed_sha256": "f" * 64,
                "items": [{"n": 1, "bucket": "agent-media", "key": "bromigos/9-1/demo.mp4", "name": "demo.mp4", "kind": "video", "bytes": len(data),
                           "sha256": hashlib.sha256(data).hexdigest(), "clip": {"from_ms": 2000, "to_ms": 9000}, "hunk": None}]}

    def test_publish_page_and_remove(self):
        media, public = self.Fake({"bromigos/9-1/demo.mp4": b"video bytes"}), self.Fake()
        calls = []

        def call(method, path, body=None):
            calls.append((method, path, body))
            if path == "/v1/publish/queue":
                return 200, {"publish": [self.job()], "remove": []}
            return 200, {}

        self.assertEqual({k: v for k, v in publisher.run_once(call, media, public).items() if k in ("published", "removed", "failed")},
                         {"published": 1, "removed": 0, "failed": 0})
        self.assertEqual(sorted(public.objects), ["a" * 32 + "/1-demo.mp4", "a" * 32 + "/index.html", "a" * 32 + "/manifest.json"])
        page = public.objects["a" * 32 + "/index.html"].decode()
        self.assertNotIn("<script>", page)
        self.assertNotRegex(page, r"(?i)(src|href)=\"(https?:)?//", "the page loads nothing from anywhere else")
        self.assertNotRegex(page, r"(?i)<form|<script|fetch\(|lab-infra|\.local|session-store")
        self.assertIn("default-src 'none'", page)
        self.assertIn('src="1-demo.mp4#t=2,9"', page)
        self.assertEqual(calls[-1], ("POST", "/v1/publish/done", {"tenant": "bromigos", "edition_id": "edn_" + "0" * 26, "path": "a" * 32}))
        # An item that does not match its seal: nothing is reported done.
        tampered = self.Fake({"bromigos/9-1/demo.mp4": b"other bytes"})
        calls.clear()
        self.assertEqual(publisher.run_once(call, tampered, self.Fake())["failed"], 1)
        self.assertNotIn("/v1/publish/done", [c[1] for c in calls])

        def remove(method, path, body=None):
            calls.append((method, path, body))
            return (200, {"publish": [], "remove": [{"tenant": "bromigos", "edition_id": "edn_" + "0" * 26, "path": "a" * 32}]}) \
                if path == "/v1/publish/queue" else (200, {})

        public.objects["b" * 32 + "/index.html"] = b"another edition"
        self.assertEqual(publisher.run_once(remove, media, public)["removed"], 1)
        self.assertEqual(list(public.objects), ["b" * 32 + "/index.html"], "that path's objects, and only those")

        # 2026-12-17: a store that is away (restarting, or the lab without power) is no failed run; nothing is touched.
        import urllib.error

        def away(method, path, body=None):
            calls.append((method, path, body))
            raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
        calls.clear()
        before = dict(public.objects)
        done = publisher.run_once(away, media, public)
        self.assertEqual((done["failed"], done.get("store_away"), calls, public.objects), (0, 1, [("GET", "/v1/publish/queue", None)], before))


class SharedPages(unittest.TestCase):
    """A page shared outside (docs/pages.md, "Shared outside"): the
    publisher puts up exactly the copy the owner confirmed, removes revoked
    and lapsed ones, reads when each was last opened from the host's
    analytics (outward), and sweeps away any path with no live record."""

    def test_put_up_removed_opened_and_swept(self):
        import hashlib

        fake = PublisherTest.Fake
        html = "<!doctype html><title>x</title><p>a frozen copy</p>"
        public = fake({"c" * 32 + "/index.html": b"old revoked copy", "d" * 32 + "/index.html": b"left behind", "e" * 32 + "/1-demo.mp4": b"a live edition",
                       "f" * 32 + "/index.html": b"a live shared page"})
        calls = []
        queue = {"publish": [], "remove": [],
                 "pages": [{"tenant": "bromigos", "share_id": "shr_" + "0" * 26, "path": "a" * 32, "html": html, "sha256": hashlib.sha256(html.encode()).hexdigest()},
                           {"tenant": "bromigos", "share_id": "shr_" + "1" * 26, "path": "b" * 32, "html": html, "sha256": "0" * 64}],
                 "page_remove": [{"tenant": "bromigos", "share_id": "shr_" + "2" * 26, "path": "c" * 32, "why": "revoked"}],
                 "watch": [{"tenant": "bromigos", "share_id": "shr_" + "3" * 26, "path": "f" * 32}],
                 "keep_paths": ["a" * 32, "b" * 32, "c" * 32, "e" * 32, "f" * 32]}

        def call(method, path, body=None):
            calls.append((method, path, body))
            return (200, queue) if path == "/v1/publish/queue" else (200, {"changed": 1})

        asked = []

        def graphql(token, body):
            asked.append(body)
            return {"data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": [
                {"count": 3, "dimensions": {"clientRequestPath": "/" + "f" * 32 + "/", "datetimeMinute": "2026-12-01T08:10:00Z"}},
                {"count": 1, "dimensions": {"clientRequestPath": "/" + "f" * 32 + "/index.html", "datetimeMinute": "2026-12-01T09:00:00Z"}}]}]}}}

        done = publisher.run_once(call, None, public, {"token": "t", "zone": "z", "host": "proof.example.org"}, graphql=graphql)
        self.assertEqual((done["pages"], done["pages_removed"], done["failed"], done["swept"]), (1, 1, 1, 1), done)
        self.assertEqual(public.objects["a" * 32 + "/index.html"].decode(), html, "exactly the confirmed copy")
        self.assertNotIn("b" * 32 + "/index.html", public.objects, "a copy that does not match what was confirmed never goes up")
        self.assertNotIn("c" * 32 + "/index.html", public.objects)
        self.assertNotIn("d" * 32 + "/index.html", public.objects, "no live record: swept")
        self.assertIn("e" * 32 + "/1-demo.mp4", public.objects, "a live edition stays")
        self.assertIn(("POST", "/v1/publish/page", {"tenant": "bromigos", "share_id": "shr_" + "0" * 26, "path": "a" * 32, "done": "live"}), calls)
        self.assertIn(("POST", "/v1/publish/opened", {"tenant": "bromigos", "opened": [{"path": "f" * 32, "at": "2026-12-01T09:00:00Z"}]}), calls)
        self.assertIn(("POST", "/v1/publish/opened", {"counting": True}), calls, "the store hears that openings are counted")
        self.assertEqual(asked[0]["variables"]["paths"], ["/"], "first, whether the token may read the counts at all: the host's root alone")
        query = asked[-1]["variables"]
        self.assertEqual((query["host"], sorted(query["paths"])), ("proof.example.org", ["/" + "f" * 32 + "/", "/" + "f" * 32 + "/index.html"]))
        self.assertIn("edgeResponseStatus: 200", asked[0]["query"])

    def test_analytics_down_lapses_nothing(self):
        fake = PublisherTest.Fake
        calls = []

        def call(method, path, body=None):
            calls.append((path, body))
            return (200, {"publish": [], "remove": [], "watch": [{"tenant": "bromigos", "share_id": "shr_" + "3" * 26, "path": "f" * 32}]}) \
                if path == "/v1/publish/queue" else (200, {})

        def broken(token, body):
            raise OSError("down")

        def refused(token, body):
            return {"data": None, "errors": [{"message": "not authorized for that zone"}]}

        for answer in (broken, refused):
            calls.clear()
            done = publisher.run_once(call, None, fake(), {"token": "t", "zone": "z", "host": "h"}, graphql=answer)
            self.assertEqual(done["failed"], 0)
            self.assertEqual([b for p, b in calls if p == "/v1/publish/opened"], [{"counting": False}], "the store hears they are not counted, and nothing else")

    def test_a_store_from_before_the_counting_report_changes_nothing(self):
        def call(method, path, body=None):
            return (200, {"publish": [], "remove": []}) if path == "/v1/publish/queue" else (400, {"error": {"code": "bad_request"}})

        empty = {"data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": []}]}}}
        done = publisher.run_once(call, None, PublisherTest.Fake(), {"token": "t", "zone": "z", "host": "h"}, graphql=lambda t, b: empty)
        self.assertEqual((done["failed"], done["opened"]), (0, 0))


class TemporaryKeysTest(unittest.TestCase):
    """The publisher's write key is a temporary credential bound to the one
    public bucket, minted each run from the lab's own Cloudflare token
    (cfkeys.py mint); the publisher's process never holds the token. What a
    token may do is logged as names and yes or no, never a value."""

    TOKEN, TOKEN_ID, ACCOUNT, ZONE = "cf-token-value-" + "x" * 25, "c" * 32, "d" * 32, "e" * 32
    SECRET, SESSION = "temporary-secret-" + "s" * 30, "temporary-session-" + "t" * 300

    def files(self, folder, **values):
        for name, value in values.items():
            with open(os.path.join(folder, name), "w", encoding="ascii") as handle:
                handle.write(value)
        return {name: os.path.join(folder, name) for name in values}

    def api(self, calls, temporary=True, analytics=False, own=False):
        def answer(method, path, token, body=None):
            calls.append((method, path, body))
            if token != self.TOKEN:
                return 401, {"success": False}
            if path == f"/accounts/{self.ACCOUNT}/tokens/verify":
                return 200, {"success": True, "result": {"id": self.TOKEN_ID, "status": "active"}}
            if path == f"/accounts/{self.ACCOUNT}/r2/temp-access-credentials" and temporary:
                return 200, {"success": True, "result": {"accessKeyId": self.TOKEN_ID, "secretAccessKey": self.SECRET, "sessionToken": self.SESSION}}
            if path == f"/accounts/{self.ACCOUNT}/tokens/{self.TOKEN_ID}" and own:
                return 200, {"success": True, "result": {"id": self.TOKEN_ID, "policies": [{"effect": "allow", "permission_groups": [
                    {"id": "g1", "name": "Workers R2 Storage Write"}, {"id": "g2", "name": "Zone Read"}], "resources": {f"com.cloudflare.api.account.{self.ACCOUNT}": "*"}}]}}
            if path in (f"/zones/{self.ZONE}", f"/accounts/{self.ACCOUNT}/r2/buckets/proof-editions"):
                return 200, {"success": True, "result": {"id": self.ZONE, "name": "proof-editions"}}
            return 403, {"success": False, "errors": [{"code": 9109, "message": "Unauthorized to access requested resource"}]}
        return answer

    def graphql(self, allowed):
        return lambda token, body: ({"data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": []}]}}} if allowed and token == self.TOKEN
                                    else {"data": None, "errors": [{"message": "not authorized"}]})

    def run_quietly(self, fn, *args, **kwargs):
        import contextlib
        import io

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = fn(*args, **kwargs)
        return code, out.getvalue()

    def assert_nothing_secret(self, text):
        for value in (self.TOKEN, self.TOKEN_ID, self.ACCOUNT, self.ZONE, self.SECRET, self.SESSION[:20], self.TOKEN[:12], str(len(self.TOKEN))):
            self.assertNotIn(value, text)

    def test_mint_leaves_a_one_bucket_key_and_says_whether_openings_count(self):
        import cfkeys

        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as keys:
            f = self.files(folder, r2_token=self.TOKEN, account_id=self.ACCOUNT, zone_id=self.ZONE, writer="w" * 40)
            env = {"CF_TOKEN_FILE": f["r2_token"], "CF_ACCOUNT_ID_FILE": f["account_id"], "CF_ZONE_ID_FILE": f["zone_id"], "PUBLIC_BUCKET": "proof-editions",
                   "KEYS_DIR": keys, "PUBLIC_HOST": "proof.example.org", "CF_ANALYTICS_TOKEN_FILES": f["r2_token"], "PUBLISHER_TOKEN_FILE": f["writer"]}
            calls, said = [], []

            def store(url, token_file):
                return lambda method, path, body=None: (said.append((path, body)) or (200, {"watch": []} if path == "/v1/publish/queue" else {}))

            code, out = self.run_quietly(cfkeys.mint, env, api=self.api(calls), graphql=self.graphql(False), store_call=store)
            self.assertEqual(code, 0, out)
            minted = next(b for m, p, b in calls if p.endswith("/r2/temp-access-credentials"))
            self.assertEqual(minted, {"bucket": "proof-editions", "parentAccessKeyId": self.TOKEN_ID, "permission": "object-read-write", "ttlSeconds": 1200})
            self.assertEqual(sorted(os.listdir(keys)), ["access_key", "secret_key", "session_token"])
            bucket = objstore.Bucket("https://x.example.org", "proof-editions", "auto", os.path.join(keys, "access_key"), os.path.join(keys, "secret_key"),
                                     session_token_file=os.path.join(keys, "session_token"))
            self.assertEqual(bucket._keys(), (self.TOKEN_ID, self.SECRET, self.SESSION))
            self.assertNotIn(self.TOKEN, "".join(open(os.path.join(keys, n)).read() for n in os.listdir(keys)), "the token itself never reaches the publisher")
            self.assertEqual(said, [("/v1/publish/opened", {"counting": False})], "no token may read the counts: the store hears so")
            self.assert_nothing_secret(out)
            # A token that may read the counts: openings are reported, through the publisher's own code.
            said.clear()
            code, out = self.run_quietly(cfkeys.mint, env, api=self.api(calls), graphql=self.graphql(True), store_call=store)
            self.assertEqual(code, 0, out)
            self.assertEqual(said, [("/v1/publish/queue", None), ("/v1/publish/opened", {"counting": True})])
            self.assertIn('"via": "r2_token"', out)
            self.assert_nothing_secret(out)

    def test_a_store_that_is_away_never_fails_the_keys(self):
        """2026-12-17: the store went away mid-run, and the optional openings step's traceback failed the Job."""
        import cfkeys
        import urllib.error

        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as keys:
            f = self.files(folder, r2_token=self.TOKEN, account_id=self.ACCOUNT, zone_id=self.ZONE, writer="w" * 40)
            env = {"CF_TOKEN_FILE": f["r2_token"], "CF_ACCOUNT_ID_FILE": f["account_id"], "CF_ZONE_ID_FILE": f["zone_id"], "PUBLIC_BUCKET": "proof-editions",
                   "KEYS_DIR": keys, "PUBLIC_HOST": "proof.example.org", "CF_ANALYTICS_TOKEN_FILES": f["r2_token"], "PUBLISHER_TOKEN_FILE": f["writer"]}
            for allowed in (False, True):
                with self.subTest(counting=allowed):
                    def store(url, token_file):
                        def call(method, path, body=None):
                            raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
                        return call
                    code, out = self.run_quietly(cfkeys.mint, env, api=self.api([]), graphql=self.graphql(allowed), store_call=store)
                    self.assertEqual(code, 0, out)
                    self.assertEqual(sorted(os.listdir(keys)), ["access_key", "secret_key", "session_token"], "the keys are there for the publisher")
                    self.assertIn('"reason": "store_unreachable"', out)
                    self.assert_nothing_secret(out)

    def test_mint_refuses_a_wider_key_unless_the_lab_chose_it(self):
        import cfkeys
        import hashlib

        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as keys:
            f = self.files(folder, r2_token=self.TOKEN, account_id=self.ACCOUNT)
            env = {"CF_TOKEN_FILE": f["r2_token"], "CF_ACCOUNT_ID_FILE": f["account_id"], "PUBLIC_BUCKET": "proof-editions", "KEYS_DIR": keys}
            code, out = self.run_quietly(cfkeys.mint, env, api=self.api([], temporary=False))
            self.assertEqual((code, os.listdir(keys)), (1, []), out)
            self.assert_nothing_secret(out)
            code, out = self.run_quietly(cfkeys.mint, {**env, "KEYS_FALLBACK": "token-pair"}, api=self.api([], temporary=False))
            self.assertEqual(code, 0, out)
            self.assertIn('"bound_to_one_bucket": "no"', out)
            bucket = objstore.Bucket("https://x.example.org", "b", "auto", os.path.join(keys, "access_key"), os.path.join(keys, "secret_key"),
                                     session_token_file=os.path.join(keys, "session_token"))
            self.assertEqual(bucket._keys(), (self.TOKEN_ID, hashlib.sha256(self.TOKEN.encode()).hexdigest(), None), "R2's S3 pair of a token")
            self.assert_nothing_secret(out)
            self.assertEqual(self.run_quietly(cfkeys.mint, {"KEYS_DIR": keys})[0], 2)

    def test_check_says_names_and_yes_or_no_only(self):
        import cfkeys

        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as tokens:
            f = self.files(folder, account_id=self.ACCOUNT, zone_id=self.ZONE)
            self.files(tokens, r2_token=self.TOKEN, dns_token="another-token-value-" + "y" * 20)
            os.mkdir(os.path.join(tokens, "..data"))
            env = {"CF_TOKENS_DIR": tokens, "CF_ACCOUNT_ID_FILE": f["account_id"], "CF_ZONE_ID_FILE": f["zone_id"], "PUBLIC_BUCKET": "proof-editions",
                   "PUBLIC_HOST": "proof.example.org"}
            code, out = self.run_quietly(cfkeys.check, env, api=self.api([], own=True), graphql=self.graphql(False), s3_write=lambda a, b, k: True)
            self.assertEqual(code, 0, out)
            lines = [json.loads(line) for line in out.splitlines()]
            got = {(x.get("token"), x.get("check")): x.get("allowed") for x in lines if "check" in x}
            self.assertEqual(got[("r2_token", "active")], "yes")
            self.assertEqual(got[("dns_token", "active")], "no")
            self.assertEqual(got[("r2_token", "zone_analytics_read")], "no")
            self.assertEqual(got[("r2_token", "r2_temporary_credential_one_bucket")], "yes")
            self.assertEqual(got[("r2_token", "r2_write_with_it")], "yes")
            self.assertEqual(next(x["permissions"] for x in lines if x.get("check") == "read_own_permissions"), ["Workers R2 Storage Write", "Zone Read"])
            summary = {x["summary"]: x for x in lines if "summary" in x}
            self.assertEqual((summary["publisher_writes"]["allowed"], summary["publisher_writes"]["via"]), ("yes", ["r2_token"]))
            self.assertEqual(summary["opened_counts"]["allowed"], "no")
            self.assert_nothing_secret(out)
            self.assertNotIn("y" * 20, out)
            self.assertNotIn("Unauthorized", out, "never Cloudflare's own words, only yes or no")

    def test_a_file_there_but_unreadable_says_unreadable_never_no(self):
        # 2026-12-02: the lab's setup Job said `token_file: no` for a file that was there but root:root
        # 0440 under a pod with no fsGroup. The keys step and the check say which, by the error's class.
        import cfkeys

        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as keys, tempfile.TemporaryDirectory() as tokens:
            f = self.files(folder, r2_token=self.TOKEN, account_id=self.ACCOUNT)
            os.chmod(f["r2_token"], 0)
            self.files(tokens, r2_token=self.TOKEN)
            os.chmod(os.path.join(tokens, "r2_token"), 0)
            try:
                env = {"CF_TOKEN_FILE": f["r2_token"], "CF_ACCOUNT_ID_FILE": f["account_id"], "PUBLIC_BUCKET": "proof-editions", "KEYS_DIR": keys}
                code, out = self.run_quietly(cfkeys.mint, env, api=self.api([]))
                checked, said = self.run_quietly(cfkeys.check, {"CF_TOKENS_DIR": tokens, "CF_ACCOUNT_ID_FILE": f["account_id"]},
                                                 api=self.api([]), graphql=self.graphql(False), s3_write=lambda a, b, k: True)
            finally:
                os.chmod(f["r2_token"], 0o600)
                os.chmod(os.path.join(tokens, "r2_token"), 0o600)
            self.assertEqual(code, 2, out)
            line = next(json.loads(x) for x in out.splitlines() if '"not_configured"' in x)
            if os.geteuid() != 0:    # root reads a mode-0 file
                self.assertEqual((line["token_file"], line["account_file"]), ("unreadable:PermissionError", "yes"))
                unread = next(json.loads(x) for x in said.splitlines() if '"readable_file"' in x)
                self.assertEqual(unread["file"], "unreadable:PermissionError")
            for text in (out, said):
                self.assert_nothing_secret(text)
                self.assertNotIn(folder, text)
                self.assertNotIn(tokens, text)
            missing, _ = self.run_quietly(cfkeys.check, {"CF_TOKENS_DIR": os.path.join(tokens, "absent")})
            self.assertEqual(missing, 2)

    def test_links_lapse_by_use_only_while_the_publisher_says_it_counts(self):
        import time

        store = S.Store.__new__(S.Store)
        store.opened_counting = (False, None)
        self.assertEqual(store.lapse_by(), "days")
        store.note_counting(True)
        self.assertEqual(store.lapse_by(), "use")
        store.opened_counting = (True, time.monotonic() - S.Store.COUNTING_FRESH - 1)
        self.assertEqual(store.lapse_by(), "days", "an old report: days, until the next run says otherwise")

    def test_a_temporary_key_signs_its_session_token(self):
        seen = []

        class Echo(http.server.BaseHTTPRequestHandler):
            def do_PUT(self):  # noqa: N802
                seen.append(dict(self.headers))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                f = self.files(folder, a="AKTEMP", s="secret-of-it", t=self.SESSION, empty="")
                endpoint = f"http://127.0.0.1:{server.server_address[1]}"
                objstore.Bucket(endpoint, "proof-editions", "auto", f["a"], f["s"], session_token_file=f["t"]).put("x/probe.txt", b"ok", "text/plain")
                objstore.Bucket(endpoint, "proof-editions", "auto", f["a"], f["s"], session_token_file=f["empty"]).put("x/probe.txt", b"ok", "text/plain")
        finally:
            server.shutdown()
        headers = [{k.lower(): v for k, v in h.items()} for h in seen]
        self.assertEqual(headers[0]["x-amz-security-token"], self.SESSION)
        self.assertIn("x-amz-security-token", headers[0]["authorization"].split("SignedHeaders=")[1].split(",")[0].split(";"))
        self.assertNotIn("x-amz-security-token", headers[1], "no token: a plain pair")


class FakeS3(http.server.BaseHTTPRequestHandler):
    """The agent-media bucket, for the store's item streaming."""
    objects: dict = {}
    seen: list = []

    def do_GET(self):  # noqa: N802
        type(self).seen.append((self.path, self.headers.get("Authorization", "")[:16], self.headers.get("Range")))
        data = type(self).objects.get(self.path)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        wanted = self.headers.get("Range")
        if wanted:
            start, _, end = wanted[6:].partition("-")
            part = data[int(start):(int(end) + 1 if end else None)]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{int(start) + len(part) - 1}/{len(data)}")
            data = part
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


# ------------------------------------------------------------------ the database

class Slice2bCase(RequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.s3 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeS3)
        threading.Thread(target=cls.s3.serve_forever, daemon=True).start()
        for name in ("media_access", "media_secret"):
            with open(os.path.join(cls.dir.name, name), "w") as handle:
                handle.write(name * 4)
        media = objstore.Bucket(f"http://127.0.0.1:{cls.s3.server_address[1]}", "agent-media", "us-east-1", os.path.join(cls.dir.name, "media_access"),
                                os.path.join(cls.dir.name, "media_secret"), timeout=5)
        cls.config = dataclasses.replace(cls.config, media=media)
        for holder in (cls.store, cls.reader, cls.service, cls.writer):
            holder.config = cls.config
        cls.pats = {}
        cls.reader.introspector = S.Introspector(cls.config, fetch=lambda _url, _key, token: cls.pats.get(token, {"active": False}))

    @classmethod
    def tearDownClass(cls):
        cls.s3.shutdown()
        super().tearDownClass()

    def call(self, method, path, data=None, sub=OWNER, scopes=EVERYTHING, token=None, raw=None, headers=None):
        body = raw if raw is not None else (json.dumps(data).encode() if data is not None else b"")
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {token or KEYS.token(sub=sub, scp=scopes)}", **(headers or {})}, "x", body)
        if isinstance(answer, S.Download):
            return answer.status, answer
        return answer[0], answer[1]

    def own(self, events, sub=OWNER, tenant="bromigos", **kw):
        return self.call("POST", f"/v1/t/{tenant}/own/append", {"schema": 1, "events": events}, sub=sub, **kw)

    def register(self, n, pane, sub=OWNER, key_word="registered", engine="claude"):
        status, answer = self.own([register_event(n, pane, key_word, engine=engine)], sub=sub)
        self.assertEqual(status, 200, answer)
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        return receipt

    def send(self, to, text="the build is green", sub=OWNER, key=None, **more):
        return self.call("POST", f"/v1/t/bromigos/sessions/{to}/messages",
                         {"schema": 1, "key": key or os.urandom(16).hex(), "kind": "note", "text": text, **more}, sub=sub)

    def ghost_send(self, anchor, to, key, text="ping", tenant="bromigos", **more):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": tenant, "session-anchor": anchor}
        body = json.dumps({"key": f"run/777.1/{key}", "to": to, "kind": "note", "text": text, **more}).encode()
        return self.writer.handle("POST", "/v1/ghost/send", headers, "x", body)[:2]

    def fleet_session(self, n):
        anchor = f"github:42#{n}"
        status, answer = self.post([fleet_event(key=f"{n}/1", anchor=anchor)])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        return anchor, answer["receipts"][0]["session_id"]

    def message_row(self, message_id):
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                return conn.execute("SELECT state, reason, bound_generation, hop FROM message WHERE tenant_id = %s AND id = %s",
                                    (TENANT, message_id)).fetchone()
        finally:
            conn.close()


class DeviceWriterTest(Slice2bCase):
    """Check 18, and the device's registrations."""

    def test_ids_and_state_without_task_text_and_one_owner_per_anchor(self):
        status, answer = self.own([device_event("state.changed", 1, "s1", {"lane": "working"})])
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", answer)
        session_id = receipt["session_id"]
        refused = self.own([device_event("state.changed", 1, "s2", {"lane": "done", "phrase": "Refactor the billing code"})])[1]["receipts"][0]
        self.assertEqual((refused["status"], refused["reason"]), ("refused", "task_text_needs_share_titles"))
        refused = self.own([device_event("attempt.started", 1, "s3", {"mode": "interactive"}, title="Refactor billing")])[1]["receipts"][0]
        self.assertEqual(refused["reason"], "task_text_needs_share_titles")
        shared = self.own([device_event("state.changed", 1, "s4", {"lane": "done", "phrase": "Refactor billing"}, share_titles=True)])[1]["receipts"][0]
        self.assertEqual(shared["status"], "appended", shared)
        # The first account to open an anchor owns it.
        theirs = self.own([device_event("state.changed", 1, "s5", {"lane": "working"})], sub=COFOUNDER)[1]["receipts"][0]
        self.assertEqual((theirs["status"], theirs["reason"]), ("refused", "anchor_not_yours"))
        # The person is who the token says, whatever the body says.
        (event,) = [e for e in self.events_of(session_id) if e["source"]["key"].endswith("/s1")]
        self.assertEqual(event["actor"], {"kind": "person", "id": OWNER})
        # A key names its own session; the device profile writes only its anchors and kinds.
        wrong = device_event("state.changed", 1, "s6", {"lane": "working"})
        wrong["source"]["key"] = f"claude/{MACHINE}/{uuid_of(2)}/s6"
        self.assertEqual(self.own([wrong])[1]["receipts"][0]["reason"], "device_key_names_another_session")
        fleet = fleet_event(key="9001/1", anchor="github:42#9001")
        fleet["actor"] = {"kind": "person", "id": "me"}
        self.assertEqual(self.own([fleet])[1]["receipts"][0]["reason"], "anchor_not_for_this_writer")
        # A viewer, a stranger, another company, a token without ghosts:send.
        self.assertEqual(self.own([device_event("state.changed", 3, "a", {"lane": "x"})], sub=VIEWER)[0], 403)
        self.assertEqual(self.own([device_event("state.changed", 3, "a", {"lane": "x"})], sub=STRANGER)[0], 404)
        self.assertEqual(self.own([device_event("state.changed", 3, "a", {"lane": "x"})], sub=OUTSIDER)[0], 404)
        self.assertEqual(self.own([device_event("state.changed", 3, "a", {"lane": "x"})], scopes=ANSWER)[1]["error"]["code"], "scope_missing")
        # Writer tokens never reach the device profile.
        relayed = device_event("state.changed", 4, "a", {"lane": "x"})
        self.assertEqual(self.post([relayed])[1]["receipts"][0]["reason"], "anchor_not_for_this_writer")

    def test_a_pat_with_ghosts_send(self):
        token = "bmg_pat_" + "p" * 40
        self.pats[token] = {"active": True, "sub": OWNER, "scopes": ["lab:read", "ghosts:send", "ghosts:answer"], "exp": 9999999999,
                            "token_type": "personal_access_token"}
        status, answer = self.own([device_event("state.changed", 20, "a", {"lane": "working"})], token=token)
        self.assertEqual((status, answer["receipts"][0]["status"]), (200, "appended"))
        self.assertEqual(self.call("GET", "/v1/t/bromigos/sessions", token=token)[0], 200)
        # Never an answer, whatever the account system says the token carries.
        req = self.open_request("pat-1", anchor="github:42#9020")
        status, refused = self.call("POST", f"/v1/t/bromigos/requests/{req['short_id']}/answer",
                                    {"schema": 1, "version": 1, "choice": "house", "answer_key": "e" * 32, "device": {"surface": "cli"}}, token=token)
        self.assertEqual((status, refused["error"]["code"]), (403, "scope_missing"))
        self.assertEqual(self.call("GET", "/v1/t/bromigos/sessions", token="bmg_pat_" + "q" * 40)[0], 401, "not active")

    def test_registration_generations(self):
        sent = register_event(30, "%7")
        status, answer = self.own([sent])
        self.assertEqual(status, 200, answer)
        first = answer["receipts"][0]
        self.assertEqual((first["status"], first["generation"]), ("appended", 1))
        session = self.store.session(tenant_of(self.config), first["session_id"])
        self.assertEqual(session["endpoint"], {"adapter": "herdr", "machine_id": MACHINE, "pane_id": "%7", "generation": 1})
        # The very same event again (its time too: a second later it would be another event under the same key).
        again = self.own([sent])[1]["receipts"][0]
        self.assertEqual(again["status"], "duplicate", "the same key: no new generation")
        second = self.register(31, "%7")
        self.assertEqual(second["generation"], 2)
        self.assertIsNone(self.store.session(tenant_of(self.config), first["session_id"])["endpoint"])
        changed = self.events_of(first["session_id"], "endpoint.changed")
        self.assertEqual([e["payload"]["state"] for e in changed], ["superseded"])
        # An engine session's anchor names its uuid: registering another uuid on it is refused.
        bad = register_event(32, "%8")
        bad["payload"]["engine_session"] = uuid_of(33)
        self.assertEqual(self.own([bad])[1]["receipts"][0]["reason"], "engine_session_not_the_anchors")
        bad = register_event(32, "%8")
        bad["payload"]["endpoint"]["generation"] = 9
        self.assertEqual(self.own([bad])[1]["receipts"][0]["reason"], "generation_is_the_stores")


class GhostSessionTest(Slice2bCase):
    """GS-650 (brodec#711): a session of ghost, the coding harness, written by
    the person's own ghost, is in the store under that person's account."""

    def test_a_ghost_session_lands_under_the_account(self):
        anchor = f"ghost:{MACHINE}/{uuid_of(60)}"
        registered = register_event(60, "ses_01hzghost", engine="ghost")
        registered["payload"]["endpoint"]["adapter"] = "ghost"
        working = device_event("state.changed", 60, "s1", {"lane": "working"}, engine="ghost")
        status, answer = self.own([registered, working], sub=MEMBER)
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended", "appended"], answer)
        session_id = answer["receipts"][0]["session_id"]
        self.assertEqual(session_id, ids.session_id(TENANT, anchor))
        session = self.store.session(tenant_of(self.config), session_id)
        self.assertEqual((session["kind"], session["anchor"]), ("interactive", anchor))
        self.assertEqual(session["endpoint"], {"adapter": "ghost", "machine_id": MACHINE, "pane_id": "ses_01hzghost", "generation": 1})
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                opened_by = conn.execute("SELECT opened_by FROM session WHERE tenant_id = %s AND id = %s", (TENANT, session_id)).fetchone()[0]
                registered_by, engine = conn.execute("SELECT registered_by, engine FROM registration WHERE tenant_id = %s AND session_id = %s",
                                                     (TENANT, session_id)).fetchone()
        finally:
            conn.close()
        self.assertEqual((opened_by, registered_by, engine), (MEMBER, MEMBER, "ghost"), "the account the token names")
        sent = [e for e in self.events_of(session_id) if e["source"]["adapter"] == "interactive"]
        self.assertEqual([e["type"] for e in sent], ["session.registered", "state.changed"])
        self.assertTrue(all(e["actor"] == {"kind": "person", "id": MEMBER} for e in sent), sent)
        # It is on its own account's session list, not on the company owner's (control#5855: ghost
        # sessions are visible only to their owner), and another account cannot write to it.
        status, listed = self.call("GET", "/v1/t/bromigos/sessions?kind=interactive", sub=MEMBER)
        self.assertEqual(status, 200, listed)
        (row,) = [row for row in listed["sessions"] if row["session_id"] == session_id]
        self.assertEqual(row["engine"], "ghost", "a screen tells a ghost session from a Claude Code one by the list alone")
        status, owners = self.call("GET", "/v1/t/bromigos/sessions?kind=interactive", sub=OWNER)
        self.assertEqual(status, 200, owners)
        self.assertEqual([row for row in owners["sessions"] if row["session_id"] == session_id], [], "the company's owner does not see a member's ghost session")
        theirs = self.own([device_event("state.changed", 60, "s2", {"lane": "done"}, engine="ghost")], sub=OWNER)[1]["receipts"][0]
        self.assertEqual((theirs["status"], theirs["reason"]), ("refused", "anchor_not_yours"))

    def test_the_session_list_shows_a_ghost_session_only_to_its_account(self):
        """control#5855: a ghost session is on the session list of the account that opened it,
        and on nobody else's in the company: another owner, a cofounder, a viewer, by any way of asking."""
        registered = register_event(63, "ses_01hzghost63", engine="ghost")
        registered["payload"]["endpoint"]["adapter"] = "ghost"
        status, answer = self.own([registered], sub=MEMBER)
        self.assertEqual((status, answer["receipts"][0]["status"]), (200, "appended"), answer)
        ghost_id = answer["receipts"][0]["session_id"]
        claude_id = self.own([register_event(64, "%64")], sub=MEMBER)[1]["receipts"][0]["session_id"]
        short = self.store.session(tenant_of(self.config), ghost_id)["short_id"]

        def listed(sub, query=""):
            status, answer = self.call("GET", f"/v1/t/bromigos/sessions{query}", sub=sub)
            self.assertEqual(status, 200, answer)
            return [row["session_id"] for row in answer["sessions"]]

        queries = ("", "?kind=interactive", f"?ids={ghost_id}", f"?q={short}", "?limit=200")
        for query in queries:
            self.assertIn(ghost_id, listed(MEMBER, query), f"its own account sees it ({query or 'whole list'})")
        mine = [row for row in self.call("GET", "/v1/t/bromigos/sessions?kind=interactive", sub=MEMBER)[1]["sessions"] if row["session_id"] == ghost_id]
        self.assertEqual([(row["kind"], row["engine"]) for row in mine], [("interactive", "ghost")])
        for sub in (OWNER, COFOUNDER, VIEWER):
            for query in queries:
                self.assertNotIn(ghost_id, listed(sub, query), f"{sub} does not see another account's ghost session ({query or 'whole list'})")
        # Only ghost's own sessions are kept to their account here: the Claude Code session beside it is listed as before.
        self.assertIn(claude_id, listed(OWNER, "?kind=interactive"))

    def test_its_transcript_goes_up_and_only_its_account_reads_it(self):
        """A person's own ghost session's lines, so it can be continued on another of their computers:
        written and read back by the account that opened it, nobody else."""
        anchor = f"ghost:{MACHINE}/{uuid_of(61)}"
        registered = register_event(61, "ses_01hzghost61", engine="ghost")
        registered["payload"]["endpoint"]["adapter"] = "ghost"
        status, answer = self.own([registered], sub=MEMBER)
        self.assertEqual(status, 200, answer)
        session_id = answer["receipts"][0]["session_id"]
        github = "ghp_" + "Q" * 36

        def lines_up(lines, sub=MEMBER, anchor=anchor, run="1.1", scopes=EVERYTHING):
            return self.call("POST", "/v1/t/bromigos/own/transcript", {"anchor": anchor, "run": run, "lines": lines}, sub=sub, scopes=scopes)

        at = "2026-12-16T20:00:00.000Z"
        status, kept = lines_up([{"k": 1, "at": at, "kind": "note", "text": f"Fix the footer, token {github}"},
                                 {"k": 2, "at": at, "kind": "say", "text": "Fixed: the footer links work."}])
        self.assertEqual((status, kept["status"], kept["kept"]), (200, "kept", 2), kept)
        self.assertEqual(lines_up([{"k": 1, "at": at, "kind": "note", "text": "again"}])[1]["duplicate"], 1, "each line once by its key")
        status, page = self.call("GET", f"/v1/t/bromigos/sessions/{session_id}/transcript", sub=MEMBER)
        self.assertEqual(status, 200, page)
        self.assertEqual([(line["kind"], line["text"]) for line in page["lines"]][1], ("say", "Fixed: the footer links work."))
        self.assertNotIn(github, json.dumps(page), "scrubbed")
        # Nobody else: not another account of the company, not even an owner; and nobody else writes to it.
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/sessions/{session_id}/transcript", sub=OWNER)[0], 404)
        self.assertEqual(lines_up([{"k": 3, "at": at, "kind": "say", "text": "x"}], sub=OWNER)[0], 404)
        # Only ghost's own anchors, only the kinds a session sends, only with ghosts:send.
        self.assertEqual(lines_up([{"k": 3, "at": at, "kind": "say", "text": "x"}], anchor=f"claude:{MACHINE}/{uuid_of(61)}")[0], 400)
        self.assertEqual(lines_up([{"k": 3, "at": at, "kind": "order", "text": "x"}])[0], 400)
        self.assertEqual(lines_up([{"k": 3, "at": at, "kind": "say", "text": "x"}], anchor=f"ghost:{MACHINE}/{uuid_of(62)}")[0], 404, "not opened yet")
        self.assertEqual(lines_up([{"k": 3, "at": at, "kind": "say", "text": "x"}], sub=VIEWER)[0], 403)
        self.assertEqual(lines_up([{"k": 3, "at": at, "kind": "say", "text": "x"}], scopes=ANSWER)[1]["error"]["code"], "scope_missing")


class OwnComputerTest(Slice2bCase):
    """A person's own new computer (owndevices.py): the gateway's key for the accounts the configuration names, and
    the machine's public hand-off key, registered by an owner in person and read by the company's lead."""

    KEY = "ed25519:" + "M" * 42 + "Q="

    def with_gateway(self, subs, text="the-gateways-own-words-for-this-test"):
        held = tempfile.NamedTemporaryFile("w", delete=False)
        held.write(text)
        held.close()
        self.addCleanup(os.unlink, held.name)
        before = self.reader.config
        self.reader.config = dataclasses.replace(before, own_gateway=S.owndevices.OwnGateway("https://lab.example/gateway/v1", held.name, frozenset(subs)))
        self.addCleanup(setattr, self.reader, "config", before)

    def test_the_gateways_key_goes_only_to_a_named_account_in_person(self):
        self.assertEqual(self.call("POST", "/v1/me/gateway", {}, sub=OWNER)[0], 404, "none configured")
        self.with_gateway([OWNER])
        status, answer = self.call("POST", "/v1/me/gateway", {}, sub=OWNER)
        self.assertEqual((status, answer["gateway"]), (200, {"url": "https://lab.example/gateway/v1", "key": "the-gateways-own-words-for-this-test"}))
        self.assertEqual(self.call("POST", "/v1/me/gateway", {}, sub=MEMBER)[0], 404, "a member the configuration does not name")
        self.assertEqual(self.call("GET", "/v1/me/gateway", sub=OWNER)[0], 405)
        self.assertEqual(self.call("POST", "/v1/me/gateway", {"x": 1}, sub=OWNER)[0], 400)
        self.assertEqual(self.call("POST", "/v1/me/gateway", {}, sub=OWNER, scopes=[S.READ_SCOPE])[0], 404, "a sign-in that may not send")
        # A personal access token and a delegation are not the person, whatever scopes they carry.
        claims = {"sub": OWNER, "scp": [S.READ_SCOPE, S.SEND_SCOPE]}
        self.assertEqual(self.reader._route("POST", ["me", "gateway"], "", {}, OWNER, {**claims, "token_type": "pat"}, "", "/v1/me/gateway", b"{}")[0], 404)
        via = S._VIA.set("vector")
        try:
            self.assertEqual(self.reader._route("POST", ["me", "gateway"], "", {}, OWNER, claims, "", "/v1/me/gateway", b"{}")[0], 404)
        finally:
            S._VIA.reset(via)

    def test_an_owner_registers_a_machines_hand_off_key_and_the_lead_reads_it(self):
        path = "/v1/t/bromigos/own/handoff-keys"
        self.assertEqual(self.call("POST", path, {"key": self.KEY, "name": "laptop"}, sub=MEMBER)[0], 403, "an owner's")
        self.assertEqual(self.call("GET", path, sub=MEMBER)[0], 403)
        for bad in ({"key": "ed25519:short", "name": "laptop"}, {"key": self.KEY}, {"key": self.KEY, "name": "a\nb"}, {"key": self.KEY, "remove": False}):
            self.assertEqual(self.call("POST", path, bad, sub=OWNER)[0], 400, bad)
        self.assertEqual(self.call("POST", path, {"key": self.KEY, "name": "laptop"}, sub=OWNER), (200, {"schema": S.SCHEMA, "status": "registered"}))
        self.assertEqual(self.call("POST", path, {"key": self.KEY, "name": "laptop"}, sub=OWNER)[1]["status"], "kept")
        status, mine = self.call("GET", path, sub=OWNER)
        self.assertEqual((status, [(k["key"], k["name"]) for k in mine["keys"]]), (200, [(self.KEY, "laptop")]))
        claims = {"sub": OWNER, "scp": [S.READ_SCOPE, S.SEND_SCOPE], "token_type": "pat"}
        self.assertEqual(self.reader._route("POST", ["t", "bromigos", "own", "handoff-keys"], "", {}, OWNER, claims, "", path,
                                          json.dumps({"key": self.KEY, "remove": True}).encode())[0], 403, "a script's token")
        # The company's lead reads the live ones; no other writer does, and no other company's lead sees them.
        def lead(token, method="GET"):
            return self.writer.handle(method, "/v1/handoff-keys", {"authorization": f"Bearer {self.tokens[token]}"}, "x", b"")[:2]
        self.assertEqual(lead("writer_lead_bromigos"), (200, {"schema": S.SCHEMA, "keys": [self.KEY]}))
        self.assertEqual(self.store.handoff_keys(self.config.tenants["example-co"]), [], "another company's list is its own")
        self.assertEqual(lead("writer_broker_ghosts")[0], 403)
        self.assertEqual(lead("writer_lead_bromigos", "POST")[0], 405)
        self.assertEqual(self.call("POST", path, {"key": self.KEY, "remove": True}, sub=OWNER)[1]["status"], "removed")
        self.assertEqual(self.call("POST", path, {"key": self.KEY, "remove": True}, sub=OWNER)[1]["status"], "absent")
        self.assertEqual(self.call("GET", path, sub=OWNER)[1]["keys"], [])
        self.assertEqual(self.call("POST", path, {"key": self.KEY, "name": "laptop again"}, sub=OWNER)[1]["status"], "registered", "a person's new act")
        for n in range(15):
            self.call("POST", path, {"key": "ed25519:" + chr(65 + n) * 42 + "g=", "name": f"m{n}"}, sub=OWNER)
        self.assertEqual(self.call("POST", path, {"key": "ed25519:" + "z" * 42 + "g=", "name": "one too many"}, sub=OWNER)[0], 409)


class MessageTest(Slice2bCase):
    """Checks 11 and 12."""

    def test_duplicate_cross_company_recycled_pane_and_mailbox_off(self):
        a = self.register(40, "%1")
        key = os.urandom(16).hex()
        status, sent = self.send(a["session_id"], key=key)
        self.assertEqual((status, sent["state"]), (200, "queued"), sent)
        status, again = self.send(a["session_id"], key=key)
        self.assertEqual((again["status"], again["message_id"]), ("duplicate", sent["message_id"]))
        self.assertEqual(self.send(a["session_id"], key=key, text="something else")[0], 409)
        self.assertEqual(len(self.events_of(a["session_id"], "message.sent")), 1, "one message")
        # Another company's session: the same 404 as one that does not exist.
        theirs = ids.session_id(ids.tenant_id("example-co"), "github:42#9999")
        self.post([fleet_event(key="9999/1", anchor="github:42#9999")], tenant="example-co")
        missing = self.send(theirs)
        nothing = self.send("ses_" + "0" * 26)
        self.assertEqual((missing[0], missing[1]), (nothing[0], nothing[1]))
        self.assertEqual(missing[0], 404)
        self.assertEqual(self.send(theirs, sub=OUTSIDER)[0], 404, "and its own members can't reach it through our path")
        anchor, _sid = self.fleet_session(9401)
        self.assertEqual(self.ghost_send(anchor, theirs, "x1")[0], 404, "a ghost cannot reach another company either")
        # An interactive session's mailbox is off by default: nothing is delivered.
        engine = uuid_of(40)
        status, box = self.call("GET", f"/v1/t/bromigos/sessions/{a['session_id']}/mailbox?generation=1&engine_session={engine}")
        self.assertEqual((status, box["accept"], box["notes"]), (200, "off", []))
        self.assertEqual(self.call("PUT", f"/v1/t/bromigos/sessions/{a['session_id']}/mailbox", {"accept": "on"}, sub=MEMBER)[0], 403)
        self.assertEqual(self.call("PUT", f"/v1/t/bromigos/sessions/{a['session_id']}/mailbox", {"accept": "preview"})[0], 200)
        status, box = self.call("GET", f"/v1/t/bromigos/sessions/{a['session_id']}/mailbox?generation=1&engine_session={engine}")
        self.assertEqual([n["message_id"] for n in box["notes"]], [sent["message_id"]])
        self.assertEqual(box["notes"][0]["text"], "the build is green")
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/sessions/{a['session_id']}/mailbox?generation=1&engine_session={engine}", sub=COFOUNDER)[0],
                         403, "only the account that registered it")
        # The pane is recycled: a new engine session registers there.
        b = self.register(41, "%1")
        self.assertEqual(self.message_row(sent["message_id"])[0], "stale_pane")
        status, refused = self.call("GET", f"/v1/t/bromigos/sessions/{a['session_id']}/mailbox?generation=1&engine_session={engine}")
        self.assertEqual((status, refused["error"]["code"]), (403, "forbidden"), "its registration was superseded: no mailbox at all")
        self.call("PUT", f"/v1/t/bromigos/sessions/{b['session_id']}/mailbox", {"accept": "on"})
        status, box = self.call("GET", f"/v1/t/bromigos/sessions/{b['session_id']}/mailbox?generation=2&engine_session={uuid_of(41)}")
        self.assertEqual(box["notes"], [], "never injected into the new session")
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/messages/{sent['message_id']}/state", {"state": "delivered", "generation": 1})[0], 404)
        # Bound to the generation: a note to b, then b's pane moves on too.
        note = self.send(b["session_id"])[1]
        self.assertEqual(self.message_row(note["message_id"])[2], 2)
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/messages/{note['message_id']}/state", {"state": "delivered", "generation": 1})[1]["error"]["code"],
                         "stale_pane", "a hook of an older generation delivers nothing")
        self.assertEqual(self.message_row(note["message_id"])[0], "queued", "the note is still b's")
        self.register(42, "%1")
        self.assertEqual(self.message_row(note["message_id"])[0], "stale_pane", "b's pane moved on: never injected")

    def test_delivery_states_and_viewers(self):
        c = self.register(50, "%2")
        self.call("PUT", f"/v1/t/bromigos/sessions/{c['session_id']}/mailbox", {"accept": "on"})
        note = self.send(c["session_id"], sub=COFOUNDER)[1]
        state = lambda s: self.call("POST", f"/v1/t/bromigos/messages/{note['message_id']}/state", {"state": s, "generation": 1})  # noqa: E731
        self.assertEqual(state("delivered")[1]["state"], "delivered")
        self.assertEqual(state("delivered")[1]["status"], "unchanged")
        self.assertEqual(state("read")[1]["state"], "read")
        self.assertEqual(state("delivered")[0], 409)
        page = self.call("GET", f"/v1/t/bromigos/sessions/{c['session_id']}/messages?after=0")[1]
        self.assertEqual(page["messages"][0]["text"], "the build is green")
        page = self.call("GET", f"/v1/t/bromigos/sessions/{c['session_id']}/messages?after=0", sub=VIEWER, scopes=("lab:read",))[1]
        self.assertIsNone(page["messages"][0]["text"], "a viewer reads what it is, not what it says")
        self.assertEqual(self.send(c["session_id"], sub=VIEWER)[0], 403)
        sent = self.events_of(c["session_id"], "message.sent")[0]
        self.assertNotIn("text", sent["payload"], "events never carry a note's text")
        self.assertEqual([e["payload"]["state"] for e in self.events_of(c["session_id"], "message.state")], ["delivered", "read"])
        # Service readers see no messages.
        self.assertEqual(self.service.handle("GET", f"/v1/t/bromigos/sessions/{c['session_id']}/messages", {"authorization": f"Bearer {self.tokens['reader_board']}"},
                                             "x")[0], 404)
        # From one's own session: only a session of one's own.
        mine = self.send(c["session_id"], from_session=c["session_id"])
        self.assertEqual(mine[0], 400, "a session does not message itself")
        _anchor, fleet = self.fleet_session(9402)
        self.assertEqual(self.send(fleet, from_session=c["session_id"], sub=COFOUNDER)[0], 403)
        self.assertEqual(self.send(fleet, from_session=c["session_id"])[1]["state"], "queued")

    def test_ping_pong_is_held_and_a_fourth_hop_is_refused(self):
        a_anchor, a = self.fleet_session(9501)
        b_anchor, b = self.fleet_session(9502)
        states = []
        for n in range(10):
            frm, to = ((a_anchor, b) if n % 2 == 0 else (b_anchor, a))
            status, answer = self.ghost_send(frm, to, f"pp{n}")
            self.assertEqual(status, 200, answer)
            states.append(answer["state"])
        self.assertEqual(states, ["queued"] * 8 + ["held", "held"], "8 an hour per pair")
        held = answer["message_id"]
        self.assertEqual(self.message_row(held)[1], "round_cap")
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/messages/{held}/release", sub=MEMBER)[0], 403, "the owner's decision")
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/messages/{held}/release", scopes=SEND)[1]["error"]["code"], "scope_missing")
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/messages/{held}/release")[1]["state"], "queued")
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/messages/{held}/drop")[0], 409, "only a held one")
        other = self.ghost_send(a_anchor, b, "pp-late")[1]
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/messages/{other['message_id']}/drop")[1]["state"], "declined")
        # Hops: a reply chain of three is the most.
        c_anchor, c = self.fleet_session(9503)
        d_anchor, d = self.fleet_session(9504)
        first = self.ghost_send(c_anchor, d, "h1")[1]
        second = self.ghost_send(d_anchor, c, "h2", reply_to=first["message_id"])[1]
        third = self.ghost_send(c_anchor, d, "h3", reply_to=second["message_id"])[1]
        self.assertEqual([self.message_row(m["message_id"])[3] for m in (first, second, third)], [1, 2, 3])
        self.assertEqual(self.message_row(first["message_id"])[0], "answered")
        status, fourth = self.ghost_send(d_anchor, c, "h4", reply_to=third["message_id"])
        self.assertEqual((status, fourth["error"]["code"]), (409, "round_cap"))

    def test_ghost_to_ghost_by_the_other_works_ticket_both_named_and_answered(self):
        """Ghosts talk to each other (docs/sessions.md, "Ghost-to-ghost messages"): a ghost names the
        work it waits on by its issue; the store finds the session a ghost is on, names both ghosts,
        keeps the note on both sessions, waits for the other's next run, and the answer comes back
        to the asker's own work. The crew says who talks with whom."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        a_anchor, a = self.fleet_session(9901)
        b_anchor, b = self.fleet_session(9902)
        given = [fleet_event(type_="ghost.assigned", key="9901/2", anchor=a_anchor, occurred_at=now.isoformat().replace("+00:00", "Z"),
                             payload={"repo": "app", "issue": 9901, "id": "builder", "roster": "public", "assigned_by": "role"}),
                 fleet_event(type_="ghost.assigned", key="9902/2", anchor=b_anchor, occurred_at=now.isoformat().replace("+00:00", "Z"),
                             payload={"repo": "app", "issue": 9902, "id": "gatekeeper", "roster": "public", "assigned_by": "role"}),
                 fleet_event(type_="ref.added", key="9902/3", anchor=b_anchor,
                             payload={"provider": "github", "native_kind": "issue", "native_id": "42#9902", "display": "bromigos-org/app#9902",
                                      "confidence": "exact"})]
        self.assertEqual({r["status"] for r in self.post(given)[1]["receipts"]}, {"appended"})
        status, asked = self.ghost_send(a_anchor, "bromigos-org/app#9902", "blocked-on", text="Is the store route merged?", kind="ask")
        self.assertEqual((status, asked["state"]), (200, "queued"), asked)
        self.assertEqual(asked["delivery"]["when"], "next_run", "no run on it now: it waits for the next one")
        self.assertGreater(S.parse_time(asked["expires_at"]) - now, timedelta(days=6), "a week, like a person's note to a ghost's work")
        (received,) = self.events_of(b, "message.sent")
        self.assertEqual(received["actor"], {"kind": "ghost", "id": "builder"}, "the sender by its ghost, never a run number")
        self.assertEqual((received["payload"]["from_ghost"], received["payload"]["to_ghost"], received["payload"]["to_short"]),
                         ("builder", "gatekeeper", received["payload"]["to_short"]))
        self.assertNotIn("text", received["payload"])
        (kept,) = self.events_of(a, "message.sent")
        self.assertEqual((kept["payload"]["out"], kept["payload"]["message_id"], kept["payload"]["to_ghost"]), (True, asked["message_id"], "gatekeeper"))
        # The same by its tracker reference; an issue no ghost has had is the same 404 as nothing.
        self.assertEqual(self.ghost_send(a_anchor, "bromigos-org/app#4242", "nobody")[0], 404)
        self.assertEqual(self.ghost_send(a_anchor, "ZZZ-404", "nobody2")[0], 404)
        # B answers with `send` and `reply_to`: it goes to A's work, and the question is answered.
        status, answer = self.ghost_send(b_anchor, f"GS-{received['payload']['from_short'][3:]}", "answer", text="Merged an hour ago.",
                                         reply_to=asked["message_id"])
        self.assertEqual((status, answer["state"]), (200, "queued"), answer)
        self.assertEqual(self.message_row(asked["message_id"])[0], "answered")
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": a_anchor}
        notes = self.writer.handle("GET", f"/v1/ghost/inbox?after={2 ** 62}&wait=0", headers, "x")[1]["notes"]
        self.assertEqual([(n["text"], n["from"]["ghost"], n["reply_to"]) for n in notes], [("Merged an hour ago.", "gatekeeper", asked["message_id"])])
        # Who talks with whom, metadata only.
        status, crew = self.call("GET", "/v1/crew?companies=bromigos")
        self.assertEqual(status, 200, crew)
        builder = next(c for c in crew["crew"] if c["ghost"] == "builder")
        gate = next(c for c in crew["crew"] if c["ghost"] == "gatekeeper")
        self.assertEqual([(t["ghost"], t["sent"], t["received"]) for t in builder["talks_with"]], [("gatekeeper", 1, 1)])
        self.assertEqual([(t["ghost"], t["sent"], t["received"]) for t in gate["talks_with"]], [("builder", 1, 1)])
        self.assertNotIn("text", json.dumps(builder["talks_with"]))

    def test_the_fleet_ghost_reads_notes_through_its_grant(self):
        anchor, session = self.fleet_session(9601)
        note = self.send(session, text="Use the staging database, not prod.")[1]
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        page = self.writer.handle("GET", "/v1/ghost/inbox?after=0&wait=0", headers, "x")[1]
        self.assertEqual([(n["message_id"], n["text"], n["from"]["kind"]) for n in page["notes"]], [(note["message_id"], "Use the staging database, not prod.", "person")])
        # The notes hook asks with after=2**62 (notes only, no answers): the store took 16 digits at
        # most and answered 400, so in the lab a ghost never got its notes (broker: inbox store:bad_request).
        status, hook = self.writer.handle("GET", f"/v1/ghost/inbox?after={2 ** 62}&wait=0", headers, "x")[:2]
        self.assertEqual((status, [n["message_id"] for n in hook["notes"]], hook["resolutions"]), (200, [note["message_id"]], []))
        self.assertEqual(self.writer.handle("GET", f"/v1/ghost/inbox?after={2 ** 62 + 1}&wait=0", headers, "x")[0], 400, "above 2**62 still refused")
        other = dict(headers, **{"session-anchor": "github:42#9602"})
        self.assertEqual(self.writer.handle("POST", f"/v1/ghost/notes/{note['message_id']}/delivered", other, "x")[0], 404, "only its own")
        self.assertEqual(self.writer.handle("POST", f"/v1/ghost/notes/{note['message_id']}/delivered", headers, "x")[1]["state"], "delivered")
        self.assertEqual(self.writer.handle("GET", "/v1/ghost/inbox?after=0", headers, "x")[1]["notes"], [])
        # An owner can turn a fleet session's mailbox off; refused senders are recorded.
        self.call("PUT", f"/v1/t/bromigos/sessions/{session}/mailbox", {"accept": "on", "from": ["person"]})
        b_anchor, _b = self.fleet_session(9603)
        self.assertEqual(self.ghost_send(b_anchor, session, "nope")[1]["state"], "refused")

    def test_expiry(self):
        anchor, session = self.fleet_session(9701)
        note = self.send(session, expires_in=60)[1]
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                conn.execute("UPDATE message SET expires_at = now() - interval '1 second' WHERE tenant_id = %s AND id = %s", (TENANT, note["message_id"]))
        finally:
            conn.close()
        self.assertGreaterEqual(S.Clock(self.store, self.connect, log=lambda **f: None).tick()["messages"], 1)
        self.assertEqual(self.message_row(note["message_id"])[0], "expired")


class EditionTest(Slice2bCase):
    """Checks 13, 14 and 15 (the store's side)."""

    def artifact(self, anchor, n, name="demo.mp4", data=b"0123456789" * 10, sha=True):
        import hashlib

        key = f"bromigos/{8800 + n}-1/{name}"
        FakeS3.objects[f"/agent-media/{key}"] = data
        payload = {"repo": "app", "issue": int(anchor.split("#")[1]), "run_id": 8800 + n, "bucket": "agent-media", "key": key, "name": name,
                   "kind": "video", "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest() if sha else None}
        event = fleet_event(type_="artifact.recorded", key=f"{n}/7/media/{n}", anchor=anchor, payload=payload, **{"class": "work"})
        receipt = self.post([event])[1]["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        return receipt["artifact_id"]

    def cut(self, session, items, audience, sub=OWNER, scopes=EVERYTHING, **more):
        return self.call("POST", f"/v1/t/bromigos/sessions/{session}/editions",
                         {"schema": 1, "key": os.urandom(16).hex(), "items": items, "audience": audience, **more}, sub=sub, scopes=scopes)

    def test_artifacts_are_this_companys(self):
        anchor, _session = self.fleet_session(9801)
        self.artifact(anchor, 1)
        foreign = fleet_event(type_="artifact.recorded", key="9801/8/media/1", anchor=anchor, payload={
            "bucket": "agent-media", "key": "example-co/1-1/demo.mp4", "name": "demo.mp4", "kind": "video", "bytes": 5})
        self.assertEqual(self.post([foreign])[1]["receipts"][0]["reason"], "artifact_key_not_this_companys")
        other_bucket = fleet_event(type_="artifact.recorded", key="9801/9/media/1", anchor=anchor, payload={
            "bucket": "secrets", "key": "bromigos/1-1/demo.mp4", "name": "demo.mp4", "kind": "video", "bytes": 5})
        self.assertEqual(self.post([other_bucket])[1]["receipts"][0]["reason"], "artifact_bucket_not_known")

    def test_audience_preview_seal_revoke_and_nothing_else(self):
        anchor, session = self.fleet_session(9802)
        art = self.artifact(anchor, 2)
        status, made = self.cut(session, [{"artifact_id": art, "clip": {"from_ms": 0, "to_ms": 4000}}], {"roles": ["owner"]})
        self.assertEqual((status, made["state"], made["number"]), (200, "draft", 1), made)
        eid = made["edition_id"]
        self.assertEqual(self.cut(session, [{"artifact_id": "art_" + "0" * 26}], {"roles": ["owner"]})[0], 400)
        self.assertEqual(self.cut(session, [{"artifact_id": art}], {"roles": ["owner"]}, scopes=SEND)[1]["error"]["code"], "scope_missing")
        self.assertEqual(self.cut(session, [{"artifact_id": art}], {"roles": ["owner"]}, sub=VIEWER)[0], 403)
        # A draft is only its maker's (and owners').
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/editions/{eid}", sub=MEMBER)[0], 404)
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/editions/{eid}/seal")[1]["error"]["code"], "not_previewed")
        status, preview = self.call("GET", f"/v1/t/bromigos/editions/{eid}/preview?as={COFOUNDER}")
        self.assertEqual((status, preview["visible"], preview["edition"]["items"][0]["clip"]), (200, True, {"from_ms": 0, "to_ms": 4000}))
        self.assertNotIn("audience", preview["edition"], "exactly what that recipient sees")
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/editions/{eid}/preview?as={MEMBER}")[1]["visible"], False)
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/editions/{eid}/preview?as=owner", sub=MEMBER)[0], 404)
        status, sealed = self.call("POST", f"/v1/t/bromigos/editions/{eid}/seal")
        self.assertEqual((status, sealed["state"]), (200, "sealed"))
        self.assertRegex(sealed["sealed_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(len(self.events_of(session, "edition.sealed")), 1)
        # The co-founder opens it; an unrelated member gets 404.
        status, seen = self.call("GET", f"/v1/t/bromigos/editions/{eid}", sub=COFOUNDER, scopes=("lab:read",))
        self.assertEqual((status, seen["manage"], seen["items"][0]["name"]), (200, True, "demo.mp4"))
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/editions/{eid}", sub=MEMBER)[0], 404)
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/editions/{eid}/items/1", sub=MEMBER)[0], 404)
        # Sealed is immutable, in the database too.
        import psycopg
        conn = self.connect()
        try:
            with self.assertRaises(psycopg.Error):
                with conn.transaction():
                    S.as_tenant(conn, TENANT)
                    conn.execute("UPDATE edition SET audience = '{\"subs\": [], \"roles\": [\"member\"]}' WHERE tenant_id = %s AND id = %s", (TENANT, eid))
        finally:
            conn.close()
        # A second cut is a new number.
        second = self.cut(session, [{"artifact_id": art}], {"subs": [MEMBER]}, sub=COFOUNDER)[1]
        self.assertEqual(second["number"], 2)
        # Revoked: its audience reads "This edition was withdrawn".
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/editions/{eid}/revoke", sub=MEMBER)[0], 404)
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/editions/{eid}/revoke")[1]["state"], "revoked")
        audience_member = self.cut(session, [{"artifact_id": art}], {"roles": ["owner", "member"]})[1]["edition_id"]
        self.call("GET", f"/v1/t/bromigos/editions/{audience_member}/preview?as=member")
        self.call("POST", f"/v1/t/bromigos/editions/{audience_member}/seal")
        self.call("POST", f"/v1/t/bromigos/editions/{audience_member}/revoke")
        status, gone = self.call("GET", f"/v1/t/bromigos/editions/{audience_member}", sub=MEMBER, scopes=("lab:read",))
        self.assertEqual((status, gone["error"]["code"], gone["error"]["message"]), (410, "withdrawn", "This edition was withdrawn"))

    def test_a_non_member_with_one_clip(self):
        anchor, session = self.fleet_session(9803)
        art = self.artifact(anchor, 3, data=b"abcdefghij" * 20)
        eid = self.cut(session, [{"artifact_id": art, "clip": {"from_ms": 1000, "to_ms": 3000}}], {"subs": [STRANGER]})[1]["edition_id"]
        self.call("GET", f"/v1/t/bromigos/editions/{eid}/preview?as={STRANGER}")
        self.call("POST", f"/v1/t/bromigos/editions/{eid}/seal")
        reader = ("openid", "lab:read")
        status, seen = self.call("GET", f"/v1/t/bromigos/editions/{eid}", sub=STRANGER, scopes=reader)
        self.assertEqual((status, seen["manage"], len(seen["items"])), (200, False, 1))
        self.assertNotIn("audience", seen)
        status, download = self.call("GET", f"/v1/t/bromigos/editions/{eid}/items/1", sub=STRANGER, scopes=reader)
        self.assertEqual(status, 200)
        self.assertEqual(b"".join(download.chunks), b"abcdefghij" * 20)
        download.close()
        self.assertEqual(download.headers["Content-Type"], "video/mp4")
        self.assertTrue(FakeS3.seen[-1][1].startswith("AWS4-HMAC-SHA256"), "signed with the store's read-only key")
        status, part = self.call("GET", f"/v1/t/bromigos/editions/{eid}/items/1", sub=STRANGER, scopes=reader, headers={"range": "bytes=0-9"})
        self.assertEqual((status, b"".join(part.chunks)), (206, b"abcdefghij"))
        part.close()
        # Everything else: 404. Sessions, requests, answers, messages, the
        # wheel, other editions and the session's own list.
        req = self.open_request("faction-1", anchor=anchor)
        for method, path, scopes in (("GET", "/v1/t/bromigos/sessions", reader), ("GET", f"/v1/t/bromigos/sessions/{session}", reader),
                                     ("GET", f"/v1/t/bromigos/sessions/{session}/events", reader), ("GET", f"/v1/t/bromigos/requests/{req['short_id']}", reader),
                                     ("POST", f"/v1/t/bromigos/requests/{req['short_id']}/answer", EVERYTHING),
                                     ("GET", f"/v1/t/bromigos/sessions/{session}/messages", reader),
                                     ("GET", f"/v1/t/bromigos/sessions/{session}/editions", reader),
                                     ("GET", f"/v1/t/bromigos/sessions/{session}/control", reader), ("POST", f"/v1/t/bromigos/sessions/{session}/control", EVERYTHING),
                                     ("GET", "/v1/t/bromigos/inbox", reader), ("GET", "/v1/t/bromigos/changes", reader),
                                     ("GET", f"/v1/t/bromigos/editions/{eid}/items/2", reader), ("POST", f"/v1/t/bromigos/editions/{eid}/revoke", EVERYTHING)):
            body = {"schema": 1, "version": 1, "choice": "house", "answer_key": "f" * 32, "device": {"surface": "cli"}} if path.endswith("/answer") else None
            status, _ = self.call(method, path, body, sub=STRANGER, scopes=scopes)
            self.assertIn(status, (404, 405), (method, path, status))
            if status == 405:
                self.assertIn("control", path, "only an unknown method on the wheel, which no one is served")
        self.assertEqual(self.store.member_role(tenant_of(self.config), STRANGER), None, "still not a member")

    def test_publish_queue_and_the_copy_goes_away(self):
        anchor, session = self.fleet_session(9804)
        art = self.artifact(anchor, 4)
        eid = self.cut(session, [{"artifact_id": art}], {"roles": ["owner"]})[1]["edition_id"]
        soon = S.iso((datetime.now(timezone.utc) + timedelta(days=7)).replace(microsecond=0))
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/editions/{eid}/publish", {"expires_at": soon})[1]["error"]["message"], "seal the edition first")
        self.call("GET", f"/v1/t/bromigos/editions/{eid}/preview?as=owner")
        self.call("POST", f"/v1/t/bromigos/editions/{eid}/seal")
        far = S.iso((datetime.now(timezone.utc) + timedelta(days=31)).replace(microsecond=0))
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/editions/{eid}/publish", {"expires_at": far})[0], 400, "30 days at most")
        status, published = self.call("POST", f"/v1/t/bromigos/editions/{eid}/publish", {"expires_at": soon})
        self.assertEqual((status, published["state"]), (200, "pending"))
        self.assertRegex(published["public_url"], r"^https://proof\.example\.org/[0-9a-f]{32}/$")
        path = published["public_url"].rsplit("/", 2)[1]
        publisher_headers = {"authorization": f"Bearer {self.tokens['writer_publisher']}"}
        queue = self.writer.handle("GET", "/v1/publish/queue", publisher_headers, "x")[1]
        (job,) = [j for j in queue["publish"] if j["edition_id"] == eid]
        self.assertEqual((job["path"], job["items"][0]["key"], job["items"][0]["sha256"] is not None), (path, "bromigos/8804-1/demo.mp4", True))
        self.assertEqual(self.writer.handle("GET", "/v1/publish/queue", {"authorization": f"Bearer {self.tokens['writer_broker']}"}, "x")[0], 403)
        done = self.writer.handle("POST", "/v1/publish/done", publisher_headers, "x", json.dumps({"tenant": "bromigos", "edition_id": eid, "path": path}).encode())
        self.assertEqual(done[1]["state"], "live")
        events = self.events_of(session, "edition.published")
        self.assertEqual(len(events), 1)
        self.assertNotIn(path, json.dumps(events[0]), "the link is never in the log")
        # Revoked: the publisher's next pass removes the copy.
        self.call("POST", f"/v1/t/bromigos/editions/{eid}/revoke")
        queue = self.writer.handle("GET", "/v1/publish/queue", publisher_headers, "x")[1]
        self.assertIn({"tenant": "bromigos", "edition_id": eid, "path": path}, queue["remove"])
        self.writer.handle("POST", "/v1/publish/removed", publisher_headers, "x", json.dumps({"tenant": "bromigos", "edition_id": eid, "path": path}).encode())
        queue = self.writer.handle("GET", "/v1/publish/queue", publisher_headers, "x")[1]
        self.assertNotIn(eid, [j["edition_id"] for j in queue["remove"] + queue["publish"]])
        # And at its expiry, even without a revoke.
        art2 = self.artifact(anchor, 5)
        eid2 = self.cut(session, [{"artifact_id": art2}], {"roles": ["owner"]})[1]["edition_id"]
        self.call("GET", f"/v1/t/bromigos/editions/{eid2}/preview?as=owner")
        self.call("POST", f"/v1/t/bromigos/editions/{eid2}/seal")
        path2 = self.call("POST", f"/v1/t/bromigos/editions/{eid2}/publish", {"expires_at": soon})[1]["public_url"].rsplit("/", 2)[1]
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                conn.execute("UPDATE edition SET publish = jsonb_set(publish, '{expires_at}', '\"2020-01-01T00:00:00Z\"') WHERE tenant_id = %s AND id = %s",
                             (TENANT, eid2))
        finally:
            conn.close()
        queue = self.writer.handle("GET", "/v1/publish/queue", publisher_headers, "x")[1]
        self.assertIn({"tenant": "bromigos", "edition_id": eid2, "path": path2}, queue["remove"])
        # The board's proof shelf: metadata of sealed editions only.
        shelf = self.service.handle("GET", f"/v1/t/bromigos/sessions/{session}/editions", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "x")[1]
        self.assertEqual([e["edition_id"] for e in shelf["editions"]], [eid2])
        self.assertNotIn("audience", shelf["editions"][0])
        self.assertEqual(self.service.handle("GET", f"/v1/t/bromigos/editions/{eid2}", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "x")[0], 404)


class LeaseModelTest(Slice2bCase):
    """Check 16: the writer lease is a data model only."""

    def test_one_holder_epochs_and_private_gaps(self):
        import psycopg

        _anchor, session = self.fleet_session(9901)
        conn = self.connect()
        try:
            with conn.transaction():
                conn.execute("INSERT INTO control_lease (tenant_id, session_id, epoch, holder, state) VALUES (%s, %s, 1, %s, 'held')",
                             (TENANT, session, json.dumps({"sub": OWNER, "device": "desk"})))
            with self.assertRaises(psycopg.errors.UniqueViolation):
                with conn.transaction():
                    conn.execute("INSERT INTO control_lease (tenant_id, session_id, epoch, holder, state) VALUES (%s, %s, 2, %s, 'held')",
                                 (TENANT, session, json.dumps({"sub": COFOUNDER, "device": "phone"})))
            with conn.transaction():
                conn.execute("INSERT INTO control_input (tenant_id, session_id, epoch, seq, kind) VALUES (%s, %s, 1, 1, 'steer')", (TENANT, session))
                conn.execute("UPDATE control_lease SET state = 'expired' WHERE tenant_id = %s AND session_id = %s AND epoch = 1", (TENANT, session))
                conn.execute("INSERT INTO control_lease (tenant_id, session_id, epoch, holder, state) VALUES (%s, %s, 2, %s, 'held')",
                             (TENANT, session, json.dumps({"sub": COFOUNDER, "device": "phone"})))
            with self.assertRaisesRegex(psycopg.Error, "stale_epoch"):
                with conn.transaction():
                    conn.execute("INSERT INTO control_input (tenant_id, session_id, epoch, seq, kind) VALUES (%s, %s, 1, 2, 'steer')", (TENANT, session))
            columns = [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'control_private_gap' "
                                                  "ORDER BY ordinal_position").fetchall()]
            self.assertEqual(columns, ["tenant_id", "session_id", "epoch", "started_at", "ended_at"], "a private stretch is its start and end only")
            # Since the wheel (022) the request role reads and writes the lease
            # under its tenant; it still may not touch the inputs or the gaps:
            # nothing stores a keystroke.
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                conn.execute("SELECT count(*) FROM control_lease")
            for table in ("control_input", "control_private_gap"):
                with self.assertRaises(psycopg.Error):
                    with conn.transaction():
                        S.as_tenant(conn, TENANT)
                        conn.execute(f"SELECT count(*) FROM {table}")
        finally:
            conn.close()


class SettledTest(Slice2bCase):
    """Check 17 (the store's side): what a ghost was told stays as it was."""

    def test_a_resolution_never_changes(self):
        import psycopg

        req = self.open_request("settled-1", anchor="github:42#9950")
        applied = self.answer(req["short_id"])[1]
        conn = self.connect()
        try:
            for statement in ("UPDATE request SET resolution = '{\"choice\": \"none\"}' WHERE tenant_id = %s AND id = %s",
                              "UPDATE request SET options = '[]' WHERE tenant_id = %s AND id = %s",
                              "UPDATE request SET state = 'open' WHERE tenant_id = %s AND id = %s",
                              "UPDATE event SET payload = '{}' WHERE tenant_id = %s AND payload->>'request_id' = %s"):
                with self.assertRaises(psycopg.Error, msg=statement):
                    with conn.transaction():
                        S.as_tenant(conn, TENANT)
                        conn.execute(statement, (TENANT, req["request_id"]))
        finally:
            conn.close()
        self.assertEqual(self.get(f"/v1/t/bromigos/requests/{req['short_id']}")[1]["resolution"], applied["resolution"])


class Slice2bRowSecurityTest(Slice2bCase):
    def test_the_new_tables_keep_tenants_apart(self):
        import psycopg

        self.register(60, "%9")
        tables = ("endpoint_gen", "registration", "mailbox", "message", "artifact", "edition")
        conn = self.connect()
        try:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE sessions_app")
                for table in tables:
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
            for table in tables:
                with self.assertRaises(psycopg.Error, msg=table):
                    with conn.transaction():
                        S.as_tenant(conn, TENANT)
                        conn.execute(f"DELETE FROM {table}")
            with conn.transaction():
                S.as_tenant(conn, ids.tenant_id("example-co"))
                self.assertEqual(conn.execute("SELECT count(*) FROM registration").fetchone()[0], 0)
        finally:
            conn.close()


class ContractShapesTest(Slice2bCase):
    """The 2a shapes the clients built on (bromigOS, vector), held here."""

    def test_notify_put_per_company_and_no_viewer_company(self):
        status, prefs = self.call("GET", "/v1/me/notify", sub=VIEWER, scopes=("lab:read",))
        self.assertEqual(prefs["tenants"], {}, "a viewer has no notice preferences to round-trip")
        status, prefs = self.call("GET", "/v1/me/notify")
        self.assertEqual(list(prefs["tenants"]), ["bromigos"])
        self.assertEqual(self.call("PUT", "/v1/me/notify", prefs)[0], 200, "GET's answer goes back whole")
