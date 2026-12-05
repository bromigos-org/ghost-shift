"""Pictures made on the lab's painter, the kit's side (shell/shellmedia/paint.py):
words, a size and a seed to the broker, a job back, the PNG when it is ready.
Standard library only; the broker is a fake.

    python3 -m unittest discover -s shell/tests
"""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shellmedia import MediaError, cli, paint  # noqa: E402
from shellmedia.grant import Grant  # noqa: E402

GRANT = Grant("g" * 43, "http://agent-broker.agent-broker.svc.cluster.local:8084", time.time() + 3600)
JOB = "0f8b9a52-6a3e-4c2b-9d1e-2b7c4a5e6f70"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class FakeBroker:
    def __init__(self, waits=2, final=(200, PNG)):
        self.calls = []
        self.waits = waits
        self.final = final

    def __call__(self, url, method="GET", body=None, headers=None, timeout=120, retries=True, **_):
        self.calls.append({"url": url, "method": method, "body": body, "headers": dict(headers or {}), "retries": retries})
        if method == "POST":
            return 202, {}, json.dumps({"job": JOB, "size": "landscape", "seed": 99}).encode()
        if self.waits:
            self.waits -= 1
            return 202, {}, json.dumps({"job": JOB, "state": "waiting"}).encode()
        status, raw = self.final
        return status, {}, raw


class Make(unittest.TestCase):
    def test_asks_once_waits_and_writes_the_png_with_its_provenance(self):
        lab = FakeBroker()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "art.png")
            made = paint.make(GRANT, "  a lighthouse\nat dusk ", out, size="landscape", request=lab, sleep=lambda s: None)
            with open(out, "rb") as handle:
                self.assertEqual(handle.read(), PNG)
            with open(out + ".json") as handle:
                self.assertEqual(json.load(handle), made)
        self.assertEqual((made["prompt"], made["seed"], made["job"], made["size"]), ("a lighthouse at dusk", 99, JOB, "landscape"))
        post = lab.calls[0]
        self.assertEqual((post["url"], post["retries"]), (GRANT.url + "/v1/media/image", False), "a POST is never retried: it would queue twice")
        self.assertEqual(json.loads(post["body"]), {"prompt": "a lighthouse at dusk", "size": "landscape"})
        self.assertEqual(post["headers"]["Authorization"], "Bearer " + "g" * 43)
        self.assertEqual([c["url"] for c in lab.calls[1:]], [f"{GRANT.url}/v1/media/image/{JOB}"] * 3)

    def test_refusals_and_waiting_too_long(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "art.png")
            for grant, prompt, size in ((None, "x", "square"), (GRANT, "", "square"), (GRANT, "x" * 1501, "square"), (GRANT, "x", "huge"),
                                        (Grant("g" * 43, GRANT.url, time.time() - 1), "x", "square")):
                with self.assertRaises(MediaError):
                    paint.make(grant, prompt, out, size=size, request=FakeBroker(), sleep=lambda s: None)
            with self.assertRaisesRegex(MediaError, "could not be made"):
                paint.make(GRANT, "x", out, request=FakeBroker(final=(502, b'{"error": "the painter could not make this picture"}')), sleep=lambda s: None)
            with self.assertRaisesRegex(MediaError, "not a PNG"):
                paint.make(GRANT, "x", out, request=FakeBroker(final=(200, b"<html>")), sleep=lambda s: None)
            clock = iter(range(0, 10000, 400))
            with self.assertRaisesRegex(MediaError, "not ready after 900 s"):
                paint.make(GRANT, "x", out, request=FakeBroker(waits=99), sleep=lambda s: None, clock=lambda: next(clock))
            self.assertFalse(os.path.exists(out))


class Command(unittest.TestCase):
    def test_stored_as_this_runs_art_with_its_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, store = os.path.join(tmp, "agent-out"), os.path.join(tmp, "store")
            env = {"SHELL_MEDIA_STORE": "local", "SHELL_MEDIA_STORE_DIR": store, "AGENT_OUT": out}

            def fake(grant, prompt, path, **_):
                with open(path, "wb") as handle:
                    handle.write(PNG)
                with open(path + ".json", "w") as handle:
                    json.dump({"prompt": prompt, "seed": 1}, handle)
                return {"prompt": prompt, "seed": 1}

            with mock.patch.dict(os.environ, env), mock.patch("builtins.print"), mock.patch.object(paint, "make", side_effect=fake):
                self.assertEqual(cli.main(["paint", "A Dossier header: a quiet harbour", "--store", "-o", os.path.join(tmp, "a.png")]), 0)
                self.assertEqual(cli.main(["paint", "An emoji: a ghost waving", "--store", "-o", os.path.join(tmp, "b.png")]), 0)
                self.assertEqual(cli.main(["paint", "Not kept", "-o", os.path.join(tmp, "c.png")]), 0)
            with open(os.path.join(out, "media.json")) as handle:
                items = json.load(handle)["items"]
        self.assertEqual([(i["name"], i["kind"], i.get("caption")) for i in items],
                         [("art-1.png", "image", "A Dossier header: a quiet harbour"), ("art-1.json", "file", None),
                          ("art-2.png", "image", "An emoji: a ghost waving"), ("art-2.json", "file", None)])


if __name__ == "__main__":
    unittest.main()
