"""Final renders on the lab's GPU, the kit's side (shell/shellmedia/gpurender.py):
a model and a recipe to the broker, a job back, the files when it is done.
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

from shellmedia import MediaError, cli, gpurender  # noqa: E402
from shellmedia.grant import Grant  # noqa: E402

GRANT = Grant("g" * 43, "http://agent-broker.agent-broker.svc.cluster.local:8084", time.time() + 3600)
JOB = "a" * 32
MP4 = b"\x00\x00\x00\x18ftypmp42"
PNG = b"\x89PNG\r\n\x1a\n"


class FakeBroker:
    def __init__(self, waits=2, final=None, take=(202, {"job": JOB, "state": "queued", "position": 1})):
        self.calls = []
        self.waits = waits
        self.take = take
        self.final = final or (200, {"job": JOB, "state": "done", "seconds": 41.5, "result": {"device": "optix", "frames": 120},
                                     "files": [{"name": "turntable.mp4", "bytes": 12}, {"name": "frames-frame_0002.png", "bytes": 8},
                                               {"name": "frames-frame_0001.png", "bytes": 8}]})

    def __call__(self, url, method="GET", body=None, headers=None, timeout=120, retries=True, **_):
        self.calls.append({"url": url, "method": method, "body": body, "headers": dict(headers or {}), "retries": retries})
        if method == "POST":
            return self.take[0], {}, json.dumps(self.take[1]).encode()
        if url.endswith(f"/v1/media/render/{JOB}"):
            if self.waits:
                self.waits -= 1
                return 202, {}, json.dumps({"job": JOB, "state": "queued", "position": 1}).encode()
            return self.final[0], {}, json.dumps(self.final[1]).encode()
        return 200, {}, MP4 if url.endswith(".mp4") else PNG


class Make(unittest.TestCase):
    def model(self, tmp, name="ship.glb", data=b"glTF0000"):
        path = os.path.join(tmp, name)
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def test_asks_once_waits_and_fetches_the_clip_and_first_frame(self):
        lab = FakeBroker()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            wanted = gpurender.recipe("turntable", look="hologram", size="1280x720", frames=120)
            made = gpurender.make(GRANT, self.model(tmp), wanted, out, request=lab, sleep=lambda s: None)
            self.assertEqual(sorted(os.listdir(out)), ["frames-frame_0001.png", "render.json", "turntable.mp4"])
            with open(os.path.join(out, "turntable.mp4"), "rb") as handle:
                self.assertEqual(handle.read(), MP4)
            with open(os.path.join(out, "render.json")) as handle:
                kept = json.load(handle)
        post = lab.calls[0]
        self.assertEqual((post["method"], post["retries"]), ("POST", False), "never a second render by a retry")
        self.assertTrue(post["url"].endswith("/v1/media/render"))
        self.assertEqual(post["headers"]["X-Render-Model"], "ship.glb")
        self.assertEqual(json.loads(post["headers"]["X-Render-Recipe"]), {"kind": "turntable", "look": "hologram", "size": [1280, 720], "frames": 120})
        self.assertEqual(post["body"], b"glTF0000")
        self.assertEqual(post["headers"]["Authorization"], "Bearer " + "g" * 43)
        self.assertEqual((made["job"], made["result"]["device"], kept["recipe"]["kind"]), (JOB, "optix", "turntable"))

    def test_every_frame_when_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            gpurender.make(GRANT, self.model(tmp), gpurender.recipe("turntable"), out, frames=True, request=FakeBroker(waits=0), sleep=lambda s: None)
            self.assertEqual(len([n for n in os.listdir(out) if n.startswith("frames-")]), 2)

    def test_refusals_and_failures_say_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            with self.assertRaisesRegex(MediaError, "no media grant"):
                gpurender.make(None, self.model(tmp), {"kind": "still"}, out)
            with self.assertRaisesRegex(MediaError, "a model is one of"):
                gpurender.make(GRANT, self.model(tmp, "scene.gltf"), {"kind": "still"}, out)
            with self.assertRaisesRegex(MediaError, "no such file"):
                gpurender.make(GRANT, os.path.join(tmp, "missing.glb"), {"kind": "still"}, out)
            with self.assertRaisesRegex(MediaError, "unknown recipe keys"):
                gpurender.make(GRANT, self.model(tmp), {"kind": "still"}, out, request=FakeBroker(take=(400, {"error": "unknown recipe keys: x"})))
            with self.assertRaisesRegex(MediaError, "Cycles finds no GPU"):
                gpurender.make(GRANT, self.model(tmp), {"kind": "still"}, out, sleep=lambda s: None,
                               request=FakeBroker(final=(200, {"job": JOB, "state": "failed", "error": "the render failed: Cycles finds no GPU"})))
            clock = iter(range(0, 100000, 1000))
            with self.assertRaisesRegex(MediaError, "not done after 3600 s"):
                gpurender.make(GRANT, self.model(tmp), {"kind": "still"}, out, request=FakeBroker(waits=999), sleep=lambda s: None, clock=lambda: next(clock))
            with self.assertRaisesRegex(MediaError, "WIDTHxHEIGHT"):
                gpurender.recipe("still", size="big")


class Command(unittest.TestCase):
    def test_the_command_builds_the_recipe(self):
        seen = {}

        def fake(grant, model, wanted, out, frames=False, wait=0):
            seen.update(model=model, wanted=wanted, out=out, frames=frames)
            return {"job": JOB, "files": ["still.png", "still.json"], "seconds": 3.0, "result": {"device": "optix", "model": {"faces": 12}}}

        with mock.patch("builtins.print"), mock.patch.object(gpurender, "make", side_effect=fake):
            self.assertEqual(cli.main(["gpu-render", "still", "ship.glb", "--look", "clay", "--size", "2048x2048", "--samples", "256", "-o", "out"]), 0)
        self.assertEqual(seen["wanted"], {"kind": "still", "look": "clay", "size": [2048, 2048], "samples": 256})
        self.assertEqual((seen["model"], seen["out"], seen["frames"]), ("ship.glb", "out", False))


if __name__ == "__main__":
    unittest.main()
