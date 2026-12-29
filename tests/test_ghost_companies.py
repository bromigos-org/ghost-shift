"""The company map for people's own ghost (scripts/ghost_companies.py;
docs/tickets.md, "From ghost on a desktop"): made from business.yml, in the
shape ghost's tickets package reads (`{"schema": 1, "companies": [...]}`),
one company named as the account broker knows it, nothing of the lab."""

import json
import unittest

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

import ghost_companies
from agentlib import config

PLANE = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    file_project: OPS
    projects:
      ACME:
        default_repo: ""
      OPS:
        default_repo: infra
people:
  octo-cat:
    plane: octo
  no-plane:
    linear: Someone
"""


class CompanyMap(unittest.TestCase):
    def test_one_company_by_the_brokers_name_with_its_projects(self):
        cfg = config.parse(PLANE)
        made = ghost_companies.company_map(cfg)
        self.assertEqual(made["schema"], 1)
        (company,) = made["companies"]
        self.assertEqual(company["id"], cfg.business.lower(), "the name the broker's ghost tickets port knows it by")
        self.assertEqual((company["name"], company["orgs"]), (cfg.business, [cfg.org]))
        self.assertEqual(company["exclude_repos"], list(cfg.exclude_repos))
        self.assertEqual(company["projects"], [{"id": "OPS", "default_repo": "infra", "repos": []},
                                               {"id": "ACME", "default_repo": "", "repos": []}],
                         "where the system's own items go comes first")
        self.assertEqual(company["people"], {"octo-cat": "octo"}, "each GitHub login with a Plane name; no other tracker's")

    def test_nothing_of_the_lab_and_nothing_secret(self):
        text = ghost_companies.render(config.parse(PLANE))
        self.assertEqual(json.loads(text), ghost_companies.company_map(config.parse(PLANE)))
        for word in ("http", ".local", "vault", "token"):
            self.assertNotIn(word, text.lower())

    def test_no_plane_no_map(self):
        self.assertIsNone(ghost_companies.company_map(config.parse(fx.BUSINESS)))
        self.assertIsNone(ghost_companies.render(config.parse(fx.BUSINESS)))


if __name__ == "__main__":
    unittest.main()
