"""The media kit's parts, one by one. Standard library only: no browser, no
ffmpeg, no network beyond fakes.

    python3 -m unittest discover -s shell/tests -t shell
"""

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shellmedia import MediaError, audio, emailshot, captions, cli, display, grant as grant_mod, manifest, narrate, script, storage, voice  # noqa: E402

GRANT = {"grant": "g" * 43, "url": "http://agent-broker.agent-broker.svc.cluster.local:8084", "expires_at": time.time() + 3600}


class EmailClean(unittest.TestCase):
    """An email's HTML rebuilt from the allow-list before it is drawn (shellmedia/emailshot.py)."""

    def test_what_goes_and_what_stays(self):
        src = (
            "<html><head><title>T</title><meta http-equiv=refresh content=0><base href=https://evil.example><link rel=stylesheet href=https://evil.example/a.css>"
            "<style>@import url(https://evil.example/a.css); .h{background:url(https://cdn.shop.example/bg.png)} .x{background:url(https://evil.example/t.gif)}"
            "</style></head><body bgcolor=#fafafa onload=alert(1)><table width=600><tr><td style=\"background-image:url('https://evil.example/p.gif');color:red\">"
            "Hi <b>there</b><script>alert(1)</script><svg><script>x</script></svg><form><input name=a><button>go</button></form><script/>after"
            "<img src=https://cdn.shop.example/hero.png width=600 alt=Hero><img src=https://evil.example/pixel.gif width=1 height=1>"
            "<img src=http://cdn.shop.example/x.png width=100 height=40 alt='Sale &amp; more'><iframe src=https://evil.example></iframe>"
            "<a href=javascript:alert(1) onclick=x>bad</a> <a href=https://shop.example/x>good</a><!--[if mso]><v:rect/><![endif]--></td></tr></table></body></html>")
        out = emailshot.clean(src, ["cdn.shop.example"])
        body = out.split("<body>", 1)[1]
        for gone in ("script", "alert", "evil.example", "onload", "onclick", "<form", "<input", "<button", "<svg", "<iframe", "<title", "refresh",
                     "<base", "<link", "@import", "javascript:", "mso", "go</"):
            self.assertNotIn(gone, body, gone)
        for kept in ('<img src="https://cdn.shop.example/hero.png" width="600" alt="Hero">', "background:url(https://cdn.shop.example/bg.png)",
                     '<div data-email-body style="background-color:#fafafa;">', '<a href="https://shop.example/x">good</a>', "<a>bad</a>", "Hi <b>there</b>", "after",
                     "background-image:none;color:red", "Sale &amp; more</span>", "width:100px;height:40px;"):
            self.assertIn(kept, body, kept)
        self.assertNotIn("pixel", body, "a pixel is left out, not boxed")
        self.assertIn("img-src data: https://cdn.shop.example", out, "the page's own policy: images from the allowed hosts only")

    def test_unclosed_and_nested_dropped_tags(self):
        # A script's text is raw, as in a browser: its first </script> ends it.
        self.assertEqual(emailshot.clean("<p>a<script>b<script>c</script>d</script>e</p>").split("<body>", 1)[1], "<p>ade</p></body></html>")
        self.assertEqual(emailshot.clean("<p>a<form>b<form>c</form>d</form>e</p>").split("<body>", 1)[1], "<p>ae</p></body></html>")
        self.assertIn("<p>x</p>", emailshot.clean("<p>x"))
        self.assertEqual(emailshot.clean("<p>x</p><object><p>y</p>").split("<body>", 1)[1], "<p>x</p></body></html>", "an unclosed object takes the rest")

    def test_refusals(self):
        for source in ("", "   ", None, "x" * (emailshot.MAX_HTML + 1)):
            with self.assertRaises(MediaError):
                emailshot.clean(source)
        for hosts in (["not a host"], ["a.example"] * (emailshot.MAX_HOSTS + 1), ["https://a.example"]):
            with self.assertRaises(MediaError):
                emailshot.clean("<p>x</p>", hosts)


class Script(unittest.TestCase):
    def test_a_brief_becomes_chaptered_spoken_lines(self):
        lines = script.from_brief("# Intro\nThis is **the** [kit](https://x.org). It records `media make`!\n\n# How\n- First step\n- Second step\n")
        self.assertEqual([(l.chapter, l.text) for l in lines], [
            ("Intro", "This is the kit."), ("Intro", "It records media make!"), ("How", "First step."), ("How", "Second step.")])

    def test_long_sentences_are_split(self):
        text = "word, " * 80 + "end."
        lines = script.from_text(text)
        self.assertTrue(all(len(l.text) <= script.MAX_LINE_CHARS for l in lines))
        self.assertGreater(len(lines), 1)

    def test_a_receipt_becomes_a_script(self):
        lines = script.from_receipt({"delivered": "Added the media kit. It records demos.", "why": "Ghosts need demos.",
                                     "check_it_yourself": "Run media doctor.", "decisions": [{"what": "Used ffmpeg", "why": "x", "undo": "y"}]})
        self.assertEqual([l.chapter for l in lines], ["What changed", "What changed", "Why", "Check it yourself", "Decisions"])

    def test_empty_and_huge_scripts_are_refused(self):
        with self.assertRaises(MediaError):
            script.from_brief("# Only a title\n")
        with self.assertRaises(MediaError):
            script.from_text("Line. " * (script.MAX_LINES + 1))
        with self.assertRaises(MediaError):
            script.from_receipt([])

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = script.from_brief("# A\nOne. Two.")
            script.save(lines, os.path.join(tmp, "s.json"))
            self.assertEqual(script.load(os.path.join(tmp, "s.json")), lines)
            self.assertEqual(script.as_text(lines), "# A\nOne.\nTwo.\n")


class Audio(unittest.TestCase):
    def test_wav_round_trip_trim_and_join(self):
        loud = audio.Pcm(24000, audio.array.array("h", [8000, -8000] * 2400))
        quiet = audio.silence(0.5, 24000)
        clip = audio.Pcm(24000, quiet.samples + loud.samples + quiet.samples)
        back = audio.from_wav(audio.to_wav(clip))
        self.assertEqual((back.rate, len(back.samples)), (24000, len(clip.samples)))
        trimmed = audio.trim(back)
        self.assertAlmostEqual(trimmed.seconds, 0.2 + 2 * 0.06, delta=0.05)
        track, spans = audio.join([trimmed, trimmed], 0.35, 24000)
        self.assertAlmostEqual(spans[1][0] - spans[0][1], 0.35, places=2)
        self.assertAlmostEqual(spans[0][0], 0.25, places=2)

    def test_resample(self):
        pcm = audio.Pcm(16000, audio.array.array("h", range(1600)))
        self.assertEqual(len(audio.resample(pcm, 24000).samples), 2400)

    def test_not_a_wav(self):
        with self.assertRaises(MediaError):
            audio.from_wav(b"nope")


class Voices(unittest.TestCase):
    def test_the_mock_speaks_and_hears_itself(self):
        v = voice.MockVoice()
        wav = v.synthesize("Hello there, world.", "vector")
        self.assertGreater(audio.from_wav(wav).seconds, 0.5)
        self.assertEqual(v.transcribe(wav), "Hello there, world.")

    def test_names_only(self):
        v = voice.MockVoice()
        for bad in ("Vector", "../x", "", "a" * 40):
            with self.assertRaises(MediaError):
                v.synthesize("hi", bad)
        with self.assertRaises(MediaError):
            v.synthesize("x" * 1001, "vector")

    def test_the_broker_backend_sends_the_grant_and_a_name(self):
        calls = []

        def fake(url, method, body, headers, timeout, **_):
            calls.append((url, method, body, headers))
            if url.endswith("/tts"):
                return 200, {"content-type": "audio/wav"}, audio.to_wav(audio.silence(0.3, 24000))
            if url.endswith("/stt"):
                return 200, {}, json.dumps({"text": "hi", "seconds": 0.3}).encode()
            return 200, {}, json.dumps({"voices": ["default", "vector"]}).encode()

        v = voice.BrokerVoice(grant_mod.parse(GRANT), request=fake)
        v.synthesize("Hi.", "vector")
        self.assertEqual(json.loads(calls[-1][2]), {"text": "Hi.", "voice": "vector"})
        self.assertEqual(calls[-1][3]["Authorization"], "Bearer " + "g" * 43)
        self.assertEqual(v.transcribe(b"RIFF"), "hi")
        self.assertEqual(v.voices(), ["default", "vector"])

    def test_a_refusal_is_an_error(self):
        v = voice.BrokerVoice(grant_mod.parse(GRANT), request=lambda *a, **k: (400, {}, b'{"error":"unknown voice"}'))
        with self.assertRaisesRegex(MediaError, "unknown voice"):
            v.synthesize("Hi.", "nobody")

    def test_the_direct_backend_wraps_pcm(self):
        def fake(url, method, body, headers, timeout, **_):
            self.assertEqual(json.loads(body)["voice"], "bf3fe4beef178e35")
            return 200, {"x-sample-rate": "24000"}, b"\x00\x01" * 2400

        wav = voice.DirectVoice("http://voice:7860", request=fake).synthesize("Hi.", "vector")
        self.assertEqual(audio.from_wav(wav).rate, 24000)
        with self.assertRaises(MediaError):
            voice.DirectVoice("http://voice:7860", request=fake).synthesize("Hi.", "stranger")

    def test_choosing_a_backend(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MediaError):
                voice.from_environment()
            self.assertIsInstance(voice.from_environment(grant=grant_mod.parse(GRANT)), voice.BrokerVoice)
            self.assertIsInstance(voice.from_environment("mock"), voice.MockVoice)
            with self.assertRaises(MediaError):
                voice.from_environment("broker")
        with mock.patch.dict(os.environ, {"SHELL_MEDIA_VOICE_BACKEND": "direct", "SHELL_MEDIA_VOICE_URL": "http://v:7860",
                                          "SHELL_MEDIA_VOICES": '{"bad name": "x"}'}, clear=True):
            with self.assertRaises(MediaError):
                voice.from_environment()


class Narration(unittest.TestCase):
    def test_lines_are_spoken_checked_and_timed(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = script.from_brief("# One\nFirst line here. Second line.\n# Two\nThird.")
            result = narrate.narrate(lines, voice.MockVoice(), "vector", tmp, log=lambda *_: None)
            self.assertEqual(len(result["lines"]), 3)
            self.assertEqual(result["min_score"], 1.0)
            starts = [l["start"] for l in result["lines"]]
            self.assertEqual(starts, sorted(starts))
            self.assertTrue(os.path.exists(os.path.join(tmp, "narration.wav")))
            self.assertAlmostEqual(audio.from_wav(open(os.path.join(tmp, "narration.wav"), "rb").read()).seconds, result["seconds"], places=2)

    def test_a_badly_heard_line_is_spoken_again(self):
        class Mumbles(voice.MockVoice):
            def __init__(self):
                super().__init__()
                self.heard = ["completely wrong words", "First line here."]

            def transcribe(self, wav):
                return self.heard.pop(0) if self.heard else super().transcribe(wav)

        with tempfile.TemporaryDirectory() as tmp:
            result = narrate.narrate(script.from_text("First line here."), Mumbles(), "vector", tmp, log=lambda *_: None)
            self.assertEqual(result["lines"][0]["takes"], 2)
            self.assertEqual(result["lines"][0]["score"], 1.0)

    def test_similarity(self):
        self.assertEqual(narrate.similarity("Hello, world.", "hello world"), 1.0)
        self.assertLess(narrate.similarity("Hello world", "goodbye moon"), 0.5)


class Captions(unittest.TestCase):
    NARRATION = {"schema": 1, "min_score": 0.9, "lines": [
        {"index": 0, "text": "A short line.", "chapter": "Intro", "start": 0.25, "end": 1.25, "score": 1.0},
        {"index": 1, "text": "A much longer line that goes on and on so that it needs to be split into more than one caption cue.",
         "chapter": "Intro", "start": 1.6, "end": 6.6, "score": 0.9},
        {"index": 2, "text": "Last.", "chapter": "End", "start": 15.0, "end": 16.0, "score": 1.0},
    ]}

    def test_cues_fit_and_cover_each_line(self):
        cues = captions.cues(self.NARRATION)
        self.assertTrue(all(len(row) <= 42 for c in cues for row in c["text"].split("\n")))
        self.assertTrue(all(len(c["text"].split("\n")) <= 2 for c in cues))
        second = [c for c in cues if c["line"] == 1]
        self.assertGreater(len(second), 1)
        self.assertAlmostEqual(second[0]["start"], 1.6)
        self.assertAlmostEqual(second[-1]["end"], 6.6, places=2)

    def test_srt_vtt_and_chapters(self):
        cues = captions.cues(self.NARRATION)
        self.assertTrue(captions.srt(cues).startswith("1\n00:00:00,250 --> 00:00:01,250\nA short line.\n"))
        self.assertTrue(captions.vtt(cues).startswith("WEBVTT\n\n00:00:00.250 --> 00:00:01.250\n"))
        marks = captions.chapters(self.NARRATION)
        self.assertEqual(marks, [{"start": 0.0, "title": "Intro"}, {"start": 15.0, "title": "End"}])
        self.assertEqual(captions.chapters_text(marks), "0:00 Intro\n0:15 End\n")
        meta = captions.ffmetadata(marks, 17.0)
        self.assertIn("START=15000\nEND=17000\ntitle=End", meta)
        self.assertTrue(meta.startswith(";FFMETADATA1\n"))

    def test_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = captions.write(self.NARRATION, tmp)
            self.assertEqual(sorted(paths), ["chapters", "json", "srt", "vtt"])
            self.assertEqual(json.load(open(paths["json"]))["min_score"], 0.9)


class Storage(unittest.TestCase):
    def test_names(self):
        for good in ("youtube-16x9.mp4", "loop.gif", "captions.srt", "thumbnail.jpg", "a_b.tar.json"):
            storage.check_name(good)
        for bad in ("../x.mp4", "UP.mp4", "x.exe", "noext", "a/b.mp4", ".mp4"):
            with self.assertRaises(MediaError, msg=bad):
                storage.check_name(bad)

    def test_local_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "loop.gif")
            with open(source, "wb") as handle:
                handle.write(b"GIF89a")
            item = storage.LocalStore(os.path.join(tmp, "store")).put(source, "loop.gif")
            self.assertEqual(item["key"], "local/loop.gif")
            self.assertEqual(item["sha256"], hashlib.sha256(b"GIF89a").hexdigest())

    def test_broker_store_checks_what_was_stored(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "a.png")
            with open(source, "wb") as handle:
                handle.write(b"\x89PNG")
            digest = hashlib.sha256(b"\x89PNG").hexdigest()

            def fake(url, method, body, headers, timeout, **_):
                self.assertEqual((method, headers["Content-Type"]), ("PUT", "image/png"))
                self.assertTrue(url.endswith("/v1/media/objects/a.png"))
                return 200, {}, json.dumps({"key": "biz/1-1/a.png", "bucket": "agent-media", "bytes": 4, "sha256": digest}).encode()

            store = storage.BrokerStore(grant_mod.parse(GRANT), request=fake)
            self.assertEqual(store.put(source, "a.png")["key"], "biz/1-1/a.png")
            self.assertEqual((store.bucket, store.prefix), ("agent-media", "biz/1-1/"))
            wrong = storage.BrokerStore(grant_mod.parse(GRANT), request=lambda *a, **k: (200, {}, json.dumps({"key": "biz/1-1/a.png", "sha256": "0"}).encode()))
            with self.assertRaisesRegex(MediaError, "checksum"):
                wrong.put(source, "a.png")

    def test_an_oversize_file_is_not_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "big.mp4")
            with open(source, "wb") as handle:
                handle.truncate(storage.MAX_OBJECT_BYTES + 1)
            store = storage.BrokerStore(grant_mod.parse(GRANT), request=lambda *a, **k: self.fail("sent"))
            with self.assertRaisesRegex(MediaError, "at most"):
                store.put(source, "big.mp4")


class Grant(unittest.TestCase):
    def test_parse_and_load(self):
        g = grant_mod.parse(GRANT)
        self.assertNotIn("g" * 43, repr(g))
        for bad in ({**GRANT, "grant": "short"}, {**GRANT, "url": "file:///etc"}, {**GRANT, "expires_at": "soon"}):
            with self.assertRaises(MediaError):
                grant_mod.parse(bad)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "grant.json")
            self.assertIsNone(grant_mod.load(path))
            json.dump(GRANT, open(path, "w"))
            self.assertEqual(grant_mod.load(path).url, GRANT["url"])


class Manifest(unittest.TestCase):
    def test_merges_and_writes_to_agent_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, agent = os.path.join(tmp, "out"), os.path.join(tmp, "agent")
            item = {"name": "a.gif", "kind": "loop", "key": "b/1-1/a.gif", "bytes": 3, "sha256": "x", "content_type": "image/gif", "path": "/x"}
            with mock.patch.dict(os.environ, {"AGENT_OUT": agent}):
                written = manifest.record(out, "broker", "agent-media", [item])
                manifest.record(out, "broker", "agent-media", [{**item, "name": "b.gif", "key": "b/1-1/b.gif"}])
            self.assertEqual(len(written), 2)
            data = json.load(open(os.path.join(agent, "media.json")))
            self.assertEqual([i["key"] for i in data["items"]], ["b/1-1/a.gif", "b/1-1/b.gif"])
            self.assertNotIn("path", data["items"][0])
            # Each entry keeps the file's SHA-256: the receipt lists it, the
            # tick records it, and a proof edition is sealed with it.
            self.assertEqual(data["items"][0]["sha256"], "x")


class Display(unittest.TestCase):
    def test_the_inherited_display_is_refused(self):
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}):
            with self.assertRaises(MediaError):
                display.check_named(":0")
            self.assertEqual(display.check_named(":99"), ":99")
        with self.assertRaises(MediaError):
            display.check_named("localhost:0")


class Cli(unittest.TestCase):
    def test_narrate_needs_exactly_one_source(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(cli.main(["narrate", "--voice-backend", "mock", "-o", "/tmp/x"]), 1)
            self.assertEqual(cli.main(["narrate", "--text", "a", "--brief", "b", "-o", "/tmp/x"]), 1)

    def test_narrate_and_caption_with_the_mock(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("builtins.print"):
            self.assertEqual(cli.main(["narrate", "--text", "Hello there. This is a test.", "--voice-backend", "mock", "-o", tmp]), 0)
            self.assertEqual(cli.main(["caption", os.path.join(tmp, "narration.json"), "-o", tmp]), 0)
            self.assertTrue(open(os.path.join(tmp, "captions.srt")).read().startswith("1\n"))

    def test_render_hands_the_judge_a_picture_and_stores_it_as_a_render(self):
        """`media render`: render-<n> and renders.json in the run's output for
        the design judge (scripts/agentlib/visionjudge.py), and, with a store,
        a stored file of kind `render` with its state and caption."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch("builtins.print"):
            picture = os.path.join(tmp, "after.png")
            with open(picture, "wb") as handle:
                handle.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)
            out, store = os.path.join(tmp, "out"), os.path.join(tmp, "store")
            with mock.patch.dict(os.environ, {"SHELL_MEDIA_STORE": "local", "SHELL_MEDIA_STORE_DIR": store, "AGENT_OUT": out}):
                self.assertEqual(cli.main(["render", picture, "--state", "before", "--caption", "The room  today"]), 0)
                self.assertEqual(cli.main(["render", picture, "--state", "after", "--caption", "The room with cards", "--no-upload"]), 0)
            with open(os.path.join(out, "renders.json")) as handle:
                self.assertEqual(json.load(handle), [{"n": 1, "state": "before", "caption": "The room today"}, {"n": 2, "state": "after", "caption": "The room with cards"}])
            self.assertTrue(os.path.isfile(os.path.join(out, "render-2")))
            with open(os.path.join(out, "media.json")) as handle:
                stored = json.load(handle)["items"]
            self.assertEqual([(i["name"], i["kind"], i["state"], i["caption"]) for i in stored], [("render-1-before.png", "render", "before", "The room today")])
            script = os.path.join(tmp, "x.sh")
            with open(script, "w") as handle:
                handle.write("#!/bin/sh\n")
            with mock.patch("sys.stderr"), mock.patch.dict(os.environ, {"AGENT_OUT": out}):
                self.assertEqual(cli.main(["render", script, "--state", "after", "--caption", "x"]), 1, "only pictures")


if __name__ == "__main__":
    unittest.main()
