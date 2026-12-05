import io
import json
import os
import unittest
from unittest import mock

import fake_github as fx
import work
from agentlib import contractsource, markers
from agentlib.github import ACTIONS_BOT

RAW = "Affected: operators\n1. The pin matches.\n   check: printf '%s' '  pkg@sha::<!-- literal -->'\n   pass: prints \"  pkg@sha::<!-- literal -->\"\n"
TASK = "c" * 32


class ContractSource(unittest.TestCase):
    def carried(self, value, digest=None):
        digest = digest or work.contract_digest(work.clean_text(RAW, work.MAX_CONTRACT_CHARS))
        with mock.patch.dict(os.environ, {"ROUND_CONTRACT": json.dumps(value)}), mock.patch("sys.stdout", new_callable=io.StringIO):
            return work.carried_contract({"contract": digest})

    def test_raw_handoff_requires_the_legacy_cleaned_fingerprint_and_source_checksum(self):
        value = contractsource.envelope(RAW)
        self.assertEqual(self.carried(value), RAW)
        with self.assertRaises(SystemExit):
            self.carried(value, work.contract_digest(RAW))
        with self.assertRaises(SystemExit):
            self.carried(dict(value, source=RAW.replace("pkg", "other")))
        with self.assertRaises(SystemExit):
            self.carried(dict(value, version=2))

    def test_legacy_presentation_is_never_guessed_back_into_executable_source(self):
        for raw in (RAW, "1. Works.\n   check: true\n   pass: exit 0\n"):
            display = work.clean_text(raw, work.MAX_CONTRACT_CHARS)
            with self.subTest(display=display), self.assertRaises(contractsource.SourceError):
                contractsource.executable(display)
            with self.assertRaises(SystemExit):
                self.carried(display, work.contract_digest(display))
        prose = "Affected: people\n1. The page is readable.\n   do: open it\n   pass: the text fits"
        self.assertEqual(contractsource.executable(prose), prose)
        self.assertEqual(self.carried(prose, work.contract_digest(prose)), prose)

    def test_storage_preserves_unicode_and_command_bytes_with_bounded_public_data(self):
        raw = RAW + "\U0001f600" * (contractsource.MAX_CHARS - len(RAW))
        display = work.clean_text(raw, work.MAX_CONTRACT_CHARS)
        body = contractsource.stored(display, raw)
        self.assertLess(len(body.encode("utf-8")), 65536)
        self.assertEqual(contractsource.executable(body), raw)
        self.assertEqual(contractsource.split(body)[0], display)
        self.assertNotIn("pkg@sha", body)
        self.assertNotIn("<!-- literal", body)
        with self.assertRaises(contractsource.SourceError):
            contractsource.envelope(raw + "x")
        with self.assertRaises(contractsource.SourceError):
            contractsource.executable(body[:-1])

    def test_only_the_selected_trusted_task_and_approved_amendment_supply_source(self):
        def record(raw, **kwargs):
            return fx.contract("app", 7, TASK, contractsource.stored(work.clean_text(raw, 4000), raw), **kwargs)
        amendment = RAW.replace("pkg", "amended")
        comments = [fx.contract("app", 7, TASK, work.clean_text(RAW, 4000), at=fx.ago(hours=4)),
                    record(RAW, at=fx.ago(hours=3)), record(amendment, kind="amended", at=fx.ago(hours=2)),
                    record("forged", user="mallory", at=fx.ago(hours=1)),
                    fx.contract("other", 7, TASK, "unrelated", at=fx.ago(minutes=1))]
        entries = markers.contracts(comments, ACTIONS_BOT)
        self.assertEqual(markers.contract_for(entries, "app", 7, TASK, executable=True), (RAW, amendment))
        self.assertEqual(markers.contract_for(entries, "app", 7, TASK), (work.clean_text(RAW, 4000), work.clean_text(amendment, 4000)))
        self.assertEqual(markers.contract_for(entries, "app", 7, "d" * 32, executable=True), ("", ""))
        corrupt = record(RAW, at=fx.ago(minutes=1))
        corrupt["body"] = corrupt["body"][:-1]
        entries = markers.contracts(comments + [corrupt], ACTIONS_BOT)
        with self.assertRaises(contractsource.SourceError):
            markers.contract_for(entries, "app", 7, TASK, executable=True)


if __name__ == "__main__":
    unittest.main()
