"""VECTOR's desk (docs/desk.md), on the broker's side:
its records job reads call records through the `meeting` route like a
meeting job's observe job, and nothing else of desk.yml does; its model
job's media grant reads back what the business stored before, under that
business's prefix only; its pages and notes are kinds the media port takes."""

import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import CONFIG, REPO, claims, sign  # noqa: E402
from test_media import BUSINESSES, MEDIA, SECRET, MediaCase  # noqa: E402
from test_meeting import PlaneMeeting  # noqa: E402

DESK = f"{REPO}/.github/workflows/desk.yml@refs/heads/main"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def desk_claims(**changes) -> dict:
    base = {"sub": f"repo:{REPO}:environment:agents", "workflow": "Desk", "event_name": "workflow_dispatch", "workflow_ref": DESK,
            "job_workflow_ref": DESK, "environment": "agents", "run_id": "888002"}
    base.update(changes)
    return claims(**base)


class DeskReadsRecords(PlaneMeeting):
    def desk_token(self, **changes):
        return sign(desk_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, **changes))

    def test_the_desks_records_job_reads_a_call_record(self):
        status, answer = self.meeting("2026-11-22", token=self.desk_token())
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["meeting"]["date"], "2026-11-22")
        self.assertEqual(self.lines[-1]["event"], "plane_meeting")
        self.assertNotIn("Last week", json.dumps(self.lines), "no word of the record in the log")

    def test_only_from_the_agents_environment_by_a_dispatch_on_the_default_branch(self):
        for changes, reason in (({"environment": "agent-account-1", "sub": f"repo:{REPO}:environment:agent-account-1"}, "bad_environment"),
                                ({"event_name": "push"}, "wrong_event"),
                                ({"job_workflow_ref": f"{REPO}/.github/workflows/desk.yml@refs/heads/other", "workflow_ref": f"{REPO}/.github/workflows/desk.yml@refs/heads/other"}, "wrong_workflow"),
                                ({"job_workflow_ref": f"{REPO}/.github/workflows/work.yml@refs/heads/main", "workflow_ref": f"{REPO}/.github/workflows/work.yml@refs/heads/main"}, "wrong_workflow")):
            status, _answer = self.meeting("2026-11-22", token=self.desk_token(**changes))
            self.assertEqual(status, 403, changes)
            self.assertEqual(self.lines[-1]["reason"], reason, changes)

    def test_the_desks_identity_reads_no_lab_numbers(self):
        status, _body = self.ask("/v1/observe", {}, token=self.desk_token())
        self.assertIn(status, (403, 404))
        self.assertNotEqual(status, 200)


DESK_MEDIA = dict(MEDIA, businesses={"example": dict(MEDIA["businesses"]["example"], purposes=["author", "schedule", "desk"])})


class DeskMedia(MediaCase):
    def setUp(self):
        super().setUp()
        settings = dict(CONFIG, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"], **{".github/workflows/desk.yml": ["desk"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=self.broker.jwks, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))
        config = broker.parse_media_config(json.dumps(DESK_MEDIA), BUSINESSES)
        self.broker.media = broker.MediaDesk(config, self.keys, send=self.lab, clock=lambda: self.now)
        self.port = broker.MediaPort(desk=self.broker.media, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def desk_grant(self, **changes):
        changes.setdefault("job_workflow_ref", DESK)
        changes.setdefault("workflow_ref", DESK)
        return self.grant("desk", **changes)

    def test_a_desk_started_from_the_app_gets_its_ticket_once_for_the_request_the_broker_dispatched(self):
        """docs/desk.md, "Start and stop from the app": the ticket job names the start request; the broker's starter
        must have dispatched it for this business, and it is spent at the first ticket."""
        rid = "dsr_" + "d" * 24
        runs = iter(range(800, 900))
        token = lambda: sign(claims(job_workflow_ref=DESK, workflow_ref=DESK, run_id=str(next(runs))))  # noqa: E731
        body = json.dumps({"purpose": "desk", "desk_request": rid}).encode()
        # no starter on this broker: no ticket for a run that names a request
        self.assertEqual(self.ask(token(), "desk", body)[0], 403)
        self.assertEqual(self.last()["reason"], "bad_desk_request")

        class Starter:
            spent = []

            def offered(self, request_id):
                return False

            def consume(self, business, request_id):
                ok = (business, request_id) == ("example", rid) and request_id not in self.spent
                self.spent.append(request_id)
                return ok

        self.broker.desk_starter = Starter()
        self.assertEqual(self.ask(token(), "desk", body)[0], 200)
        self.assertEqual(self.ask(token(), "desk", body)[0], 403, "once")
        # a request id of another shape, or on another purpose's ticket, is refused
        self.assertEqual(self.ask(token(), "desk", json.dumps({"purpose": "desk", "desk_request": "x"}).encode())[0], 403)
        # a desk run a person started names none, and gets its ticket as before
        self.assertEqual(self.ask(token(), "desk")[0], 200)

    def test_pages_notes_and_documents_are_stored(self):
        grant = self.desk_grant(run_id="700", run_attempt="1")
        for name, kind in (("board.html", "text/html; charset=utf-8"), ("notes.md", "text/markdown; charset=utf-8"),
                           ("deck.pdf", "application/pdf"), ("numbers.csv", "text/csv; charset=utf-8")):
            status, answer = self.call("PUT", f"/v1/media/objects/{name}", grant, b"<p>x</p>", kind)
            self.assertEqual((status, answer["key"]), (200, f"example/700-1/{name}"), name)

    def test_the_desk_reads_back_an_earlier_calls_file(self):
        grant = self.desk_grant(run_id="701", run_attempt="1")
        self.lab.storage_status = 200
        status, body, headers = self.call("GET", "/v1/media/objects/example/650-2/board.html", grant)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        call = self.lab.calls[-1]
        self.assertEqual((call["method"], call["url"]), ("GET", "http://rustfs-svc.rustfs.svc.cluster.local:9000/agent-media/example/650-2/board.html"))
        self.assertEqual(call["headers"]["x-amz-content-sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(self.media_line()["decision"], "read")

    def test_only_its_own_business_and_only_keys_of_the_ports_shape(self):
        grant = self.desk_grant()
        for key in ("other/650-2/board.html", "example/650-2/../x.html", "example/abc/board.html", "example/650-2/board.exe", "example/board.html",
                    "example/650-2/sub/board.html"):
            status, _answer = self.call("GET", "/v1/media/objects/" + key, grant)
            self.assertIn(status, (400, 404), key)
        self.lab.storage_status = 404
        self.assertEqual(self.call("GET", "/v1/media/objects/example/650-2/gone.html", grant), broker.NOT_FOUND)

    def test_the_desk_reads_its_companys_mark_from_the_asset_library(self):
        grant = self.desk_grant()
        mark = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
        self.lab.storage_body = mark
        status, body, headers = self.call("GET", "/v1/media/library/pictures/logo/mark%20512.png", grant)
        self.assertEqual((status, body, headers["Content-Type"]), (200, mark, "image/png"))
        call = self.lab.calls[-1]
        self.assertEqual((call["method"], call["url"]),
                         ("GET", "http://rustfs-svc.rustfs.svc.cluster.local:9000/bromigos-assets/example/pictures/logo/mark%20512.png"),
                         "the library bucket, under the grant's own business, read with its key")
        self.assertEqual(self.media_line()["decision"], "read")

    def test_the_desk_reads_the_librarys_index_to_find_marks(self):
        self.lab.storage_body = b'{"key": "example/pictures/logo.png", "kind": "image"}\n'
        status, body, headers = self.call("GET", "/v1/media/library/index.jsonl", self.desk_grant())
        self.assertEqual((status, headers["Content-Type"]), (200, "application/x-ndjson"))
        self.assertTrue(self.lab.calls[-1]["url"].endswith("/bromigos-assets/example/index.jsonl"))

    def test_the_library_gives_only_an_image_the_store_takes(self):
        grant = self.desk_grant()
        for path in ("pictures/logo.svg", "pictures/../../other/logo.png", "notes.md", "logo.png", "../other/pictures/logo.png"):
            self.assertEqual(self.call("GET", "/v1/media/library/" + path, grant)[0], 400, path)
        self.lab.storage_body = b"\x89PNG\r\n\x1a\n" + b"\0" * (256 * 1024)
        self.assertEqual(self.call("GET", "/v1/media/library/pictures/big.png", grant)[0], 422, "too big")
        self.lab.storage_body = b"\x89PNG\r\n\x1a\n" + b"\0" * 8
        self.assertEqual(self.call("GET", "/v1/media/library/pictures/named.jpg", grant)[0], 422, "a PNG named a JPEG")
        self.lab.storage_status = 404
        self.assertEqual(self.call("GET", "/v1/media/library/pictures/gone.png", grant), broker.NOT_FOUND)
        self.assertEqual(self.call("GET", "/v1/media/library/pictures/logo.png", self.grant("author")), broker.FORBIDDEN, "VECTOR's desk only")
        self.assertEqual(self.call("PUT", "/v1/media/library/pictures/logo.png", grant, b"x", "image/png"), broker.NOT_ALLOWED)

    # docs/desk.md, "The profile's backup": the seat's sign-in files, sealed by the broker, one copy per business.
    def _storage(self):
        kept = {}

        def send(method, url, headers, body, timeout, max_bytes):
            self.lab.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
            if method == "PUT":
                kept[url] = body
                return 200, {}, b""
            return (200, {}, kept[url]) if url in kept else (404, {}, b"")
        self.broker.media.send = send
        return kept

    def test_the_desk_profile_is_kept_sealed_and_given_back(self):
        kept = self._storage()
        bundle = b"Cookies and Local State, a tar" * 40
        status, answer = self.call("PUT", "/v1/media/desk-profile", self.desk_grant(run_id="702"), bundle, "application/octet-stream")
        self.assertEqual((status, answer), (200, {"stored": True, "bytes": len(bundle)}))
        url = "http://rustfs-svc.rustfs.svc.cluster.local:9000/agent-media/example/desk-profile/chrome.sealed"
        self.assertEqual(list(kept), [url], "one copy per business, at a key no other route reaches")
        self.assertNotIn(b"Cookies", kept[url], "ciphertext at rest")
        self.assertTrue(kept[url].startswith(broker.DESK_PROFILE_MAGIC))
        self.assertNotIn("Cookies", json.dumps(self.lines))
        # a later desk run (another grant) gets it back
        status, body, headers = self.call("GET", "/v1/media/desk-profile", self.desk_grant(run_id="703"))
        self.assertEqual((status, body, headers["Content-Type"]), (200, bundle, "application/octet-stream"))
        # the object routes never reach it
        self.assertEqual(self.call("GET", "/v1/media/objects/example/desk-profile/chrome.sealed", self.desk_grant(run_id="704"))[0], 400)

    def test_no_backup_yet_is_a_404_and_a_damaged_or_foreign_copy_is_unreadable(self):
        kept = self._storage()
        grant = self.desk_grant()
        status, answer = self.call("GET", "/v1/media/desk-profile", grant)
        self.assertEqual((status, answer["reason"]), (404, "no_backup"))
        url = "http://rustfs-svc.rustfs.svc.cluster.local:9000/agent-media/example/desk-profile/chrome.sealed"
        # sealed under another business's key (its name bound in): never opens as this one's
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        other = os.path.join(self.keys, "other")
        os.makedirs(other)
        for name, value in (("s3_access_key", "agent-media-other"), ("s3_secret_key", "t" * 40)):
            with open(os.path.join(other, name), "w", encoding="ascii") as handle:
                handle.write(value)
        nonce = b"\0" * 12
        kept[url] = broker.DESK_PROFILE_MAGIC + nonce + AESGCM(self.broker.media.profile_key("other")).encrypt(
            nonce, b"theirs", broker.DESK_PROFILE_MAGIC + b"|other")
        status, answer = self.call("GET", "/v1/media/desk-profile", grant)
        self.assertEqual((status, answer["reason"]), (422, "unreadable"))
        kept[url] = b"plain bytes"
        self.assertEqual(self.call("GET", "/v1/media/desk-profile", grant)[0], 422)

    def test_the_profile_key_is_its_own_file_when_mounted_else_derived(self):
        derived = self.broker.media.profile_key("example")
        self.assertEqual(len(derived), 32)
        self.assertNotIn(derived.hex(), SECRET)
        with open(os.path.join(self.keys, "example", broker.DESK_PROFILE_KEY_FILE), "w", encoding="ascii") as handle:
            handle.write("ab" * 32 + "\n")
        self.assertEqual(self.broker.media.profile_key("example"), bytes.fromhex("ab" * 32))
        with open(os.path.join(self.keys, "example", broker.DESK_PROFILE_KEY_FILE), "w", encoding="ascii") as handle:
            handle.write("too short")
        self.assertIsNone(self.broker.media.profile_key("example"))
        self._storage()
        self.assertEqual(self.call("PUT", "/v1/media/desk-profile", self.desk_grant(run_id="705"), b"x", "application/octet-stream")[0], 503)

    def test_only_the_desk_and_only_put_and_get(self):
        self._storage()
        author = self.grant("author")
        self.assertEqual(self.call("PUT", "/v1/media/desk-profile", author, b"x", "application/octet-stream"), broker.FORBIDDEN)
        self.assertEqual(self.call("GET", "/v1/media/desk-profile", author), broker.FORBIDDEN)
        self.assertEqual(self.call("GET", "/v1/media/desk-profile"), broker.FORBIDDEN, "no grant")
        desk = self.desk_grant(run_id="706")
        self.assertEqual(self.call("POST", "/v1/media/desk-profile", desk, b"x"), broker.NOT_ALLOWED)
        self.assertEqual(self.call("PUT", "/v1/media/desk-profile", desk, b"", "application/octet-stream")[0], 400)
        self.assertEqual(self.port.body_limit("PUT", "/v1/media/desk-profile"), broker.MAX_DESK_PROFILE_BYTES + 1)
        os.remove(os.path.join(self.keys, "example", "s3_secret_key"))
        self.assertEqual(self.call("GET", "/v1/media/desk-profile", desk)[0], 503)

    def test_an_authors_grant_reads_nothing(self):
        grant = self.grant("author")
        self.assertEqual(self.call("GET", "/v1/media/objects/example/650-2/board.html", grant), broker.FORBIDDEN)

    def test_the_read_flag_survives_a_restart(self):
        self.desk_grant()
        snapshot = self.broker.media.grants.snapshot(self.now)
        self.assertEqual([g["reads"] for g in snapshot.values()], [True])
        again = broker.MediaGrants()
        again.restore(json.loads(json.dumps(snapshot)), self.now)
        self.assertTrue(all(g.reads for g in again._grants.values()))


if __name__ == "__main__":
    unittest.main()
