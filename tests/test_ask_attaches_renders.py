"""A work run's design question carries what it asks about (ticket 5780, a part of ticket 734): when a ghost asks a
`design` question with the `ghosts` tool and names nothing to look at, the tool attaches the run's own stored before
and after renders (the media kit's `$AGENT_OUT/media.json`, shell/shellmedia/manifest.py: the `media render` files the
design judge scores, else the framed proofs), so the card shows them. A question that names its own look, any other
category, or a run with nothing stored is sent as written. The look it builds is checked against the session store's
own rule (sessions/sessions.py `_request_payload`), so the tool never attaches what the store would refuse. The tool's
`ask` itself, through the real broker into the real store, is sessions/tests/test_card_media.py's: nothing here stands
in for the broker."""

import json
import os
import sys
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)

import ghosts_mcp
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessions"))
import sessions as store  # noqa: E402

QUESTION = {"key": "theme", "category": "design", "question": "Ship the Wick theme?", "expires_in": 3600,
            "options": [{"id": "ship", "label": "Ship it", "kind": "choose"}, {"id": "change", "label": "Change it", "kind": "decline"}]}


# A theme's swatches and a diff, as a ghost attaches them by hand.
HAND = [{"kind": "palette", "caption": "Wick", "option": "ship", "swatches": [{"hex": "#39ff14", "name": "Phosphor"}, {"hex": "#0b0f14"}]},
        {"kind": "diff", "key": "bromigos/5780-1/changes.diff", "caption": "The colours", "files": [{"path": "a/b.toml", "lines": "3-9"}]}]


def item(name, state, caption=None, run="5780-1", company="bromigos"):
    out = {"name": name, "kind": "image", "key": f"{company}/{run}/{name}", "bytes": 1200, "sha256": "d" * 64, "content_type": "image/png", "state": state}
    if caption:
        out["caption"] = caption
    return out


class RunRenders(unittest.TestCase):
    def out(self, items):
        folder = mkdtemp()
        with open(os.path.join(folder, "media.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "store": "broker", "bucket": "agent-media", "items": items}, handle)
        return folder

    def store_takes(self, look):
        store._request_payload("request.opened", {"category": "design", "question": QUESTION["question"],
                                                  "options": [{**o, "effect": o["label"]} for o in QUESTION["options"]],
                                                  "expires_at": "2026-12-30T00:00:00Z", "look": look})

    def test_a_design_question_without_a_look_carries_the_runs_renders(self):
        folder = self.out([item("render-1.png", "before", "The bar, before"), item("render-2.png", "after", "The bar, after"),
                           item("frame-1-after.png", "after", "Framed"), item("voice.wav", "other"),
                           {"name": "notes.md", "kind": "file", "key": "bromigos/5780-1/notes.md", "bytes": 10, "sha256": "d" * 64}])
        sent = ghosts_mcp.with_run_renders(dict(QUESTION), folder)
        self.assertEqual(sent["look"], [{"kind": "picture", "key": "bromigos/5780-1/render-1.png", "caption": "The bar, before"},
                                        {"kind": "picture", "key": "bromigos/5780-1/render-2.png", "caption": "The bar, after"}],
                         "the raw renders the judge scores, before then after; never a framed copy beside them, a sound or a file")
        self.store_takes(sent["look"])

    def test_framed_proofs_when_there_are_no_raw_renders_and_never_more_than_a_card_holds(self):
        frames = [item(f"frame-{n}-before.png", "before") for n in range(1, 6)] + [item(f"frame-{n}-after.png", "after") for n in range(6, 11)]
        look = ghosts_mcp.run_renders(self.out(frames))
        self.assertEqual(len(look), ghosts_mcp.MAX_LOOK)
        self.assertEqual([i["key"].rsplit("/", 1)[1] for i in look],
                         ["frame-3-before.png", "frame-4-before.png", "frame-5-before.png", "frame-8-after.png", "frame-9-after.png", "frame-10-after.png"])
        self.assertEqual({i["caption"] for i in look}, {"Before", "After"}, "an uncaptioned render says which side it is")
        self.store_takes(look)
        only_after = ghosts_mcp.run_renders(self.out([item(f"render-{n}.png", "after") for n in range(1, 9)]))
        self.assertEqual([i["key"].rsplit("/", 1)[1] for i in only_after], [f"render-{n}.png" for n in range(3, 9)])

    def test_what_is_sent_as_written(self):
        folder = self.out([item("render-1.png", "after")])
        own = {**QUESTION, "look": [{"kind": "page", "page": "pg_" + "a" * 26, "caption": "The spec"}]}
        self.assertIs(ghosts_mcp.with_run_renders(own, folder), own, "a question that names its own look keeps it")
        clarify = {**QUESTION, "category": "clarify"}
        self.assertIs(ghosts_mcp.with_run_renders(clarify, folder), clarify, "only a design question gets the renders")
        self.assertNotIn("look", ghosts_mcp.with_run_renders(dict(QUESTION), mkdtemp()), "no media.json: nothing to attach")
        self.assertNotIn("look", ghosts_mcp.with_run_renders(dict(QUESTION), ""), "no AGENT_OUT: nothing to attach")
        # A key that is not a stored picture of the shape the store takes (a web address, an svg, a key not ending in its name).
        odd = self.out([{**item("a.png", "after"), "key": "https://example.com/a.png"}, item("a.svg", "after"),
                        {**item("b.png", "after"), "key": "bromigos/5780-1/c.png"}])
        self.assertEqual(ghosts_mcp.run_renders(odd), [])

    def test_a_manifest_that_cannot_be_read_is_said_never_taken_for_none(self):
        # No media.json is a run that stored nothing; one that is there but cannot be read, is not JSON or holds no
        # list of items is said (ManifestUnreadable), so the ask can say its renders were not attached.
        cases = {"not JSON": "{not json", "no list of items": json.dumps({"schema": 1, "items": {"render-1.png": "after"}}),
                 "not an object": json.dumps(["render-1.png"])}
        for why, text in cases.items():
            folder = mkdtemp()
            with open(os.path.join(folder, "media.json"), "w", encoding="utf-8") as handle:
                handle.write(text)
            with self.subTest(why=why), self.assertRaises(ghosts_mcp.ManifestUnreadable) as caught:
                ghosts_mcp.with_run_renders(dict(QUESTION), folder)
            self.assertIn("media.json", str(caught.exception))
        unreadable = mkdtemp()
        os.mkdir(os.path.join(unreadable, "media.json"))   # there, but not a file: open() fails with IsADirectoryError
        with self.assertRaises(ghosts_mcp.ManifestUnreadable):
            ghosts_mcp.run_renders(unreadable)
        self.assertEqual(ghosts_mcp.run_renders(mkdtemp()), [], "no media.json at all: nothing stored, nothing said")

    def test_the_tools_schema_takes_palettes_and_diffs_and_refuses_what_the_store_refuses(self):
        # What a model may send is what the tool advertises: a whole ask carrying a palette and a diff is valid against
        # the tool's own input schema, read by a JSON Schema validator (as the MCP client validates the call), and the
        # schema refuses a colour by name (as the store does, sessions/sessions.py LOOK_HEX_RE), a kind it does not
        # offer and a field no item carries.
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema is not installed (CI's test venv has it: scripts/mcp-requirements.txt)")
        (tool,) = [t for t in ghosts_mcp.TOOLS if t["name"] == "ask"]
        validator = jsonschema.validators.validator_for(tool["inputSchema"])(tool["inputSchema"])
        validator.validate({**QUESTION, "look": HAND})
        for bad, why in (([{**HAND[0], "swatches": [{"hex": "green"}]}], "a colour by name"),
                         ([{"kind": "link", "key": "bromigos/5780-1/a.png", "caption": "x"}], "a kind not offered"),
                         ([{**HAND[1], "url": "https://example.com/x.diff"}], "a field no item carries"),
                         ([{**HAND[1], "files": [{"lines": "3-9"}]}], "a changed file with no path")):
            with self.subTest(why=why), self.assertRaises(jsonschema.ValidationError):
                validator.validate({**QUESTION, "look": bad})


if __name__ == "__main__":
    unittest.main()
