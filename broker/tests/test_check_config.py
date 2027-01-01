"""`broker.py --check-config`: the lab repository's pin gate
renders the broker's configuration from the chart and runs the pinned
image's own loader on it. Every file a start reads is parsed by the parser
this code carries; it exits 0 with one `check_config` line, or 2 with the
parser's reason, and it binds no port and reads no state.

    python3 -m unittest discover -s broker/tests -p test_check_config.py -v
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

BROKER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker.py")
EXAMPLES = os.path.dirname(BROKER)


class CheckConfig(unittest.TestCase):
    def setUp(self):
        self.dir, self.extra = tempfile.mkdtemp(), {}
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copy(os.path.join(EXAMPLES, "config.example.json"), os.path.join(self.dir, "config.json"))
        shutil.copy(os.path.join(EXAMPLES, "media.example.json"), os.path.join(self.dir, "media.json"))

    def run_check(self, *args, **files):
        for name, text in files.items():
            with open(os.path.join(self.dir, name.replace("_", "-") + ".json"), "w", encoding="utf-8") as handle:
                handle.write(text)
        names = ("config", "plane", "media", "linear", "egress", "observe", "admin", "google", "traces", "cache", "ghost-tickets", "desk-service", "events", "lab-read")
        env = {k: v for k, v in os.environ.items() if not k.startswith("BROKER_")}
        env.update({f"BROKER_{n.upper().replace('-', '_')}_CONFIG" if n != "config" else "BROKER_CONFIG": os.path.join(self.dir, f"{n}.json")
                    for n in names})
        # No state directory: a check never reads or takes one.
        env.update(BROKER_STATE_DIR="", BROKER_ACCOUNTS_DIR=os.path.join(self.dir, "accounts"), **self.extra)
        return subprocess.run([sys.executable, BROKER, *(args or ("--check-config",))], capture_output=True, text=True, env=env, timeout=60)

    def lines(self, out):
        return [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]

    def test_the_example_configuration_holds(self):
        out = self.run_check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        (line,) = [l for l in self.lines(out) if l.get("event") == "check_config"]
        self.assertEqual((line["result"], line["files"]), ("ok", ["config", "media"]))
        self.assertTrue(line["businesses"])

    def test_a_configuration_the_parser_refuses_fails_with_its_reason(self):
        with open(os.path.join(EXAMPLES, "config.example.json"), encoding="utf-8") as handle:
            config = json.load(handle)
        config["no_such_key"] = 1
        out = self.run_check(config=json.dumps(config))
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        (failed,) = [l for l in self.lines(out) if l.get("result") == "failed"]
        self.assertIn("no_such_key", failed["reason"])
        self.assertEqual([l for l in self.lines(out) if l.get("event") == "check_config"], [])

    def test_a_broken_optional_file_fails_too(self):
        out = self.run_check(media="{not json")
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        (failed,) = [l for l in self.lines(out) if l.get("result") == "failed"]
        self.assertNotIn("port", failed["reason"])

    def test_the_events_file_is_checked_before_it_stops_a_start(self):
        """2026-12-16: the lab's chart wrote a key there this parser refuses. A start would have stopped on it, and this
        check, which reads it as a start does, said ok."""
        with open(os.path.join(EXAMPLES, "config.example.json"), encoding="utf-8") as handle:
            name = next(iter(json.load(handle)["businesses"]))
        good = {"businesses": {name: {"sources": []}}}
        out = self.run_check(events=json.dumps(good))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("events", [l for l in self.lines(out) if l.get("event") == "check_config"][0]["files"])
        good["businesses"][name]["desk_service"] = True
        out = self.run_check(events=json.dumps(good))
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("events: businesses", [l for l in self.lines(out) if l.get("result") == "failed"][0]["reason"])

    def test_the_seats_filing_limits_are_checked_as_a_start_does(self):
        self.extra = {"BROKER_SEAT_FILES_PER_HOUR": "30", "BROKER_SEAT_FILES_PER_DAY": "90"}
        self.assertEqual(self.run_check().returncode, 0)
        self.extra = {"BROKER_SEAT_FILES_PER_DAY": "lots"}
        out = self.run_check()
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("BROKER_SEAT_FILES_PER_DAY", [l for l in self.lines(out) if l.get("result") == "failed"][0]["reason"])

    def test_too_many_lab_queries_are_said_and_do_not_stop_it(self):
        with open(os.path.join(EXAMPLES, "observe.example.json"), encoding="utf-8") as handle:
            observe = json.load(handle)
        with open(os.path.join(EXAMPLES, "config.example.json"), encoding="utf-8") as handle:
            observe["businesses"] = [next(iter(json.load(handle)["businesses"]))]
        observe["queries"] = {f"q{n:03d}": "up" for n in range(100)}
        out = self.run_check(observe=json.dumps(observe))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        (said,) = [l for l in self.lines(out) if l.get("event") == "observe"]
        self.assertEqual((said["result"], said["limit"], said["dropped"]), ("over_the_limit", 96, ["q096", "q097", "q098", "q099"]))
        self.assertEqual([l for l in self.lines(out) if l.get("event") == "check_config"][0]["observe"], {"queries": 100, "limit": 96})

    def test_a_file_nothing_reads_is_refused(self):
        out = self.run_check(desk_servce="{}")
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("desk-servce.json: nothing in this broker reads it", [l for l in self.lines(out) if l.get("result") == "failed"][0]["reason"])

    def test_every_file_a_start_reads_is_checked(self):
        """A start that reads one more file must check it here too."""
        import re
        with open(BROKER, encoding="utf-8") as handle:
            text = handle.read()
        start = text[text.index("\ndef main("):]
        read = set(re.findall(r'environ\.get\("BROKER_([A-Z_]+)_(?:CONFIG)"', start))
        block = start[start.index("    if check_only:"):start.index("check_later_files(paths")]
        checked = {name.upper().replace("-", "_") for name in re.findall(r'"([a-z-]+)": [a-z_]+', block)}
        checked |= {name.upper().replace("-", "_") for name in re.findall(r'"([a-z-]+)": \("BROKER_', text[text.index("\nLATER_FILES = "):text.index("\ndef check_later_files")])}
        self.assertTrue(read)
        self.assertEqual(read - checked, set())

    def test_the_desks_named_calls_are_checked(self):
        with open(os.path.join(EXAMPLES, "config.example.json"), encoding="utf-8") as handle:
            name = next(iter(json.load(handle)["businesses"]))
        site = {"namespace": "business-example", "account": 1, "meets": ["abc-defg-hij"]}
        self.assertEqual(self.run_check(desk_service=json.dumps({"businesses": {name: site}})).returncode, 0)
        self.assertEqual(self.run_check(desk_service=json.dumps({"businesses": {name: {**site, "meets": ["any"]}}})).returncode, 2)

    def test_the_lab_reads_are_the_companys_own_repositories(self):
        with open(os.path.join(EXAMPLES, "config.example.json"), encoding="utf-8") as handle:
            name, business = next(iter(json.load(handle)["businesses"].items()))
        good = {"business": name, "url": "https://lab-read.lab-read.svc", "repos": [business["repository"].split("/")[0] + "/app"], "purposes": ["author"], "lead": True, "runs": True, "seat": True}
        self.assertEqual(self.run_check(lab_read=json.dumps(good)).returncode, 0)
        out = self.run_check(lab_read=json.dumps({**good, "repos": ["someone-else/app"]}))
        self.assertEqual(out.returncode, 2, "the deployment's test says so, before a broker that cannot start")
        self.assertIn("not the business's own", out.stdout)

    def test_any_other_argument_is_refused(self):
        out = self.run_check("--check")
        self.assertEqual(out.returncode, 2)
        self.assertIn("--check-config", out.stdout)


if __name__ == "__main__":
    unittest.main()
