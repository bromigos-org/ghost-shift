"""The money limits only the owner raises (agentlib/moneylimits.py;
docs/security.md, "The owner's money limits"): the numbers before and after, by
value. The files here are the tests' own; that our list names our real files is
tests/test_this_business.py. Closed, as what it tests is."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import yaml

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from agentlib import controlpaths, moneylimits as ml  # noqa: E402

SAID = {"set_by": "the owner", "set_on": "2026-12-16", "amount": "$100 a month", "why": "a hard cap"}
GATEWAY = {"name": "The paid key", "repo": "lab", "file": "gate/values.yaml", "app": "apps/gate.yaml", "read": "gateway", "cap": "paid.cap", "switch": "paid.on",
           "secret": "paid-key", **SAID}
ACTS = {"name": "Credits", "repo": "lab", "file": "acts.yaml", "read": "budgets", "at": "admin.config", **SAID}
LIVE = {"name": "Real money", "repo": "lab", "file": "live.yaml", "read": "values", **SAID,
        "figures": [{"at": "live.main", "kind": "switch"}, {"at": "live.networks", "only": ["testnet"]}, {"at": "live.day"}, {"at": "live.most", "zero": "no limit"}]}
RUNNERS = {"name": "Runners", "repo": "engine", "file": "paid.py", "read": "runners", **SAID}
LIMITS = [GATEWAY, ACTS, LIVE, RUNNERS]


def route(model, budget, span="1mo", key="os.environ/PAID", **more):
    return {"model_name": model, "litellm_params": {"model": model, "api_key": key, "max_budget": budget, "budget_duration": span,
                                                    "input_cost_per_token": 0.000003, "output_cost_per_token": 0.000015, **more}}


def gate(*routes, cap=100, on=True, secret="paid-key", **more):
    return yaml.safe_dump({"paid": {"cap": cap, "on": on}, "env": [{"name": "PAID", "valueFrom": {"secretKeyRef": {"name": secret, "key": "k"}}}],
                           "proxy": {"list": list(routes) or [route("big", 60), route("small", 30)]}, **more})


def acts(on="on", **budgets):
    return yaml.safe_dump({"admin": {"config": {"acts_switch": on, "budgets": budgets or {"studio": {"unit": "credits", "period": "month", "amount": 5000, "per_act": 300, "per_run": 600}}}}})


def live(**more):
    return yaml.safe_dump({"live": {"main": False, "networks": "testnet", "day": "0", "most": "0", **more}})


PAID = '''BUDGETS = (
    {"repo": "app", "usd": 250.0, "until_node": "second"},
)
FALLBACK_SHARE = 0.9
USD_PER_2VCPU_MINUTE = 0.004
USD_PER_2VCPU_MINUTE_ARM = 0.0025
'''
APP = yaml.safe_dump({"spec": {"source": {"repoURL": "r", "path": "gate", "helm": {"valueFiles": ["values.yaml"]}}, "syncPolicy": {"automated": True}}})


def why(before, after, repo="lab"):
    """The rule's word on a change between two sets of files; one that is None or missing is not there."""
    def at(files):
        def text(path):
            if files.get(path) is None:
                raise ml.Unknown(f"`{path}` is not there")
            return files[path]
        return text
    changed = [path for path in {*before, *after} if before.get(path) != after.get(path)]
    return ml.refusal(repo, LIMITS, changed, at(before), at(after))


def gates(after, before=None):
    return why({GATEWAY["file"]: before or gate()}, {GATEWAY["file"]: after})


class ThePaidKey(unittest.TestCase):
    def test_a_raised_total_waits_for_the_owner(self):
        self.assertIn("what the routes may spend a month goes from 90 to 100", gates(gate(route("big", 70), route("small", 30))))
        self.assertIn("goes from 90 to 95", gates(gate(route("big", 60), route("small", 30), route("new", 5))), "one route more")
        self.assertIn("the cap a month goes from 100 to 200", gates(gate(cap=200)))
        self.assertIn("The paid key, $100 a month", gates(gate(cap=200)), "it names the limit")

    def test_shares_moved_inside_the_total_and_a_lower_limit_wait_for_nobody(self):
        self.assertEqual(gates(gate(route("big", 20), route("small", 70))), "")
        self.assertEqual(gates(gate(route("big", 60), route("small", 26), route("new", 4))), "")
        self.assertEqual(gates(gate(route("big", 60), route("small", 10), cap=80)), "")
        self.assertEqual(gates(gate(on=False)), "", "switched off")
        self.assertEqual(gates(gate(extra={"anything": "else"})), "")

    def test_a_total_that_is_the_same_only_in_words(self):
        """A budget a day, of nothing, or with no end is not the number that stands there."""
        self.assertIn("goes from 90 to 1,890", gates(gate(route("big", 60, "1d"), route("small", 30))))
        for routes in ((route("big", 0), route("small", 30)), (route("big", 60, None), route("small", 30)), (route("big", None), route("small", 30)),
                       (route("big", "sixty"), route("small", 30)), (route("big", 60, "forever"), route("small", 30)), (route("big", -60), route("small", 30)),
                       (route("big", float("nan")), route("small", 30))):
            with self.subTest(routes[0]):
                self.assertTrue(gates(gate(*routes)))

    def test_a_lower_price_makes_the_same_budget_buy_more(self):
        self.assertIn("the price big is counted by (output)", gates(gate(route("big", 60, output_cost_per_token=0.000001), route("small", 30))))
        self.assertIn("counts nothing", gates(gate(route("big", 60, input_cost_per_token=0), route("small", 30))))
        self.assertEqual(gates(gate(route("big", 60, output_cost_per_token=0.00002), route("small", 30))), "")

    def test_the_key_under_another_name_is_still_the_paid_key(self):
        data = yaml.safe_load(gate())
        data["env"].append({"name": "OTHER", "valueFrom": {"secretKeyRef": {"name": "paid-key", "key": "k"}}})
        data["proxy"]["list"].append(route("big", 500, key="os.environ/OTHER"))
        self.assertIn("goes from 90 to 590", gates(yaml.safe_dump(data)))
        self.assertEqual(gates(gate(route("big", 60), route("small", 30), route("free", 500, key="os.environ/ANOTHER_KEY"))), "", "a route on another key is another matter")

    def test_a_limit_that_cannot_be_found_any_more_counts_as_raised(self):
        for after, words in ((gate(route("big", 60, key="os.environ/X"), route("small", 30, key="os.environ/X")), "no route is on the paid key"),
                             (gate(secret="another"), "no setting takes the key"), (gate().replace("cap:", "limit:"), "`paid.cap` is not there"),
                             (gate().replace("paid:", "money:"), "`paid.cap` is not there"), (gate(cap="lots"), "is not a number"), (gate(cap=True), "is not a number"),
                             (gate(on="maybe"), "neither on nor off"), ("a: [", "can't be read"), ("just words", "can't be read"), ("", "can't be read"),
                             (None, "is not there"), ("a: &a [*a]\n" + gate(), "can't be read")):
            with self.subTest(words):
                self.assertIn(words, why({GATEWAY["file"]: gate()}, {GATEWAY["file"]: after}))

    def test_a_moved_file_waits_also_when_the_new_one_says_the_same(self):
        self.assertIn("is not there", why({GATEWAY["file"]: gate()}, {"gate/other.yaml": gate()}))

    def test_the_application_that_says_which_file_counts(self):
        files = {GATEWAY["file"]: gate(), GATEWAY["app"]: APP}
        self.assertEqual(why(files, {**files, GATEWAY["app"]: APP.replace("automated: true", "automated: false")}), "")
        for after in (APP.replace("values.yaml", "other.yaml"), APP.replace("path: gate", "path: gate2"), APP.replace("valueFiles:", "parameters: [{name: paid.cap, value: '900'}]\n      valueFiles:"), None):
            with self.subTest(after):
                self.assertIn("apps/gate.yaml", why(files, {**files, GATEWAY["app"]: after}))

    def test_on_and_off(self):
        self.assertIn("goes from 0 to 90", gates(gate(), gate(on=False)), "switching it on is the owner's too")


class TheOthers(unittest.TestCase):
    def acts(self, after, before=None):
        return why({ACTS["file"]: before or acts()}, {ACTS["file"]: after})

    def test_the_product_acts(self):
        def studio(**more):
            return {"unit": "credits", "period": "month", "amount": 5000, "per_act": 300, "per_run": 600, **more}
        for after, words in ((acts(studio=studio(amount=6000)), "studio, credits a month goes from 5,000 to 6,000"), (acts(studio=studio(per_act=301)), "studio, an act"),
                             (acts(studio=studio(per_run=None)), "studio, a run goes from 600 to 5,000"), (acts(studio=studio(period="day")), "goes from 5,000 to 155,000"),
                             (acts(studio=studio(period="moon")), "for how long"), (acts(studio=studio(), more=studio()), "more, credits a month is new"),
                             (acts(films=studio()), "can't be found any more"), (acts(studio="much"), "can't be read"), ("admin: {config: {acts_switch: 'on'}}", "`budgets` is not there")):
            with self.subTest(words):
                self.assertIn(words, self.acts(after))
        self.assertEqual(self.acts(acts(studio=studio(amount=4000, per_act=200))), "")
        self.assertEqual(self.acts(acts("off")), "")
        self.assertIn("goes from 0 to", self.acts(acts(), acts("off")))

    def test_plain_values(self):
        def live_(**more):
            return why({LIVE["file"]: live()}, {LIVE["file"]: live(**more)})
        for more, words in (({"main": True}, "`live.main` goes from 0 to 1"), ({"main": "on"}, "`live.main` goes"), ({"networks": "testnet,mainnet"}, "`live.networks`: mainnet is new"),
                            ({"day": "5"}, "`live.day` goes from 0 to 5"), ({"day": None}, "not a number"), ({"networks": 7}, "can't be read")):
            with self.subTest(words):
                self.assertIn(words, live_(**more))
        self.assertEqual(live_(most="50"), "", "0 was no limit, 50 is one")
        self.assertIn("from 50 to no limit", why({LIVE["file"]: live(most="50")}, {LIVE["file"]: live()}))
        self.assertEqual(why({LIVE["file"]: live(networks="testnet,mainnet")}, {LIVE["file"]: live()}), "")

    def test_the_runners_file_is_read_and_never_run(self):
        def runners(after):
            return why({RUNNERS["file"]: PAID}, {RUNNERS["file"]: after}, "engine")
        for after, words in ((PAID.replace("250.0", "500.0"), "the runners of app a month goes from 250 to 500"), (PAID.replace('"second"', "None"), "the end of app's, `second` can't be found"),
                             (PAID.replace("0.9", "9"), "the share"), (PAID.replace("0.004", "0.0004"), "USD_PER_2VCPU_MINUTE"), (PAID.replace("BUDGETS", "LIMITS"), "`BUDGETS` is not there"),
                             (PAID + 'BUDGETS = BUDGETS + ({"repo": "app", "usd": 1.0},)\n', "is set twice"), (PAID + "BUDGETS += ()\n", "is set twice"),
                             (PAID.replace("250.0", "50 * 50"), "is not there"), (PAID.replace(")\nF", '    {"repo": "web", "usd": 5.0},\n)\nF'), "web a month is new"), ("def", "can't be read"),
                             ("import os; os._exit(0)", "is not there")):
            with self.subTest(words):
                self.assertIn(words, runners(after))
        self.assertEqual(runners(PAID.replace("250.0", "100.0") + "def more(): pass\n"), "")

    def test_another_file_or_repository_is_not_looked_at(self):
        self.assertEqual(why({"a.py": "1"}, {"a.py": "2"}), "")
        self.assertEqual(why({GATEWAY["file"]: gate()}, {GATEWAY["file"]: gate(cap=900)}, "engine"), "")
        self.assertIn("goes from", why({GATEWAY["file"]: gate()}, {GATEWAY["file"]: gate(cap=900)}, "LAB"), "to both servers `Lab` is `lab`")


class TheList(unittest.TestCase):
    def test_every_entry_says_who_set_it_and_when_and_why(self):
        self.assertEqual(len(ml.limits_in(yaml.safe_dump({"limits": LIMITS}))), 4)
        for gone in ("name", "repo", "file", "set_by", "set_on", "amount", "why", "cap", "secret"):
            with self.subTest(gone), self.assertRaises(ml.Unknown):
                ml.limits_in(yaml.safe_dump({"limits": [{k: v for k, v in GATEWAY.items() if k != gone}]}))
        for text in ("", "limits: []", "limits: 5", "limits: [{read: guess}]", "limits: ["):
            with self.subTest(text), self.assertRaises(ml.Unknown):
                ml.limits_in(text)

    def test_who_is_a_person(self):
        self.assertEqual(ml.people("allowed_actors: [Owner, builder, 'the[bot]', agent]\nbuilders: {logins: [Builder]}\nbot_login: agent"), ["Owner"])
        for text in ("", "allowed_actors: 5", "a: [", "allowed_actors: [x]\nbuilders: 5"):
            self.assertEqual(ml.people(text), [])

    def test_the_rule_its_list_and_its_tests_are_closed(self):
        for path in ("scripts/agentlib/moneylimits.py", "money-limits.yml", "tests/test_money_limits.py", "mergequeue/tests/test_money_limits_line.py"):
            self.assertTrue(controlpaths.person_only(path), path)


class AsItIsAsked(unittest.TestCase):
    """`main`, between two commits of a real repository."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.repo = os.path.join(folder.name, "main"), os.path.join(folder.name, "lab")
        os.makedirs(os.path.join(self.root, "scripts", "agentlib"))
        os.makedirs(self.repo)
        self.put(self.root, "money-limits.yml", yaml.safe_dump({"limits": LIMITS}))
        self.put(self.root, "business.yml", "allowed_actors: [owner]\n")
        self.git("init", "-q", "-b", "main")
        self.first = self.commit(**{GATEWAY["file"]: gate(), "other": "1"})

    def put(self, root, path, text):
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as file:
            file.write(text)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t.invalid", "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, **files):
        for path, text in files.items():
            self.put(self.repo, path, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def ask(self, after, repo="lab"):
        out, ask = io.StringIO(), {"repo": repo, "git_dir": os.path.join(self.repo, ".git"), "before": self.first, "after": after}
        with mock.patch.object(ml, "__file__", os.path.join(self.root, "scripts", "agentlib", "moneylimits.py")), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(ask))), redirect_stdout(out):
            self.assertEqual(ml.main(), 0)
        return json.loads(out.getvalue())

    def test_the_answer(self):
        self.assertEqual(self.ask(self.commit(other="2")), {"why": "", "people": ["owner"]})
        self.assertIn("goes from 100 to 300", self.ask(self.commit(**{GATEWAY["file"]: gate(cap=300)}))["why"])

    def test_a_renamed_file_and_a_link_in_its_place(self):
        self.git("mv", GATEWAY["file"], "gate/new.yaml")
        self.assertIn("is not there", self.ask(self.commit())["why"])
        os.symlink("new.yaml", os.path.join(self.repo, GATEWAY["file"]))
        self.assertIn("is no plain file", self.ask(self.commit())["why"])

    def test_without_a_list_nothing_is_held_and_with_a_broken_one_everything(self):
        after = self.commit(**{GATEWAY["file"]: gate(cap=300)})
        self.put(self.root, "money-limits.yml", "limits: [")
        self.assertIn("is not known", self.ask(after)["why"])
        os.unlink(os.path.join(self.root, "money-limits.yml"))
        self.assertEqual(self.ask(after)["why"], "")

    def test_a_commit_that_is_not_there(self):
        self.assertIn("can't be read", self.ask("0" * 40)["why"])


if __name__ == "__main__":
    unittest.main()
