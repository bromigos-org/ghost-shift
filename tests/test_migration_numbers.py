"""The session store's migration numbers (docs/coordination.md, "Store
migrations"): the pull request that adds a file takes the next number, and
this is what refuses a clash. Until 2026-12-22 the coordinator gave them out.
"""

import collections
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(ROOT, "sessions", "migrations")
REGISTRY = os.path.join(ROOT, "docs", "migrations.md")


def problems(names: list, registry: str) -> list:
    """What is wrong with these file names, in words a writer can act on."""
    found, held = [], collections.defaultdict(list)
    for name in sorted(names):
        if not re.fullmatch(r"[0-9]{3}_[a-z0-9_]{1,60}\.sql", name):
            found.append(f"{name}: the store never applies a file that is not NNN_<name>.sql")
            continue
        held[int(name[:3])].append(name)
    given_up = {int(number) for cell in re.findall(r"^\| ([0-9, ]+) \| not used", registry, re.M) for number in re.findall(r"[0-9]{3}", cell)}
    for number, files in sorted(held.items()):
        if len(files) > 1:
            found.append(f"{number:03d} is taken twice ({', '.join(files)}): give yours {max(held) + 1:03d}")
        if number in given_up:
            found.append(f"{files[0]}: {number:03d} was given up (docs/migrations.md) and is never used again")
    return found


class MigrationNumbers(unittest.TestCase):
    def test_every_file_has_a_number_of_its_own(self):
        with open(REGISTRY, encoding="utf-8") as handle:
            registry = handle.read()
        names = [name for name in os.listdir(FILES) if name.endswith(".sql")]
        self.assertGreater(len(names), 100)
        self.assertEqual(problems(names, registry), [])

    def test_a_clash_a_number_given_up_and_a_bad_name_are_refused(self):
        registry = "| 031, 032 | not used (moved) | | |\n| 033 | used | | |\n"
        self.assertEqual(problems(["033_a.sql", "034_b.sql"], registry), [])
        self.assertIn("034 is taken twice (034_b.sql, 034_c.sql): give yours 035", problems(["034_b.sql", "034_c.sql"], registry))
        self.assertIn("never used again", problems(["032_b.sql"], registry)[0])
        self.assertIn("never applies", problems(["35-b.sql"], registry)[0])


if __name__ == "__main__":
    unittest.main()
