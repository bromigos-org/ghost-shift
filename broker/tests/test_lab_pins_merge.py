"""The pin bot's pull request merges by itself (broker/labpins.py `merge`;
docs/lab-pins.md, "The merge"): when its checks are green, `validate` (every
chart's tests) among them, and it changes only pins, the broker's pin keeper
queues it for the coordinator's merge queue, the same path every merge takes.
Never while a desk is in a call or about to start one: then it waits, and a
pin queued before the call is taken out. Nothing here touches the network.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskstarter  # noqa: E402
import labpins  # noqa: E402
import test_broker  # noqa: E402
from test_broker import NOW, Case, sign  # noqa: E402
from test_lab_pins import CONFIG, LAB, READ, WRITE, FakeGitHub, pin_claims  # noqa: E402

HEAD = "c" * 40
PULLS = f"/repos/{LAB}/pulls?head=example-org:lab-follows-main&state=open&per_page=5"
RUNS = f"/repos/{LAB}/commits/{HEAD}/check-runs?per_page=100"
FILES = f"/repos/{LAB}/pulls/755/files?per_page=100"
SOURCES = f"/repos/{LAB}/contents/pins/sources.yaml?ref=master"
AFTER = f"/repos/{LAB}/contents/pins/after.yaml?ref=master"
COMMENTS = f"/repos/{LAB}/issues/755/comments"
LABELS = f"/repos/{LAB}/issues/755/labels"
UNLABEL = f"/repos/{LAB}/issues/755/labels/merge-queue"
# Outside the store's nightly dumps window (11:25 to 12:05 UTC).
DAY = NOW - NOW % 86400
NOON = DAY + 13 * 3600
DUMPS = DAY + 11 * 3600 + 40 * 60

SOURCES_YAML = """sources:
  - name: agent-broker
    pins:
      - {file: helm/agent-broker/values.yaml, style: pair}
  - name: agent-deskview
    pins:
      - {file: "helm/deskview/values.yaml", style: pair}
"""
AFTER_YAML = """after:
  - id: claude-pool-on
    edits:
      - file: helm/session-store/values.yaml
        old: "x"
        new: "y"
"""


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def answer(value, status=200):
    return status, json.dumps(value).encode()


def pull(**changes):
    found = {"number": 755, "title": "Lab follows main: agent-broker to 993dc2f", "draft": False, "user": {"login": "bromigos-lab-pins[bot]", "type": "Bot"},
             "head": {"ref": "lab-follows-main", "sha": HEAD, "repo": {"full_name": LAB}}, "base": {"ref": "master"}, "labels": []}
    found.update(changes)
    return found


def contents(text):
    return {"content": base64.b64encode(text.encode()).decode()}


class Pins(Case):
    """The keeper, its two Apps and a stand-in for GitHub with one pin pull request, green."""

    def setUp(self):
        super().setUp()
        # The two Apps' files and GitHub, as test_lab_pins.py's.
        apps = {}
        for kind, values in (("pins", {"github_app_id": "4001", "github_app_installation_id": "111", "github_app_private_key": "a stand-in"}),
                             ("events", {"github_app_id": "4002", "github_app_private_key": "a stand-in"})):
            base = os.path.join(self.dir.name, f"{kind}-app")
            os.makedirs(os.path.join(base, "example"))
            for name, value in values.items():
                with open(os.path.join(base, "example", name), "w", encoding="ascii") as handle:
                    handle.write(value)
            apps[kind] = base
        self.github = FakeGitHub()
        config = labpins.parse_lab_pins_config(json.dumps(CONFIG), {"example", "empty"})
        self.broker.lab_pins = labpins.LabPinsDesk(config, apps["pins"], apps["events"], send=self.github,
                                                   jwt=lambda app_id, key, now: f"jwt-{app_id}")
        self.live = []
        self.now = NOON
        self.keeper_lines = []
        self.keeper = labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: self.keeper_lines.append(f), clock=lambda: self.now,
                                        live=lambda: self.live)
        a = self.github.answers
        a[PULLS] = answer([pull()])
        a[RUNS] = answer({"check_runs": [{"name": "validate", "status": "completed", "conclusion": "success"},
                                         {"name": "Business lane check", "status": "completed", "conclusion": "skipped"}]})
        a[FILES] = answer([{"filename": "helm/agent-broker/values.yaml"}, {"filename": "helm/deskview/values.yaml"}])
        a[SOURCES] = answer(contents(SOURCES_YAML))
        a[AFTER] = answer(contents(AFTER_YAML))
        a[COMMENTS] = answer({"id": 1}, 201)
        a[LABELS] = answer([{"name": "merge-queue"}])
        a[UNLABEL] = answer([])

    def writes(self):
        return [c for c in self.github.calls if c[0] in ("POST", "DELETE") and "/access_tokens" not in c[1]]

    def minute(self):
        self.now += labpins.GUARD_SECONDS
        return self.keeper.watch_once()

    def round_begins(self):
        """The pin workflow asks the broker for its round's tokens, now."""
        self.broker.clock = lambda: self.now
        token = sign(pin_claims(iat=int(self.now), nbf=int(self.now), exp=int(self.now) + 300))
        self.assertEqual(self.broker.handle("POST", "/v1/lab-pins/token", {"authorization": f"Bearer {token}"}, "192.0.2.70", b"")[0], 200)

    def checks(self, status, conclusion=None):
        self.github.answers[RUNS] = answer({"check_runs": [{"name": "validate", "status": status, "conclusion": conclusion}]})


class Merge(Pins):
    def test_a_green_pin_pull_request_is_queued_for_the_merge_queue(self):
        self.assertEqual(self.keeper.merge_once(), "queued")
        comment, label = self.writes()
        self.assertEqual((comment[0], comment[1], comment[2]), ("POST", COMMENTS, "Bearer " + WRITE[:9]))
        record = json.loads(re.search(r"<!-- merge-queue (\{.*?\}) -->", comment[3]["body"]).group(1))
        self.assertEqual(record, {"op": "enqueue", "sha": HEAD, "by": "lab-pins"})
        self.assertEqual((label[1], label[3]), (LABELS, {"labels": ["merge-queue"]}))
        self.assertEqual(self.broker.lab_pins.queued, (755, HEAD))
        # Reads with the events App's read-only token; the two writes with the lab-pins App's.
        reads = [c for c in self.github.calls if c[0] == "GET" and c[1].startswith("/repos/")]
        self.assertTrue(reads and all(c[2] == "Bearer " + READ[:9] for c in reads))
        self.assertEqual(self.keeper_lines, [{"event": "lab_pins_merge", "result": "queued"}])
        self.assertNotIn(WRITE, json.dumps(self.keeper_lines))
        self.assertNotIn(READ, json.dumps(self.keeper_lines))
        # Already in the queue: nothing more.
        self.github.answers[PULLS] = answer([pull(labels=[{"name": "merge-queue"}])])
        before = len(self.writes())
        self.assertEqual(self.keeper.merge_once(), "queued_already")
        self.assertEqual(len(self.writes()), before)

    def test_while_a_desk_is_in_a_call_nothing_is_queued_or_even_read(self):
        self.live = ["example"]
        self.assertEqual(self.keeper.merge_once(), "held_live_call")
        self.assertEqual(self.github.calls, [])
        self.assertEqual(self.keeper_lines, [{"event": "lab_pins_merge", "result": "held_live_call", "live": ["example"]}])
        self.live = []
        self.assertEqual(self.keeper.merge_once(), "queued", "the next round after the call queues it")

    def test_no_desk_state_and_the_nightly_window_hold_it_too(self):
        blind = labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: None, clock=lambda: self.now)
        self.assertEqual(blind.merge_once(), "held_no_desk_state", "a broker with no desk starter cannot tell: it never merges blind")

        def broken():
            raise RuntimeError("no")
        self.assertEqual(labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: None, clock=lambda: self.now, live=broken).merge_once(),
                         "held_no_desk_state")
        self.now = DUMPS
        self.assertEqual(self.keeper.merge_once(), "held_quiet_window")
        self.assertEqual(self.github.calls, [])

    def test_a_call_that_starts_after_it_was_queued_takes_it_out(self):
        self.assertEqual(self.keeper.merge_once(), "queued")
        self.assertIsNone(self.keeper.guard_once(), "no call: the guard reads nothing")
        calls = len(self.github.calls)
        self.github.answers[PULLS] = answer([pull(labels=[{"name": "merge-queue"}])])
        self.live = ["example"]
        self.assertEqual(self.keeper.guard_once(), "taken_out_live_call")
        unlabel, said = self.writes()[-2:]
        self.assertEqual((unlabel[0], unlabel[1]), ("DELETE", UNLABEL))
        self.assertEqual(said[1], COMMENTS)
        self.assertIn("a call is on VECTOR's desk", said[3]["body"])
        self.assertNotIn("merge-queue {", said[3]["body"], "no record: the queue reads the label")
        self.assertEqual(self.broker.lab_pins.queued, ())
        self.assertGreater(len(self.github.calls), calls)
        # Once out, the guard has nothing to watch; after the call the same head is queued again (not a try).
        self.assertIsNone(self.keeper.guard_once())
        self.live = []
        self.github.answers[PULLS] = answer([pull()])
        self.assertEqual(self.keeper.merge_once(), "queued")
        self.assertEqual(self.broker.lab_pins.tries[HEAD], 1)

    def test_checks_must_be_finished_green_with_validate_among_them(self):
        a = self.github.answers
        for runs, word in (([{"name": "validate", "status": "in_progress", "conclusion": None}], "checks_pending"),
                           ([{"name": "validate", "status": "completed", "conclusion": "failure"}], "checks_red"),
                           ([{"name": "validate", "status": "completed", "conclusion": "success"},
                             {"name": "Business lane check", "status": "completed", "conclusion": "cancelled"}], "checks_red"),
                           ([{"name": "diagrams", "status": "completed", "conclusion": "success"}], "checks_pending"),
                           ([], "checks_pending")):
            a[RUNS] = answer({"check_runs": runs})
            self.assertEqual(self.keeper.merge_once(), word, runs)
        self.assertEqual(self.writes(), [])

    def test_only_the_bots_own_pull_request_of_pins_alone(self):
        a = self.github.answers
        for other in (pull(user={"login": "someone", "type": "User"}), pull(title="Bump everything"), pull(draft=True),
                      pull(head={"ref": "lab-follows-main", "sha": HEAD, "repo": {"full_name": "someone/lab"}}),
                      pull(base={"ref": "next"})):
            a[PULLS] = answer([other])
            self.assertEqual(self.keeper.merge_once(), "no_pull")
        a[PULLS] = answer([pull()])
        a[FILES] = answer([{"filename": "helm/agent-broker/values.yaml"}, {"filename": ".github/workflows/validate.yml"}])
        self.assertEqual(self.keeper.merge_once(), "other_files", "a file no pin names: a person merges it")
        a[FILES] = answer([{"filename": "scripts/pins/follow.py", "previous_filename": "helm/deskview/values.yaml"}])
        self.assertEqual(self.keeper.merge_once(), "other_files")
        a[FILES] = answer([{"filename": "pins/after.yaml"}, {"filename": "helm/session-store/values.yaml"}])
        self.assertEqual(self.keeper.merge_once(), "queued", "pins/after.yaml's own edits and its entry's removal are the bot's")

    def test_a_head_the_queue_took_out_twice_waits_for_a_person(self):
        self.assertEqual(self.keeper.merge_once(), "queued")
        # The queue took it out (it removes the label with its dequeued record): queued once more, then no more.
        self.assertEqual(self.keeper.merge_once(), "queued")
        self.assertEqual(self.keeper.merge_once(), "queue_took_it_out")
        # A new head (the bot's next round) is a new change.
        new = "d" * 40
        self.github.answers[PULLS] = answer([pull(head={"ref": "lab-follows-main", "sha": new, "repo": {"full_name": LAB}})])
        self.github.answers[f"/repos/{LAB}/commits/{new}/check-runs?per_page=100"] = self.github.answers[RUNS]
        self.assertEqual(self.keeper.merge_once(), "queued")

    def test_githubs_refusals_are_words_and_nothing_is_kept(self):
        self.github.answers[COMMENTS] = answer({"message": "Resource not accessible by integration"}, 403)
        self.assertEqual(self.keeper.merge_once(), "queue_github_403")
        self.assertEqual(self.broker.lab_pins.queued, ())
        self.github.answers[PULLS] = answer({"message": "x"}, 500)
        self.assertEqual(self.keeper.merge_once(), "github_500")

    def test_the_round_merges_then_dispatches_and_guards_between(self):
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            if len(slept) > 16:
                raise StopIteration
            self.now += seconds
        keeper = labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: self.keeper_lines.append(f), clock=lambda: self.now,
                                   sleep=sleep, live=lambda: self.live)
        self.github.answers[PULLS] = answer([])
        with self.assertRaises(StopIteration):
            keeper.run()
        self.assertEqual(set(slept), {labpins.GUARD_SECONDS})
        events = [(line["event"], line["result"]) for line in self.keeper_lines]
        self.assertEqual(events, [("lab_pins_merge", "no_pull"), ("lab_pins_merge", "no_pull"), ("lab_pins_keeper", "dispatched")],
                         "a look as it starts, then one round in 16 minutes")

    # --- between the rounds (PinKeeper.watch_once; 2026-12-22)

    def test_a_head_that_turns_green_is_queued_within_a_minute_of_it(self):
        self.assertIsNone(self.minute(), "nothing to look at: no call")
        self.assertEqual(self.github.calls, [])
        self.round_begins()
        self.assertIsNone(self.keeper.watch_once(), "it has not pushed yet")
        self.checks("queued")
        self.assertEqual(self.minute(), "checks_pending")
        self.checks("in_progress")
        for _ in range(3):
            before = len(self.github.calls)
            self.assertIsNone(self.minute())
            self.assertEqual(len(self.github.calls), before, "no check has ever ended this early: not asked")
        for _ in range(4):
            before = len(self.github.calls)
            self.assertIsNone(self.minute())
            self.assertEqual([c[1] for c in self.github.calls[before:]], [RUNS], "one call a minute, on tokens it has")
        self.checks("completed", "success")
        self.assertEqual(self.minute(), "queued")
        before = len(self.github.calls)
        self.assertIsNone(self.minute())
        self.assertEqual(len(self.github.calls), before, "queued: nothing more to watch")
        self.assertEqual([line["result"] for line in self.keeper_lines], ["checks_pending", "queued"])

    def test_a_red_head_and_a_new_one_end_the_watch_of_the_old(self):
        desk = self.broker.lab_pins
        self.checks("in_progress")
        self.keeper.merge_once()
        self.now += labpins.WATCH_AFTER_SECONDS
        self.checks("completed", "failure")
        self.assertEqual(self.minute(), "checks_red")
        self.assertIsNone(self.minute())
        # The bot pushed: the old head's run is cancelled, and the look finds the new one.
        self.checks("in_progress")
        self.keeper.merge_once()
        self.checks("completed", "cancelled")
        new = "d" * 40
        self.github.answers[PULLS] = answer([pull(head={"ref": "lab-follows-main", "sha": new, "repo": {"full_name": LAB}})])
        self.github.answers[f"/repos/{LAB}/commits/{new}/check-runs?per_page=100"] = answer({"check_runs": []})
        self.now += labpins.WATCH_AFTER_SECONDS
        self.assertEqual(self.minute(), "checks_pending")
        self.assertEqual(desk.watching, (new, self.now))

    def test_a_head_held_by_a_call_is_queued_a_minute_after_it(self):
        self.live = ["example"]
        self.assertEqual(self.keeper.merge_once(), "held_live_call")
        self.assertIsNone(self.minute())
        self.assertEqual(self.github.calls, [], "in a call nothing is read")
        self.live = []
        self.assertEqual(self.minute(), "queued")
        # A call took it out: back in the queue a minute after that call.
        self.github.answers[PULLS] = answer([pull(labels=[{"name": "merge-queue"}])])
        self.live = ["example"]
        self.assertEqual(self.keeper.guard_once(), "taken_out_live_call")
        self.assertIsNone(self.minute())
        self.live = []
        self.github.answers[PULLS] = answer([pull()])
        self.assertEqual(self.minute(), "queued")

    def test_a_round_that_begins_while_it_looks_is_not_lost(self):
        self.broker.lab_pins.look_again(self.now)
        answered = self.github.answers[PULLS]
        self.github.answers[PULLS] = answer([])
        send = self.broker.lab_pins.send

        def during(method, url, *rest):
            if url.endswith(PULLS) and not begun:
                begun.append(1)
                self.broker.lab_pins.look_again(self.now + labpins.ROUND_SECONDS)
            return send(method, url, *rest)
        begun = []
        self.broker.lab_pins.send = during
        self.assertEqual(self.keeper.watch_once(), "no_pull")
        self.github.answers[PULLS] = answered
        self.assertEqual(self.minute(), "queued")

    def test_a_head_whose_checks_never_end_is_not_asked_about_for_ever(self):
        self.checks("in_progress")
        self.keeper.merge_once()
        self.now += labpins.WATCH_SECONDS
        before = len(self.github.calls)
        self.assertIsNone(self.minute())
        self.assertEqual(len(self.github.calls), before)

    def test_a_check_beside_validate_does_not_end_the_watch(self):
        self.github.answers[RUNS] = answer({"check_runs": [{"name": "diagrams", "status": "completed", "conclusion": "success"}]})
        self.assertEqual(self.keeper.merge_once(), "checks_pending")
        self.now += labpins.WATCH_AFTER_SECONDS
        self.assertIsNone(self.minute())
        self.checks("completed", "success")
        self.assertEqual(self.minute(), "queued")

    def test_a_failed_mint_is_tried_again_and_a_round_comes_sooner(self):
        mint = "/app/installations/111/access_tokens"
        self.github.answers[mint] = answer({"message": "x"}, 502)
        self.broker.lab_pins.look_again(self.now)
        self.assertEqual(self.keeper.watch_once(), "github_502")
        self.assertIsNone(self.minute())
        del self.github.answers[mint]
        self.round_begins()
        self.assertEqual(self.minute(), "queued", "the round's look does not wait for the retry's")
        self.broker.lab_pins._own = ()
        self.github.answers[mint] = answer({"message": "x"}, 502)
        self.now += 1
        self.broker.lab_pins.look_again(self.now)
        self.minute()
        del self.github.answers[mint]
        self.now += labpins.RETRY_SECONDS
        self.assertEqual(self.minute(), "queued")

    def test_a_refused_write_is_tried_again_with_new_tokens(self):
        self.github.answers[COMMENTS] = answer({"message": "Bad credentials"}, 401)
        self.assertEqual(self.keeper.merge_once(), "queue_github_401")
        self.github.answers[COMMENTS] = answer({"id": 1}, 201)
        self.assertIsNone(self.minute())
        self.now += labpins.RETRY_SECONDS
        minted = sum("/access_tokens" in c[1] for c in self.github.calls)
        self.assertEqual(self.minute(), "queued")
        self.assertEqual(sum("/access_tokens" in c[1] for c in self.github.calls), minted + 2)
        self.assertNotIn(WRITE, repr(self.broker.lab_pins))

    def test_a_question_github_does_not_answer_is_asked_again_with_new_tokens(self):
        self.checks("in_progress")
        self.keeper.merge_once()
        self.now += labpins.WATCH_AFTER_SECONDS
        self.github.answers[RUNS] = answer({"message": "Bad credentials"}, 401)
        self.assertIsNone(self.minute())
        minted = sum("/access_tokens" in c[1] for c in self.github.calls)
        self.checks("completed", "success")
        self.assertEqual(self.minute(), "queued")
        self.assertEqual(sum("/access_tokens" in c[1] for c in self.github.calls), minted + 2)


class Flaky(Pins):
    """A `validate` that is red by nothing but a step that passed when run again. The job, its steps and the annotation are
    those of 2026-12-27 (job 161344524618, run 52176765763): the pin stood until a person queued it. (Here with this
    file's head.)"""

    JOB, RUN, STEP = 161344524618, 52176765763, "Ansible role regression tests"
    SAID = '{"flaky":["Ansible role regression tests"],"master":[],"red":{},"unsure":[]}'
    JOB_PATH, RUN_PATH = f"/repos/{LAB}/actions/jobs/{JOB}", f"/repos/{LAB}/actions/runs/{RUN}"
    NOTES = f"/repos/{LAB}/check-runs/{JOB}/annotations?per_page=100"

    def setUp(self):
        super().setUp()
        self.real()

    def real(self, job=None, run=None, notes=None, steps=None, checks=None):
        a = self.github.answers
        a[RUNS] = answer({"check_runs": checks if checks is not None else [
            {"id": self.JOB, "name": "validate", "status": "completed", "conclusion": "failure"},
            {"id": 161339990001, "name": "validate (draft)", "status": "completed", "conclusion": "success"}]})
        a[self.JOB_PATH] = answer({"id": self.JOB, "run_id": self.RUN, "head_sha": HEAD, "head_branch": "lab-follows-main", "name": "validate",
                                   "workflow_name": "validate", "status": "completed", "conclusion": "failure", "run_attempt": 1,
                                   "steps": [{"name": n, "status": "completed", "conclusion": c} for n, c in steps or self.steps()], **(job or {})})
        a[self.RUN_PATH] = answer({"id": self.RUN, "path": ".github/workflows/validate.yml", "event": "pull_request", "head_sha": HEAD,
                                   "head_branch": "lab-follows-main", "conclusion": "failure", **(run or {})})
        a[self.NOTES] = answer(notes if notes is not None else self.notes(self.SAID))

    def steps(self, last="success", **ends):
        named = [("Set up job", "success"), (self.STEP, "failure"), ("Traefik route rule tests", "success"), ("Side tests of a draft", "skipped"),
                 ("Which pin failed", last), ("Complete job", "success")]
        return [(name, ends.get(name.split()[0], end)) for name, end in named]

    @staticmethod
    def notes(*said):
        return [{"title": "", "annotation_level": "warning", "message": "a span of pins/hold.yaml holds nothing"},
                *[{"title": "lab-pin-blame", "annotation_level": "warning", "message": text} for text in said],
                {"title": "", "annotation_level": "failure", "message": "Process completed with exit code 1."}]

    def test_the_red_of_december_27_goes_on_by_itself(self):
        self.assertEqual(self.keeper.merge_once(), "queued")
        comment, label = self.writes()
        record = json.loads(re.search(r"<!-- merge-queue (\{.*?\}) -->", comment[3]["body"]).group(1))
        self.assertEqual((record, label[3]), ({"op": "enqueue", "sha": HEAD, "by": "lab-pins"}, {"labels": ["merge-queue"]}))
        self.assertIn('`validate` failed only at "Ansible role regression tests", which passed when the same job ran it again', comment[3]["body"])
        self.assertNotIn("is green, every", comment[3]["body"])
        self.assertEqual(self.keeper_lines, [{"event": "lab_pins_merge", "result": "queued", "flaky": [self.STEP]}])
        for path in (self.JOB_PATH, self.RUN_PATH, self.NOTES):
            self.assertEqual([c[2] for c in self.github.calls if c[1] == path], ["Bearer " + READ[:9]], "read with the read-only token, once")

    def test_it_goes_on_within_a_minute_of_the_end(self):
        self.checks("in_progress")
        self.assertEqual(self.keeper.merge_once(), "checks_pending")
        self.now += labpins.WATCH_AFTER_SECONDS
        self.real()
        self.assertEqual(self.minute(), "queued")

    def test_a_real_failure_stays_red(self):
        for why, said in (("one image's pin", '{"flaky":[],"master":[],"red":{"agent-lead":{"commit":"%s","step":"%s","tests":[]}},"unsure":[]}' % ("a" * 40, self.STEP)),
                          ("a pin beside it", '{"flaky":["%s"],"master":[],"red":{"agent-lead":{}},"unsure":[]}' % self.STEP),
                          ("master", '{"flaky":["%s"],"master":["Voice tests"],"red":{},"unsure":[]}' % self.STEP),
                          ("unsure", '{"flaky":["%s"],"master":[],"red":{},"unsure":[{"step":"Together","tests":[]}]}' % self.STEP),
                          ("another step", '{"flaky":["Voice tests"],"master":[],"red":{},"unsure":[]}'),
                          ("one step too many", '{"flaky":["%s","Voice tests"],"master":[],"red":{},"unsure":[]}' % self.STEP),
                          ("none", '{"flaky":[],"master":[],"red":{},"unsure":[]}'), ("a list short", '{"flaky":["%s"],"master":[],"red":{}}' % self.STEP),
                          ("no list", '{"flaky":"%s","master":[],"red":{},"unsure":[]}' % self.STEP), ("not JSON", "flaky"), ("not an object", "[]")):
            with self.subTest(why):
                self.real(notes=self.notes(said))
                self.assertEqual(self.keeper.merge_once(), "checks_red")
        self.assertEqual(self.writes(), [])

    def test_what_github_keeps_of_the_job_must_agree(self):
        two = self.steps() + [("Voice tests", "failure")]
        for why, change in (("a step failed that the annotation does not name", {"steps": two}),
                            ("a step was cut off", {"steps": self.steps(Traefik="cancelled")}),
                            ("a failed step never ended", {"steps": self.steps(Traefik=None)}),
                            ("no step failed", {"steps": self.steps(Ansible="success")}),
                            ("the last step failed itself", {"steps": self.steps(last="failure")}),
                            ("the last step did not run", {"steps": self.steps(last="skipped")}),
                            ("there is no last step", {"steps": self.steps()[:4]}),
                            ("no annotation", {"notes": self.notes()}),
                            ("a second annotation, a test's", {"notes": self.notes(self.SAID, self.SAID)}),
                            ("more annotations than one answer holds", {"notes": self.notes(self.SAID) + self.notes() * 50}),
                            ("another head's job", {"job": {"head_sha": "d" * 40}}),
                            ("another job", {"job": {"id": 1}}),
                            ("a job that was cancelled", {"job": {"conclusion": "cancelled"}}),
                            ("another workflow", {"run": {"path": ".github/workflows/other.yml"}}),
                            ("another event", {"run": {"event": "workflow_dispatch"}}),
                            ("another branch", {"run": {"head_branch": "someone"}}),
                            ("another head's run", {"run": {"head_sha": "d" * 40}})):
            with self.subTest(why):
                self.real(**change)
                self.assertEqual(self.keeper.merge_once(), "checks_red")
        self.assertEqual(self.writes(), [])

    def test_only_validate_and_only_alone(self):
        mine = {"id": self.JOB, "name": "validate", "status": "completed", "conclusion": "failure"}
        for why, checks in (("another check is red too", [mine, {"id": 2, "name": "diagrams", "status": "completed", "conclusion": "failure"}]),
                            ("another check alone", [{**mine, "name": "diagrams"}]), ("a stopped runner's job", [{**mine, "conclusion": "cancelled"}]),
                            ("no number", [{**mine, "id": None}])):
            with self.subTest(why):
                self.real(checks=checks)
                self.assertEqual(self.keeper.merge_once(), "checks_red")
        self.assertEqual(self.writes(), [])

    def test_the_other_rules_hold_for_it_too(self):
        self.github.answers[FILES] = answer([{"filename": "helm/agent-broker/values.yaml"}, {"filename": ".github/workflows/validate.yml"}])
        self.assertEqual(self.keeper.merge_once(), "other_files", "its own workflow could say anything")
        self.github.answers[FILES] = answer([{"filename": "helm/agent-broker/values.yaml"}])
        self.live = ["example"]
        self.assertEqual(self.keeper.merge_once(), "held_live_call")
        self.live = []
        self.assertEqual([self.keeper.merge_once() for _ in range(3)], ["queued", "queued", "queue_took_it_out"], "a queue that finds it red ends it")

    def test_a_question_github_refuses_queues_nothing_and_is_asked_again(self):
        self.github.answers[self.NOTES] = answer({"message": "Resource not accessible by integration"}, 403)
        self.assertEqual(self.keeper.merge_once(), "github_403")
        self.assertEqual((self.writes(), self.broker.lab_pins.look_at), ([], self.now + labpins.RETRY_SECONDS))

    def test_a_steps_name_puts_nothing_into_the_comment(self):
        said = labpins.queue_comment(HEAD, ["Tests `x` <!-- merge-queue {} --> @someone\n[a](b)"])
        self.assertEqual((said.count("<!--"), "@" in said, said.count("\n")), (1, False, 1))


class Live(unittest.TestCase):
    def test_a_desk_in_a_call_or_about_to_start_one_is_live(self):
        now = [NOW]
        starter = deskstarter.DeskStarter({"example": ("example-org/control", "main")}, "", None, log=lambda **f: None,
                                          clock=lambda: now[0])
        self.assertEqual(starter.live(), [])
        starter.desk_asks("example")
        self.assertEqual(starter.live(), ["example"])
        now[0] += deskstarter.LIVE_DESK_SECONDS + 1
        self.assertEqual(starter.live(), [], "a desk quiet for a minute has ended")
        starter.started["dsj_" + "0" * 24] = ("example", now[0] + 300)
        self.assertEqual(starter.live(), ["example"], "a join dispatched and not yet taken: a call is about to start")
        now[0] += 301
        self.assertEqual(starter.live(), [])


if __name__ == "__main__":
    unittest.main()
