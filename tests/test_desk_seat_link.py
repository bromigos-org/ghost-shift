"""The shift doctor's `desk_seat` ticket links the manual sign-in steps in
docs/desk.md ("Signing the seat in") when a desk seat is signed out or a
sign-in desk closed before it was signed in (ticket 1884, control#2932).
Before, the ticket named the file only in words, with no link to open."""

import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

from agentlib import doctor, markers

STEPS = "https://github.com/example-org/control/blob/main/docs/desk.md#signing-the-seat-in"


def entry(state, mode, run, hours=1):
    (seen,) = markers.desk_seat_entries([{"body": markers.desk_seat_line(state, mode, run), "user": {"login": ACTIONS_BOT},
                                          "created_at": fx.ago(hours=hours)}], ACTIONS_BOT)
    return dict(seen, at=markers.iso(seen["at"]))


def data(*lines, command="mycli desk sign-in --company example", org="example-org"):
    out = {"desk_seat": {"command": command, "lines": list(lines)}, "control_repo": "control", "taken_at": markers.iso(NOW)}
    if org is not None:
        out["org"] = org
    return out


class Link(unittest.TestCase):
    def test_a_not_signed_in_seat_files_a_ticket_linking_the_manual_steps(self):
        (finding,) = doctor.check_desk_seat(data(entry("not_signed_in", "sign_in", 700)))
        self.assertEqual((finding.action, finding.lane), ("ticket", "owner"))
        self.assertIn(f"]({STEPS})", finding.ticket_body)

    def test_a_signed_out_seat_links_them_too(self):
        (finding,) = doctor.check_desk_seat(data(entry("signed_out", "call", 601)))
        self.assertIn(f"]({STEPS})", finding.ticket_body)

    def test_without_a_command_the_link_is_still_there(self):
        (finding,) = doctor.check_desk_seat(data(entry("signed_out", "call", 601), command=""))
        self.assertIn(f"]({STEPS})", finding.ticket_body)
        self.assertIn("mode `sign-in`", finding.ticket_body)

    def test_without_the_org_it_names_the_file_and_section(self):
        (finding,) = doctor.check_desk_seat(data(entry("signed_out", "call", 601), org=None))
        self.assertNotIn("https://github.com/", finding.ticket_body)
        self.assertIn("docs/desk.md, \"Signing the seat in\"", finding.ticket_body)

    def test_a_signed_in_seat_files_nothing(self):
        self.assertEqual(doctor.check_desk_seat(data(entry("signed_out", "call", 601, hours=5), entry("signed_in", "sign_in", 602))), [])


if __name__ == "__main__":
    unittest.main()
