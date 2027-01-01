"""A scheduled job's home steps on the lab forge each have a workflow file of their own (runchain.py
CHAINS), and several lists name them: who may start one, which pass it may ask for, what it may
write, and the script the files are made by. One left out of one list would only show in the lab, as
a run refused at that very step. So every list is held to the chain here, and each entry on its own.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import os
import sys
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [os.path.dirname(HERE), HERE, os.path.join(ROOT, "scripts")]

import broker  # noqa: E402
import forgestart  # noqa: E402
import forgewrites  # noqa: E402
import home_files  # noqa: E402
import runchain  # noqa: E402

STEPS = {name: step.workflow for name, step in runchain.CHAINS["schedule"].steps.items() if step.place == "home"}
FILES = set(STEPS.values())
FILING = {step.workflow for step in runchain.CHAINS["schedule"].steps.values() if step.place == "home" and step.ends and step.workflow != STEPS["prepare"]}
NOWHERE = {STEPS["scanned"]}         # the home step that reads and writes nowhere but in its chain
READING = FILES - NOWHERE
SCOPE = types.SimpleNamespace(issue=None, pull=None, subject=None)


def lists() -> dict:
    """{the list: (the files it names, those it must)}."""
    asks = lambda kind: set(broker.CHAIN_PASS_ASKERS[kind])
    return {
        "broker/forgestart.py STARTS": ({name.removeprefix("chain:") for name in forgestart.STARTS if name.startswith("chain:")}, FILES),
        "broker/broker.py CHAIN_PASS_ASKERS forge_tickets": (asks("forge_tickets"), READING),
        "broker/broker.py CHAIN_PASS_ASKERS forge_issue": (asks("forge_issue"), FILING),
        "broker/broker.py CHAIN_PASS_ASKERS ledger": (asks("ledger"), FILING),
        "broker/broker.py _scope_fits": ({file for file in FILES if broker._scope_fits(file, SCOPE)}, READING),
        "broker/forgewrites.py ISSUE_WRITERS": (set(forgewrites.ISSUE_WRITERS), FILING),
        "broker/forgewrites.py STATE_KEEPERS": (set(forgewrites.STATE_KEEPERS), FILING),
        "scripts/home_files.py FILES": (set(home_files.FILES), FILES),
        ".forgejo/workflows": ({name for name in os.listdir(os.path.join(ROOT, ".forgejo", "workflows"))}, FILES),
    }


def missing(named: dict) -> list:
    return sorted(f"{where}: {file}" for where, (has, must) in named.items() for file in must - has)


class EveryList(unittest.TestCase):
    def test_the_chain_has_the_four_files(self):
        self.assertEqual((STEPS, FILING), ({"prepare": "schedule.yml", "scanned": "schedule-scanned.yml", "file": "schedule-file.yml", "report": "schedule-report.yml"}, {"schedule-file.yml", "schedule-report.yml"}))
        self.assertEqual((NOWHERE, home_files.FILES["schedule-scanned.yml"].passes), ({"schedule-scanned.yml"}, ()), "it reads the scan's file and its chain, and may ask for no pass")
        self.assertFalse([kind for kind, files in broker.CHAIN_PASS_ASKERS.items() if NOWHERE & set(files)])

    def test_every_list_names_every_file_it_must(self):
        self.assertEqual(missing(lists()), [])

    def test_one_entry_taken_out_of_one_real_list_is_noticed(self):
        less = lambda names, file: type(names)(name for name in names if name != file)
        without = {
            "broker/forgestart.py STARTS": lambda file: mock.patch.object(forgestart, "STARTS", {k: v for k, v in forgestart.STARTS.items() if k != f"chain:{file}"}),
            "broker/broker.py _scope_fits": lambda file: mock.patch.object(broker, "_scope_fits", lambda name, scope, real=broker._scope_fits: name != file and real(name, scope)),
            "broker/forgewrites.py ISSUE_WRITERS": lambda file: mock.patch.object(forgewrites, "ISSUE_WRITERS", {k: v for k, v in forgewrites.ISSUE_WRITERS.items() if k != file}),
            "broker/forgewrites.py STATE_KEEPERS": lambda file: mock.patch.object(forgewrites, "STATE_KEEPERS", less(forgewrites.STATE_KEEPERS, file)),
            "scripts/home_files.py FILES": lambda file: mock.patch.object(home_files, "FILES", {k: v for k, v in home_files.FILES.items() if k != file}),
            ".forgejo/workflows": lambda file: mock.patch.object(os, "listdir", lambda path, real=os.listdir: [n for n in real(path) if n != file]),
            **{f"broker/broker.py CHAIN_PASS_ASKERS {kind}": lambda file, kind=kind: mock.patch.dict(broker.CHAIN_PASS_ASKERS, {kind: less(broker.CHAIN_PASS_ASKERS[kind], file)})
               for kind in ("forge_tickets", "forge_issue", "ledger")},
        }
        self.assertEqual(set(without), set(lists()))
        for where, (_has, must) in lists().items():
            for file in sorted(must):
                with self.subTest(where=where, file=file), without[where](file):
                    self.assertEqual(missing(lists()), [f"{where}: {file}"])

    def test_the_two_that_file_have_the_same_rights(self):
        one, other = sorted(FILING)
        self.assertEqual(forgewrites.ISSUE_WRITERS[one], forgewrites.ISSUE_WRITERS[other])
        self.assertEqual({kind for kind, files in broker.CHAIN_PASS_ASKERS.items() if one in files}, {kind for kind, files in broker.CHAIN_PASS_ASKERS.items() if other in files})
        self.assertEqual({p.kinds for p in home_files.FILES[one].passes}, {p.kinds for p in home_files.FILES[other].passes})


if __name__ == "__main__":
    unittest.main()
