"""The nine scheduled jobs that read the open web on the forge (docs/security.md, "A scheduled job that reads the web"):
by name, by the broker's own word, and nobody else."""

import json
import os
import sys
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import egress  # noqa: E402
import runchain  # noqa: E402
import test_broker  # noqa: E402
from test_egress import EGRESS, PROXY_TOKEN, EgressCase  # noqa: E402
from test_forge_runs import setUpModule  # noqa: E402,F401
from test_run_chain import GRANT, START, ChainCase, Room, sha  # noqa: E402

NINE = ("ideas-scout", "model-watch-daily", "ui-scout", "os-scout", "rice-watch", "standards-watch", "model-watch", "competitor-watch", "visual-watch")
SCHEDULES = os.path.join(os.path.dirname(os.path.dirname(HERE)), "schedules")
ASK = {"schema": 1, "step": "model", "purpose": "schedule", "account": 1, "files": {"in": {"sha256": sha("x"), "bytes": 5}}}


def head_of(name) -> list:
    with open(os.path.join(SCHEDULES, name), encoding="utf-8") as handle:
        return handle.read().split("\n---", 1)[0].splitlines()


class Names(unittest.TestCase):
    def test_the_nine_stand_by_name_and_no_other(self):
        self.assertEqual(runchain.WEB_JOBS, {"bromigos": frozenset(NINE)})
        for job in NINE:
            for said in ("", " (trial)", " (event)", " (late)", " (trial) (late)"):
                self.assertEqual(runchain.web_job("bromigos", "schedule", "model", f"schedule {job}{said}"), job)
        reads_web = {name[:-3] for name in os.listdir(SCHEDULES) if name.endswith(".md") and any(line.startswith("tools:") and "web" in line for line in head_of(name))}
        self.assertLessEqual(set(NINE), reads_web, "each is a job whose brief has the web")
        others = {name[:-3] for name in os.listdir(SCHEDULES) if name.endswith(".md")} - set(NINE)
        self.assertGreater(len(others), 40)
        for job in others:
            self.assertEqual(runchain.web_job("bromigos", "schedule", "model", f"schedule {job}"), "", job)

    def test_only_the_model_s_step_of_a_schedule_by_its_whole_name(self):
        for asked in (("other", "schedule", "model", "schedule ui-scout"), ("bromigos", "work", "agent", "schedule ui-scout"), ("bromigos", "schedule", "report", "schedule ui-scout"),
                      ("bromigos", "schedule", "file", "schedule ui-scout"), ("bromigos", "schedule", "model", "work ui-scout#7"), ("bromigos", "schedule", "model", "schedule ui-scout2"),
                      ("bromigos", "schedule", "model", "schedule ui-scout x"), ("bromigos", "schedule", "model", "schedule shift-doctor (ui-scout)"),
                      ("bromigos", "schedule", "model", "x schedule ui-scout"), ("bromigos", "schedule", "model", "schedule ui-scout\n"), ("bromigos", "schedule", "model", None)):
            self.assertEqual(runchain.web_job(*asked), "", asked)


class Asks(ChainCase):
    """The step that starts the model: the word is this broker's, by the name the tick began the chain with."""

    kinds = ("schedule",)

    def words(self, name, **more) -> tuple:
        self.is_step("prepare", "schedule.yml", name=name, about={})
        self.rows.says["ask"] = {"step": "model", "try": 1, "state": "asked", "send": ["in"]}
        status = self.chain("ask", {**ASK, **more}, GRANT)[0]
        return status, self.rows.last("ask")["words"] if status == 200 else None

    def test_by_the_name_alone(self):
        with unittest.mock.patch.dict(runchain.WEB_JOBS, {"example": frozenset(("ui-scout",))}):
            self.assertEqual(self.words("schedule ui-scout"), (200, {"purpose": "schedule", "account": 1, "web_job": "ui-scout"}))
            self.assertEqual(self.words("schedule rice-watch"), (200, {"purpose": "schedule", "account": 1}))
        self.assertEqual(self.words("schedule ui-scout"), (200, {"purpose": "schedule", "account": 1}), "another business's list is none")

    def test_nobody_can_ask_for_it(self):
        with unittest.mock.patch.dict(runchain.WEB_JOBS, {"example": frozenset(("ui-scout",))}):
            for name in ("schedule ui-scout", "schedule rice-watch"):
                for word in ({"web_job": "ui-scout"}, {"web": True}):
                    self.assertEqual(self.words(name, **word), (400, None))


class Grants(EgressCase, Room):
    """What the room's model step gets with its claim, in a business whose egress purposes have no schedule, as ours."""

    kinds = ("schedule",)
    MODEL = {"start": START, "step": "model", "try": "1"}

    def setUp(self):
        super().setUp()
        data = json.loads(json.dumps(EGRESS))
        data["businesses"]["example"].update(web={"bytes": 262144, "requests": 5000}, held={"token": "api.anthropic.com"})
        self.data = data
        self.broker.egress.config = egress.parse_egress_config(json.dumps(data), {"example", "empty"})
        self.broker.egress.save = lambda: True
        self.assertNotIn("schedule", self.broker.egress.purposes("example"))
        patched = unittest.mock.patch.dict(runchain.WEB_JOBS, {"example": frozenset(("ui-scout",))})
        patched.start()
        self.addCleanup(patched.stop)

    def run_of(self, **words):
        self.rows.says["register"] = {"result": "registered", "kind": "schedule", "words": {"purpose": "schedule", "account": 1, **words}}
        self.assertIs(self.register(self.MODEL, "schedule.yml")[1].get("registered"), True, self.last())
        status, answer = self.claim(self.api.add("model-1", 1), self.MODEL, job="Model")
        self.assertEqual(status, 200, self.last())
        return answer

    def test_a_job_on_the_list_has_the_web_and_its_token_is_held(self):
        answer = self.run_of(web_job="ui-scout")
        self.assertEqual((answer["egress"]["web"], answer["egress"]["held"]), (True, ["token"]))
        self.assertNotEqual(answer["token"], test_broker.ACCOUNT_ONE, "a run that reads strangers' pages holds a stand-in")
        status, said = self.resolve(answer["egress"]["grant"])
        self.assertEqual((status, said["web"], said["job"], said["purpose"], said["repository"], said["push"]), (200, True, "ui-scout", "schedule", "", False))
        self.assertFalse({"github_token", "forge", "forge_home", "reads"} & set(said), "nothing but the web")
        self.assertEqual(self.github.calls, [])
        self.assertEqual(self.egress_line()["job"], "ui-scout")
        issued = [line for line in self.lines if line.get("event") == "ticket" and line.get("decision") == "issued"][-1]
        self.assertEqual((issued["web"], issued["web_job"]), (True, "ui-scout"))

    def test_its_cap_is_a_run_s(self):
        grant = self.run_of(web_job="ui-scout")["egress"]["grant"]
        handed = 0
        for _ in range(10):       # each takes a hundred of its requests too
            status, slice_ = self.port.handle("POST", "/v1/egress/web", {"authorization": f"Bearer {PROXY_TOKEN}"}, "192.0.2.30", json.dumps({"grant": grant, "bytes": 65536}).encode())
            self.assertEqual(status, 200)
            handed += slice_["bytes"]
        self.assertEqual(handed, 262144)

    def test_any_other_scheduled_job_has_no_grant_at_all(self):
        answer = self.run_of()
        self.assertNotIn("egress", answer)
        self.assertEqual(answer["token"], test_broker.ACCOUNT_ONE, "as before")

    def test_a_name_taken_off_the_list_has_none_from_then_on(self):
        self.assertNotIn("egress", self.run_of(web_job="rice-watch"))

    def test_switched_off_for_the_business(self):
        del self.data["businesses"]["example"]["web"]
        self.broker.egress.config = egress.parse_egress_config(json.dumps(self.data), {"example", "empty"})
        answer = self.run_of(web_job="ui-scout")
        self.assertNotIn("egress", answer)

    def test_no_key_for_a_site_goes_with_it(self):
        for name in ("reddit_client_id", "reddit_client_secret"):
            with open(os.path.join(self.dir.name, "example", name), "w", encoding="ascii") as handle:
                handle.write("reddit-value-1234567890\n")
        self.assertNotIn("feeds", self.run_of(web_job="ui-scout"))

    def test_a_restart_keeps_the_word(self):
        grant = self.run_of(web_job="ui-scout")["egress"]["grant"]
        kept = json.loads(json.dumps(self.broker.egress.grants.snapshot(self.now)))
        self.broker.egress.grants = egress.EgressGrants()
        self.assertEqual(self.broker.egress.grants.restore(kept, self.now), 1)
        found = self.broker.egress.grants.find(grant, self.now)
        self.assertEqual((found.web, found.web_job), (True, "ui-scout"))
        for bad in ("Not a job", 7):
            broken = {key: {**row, "web_job": bad} for key, row in kept.items()}
            with self.assertRaises(ValueError):
                egress.EgressGrants().restore(broken, self.now)

    def test_a_registered_run_survives_a_restart_with_its_word(self):
        self.rows.says["register"] = {"result": "registered", "kind": "schedule", "words": {"purpose": "schedule", "account": 1, "web_job": "ui-scout"}}
        self.register(self.MODEL, "schedule.yml")
        kept = json.loads(json.dumps(self.broker.memory.snapshot(self.now)))
        self.broker.memory.__init__()
        self.broker.memory.restore(kept, self.now)
        answer = self.claim(self.api.add("model-1", 1), self.MODEL, job="Model")[1]
        self.assertIs(answer["egress"]["web"], True)


# The classes it stands on have their own tests: they are not run here again.
for _name in [name for name in dir(Room) if name.startswith("test_")]:
    setattr(Grants, _name, None)
del Room, EgressCase, ChainCase


if __name__ == "__main__":
    unittest.main()
