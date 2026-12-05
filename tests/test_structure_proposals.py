"""Structuring a local job's proposals (docs/schedules.md): when the lab
model's block is still missing after its follow-up, one small frontier call
through the gateway, with only the digest and the shape, writes it. No
network."""

import dataclasses
import io
import json
import os
import sys
import unittest
import urllib.error

import fake_github as fx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import schedule  # noqa: E402
from agentlib import config, schedules  # noqa: E402


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Gateway:
    def __init__(self, content=None, status=None):
        self.content, self.status, self.bodies = content, status, []

    def __call__(self, request, timeout=0):
        self.bodies.append(json.loads(request.data))
        if self.status:
            raise urllib.error.HTTPError(request.full_url, self.status, "no", {}, None)
        return Response(json.dumps({"choices": [{"message": {"content": self.content}, "finish_reason": "stop"}]}).encode())


def job(extra="structure_proposals: true\n"):
    return schedules.parse("docs", "---\nname: Docs\nwhen: sat 07:00\ntools: [github-read]\nmay_file: 2\nfile_to: tracker\nshape: ticket\n"
                                   f"{extra}---\nCompare the merged changes with the docs of each product.\n")


DIGEST = ("# Docs keeper\n\n| bromigOS | [#219](https://github.com/o/bromigOS/pull/219) | health banner | no doc | manual/src/lab-board.md |\n\n"
          "Suggestion: Update manual/src/lab-board.md to describe the health banner.\n")
ITEM = {"title": "Docs: the board's health banner in the manual", "why": "#219 added it.", "acceptance": "Done when the manual page says so.",
        "kind": "docs", "repo": "bromigOS", "size": 20, "evidence": ["https://github.com/o/bromigOS/pull/219"], "paths": ["manual/src/lab-board.md"]}


class Structure(unittest.TestCase):
    def cfg(self, model="gpt-6.2-sol"):
        return dataclasses.replace(fx.cfg(), schedule_structure_model=model, review_gateway_url="http://gateway.example:4000")

    def test_one_call_with_only_the_digest_and_the_shape(self):
        gateway = Gateway("```json\n" + json.dumps([ITEM, dict(ITEM, title="A second one, from nowhere in it"), dict(ITEM, title="Third")]) + "\n```")
        block, how = schedule.structure_proposals(self.cfg(), job(), DIGEST, "gateway-key-value-123", gateway)
        (body,) = gateway.bodies
        self.assertEqual((body["model"], "tools" in body), ("gpt-6.2-sol", False))
        self.assertIn("Suggestion: Update manual/src/lab-board.md", body["messages"][1]["content"])
        self.assertIn("`paths`", body["messages"][1]["content"])
        self.assertEqual(len(json.loads(block.split("\n", 1)[1].rsplit("\n", 1)[0])), 2, "capped at may_file")
        self.assertIn("structured 2 proposal(s)", how)

    def test_only_when_it_applies(self):
        gateway = Gateway("x")
        with_block = DIGEST + "\n```json\n" + json.dumps([ITEM]) + "\n```\n"
        for cfg, j, answer in ((self.cfg(), job(""), DIGEST), (self.cfg(), job(), with_block), (self.cfg(), job(), "# Digest\n\nNothing to do.")):
            self.assertEqual(schedule.structure_proposals(cfg, j, answer, "k" * 20, gateway), ("", ""))
        self.assertEqual(gateway.bodies, [])
        self.assertEqual(schedule.structure_proposals(self.cfg(""), job(), DIGEST, "k" * 20, gateway)[1],
                         "not structured: business.yml names no schedule_local.structure_model")

    def test_a_refusal_or_no_block_adds_nothing_and_says_why(self):
        self.assertIn("HTTP 403", schedule.structure_proposals(self.cfg(), job(), DIGEST, "k" * 20, Gateway(status=403))[1])
        self.assertEqual(schedule.structure_proposals(self.cfg(), job(), DIGEST, "k" * 20, Gateway("Sorry, no."))[0], "")

    def test_the_settings(self):
        self.assertEqual(config.parse(fx.BUSINESS).schedule_structure_model, "")
        with self.assertRaises(schedules.ScheduleError):
            job("structure_proposals: maybe\n")


if __name__ == "__main__":
    unittest.main()
