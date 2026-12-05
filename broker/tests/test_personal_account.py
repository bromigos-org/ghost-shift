"""A person's own consumer account (mail slice 10): `own_addresses` in the
broker's Google settings, in place of a domain (gmail.com has no domain of
its own), and what counts as "own" in the mail desk and the Google desk."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import google_desk as gd  # noqa: E402
import mail_desk as md  # noqa: E402

PERSONAL = {"personal": {"own_addresses": ["nick.personal@personal.example"], "time_zone": "America/Los_Angeles", "calendars": {"main": "primary"}}}


class Settings(unittest.TestCase):
    def test_exact_addresses_instead_of_a_domain(self):
        site = gd.parse_google_config(json.dumps({"businesses": PERSONAL}), {"personal"})["personal"]
        self.assertEqual((site.own_domains, site.own_addresses), ((), ("nick.personal@personal.example",)))
        self.assertTrue(gd.is_own(site, "Nick.Personal@personal.example"))
        self.assertFalse(gd.is_own(site, "someone@personal.example"), "gmail.com is never the person's own domain")

    def test_one_or_the_other_and_their_shape(self):
        for bad in ({"own_addresses": []}, {"own_addresses": ["Nick@personal.example"]}, {"own_addresses": ["not-an-address"]}):
            entry = {**PERSONAL["personal"], **bad}
            with self.assertRaises(gd.GoogleConfigError):
                gd.parse_google_config(json.dumps({"businesses": {"personal": entry}}), {"personal"})
        both = {**PERSONAL["personal"], "own_domains": ["bromigos.example"]}
        site = gd.parse_google_config(json.dumps({"businesses": {"personal": both}}), {"personal"})["personal"]
        self.assertTrue(gd.is_own(site, "a@bromigos.example") and gd.is_own(site, "nick.personal@personal.example"))


class TheMailDesk(unittest.TestCase):
    def test_own_is_an_exact_address_or_a_domain(self):
        own = ("bromigos.example", "nick.personal@personal.example")
        self.assertTrue(md._own("nick.personal@personal.example", own))
        self.assertTrue(md._own("a@mail.bromigos.example", own))
        self.assertFalse(md._own("other@personal.example", own))


if __name__ == "__main__":
    unittest.main()
