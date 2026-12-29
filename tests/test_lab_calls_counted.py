"""Every call of the engine, the lead and the desk to the model gateway names
its caller (`user`), and none sends "no-log": that flag keeps a call out of
every one of the gateway's counters. On 2026-12-17 three in four of the lab
model's 9,600 requests a day had no name, and the gateway keeps no prompt in
any case (lab-infra litellm_settings.turn_off_message_logging)."""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Counted(unittest.TestCase):
    def sources(self):
        for top in ("scripts", "lead", "desk", "sessions"):
            for folder, dirs, files in os.walk(os.path.join(ROOT, top)):
                dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__", "node_modules")]
                for name in files:
                    if name.endswith(".py"):
                        path = os.path.join(folder, name)
                        with open(path, encoding="utf-8") as handle:
                            yield os.path.relpath(path, ROOT), handle.read()

    def test_no_call_hides_from_the_gateways_counters(self):
        hidden = [path for path, text in self.sources() if re.search(r"[\"']no-log[\"']\s*:", text)]
        self.assertEqual(hidden, [])

    def test_the_lab_calls_name_their_caller(self):
        # A name given as is, or a parameter's default that every request sends (localmodel's `end_user`: a scheduled job's
        # `schedule:<id>` since 2026-12-23, `lab-job` for any other caller).
        named = {path: re.findall(r'"user": "([a-z-]+)"', text)
                 + (re.findall(r'end_user: str = "([a-z-]+)"', text) if re.search(r'"user": end_user\b', text) else []) for path, text in self.sources()}
        for path, caller in (("scripts/review.py", "prefilter"), ("scripts/review.py", "first-pass"), ("scripts/review.py", "stand-in-check"),
                             ("scripts/agentlib/scout.py", "scout"), ("scripts/agentlib/localmodel.py", "lab-job"), ("desk/livecall.py", "desk-call")):
            self.assertIn(caller, named.get(path, []), path)


if __name__ == "__main__":
    unittest.main()
