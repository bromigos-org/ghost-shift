"""Two repositories' failures of one workflow name are two findings in the one tracker (schedroute.ci_title)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

from agentlib import doctorclose, schedroute  # noqa: E402

UNKNOWN = "CI: deploy fails on main: the log does not say why"


class CITitles(unittest.TestCase):
    def test_one_name_in_two_repositories_is_two_findings(self):
        a, b = schedroute.ci_title(UNKNOWN, "brodec"), schedroute.ci_title(UNKNOWN, "platform")
        self.assertEqual(a, "CI: deploy fails on main in brodec: the log does not say why")
        self.assertNotEqual(schedroute.fingerprint(a), schedroute.fingerprint(b))
        self.assertFalse(schedroute.similar(a, b))
        self.assertTrue(schedroute.similar(a, a.replace("does not say", "says not")))
        self.assertFalse(schedroute.similar(a, UNKNOWN), "one filed before titles named the repository may be any's: it holds nothing back")
        self.assertFalse(schedroute.similar(a, a.replace("deploy", "publish")))
        self.assertTrue(schedroute.similar("Refresh the disposable-email list", "Disposable email list: refresh weekly"))

    def test_names_made_of_joining_words_are_still_names(self):
        one, two = schedroute.ci_title(UNKNOWN, "one"), schedroute.ci_title(UNKNOWN, "two")
        self.assertEqual(schedroute.words(one), schedroute.words(two))
        self.assertNotEqual(schedroute.fingerprint(one), schedroute.fingerprint(two))
        self.assertEqual(schedroute.fingerprint(one), schedroute.fingerprint(one.replace("in one", "in One")))

    def test_only_its_own_titles_and_only_once(self):
        named = schedroute.ci_title(UNKNOWN, "brodec")
        self.assertEqual((schedroute.ci_title(named, "brodec"), schedroute.ci_title("Fix the docs", "brodec"), schedroute.ci_title(UNKNOWN, "")), (named, "Fix the docs", UNKNOWN))

    def test_the_closer_reads_both(self):
        for title in (UNKNOWN, schedroute.ci_title(UNKNOWN, "brodec")):
            issue = {"user": {"login": "bot"}, "title": title, "body": "Filed by the scheduled job \"CI doctor\""}
            self.assertEqual(doctorclose.ci_ticket(issue, "CI doctor", "bot"), ("deploy", "main"))


if __name__ == "__main__":
    unittest.main()
