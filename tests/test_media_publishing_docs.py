"""The media kit's publishing rules (docs/media.md, "Publishing rules"), held against the code they describe: the broker's act parser,
the media port and the kit's cut. If the code drifts from what the rules
say, a test here fails and names the rule to update.

    python3 -m unittest discover -s tests -p test_media_publishing_docs.py -v
"""

import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "broker"))
sys.path.insert(0, str(ROOT / "shell"))

import broker  # noqa: E402
import admin  # noqa: E402
from shellmedia import cut as cut_mod  # noqa: E402

DOC = ROOT / "docs" / "media.md"


# Made up here, not taken from broker/tests: that folder has a test_media of its own, and the suite runs both in one process.
PUBLISH = {
    "name": "publish_video", "tool": "publish_video", "connection": "studio", "outward": True,
    "fields": {"post_id": {"type": "id", "required": True}},
    "answer": {"keys": ["spent"], "types": {"boost_id": {"type": "id"}}},
    "result": {"id": "boost_id"},
    "cost": {"per_call": 20},
}


def parse(spec):
    """One act read by the broker's real configuration parser."""
    data = {"businesses": {"example": {
        "token_url": "https://admin.example/token", "mcp_url": "https://admin.example/mcp", "auth": "basic", "scopes": ["marketing.view"],
        "queries": [{"name": "rules", "tool": "list_rules", "arguments": {}, "any_job": True,
                     "shape": {"keys": ["count"], "dimensions": {}, "max_items": 5}}],
        "connections": {"studio": {"auth": "token", "mcp_url": "https://studio.example/mcp"}},
        "time_zone": "America/Los_Angeles", "acts_switch": "on",
        "budgets": {"studio": {"unit": "credits", "period": "week", "amount": 100, "per_act": 60, "per_run": 90}},
        "acts": [spec],
    }}}
    return admin.parse_admin_config(json.dumps(data), {"example"})["example"].acts.acts[spec["name"]]


class Rule1PublishingIsAnAct(unittest.TestCase):
    def test_a_publish_tool_not_marked_outward_stops_the_broker(self):
        unmarked = {k: v for k, v in PUBLISH.items() if k != "outward"}
        with self.assertRaisesRegex(admin.AdminConfigError, "outward"):
            parse(unmarked)

    def test_a_publish_act_of_class_act_needs_a_yes_for_each_call(self):
        act = parse({**PUBLISH, "class": "act"})
        self.assertEqual((act.outward, act.kind, act.approval), (True, "act", "each"))

    def test_the_outward_class_check_refuses_a_publish_act_of_class_write(self):
        broker_acts = sys.modules["acts"]
        with self.assertRaises(admin.AdminConfigError):
            broker_acts.validate_outward_class(parse(PUBLISH))

    def test_the_media_port_has_no_route_that_publishes(self):
        port = broker.MediaPort(desk=None, log=lambda **fields: None)
        for method in ("POST", "PUT"):
            for name in ("publish", "post", "posts", "share", "upload", "youtube", "social"):
                with self.subTest(method=method, route=name):
                    self.assertEqual(port.handle(method, f"/v1/media/{name}", {})[0], 404)


class Rule3TheKitAddsNoMusic(unittest.TestCase):
    """The kit's master is the take's picture and the narration, nothing else."""

    def run_cut(self, audio):
        calls = []
        with mock.patch.object(cut_mod.ffmpeg, "duration", return_value=5.0), \
                mock.patch.object(cut_mod.ffmpeg, "run", side_effect=lambda args: calls.append(list(args))):
            cut_mod.cut("take.mp4", "master.mp4", audio=audio)
        self.assertEqual(len(calls), 1)
        return calls[0]

    def test_narrated_master_has_one_audio_input_the_narration(self):
        args = self.run_cut("narration.wav")
        inputs = [args[i + 1] for i, a in enumerate(args) if a == "-i"]
        self.assertEqual(inputs, ["take.mp4", "narration.wav"])
        graph = args[args.index("-filter_complex") + 1]
        self.assertEqual(re.findall(r"\[(\d+):a\]", graph), ["1"])
        self.assertNotIn("amix", graph)

    def test_unnarrated_master_has_no_sound(self):
        args = self.run_cut(None)
        self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == "-i"], ["take.mp4"])
        self.assertNotIn("[a]", args)


class TheRulesAreInTheDoc(unittest.TestCase):
    def section(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("\n## Publishing rules\n", text)
        return text.split("\n## Publishing rules\n", 1)[1].split("\n## ", 1)[0]

    def test_each_rule_is_there(self):
        rules = self.section()
        for heading in ("Publishing is an act-class step.", "Every published piece says it was made with AI.",
                        "Licensed music only.", "No real person's likeness, in pictures or voices."):
            self.assertIn(f"**{heading}**", rules)

    def test_every_link_lands_on_a_heading(self):
        def slug(heading):
            return re.sub(r"[^a-z0-9 -]", "", heading.lower()).replace(" ", "-")

        for target, anchor in re.findall(r"\]\(([a-z-]+\.md)(?:#([a-z0-9-]+))?\)", self.section()):
            path = ROOT / "docs" / target
            with self.subTest(link=f"{target}#{anchor}"):
                self.assertTrue(path.is_file())
                if anchor:
                    headings = re.findall(r"^#+ (.+)$", path.read_text(encoding="utf-8"), re.M)
                    self.assertIn(anchor, {slug(h) for h in headings})


if __name__ == "__main__":
    unittest.main()
