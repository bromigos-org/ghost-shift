"""VECTOR's seat signed out is recorded on the Runs ledger when a desk run
ends, and the shift doctor's `desk_seat` check files one ticket for the
owner carrying the one command that fixes it, `bromigos desk sign-in`
. Before, nobody heard of a signed-out seat until VECTOR failed
to join a call."""

import io
import json
import os
import tarfile
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

import desk_seat
from agentlib import doctor, markers


def entry(state, mode, run, hours=1):
    text = markers.desk_seat_line(state, mode, run)
    (seen,) = markers.desk_seat_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=hours)}], ACTIONS_BOT)
    return dict(seen, at=markers.iso(seen["at"]))


COMMAND = "mycli desk sign-in --company example"


def data(*lines, command=COMMAND):
    return {"desk_seat": {"command": command, "lines": list(lines)}, "control_repo": "control", "taken_at": markers.iso(NOW)}


class Ledger(unittest.TestCase):
    def test_the_line_reads_back_only_as_written_by_the_workflow(self):
        text = markers.desk_seat_line("signed_out", "call", 601)
        self.assertTrue(text.startswith("<!-- agent-desk-seat state=signed_out mode=call run=601 -->\n"))
        self.assertEqual(entry("signed_out", "call", 601)["state"], "signed_out")
        self.assertEqual(markers.desk_seat_entries([{"body": text, "user": {"login": "someone"}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT), [])
        with self.assertRaises(ValueError):
            markers.desk_seat_line("maybe", "call", 601)

    def test_what_desk_json_says_of_the_seat(self):
        self.assertEqual(desk_seat.seat_state(json.dumps({"mode": "sign_in", "seat": "signed_in"})), ("signed_in", "sign_in"))
        self.assertEqual(desk_seat.seat_state(json.dumps({"mode": "sign_in", "seat": "signing_in", "result": "timed_out"})), ("not_signed_in", "sign_in"))
        self.assertEqual(desk_seat.seat_state(json.dumps({"mode": "call", "seat": "signed_out"})), ("signed_out", "call"))
        self.assertEqual(desk_seat.seat_state(json.dumps({"seat": "signed_in"})), ("signed_in", "call"))
        for raw in (json.dumps({"mode": "call", "seat": ""}), json.dumps({"seat": "<script>"}), "[]", "not json", ""):
            self.assertIsNone(desk_seat.seat_state(raw), raw)

    def test_the_finish_step_writes_one_line_on_the_runs_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "desk-out.tar")
            raw = json.dumps({"schema": 1, "mode": "call", "seat": "signed_out"}).encode()
            with tarfile.open(path, "w") as tar:
                info = tarfile.TarInfo("./desk.json")
                info.size = len(raw)
                tar.addfile(info, io.BytesIO(raw))
            gh, cfg = mock.Mock(), mock.Mock(org="o", control_repo="control")
            with mock.patch.dict(os.environ, {"DESK_RESULT_TAR": path, "GITHUB_RUN_ID": "601"}), \
                    mock.patch.object(desk_seat.config, "load", return_value=cfg), \
                    mock.patch.object(desk_seat.runtime, "require_control_repo"), \
                    mock.patch.object(desk_seat.runtime, "github_from_env", return_value=gh), \
                    mock.patch.object(desk_seat.ledgerwrite, "append") as append:
                self.assertEqual(desk_seat.main(), 0)
        (args,) = [c.args for c in append.call_args_list]
        self.assertEqual(args[:3], (gh, cfg, "Runs"))
        self.assertEqual(gh.comment.call_args_list, [], "by the one way in (agentlib/ledgerwrite.py)")
        self.assertTrue(args[3].startswith("<!-- agent-desk-seat state=signed_out mode=call run=601 -->"))


class Check(unittest.TestCase):
    def test_a_signed_out_seat_is_one_owner_ticket_with_the_command(self):
        (finding,) = doctor.check_desk_seat(data(entry("signed_in", "sign_in", 500, hours=50), entry("signed_out", "call", 601, hours=2)))
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo, finding.lane, finding.severity),
                         ("desk_seat:601", "desk_seat", "ticket", "control", "owner", "block"))
        self.assertEqual(finding.ticket_title, f"Sign VECTOR's seat in again: {COMMAND}")
        self.assertIn(f"```\n{COMMAND}\n```", finding.ticket_body)
        self.assertIn("never go into this ticket", finding.ticket_body)

    def test_a_sign_in_desk_that_closed_first_files_too(self):
        (finding,) = doctor.check_desk_seat(data(entry("not_signed_in", "sign_in", 700)))
        self.assertIn("closed before", finding.summary)

    def test_signed_in_again_says_nothing(self):
        self.assertEqual(doctor.check_desk_seat(data(entry("signed_out", "call", 601, hours=5), entry("signed_in", "sign_in", 602, hours=1))), [])
        self.assertEqual(doctor.check_desk_seat(data()), [])
        self.assertEqual(doctor.check_desk_seat({}), [])

    def test_without_a_command_the_ticket_says_the_workflow(self):
        for command in ("", "rm -rf /; x", None):
            (finding,) = doctor.check_desk_seat(data(entry("signed_out", "call", 601), command=command))
            self.assertEqual(finding.ticket_title, "Sign VECTOR's seat in again")
            self.assertIn("mode `sign-in`", finding.ticket_body)

    def test_desk_yml_names_the_command(self):
        from agentlib import desk
        self.assertEqual(desk.parse("sign_in_command: mycli desk sign-in --company example\n").sign_in_command, COMMAND)
        self.assertEqual(desk.parse("").sign_in_command, "")
        for bad in ("sign_in_command: mycli; rm -rf /\n", "sign_in_command: 5\n"):
            with self.assertRaises(desk.SettingsError):
                desk.parse(bad)

    def test_it_is_a_check_of_the_control_repository(self):
        self.assertIn(("desk_seat", doctor.check_desk_seat), doctor.CHECKS)
        self.assertIn("desk_seat", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
