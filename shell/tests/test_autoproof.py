"""`media proof` (shell/shellmedia/autoproof.py; docs/media.md, "Proof of a
change"): a framed before/after pair, a looping GIF and a narrated demo,
each attached as this run's proof, each made only when this run has not
stored it yet.

The unit tests need only the standard library: the frame's drawing
(Chromium) and the two clips (ffmpeg) are stood in for. The stand-ins refuse
what the real steps refuse: the frame's picture checks run for real
(frame.load), and the clips' stand-in reads its pictures with the same
structural check the real one does first (still.inspect, which still.load
runs before ffmpeg: shell/shellmedia/still.py `load`), so a WebP or a
broken file is refused there as it would be for real. The end-to-end test
draws everything for real (ffmpeg, headless Chromium, the mock voice) and
is skipped without them, unless SHELL_MEDIA_E2E_REQUIRED=1 (CI's image).

    python3 -m unittest discover -s shell/tests -p test_autoproof.py
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

from shellmedia import MediaError, autoproof, cli, frame, record, still, storage  # noqa: E402

from agentlib import proof as proof_mod  # noqa: E402 - the engine's proof reader, which the names are made for

REQUIRED = os.environ.get("SHELL_MEDIA_E2E_REQUIRED") == "1"
PREFIX = "bromigos/4242-1/"


def png(width: int, height: int, colour=(40, 160, 90)) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes(colour) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows))
            + chunk(b"IEND", b""))


def real_webp(test, folder: str, source_png: str) -> str:
    """A real, decodable WebP made from a PNG by ffmpeg's libwebp. Without
    ffmpeg or its WebP encoder the test is skipped (a failure in CI's image,
    SHELL_MEDIA_E2E_REQUIRED=1)."""
    from shellmedia import ffmpeg  # noqa: PLC0415
    if shutil.which("ffmpeg") is None or not ffmpeg.has_encoder("libwebp"):
        if REQUIRED:
            test.fail("ffmpeg with libwebp is missing, and SHELL_MEDIA_E2E_REQUIRED=1")
        test.skipTest("ffmpeg with libwebp is not installed here")
    path = os.path.join(folder, os.path.splitext(os.path.basename(source_png))[0] + ".webp")
    ffmpeg.run(["-i", source_png, "-c:v", "libwebp", "-lossless", "1", "-frames:v", "1", path])
    return path


def write(folder: str, name: str, data: bytes) -> str:
    path = os.path.join(folder, name)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def fake_render(page_html, size, path):
    """Chromium's stand-in: a real PNG of the asked size (frame.render)."""
    with open(path, "wb") as handle:
        handle.write(png(size[0] // 10, size[1] // 10))
    return path


class Clips:
    """The two clips' stand-in. Like the real ones, each reads the framed
    pictures first with still.inspect (still.load's own check), so only a
    PNG or a JPEG gets through; it writes a file with the real format's
    magic, and can be told to fail."""

    def __init__(self, fail_demo=False):
        self.loops, self.demos, self.fail_demo = [], [], fail_demo

    @staticmethod
    def _read(path):
        with open(path, "rb") as handle:
            data = handle.read()
        still.inspect(path, data)
        return data

    def loop(self, before_png, after_png, out, work):
        self._read(before_png), self._read(after_png)
        self.loops.append((before_png, after_png))
        return write(os.path.dirname(out), os.path.basename(out), b"GIF89a" + b"\x00" * 32)

    def demo(self, before_png, after_png, out, work, lines, voice, voice_name, verify, log):
        self._read(before_png), self._read(after_png)
        if not lines:
            raise AssertionError("a demo is narrated")
        self.demos.append((before_png, after_png, [line.text for line in lines], voice_name))
        if self.fail_demo:
            raise MediaError("ffmpeg failed: the stand-in's demo")
        return write(os.path.dirname(out), os.path.basename(out), b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)


class Proof(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="proof-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "agent-out")
        self.store_dir = os.path.join(self.tmp, "store")
        self.before = write(self.tmp, "before.png", png(64, 40, (200, 40, 40)))
        self.after = write(self.tmp, "after.png", png(64, 40, (40, 200, 40)))
        env = mock.patch.dict(os.environ, {"AGENT_OUT": self.out, "SHELL_MEDIA_STORE": "local", "SHELL_MEDIA_STORE_DIR": self.store_dir})
        env.start()
        self.addCleanup(env.stop)

    def run_proof(self, *extra, clips=None, store_prefix=PREFIX, expect=0, out=None, real_decode=False):
        """`real_decode`: the pictures go through the real frame.decodes
        (ffmpeg); otherwise it is stood in for, and only frame.load's checks run."""
        clips = clips or Clips()
        store = storage.LocalStore(self.store_dir, prefix=store_prefix)
        decodes = mock.patch.object(frame, "decodes", wraps=frame.decodes) if real_decode else mock.patch.object(frame, "decodes")
        with mock.patch.object(frame, "render", side_effect=fake_render) as drawn, decodes as self.decoded, \
                mock.patch.object(autoproof, "make_loop", side_effect=clips.loop), mock.patch.object(autoproof, "make_demo", side_effect=clips.demo), \
                mock.patch.object(storage, "from_environment", return_value=store), mock.patch("builtins.print") as said:
            code = cli.main(["proof", "--title", "Cards say why they wait", "--before-caption", "No reason shown",
                             "--after-caption", "One plain line on every waiting card", "--voice-backend", "mock", "-o", out or self.out, *extra])
        self.assertEqual(code, expect)
        errors = "".join(str(c.args[0]) for c in said.call_args_list if c.args and c.kwargs.get("file") is sys.stderr)
        self.said = [str(c.args[0]) for c in said.call_args_list if c.args]
        return clips, drawn, errors

    def items(self):
        with open(os.path.join(self.out, "media.json"), encoding="utf-8") as handle:
            return json.load(handle)["items"]

    def test_makes_and_attaches_all_four(self):
        clips, drawn, _ = self.run_proof("--before", self.before, "--after", self.after)
        items = self.items()
        self.assertEqual([(i["name"], i["kind"], i.get("state"), i.get("caption")) for i in items], [
            ("frame-proof-before.png", "image", "before", "No reason shown"),
            ("frame-proof-after.png", "image", "after", "One plain line on every waiting card"),
            ("loop-proof.gif", "loop", None, "Cards say why they wait: before, then after"),
            ("youtube-proof.mp4", "video", None, "Cards say why they wait: narrated demo")])
        for item in items:
            self.assertTrue(os.path.isfile(os.path.join(self.store_dir, item["key"])), item["name"])
        self.assertEqual(drawn.call_count, 2)
        # Both framed, each as one side with its own label: the title says which.
        pages = [c.args[0] for c in drawn.call_args_list]
        self.assertIn(">Before<", pages[0])
        self.assertIn(">After<", pages[1])
        framed = (os.path.join(self.out, "frame-proof-before.png"), os.path.join(self.out, "frame-proof-after.png"))
        self.assertEqual(clips.loops, [framed])
        self.assertEqual(clips.demos[0][:2], framed)
        self.assertEqual(clips.demos[0][3], "vector")
        self.assertIn("One plain line on every waiting card", " ".join(clips.demos[0][2]), "narrated from the title and captions by default")
        # The engine's own proof reader sees one pair, a looping GIF and a narrated demo.
        built = proof_mod.build("media", items)
        self.assertEqual(proof_mod.summary(built), "1 before/after pair, a looping GIF and a narrated demo")
        self.assertEqual((built["pairs"][0]["before"]["name"], built["pairs"][0]["after"]["name"]), ("frame-proof-before.png", "frame-proof-after.png"))
        with open(os.path.join(self.out, "proof.json"), encoding="utf-8") as handle:
            listing = json.load(handle)
        self.assertEqual([(k, p["made"], p["key"]) for k, p in listing["parts"].items()],
                         [(k, True, PREFIX + autoproof.NAMES[k]) for k in autoproof.ORDER])

    def test_after_is_captured_from_a_page(self):
        def shot(url, out, size=None, full_page=False, wait=1.0):
            return write(os.path.dirname(out), os.path.basename(out), png(size[0] // 8, size[1] // 8))

        with mock.patch.object(record, "shot_url", side_effect=shot) as taken:
            self.run_proof("--before", self.before, "--url", "http://127.0.0.1:8000/cards")
        self.assertEqual(taken.call_args.args, ("http://127.0.0.1:8000/cards", os.path.join(self.out, "captured-after.png")))
        self.assertEqual(taken.call_args.kwargs["size"], (1280, 720))
        self.assertEqual([i["name"] for i in self.items()], [autoproof.NAMES[k] for k in autoproof.ORDER])

    def test_after_is_captured_from_an_app_on_a_virtual_display(self):
        def shot(out, display=None, size=None, command=None, warmup=3.0):
            return write(os.path.dirname(out), os.path.basename(out), png(80, 45))

        with mock.patch.object(record, "shot_display", side_effect=shot) as taken:
            self.run_proof("--before", self.before, "--display", "-c", "xclock")
        self.assertEqual(taken.call_args.args, (os.path.join(self.out, "captured-after.png"),))
        self.assertEqual(taken.call_args.kwargs["command"], "xclock")
        self.assertEqual(len(self.items()), 4)

    def test_a_proof_needs_a_before_and_an_after(self):
        _, drawn, errors = self.run_proof("--after", self.after, expect=1)
        self.assertIn("a proof needs a before picture", errors)
        _, drawn2, errors = self.run_proof("--before", self.before, expect=1)
        self.assertIn("a proof needs an after picture", errors)
        drawn2.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(self.out, "media.json")))

    def test_retry_makes_only_what_is_missing(self):
        """A demo that failed leaves the frames and the loop stored; the
        retry makes the demo alone, from the very frames stored, and stores
        nothing twice."""
        failed, _, errors = self.run_proof("--before", self.before, "--after", self.after, clips=Clips(fail_demo=True), expect=1)
        self.assertIn("the stand-in's demo", errors)
        self.assertEqual([i["name"] for i in self.items()], ["frame-proof-before.png", "frame-proof-after.png", "loop-proof.gif"])
        clips, drawn, _ = self.run_proof("--before", self.before, "--after", self.after)
        drawn.assert_not_called()
        self.assertEqual(clips.loops, [])
        self.assertEqual(len(clips.demos), 1)
        self.assertEqual([i["name"] for i in self.items()], [autoproof.NAMES[k] for k in autoproof.ORDER])
        with open(os.path.join(self.out, "proof.json"), encoding="utf-8") as handle:
            made = {k: p["made"] for k, p in json.load(handle)["parts"].items()}
        self.assertEqual(made, {"before": False, "after": False, "loop": False, "demo": True})
        # Everything stored: nothing is made at all.
        clips, drawn, _ = self.run_proof("--before", self.before, "--after", self.after)
        drawn.assert_not_called()
        self.assertEqual((clips.loops, clips.demos), ([], []))

    def _store_before_frame(self, local_copy: bytes | None):
        """This run stored frame-proof-before.png already; its local copy is
        `local_copy` (None: gone)."""
        os.makedirs(self.out)
        framed = write(self.tmp, "stored-before.png", png(160, 100, (10, 20, 30)))
        stored = storage.LocalStore(self.store_dir, prefix=PREFIX).put(framed, "frame-proof-before.png")
        stored.update(kind="image", state="before")
        with open(os.path.join(self.out, "media.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "store": "local", "bucket": "local", "items": [stored]}, handle)
        if local_copy is not None:
            write(self.out, "frame-proof-before.png", local_copy)
        return stored

    def _counted_puts(self):
        puts, real_put = [], storage.LocalStore.put

        def counted(store, path, name):
            puts.append(name)
            return real_put(store, path, name)
        return puts, mock.patch.object(storage.LocalStore, "put", counted)

    def test_retry_with_one_frame_stored_stores_only_the_other(self):
        """Each asset alone: the stored before, whose local copy is the very
        file stored, is neither drawn nor stored again; the clips use it."""
        stored = self._store_before_frame(png(160, 100, (10, 20, 30)))
        puts, counting = self._counted_puts()
        with counting:
            clips, drawn, _ = self.run_proof("--before", self.before, "--after", self.after)
        self.assertEqual(puts, ["frame-proof-after.png", "loop-proof.gif", "youtube-proof.mp4"])
        self.assertEqual(drawn.call_count, 1, "only the after is drawn")
        self.assertEqual(clips.loops, [(os.path.join(self.out, "frame-proof-before.png"), os.path.join(self.out, "frame-proof-after.png"))])
        items = self.items()
        self.assertEqual([i["name"] for i in items], [autoproof.NAMES[k] for k in autoproof.ORDER])
        self.assertEqual(items[0]["sha256"], stored["sha256"], "the stored before is kept as it was")

    def test_retry_with_a_stored_frame_gone_or_changed_stops(self):
        """A stored frame is never drawn again, even for the clips: with its
        local copy gone or different, the command stops and makes nothing,
        so the loop and the demo cannot disagree with the attached pair."""
        for label, copy in (("gone", None), ("changed", png(160, 100, (99, 99, 99)))):
            with self.subTest(label):
                shutil.rmtree(self.out, True)
                self._store_before_frame(copy)
                puts, counting = self._counted_puts()
                with counting:
                    clips, drawn, errors = self.run_proof("--before", self.before, "--after", self.after, expect=1)
                self.assertIn("frame-proof-before.png is stored already", errors)
                self.assertIn("is missing or is not the stored file", errors)
                drawn.assert_not_called()
                self.assertEqual((puts, clips.loops, clips.demos), ([], [], []))
                self.assertEqual([i["name"] for i in self.items()], ["frame-proof-before.png"])

    def test_both_manifests_are_checked_in_the_nested_layout(self):
        """docs/media.md's layout: -o "$AGENT_OUT/proof". The output's own
        media.json and AGENT_OUT's are both read before anything is made."""
        nested = os.path.join(self.out, "proof")
        os.makedirs(nested)
        write(nested, "media.json", b"{broken")
        clips, drawn, errors = self.run_proof("--before", self.before, "--after", self.after, out=nested, expect=1)
        self.assertIn(os.path.join(nested, "media.json") + " is not JSON", errors)
        drawn.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(self.out, "media.json")), "nothing stored")
        # A frame listed only in the output's own media.json counts as stored.
        framed = write(nested, "frame-proof-before.png", png(160, 100, (10, 20, 30)))
        kept = storage.LocalStore(self.store_dir, prefix=PREFIX).put(framed, "frame-proof-before.png")
        kept.update(kind="image", state="before")
        with open(os.path.join(nested, "media.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "store": "local", "bucket": "local", "items": [kept]}, handle)
        puts, counting = self._counted_puts()
        with counting:
            self.run_proof("--before", self.before, "--after", self.after, out=nested)
        self.assertEqual(puts, ["frame-proof-after.png", "loop-proof.gif", "youtube-proof.mp4"])
        # The before, listed only in the output's media.json, is now in AGENT_OUT's too, as stored:
        # the list the engine's proof reader reads holds the whole proof.
        self.assertEqual([i["name"] for i in self.items()], [autoproof.NAMES[k] for k in autoproof.ORDER])
        self.assertEqual(self.items()[0]["sha256"], kept["sha256"])
        self.assertEqual(proof_mod.summary(proof_mod.build("media", self.items())), "1 before/after pair, a looping GIF and a narrated demo")
        # And a broken AGENT_OUT media.json stops it too, with the output's fine.
        write(self.out, "media.json", b"[]")
        _, drawn, errors = self.run_proof("--before", self.before, "--after", self.after, out=nested, expect=1)
        self.assertIn(os.path.join(self.out, "media.json") + " is not the kit's media.json", errors)

    def _store_all_four(self, record_dir: str) -> list:
        """The four parts stored, listed in `record_dir`'s media.json only."""
        os.makedirs(record_dir, exist_ok=True)
        items, store = [], storage.LocalStore(self.store_dir, prefix=PREFIX)
        for part in autoproof.ORDER:
            name = autoproof.NAMES[part]
            data = png(160, 100) if name.endswith(".png") else (b"GIF89a" + b"\x00" * 32 if name.endswith(".gif") else b"\x00\x00\x00\x18ftypmp42")
            path = write(record_dir, name, data)
            item = store.put(path, name)
            item["kind"] = autoproof.KINDS[part]
            if part in ("before", "after"):
                item["state"] = part
            items.append(item)
        with open(os.path.join(record_dir, "media.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "store": "local", "bucket": "local", "items": items}, handle)
        return items

    def test_retry_lists_what_one_manifest_lacks_without_storing_again(self):
        """All four stored but listed only in the output's own media.json:
        the retry makes and uploads nothing, and AGENT_OUT's media.json
        (what the receipt and the engine's proof reader read) gets the four
        entries as they were stored."""
        nested = os.path.join(self.out, "proof")
        items = self._store_all_four(nested)
        puts, counting = self._counted_puts()
        with counting:
            clips, drawn, _ = self.run_proof("--before", self.before, "--after", self.after, out=nested)
        self.assertEqual((puts, clips.loops, clips.demos), ([], [], []))
        drawn.assert_not_called()
        agent = self.items()
        self.assertEqual([(i["name"], i["key"], i["sha256"]) for i in agent], [(i["name"], i["key"], i["sha256"]) for i in items])
        self.assertEqual(proof_mod.summary(proof_mod.build("media", agent)), "1 before/after pair, a looping GIF and a narrated demo")

    def test_retry_lists_what_the_output_manifest_lacks(self):
        """The other way round: listed only in AGENT_OUT's media.json, the
        four are written into the output's own media.json, nothing stored again."""
        nested = os.path.join(self.out, "proof")
        items = self._store_all_four(self.out)
        puts, counting = self._counted_puts()
        with counting:
            clips, drawn, _ = self.run_proof("--before", self.before, "--after", self.after, out=nested)
        self.assertEqual((puts, clips.loops, clips.demos), ([], [], []))
        with open(os.path.join(nested, "media.json"), encoding="utf-8") as handle:
            listed = json.load(handle)["items"]
        self.assertEqual([(i["name"], i["key"]) for i in listed], [(i["name"], i["key"]) for i in items])

    def test_capture_address_is_shown_without_sign_in_or_query(self):
        """The log and the frame show scheme, host, port and path only; each
        side shows its own page's address (a given file shows none)."""
        url = "https://someone@127.0.0.1:8000/cards?session=abc123#top"

        def shot(address, out, size=None, full_page=False, wait=1.0):
            return write(os.path.dirname(out), os.path.basename(out), png(160, 90))

        with mock.patch.object(record, "shot_url", side_effect=shot) as taken:
            _, drawn, _ = self.run_proof("--before", self.before, "--url", url)
        self.assertEqual(taken.call_args.args[0], url, "the page itself is asked with its full address")
        pages = [c.args[0] for c in drawn.call_args_list]
        logged = "\n".join(self.said)
        for text in (pages[1], logged):
            self.assertIn("https://127.0.0.1:8000/cards", text)
            for secret in ("someone", "session", "abc123", "#top"):
                self.assertNotIn(secret, text)
        self.assertNotIn("127.0.0.1", pages[0], "the before was a file: no address on its frame")
        self.assertEqual(autoproof.shown_url("http://[::1]:3000/a/b?x=1"), "http://[::1]:3000/a/b")
        self.assertEqual(autoproof.shown_url("http://[bad"), "(an address that does not parse)")

    def test_webp_after_still_gets_its_loop_and_demo(self):
        """The clips read the framed PNGs: a real WebP after, decoded by the
        real frame.decodes (ffmpeg), which still.load refuses, still gets its
        GIF and its demo. Only Chromium's drawing is stood in for here; the
        end-to-end test draws a WebP for real."""
        webp = real_webp(self, self.tmp, self.after)
        with open(webp, "rb") as handle:
            data = handle.read()
        with self.assertRaises(MediaError):
            still.inspect(webp, data)  # what the clips would say of the raw picture
        clips, _, _ = self.run_proof("--before", self.before, "--after", webp, real_decode=True)
        self.assertEqual([c.args[0].mime for c in self.decoded.call_args_list], ["image/png", "image/webp"], "both decoded by ffmpeg")
        self.assertEqual(len(clips.loops), 1)
        self.assertEqual(len(clips.demos), 1)
        self.assertEqual(clips.demos[0][1], os.path.join(self.out, "frame-proof-after.png"))
        self.assertEqual(len(self.items()), 4)

    def test_unreadable_manifest_stops_it_and_says_why(self):
        for text, said in (("{not json", "is not JSON"), ('{"schema": 9, "items": []}', "is not the kit's media.json"),
                           ("[]", "is not the kit's media.json")):
            with self.subTest(text=text):
                os.makedirs(self.out, exist_ok=True)
                write(self.out, "media.json", text.encode())
                clips, drawn, errors = self.run_proof("--before", self.before, "--after", self.after, expect=1)
                self.assertIn(said, errors)
                drawn.assert_not_called()
                self.assertEqual((clips.loops, clips.demos), ([], []))
                with open(os.path.join(self.out, "media.json"), encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), text, "left as it was")
        os.remove(os.path.join(self.out, "media.json"))
        os.mkdir(os.path.join(self.out, "media.json"))
        _, drawn, errors = self.run_proof("--before", self.before, "--after", self.after, expect=1)
        self.assertIn("cannot be read", errors)
        drawn.assert_not_called()

    def test_without_a_store_the_files_stay_here(self):
        clips = Clips()
        with mock.patch.object(frame, "render", side_effect=fake_render), mock.patch.object(frame, "decodes"), \
                mock.patch.object(autoproof, "make_loop", side_effect=clips.loop), mock.patch.object(autoproof, "make_demo", side_effect=clips.demo), \
                mock.patch("builtins.print") as said:
            code = cli.main(["proof", "--title", "T", "--before", self.before, "--after", self.after, "--voice-backend", "mock", "--no-upload",
                             "-o", self.out])
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(os.path.join(self.out, "media.json")))
        for name in autoproof.NAMES.values():
            self.assertTrue(os.path.isfile(os.path.join(self.out, name)), name)
        self.assertTrue(any("not attached" in str(c.args[0]) for c in said.call_args_list))


class TakeSize(unittest.TestCase):
    """The loop's and the demo's takes are drawn at the kit's own take size
    (record.DEFAULT_SIZE, 1280x720, as `media make --still` draws them), not
    at 1920x1080: there ffmpeg's push-in peaked at 0.8 to 1.2 GB (20 to 96
    x264 threads, measured 2026-12-27), past the 768 MiB CI's Docker daemon
    gives a container (lab-infra helm/arc-runners/values.yaml: "The Docker
    daemon gets 1 GiB (768 MiB for containers)"), and the end-to-end test
    failed there. YouTube's export scales the master to 1920x1080 itself."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="proof-size-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.before = write(self.tmp, "before.png", png(64, 40, (200, 40, 40)))
        self.after = write(self.tmp, "after.png", png(64, 40, (40, 200, 40)))

    def _sizes(self, render):
        return [c.kwargs.get("size") for c in render.call_args_list]

    def test_the_loop_takes_are_drawn_at_the_kits_take_size(self):
        with mock.patch.object(still, "load"), mock.patch.object(still, "render") as render, \
                mock.patch.object(autoproof, "_two"), mock.patch.object(autoproof.export_mod, "gif"):
            autoproof.make_loop(self.before, self.after, os.path.join(self.tmp, "loop.gif"), self.tmp)
        self.assertEqual(self._sizes(render), [record.DEFAULT_SIZE] * 2)

    def test_the_demo_takes_are_drawn_at_the_kits_take_size(self):
        from shellmedia import script, voice  # noqa: PLC0415
        lines = script.from_text("Cards now say why they wait.")
        with mock.patch.object(still, "load"), mock.patch.object(still, "render") as render, \
                mock.patch.object(autoproof, "_two"), mock.patch.object(autoproof.cut_mod, "cut"), \
                mock.patch.object(autoproof.export_mod, "youtube"), mock.patch("builtins.print"):
            autoproof.make_demo(self.before, self.after, os.path.join(self.tmp, "demo.mp4"), self.tmp, lines,
                                voice.from_environment("mock", None), "vector", True, lambda _text: None)
        self.assertEqual(self._sizes(render), [record.DEFAULT_SIZE] * 2)


def _missing() -> str:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        return "ffmpeg"
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "playwright"
    return ""


class EndToEnd(unittest.TestCase):
    def test_end_to_end(self):
        """Drawn, cut and stored for real: a PNG before and a WebP after framed by Chromium, the
        loop and the demo by ffmpeg, narrated by the mock voice."""
        missing = _missing()
        if missing:
            if REQUIRED:
                self.fail(f"{missing} is missing, and SHELL_MEDIA_E2E_REQUIRED=1")
            self.skipTest(f"{missing} is not installed here")
        tmp = tempfile.mkdtemp(prefix="proof-e2e-")
        self.addCleanup(shutil.rmtree, tmp, True)
        out, store = os.path.join(tmp, "out"), os.path.join(tmp, "store")
        before = write(tmp, "before.png", png(320, 200, (180, 40, 40)))
        after = real_webp(self, tmp, write(tmp, "after.png", png(320, 200, (40, 180, 90))))  # a WebP, drawn by Chromium for real
        env = {"SHELL_MEDIA_STORE": "local", "SHELL_MEDIA_STORE_DIR": store, "AGENT_OUT": ""}
        with mock.patch.dict(os.environ, env), mock.patch("builtins.print") as said:
            code = cli.main(["proof", "--before", before, "--after", after, "--title", "Cards say why they wait",
                             "--text", "Cards now say why they wait.", "--voice-backend", "mock", "-o", out])
        self.assertEqual(code, 0, "the kit said: " + " | ".join(str(c.args[0]) for c in said.call_args_list if c.args))
        paths = {k: os.path.join(out, n) for k, n in autoproof.NAMES.items()}
        for key in ("before", "after"):
            with open(paths[key], "rb") as handle:
                data = handle.read()
            self.assertEqual(frame.picture_info(data), ("image/png", *frame.SIZES["docs"]))
        with open(paths["loop"], "rb") as handle:
            self.assertEqual(handle.read(6), b"GIF89a")
        probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", paths["demo"]],
                                          capture_output=True, check=True, text=True).stdout)
        codecs = sorted(s["codec_name"] for s in probe["streams"])
        self.assertEqual(codecs, ["aac", "h264"])
        self.assertGreaterEqual(float(probe["format"]["duration"]), autoproof.MIN_DEMO - 0.5)
        loop = json.loads(subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-of", "json", paths["loop"]],
                                         capture_output=True, check=True, text=True).stdout)["streams"][0]
        self.assertGreater(int(loop["nb_read_frames"]), 10, "an animated GIF")
        with open(os.path.join(out, "media.json"), encoding="utf-8") as handle:
            items = json.load(handle)["items"]
        self.assertEqual([i["name"] for i in items], list(autoproof.NAMES.values()))
        for item in items:
            self.assertTrue(os.path.isfile(os.path.join(store, item["key"])))


if __name__ == "__main__":
    unittest.main()
