"""Edits, clips and the cast judge, the kit's side (shell/shellmedia/labchange.py,
docs/media.md "Edits, clips and the judge"). Standard library only.

The broker here is a stand-in. The broker on the default branch does not
serve POST /v1/media/edit, /animate or /judge yet: its media port answers
404 "not found" to any path it does not know, before the grant is read
(broker/broker.py `MediaPort.handle`, the final `return NOT_FOUND`), so a
broker that serves them is a later change (docs/media.md, "Edits, clips and
the judge"). `NotServedYet` holds the kit to that real answer. Where the
broker does have the rule today, the stand-in refuses as it does, and says
where the rule is defined:

- PUT /v1/media/objects/<name> (broker/broker.py `MediaPort.put_object`,
  `MEDIA_TYPES`, `_MEDIA_NAME_RE`): a name of the broker's shape with a known
  extension, a Content-Type that is exactly that extension's, a body of 1
  byte to 48 MiB (413 over), at most 40 files and 512 MiB a run (413).
- Words, seed and the picture count (broker/broker.py `MediaPort.paint`, the
  rules /v1/media/image applies today): exactly the known keys, words of 1 to
  1500 characters with no control character, the real likeness filter
  (broker/likeness.py, imported here, not copied), a seed from 0 to
  4294967295 that is not a boolean, at most 12 pictures a run (429).
- GET /v1/media/image/<job>: 404 for a job this run did not queue
  (`MediaPort.painted`).
- Anything without the grant is 403 "forbidden" (`FORBIDDEN`).

What only the new routes add follows docs/media.md's contract for them: a
whole 1 to 5 seconds and landscape or portrait for a clip, 24 verdicts a run
(429), a provenance record's key in every answer, and a picture this run
stored that is at most 16 MiB and decodes. The painter's ComfyUI decodes an
input picture when its LoadImage node opens it (ComfyUI nodes.py,
`LoadImage.load_image`, PIL's `Image.open`), so the stand-in decodes a
stored PNG too, every chunk's CRC and the zlib stream of its pixels, and
refuses one that does not; a WebP is checked as a RIFF file of the length it
declares with a VP8, VP8L or VP8X chunk; a JPEG by its start and end markers.

    python3 -m unittest discover -s shell/tests -p test_edit_animate_judge.py
"""

import hashlib
import importlib.util
import io
import json
import os
import re
import struct
import sys
import tempfile
import time
import unittest
import urllib.parse
import zlib
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shellmedia import MediaError, cli, labchange  # noqa: E402
from shellmedia.grant import Grant  # noqa: E402

# The broker's own likeness filter (standard library only), loaded by its path so no other broker module is importable here.
_SPEC = importlib.util.spec_from_file_location(
    "broker_likeness", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "broker", "likeness.py"))
likeness = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(likeness)

GRANT = Grant("g" * 43, "http://agent-broker.agent-broker.svc.cluster.local:8084", time.time() + 3600)
JOB = "0f8b9a52-6a3e-4c2b-9d1e-2b7c4a5e6f70"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


# A real 2x2 RGB PNG: it decodes (filter byte 0 and 6 bytes a row, twice).
PNG = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
       + _chunk(b"IDAT", zlib.compress(b"\x00" + b"\x10\xe0\xff" * 2 + b"\x00" + b"\x00\x40\x80" * 2)) + _chunk(b"IEND", b""))
# A PNG whose signature is right but whose pixels are not there: what a corrupt upload looks like.
CORRUPT_PNG = PNG[:33] + _chunk(b"IDAT", b"not zlib at all") + _chunk(b"IEND", b"")
WEBP = b"RIFF" + struct.pack("<I", 4 + 8 + 24) + b"WEBPVP8X" + struct.pack("<I", 24) + b"\x00" * 24


def decodes_png(body: bytes) -> bool:
    """Every chunk's CRC holds and the IDAT stream inflates to the rows IHDR declares (8-bit RGB or RGBA)."""
    if not body.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    at, pixels, size = 8, b"", None
    while at + 12 <= len(body):
        length, kind = struct.unpack(">I4s", body[at:at + 8])
        data, crc = body[at + 8:at + 8 + length], body[at + 8 + length:at + 12 + length]
        if len(data) != length or len(crc) != 4 or zlib.crc32(kind + data) & 0xFFFFFFFF != struct.unpack(">I", crc)[0]:
            return False
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", data[:10])
            channels = {2: 3, 6: 4}.get(colour)
            if depth != 8 or not channels or not width or not height:
                return False
            size = height * (1 + width * channels)
        elif kind == b"IDAT":
            pixels += data
        elif kind == b"IEND":
            try:
                return size is not None and len(zlib.decompress(pixels)) == size and at + 12 == len(body)
            except zlib.error:
                return False
        at += 12 + length
    return False


class StandInBroker:
    """The broker's media port as the kit sees it, refusing as the broker does
    (the module's docstring says where each rule is defined)."""

    NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){0,2}")  # broker.py _MEDIA_NAME_RE
    TYPES = {"mp4": "video/mp4", "webm": "video/webm", "gif": "image/gif", "webp": "image/webp", "png": "image/png", "jpg": "image/jpeg",
             "jpeg": "image/jpeg", "wav": "audio/wav", "srt": "application/x-subrip", "vtt": "text/vtt", "txt": "text/plain; charset=utf-8",
             "json": "application/json"}  # broker.py MEDIA_TYPES, the kinds the kit stores among them
    PICTURES = ("png", "jpg", "jpeg", "webp")  # docs/media.md: a PNG, JPEG or WebP
    MAX_OBJECT_BYTES, MAX_OBJECTS, MAX_GRANT_BYTES = 48 * 1024 * 1024, 40, 512 * 1024 * 1024
    MAX_PROMPT, MAX_PAINTS, MAX_JUDGES = 1500, 12, 24
    MAX_PICTURE_BYTES = 16 * 1024 * 1024  # docs/media.md: at most 16 MiB of a stored picture
    CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # broker.py _CONTROL_RE

    def __init__(self, stored=("art-1.png",), waits=1, made=None, verdict=None, serves=True):
        self.calls = []
        self.stored = {name: PNG for name in stored}  # name -> the bytes stored
        self.waits = waits
        self.made = made
        self.jobs = {}
        self.judges = 0
        self.serves = serves  # False: today's broker, which has no such routes
        self.verdict = verdict or {"verdict": "keep", "keep_at": 7, "judges": [
            {"model": "qwen3-vl-32b", "scores": {"style": 8, "identity": 9, "quality": 8}, "why": "Same palette."}]}

    @staticmethod
    def refuse(status, error):
        return status, {}, json.dumps({"error": error}).encode()

    def words(self, value):
        prompt = " ".join(value.split()) if isinstance(value, str) else ""
        if not prompt or len(prompt) > self.MAX_PROMPT or self.CONTROL_RE.search(prompt):
            return None, self.refuse(400, f"a prompt of 1 to {self.MAX_PROMPT} characters")
        why = likeness.refusal(prompt)
        return (None, self.refuse(400, why)) if why else (prompt, None)

    def picture(self, name):
        """None for a picture the broker would read back and send on, else its refusal (MediaPort._stored_picture)."""
        if not (isinstance(name, str) and self.NAME_RE.fullmatch(name) and "." in name and name.rsplit(".", 1)[-1] in self.PICTURES
                and name in self.stored):
            return self.refuse(400, "a PNG, JPEG or WebP this run stored, by its name")
        body = self.stored[name]
        if len(body) > self.MAX_PICTURE_BYTES:
            return self.refuse(400, "a picture of at most 16 MiB")
        webp = (body[:4] == b"RIFF" and body[8:12] == b"WEBP" and struct.unpack("<I", body[4:8])[0] + 8 == len(body)
                and body[12:16] in (b"VP8 ", b"VP8L", b"VP8X"))
        jpeg = body.startswith(b"\xff\xd8\xff") and body.endswith(b"\xff\xd9")
        if not (decodes_png(body) or webp or jpeg):
            return self.refuse(400, "the stored file is not a PNG, JPEG or WebP that decodes")
        return None

    def put(self, name, headers, body):
        if not self.NAME_RE.fullmatch(name) or "." not in name or name.rsplit(".", 1)[-1] not in self.TYPES:
            return self.refuse(400, "a name of lower-case letters, digits, dash and underscore with a known extension")
        kind = self.TYPES[name.rsplit(".", 1)[-1]]
        if headers.get("Content-Type") != kind:
            return self.refuse(400, f"Content-Type must be {kind} for this name")
        if len(body) > self.MAX_OBJECT_BYTES:
            return self.refuse(413, "too large")
        if not body:
            return self.refuse(400, "an empty file")
        objects = {**self.stored, name: body}
        if len(objects) > self.MAX_OBJECTS or sum(map(len, objects.values())) > self.MAX_GRANT_BYTES:
            return self.refuse(413, f"this run may store {self.MAX_OBJECTS} files and 512 MiB at most")
        self.stored = objects
        return 200, {}, json.dumps({"key": f"example/1-1/{name}", "bucket": "agent-media", "bytes": len(body),
                                    "sha256": hashlib.sha256(body).hexdigest()}).encode()

    def change(self, route, data):
        clip = route == "animate"
        known = {"picture", "prompt", "seed"} | ({"seconds", "size"} if clip else set())
        if not isinstance(data, dict) or not {"picture", "prompt"} <= set(data) or set(data) - known or (clip and "seconds" not in data):
            return self.refuse(400, "a JSON object with picture and prompt, and nothing else")
        _prompt, refused = self.words(data["prompt"])
        if refused:
            return refused
        seconds, size = data.get("seconds"), data.get("size", "landscape")
        if clip and (not isinstance(seconds, int) or isinstance(seconds, bool) or not 1 <= seconds <= 5):
            return self.refuse(400, "a clip is a whole 1 to 5 seconds")
        if clip and size not in ("landscape", "portrait"):
            return self.refuse(400, "unknown size")
        seed = data.get("seed", 99)
        if not isinstance(seed, int) or isinstance(seed, bool) or not 0 <= seed < 1 << 32:
            return self.refuse(400, "a seed is a whole number from 0 to 4294967295")
        if len(self.jobs) >= self.MAX_PAINTS:  # counted before the picture is read back, as MediaPort.change does
            return self.refuse(429, "this run may ask for 12 pictures, edits and clips at most")
        refused = self.picture(data["picture"])
        if refused:
            return refused
        job = JOB if not self.jobs else JOB[:-4] + f"{len(self.jobs) + 1:04d}"  # each job its own id, as ComfyUI's prompt_id
        self.jobs[job] = route
        answer = {"job": job, "seed": seed}
        if clip:
            answer.update(seconds=seconds, size=size)
        answer["provenance"] = f"example/1-1/{route}-{job}.json"  # the broker's own record beside the run's files
        return 202, {}, json.dumps(answer).encode()

    def judged(self, data):
        if not isinstance(data, dict) or not {"candidate", "reference"} <= set(data) or set(data) - {"candidate", "reference", "prompt"}:
            return self.refuse(400, "a JSON object with candidate and reference, and nothing else")
        if "prompt" in data:
            _prompt, refused = self.words(data["prompt"])
            if refused:
                return refused
        refused = self.picture(data["reference"]) or self.picture(data["candidate"])
        if refused:
            return refused
        if self.judges >= self.MAX_JUDGES:
            return self.refuse(429, "this run may ask the judge 24 times at most")
        self.judges += 1
        return 200, {}, json.dumps({**self.verdict, "provenance": "example/1-1/judge-00112233aabbccdd.json"}).encode()

    def __call__(self, url, method="GET", body=None, headers=None, timeout=120, retries=True, **_):
        headers = dict(headers or {})
        self.calls.append({"url": url, "method": method, "body": body, "headers": headers, "retries": retries})
        path = url[len(GRANT.url):]
        if not self.serves and path in ("/v1/media/edit", "/v1/media/animate", "/v1/media/judge"):
            return 404, {}, b'{"error": "not found"}'  # an unknown path, before the grant is read (MediaPort.handle)
        if headers.get("Authorization") != "Bearer " + GRANT.value:
            return 403, {}, b'{"error": "forbidden"}'
        if method == "PUT" and path.startswith("/v1/media/objects/"):
            return self.put(urllib.parse.unquote(path[len("/v1/media/objects/"):]), headers, body or b"")
        if path in ("/v1/media/edit", "/v1/media/animate", "/v1/media/judge"):
            if method != "POST":
                return 405, {}, b'{"error": "method not allowed"}'
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            return self.judged(data) if path.endswith("judge") else self.change(path.rsplit("/", 1)[1], data)
        if method == "GET" and path.startswith("/v1/media/image/"):
            job = path.rsplit("/", 1)[1]
            if job not in self.jobs:
                return 404, {}, b'{"error": "not found"}'
            if self.waits:
                self.waits -= 1
                return 202, {}, json.dumps({"job": job, "state": "waiting"}).encode()
            return 200, {}, self.made or (WEBP if self.jobs[job] == "animate" else PNG)
        return 404, {}, b'{"error": "not found"}'


def quiet(**kw):
    return dict(sleep=lambda s: None, **kw)


class Edit(unittest.TestCase):
    def test_a_stored_picture_becomes_a_png_with_its_provenance(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "art-2.png")
            made = labchange.edit(GRANT, "art-1.png", "  make the hologram\ncyan ", out, seed=7, request=lab, **quiet())
            with open(out, "rb") as handle:
                self.assertEqual(handle.read(), PNG)
            with open(out + ".json") as handle:
                self.assertEqual(json.load(handle), made)
        self.assertEqual((made["kind"], made["picture"], made["prompt"], made["seed"], made["job"]),
                         ("edit", "art-1.png", "make the hologram cyan", 7, JOB))
        post = lab.calls[0]
        self.assertEqual((post["url"], post["retries"]), (GRANT.url + "/v1/media/edit", False), "a POST is never retried: it would queue twice")
        self.assertEqual(json.loads(post["body"]), {"picture": "art-1.png", "prompt": "make the hologram cyan", "seed": 7})

    def test_a_local_file_is_stored_first_under_a_name_of_its_content(self):
        lab = StandInBroker(stored=())
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "Hologram Form.png")
            with open(source, "wb") as handle:
                handle.write(PNG)
            made = labchange.edit(GRANT, source, "cyan", os.path.join(tmp, "out.png"), request=lab, **quiet())
        name = f"src-{hashlib.sha256(PNG).hexdigest()[:12]}.png"
        self.assertEqual(made["picture"], name)
        self.assertEqual((lab.calls[0]["method"], lab.calls[0]["url"]), ("PUT", f"{GRANT.url}/v1/media/objects/{name}"))

    def test_refusals_before_and_from_the_broker(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "x.png")
            for picture, prompt in (("art-1.png", ""), ("art-1.png", "x" * 1501), ("Not A Name.png", "x"), ("notes.txt", "x")):
                lab = StandInBroker()
                with self.assertRaises(MediaError, msg=picture):
                    labchange.edit(GRANT, picture, prompt, out, request=lab, **quiet())
                self.assertEqual(lab.calls, [], "nothing asked")
            with self.assertRaisesRegex(MediaError, "this run stored"):
                labchange.edit(GRANT, "other.png", "x", out, request=StandInBroker(), **quiet())
            with self.assertRaisesRegex(MediaError, "no media grant"):
                labchange.edit(None, "art-1.png", "x", out, request=StandInBroker(), **quiet())
            with self.assertRaisesRegex(MediaError, "not a PNG"):
                labchange.edit(GRANT, "art-1.png", "x", out, request=StandInBroker(made=b"<html>"), **quiet())
            self.assertFalse(os.path.exists(out))


class BrokerRefusals(unittest.TestCase):
    """What only the broker refuses reaches the ghost as a MediaError with the broker's words, and nothing is written."""

    def test_a_real_persons_likeness_a_bad_seed_and_the_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "x.png")
            lab = StandInBroker()
            with self.assertRaisesRegex(MediaError, "real person"):
                labchange.edit(GRANT, "art-1.png", "make him look like Barack Obama", out, request=lab, **quiet())
            with self.assertRaisesRegex(MediaError, "seed"):
                labchange.edit(GRANT, "art-1.png", "cyan", out, seed=-1, request=lab, **quiet())
            self.assertEqual(lab.jobs, {}, "nothing queued")
            self.assertFalse(os.path.exists(out))
            lab.jobs = {f"job-{n}": "edit" for n in range(StandInBroker.MAX_PAINTS)}
            with self.assertRaisesRegex(MediaError, "12 pictures"):
                labchange.animate(GRANT, "art-1.png", "turns", os.path.join(tmp, "x.webp"), request=lab, **quiet())

    def test_a_judge_on_someones_likeness_or_past_its_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "v.json")
            lab = StandInBroker(stored=("art-1.png", "art-2.png"))
            with self.assertRaisesRegex(MediaError, "real person"):
                labchange.judge(GRANT, "art-2.png", "art-1.png", out, prompt="a deepfake of the mayor", request=lab)
            lab.judges = StandInBroker.MAX_JUDGES
            with self.assertRaisesRegex(MediaError, "24 times"):
                labchange.judge(GRANT, "art-2.png", "art-1.png", out, request=lab)
            self.assertFalse(os.path.exists(out))

    def test_an_empty_local_file_is_refused_before_anything_is_asked(self):
        lab = StandInBroker(stored=())
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "empty.png")
            with open(source, "wb") as handle:
                handle.write(b"")
            with self.assertRaises(MediaError):
                labchange.edit(GRANT, source, "cyan", os.path.join(tmp, "out.png"), request=lab, **quiet())
        self.assertEqual(lab.calls, [], "nothing stored, nothing asked")

    def test_an_answer_that_is_not_json_is_a_media_error(self):
        def garbled(url, method="GET", body=None, headers=None, timeout=120, retries=True, **_):
            return 202, {}, b"<html>busy</html>"
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(MediaError, "no job"):
            labchange.edit(GRANT, "art-1.png", "cyan", os.path.join(tmp, "x.png"), request=garbled, **quiet())


class StoredPictures(unittest.TestCase):
    """What the broker refuses of a stored picture reaches the ghost, and nothing is written."""

    def test_a_stored_file_that_is_not_a_picture_or_is_over_16_mib(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "x.png")
            lab = StandInBroker()
            lab.stored["fake.png"] = b"<html>not a picture</html>"
            lab.stored["broken.png"] = CORRUPT_PNG
            lab.stored["big.png"] = PNG + b"\x00" * StandInBroker.MAX_PICTURE_BYTES
            with self.assertRaisesRegex(MediaError, "not a PNG, JPEG or WebP"):
                labchange.edit(GRANT, "fake.png", "cyan", out, request=lab, **quiet())
            with self.assertRaisesRegex(MediaError, "not a PNG, JPEG or WebP"):
                labchange.edit(GRANT, "broken.png", "cyan", out, request=lab, **quiet())
            with self.assertRaisesRegex(MediaError, "16 MiB"):
                labchange.animate(GRANT, "big.png", "turns", out, request=lab, **quiet())
            with self.assertRaisesRegex(MediaError, "not a PNG, JPEG or WebP"):
                labchange.judge(GRANT, "fake.png", "art-1.png", out, request=lab)
            self.assertEqual(lab.jobs, {}, "nothing queued")
            self.assertEqual(lab.judges, 0, "nothing judged")
            self.assertEqual(os.listdir(tmp), [], "nothing written")

    def test_a_local_file_over_16_mib_is_refused_before_it_is_read_or_sent(self):
        lab = StandInBroker(stored=())
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "big.png")
            with open(source, "wb") as handle:
                handle.write(PNG)
                handle.truncate(labchange.MAX_PICTURE_BYTES + 1)
            real_open = open
            read = []

            def watched(path, mode="r", *args, **kwargs):
                if path == source:
                    read.append(mode)
                return real_open(path, mode, *args, **kwargs)
            with mock.patch("builtins.open", watched), self.assertRaisesRegex(MediaError, "16 MiB"):
                labchange.edit(GRANT, source, "cyan", os.path.join(tmp, "out.png"), request=lab, **quiet())
        self.assertEqual(lab.calls, [], "no request")
        self.assertEqual(read, [], "not even read")


class Staging(unittest.TestCase):
    def test_a_sidecar_that_cannot_be_written_leaves_the_old_picture_and_its_record(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "art-2.png")
            with open(out, "wb") as handle:
                handle.write(b"old picture")
            with open(out + ".json", "w") as handle:
                handle.write('{"old": true}')
            real_dump = json.dump

            def failing(obj, handle, *args, **kwargs):
                raise OSError(28, "No space left on device")
            with mock.patch.object(labchange.json, "dump", failing), self.assertRaises(OSError):
                labchange.edit(GRANT, "art-1.png", "cyan", out, request=lab, **quiet())
            with open(out, "rb") as handle:
                self.assertEqual(handle.read(), b"old picture", "the picture is not replaced")
            with open(out + ".json") as handle:
                self.assertEqual(handle.read(), '{"old": true}', "nor its record")
            self.assertEqual(sorted(os.listdir(tmp)), ["art-2.png", "art-2.png.json"], "no staged file left behind")
            self.assertIs(json.dump, real_dump)

    def test_the_brokers_record_is_named_in_the_kits(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp:
            made = labchange.edit(GRANT, "art-1.png", "cyan", os.path.join(tmp, "e.png"), request=lab, **quiet())
        self.assertEqual(made["provenance"], f"example/1-1/edit-{JOB}.json")


class Animate(unittest.TestCase):
    def test_a_clip_of_one_to_five_seconds_as_a_webp(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "loop.webp")
            made = labchange.animate(GRANT, "art-1.png", "it flickers and turns", out, seconds=2, size="portrait", request=lab, **quiet())
            with open(out, "rb") as handle:
                self.assertEqual(handle.read(), WEBP)
            with open(out + ".json") as handle:
                self.assertEqual(json.load(handle), made)
        self.assertEqual((made["kind"], made["seconds"], made["size"], made["seed"]), ("animate", 2, "portrait", 99))
        self.assertEqual(json.loads(lab.calls[0]["body"]), {"picture": "art-1.png", "prompt": "it flickers and turns", "seconds": 2, "size": "portrait"})

    def test_seconds_and_sizes_are_held_before_asking(self):
        with tempfile.TemporaryDirectory() as tmp:
            for seconds, size in ((0, "landscape"), (6, "landscape"), (True, "landscape"), (2, "square")):
                lab = StandInBroker()
                with self.assertRaises(MediaError, msg=(seconds, size)):
                    labchange.animate(GRANT, "art-1.png", "x", os.path.join(tmp, "x.webp"), seconds=seconds, size=size, request=lab, **quiet())
                self.assertEqual(lab.calls, [])

    def test_waiting_too_long(self):
        lab = StandInBroker(waits=99)
        ticks = iter(range(0, 10000, 300))
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(MediaError, "not ready after 900 s"):
            labchange.animate(GRANT, "art-1.png", "x", os.path.join(tmp, "x.webp"), request=lab, clock=lambda: next(ticks), **quiet())


class Judge(unittest.TestCase):
    def test_scores_and_the_verdict_are_written(self):
        lab = StandInBroker(stored=("art-1.png", "art-2.png"))
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "verdict.json")
            made = labchange.judge(GRANT, "art-2.png", "art-1.png", out, prompt="the same ghost, cyan", request=lab)
            with open(out) as handle:
                self.assertEqual(json.load(handle), made)
        self.assertEqual((made["verdict"], made["candidate"], made["reference"]), ("keep", "art-2.png", "art-1.png"))
        self.assertEqual(made["judges"][0]["scores"]["identity"], 9)
        self.assertEqual(json.loads(lab.calls[0]["body"]), {"candidate": "art-2.png", "reference": "art-1.png", "prompt": "the same ghost, cyan"})
        self.assertFalse(lab.calls[0]["retries"])

    def test_a_refusal_or_an_answer_that_is_not_a_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "v.json")
            with self.assertRaisesRegex(MediaError, "did not answer"):
                labchange.judge(GRANT, "art-2.png", "art-1.png", out, request=StandInBroker())
            with self.assertRaisesRegex(MediaError, "not a verdict"):
                labchange.judge(GRANT, "art-1.png", "art-1.png", out, request=StandInBroker(verdict={"verdict": "maybe", "judges": []}))
            self.assertFalse(os.path.exists(out))

    def test_the_command_exits_2_on_redo_and_keeps_the_design_judge(self):
        lab = StandInBroker(stored=("art-1.png", "art-2.png"), verdict={"verdict": "redo", "keep_at": 7, "judges": []})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(labchange.http, "request", lab), \
                mock.patch.object(cli.grant_mod, "load", lambda: GRANT), redirect_stdout(io.StringIO()) as said, redirect_stderr(io.StringIO()):
            code = cli.main(["judge", "art-2.png", "--against", "art-1.png", "-o", os.path.join(tmp, "v.json")])
        self.assertEqual(code, 2)
        self.assertIn('"verdict": "redo"', said.getvalue())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["judge", "after.png", "-o", "verdict-dir"]), 1, "the design judge still needs --acceptance")


class Commands(unittest.TestCase):
    def test_edit_and_animate_from_the_command_line(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(labchange.http, "request", lab), \
                mock.patch.object(labchange.time, "sleep", lambda s: None), mock.patch.object(cli.grant_mod, "load", lambda: GRANT), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["edit", "art-1.png", "cyan", "--seed", "3", "-o", os.path.join(tmp, "e.png")]), 0)
            self.assertEqual(cli.main(["animate", "art-1.png", "turns", "--seconds", "3", "-o", os.path.join(tmp, "c.webp")]), 0)
        posts = [json.loads(c["body"]) for c in lab.calls if c["method"] == "POST"]
        self.assertEqual(posts, [{"picture": "art-1.png", "prompt": "cyan", "seed": 3},
                                 {"picture": "art-1.png", "prompt": "turns", "seconds": 3, "size": "landscape"}])


class NotServedYet(unittest.TestCase):
    """Today's broker has no edit, animate or judge route: it answers 404 to any grant (MediaPort.handle)."""

    def test_each_command_says_the_broker_does_not_serve_it_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "x.png")
            for route, call in (("edit", lambda lab: labchange.edit(GRANT, "art-1.png", "cyan", out, request=lab, **quiet())),
                                ("animate", lambda lab: labchange.animate(GRANT, "art-1.png", "turns", out, request=lab, **quiet())),
                                ("judge", lambda lab: labchange.judge(GRANT, "art-1.png", "art-1.png", out, request=lab))):
                lab = StandInBroker(serves=False)
                with self.assertRaisesRegex(MediaError, f"does not serve /v1/media/{route} yet", msg=route):
                    call(lab)
                self.assertEqual([c["method"] for c in lab.calls], ["POST"], "one POST, never retried, no job asked after")
            self.assertEqual(os.listdir(tmp), [], "nothing written")

    def test_the_command_line_exits_1_with_the_message(self):
        lab = StandInBroker(serves=False)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(labchange.http, "request", lab), \
                mock.patch.object(cli.grant_mod, "load", lambda: GRANT), redirect_stderr(io.StringIO()) as said:
            code = cli.main(["edit", "art-1.png", "cyan", "-o", os.path.join(tmp, "e.png")])
        self.assertEqual(code, 1)
        self.assertIn("does not serve /v1/media/edit yet", said.getvalue())


class Provenance(unittest.TestCase):
    """Each route keeps a provenance record; an answer that names none is not kept as made."""

    def test_an_edit_or_a_verdict_without_the_brokers_record_is_refused(self):
        class NoRecord(StandInBroker):
            def __call__(self, url, method="GET", body=None, headers=None, timeout=120, retries=True, **kw):
                status, head, raw = super().__call__(url, method, body, headers, timeout, retries, **kw)
                if method == "POST" and status in (200, 202):
                    answer = json.loads(raw)
                    answer["provenance"] = ""
                    raw = json.dumps(answer).encode()
                return status, head, raw
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(MediaError, "provenance"):
                labchange.edit(GRANT, "art-1.png", "cyan", os.path.join(tmp, "e.png"), request=NoRecord(), **quiet())
            with self.assertRaisesRegex(MediaError, "provenance"):
                labchange.judge(GRANT, "art-1.png", "art-1.png", os.path.join(tmp, "v.json"), request=NoRecord())
            self.assertEqual(os.listdir(tmp), [], "nothing written")

    def test_the_judge_summary_is_json_not_a_python_dict(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(labchange.http, "request", lab), \
                mock.patch.object(cli.grant_mod, "load", lambda: GRANT), redirect_stdout(io.StringIO()) as said, redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["judge", "art-1.png", "--against", "art-1.png", "-o", os.path.join(tmp, "v.json")]), 0)
        self.assertIn('{"identity": 9, "quality": 8, "style": 8}', said.getvalue())
        self.assertNotIn("'style'", said.getvalue())


class Decoding(unittest.TestCase):
    """The stand-in decodes a stored PNG as the painter's LoadImage would, so it is no more generous than the painter."""

    def test_the_fixture_decodes_and_a_corrupt_one_does_not(self):
        self.assertTrue(decodes_png(PNG))
        self.assertFalse(decodes_png(CORRUPT_PNG))
        self.assertFalse(decodes_png(PNG[:-1]))
        self.assertFalse(decodes_png(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32))


class ReviewFixes(unittest.TestCase):
    """What the last review found in the kit: each fails on the code it was found in."""

    def test_the_bytes_that_passed_the_checks_are_the_bytes_sent(self):
        lab = StandInBroker(stored=())
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "form.png")
            with open(source, "wb") as handle:
                handle.write(PNG)
            real_read = labchange._kind  # noqa: SLF001

            def swap_after_check(head):
                kind = real_read(head)
                with open(source, "wb") as handle:  # the file changes between the check and the upload
                    handle.write(b"<html>swapped</html>" + b"\x00" * 64)
                return kind
            with mock.patch.object(labchange, "_kind", swap_after_check):
                name = labchange.stored(GRANT, source, request=lab)
        self.assertEqual(name, f"src-{hashlib.sha256(PNG).hexdigest()[:12]}.png")
        self.assertEqual(lab.stored[name], PNG, "the bytes checked and named, not what the file holds now")

    def test_a_picture_that_cannot_replace_the_old_one_keeps_the_old_pair(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "art-2.png")
            with open(out, "wb") as handle:
                handle.write(b"old picture")
            with open(out + ".json", "w") as handle:
                handle.write('{"old": true}')
            real_replace = os.replace

            def failing(src, dst):
                if dst == out:
                    raise OSError(13, "Permission denied")
                return real_replace(src, dst)
            with mock.patch.object(labchange.os, "replace", failing), self.assertRaises(OSError):
                labchange.edit(GRANT, "art-1.png", "cyan", out, request=lab, **quiet())
            with open(out, "rb") as handle:
                self.assertEqual(handle.read(), b"old picture")
            with open(out + ".json") as handle:
                self.assertEqual(handle.read(), '{"old": true}', "the old record stays with the old picture")
            self.assertEqual(sorted(os.listdir(tmp)), ["art-2.png", "art-2.png.json"], "no staged file left behind")

    def test_staging_files_are_unique_not_a_fixed_name(self):
        lab = StandInBroker()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "e.png")
            with open(out + ".part", "w") as handle:  # someone else's file at the old fixed staging name
                handle.write("not ours")
            labchange.edit(GRANT, "art-1.png", "cyan", out, request=lab, **quiet())
            with open(out + ".part") as handle:
                self.assertEqual(handle.read(), "not ours", "a file at <out>.part is not ours to overwrite")

    def test_a_verdict_that_cannot_be_written_keeps_the_old_one(self):
        lab = StandInBroker(stored=("art-1.png", "art-2.png"))
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "v.json")
            with open(out, "w") as handle:
                handle.write('{"old": true}')

            def failing(obj, handle, *args, **kwargs):
                handle.write("{")
                raise OSError(28, "No space left on device")
            with mock.patch.object(labchange.json, "dump", failing), self.assertRaises(OSError):
                labchange.judge(GRANT, "art-2.png", "art-1.png", out, request=lab)
            with open(out) as handle:
                self.assertEqual(handle.read(), '{"old": true}')
            self.assertEqual(os.listdir(tmp), ["v.json"], "no staged file left behind")

    def test_a_wait_must_be_finite_and_not_negative(self):
        for wait in ("inf", "nan", "-1"):
            for argv in (["edit", "art-1.png", "cyan"], ["animate", "art-1.png", "turns"]):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit, msg=(argv[0], wait)):
                    cli.parser().parse_args([*argv, "--wait", wait, "-o", "x.png"])
        with tempfile.TemporaryDirectory() as tmp:
            for wait in (float("inf"), float("nan"), -1.0):
                lab = StandInBroker()
                with self.assertRaisesRegex(MediaError, "wait", msg=wait):
                    labchange.edit(GRANT, "art-1.png", "cyan", os.path.join(tmp, "x.png"), wait=wait, request=lab, **quiet())
                self.assertEqual(lab.calls, [], "nothing asked")


if __name__ == "__main__":
    unittest.main()
