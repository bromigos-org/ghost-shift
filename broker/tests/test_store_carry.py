"""A clip carried into the business's company storage (`via: carry` with
`to: {"store": ...}`; actrules.parse_store_carry, acts.ActDesk._store;
docs/tools.md, "A carried file"): a clip the studio made goes into
`<business>/<run>-<attempt>/<name>.mp4` with a poster `<name>.jpg`, the
keys a page's clip takes, and its signed address never leaves the broker.
A stand-in studio, fetch and storage; the poster is real (ffmpeg) where
the machine has it.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sessions"))

import actrules  # noqa: E402
import admin  # noqa: E402
import test_act_rules as R  # noqa: E402

STORE = {
    "name": "store_clip", "via": "carry", "connection": "studio",
    "from": {"act": "job_status", "id_field": "job_id", "url": "asset.signed_url", "host": "storage.googleapis.com", "bucket": R.BUCKET,
             "made_by": ["make_video"], "ready": ["done"]},
    "to": {"store": "name"},
}
CLIP = b"\x00\x00\x00\x18ftypmp42" + b"clip-bytes" * 100
POSTER = b"\xff\xd8\xff" + b"poster"


def config() -> dict:
    data = R.config()
    data["businesses"]["example"]["acts"].append(copy.deepcopy(STORE))
    for budget in data["businesses"]["example"].get("budgets", {}).values():
        budget["amount"] = 100000
    return data


class Store(R.Rules):
    def setUp(self):
        super().setUp()
        self.desk = self.make(config())
        self.stored, self.fetched = {}, []

        def fetch(url, path, timeout=None):
            self.fetched.append(url)
            with open(path, "wb") as handle:
                handle.write(CLIP)
            return ""

        def store(business, key, body):
            self.stored[(business, key)] = body
            return ""

        self.desk.fetch_clip, self.desk.store = fetch, store
        self.desk.poster_of = lambda ffmpeg, path: (POSTER, "")

    def test_a_clip_and_its_poster_go_into_company_storage_under_the_run(self):
        job = self.made_video("v1")
        result = self.one("store_clip", {"job_id": job, "name": "trial-a"}, "s1", who="ghost/4242.2")
        self.assertEqual(result["result"], "made", result)
        stored = result["stored"]
        self.assertEqual((stored["video"], stored["poster"], stored["bytes"]), ("example/4242-2/trial-a.mp4", "example/4242-2/trial-a.jpg", len(CLIP)))
        self.assertEqual(self.stored, {("example", "example/4242-2/trial-a.mp4"): CLIP, ("example", "example/4242-2/trial-a.jpg"): POSTER})
        self.assertEqual(result["made"], {"id": "example/4242-2/trial-a.mp4", "link": None, "status": "stored"})
        self.assertEqual(self.fetched, [R.SIGNED])
        import pages
        self.assertTrue(pages.VIDEO_KEY_RE.fullmatch(stored["video"]) and pages.PICTURE_KEY_RE.fullmatch(stored["poster"]),
                        "the keys a page's clip widget takes")
        seen = json.dumps(result) + self.ledger_text() + json.dumps(self.lines) + json.dumps(self.desk.catalog("example"))
        for part in R.SECRET_PARTS:
            self.assertNotIn(part, seen)
        scheduled = self.one("store_clip", {"job_id": job, "name": "baseline"}, "s2", who="schedule/trials/77")
        self.assertEqual(scheduled["stored"]["video"], "example/77-1/baseline.mp4", "a schedule's run, attempt 1")

    def test_what_cannot_be_stored_is_a_failure_released(self):
        self.assertEqual(self.one("store_clip", {"job_id": "9001", "name": "x"}, "s1", who="ghost/1.1")["why"], "store:not_ours")
        job = self.made_video("v1")
        self.assertEqual(self.one("store_clip", {"job_id": job, "name": "Bad Name"}, "s2", who="ghost/1.1")["why"], "store:bad_name_or_run")
        self.assertEqual(self.one("store_clip", {"job_id": job, "name": "x"}, "s3", who="lead")["why"], "store:bad_name_or_run")
        self.studio.signed = R.SIGNED.replace(R.BUCKET, "someone-elses-bucket")
        self.assertEqual(self.one("store_clip", {"job_id": job, "name": "x"}, "s4", who="ghost/1.1")["why"], "store:bad_source")
        self.studio.signed = R.SIGNED
        self.desk.poster_of = lambda ffmpeg, path: (None, "poster:not_a_clip")
        self.assertEqual(self.one("store_clip", {"job_id": job, "name": "x"}, "s5", who="ghost/1.1")["why"], "store:poster:not_a_clip")
        self.desk.poster_of = lambda ffmpeg, path: (POSTER, "")
        self.desk.store = lambda business, key, body: "storage_503"
        self.assertEqual(self.one("store_clip", {"job_id": job, "name": "x"}, "s6", who="ghost/1.1")["why"], "store:storage_503")
        self.desk.store = None
        self.assertEqual(self.one("store_clip", {"job_id": job, "name": "x"}, "s7", who="ghost/1.1")["why"],
                         "store:company storage is off for this business")
        self.desk.store = lambda business, key, body: self.stored.__setitem__(key, body) or ""
        self.assertEqual(self.one("store_clip", {"job_id": job, "name": "x"}, "s6", who="ghost/1.1")["result"], "made", "released: asked again")

    def test_the_configuration_is_strict(self):
        for change in ({"to": {"store": "name", "tool": "upload"}}, {"to": {"store": "job_id"}}, {"to": {"store": "Not A Field!"}},
                       {"from": {**STORE["from"], "host": "evil.example"}}, {"connection": "nowhere"}, {"answer": {}}):
            data = R.config()
            data["businesses"]["example"]["acts"].append({**copy.deepcopy(STORE), **change})
            with self.assertRaises(admin.AdminConfigError, msg=str(change)[:80]):
                self.make(data)


for _name in dir(R.Rules):
    if _name.startswith("test_") and _name not in Store.__dict__:
        setattr(Store, _name, None)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Poster(unittest.TestCase):
    def test_a_poster_from_a_real_clip_and_none_from_junk(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = os.path.join(folder, "clip.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=1280x720:d=2:r=24", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            clip], check=True)
            poster, why = actrules.poster_of(shutil.which("ffmpeg"), clip)
            self.assertEqual(why, "")
            self.assertTrue(poster.startswith(b"\xff\xd8\xff"))
            with open(os.path.join(folder, "junk"), "wb") as handle:
                handle.write(b"junk")
            self.assertEqual(actrules.poster_of(shutil.which("ffmpeg"), os.path.join(folder, "junk")), (None, "poster:not_a_clip"))


class StorageOff(Store):
    def test_storage_off_still_starts_and_answers_in_plain_words_before_reading_anything(self):
        import broker
        import test_media
        # Media storage off for the business (no media configuration for it, or no writer key mounted): the
        # configuration with the act loads, and the act is refused at call time, before any read or fetch.
        with tempfile.TemporaryDirectory() as keys:
            for config in (None, broker.parse_media_config(json.dumps(test_media.MEDIA), test_media.BUSINESSES)):
                media = broker.MediaDesk(config, keys)
                self.desk.store, self.desk.storage_off = media.store_object, media.storage_off
                job = self.made_video(f"v-{bool(config)}")
                reads = len(self.studio.calls) if hasattr(self.studio, "calls") else None
                result = self.one("store_clip", {"job_id": job, "name": "x"}, f"off-{bool(config)}", who="ghost/1.1")
                self.assertEqual((result["result"], result["why"]), ("failed", "store:company storage is off for this business"))
                self.assertEqual(self.fetched, [], "nothing fetched")
                if reads is not None:
                    self.assertEqual(len(self.studio.calls), reads, "nothing read")


for _name in dir(Store):
    if _name.startswith("test_") and _name not in StorageOff.__dict__:
        setattr(StorageOff, _name, None)


class Storage(unittest.TestCase):
    def test_the_media_desk_stores_with_the_business_s_key_under_its_own_folder(self):
        import broker
        import test_media
        sent = []
        with tempfile.TemporaryDirectory() as keys:
            os.makedirs(os.path.join(keys, "example"))
            for name, value in zip(broker.MEDIA_KEY_FILES, (test_media.ACCESS, test_media.SECRET)):
                with open(os.path.join(keys, "example", name), "w") as handle:
                    handle.write(value)
            config = broker.parse_media_config(json.dumps(test_media.MEDIA), test_media.BUSINESSES)
            desk = broker.MediaDesk(config, keys, send=lambda method, url, headers, body, timeout, most: sent.append((method, url, headers)) or (200, {}, b""))
            self.assertEqual(desk.store_object("example", "example/1-1/clip.mp4", CLIP, now=1.8e9), "")
            method, url, headers = sent[0]
            self.assertEqual((method, url, headers["content-type"]),
                             ("PUT", "http://rustfs-svc.rustfs.svc.cluster.local:9000/agent-media/example/1-1/clip.mp4", "video/mp4"))
            self.assertTrue(re.match(rf"AWS4-HMAC-SHA256 Credential={test_media.ACCESS}/", headers["authorization"]))
            self.assertEqual(desk.store_object("example", "other/1-1/clip.mp4", CLIP), "bad_key", "only under its own folder")
            self.assertEqual(desk.store_object("example", "example/1-1/clip.exe", CLIP), "bad_key")
            self.assertEqual(desk.store_object("nobody", "nobody/1-1/clip.mp4", CLIP), "no_storage")


if __name__ == "__main__":
    unittest.main()
