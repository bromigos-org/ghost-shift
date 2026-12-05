"""The media grant (docs/media.md): a model's job whose purpose has media gets
a grant with its token; the grant opens the media port's four routes for
that run and nothing else; voices are configured names only; files land
under the run's prefix, signed with the business's own writer key.

Nothing here touches the network beyond 127.0.0.1: the voice service and
the object storage are fakes.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import contextlib
import hashlib
import http.client
import io
import json
import os
import sys
import threading
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import CONFIG, NOW, Case  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


MEDIA = {
    "voice_url": "http://voice.voice.svc.cluster.local:7860",
    "storage": {"endpoint": "http://rustfs-svc.rustfs.svc.cluster.local:9000", "bucket": "agent-media", "region": "us-east-1"},
    "media_url": "http://agent-broker.agent-broker.svc.cluster.local:8084",
    "grant_seconds": 3600,
    "businesses": {"example": {"purposes": ["author", "schedule"], "voices": {"vector": "bf3fe4beef178e35", "default": "default"}}},
}
BUSINESSES = {"example", "empty"}
ACCESS, SECRET = "agent-media-example", "s" * 40


class FakeLab:
    """The voice service and the object storage, as `send` sees them."""

    def __init__(self):
        self.calls = []
        self.voice_status = 200
        self.storage_status = 200
        self.storage_body = b""
        self.down = False

    def __call__(self, method, url, headers, body, timeout, max_bytes):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        if self.down:
            raise ConnectionRefusedError()
        if url.endswith("/v1/tts/stream"):
            return self.voice_status, {"x-sample-rate": "24000", "content-type": "audio/L16"}, b"\x01\x00" * 2400
        if "/v1/stt" in url:
            return self.voice_status, {"content-type": "application/json"}, json.dumps({"text": "hello there", "ms": 90, "seconds": 0.1}).encode()
        return self.storage_status, {}, self.storage_body


class MediaCase(Case):
    def setUp(self):
        super().setUp()
        self.lab = FakeLab()
        keys = os.path.join(self.dir.name, "media")
        os.makedirs(os.path.join(keys, "example"))
        for name, value in (("s3_access_key", ACCESS), ("s3_secret_key", SECRET)):
            with open(os.path.join(keys, "example", name), "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        self.keys = keys
        config = broker.parse_media_config(json.dumps(MEDIA), BUSINESSES)
        self.broker.media = broker.MediaDesk(config, keys, send=self.lab, clock=lambda: self.now)
        self.port = broker.MediaPort(desk=self.broker.media, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def grant(self, purpose="author", **changes) -> str:
        status, answer = self.redeem(self.ticket(purpose, **changes))
        self.assertEqual(status, 200)
        self.assertIn("media", answer, "a media grant beside the token")
        return answer["media"]["grant"]

    def call(self, method, target, grant=None, body=b"", content_type=""):
        headers = {}
        if grant is not None:
            headers["authorization"] = f"Bearer {grant}"
        if content_type:
            headers["content-type"] = content_type
        return self.port.handle(method, target, headers, "192.0.2.20", body)

    def media_line(self) -> dict:
        return [line for line in self.lines if line.get("event") == "media"][-1]


class Config(unittest.TestCase):
    def test_a_good_configuration(self):
        config = broker.parse_media_config(json.dumps(MEDIA), BUSINESSES)
        self.assertEqual(config.bucket, "agent-media")
        self.assertEqual(config.businesses["example"].purposes, ("author", "schedule"))
        self.assertEqual(config.businesses["example"].voices["vector"], "bf3fe4beef178e35")

    def test_the_example_file_parses(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "media.example.json"), encoding="utf-8") as handle:
            broker.parse_media_config(handle.read(), {"example"})

    def test_bad_configurations_are_refused(self):
        def changed(edit):
            data = json.loads(json.dumps(MEDIA))
            edit(data)
            return json.dumps(data)

        bad = [
            changed(lambda d: d.update(extra=1)),
            changed(lambda d: d["storage"].update(secret="x")),
            changed(lambda d: d["businesses"].update(stranger={"purposes": ["author"], "voices": {"vector": "default"}})),
            changed(lambda d: d["businesses"]["example"]["voices"].update({"Bad Name": "default"})),
            changed(lambda d: d["businesses"]["example"]["voices"].update(clone="../etc/passwd")),
            changed(lambda d: d["businesses"]["example"].update(purposes=[])),
            changed(lambda d: d["businesses"]["example"].update(purposes=["author", "author"])),
            changed(lambda d: d["storage"].update(bucket="UPPER")),
            changed(lambda d: d.update(voice_url="ftp://voice")),
            changed(lambda d: d.update(grant_seconds=10)),
            changed(lambda d: d.update(grant_seconds=True)),
            changed(lambda d: d.update(businesses={})),
            "[]",
            "not json",
        ]
        for text in bad:
            with self.assertRaises(broker.ConfigError, msg=text):
                broker.parse_media_config(text, BUSINESSES)


class Grants(MediaCase):
    def test_an_author_job_gets_a_grant_with_its_token(self):
        status, answer = self.redeem(self.ticket("author"))
        self.assertEqual(status, 200)
        self.assertEqual(sorted(answer), ["media", "token"])
        media = answer["media"]
        self.assertEqual(sorted(media), ["expires_at", "grant", "url"])
        self.assertRegex(media["grant"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(media["url"], MEDIA["media_url"])
        self.assertEqual(media["expires_at"], NOW + 3600)
        self.assertTrue(self.last()["media"])
        self.assertNotIn(media["grant"], json.dumps(self.lines), "the grant is never logged")

    def test_a_purpose_without_media_gets_none(self):
        status, answer = self.redeem(self.ticket("second-review"))
        self.assertEqual((status, sorted(answer)), (200, ["token"]))

    def test_without_the_configuration_nobody_gets_one(self):
        self.broker.media = broker.MediaDesk()
        status, answer = self.redeem(self.ticket("author"))
        self.assertEqual((status, sorted(answer)), (200, ["token"]))
        self.assertEqual(broker.MediaPort(desk=self.broker.media, log=lambda **f: None).handle(
            "GET", "/v1/media/grant", {"authorization": "Bearer " + "A" * 43}, ""), broker.FORBIDDEN)

    def test_a_refused_redeem_hands_out_no_grant(self):
        ticket = self.ticket("author")
        self.redeem(ticket)
        self.assertEqual(self.redeem(ticket), broker.FORBIDDEN)

    def test_the_grant_says_what_it_allows(self):
        grant = self.grant(run_id="4242", run_attempt="2")
        status, answer = self.call("GET", "/v1/media/grant", grant)
        self.assertEqual(status, 200)
        self.assertEqual(answer["prefix"], "example/4242-2/")
        self.assertEqual(answer["voices"], ["default", "vector"])
        self.assertEqual(answer["bucket"], "agent-media")

    def test_no_grant_an_unknown_one_or_an_expired_one_is_refused(self):
        grant = self.grant()
        for headers in ({}, {"authorization": "Bearer"}, {"authorization": f"Basic {grant}"}, {"authorization": f"Bearer {grant}x"}):
            self.assertEqual(self.port.handle("GET", "/v1/media/grant", headers, ""), broker.FORBIDDEN)
            self.assertEqual(self.media_line()["reason"], "no_grant")
        self.assertEqual(self.call("GET", "/v1/media/grant", "B" * 43), broker.FORBIDDEN)
        self.assertEqual(self.media_line()["reason"], "unknown_or_expired_grant")
        self.now += 3600
        self.assertEqual(self.call("GET", "/v1/media/grant", grant), broker.FORBIDDEN)

    def test_a_ticket_is_not_a_grant(self):
        ticket = self.ticket("author")
        self.assertEqual(self.call("GET", "/v1/media/grant", ticket), broker.FORBIDDEN)
        self.assertEqual(self.redeem(ticket)[0], 200, "and asking did not spend the ticket")

    def test_only_the_four_routes_with_their_methods(self):
        grant = self.grant()
        self.assertEqual(self.call("POST", "/v1/media/grant", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("GET", "/v1/media/tts", grant), broker.NOT_ALLOWED)
        # GET reads back a stored file, for VECTOR's desk alone (test_desk.py): an author's grant is refused.
        self.assertEqual(self.call("GET", "/v1/media/objects/example/1-1/a.mp4", grant), broker.FORBIDDEN)
        self.assertEqual(self.media_line()["reason"], "reads_not_granted")
        self.assertEqual(self.call("DELETE", "/v1/media/objects/a.mp4", grant), broker.NOT_ALLOWED)
        for target in ("/v1/redeem", "/v1/ticket", "/v1/feed", "/healthz", "/v1/media", "/v1/media/voices"):
            self.assertEqual(self.call("GET", target, grant), broker.NOT_FOUND, target)


class Speech(MediaCase):
    def test_a_configured_voice_speaks(self):
        grant = self.grant()
        status, body, headers = self.call("POST", "/v1/media/tts", grant, json.dumps({"text": "Hello  there.", "voice": "vector"}).encode())
        self.assertEqual((status, headers), (200, {"Content-Type": "audio/wav"}))
        self.assertEqual(body[:4] + body[8:12], b"RIFFWAVE")
        self.assertEqual(int.from_bytes(body[24:28], "little"), 24000)
        sent = json.loads(self.lab.calls[-1]["body"])
        self.assertEqual(sent, {"text": "Hello there.", "voice": "bf3fe4beef178e35", "language": "English"}, "the id, never the name")
        self.assertEqual(self.lab.calls[-1]["url"], "http://voice.voice.svc.cluster.local:7860/v1/tts/stream")

    def test_no_voice_outside_the_configuration_and_no_reference_audio(self):
        grant = self.grant()
        for body in ({"text": "hi", "voice": "someone-real"}, {"text": "hi", "voice": "bf3fe4beef178e35"},
                     {"text": "hi", "voice": "vector", "ref_audio": "AAAA"}, {"text": "hi"}, {"text": 5, "voice": "vector"},
                     {"text": "", "voice": "vector"}, {"text": "x" * 1001, "voice": "vector"}, {"text": "a\x07b", "voice": "vector"}):
            status, answer = self.call("POST", "/v1/media/tts", grant, json.dumps(body).encode())
            self.assertEqual(status, 400, body)
        self.assertEqual(self.lab.calls, [], "nothing reached the voice service")

    def test_a_voice_service_that_fails_is_a_502_or_503(self):
        grant = self.grant()
        body = json.dumps({"text": "hi", "voice": "vector"}).encode()
        self.lab.voice_status = 503
        self.assertEqual(self.call("POST", "/v1/media/tts", grant, body)[0], 503)
        self.lab.voice_status = 500
        self.assertEqual(self.call("POST", "/v1/media/tts", grant, body)[0], 502)
        self.lab.down = True
        self.assertEqual(self.call("POST", "/v1/media/tts", grant, body)[0], 502)

    def test_speech_to_text_takes_a_wav(self):
        grant = self.grant()
        wav = broker.wav_bytes(b"\x00\x00" * 1600, 16000)
        self.assertEqual(self.call("POST", "/v1/media/stt", grant, wav, "audio/wav"), (200, {"text": "hello there", "seconds": 0.1}))
        self.assertEqual(self.lab.calls[-1]["headers"], {"Content-Type": "audio/wav"})
        self.assertEqual(self.call("POST", "/v1/media/stt", grant, b"not a wav file at all, not at all, not at all.", "audio/wav")[0], 400)
        self.assertEqual(self.call("POST", "/v1/media/stt", grant, wav, "application/octet-stream")[0], 400)


class Objects(MediaCase):
    def test_a_file_lands_under_the_run_prefix_signed_with_the_business_key(self):
        grant = self.grant(run_id="555", run_attempt="1")
        body = b"\x00\x00\x00\x18ftypmp42" + os.urandom(1000)
        status, answer = self.call("PUT", "/v1/media/objects/youtube-16x9.mp4", grant, body, "video/mp4")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer, {"key": "example/555-1/youtube-16x9.mp4", "bucket": "agent-media", "bytes": len(body),
                                  "sha256": hashlib.sha256(body).hexdigest()})
        call = self.lab.calls[-1]
        self.assertEqual((call["method"], call["url"]), ("PUT", "http://rustfs-svc.rustfs.svc.cluster.local:9000/agent-media/example/555-1/youtube-16x9.mp4"))
        self.assertEqual(call["headers"]["x-amz-content-sha256"], hashlib.sha256(body).hexdigest())
        self.assertTrue(call["headers"]["authorization"].startswith(f"AWS4-HMAC-SHA256 Credential={ACCESS}/"))
        self.assertNotIn(SECRET, json.dumps(call["headers"]))
        self.assertNotIn(SECRET, json.dumps(self.lines))

    def test_names_and_types_are_held_to_the_list(self):
        grant = self.grant()
        for name in ("../x.mp4", "a/b.mp4", "UPPER.mp4", "x.exe", "noext", ".mp4", "a..mp4", "a.mp4.sh", "x" * 70 + ".mp4"):
            self.assertEqual(self.call("PUT", f"/v1/media/objects/{name}", grant, b"data", "video/mp4")[0], 400, name)
        self.assertEqual(self.call("PUT", "/v1/media/objects/a.mp4", grant, b"data", "text/html")[0], 400)
        self.assertEqual(self.call("PUT", "/v1/media/objects/a.mp4", grant, b"", "video/mp4")[0], 400)
        self.assertEqual(self.call("PUT", "/v1/media/objects/%2e%2e%2fa.mp4", grant, b"data", "video/mp4")[0], 400)
        self.assertEqual(self.lab.calls, [])

    def test_without_the_business_key_nothing_is_stored(self):
        grant = self.grant()
        os.remove(os.path.join(self.keys, "example", "s3_secret_key"))
        self.assertEqual(self.call("PUT", "/v1/media/objects/a.gif", grant, b"GIF89a", "image/gif")[0], 503)
        self.assertEqual(self.lab.calls, [])

    def test_a_run_stores_a_bounded_amount(self):
        grant = self.grant()
        for index in range(broker.MAX_MEDIA_OBJECTS):
            self.assertEqual(self.call("PUT", f"/v1/media/objects/f{index}.txt", grant, b"x", "text/plain; charset=utf-8")[0], 200)
        self.assertEqual(self.call("PUT", "/v1/media/objects/f0.txt", grant, b"y", "text/plain; charset=utf-8")[0], 200, "the same name again")
        self.assertEqual(self.call("PUT", "/v1/media/objects/one-more.txt", grant, b"x", "text/plain; charset=utf-8")[0], 413)

    def test_a_storage_that_refuses_is_a_502(self):
        grant = self.grant()
        self.lab.storage_status = 403
        self.assertEqual(self.call("PUT", "/v1/media/objects/a.png", grant, b"\x89PNG", "image/png")[0], 502)

    def test_two_runs_never_share_a_prefix(self):
        one, two = self.grant(run_id="1"), self.grant(run_id="2")
        self.assertEqual(self.call("PUT", "/v1/media/objects/a.png", one, b"1", "image/png")[1]["key"], "example/1-1/a.png")
        self.assertEqual(self.call("PUT", "/v1/media/objects/a.png", two, b"2", "image/png")[1]["key"], "example/2-1/a.png")

    def test_body_limits_per_route(self):
        self.assertEqual(self.port.body_limit("PUT", "/v1/media/objects/a.mp4"), broker.MAX_MEDIA_OBJECT_BYTES)
        self.assertEqual(self.port.body_limit("POST", "/v1/media/stt"), broker.MAX_MEDIA_STT_BYTES)
        self.assertEqual(self.port.body_limit("POST", "/v1/media/tts"), broker.MAX_MEDIA_TTS_BYTES)
        self.assertEqual(self.port.body_limit("GET", "/v1/media/grant"), broker.MAX_BODY_BYTES)


class Signature(unittest.TestCase):
    def test_aws_published_example(self):
        """AWS's own example for Signature Version 4 (S3, GET Object with a Range header)."""
        headers = broker.sigv4_headers("GET", "https://examplebucket.s3.amazonaws.com/test.txt", "us-east-1", "AKIAIOSFODNN7EXAMPLE",
                                       "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                                       "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                                       datetime(2013, 5, 24, tzinfo=timezone.utc), {"range": "bytes=0-9"})
        self.assertTrue(headers["authorization"].endswith("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"))
        self.assertIn("SignedHeaders=host;range;x-amz-content-sha256;x-amz-date", headers["authorization"])


class MediaHttp(MediaCase):
    """The listener itself: a large body in, audio out."""

    def setUp(self):
        super().setUp()
        self.server = broker.Server(("127.0.0.1", 0), self.port, **broker.MEDIA_LIMITS)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, target, body=b"", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        connection.request(method, target, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, response.getheader("Content-Type"), data

    def test_a_large_file_goes_through(self):
        grant = self.grant()
        body = os.urandom(3 * 1024 * 1024)
        status, kind, data = self.request("PUT", "/v1/media/objects/loop.webp", body, {"Authorization": f"Bearer {grant}", "Content-Type": "image/webp"})
        self.assertEqual(status, 200, data)
        self.assertEqual(json.loads(data)["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(self.lab.calls[-1]["body"], body)

    def test_an_oversize_file_is_refused_by_its_length(self):
        grant = self.grant()
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        connection.putrequest("PUT", "/v1/media/objects/big.mp4")
        connection.putheader("Authorization", f"Bearer {grant}")
        connection.putheader("Content-Type", "video/mp4")
        connection.putheader("Content-Length", str(broker.MAX_MEDIA_OBJECT_BYTES + 1))
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 413)
        connection.close()

    def test_speech_comes_back_as_a_wav(self):
        grant = self.grant()
        status, kind, data = self.request("POST", "/v1/media/tts", json.dumps({"text": "Hi.", "voice": "default"}).encode(),
                                          {"Authorization": f"Bearer {grant}", "Content-Type": "application/json"})
        self.assertEqual((status, kind), (200, "audio/wav"))
        self.assertEqual(data[:4], b"RIFF")


PAINTER = {"url": "http://comfyui.comfyui.svc.cluster.local:8188", "unet": "qwen_image_2512_fp8_e4m3fn.safetensors",
           "clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "vae": "qwen_image_vae.safetensors",
           "lora": "Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors"}
JOB = "0f8b9a52-6a3e-4c2b-9d1e-2b7c4a5e6f70"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class FakePainter(FakeLab):
    """The lab's ComfyUI, as `send` sees it: /prompt, /history/<id>, /view."""

    def __init__(self):
        super().__init__()
        self.done = False
        self.failed = False
        self.output = {"filename": "4242-1_00001_.png", "subfolder": "example", "type": "output"}
        self.prompt_answer = {"prompt_id": JOB, "number": 3, "node_errors": {}}

    def __call__(self, method, url, headers, body, timeout, max_bytes):
        if "comfyui" not in url:
            return super().__call__(method, url, headers, body, timeout, max_bytes)
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        if self.down:
            raise ConnectionRefusedError()
        if url.endswith("/prompt"):
            answer = dict(self.prompt_answer)
            queued = sum(1 for c in self.calls if c["url"].endswith("/prompt"))
            if answer.get("prompt_id") == JOB and queued > 1:
                answer["prompt_id"] = JOB[:-4] + f"{queued:04d}"  # each later picture its own job
            return 200, {}, json.dumps(answer).encode()
        if "/history/" in url:
            job = url.rsplit("/", 1)[1]
            if self.failed:
                return 200, {}, json.dumps({job: {"status": {"status_str": "error", "completed": False}, "outputs": {}}}).encode()
            if not self.done:
                return 200, {}, b"{}"
            output = dict(self.output, subfolder="agents/" + self.output["subfolder"])
            return 200, {}, json.dumps({job: {"status": {"status_str": "success", "completed": True}, "outputs": {"11": {"images": [output]}}}}).encode()
        if "/view?" in url:
            return 200, {"content-type": "image/png"}, PNG
        return 404, {}, b""


class Paint(MediaCase):
    """Pictures made on the lab's painter: a business with `paint` sends words,
    a size and a seed; the broker sends its own graph, answers with a job, and
    hands over the PNG of that run's own job only."""

    def setUp(self):
        super().setUp()
        self.lab = FakePainter()
        data = json.loads(json.dumps(MEDIA))
        data["painter"] = PAINTER
        data["businesses"]["example"]["paint"] = True
        self.broker.media = broker.MediaDesk(broker.parse_media_config(json.dumps(data), BUSINESSES), self.keys, send=self.lab, clock=lambda: self.now)
        self.port = broker.MediaPort(desk=self.broker.media, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def order(self, grant, **body):
        return self.call("POST", "/v1/media/image", grant, json.dumps(body).encode(), "application/json")

    def test_words_become_the_brokers_own_graph_and_a_job(self):
        grant = self.grant(run_id="4242", run_attempt="1")
        status, answer = self.order(grant, prompt="  A lighthouse   at dusk ", size="landscape", seed=7)
        self.assertEqual((status, answer), (202, {"job": JOB, "size": "landscape", "seed": 7}))
        sent = json.loads(self.lab.calls[-1]["body"])
        self.assertEqual(self.lab.calls[-1]["url"], PAINTER["url"] + "/prompt")
        graph = sent["prompt"]
        self.assertEqual(graph["6"]["inputs"]["text"], "A lighthouse at dusk")
        self.assertEqual((graph["8"]["inputs"]["width"], graph["8"]["inputs"]["height"]), (1664, 928))
        self.assertEqual(graph["9"]["inputs"]["seed"], 7)
        self.assertEqual((graph["9"]["inputs"]["steps"], graph["9"]["inputs"]["cfg"]), (8, 1.0), "the 8-step LoRA")
        self.assertEqual(graph["1"]["inputs"]["unet_name"], PAINTER["unet"])
        self.assertEqual(graph["11"]["inputs"]["filename_prefix"], "agents/example/4242-1")
        self.assertEqual(sorted(n["class_type"] for n in graph.values()),
                         sorted(["UNETLoader", "CLIPLoader", "VAELoader", "LoraLoaderModelOnly", "ModelSamplingAuraFlow", "CLIPTextEncode", "CLIPTextEncode",
                                 "EmptySD3LatentImage", "KSampler", "VAEDecode", "SaveImage"]))
        line = self.media_line()
        self.assertEqual((line["route"], line["decision"], line["job"]), ("image", "queued", JOB))
        self.assertNotIn("lighthouse", json.dumps(self.lines), "the words are not logged")
        status, answer = self.order(grant, prompt="x")
        self.assertTrue(0 <= answer["seed"] < 1 << 32, "a seed is chosen when none is given")

    def test_waiting_then_the_png(self):
        grant = self.grant(run_id="4242", run_attempt="1")
        self.order(grant, prompt="a fox")
        self.assertEqual(self.call("GET", f"/v1/media/image/{JOB}", grant), (202, {"job": JOB, "state": "waiting"}))
        self.lab.done = True
        status, raw, head = self.call("GET", f"/v1/media/image/{JOB}", grant)
        self.assertEqual((status, raw, head["Content-Type"]), (200, PNG, "image/png"))
        view = self.lab.calls[-1]["url"]
        self.assertIn("filename=4242-1_00001_.png", view)
        self.assertIn("subfolder=agents%2Fexample", view)
        self.assertEqual(self.media_line()["decision"], "painted")

    def test_only_this_runs_own_job_and_output(self):
        grant = self.grant(run_id="4242", run_attempt="1")
        other = self.grant(run_id="5555", run_attempt="1")
        self.order(grant, prompt="a fox")
        self.lab.done = True
        self.assertEqual(self.call("GET", f"/v1/media/image/{JOB}", other), broker.NOT_FOUND, "another run's job")
        self.assertEqual(self.call("GET", "/v1/media/image/../history", grant), broker.NOT_FOUND)
        for output in ({"filename": "5555-1_00001_.png", "subfolder": "example", "type": "output"},
                       {"filename": "4242-1_00001_.png", "subfolder": "acme", "type": "output"},
                       {"filename": "4242-1_00001_.png", "subfolder": "example", "type": "temp"},
                       {"filename": "../../etc/passwd", "subfolder": "example", "type": "output"}):
            self.lab.output = output
            self.assertEqual(self.call("GET", f"/v1/media/image/{JOB}", grant)[0], 502, output)
            self.assertEqual(self.media_line()["reason"], "unexpected_output")

    def test_bad_requests_and_the_limits(self):
        grant = self.grant()
        for body in ({}, {"prompt": ""}, {"prompt": "x" * 1501}, {"prompt": 3}, {"prompt": "x", "graph": {}}, {"prompt": "x", "size": "huge"},
                     {"prompt": "x", "seed": -1}, {"prompt": "x", "seed": True}, {"prompt": "x", "seed": 1 << 32}, {"prompt": "a\x07b"}):
            self.assertEqual(self.order(grant, **body)[0], 400, body)
        for _ in range(broker.MAX_MEDIA_PAINTS):
            self.assertEqual(self.order(grant, prompt="x")[0], 202)
        self.assertEqual(self.order(grant, prompt="x")[0], 429)
        self.assertEqual(self.call("GET", "/v1/media/image", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("POST", f"/v1/media/image/{JOB}", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("GET", "/v1/media/grant", grant)[1]["paints"], broker.MAX_MEDIA_PAINTS)

    def test_a_painter_that_fails_or_refuses_is_a_502(self):
        grant = self.grant()
        self.lab.prompt_answer = {"error": "invalid prompt", "node_errors": {"9": "bad"}}
        self.assertEqual(self.order(grant, prompt="x")[0], 502)
        self.lab.prompt_answer = {"prompt_id": JOB, "node_errors": {}}
        status, answer = self.order(grant, prompt="x")
        self.assertEqual(status, 202)
        self.lab.failed = True
        self.assertEqual(self.call("GET", f"/v1/media/image/{answer['job']}", grant)[0], 502)
        self.lab.down = True
        self.assertEqual(self.order(grant, prompt="x")[0], 502)

    def test_without_paint_the_route_is_refused(self):
        self.broker.media = broker.MediaDesk(broker.parse_media_config(json.dumps(MEDIA), BUSINESSES), self.keys, send=self.lab, clock=lambda: self.now)
        self.port = broker.MediaPort(desk=self.broker.media, clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        grant = self.grant()
        self.assertEqual(self.order(grant, prompt="x")[0], 403)
        self.assertFalse(self.call("GET", "/v1/media/grant", grant)[1]["paint"])
        self.assertEqual(self.lab.calls, [])

    def test_the_painters_jobs_outlive_a_restart(self):
        grant = self.grant()
        self.order(grant, prompt="x")
        kept = self.broker.media.grants.snapshot(self.now)
        fresh = broker.MediaGrants()
        fresh.restore(json.loads(json.dumps(kept)), self.now)
        self.assertEqual(list(fresh.find(grant, self.now).paints), [JOB])

    def test_configuration(self):
        data = json.loads(json.dumps(MEDIA))
        data["businesses"]["example"]["paint"] = True
        with self.assertRaisesRegex(broker.ConfigError, "needs `media.painter`"):
            broker.parse_media_config(json.dumps(data), BUSINESSES)
        for change in ({"unet": "../x.safetensors"}, {"url": "file:///x"}, {"extra": 1}, {"vae": "vae.ckpt"}):
            data["painter"] = dict(PAINTER, **change)
            with self.assertRaises(broker.ConfigError, msg=change):
                broker.parse_media_config(json.dumps(data), BUSINESSES)
        data["painter"] = dict(PAINTER, lora="")
        config = broker.parse_media_config(json.dumps(data), BUSINESSES)
        graph = broker.paint_graph(config.painter, "x", (1328, 1328), 1, "agents/example/1-1")
        self.assertNotIn("4", graph, "no LoRA, no LoRA node")
        self.assertEqual((graph["9"]["inputs"]["steps"], graph["5"]["inputs"]["model"]), (24, ["1", 0]))


    def test_through_the_listener_itself_202_accepted_then_the_png(self):
        server = broker.Server(("127.0.0.1", 0), self.port, **broker.MEDIA_LIMITS)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        grant = self.grant(run_id="4242", run_attempt="1")

        def request(method, target, body=b""):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            connection.request(method, target, body=body, headers={"Authorization": f"Bearer {grant}", "Content-Type": "application/json"})
            response = connection.getresponse()
            out = (response.status, response.reason, response.getheader("Content-Type"), response.read())
            connection.close()
            return out

        status, reason, _kind, data = request("POST", "/v1/media/image", json.dumps({"prompt": "a fox"}).encode())
        self.assertEqual((status, reason, json.loads(data)["job"]), (202, "Accepted", JOB))
        self.assertEqual(request("GET", f"/v1/media/image/{JOB}")[0], 202)
        self.lab.done = True
        status, _reason, kind, data = request("GET", f"/v1/media/image/{JOB}")
        self.assertEqual((status, kind, data), (200, "image/png", PNG))


class MediaMain(unittest.TestCase):
    def test_the_media_port_is_a_fifth_one(self):
        for name, port in (("BROKER_MEDIA_PORT", "80"), ("BROKER_MEDIA_PORT", "x"), ("BROKER_MEDIA_PORT", "8080"), ("BROKER_MEDIA_PORT", "8081"),
                           ("BROKER_MEDIA_PORT", "8082"), ("BROKER_MEDIA_PORT", "8083"), ("BROKER_PORT", "8084")):
            os.environ[name] = port
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(broker.main(), 2, f"{name}={port}")
            finally:
                del os.environ[name]

    def test_build_reads_the_media_configuration(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            config, media = os.path.join(directory, "config.json"), os.path.join(directory, "media.json")
            with open(config, "w", encoding="utf-8") as handle:
                json.dump(CONFIG, handle)
            built = broker.build(config, directory, fetch=lambda: b"", media_config=media)
            self.assertIsNone(built.media.config, "no file: no media, as before")
            with open(media, "w", encoding="utf-8") as handle:
                json.dump(MEDIA, handle)
            built = broker.build(config, directory, fetch=lambda: b"", media_config=media, media_dir=directory)
            self.assertEqual(built.media.config.bucket, "agent-media")
            with open(media, "w", encoding="utf-8") as handle:
                handle.write("{}")
            with self.assertRaises(broker.ConfigError):
                broker.build(config, directory, fetch=lambda: b"", media_config=media)


if __name__ == "__main__":
    unittest.main()
