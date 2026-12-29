"""Check how Custom emoji describes the optional download packs."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "sessions.md"
PACKS = ROOT / "sessions" / "emoji_packs"


class PackNote(unittest.TestCase):
    def ship_sentences(self):
        """The "What may ship." line, as {intro: [pack names]} per sentence."""
        text = DOC.read_text(encoding="utf-8")
        section = text.split("\n## Custom emoji\n", 1)[1].split("\n## ", 1)[0]
        line = next(ln for ln in section.splitlines() if ln.startswith("- **What may ship.**"))
        body = line.split("**", 2)[2]
        sentences = {}
        for sentence in re.split(r"(?<=\.)\s+", body.strip()):
            if ":" not in sentence:
                continue
            intro, listed = sentence.split(":", 1)
            names = re.split(r",\s*(?:and\s+)?|\s+and\s+", listed.strip().rstrip("."))
            sentences[intro.strip()] = [n.strip() for n in names if n.strip()]
        return sentences

    def test_the_download_packs_are_introduced_as_planned(self):
        sentences = self.ship_sentences()
        downloads = [intro for intro in sentences if "download" in intro.lower()]
        self.assertEqual(len(downloads), 1, sentences)
        intro = downloads[0]
        # A reader must be told these packs are planned, not available today.
        self.assertRegex(intro.lower(), r"\bplanned\b", intro)
        # The list itself is the one the issue names, untouched.
        self.assertEqual(
            set(sentences[intro]),
            {"OpenMoji", "Noto's", "Fluent's animated sets", "Blobmoji"},
        )
        # No pack is both planned and listed as shipped.
        shipped = [i for i in sentences if i.lower().startswith("shipped")]
        self.assertEqual(len(shipped), 1, sentences)
        self.assertFalse(set(sentences[intro]) & set(sentences[shipped[0]]))

    def test_no_planned_pack_is_bundled(self):
        # The doc says none of the planned packs is in the image: keep that true.
        bundled = sorted(PACKS.glob("*/pack.json"))
        self.assertTrue(bundled)
        for path in bundled:
            data = json.loads(path.read_text(encoding="utf-8"))
            words = " ".join(
                [path.parent.name, data["pack"].get("display_name", ""), data["upstream"]["repository"]]
            ).lower()
            for planned in ("openmoji", "blobmoji", "animated"):
                self.assertNotIn(planned, words, path)
