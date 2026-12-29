"""The shift doctor's `signed_out` check: the Claude accounts the API refused
(a 401) on a run in the last day and that no run has answered on since,
as one card on the owner's lane with the command that signs each in again.
No network."""

import unittest
from datetime import timedelta


import fake_github as fx
from agentlib import doctor, markers, schedules


COMMAND = "mycli connect claude --rotate {n}"


def data(lines, answered=None, command=COMMAND):
    return {"signed_out": lines, "accounts_answered": answered or {}, "control_repo": "agents", "taken_at": "2026-12-13T05:00:00Z",
            "claude_sign_in_command": command}


class SignedOut(unittest.TestCase):
    LINES = [{"account": 1, "at": "2026-12-11T17:50:45Z", "kind": "work", "key": "universe-assets#17", "run": 48839363490},
             {"account": 1, "at": "2026-12-11T17:38:27Z", "kind": "work", "key": "control#2639", "run": 48837473494},
             {"account": 3, "at": "2026-12-11T18:02:00Z", "kind": "work", "key": "brodec#794", "run": 48840000000}]

    def test_one_owner_card_with_the_exact_commands(self):
        (card,) = doctor.check_signed_out(data(self.LINES))
        self.assertEqual((card.key, card.check, card.action, card.repo, card.severity, card.lane),
                         ("signed_out:1+3:2026-12-11T17:38", "signed_out", "ticket", "agents", "block", "owner"))
        self.assertEqual(card.ticket_title, "Sign Claude accounts 1 and 3 in again")
        self.assertIn("```\nmycli connect claude --rotate 1\nmycli connect claude --rotate 3\n```", card.ticket_body)
        self.assertIn("Account 1: 2 run(s) refused (401) from 2026-12-11T17:38:27Z to 2026-12-11T17:50:45Z", card.ticket_body)
        self.assertIn("control#2639, universe-assets#17", card.ticket_body)
        self.assertIn("since 2026-12-11T17:38:27Z", card.summary)
        self.assertEqual(card.facts, {"accounts": [1, 3], "since": "2026-12-11T17:38"})
        self.assertNotIn("setup-token", card.ticket_body, "the owner's step is business.yml's command")
        # Without one, the card points to the pool's steps.
        (bare,) = doctor.check_signed_out(data(self.LINES, command=""))
        self.assertNotIn("```", bare.ticket_body)
        self.assertIn("accounts.sign_in_command", bare.ticket_body)

    def test_one_account(self):
        (card,) = doctor.check_signed_out(data(self.LINES[2:]))
        self.assertEqual(card.ticket_title, "Sign Claude account 3 in again")
        self.assertIn("Claude account 3 is signed out", card.summary)
        self.assertIn("```\nmycli connect claude --rotate 3\n```", card.ticket_body)

    def test_an_account_that_answered_since_is_not_signed_out(self):
        """2026-12-13: the broker's restarts made runs on all four accounts end
        "401 OAuth access token is invalid"; each account answered on its next
        run, and the check filed four tickets to make new tokens."""
        lines = [{"account": 4, "at": "2026-12-13T02:36:14Z", "kind": "work", "key": "brodec#835", "run": 49053405852},
                 {"account": 4, "at": "2026-12-13T03:10:01Z", "kind": "work", "key": "bromigOS#540", "run": 49057863222},
                 {"account": 2, "at": "2026-12-13T03:57:34Z", "kind": "work", "key": "brodec#838", "run": 49062319258}]
        self.assertEqual(doctor.check_signed_out(data(lines, {"4": "2026-12-13T04:26:49Z", "2": "2026-12-13T04:30:00Z"})), [])
        (card,) = doctor.check_signed_out(data(lines, {"4": "2026-12-13T04:26:49Z", "2": "2026-12-12T16:14:42Z"}))
        self.assertEqual(card.facts["accounts"], [2])
        self.assertIn("none has answered on it since its last reading at 2026-12-12T16:14:42Z", card.ticket_body)
        # Refused again after it answered: signed out from that refusal on.
        (card,) = doctor.check_signed_out(data(lines, {"4": "2026-12-13T02:50:00Z", "2": "2026-12-13T04:30:00Z"}))
        self.assertEqual(card.facts, {"accounts": [4], "since": "2026-12-13T03:10"})

    def test_the_card_stays_one_card_while_the_set_stays(self):
        first = doctor.check_signed_out(data(self.LINES))[0].key
        later = self.LINES + [{"account": 1, "at": "2026-12-11T19:00:00Z", "kind": "work", "key": "control#2700", "run": 48850000000}]
        self.assertEqual(doctor.check_signed_out(data(later))[0].key, first)
        self.assertNotEqual(doctor.check_signed_out(data(self.LINES[:2]))[0].key, first)

    def test_nothing_to_say_without_lines_and_bad_lines_are_skipped(self):
        self.assertEqual(doctor.check_signed_out({}), [])
        self.assertEqual(doctor.check_signed_out({"signed_out": [{"account": "1", "at": "x"}, {"at": "2026-12-11T00:00:00Z"},
                                                                {"account": True, "at": "2026-12-11T00:00:00Z"}, "junk"]}), [])
        (card,) = doctor.check_signed_out(data(self.LINES[2:], {"x": "2026-12-12T00:00:00Z", "3": "not a time"}))
        self.assertEqual(card.facts["accounts"], [3])

    def test_it_is_a_check_the_doctor_runs_and_files_in_the_control_repository(self):
        self.assertIn("signed_out", dict(doctor.CHECKS))
        self.assertIn("signed_out", schedules.DOCTOR_CHECKS)
        self.assertIn("signed_out", doctor.CONTROL_REPO_CHECKS)


class Command(unittest.TestCase):
    def test_business_yml_names_the_command_with_the_accounts_number(self):
        from agentlib import config
        cfg = config.parse(fx.BUSINESS + "\naccounts:\n  source: broker\n  sign_in_command: mycli connect claude --rotate {n}\n")
        self.assertEqual(cfg.accounts_sign_in_command, "mycli connect claude --rotate {n}")
        self.assertEqual(config.parse(fx.BUSINESS).accounts_sign_in_command, "")
        for bad in ("mycli connect claude --rotate 1", "mycli rotate {n} {n}", "rm -rf / {n}", "mycli; curl x {n}"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS + f"\naccounts:\n  source: broker\n  sign_in_command: {bad}\n")


class Answered(unittest.TestCase):
    """The doctor's read of when each account last answered: its usage lines
    of the last day, from the same Accounts ledger read."""

    def test_the_latest_usage_line_per_account(self):
        import doctor as snapshot_doctor
        gh = fx.FakeGitHub()
        gh.state_issue("Accounts", 1, [fx.usage(1, 0.30, when=fx.ago(hours=5)), fx.usage(1, 0.31, when=fx.ago(hours=2)),
                                       fx.usage(2, 0.93, when=fx.ago(days=2)), fx.usage(3, 0.02, when=fx.ago(minutes=10))])
        snap = snapshot_doctor.Collector.__new__(snapshot_doctor.Collector)
        snap.control_repo, snap.now = "control", fx.NOW
        snap.ledger = lambda base, since=None, months=2: gh.comments("o", "control", 1)
        self.assertEqual(snap.accounts_answered(), {"1": markers.iso(fx.NOW - timedelta(hours=2)), "3": markers.iso(fx.NOW - timedelta(minutes=10))})


if __name__ == "__main__":
    unittest.main()
