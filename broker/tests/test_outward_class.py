"""Outward acts belong to the class that needs a person's one-time yes
(ticket 2274, control#2571): acts.validate_outward_class, checked on
definitions read by the real parser. It decides each call (acts.outward_bare,
test_outward_yes.py), never whether the configuration loads.

    python3 -m unittest discover -s broker/tests -p test_outward_class.py -v
"""

import json
import unittest

from test_acts import BOOST, UPLOAD, acts, admin, config


class OutwardClass(unittest.TestCase):
    def definition(self, spec):
        data = config(acts=[spec])
        return admin.parse_admin_config(json.dumps(data), {"example"})["example"].acts.acts[spec["name"]]

    def test_rejects_outward_write(self):
        for classification in ({}, {"class": "write"}):
            with self.subTest(classification=classification):
                definition = self.definition({**BOOST, **classification})
                with self.assertRaisesRegex(admin.AdminConfigError, "boost_post.*one-time approval"):
                    acts.validate_outward_class(definition)

    def test_accepts_outward_act_with_one_time_approval(self):
        for classification in ({"class": "act"}, {"approval": "each"}):
            with self.subTest(classification=classification):
                acts.validate_outward_class(self.definition({**BOOST, **classification}))

    def test_accepts_inside_write_with_outward_looking_name(self):
        acts.validate_outward_class(self.definition(UPLOAD))

    def test_a_configuration_with_one_still_loads_and_its_calls_are_the_ones_held(self):
        # Refusing the file would stop the company's broker, its other acts too.
        definition = self.definition(BOOST)
        self.assertEqual((definition.outward, definition.kind), (True, "write"))
        self.assertTrue(acts.outward_bare(definition))
        self.assertFalse(acts.outward_bare(self.definition({**BOOST, "approval": "each"})))
        self.assertFalse(acts.outward_bare(self.definition(UPLOAD)), "it stays inside")


if __name__ == "__main__":
    unittest.main()
