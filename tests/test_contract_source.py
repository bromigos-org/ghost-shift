import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
import work
from agentlib import continuation, contractsource, markers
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

    def test_one_github_dropped_on_the_way_is_taken_from_the_archive(self):
        """control#6473 and #6764, 2026-12-26: "Skip output 'round_contract' since it may contain secret", and a finished round was lost."""
        digest = work.contract_digest(work.clean_text(RAW, work.MAX_CONTRACT_CHARS))

        def carried(handed, output="", named=digest):
            with mock.patch.dict(os.environ, {"ROUND_CONTRACT": output}), mock.patch("sys.stdout", new_callable=io.StringIO):
                return work.carried_contract({"contract": named}, handed)
        self.assertEqual(carried(RAW), RAW)
        for wrong in ("", RAW.replace("pkg", "other"), RAW.replace("pkg", "p\u200bkg"), RAW.replace("\n", "\r\n"), RAW + "2. More."):
            with self.subTest(wrong=wrong), self.assertRaises(SystemExit):
                carried(wrong)
        self.assertEqual(carried("anything", json.dumps(contractsource.envelope(RAW))), RAW, "the prepare job's goes first")
        self.assertEqual(carried("the writer's own", named="none"), "", "an attempt that began with none gets none")

    def test_one_too_long_is_told_and_never_cut(self):
        self.assertEqual((work.contract_fault(RAW), work.contract_fault("x" * 12000)), ("", ""))
        long = RAW + "x" * 12000
        with tempfile.TemporaryDirectory() as out:
            for own, name in ((True, "acceptance.md"), (False, "acceptance-amended.md")):
                path = os.path.join(out, name)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(long)
                self.assertEqual(work.author_contract({name: path}, name), "")
                found = work.contract_precheck(out, out, 1e12, own=own)
                self.assertEqual((found["n"], found["file"]), (0, name))
                said = continuation.contract_message(found)
                self.assertIn(f"your OUT/{name}. It can't be kept: it is {len(long):,} characters long, and a contract has at most 12,000.", said)
                self.assertNotIn("check line", said)
        for name in ("work-new.md", "work-new.gpt.md", "work-fix.md", "work-round.md"):
            with open(os.path.join(os.path.dirname(work.__file__), "..", "prompts", name), encoding="utf-8") as handle:
                self.assertIn(f"{contractsource.MAX_CHARS:,} characters at the very most", handle.read(), name)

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
        raw = RAW + "\U0001f600" * ((contractsource.MAX_BYTES - 2 * len(RAW)) // 4)
        display = work.clean_text(raw, work.MAX_CONTRACT_CHARS)
        body = contractsource.stored(display, raw)
        self.assertLess(len(body.encode("utf-8")), 65536)
        self.assertEqual(contractsource.executable(body), raw)
        self.assertEqual(contractsource.split(body)[0], display)
        self.assertNotIn("pkg@sha", body)
        self.assertNotIn("<!-- literal", body)
        with self.assertRaises(contractsource.SourceError):
            contractsource.envelope(raw + "x" * len(RAW))
        for most in ("x" * contractsource.MAX_CHARS, "\n" * contractsource.MAX_CHARS, "\U0001f600" * ((contractsource.MAX_BYTES - 2) // 4)):
            self.assertLess(len(contractsource.stored(most, most).encode("utf-8")), 65536 - 500, "with the ledger's own line it fits a comment of GitHub's")
            self.assertEqual(contractsource.executable(contractsource.stored(most, most)), most)
            self.assertTrue(contractsource.too_long(most + most[0]))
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
