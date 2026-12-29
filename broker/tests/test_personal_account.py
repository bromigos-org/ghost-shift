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

PERSONAL = {"personal": {"own_addresses": ["pat.personal@example.com"], "time_zone": "America/Los_Angeles", "calendars": {"main": "primary"}}}


class Settings(unittest.TestCase):
    def test_exact_addresses_instead_of_a_domain(self):
        site = gd.parse_google_config(json.dumps({"businesses": PERSONAL}), {"personal"})["personal"]
        self.assertEqual((site.own_domains, site.own_addresses), ((), ("pat.personal@example.com",)))
        self.assertTrue(gd.is_own(site, "Pat.Personal@example.com"))
        self.assertFalse(gd.is_own(site, "someone@example.com"), "someone else at the same domain is not the person")

    def test_one_or_the_other_and_their_shape(self):
        for bad in ({"own_addresses": []}, {"own_addresses": ["Pat@Example.com"]}, {"own_addresses": ["not-an-address"]}):
            entry = {**PERSONAL["personal"], **bad}
            with self.assertRaises(gd.GoogleConfigError):
                gd.parse_google_config(json.dumps({"businesses": {"personal": entry}}), {"personal"})
        both = {**PERSONAL["personal"], "own_domains": ["bromigos.example"]}
        site = gd.parse_google_config(json.dumps({"businesses": {"personal": both}}), {"personal"})["personal"]
        self.assertTrue(gd.is_own(site, "a@bromigos.example") and gd.is_own(site, "pat.personal@example.com"))


class TheMailDesk(unittest.TestCase):
    def test_own_is_an_exact_address_or_a_domain(self):
        own = ("bromigos.example", "pat.personal@example.com")
        self.assertTrue(md._own("pat.personal@example.com", own))
        self.assertTrue(md._own("a@mail.bromigos.example", own))
        self.assertFalse(md._own("other@example.com", own))


if __name__ == "__main__":
    unittest.main()
