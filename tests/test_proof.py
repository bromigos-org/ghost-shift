"""A change's proof as data (agentlib/proof.py): a run's stored media read as
before/after pairs, loops and demos, for the receipt, the card and the posts."""

import unittest

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import proof, receipt

SHA = "a" * 64


def item(name: str, kind: str, state: str = "", caption: str = "", run: str = "4242-1") -> dict:
    out = {"name": name, "key": f"bromigos/{run}/{name}", "kind": kind, "bytes": 2048, "sha256": SHA}
    if state:
        out["state"] = state
    if caption:
        out["caption"] = caption
    return out


class Build(unittest.TestCase):
    def test_pairs_framed_first_then_the_raw_renders(self):
        items = [
            item("render-1-before.png", "render", "before", "The room today"),
            item("render-2-after.png", "render", "after", "The room with cards"),
            item("frame-1-before.png", "image", "before", "Today"),
            item("frame-2-after.png", "image", "after", "With the line"),
            item("loop.webp", "loop"), item("loop.gif", "loop"),
            item("youtube-16x9.mp4", "video"), item("vertical-9x16.mp4", "video"), item("thumbnail.jpg", "thumbnail"),
        ]
        got = proof.build("agent-media", items)
        self.assertEqual(got["schema"], 1)
        self.assertEqual(got["bucket"], "agent-media")
        self.assertEqual([(p["before"]["name"], p["after"]["name"]) for p in got["pairs"]],
                         [("frame-1-before.png", "frame-2-after.png"), ("render-1-before.png", "render-2-after.png")])
        self.assertEqual(got["pairs"][0]["after"]["caption"], "With the line")
        self.assertEqual([r["name"] for r in got["loops"]], ["loop.gif", "loop.webp"], "the GIF first: it plays in a pull request")
        self.assertEqual(got["demo"]["name"], "youtube-16x9.mp4")
        self.assertEqual(got["vertical"]["name"], "vertical-9x16.mp4")
        self.assertEqual(got["stills"], [])
        self.assertEqual(got["videos"], [])
        self.assertEqual(proof.summary(got), "2 before/after pairs, a looping GIF, a narrated demo and a vertical cut")

    def test_a_picture_without_a_partner_is_a_still(self):
        got = proof.build("agent-media", [item("frame-1-after.png", "image", "after", "Done"), item("frame-2-other.png", "image", "other"),
                                          item("shot.png", "screenshot")])
        self.assertEqual(got["pairs"], [])
        self.assertEqual([r["name"] for r in got["stills"]], ["frame-1-after.png", "frame-2-other.png", "shot.png"])
        self.assertEqual(proof.summary(got), "3 pictures")
        self.assertEqual(proof.summary(proof.build("b-1", [item("frame-1-after.png", "image", "after")])), "a picture")

    def test_what_does_not_fit_is_left_out(self):
        bad = [
            "not an object", {"key": "bromigos/4242-1/a.png"},
            dict(item("a.png", "image"), key="../4242-1/a.png"),
            dict(item("a.png", "image"), key="https://lab.example/a.png"),
            dict(item("a.png", "image"), sha256="zz"),
            dict(item("a.png", "image"), bytes=True),
            dict(item("a.png", "image"), bytes=0),
        ]
        self.assertTrue(proof.empty(proof.build("agent-media", bad)))
        self.assertEqual(proof.summary(proof.build("agent-media", bad)), "")
        self.assertEqual(proof.lines(proof.build("agent-media", bad)), [])
        self.assertTrue(proof.empty(proof.build("agent-media", "not a list")))
        self.assertTrue(proof.empty(None))
        odd = proof.build("Bad Bucket", [dict(item("a.png", "<script>", "sideways", "a <b>`c`</b>\nline"))])
        self.assertEqual(odd["bucket"], "")
        self.assertEqual(odd["stills"], [])
        self.assertEqual(odd["videos"], [])
        ref = proof.build("agent-media", [item("frame-1-after.png", "image", "after", "a <b>`c`</b>\nline")])["stills"][0]
        self.assertEqual(ref["caption"], "a b c /b line")
        twice = proof.build("agent-media", [item("loop.gif", "loop"), item("loop.gif", "loop")])
        self.assertEqual(len(twice["loops"]), 1)

    def test_lines_carry_keys_and_captions_and_no_host(self):
        got = proof.build("agent-media", [item("frame-1-before.png", "image", "before", "Today"), item("frame-2-after.png", "image", "after", "After"),
                                          item("loop.gif", "loop"), item("youtube-16x9.mp4", "video")])
        text = "\n".join(proof.lines(got))
        self.assertIn("- Pair 1: before `frame-1-before.png` Today (`bromigos/4242-1/frame-1-before.png`); after `frame-2-after.png` After", text)
        self.assertIn("- Loop: `loop.gif` (`bromigos/4242-1/loop.gif`)", text)
        self.assertIn("- Narrated demo: `youtube-16x9.mp4`", text)
        self.assertNotIn("http", text)

    def test_the_session_stores_payloads_read_the_same(self):
        """artifact.recorded payloads (agentlib/sessions.py media_events) carry
        the same fields, plus the bucket and the ticket's place."""
        payloads = [dict(item("frame-1-before.png", "image", "before", "Today"), bucket="agent-media", repo="bromigos-org/x", issue=7, ledger="Reviews"),
                    dict(item("frame-2-after.png", "image", "after", "After"), bucket="agent-media", repo="bromigos-org/x", issue=7, ledger="Reviews")]
        self.assertEqual(proof.summary(proof.build("agent-media", payloads)), "1 before/after pair")


class InTheReceipt(unittest.TestCase):
    def test_the_media_section_shows_state_caption_and_the_proof_line(self):
        stored = [item("frame-1-before.png", "image", "before", "Today"), item("frame-2-after.png", "image", "after", "With the line"),
                  item("loop.gif", "loop")]
        body = receipt.render({"delivered": "x"}, "", [["bundle", "passed", ""]], [], "x", media=("agent-media", stored))
        section = body.split("**Media**")[1].split("**Decisions made**")[0]
        self.assertIn("Proof: 1 before/after pair and a looping GIF.", section)
        self.assertIn("- `frame-1-before.png` (image, before, 2 KiB): `bromigos/4242-1/frame-1-before.png` · Today", section)
        self.assertIn("- `loop.gif` (loop, 2 KiB): `bromigos/4242-1/loop.gif`", section)


if __name__ == "__main__":
    unittest.main()
