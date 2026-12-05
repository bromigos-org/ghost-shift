"""The operator's command that stores a Claude account token in Vault
(scripts/add_account.py): what it cleans out of a pasted token, what it
refuses, which Vault command it runs, and that the token is never in an
argument or in anything it prints.

`vault` and `claude` are stand-in functions."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

import add_account

# In pieces: the repository check refuses anything that reads as a real token.
LEAD = "sk-ant-" + "oat01-"
TOKEN = LEAD + "aB3_-" * 19
MISSING = subprocess.CompletedProcess([], 2, stdout="", stderr="No value found")
TODAY = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)


def entry(*fields):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps({"data": {"data": {name: "stored" for name in fields}}}), stderr="")


class Runner:
    """Stands in for subprocess.run: answers the store's read, `claude` and
    the write, and keeps every call."""

    def __init__(self, get, signs_in=True):
        self.get, self.signs_in, self.calls = get, signs_in, []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[:3] == ["vault", "kv", "get"]:
            return self.get
        if argv[0] == "claude":
            answer = {"is_error": not self.signs_in, "result": "ok" if self.signs_in else "401 OAuth access token is invalid."}
            return subprocess.CompletedProcess(argv, 0 if self.signs_in else 1, stdout=json.dumps(answer), stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def writes(self):
        return [(argv, kwargs) for argv, kwargs in self.calls if argv[:2] == ["vault", "kv"] and argv[2] in ("put", "patch")]


def run_main(argv, pasted, runner, claude=True):
    printed = []
    which = lambda name: None if (name == "claude" and not claude) else "/usr/bin/" + name
    with mock.patch.object(add_account.shutil, "which", which):
        code = add_account.main(argv, ask=lambda prompt: pasted, run=runner, out=printed.append, today=TODAY)
    return code, printed


class Cleaning(unittest.TestCase):
    def test_a_clean_token_is_unchanged(self):
        self.assertEqual(add_account.clean(TOKEN), TOKEN)

    def test_a_wrapped_line_copied_off_a_terminal(self):
        # What a real paste held: "next line" (ESC E) and the indent.
        self.assertEqual(add_account.clean(TOKEN[:84] + "\x1bE " + TOKEN[84:]), TOKEN)

    def test_other_control_sequences_and_white_space(self):
        for junk in ("\n", "\r\n  ", "\t", "\x1b[0m", "\x1b[38;5;208m", "\x1b[?2004h", "\x1b]0;title\x07", "\x1b]8;;\x1b\\", "\x1b[200~"):
            with self.subTest(junk=junk):
                self.assertEqual(add_account.clean(junk + TOKEN[:50] + junk + TOKEN[50:] + junk), TOKEN)

    def test_what_is_not_a_token(self):
        for value in ("", "hunter2", "sk-ant-" + "api03-" + "a" * 95, TOKEN + "!", LEAD + "short"):
            with self.subTest(value=value):
                self.assertFalse(add_account.looks_like_a_token(value))
        self.assertTrue(add_account.looks_like_a_token(TOKEN))


class VaultPrefix(unittest.TestCase):
    """Where the entries are, from the business's own data/vault-paths.json."""

    def write(self, text):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, "vault-paths.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def test_the_business_s_own_prefix_or_the_neutral_default(self):
        self.assertEqual(add_account.vault_prefix("accounts", "fleet/accounts", self.write('{"accounts": "/lab-a/accounts/"}')), "lab-a/accounts")
        self.assertEqual(add_account.vault_prefix("accounts", "fleet/accounts", self.write('{"google": "lab-a/google"}')), "fleet/accounts")
        self.assertEqual(add_account.vault_prefix("accounts", "fleet/accounts", "/nonexistent/vault-paths.json"), "fleet/accounts")
        self.assertEqual(add_account.PATH_PREFIX, add_account.vault_prefix("accounts", "fleet/accounts") + "/", "read once, from the repository's file")

    def test_a_malformed_file_stops_it_rather_than_write_elsewhere(self):
        for text in ("{", "[]", '{"accounts": "../up"}', '{"accounts": 3}', '{"accounts": "Lab A"}'):
            with self.subTest(text=text), self.assertRaises(SystemExit):
                add_account.vault_prefix("accounts", "fleet/accounts", self.write(text))


class NextFree(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(add_account.next_free([]), 1)
        self.assertEqual(add_account.next_free(["claude_1", "claude_2"]), 3)
        self.assertEqual(add_account.next_free(["claude_1", "claude_3", "note", "claude_x"]), 2)


@mock.patch.object(add_account, "PATH_PREFIX", "lab-a/accounts/")
class Storing(unittest.TestCase):
    def test_the_first_account_creates_the_entry(self):
        runner = Runner(MISSING)
        code, printed = run_main(["bromigos"], TOKEN, runner)
        self.assertEqual(code, 0)
        (argv, kwargs), = runner.writes()
        self.assertEqual(argv, ["vault", "kv", "put", "-mount=secret", "lab-a/accounts/bromigos", "claude_1=-", "claude_1_issued=2026-11-29"])
        self.assertEqual(kwargs["input"], TOKEN)
        self.assertEqual(printed, ["stored bromigos claude_1: 108 characters, signed in, issued 2026-11-29"])

    def test_a_later_account_keeps_the_others(self):
        runner = Runner(entry("claude_1"))
        run_main(["bromigos"], TOKEN[:84] + "\x1bE " + TOKEN[84:], runner)
        (argv, kwargs), = runner.writes()
        self.assertEqual(argv[2], "patch")
        self.assertEqual(argv[-2:], ["claude_2=-", "claude_2_issued=2026-11-29"])
        self.assertEqual(kwargs["input"], TOKEN)

    def test_a_named_number_rotates_that_account(self):
        runner = Runner(entry("claude_1", "claude_2"))
        _, printed = run_main(["bromigos", "1", "--no-check"], TOKEN + "\n", runner)
        (argv, _), = runner.writes()
        self.assertEqual(argv[-2:], ["claude_1=-", "claude_1_issued=2026-11-29"])
        self.assertEqual(printed, ["stored bromigos claude_1: 108 characters, 1 stray character removed, not checked, issued 2026-11-29"])
        self.assertFalse([argv for argv, _ in runner.calls if argv[0] == "claude"])

    def test_the_token_is_never_an_argument_or_printed(self):
        runner = Runner(entry("claude_1"))
        _, printed = run_main(["bromigos"], TOKEN, runner)
        for argv, _ in runner.calls:
            self.assertNotIn(TOKEN, " ".join(argv))
        self.assertNotIn(TOKEN, " ".join(printed))

    def test_the_sign_in_check_gets_the_token_in_its_environment_only(self):
        runner = Runner(MISSING)
        run_main(["bromigos"], TOKEN, runner)
        (argv, kwargs), = [(argv, kwargs) for argv, kwargs in runner.calls if argv[0] == "claude"]
        self.assertEqual(kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"], TOKEN)
        self.assertEqual(kwargs["env"]["HOME"], kwargs["env"]["CLAUDE_CONFIG_DIR"])
        self.assertEqual(set(kwargs["env"]), {"PATH", "HOME", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "TERM"})

    def test_without_claude_it_stores_and_says_so(self):
        runner = Runner(MISSING)
        _, printed = run_main(["bromigos"], TOKEN, runner, claude=False)
        self.assertEqual(len(runner.writes()), 1)
        self.assertIn("not checked (no `claude` on this machine)", printed[0])


@mock.patch.object(add_account, "PATH_PREFIX", "lab-a/accounts/")
class Issued(unittest.TestCase):
    def test_an_older_token_carries_its_own_day(self):
        runner = Runner(entry("claude_1"))
        _, printed = run_main(["bromigos", "1", "--issued", "2026-10-01"], TOKEN, runner)
        (argv, _), = runner.writes()
        self.assertEqual(argv[-1], "claude_1_issued=2026-10-01")
        self.assertTrue(printed[0].endswith("issued 2026-10-01"))

    def test_only_the_day_for_a_stored_token(self):
        runner = Runner(entry("claude_1", "claude_1_issued"))
        asked = []
        printed = []
        with mock.patch.object(add_account.shutil, "which", lambda name: "/usr/bin/" + name):
            add_account.main(["bromigos", "1", "--only-issued", "--issued", "2026-10-01"], ask=asked.append, run=runner, out=printed.append, today=TODAY)
        self.assertEqual(asked, [], "no token is asked for")
        (argv, kwargs), = runner.writes()
        self.assertEqual(argv, ["vault", "kv", "patch", "-mount=secret", "lab-a/accounts/bromigos", "claude_1_issued=2026-10-01"])
        self.assertNotIn("input", kwargs)
        self.assertEqual(printed, ["stored bromigos claude_1_issued: 2026-10-01"])

    def test_bad_days_and_missing_accounts_are_refused(self):
        for argv in (["bromigos", "--issued", "2026-13-01"], ["bromigos", "--issued", "29.11.2026"], ["bromigos", "--issued", "2026-12-01"],
                     ["bromigos", "1", "--only-issued"], ["bromigos", "--only-issued", "--issued", "2026-10-01"],
                     ["bromigos", "3", "--only-issued", "--issued", "2026-10-01"]):
            runner = Runner(entry("claude_1"))
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                run_main(argv, TOKEN, runner)
            self.assertEqual(runner.writes(), [])

    def test_the_next_free_number_skips_the_days(self):
        self.assertEqual(add_account.next_free(["claude_1", "claude_1_issued", "claude_2_issued"]), 2)


class Refusing(unittest.TestCase):
    def refused(self, argv, pasted, runner):
        with self.assertRaises(SystemExit) as stopped:
            run_main(argv, pasted, runner)
        self.assertEqual(runner.writes(), [])
        self.assertNotIn(TOKEN, str(stopped.exception))
        return str(stopped.exception)

    def test_something_that_is_not_a_token(self):
        self.assertIn("Nothing stored", self.refused(["bromigos"], "hunter2", Runner(MISSING)))

    def test_a_token_with_a_stray_letter_in_it(self):
        # Cleaning cannot tell a stray letter from the token: the sign-in check does.
        message = self.refused(["bromigos"], TOKEN[:84] + "E" + TOKEN[84:], Runner(MISSING, signs_in=False))
        self.assertIn("did not sign in", message)
        self.assertIn("Nothing stored", message)

    def test_a_bad_business_name_or_number(self):
        self.refused(["Bromigos"], TOKEN, Runner(MISSING))
        self.refused(["bromigos", "0"], TOKEN, Runner(MISSING))

    def test_vault_that_cannot_be_read(self):
        failed = subprocess.CompletedProcess([], 2, stdout="", stderr="permission denied")
        runner = Runner(failed)
        # "No value found" also exits 2, with nothing on standard output: told apart by the message.
        with self.assertRaises(SystemExit):
            run_main(["bromigos"], TOKEN, runner)
        self.assertEqual(runner.writes(), [])


if __name__ == "__main__":
    unittest.main()
