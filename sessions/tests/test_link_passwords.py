"""A password in a link is taken out of what the store keeps and of what the
wheel's watchers see (scripts/agentlib/linkpasswords.py; the rule itself:
tests/test_link_passwords.py). The passwords are made up and built here."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sessions as S  # noqa: E402
import wheels  # noqa: E402

PW = "made" + "Up" + "77"
TOKEN = "Tk9" + "madeUpValue" * 3


class LinkPasswords(unittest.TestCase):
    def test_what_is_kept_and_what_is_said_of_it(self):
        text = f"clone https://nick:{PW}@db.example/app and https://{TOKEN}@db.example/app, not https://example.com/@name"
        self.assertEqual(S.redact(text), "clone https://nick:[REDACTED]@db.example/app and https://[REDACTED]@db.example/app, not https://example.com/@name")
        self.assertEqual(S.secrets_in(text), ["a password or token"], "the message is marked, and its writer told")
        self.assertEqual(S.secrets_in("see https://example.com/@name"), [])

    def test_a_long_line_is_not_cut_inside_a_link(self):
        for slash in ("/", "\\/"):
            self.cut_anywhere(slash)

    def cut_anywhere(self, slash):
        for before in range(wheels.MAX_LINE_BYTES - 60, wheels.MAX_LINE_BYTES + 5):
            copy = wheels.Scrubbed()
            line = "x" * before + f",https:{slash}{slash}nick:{PW}@db.example{slash}app," + "y" * 200
            said = copy.feed(line.encode()) + copy.rest()
            self.assertGreater(len(said), 1)
            self.assertEqual("".join(said), line.replace(PW, "[REDACTED]"), before)
            copy = wheels.Scrubbed()                  # as it comes, a byte at a time
            said = [piece for n in range(before, len(line)) for piece in copy.feed(line[0 if n == before else n:n + 1].encode())] + copy.rest()
            self.assertEqual("".join(said), line.replace(PW, "[REDACTED]"), before)


if __name__ == "__main__":
    unittest.main()
