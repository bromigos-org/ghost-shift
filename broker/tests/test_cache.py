"""The sandbox caches' store (broker/cache.py; docs/caches.md): only a job of
the business's cache.yml, by its identity token, asks whether a cache exists,
gets a signed upload of one archive, and commits its manifest. Nothing here
touches the network: the object storage is a fake.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import cache  # noqa: E402
import test_broker  # noqa: E402
from test_broker import REPO, Case, claims, sign  # noqa: E402

CACHE = f"{REPO}/.github/workflows/cache.yml@refs/heads/main"
KEY = "a" * 64
SHA = "b" * 64
CONFIG = {"endpoint": "http://rustfs-svc.rustfs.svc.cluster.local:9000", "region": "us-east-1",
          "businesses": {"example": {"bucket": "sandbox-cache-example", "max_bytes": 1024 * 1024}}}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def cache_claims(**changes) -> dict:
    base = {"sub": f"repo:{REPO}:environment:agents", "workflow": "Caches", "event_name": "workflow_dispatch", "workflow_ref": CACHE,
            "job_workflow_ref": CACHE, "environment": "agents", "run_id": "777001"}
    base.update(changes)
    return claims(**base)


class FakeStore:
    """The object storage: objects by path, and every call seen."""

    def __init__(self):
        self.objects = {}
        self.calls = []
        self.down = False

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        if self.down:
            raise OSError("refused")
        path = urllib.parse.urlsplit(url).path
        if method == "HEAD":
            if path in self.objects:
                return 200, {"content-length": str(len(self.objects[path]))}
            return 404, {}
        if method == "PUT":
            self.objects[path] = body
            return 200, {}
        raise AssertionError(method)


def manifest(**changes) -> dict:
    base = {"schema": 1, "repo": "app", "ecosystem": "go", "arch": "amd64", "key": KEY, "sha256": SHA, "bytes": 10, "unpacked_bytes": 40,
            "files": 3, "commit": "c" * 40, "toolchain": "go1.25.4", "cold_seconds": 61, "cold_bytes": 52_000_000, "built_at": 1_800_000_000}
    base.update(changes)
    return base


class Caches(Case):
    def setUp(self):
        super().setUp()
        keys = os.path.join(self.dir.name, "cache-keys", "example")
        os.makedirs(keys)
        for name, value in (("s3_access_key", "sandbox-cache-example-writer"), ("s3_secret_key", "s" * 64)):
            with open(os.path.join(keys, name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.store_ = FakeStore()
        config = cache.parse_cache_config(json.dumps(CONFIG), {"example", "empty"})
        self.broker.cache = cache.CacheDesk(config, os.path.dirname(keys), send=self.store_, sign=broker.sigv4_headers, clock=lambda: self.now)

    def post(self, what, data, token=None):
        headers = {"authorization": f"Bearer {token if token is not None else sign(cache_claims())}"}
        return self.broker.handle("POST", f"/v1/cache/{what}", headers, "192.0.2.60", json.dumps(data).encode())

    def where(self, **changes):
        base = {"repo": "app", "ecosystem": "go", "arch": "amd64", "key": KEY}
        base.update(changes)
        return base

    def test_only_cache_yml_by_its_identity_asks(self):
        self.assertEqual(self.post("status", self.where())[0], 200)
        for other in (claims(), cache_claims(environment="agent-account-1"), cache_claims(event_name="schedule"),
                      cache_claims(job_workflow_ref=CACHE.replace("cache.yml", "work.yml"), workflow_ref=CACHE.replace("cache.yml", "work.yml")),
                      cache_claims(runner_environment="github-hosted"), cache_claims(job_workflow_ref=CACHE.replace("main", "feature"))):
            self.assertEqual(self.post("status", self.where(), token=sign(other))[0], 403, other.get("environment"))
        self.assertEqual(self.broker.handle("POST", "/v1/cache/status", {}, "192.0.2.60", b"{}")[0], 403)
        self.assertEqual(self.broker.handle("GET", "/v1/cache/status", {}, "192.0.2.60", b"")[0], 405)

    def test_a_request_names_one_object_exactly(self):
        for bad in (self.where(repo="../x"), self.where(repo=".."), self.where(ecosystem="npm"), self.where(arch="x86"), self.where(key="A" * 64),
                    self.where(key="a" * 63), {**self.where(), "extra": 1}):
            self.assertEqual(self.post("status", bad)[0], 400, bad)

    def test_an_upload_is_one_signed_put_of_the_named_archive_for_fifteen_minutes(self):
        status, answer = self.post("upload", {**self.where(), "sha256": SHA, "bytes": 10})
        self.assertEqual(status, 200, answer)
        url = urllib.parse.urlsplit(answer["url"])
        self.assertEqual(url.path, f"/sandbox-cache-example/app/go/amd64/{KEY}/{SHA}.tar.zst")
        query = dict(urllib.parse.parse_qsl(url.query))
        self.assertEqual((query["X-Amz-Expires"], query["X-Amz-SignedHeaders"]), ("900", "host"))
        self.assertTrue(query["X-Amz-Credential"].startswith("sandbox-cache-example-writer/"))
        self.assertNotIn("s" * 64, answer["url"], "never the secret")
        # Too large, or a hash that is no hash: refused.
        self.assertEqual(self.post("upload", {**self.where(), "sha256": SHA, "bytes": 1024 * 1024 + 1})[0], 400)
        self.assertEqual(self.post("upload", {**self.where(), "sha256": "x", "bytes": 10})[0], 400)

    def test_a_key_with_a_manifest_is_closed(self):
        self.store_.objects[f"/sandbox-cache-example/app/go/amd64/{KEY}/manifest.json"] = b"{}"
        self.assertEqual(self.post("status", self.where())[1], {"exists": True})
        self.assertEqual(self.post("upload", {**self.where(), "sha256": SHA, "bytes": 10})[0], 409)
        self.store_.objects[f"/sandbox-cache-example/app/go/amd64/{KEY}/{SHA}.tar.zst"] = b"0123456789"
        self.assertEqual(self.post("commit", manifest()), (409, {"error": "exists"}))

    def test_the_manifest_is_written_once_the_archive_is_there_at_its_size(self):
        self.assertEqual(self.post("commit", manifest()), (409, {"error": "no_archive"}))
        self.store_.objects[f"/sandbox-cache-example/app/go/amd64/{KEY}/{SHA}.tar.zst"] = b"012345678"
        self.assertEqual(self.post("commit", manifest()), (409, {"error": "wrong_size"}))
        self.store_.objects[f"/sandbox-cache-example/app/go/amd64/{KEY}/{SHA}.tar.zst"] = b"0123456789"
        self.assertEqual(self.post("commit", manifest()), (200, {"status": "committed"}))
        written = json.loads(self.store_.objects[f"/sandbox-cache-example/app/go/amd64/{KEY}/manifest.json"])
        self.assertEqual(written, manifest())
        put = [c for c in self.store_.calls if c[0] == "PUT"][-1]
        self.assertTrue(put[2]["authorization"].startswith("AWS4-HMAC-SHA256 Credential=sandbox-cache-example-writer/"))
        for bad in (manifest(schema=2), manifest(commit="x"), manifest(bytes=0), manifest(files=True), manifest(toolchain="go 1"),
                    manifest(bytes=1024 * 1024 + 1)):
            self.assertEqual(self.post("commit", bad)[0], 400, bad)

    def test_no_store_and_no_keys_are_unavailable_never_a_pass(self):
        self.store_.down = True
        self.assertEqual(self.post("status", self.where())[0], 503)
        self.store_.down = False
        os.remove(os.path.join(self.dir.name, "cache-keys", "example", "s3_secret_key"))
        self.assertEqual(self.post("upload", {**self.where(), "sha256": SHA, "bytes": 10})[0], 503)

    def test_a_business_without_a_cache_is_refused_and_no_config_is_no_route(self):
        self.broker.cache = cache.CacheDesk(cache.parse_cache_config(json.dumps({**CONFIG, "businesses": {"empty": {"bucket": "sandbox-cache-empty"}}}),
                                                                     {"example", "empty"}), "", send=self.store_, sign=broker.sigv4_headers)
        self.assertEqual(self.post("status", self.where())[0], 403)
        self.broker.cache = cache.CacheDesk()
        self.assertEqual(self.post("status", self.where())[0], 404)

    def test_the_configuration_is_read_strictly(self):
        for bad in ({**CONFIG, "endpoint": "https://s3.example.com"}, {**CONFIG, "endpoint": "http://u:p@rustfs:9000"},
                    {**CONFIG, "businesses": {"example": {"bucket": "sandbox-cache-empty"}}},
                    {**CONFIG, "businesses": {"stranger": {"bucket": "sandbox-cache-stranger"}}}, {**CONFIG, "extra": 1}):
            with self.assertRaises(cache.CacheConfigError, msg=bad):
                cache.parse_cache_config(json.dumps(bad), {"example", "empty"})

    def test_no_line_holds_a_key_or_a_url(self):
        self.post("upload", {**self.where(), "sha256": SHA, "bytes": 10})
        text = json.dumps(self.lines)
        self.assertNotIn("s" * 64, text)
        self.assertNotIn("X-Amz-Signature", text)


if __name__ == "__main__":
    unittest.main()
