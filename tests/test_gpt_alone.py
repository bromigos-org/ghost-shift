"""Until Thursday, 31 December 2026, 16:00 Pacific, GPT alone may approve some protected files (agentlib/controlpaths.py
`gpt_alone`; docs/security.md, "Two approvals"): which, on how many reviews, and that the engine and the merge line go by
one list. The clock is set in every test, so that they say the same after it is over.

Run: python3 -m unittest tests.test_gpt_alone -v
"""

import datetime as real
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine  # noqa: E402
import public_tree  # noqa: E402
import review  # noqa: E402
import review_chain  # noqa: E402
import work  # noqa: E402
from agentlib import approvals, controlpaths, highrisk, judgment, markers, planner, reviewsowed, spentplans, verdict  # noqa: E402

UTC = real.timezone.utc
IN_TIME, OVER = real.datetime(2026, 12, 29, 12, tzinfo=UTC), real.datetime(2027, 1, 1, tzinfo=UTC)
GPT, OTHER_GPT, GEMINI, CLAUDE = "gpt-6.3-astra", "gpt-6.2-sol", "copilot-gemini-4-neon", "copilot-claude-sonnet-5.5"
ORG, SHA, BASE = "bromigos-org", "a" * 40, "b" * 40
ONE, CORE, STRICT, PLAIN = "scripts/agentlib/sizeplan.py", "scripts/agentlib/planner.py", "sessions/mailstore.py", "docs/colours.md"
SPENT = "no gate model could serve (plans spent (lists 1a2b3c4d5e6f): copilot, gemini; x: the gateway answered HTTP 429)"
# What this business calls risky, as far as these tests need it.
BUSINESS = """
org: bromigos-org
review:
  second_reviewer: gateway
  second_skips_docs_and_new_tests: true
  high_risk_paths: ["*auth*", "*session*", "helm", "*.sql", "Dockerfile*", "functions", "*rules*", "firebase.json", "ansible", "gitops"]
work_gpt: {merge: after_claude}
work_local: {merge: after_claude}
"""
# Files of the changes that waited on 28 December 2026: {is it the control repository: {how many approvals by GPT are enough: files}},
# of the strict ones (0) some of each kind. Other companies' and private names are spelled neutrally.
L, B, D, S = "scripts/agentlib/", "broker/tests/test_", "sessions/", "sessions/tests/"
WAITED = {
    True: {
        1: f"""
            {B}acme_lifecycle_email.py {B}backlog_cycle.py {B}broker_lead_stop.py {B}doctor_command.py {B}followers.py {B}graceful_stop.py {B}kind_labels.py {B}pass_start_line.py
            {B}planner_watch_other_company.py {B}planusage_gaps.py {B}precall_probe.py {L}sizeplan.py {D}improving.py {D}keeping.py {D}migrations/131_document_backup.sql
            {D}migrations/134_request_fold.sql {D}requestfold.py {S}fixtures/ghost_page_get_refusals.json {S}test_ghost_page_recall.py {S}test_job_post_attachments.py {S}test_keeping.py
            {S}test_page_meeting_refresh.py {D}waitwords.py
        """.split(),
        2: f"""
            scripts/act.py {L}builderprs.py {L}forgeroute.py {L}ghosttickets.py {L}homes.py {L}planner.py {L}unstickplan.py scripts/work.py tests/run_suite.py
        """.split(),
        0: f"""
            .forgejo/workflows/review.yml .github/workflows/ci.yml AGENTS.md broker/broker.py broker/followers.py {B}a_new_one.py {B}outward_yes.py business.yml company-rules.yml data/take-up.json
            docs/company-rules.md docs/migrations.md goals.md lead/prompts/triage.md mergequeue/forge_main.py money-limits.yml prompts/house-rules.md
            prompts/skill-replay/refuse-like-the-real-thing/candidate.md prompts/work-new.md schedules/docs-keeper.md {L}approvals.py {L}brokerclient.py {L}controlpaths.py {L}effectivescope.py
            {L}grants.py {L}highrisk.py {L}moneylimits.py {L}reviewsowed.py {L}task.py {L}writerpick.py scripts/review.py {D}faction.py {D}ghostowner.py {D}mailstore.py
            {D}migrations/128_pairing_code.sql {D}ownerdraft.py {D}sessions.py {S}fixtures/vault-answers.recorded.json {S}test_a_new_one.py {D}verdicts.py {D}yeses.py tests/test_control_paths.py
            tests/test_gpt_alone.py
        """.split(),
    },
    False: {
        1: f"""
            content/blog/ghost-runs-your-whole-session-in-a-sandbox.md content/guides/switch-your-bromigos-desktop-to-an-x11-session.md engine/crates/brodec-desktop/tests/fixtures/ghost-session.json
            engine/crates/brodec-desktop/tests/ghost_session_list.rs helm/vector/templates/prometheusrule.yaml lib/src/screens/shift_session_screen.dart migrations/20261226120000-ghost-service.sh
            public/brodec/session-360.webp public/brodec/session-720.webp store/play/screenshots/phone/07_session.jpg store/play/screenshots/tablet7/07_session.jpg
        """.split(),
        0: f"""
            .github/workflows/ci.yml ansible/inventory/hosts.yml core/src/auth.rs firestore.rules functions/src/redeemGiftCode.ts helm/agent-broker/values.yaml helm/headscale/files/policy.hujson
            helm/litellm-wrapper/files/managed-keys.yaml helm/vector/AGENTS.md images/s3-client/Dockerfile scripts/act.py
        """.split(),
    },
}
GAVE = [{"engine": "gate", "model": GPT}]
# A protected file on one review beside each file of the control repository, a file nobody protects elsewhere.
BESIDE = {True: ["scripts/agentlib/sizeplan.py"], False: []}


def cfg(**more):
    risky = ("auth", "session", ".sql", "functions/", "rules", "firebase.json", "ansible/", "gitops/", "helm/")
    return SimpleNamespace(**{**dict(org=ORG, control_repo="agents", review_gate_model=GPT, review_gate_fallback_models=(OTHER_GPT,), review_second_models=(GEMINI, CLAUDE), review_second_not_writer=True,
                                     review_model_families={}, review_second="gateway", review_second_skips_plain=True, high_risk=lambda path: any(word in path.lower() for word in risky)), **more})


def clock(at=IN_TIME):
    """The rule's own clock and the review's stand at `at`."""
    class Now(real.datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz)
    here = [mock.patch.object(module, "datetime", Now) for module in (controlpaths, review)]
    return _Many(here)


class _Many:
    def __init__(self, patches):
        self.patches = patches

    def __enter__(self):
        for one in self.patches:
            one.start()

    def __exit__(self, *_):
        for one in reversed(self.patches):
            one.stop()


def setUpModule():
    one = mock.patch.object(controlpaths, "gpt_alone_org", lambda: ORG)       # a copy of the engine has no gptaloneorg.py
    one.start()
    unittest.addModuleCleanup(one.stop)


class OneList(unittest.TestCase):
    def count(self, *paths, control=True, wrote=("claude",), at=IN_TIME, org=ORG):
        return controlpaths.gpt_alone(org, control, paths, wrote, at)

    def test_every_file_that_waited_has_its_place(self):
        for control, classes in WAITED.items():
            for enough, paths in classes.items():
                for path in paths:
                    self.assertEqual(self.count(path, *BESIDE[control], control=control), enough, path)
                    if control and not controlpaths.merge_guarded(path):
                        self.assertEqual(self.count(path), 0, f"{path}: with no protected file beside it nobody reads its approvals back whole")

    def test_the_engine_and_the_line_say_the_same_of_every_one(self):
        """The reviewers' job asks with its configuration, the lane with business.yml's text; and the lane lands exactly on what the job asked for."""
        with clock():
            for control, classes in WAITED.items():
                for enough, paths in classes.items():
                    for path in paths:
                        mine = cfg()
                        if not highrisk.risky(mine, [path], []) and not (control and controlpaths.merge_guarded(path)):
                            continue
                        files = [path, *BESIDE[control]]
                        changes, risky = [["M", name] for name in files], highrisk.risky(mine, files, [])
                        engine = review.gpt_alone(mine, "agents" if control else "app", [*files, PLAIN], risky, "claude")
                        self.assertEqual(engine, enough, path)
                        lane = enough if control else 0         # another repository's change has no proof there: it waits for a second company
                        self.assertEqual(reviewsowed.alone(BUSINESS, "claude", changes, control), lane, path)
                        one, two = GAVE, [{"engine": "gate", "model": GPT}, {"engine": "second", "model": GPT}]
                        for given, line, reviews in ((one, entry(alone=1), 1), (two, fresh(GPT, alone=2), 2)):
                            why = reviewsowed.refusal({"settings": BUSINESS, "writer": "claude", "approvals": given, "changes": changes, "control": control})
                            if control:    # the lane asks both rules, and a person's file needs a person whatever they say
                                count = approvals.alone([*files, PLAIN], approvals.Settings(org=ORG), ["claude"])
                                if controlpaths.merge_guarded(path):    # it sees protected files alone; for the others `reviewsowed` says no
                                    self.assertEqual(count, enough, path)
                                why = why or approvals.pair([line], approvals.Settings(approvals.TWO, org=ORG), ["claude"], count)[1] or next(filter(None, map(controlpaths.person_only, files)), "")
                            self.assertEqual(why == "", bool(lane) and reviews >= lane, (path, reviews, why))

    def test_what_the_owner_was_told_stays_strict(self):
        """Approvals, money, passwords and private mail: also the files that hold a part of one of them, handle a token, tell a model what to
        do, or know what only an owner may see or change (found by the review of this rule)."""
        for path in ("broker/acts.py", "sessions/migrations/133_builder_refusal.sql",
                     "scripts/schedule.py", "scripts/session_tick.py", *(f"sessions/{name}.py" for name in ("builders", "companyfiles", "documents", "pages", "channelwork", "emoji", "overview", "progress", "schedboard")),
                     *(f"broker/tests/test_{name}.py" for name in ("act_rules_today", "assignment", "start_admin")),
                     *(f"{L}{name}.py" for name in ("policy", "triage", "config", "preflight", "sessions"))):
            self.assertEqual((self.count(path), self.count(ONE, path)), (0, 0), path)
        for path in (*(f"helm/{name}/values.yaml" for name in ("brodec-vector", "business", "vector", "transcript-store", "capacity-controller")),
                     "functions/src/index.ts", "functions/src/fishAudio.ts", "x/share/fleet-runtime/charts/control-plane/values.yaml"):
            self.assertEqual(self.count(path, control=False), 0, path)

    def test_the_strictest_file_decides(self):
        self.assertEqual([self.count(*paths) for paths in ((ONE,), (ONE, CORE), (CORE, ONE), (ONE, STRICT), (CORE, STRICT), (ONE, CORE, "scripts/review.py"))], [1, 2, 2, 0, 0, 0])
        with clock():
            self.assertEqual([review.gpt_alone(cfg(), "agents", [ONE, *more], [ONE], "claude") for more in ((), (PLAIN,), (CORE,), ("tests/test_approvals.py",), ("prompts/work-round.md",))],
                             [1, 1, 2, 0, 0], "also a file the reviewers' own rule owes no second review for")
            self.assertEqual(approvals.alone([ONE, "prompts/work-round.md"], approvals.Settings(org=ORG), ["claude"]), 0)
            self.assertEqual(reviewsowed.alone(BUSINESS, "claude", [["M", ONE], ["M", "schedules/docs-keeper.md"]], True), 0)
            self.assertEqual(controlpaths.gpt_alone_files(["prompts/work-round.md", PLAIN], True), [], "with no protected file beside it the rule is not asked here")
            why = reviewsowed.refusal({"settings": BUSINESS, "writer": "claude", "changes": [["M", CORE], ["M", STRICT]], "control": True,
                                       "approvals": [{"engine": "gate", "model": GPT}, {"engine": "second", "model": GPT}]})
        self.assertIn("needs a second review", why)

    def test_a_file_on_no_list_and_a_name_that_only_looks_like_one(self):
        for path in ("scripts/agentlib/brandnew.py", "sessions/new.py", "Scripts/Act.py", "./scripts/act.py", "scripts/act.py ", "", None, "x/scripts/agentlib/sizeplan.py", "scripts/agentlib/sizeplan.py/x"):
            self.assertEqual(self.count(path), 0, path)
        self.assertEqual((self.count(), controlpaths.gpt_alone(ORG, True, None, ["claude"], IN_TIME), controlpaths.gpt_alone(ORG, True, ONE, ["claude"], IN_TIME)), (0, 0, 0))

    def test_it_ends_by_itself_on_thursday_at_four(self):
        pacific = real.timezone(real.timedelta(hours=-8))
        self.assertEqual(controlpaths.GPT_ALONE_UNTIL, real.datetime(2026, 12, 31, 16, tzinfo=pacific))
        self.assertEqual(self.count(ONE, at=OVER - real.timedelta(seconds=1)), 1)
        self.assertEqual((self.count(ONE, at=OVER), self.count(CORE, at=OVER)), (0, 0))
        with clock(OVER):
            why = reviewsowed.refusal({"settings": BUSINESS, "writer": "claude", "changes": [["M", ONE]], "control": True, "approvals": GAVE})
        self.assertIn("needs a second review", why, "one given in time and not landed yet needs a second company after all")

    def test_without_this_businesss_own_file_it_holds_for_nobody_and_no_copy_gets_it(self):
        for missing in (None, ""):
            with mock.patch.object(controlpaths, "gpt_alone_org", lambda: missing):
                self.assertEqual([self.count(ONE, org=org) for org in (ORG, "", None)], [0] * 3)
        path = "scripts/agentlib/gptaloneorg.py"
        self.assertTrue(controlpaths.person_only(path))
        self.assertFalse(public_tree.engine_selected(path))
        self.assertNotIn(path, engine.engine_files(ROOT, engine.source_own(ROOT)))

    def test_who_wrote_it_and_another_business(self):
        for wrote in (("gpt",), ("claude", "gpt"), ("gpt", "lab"), ("unknown",), ("claude", "unknown"), (), None):
            self.assertEqual(self.count(ONE, wrote=wrote), 0, wrote)
        for wrote in (("lab",), ("claude", "lab")):
            self.assertEqual((self.count(ONE, wrote=wrote), self.count(CORE, wrote=wrote)), (1, 2), "GPT is another company than either")
        self.assertEqual((self.count(ONE, org="acme"), self.count(ONE, org="")), (0, 0))
        with clock():
            for lines, want in ((set(), 0), ({"claude"}, 1), ({"claude", "gpt"}, 0)):
                with mock.patch.object(review, "wrote_lines", lambda *_a, lines=lines: set(lines)):
                    wrote = review.wrote_for(cfg(), "agents", 7, "", "claude")
                    self.assertEqual([review.gpt_alone(cfg(), "agents", [ONE], [], "claude", wrote, *ticket) for ticket in ((7,), (0, "plane:ticket 1"))], [want] * 2, "who wrote the ticket was not read, so nobody knows")
            self.assertEqual(review.gpt_alone(cfg(), "agents", [ONE], [], "claude", []), 1, "a builder's has no ticket: its account says who wrote it")
        with clock():
            whys = [reviewsowed.refusal({"settings": BUSINESS, "writer": writer, "changes": [["M", path]], "control": True, "approvals": GAVE})
                    for writer, path in (("gpt", ONE), ("lab", ONE), ("lab", CORE), ("lab", PLAIN))]
            self.assertEqual([bool(why) for why in whys], [True, False, True, True], "the rule is about protected files: the lab's other changes take their second review as ever")
            given = [{"engine": "gate", "model": GPT}, {"engine": "second", "model": CLAUDE}]
            self.assertIn("needs a second review", reviewsowed.refusal({"settings": BUSINESS, "writer": "claude", "changes": [["M", CORE]], "control": True, "approvals": given}),
                          "the writer's own yes is not the second")


def entry(engine="gate", model=GPT, said="approve", risk="low", gate="", own=False, by="", comment=5, alone=0):
    return approvals.Line("agents", 7, SHA, said, risk, 11, IN_TIME, comment, engine, model, by, "", "claude", gate, "fresh" if engine == "second" else "", own, alone=alone)


def fresh(model, **more):
    return entry("second", model, gate=GPT, own=True, **more)


def row(result):
    return verdict.render_ledger_comment(result, "agents", 7, SHA, "gate", run=11, model=GPT, writer="claude")


class ThePair(unittest.TestCase):
    """approvals.py `pair`: what the lane, Act and the planner count for a protected file."""

    def why(self, *entries, gpt=0, wrote=("claude",)):
        return approvals.pair(entries, approvals.Settings(approvals.TWO, org=ORG), wrote, gpt)

    def test_one_and_two(self):
        both = fresh(OTHER_GPT, alone=2)
        self.assertEqual(self.why(entry(alone=1), gpt=1)[0], approvals.Pair((GPT,), ("gpt",), (5,)))
        self.assertEqual(self.why(both, gpt=2)[0], approvals.Pair((GPT, OTHER_GPT), ("gpt", "gpt"), (5,)))
        self.assertEqual(self.why(both, gpt=1)[0].families, ("gpt",))
        for entries in ((entry(alone=1),), (entry(alone=1), entry(comment=6, alone=1)), (entry("second", GPT, gate=GPT, own=False, alone=2),),
                        (entry("second", GPT, gate=GEMINI, own=True, by="round_rule", alone=2),), (fresh(OTHER_GPT, alone=1),)):
            self.assertIn("only one model family", self.why(*entries, gpt=2)[1] or "only one model family")
            self.assertIsNone(self.why(*entries, gpt=2)[0], "the core takes a second reading asked afresh, beside the gate's own")

    def test_an_approval_that_was_not_given_under_the_rule_is_not_enough(self):
        """One from before it, or from a review whose second company only failed: nothing says that no second company could be asked."""
        both = fresh(OTHER_GPT)
        for entries, gpt in (((entry(),), 1), ((both,), 1), ((both,), 2), ((entry(alone=1), entry(comment=6)), 1), ((entry(alone=2), fresh(OTHER_GPT, comment=6)), 2)):
            self.assertIn("only one model family (gpt)", self.why(*entries, gpt=gpt)[1], (entries, gpt))

    def test_only_the_lines_own_row_says_it(self):
        """The words as review.py writes them, read back by both readers of the ledger; and not from a reviewer's reasons."""
        def read(body):
            line = {"id": 5, "body": body, "created_at": "2026-12-29T12:00:00Z", "user": {"login": "bot"}}
            return approvals.read_line(line).alone, markers.ledger_entries([line], "bot")[0].alone
        given = {**verdict.evaluate("", "error", ""), **GATE}
        for n in (1, 2):
            self.assertEqual(read(row({**given, "gpt_alone": n})), (n, n))
        words = controlpaths.gpt_alone_words(1)
        for reasons in ([], [words], ["fine\n" + words], ["fine\r" + words], ["fine\u2028" + words]):
            self.assertEqual(read(row({**given, "reasons": reasons})), (0, 0), reasons)
        for line in ("", None, words, "x\n" + words + " ", "x\n- " + words, "x\n" + words.replace(" 1 ", " 3 ")):
            self.assertEqual(controlpaths.gpt_alone_said(line), 0, line)

    def test_without_the_rule_it_is_as_ever(self):
        self.assertIn("only one model family", self.why(entry(alone=1))[1])
        self.assertIn("only one model family", self.why(fresh(OTHER_GPT, alone=2))[1])
        self.assertEqual(self.why(entry("second", GEMINI, gate=GPT, own=True))[0].families, ("gemini", "gpt"))

    def test_a_no_a_higher_risk_a_rule_of_ours_and_gpts_own_work(self):
        self.assertEqual(self.why(entry(alone=1), entry(said="request_changes"), gpt=1)[1], approvals.REFUSED)
        self.assertEqual(self.why(entry(risk="medium", alone=1), gpt=1)[1], approvals.REFUSED)
        self.assertIsNone(self.why(entry(by="round_rule", alone=1), gpt=1)[0])
        self.assertIsNone(self.why(entry(model=GEMINI, alone=1), gpt=1)[0], "the rule is about GPT")
        for wrote in (("gpt",), ("claude", "gpt")):
            self.assertIsNone(self.why(entry(alone=1), gpt=1, wrote=wrote)[0], wrote)


GATE = {"verdict": "approve", "risk": "low", "error": "", "reasons": []}


class TheReview(unittest.TestCase):
    """Who is asked, by review.py and both of its callers."""

    def ask(self, enough, *answers, gate=None, model=GPT, at=IN_TIME, **more):
        """`answers`: what `ask_gate` gives, in turn. Only the models each seat may have are served; a call with others fails."""
        asked, left = [], list(answers)

        def ask_gate(_cfg, text, _key, models=None, **_more):
            asked.append((text, tuple(models)))
            status, note, answer = left.pop(0)
            review.LAST_MODEL = models[0] if status == "ok" else ""
            return status, note, answer
        with clock(at), mock.patch.object(review, "ask_gate", ask_gate):
            answer, engine = review.gateway_second_or_alone(cfg(**more), "the question", "k", model, {**GATE, **(gate or {})}, enough, gated=True)
        self.assertEqual(left, [])
        return answer, engine, asked

    def test_a_second_company_that_answers_decides(self):
        answer, engine, asked = self.ask(1, ("ok", "", "no"))
        self.assertEqual((answer, engine["model"], "gpt_alone" in engine, len(asked)), ("no", GEMINI, False, 1))

    def test_one_review_is_the_gates_own(self):
        answer, engine, asked = self.ask(1, ("error", SPENT, ""))
        self.assertEqual((answer, engine["gpt_alone"], engine["away"], len(asked)), ("", 1, SPENT, 1))

    def test_two_are_two_requests_that_know_nothing_of_each_other(self):
        answer, engine, asked = self.ask(2, ("error", SPENT, ""), ("ok", "", "yes"))
        self.assertEqual((answer, engine["gpt_alone"], engine["status"], engine["model"], engine["engine"]), ("yes", 2, "ok", GPT, "second"))
        self.assertEqual(asked[1], (review.final_prompt("the question"), (GPT, OTHER_GPT)))
        self.assertEqual(asked[0][1], (GEMINI, CLAUDE))

    def test_where_it_does_not_hold_the_line_says_so_once(self):
        for case in (dict(enough=0), dict(enough=1, gate={"by": "round_rule"}), dict(enough=1, model=GEMINI, review_second_models=(GPT, CLAUDE)), dict(enough=None)):
            answer, engine, asked = self.ask(case.pop("enough"), ("error", SPENT, ""), **case)
            self.assertEqual((answer, engine["note"], "gpt_alone" in engine, len(asked)), ("", f"{review.NOT_ALONE}; {SPENT}", False, 1))
            text = verdict.render_ledger_comment(verdict.evaluate("", "error", engine["note"]), "agents", 7, SHA, "second", run=11)
            self.assertIn(review.NOT_ALONE, text)
            self.assertIn(f"error={spentplans.CODE}", text)

    def test_a_second_company_that_only_failed_and_the_day_after(self):
        for enough, note, at, org in ((1, "the gateway answered HTTP 500 twice", IN_TIME, ORG), (1, SPENT, OVER, ORG), (2, SPENT, OVER, ORG), (1, SPENT, IN_TIME, "acme")):
            _answer, engine, asked = self.ask(enough, ("error", note, ""), at=at, org=org)
            self.assertEqual((engine["note"], "gpt_alone" in engine, len(asked)), (note, False, 1))

    def test_the_line_names_the_rule_and_how_many_there_were(self):
        for n, words in ((1, "on 1 GPT review;"), (2, "on 2 GPT reviews;")):
            text = row({**verdict.evaluate("", "error", ""), **GATE, "gpt_alone": n})
            self.assertIn("GPT alone: approved under the rule of 2026-12-28, which ends 2026-12-31 16:00 Pacific, " + words, text)
            self.assertNotIn("\n- GPT alone", text, "no reason of the reviewer's")
        self.assertNotIn("GPT alone", verdict.render_ledger_comment({**verdict.evaluate("", "error", ""), **GATE}, "agents", 7, SHA, "gate", run=11, model=GPT))

    def test_what_another_job_says_of_it_is_checked(self):
        engine = {"gpt_alone": 1, "away": SPENT}
        with clock():
            self.assertEqual([review.alone_said(cfg(), engine, GATE, GPT, writer) for writer in ("", "claude", "lab")], [1, 1, 1])
            for wrong in (dict(engine={**engine, "gpt_alone": True}), dict(engine={**engine, "gpt_alone": 3}), dict(engine={**engine, "away": "it was slow"}), dict(engine={}), dict(gate={**GATE, "risk": "medium"}),
                          dict(gate={**GATE, "by": "read_only"}), dict(gate_model=GEMINI), dict(author_family="gpt")):
                self.assertEqual(review.alone_said(**{**dict(cfg=cfg(), engine=engine, gate=GATE, gate_model=GPT, author_family="claude"), **wrong}), 0, wrong)
        with clock(OVER):
            self.assertEqual(review.alone_said(cfg(), engine, GATE, GPT, "claude"), 0)


class TheForgesChain(unittest.TestCase):
    """review_chain.py `settle`: home decides by its own facts and clock, and the room's word only says that the plans were spent."""

    def settle(self, engine, answer="", gate="approve", at=IN_TIME, enough=1, writer="claude"):
        said = lambda word: json.dumps({"verdict": word, "risk": "low", "reasons": ["fine"] if word == "approve" else ["[new] a.py:3 blocker: [category: correctness] it deletes every row. Evidence: a.py:3"],  # noqa: E731
                                        "reviewed_paths": ["a.py"], "omitted_paths": [], "complete": True, "limitations": []})
        files = {"gate-answer.json": json.dumps({"status": "ok", "note": "", "model": GPT, "answer": said(gate)}).encode(), "engine.json": json.dumps(engine).encode(),
                 "answer.txt": (said(answer) if answer else "").encode()}
        meta = {"skip": "", "oversize": False, "issue": 7, "base": BASE, "changed": ["a.py"], "second": True, "gated": True, "gpt_alone": enough}
        settings = cfg(review_second_models=(GEMINI,), gateway_second=lambda _writer: True, work_gpt_merge="after_claude", limit=lambda _name: 400000)
        with clock(at), mock.patch.object(review, "gate_models", lambda *_a, **_k: (GPT, OTHER_GPT)):
            found = review_chain.settle(settings, {"author_family": writer, "account": 0}, meta, files)
        return found["result"]["verdict"], found["engine"]["engine"], found["engine"].get("gpt_alone")

    ONE = {"engine": "gate", "status": "ok", "model": GPT, "away": SPENT, "gpt_alone": 1}
    TWO = {"engine": "second", "status": "ok", "model": GPT, "review_context": "fresh", "away": SPENT, "gpt_alone": 2}

    def test_one_and_two(self):
        self.assertEqual(self.settle(self.ONE), ("approve", "gate", 1))
        self.assertEqual(self.settle(self.TWO, "approve", enough=2), ("approve", "second", 2))

    def test_the_core_with_only_one_yes(self):
        self.assertEqual(self.settle(self.ONE, "approve", enough=2)[0], "unavailable")
        self.assertEqual(self.settle(self.TWO, "request_changes", enough=2)[0], "request_changes")
        self.assertEqual(self.settle({**self.TWO, "status": "error", "note": SPENT}, enough=2)[0], "unavailable")
        self.assertEqual(self.settle(self.TWO, "", enough=2)[0], "unavailable")

    def test_home_does_not_take_the_rooms_word_for_the_rule(self):
        for engine, more in ((self.ONE, dict(enough=0)), (self.TWO, dict(enough=0)), (self.TWO, dict(enough=1)), (self.ONE, dict(at=OVER)), (self.TWO, dict(enough=2, at=OVER)),
                             ({**self.ONE, "away": ""}, {}), ({**self.ONE, "gpt_alone": True}, {}), ({**self.TWO, "model": "gpt-9-unheard-of"}, dict(enough=2))):
            self.assertEqual(self.settle(engine, "approve", **more)[0], "unavailable", (engine, more))
        self.assertEqual(self.settle(self.ONE, gate="request_changes")[0], "request_changes")


class ThePlanner(unittest.TestCase):
    def plan(self, reasons=(SPENT,), engine="second", at=IN_TIME, writer="claude", org=ORG, plans="copilot, gemini", actions=()):
        line = markers.ReviewEntry("agents", 7, SHA, "unavailable", "unknown", spentplans.CODE, [r.replace("copilot, gemini", plans) for r in reasons], at - real.timedelta(minutes=40), run=11, engine=engine)
        line.writer = writer
        me = planner._Planner.__new__(planner._Planner)
        me.__dict__.update(cfg=cfg(org=org, limit=lambda _name: 30, review_lists="1a2b3c4d5e6f"), now=at, actions=list(actions), _gpt_alone={(a["repo"], a["pr"]) for a in actions})
        with mock.patch.multiple(planner._Planner, chatgpt_reset=lambda _self: None, plan_answered=lambda *_a: False):
            held = me.plans_hold("agents", 7, [line])
        return held.until is None, bool(me.pile_turn("agents", 7)) if held.until is None else None

    def test_a_change_that_waited_is_asked_about_once_and_not_twice(self):
        with mock.patch.object(planner._Planner, "review_pile", lambda _self: {("agents", 7): IN_TIME}):
            self.assertEqual(self.plan(), (True, False), "and it does not wait its turn for the second company")
        self.assertFalse(self.plan(reasons=(f"{review.NOT_ALONE}; {SPENT}",))[0])

    def test_everything_else_waits_as_before(self):
        for case in (dict(engine="gate"), dict(writer="gpt"), dict(org="acme"), dict(plans="chatgpt, copilot")):
            self.assertFalse(self.plan(**case)[0], case)
        me = planner._Planner.__new__(planner._Planner)
        me.__dict__.update(cfg=cfg(), now=OVER, actions=[])
        self.assertFalse(me.asks_gpt_alone("agents", 7, spentplans.Hold(OVER, ("copilot",), second=True), SimpleNamespace(writer="claude", reasons=[SPENT])))

    def test_a_change_of_the_labs_model_merges_on_one_approval_where_one_is_enough(self):
        """Every change of the lab's model waits for a `second` line (`work_local.merge`); where the rule holds, GPT's own approval is that review."""
        def passed(paths, at=IN_TIME, unread="", wrote=("lab",), **over):
            line = markers.ReviewEntry("agents", 7, SHA, "approve", "low", base=BASE, engine=over.get("engine", "gate"), model=over.get("model", GPT), by=over.get("by", ""))
            line.alone = over.get("alone", 1)
            me = planner._Planner.__new__(planner._Planner)
            me.__dict__.update(cfg=cfg(), control="agents", now=at)
            with mock.patch.object(planner._Planner, "control_files", lambda *_a: (paths, unread)):
                return me.gpt_alone_passed("agents", BASE, SHA, [line], over.get("base", BASE), set(wrote))
        self.assertTrue(passed([ONE, PLAIN]))
        self.assertTrue(passed([ONE], wrote=("claude", "lab")))
        for case in (dict(paths=[CORE]), dict(paths=[ONE, STRICT]), dict(paths=[PLAIN]), dict(paths=None, unread="cut short"), dict(at=OVER), dict(wrote=("gpt", "lab")), dict(wrote=()),
                     dict(model=GEMINI), dict(by="round_rule"), dict(alone=0), dict(base=SHA), dict(engine="second")):
            self.assertFalse(passed(**{"paths": [ONE], **case}), case)

    def test_a_round_starts_six_of_them_at_most(self):
        begun = [{"type": "review", "repo": "agents", "pr": n} for n in range(20, 27)]
        with mock.patch.object(planner._Planner, "review_pile", lambda _self: {}):
            self.assertTrue(self.plan(actions=begun[:5])[0])
        self.assertFalse(self.plan(actions=begun[:6])[0])

    def test_when_main_moves_the_approval_is_held_to_the_same_rule(self):
        files, by = [("modified", ONE)], ("gpt",)
        self.assertEqual(judgment.second_review(cfg(), files, by, "claude", "", True), "")
        self.assertIn("protected file", judgment.second_review(cfg(), files, by, "claude", "only one", True))
        self.assertIn("needs a second reviewer", judgment.second_review(cfg(), [("modified", "sessions/pages.py")], by, "claude", ""))


class TheRunOfAGhost(unittest.TestCase):
    def test_the_verify_job_hands_the_count_on(self):
        with tempfile.TemporaryDirectory() as area:
            path = os.path.join(area, "paths.json")
            for said, want in (({"gpt_alone": 1}, 1), ({"gpt_alone": 2}, 2), ({"gpt_alone": 3}, 0), ({"gpt_alone": True}, 0), ({}, 0), ([], 0)):
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(said, handle)
                self.assertEqual(work.shown_alone(area), want, said)
            os.remove(path)
            self.assertEqual(work.shown_alone(area), 0)


if __name__ == "__main__":
    unittest.main()
