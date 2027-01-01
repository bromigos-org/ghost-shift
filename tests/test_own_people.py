"""Who opened it: a member's, or an outsider's (config.py `opened_by_ours`;
docs/schedules.md, "The restricted snapshot"). GitHub tells an App nothing of a
private membership, so the accounts business.yml names count as well. Every
name here is made up."""

import dataclasses
import unittest

import fake_github as fx
from fake_github import NOW

import schedule
from agentlib import builderprs, projecthealth
from agentlib.github import ACTIONS_BOT

CFG = dataclasses.replace(fx.cfg(), allowed_actors=("ada",), builders=builderprs.Builders(logins=("mason",)))
# Not the builder, though each reads like it: another name, another script's letter, a bot of that name.
LOOK_ALIKES = ("mason1", "mason-", "-mason", "mas0n", "m\u0430son", "mason ", "xmason", "mason[bot]", "Mason[BOT]")


def item(number, login, how="NONE", **more) -> dict:
    return {**fx.issue(number, title=f"by {login}", user=login), "author_association": how, "body": f"text of {login}", **more}


class OwnPeople(unittest.TestCase):
    def test_the_accounts_business_yml_names_and_members_count(self):
        for login, how in (("mason", "NONE"), ("mason", "CONTRIBUTOR"), ("Mason", "NONE"), ("ada", "NONE"), ("eve", "MEMBER"), ("eve", "OWNER"), ("eve", "COLLABORATOR")):
            self.assertIs(CFG.opened_by_ours(item(1, login, how)), True, (login, how))

    def test_no_look_alike_no_stranger_and_no_bot(self):
        for login in (*LOOK_ALIKES, "stranger", ""):
            for how in ("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", None):
                self.assertIs(CFG.opened_by_ours(item(1, login, how)), False, (login, how))
        for bot in ({"login": "mason[bot]"}, {"login": "mason", "type": "Bot"}, {"login": CFG.bot_login}):
            self.assertIs(CFG.opened_by_ours({"user": bot, "author_association": "MEMBER"}), False, bot)
        for nobody in ({}, {"user": None}, {"user": None, "author_association": "MEMBER"}):
            self.assertIs(CFG.opened_by_ours(nobody), False, nobody)

    def test_no_builders_named_no_builder(self):
        self.assertIs(dataclasses.replace(CFG, builders=None).opened_by_ours(item(1, "mason")), False)


class WhatTheJobsSee(unittest.TestCase):
    LOGINS = ("mason", "ada", CFG.bot_login, ACTIONS_BOT, "stranger", *LOOK_ALIKES)

    def snapshot(self, trusted) -> dict:
        gh = fx.FakeGitHub()
        gh.add_repo("site", public=True)
        gh.items["site"] = [item(n, login) for n, login in enumerate(self.LOGINS, 1)]
        gh.closed["site"] = [item(n, login, closed_at=fx.ago(days=1)) for n, login in enumerate(self.LOGINS, 101)]
        return schedule.snapshot_repo(CFG, gh, next(r for r in gh.repos if r["name"] == "site"), NOW, trusted=trusted)

    def test_a_job_whose_tickets_start_alone_sees_a_builders_titles_and_no_look_alikes(self):
        data = self.snapshot(True)
        for key, first in (("open_issues", 1), (f"closed_in_last_{schedule.SNAPSHOT_DAYS}_days", 101)):
            self.assertEqual([i["number"] for i in data[key]], [first, first + 1, first + 2, first + 3], key)
            self.assertFalse([i for i in data[key] if "body" in i], "titles without bodies, a builder's too: its words may quote an outsider's")
        self.assertEqual(data["open_counts"]["issues"], len(self.LOGINS), "the count still says how many there are")

    def test_any_other_job_sees_what_it_saw(self):
        self.assertEqual(len(self.snapshot(False)["open_issues"]), len(self.LOGINS))

    def test_a_builders_issue_is_the_business_own_evidence(self):
        listed = [item(n, login) for n, login in enumerate(self.LOGINS, 1)]
        found = projecthealth.authors(listed, (CFG.bot_login, ACTIONS_BOT), CFG)
        self.assertEqual(found, {"own": [1, 2, 3, 4], "outsider": list(range(5, len(self.LOGINS) + 1))})
        source = lambda *evidence: projecthealth.evidence_source(list(evidence), "acme", {"site": found})[0]
        self.assertEqual((source("site#1"), source("site#5"), source("site#1", "site#6")), ("own", "outsider", "outsider"))


if __name__ == "__main__":
    unittest.main()
