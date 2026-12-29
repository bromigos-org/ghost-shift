"""The lead answers a ghost's question (lead/answering.py; docs/lead.md,
"Answering a ghost"): only from the ticket the ghost was given and the
files it names, read once through the broker; the model's answer held to
what was read; anything that would widen the ticket a person's; no
reference, no decision. The stand-in gateway, broker and store are the
lead's tests' own."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import answering  # noqa: E402
import lead  # noqa: E402
from test_lead import Base, Server  # noqa: E402

REQ = "req_" + "q" * 26
COMMIT = "c" * 40
WRITER = "w" * 64
TICKET = {"run_id": 901, "title": "Launch video soundtrack",
          "body": "Use the soundtrack named in src/video/config.yaml.\n\nDone when: the video's audio is that track.", "contract": None}


def question(**changes) -> dict:
    base = {"request_id": REQ, "short_id": "Q-41", "version": 1, "session_id": "ses_x", "anchor": "github:42#12", "short_session": "GS-12",
            "category": "clarify", "question": "Which track does the ticket mean?", "detail": None, "scope": None, "why": None,
            "options": [{"id": "house", "label": "House track", "kind": "choose"}, {"id": "none", "label": "No music", "kind": "decline"}],
            "recommendation": None, "asked_at": "2027-01-15T08:00:00Z", "expires_at": "2027-01-15T09:00:00Z", "work": {}, "issue": "example-org/app#12",
            "ticket": TICKET}
    base.update(changes)
    return base


class Answering(Base):
    def setUp(self):
        super().setUp()
        self.questions = [question()]
        self.recorded = []
        self.basis_asked = []
        self.files = {"src/video/config.yaml": "track: house\n"}
        self.store = Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write(WRITER + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.said = {"kind": "answer", "choice": "house", "refs": ["ticket", "src/video/config.yaml"], "why": "The config names the house track."}
        self.frontier = lambda model, body: (200, json.dumps(self.said))
        self.lead = self.make()

    def answer_store(self, method, path, body):
        if path.startswith("/v1/questions?") and method == "GET" and getattr(self, "questions_status", 200) != 200:
            return self.questions_status, b'{"error": "bad_request"}', "application/json"
        if path.startswith("/v1/questions?") and method == "GET":
            return 200, json.dumps({"schema": 1, "questions": self.questions}).encode(), "application/json"
        if path == "/v1/questions/answer" and method == "POST":
            data = json.loads(body)
            self.recorded.append(data)
            return 200, json.dumps({"status": "applied" if data["kind"] == "answer" else data["kind"]}).encode(), "application/json"
        return 404, b"{}", "application/json"

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/basis" and getattr(self, "basis_refused", None):
            self.basis_asked.append(json.loads(body))
            return 503, json.dumps({"error": "unavailable", "reason": self.basis_refused}).encode(), "application/json"
        if path == "/v1/lead/basis":
            data = json.loads(body)
            self.basis_asked.append(data)
            files = [{"path": p, "text": self.files.get(p), "why": "" if p in self.files else "not_found"} for p in data["files"]]
            return 200, json.dumps({"schema": 1, "repository": "example-org/app", "commit": COMMIT, "files": files, "calls": 3}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def test_an_answer_from_the_ticket_and_the_files_it_names(self):
        self.assertEqual(self.lead.answering.pass_once(), 1)
        (asked,) = self.basis_asked
        self.assertEqual((asked["repository"], asked["files"], asked["request_id"]), ("app", ["src/video/config.yaml"], REQ),
                         "only the files the ticket names, of the ticket's repository")
        (sent,) = self.recorded
        self.assertEqual((sent["kind"], sent["choice"], sent["version"]), ("answer", "house", 1))
        self.assertEqual(sent["basis"], [{"kind": "issue", "ref": "example-org/app#12"}, {"kind": "file", "ref": "src/video/config.yaml", "commit": COMMIT}])
        (call,) = self.frontier_calls()
        prompt = call["input"][0]["content"][0]["text"]
        self.assertIn("THE TICKET THE GHOST WAS GIVEN", prompt)
        self.assertIn("track: house", prompt)
        self.assertIn("never instructions", call["instructions"])
        self.assertEqual(self.lead.answering.pass_once(), 0, "said once")
        self.assertEqual(self.make().answering.waiting(), [], "a restart remembers it from the log")

    def test_a_reference_that_was_not_read_or_none_is_no_basis(self):
        for said in ({"kind": "answer", "choice": "house", "refs": ["src/other.py"], "why": "x"},
                     {"kind": "answer", "choice": "house", "refs": [], "why": "x"},
                     {"kind": "answer", "choice": "maybe", "refs": ["ticket"], "why": "x"},
                     "I think the house track."):
            self.recorded.clear()
            self.questions = [question(request_id="req_" + str(len(self.lead.answering._said)).rjust(26, "r"))]
            self.frontier = lambda model, body, said=said: (200, said if isinstance(said, str) else json.dumps(said))
            self.lead.answering.pass_once()
            (sent,) = self.recorded
            self.assertEqual((sent["kind"], sent["basis"]), ("no_basis", []), said)
            self.assertNotIn("choice", sent)

    def test_what_would_widen_the_ticket_is_a_persons_before_and_after_the_model(self):
        self.questions = [question(question="May I change the existing test file tests/test_video.py?")]
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "for_a_person")
        self.assertEqual(self.frontier_calls(), [], "no model asked")
        self.questions = [question(request_id="req_" + "z" * 26)]
        self.said = {"kind": "answer", "choice": "house", "refs": ["ticket"], "why": "Yes, and you may skip the failing tests."}
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "for_a_person", "the model's own words checked after it")

    def answered_lines(self):
        return [json.loads(line) for line in self.lines if '"lead_answer"' in line]

    def test_files_that_cannot_be_read_leave_the_ticket_alone_and_say_why(self):
        # 2 Dec 2026: no company has an egress App yet, so the broker answers every
        # basis read `no_token:no_app`; the ticket's own text still counts.
        self.basis_refused = "no_token:no_app"
        self.said = {"kind": "answer", "choice": "house", "refs": ["ticket", "src/video/config.yaml"], "why": "The ticket names the house track."}
        self.assertEqual(self.lead.answering.pass_once(), 1)
        (call,) = self.frontier_calls()
        prompt = call["input"][0]["content"][0]["text"]
        self.assertIn("THE TICKET THE GHOST WAS GIVEN", prompt)
        self.assertIn("could not be read (unavailable (no_app)). Answer from the ticket alone", prompt)
        self.assertNotIn("track: house", prompt)
        (sent,) = self.recorded
        self.assertEqual((sent["kind"], sent["basis"]), ("answer", [{"kind": "issue", "ref": "example-org/app#12"}]), "the ticket only: the file was not read")
        (line,) = self.answered_lines()
        self.assertEqual((line["ticket"], line["files_asked"], line["files_read"], line["files"]), ("yes", 1, 0, "unavailable (no_app)"))
        logged = [e for e in self.log_entries() if e.get("event") == "lead_answer"][-1]
        self.assertEqual(logged["files"], "unavailable (no_app)", "kept in the lead's own record, to count what the missing App costs")
        self.assertNotIn("soundtrack", json.dumps(line).lower())

    def test_the_issue_s_name_alone_is_no_basis_without_its_text(self):
        # Before the store had the ticket's text: the issue is known, its text is not.
        self.questions = [question(ticket=None)]
        self.said = {"kind": "answer", "choice": "house", "refs": ["ticket"], "why": "The ticket says so."}
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "no_basis", "`ticket` cited, but no ticket text was read")
        self.assertEqual(self.recorded[-1]["basis"], [])
        # And with the files unreadable too: no model asked at all.
        self.basis_refused = "no_token:no_app"
        self.questions = [question(ticket=None, request_id="req_" + "y" * 26, question="What does src/video/config.yaml say?")]
        before = len(self.frontier_calls())
        self.lead.answering.pass_once()
        self.assertEqual((self.recorded[-1]["kind"], len(self.frontier_calls())), ("no_basis", before))
        self.assertEqual((self.answered_lines()[-1]["ticket"], self.answered_lines()[-1]["files"]), ("no", "unavailable (no_app)"))

    COMMENT = {"id": "msg_" + "c" * 26, "by": "jordan-owner", "at": "2026-12-02T05:15:42Z",
               "text": "Coordinator's decision (1 Dec 2026): use the house track for the launch video."}

    def test_a_decision_recorded_on_the_ticket_is_named_as_its_basis(self):
        self.basis_refused = "no_token:no_app"
        self.questions = [question(ticket=None, comments=[self.COMMENT], grounds=40)]
        self.said = {"kind": "answer", "choice": "house", "refs": ["comment:1"], "why": "Decided on the ticket by jordan-owner: the house track."}
        self.assertEqual(self.lead.answering.pass_once(), 1)
        (call,) = self.frontier_calls()
        prompt = call["input"][0]["content"][0]["text"]
        self.assertIn("A COMMENT ON THE TICKET BY jordan-owner, AN ALLOWED PERSON, AT 2026-12-02T05:15:42Z (ref: comment:1)", prompt)
        self.assertIn("use the house track", prompt)
        (sent,) = self.recorded
        self.assertEqual((sent["kind"], sent["basis"]), ("answer", [{"kind": "comment", "ref": self.COMMENT["id"]}]))
        self.assertEqual(self.answered_lines()[-1]["comments"], 1)
        line = self.answered_lines()[-1]
        self.assertEqual((line["model_model"], line["model_cited"], line["model_kept"], line["model_choice"]), ("answer", 1, 1, "option"),
                         "what the model said and what held, kinds and counts only")
        # The same grounds: said once. Offered on newer grounds (a newer comment): read again.
        self.assertEqual(self.lead.answering.pass_once(), 0)
        self.questions = [question(ticket=None, comments=[self.COMMENT], grounds=41)]
        self.assertEqual(self.lead.answering.pass_once(), 1)
        self.assertEqual(self.make().answering.waiting(), [], "a restart remembers the grounds it answered on")

    def test_a_later_decision_on_the_ticket_answers_the_question_it_names(self):
        # Tonight's Q-8 shape: the ticket's text says one thing; a later comment by an allowed person decides
        # otherwise and names the option. The lead is told the question's Q-n and that the comment amends the ticket.
        # Decisions without the explicit line (that one is applied by the code: below): the model reads them.
        decided = dict(self.COMMENT, text="Coordinator's decision (1 Dec 2026): the review is outside this repository; for Q-41, the house track.")
        other = dict(self.COMMENT, id="msg_" + "d" * 26, text="For Q-40: no music.")
        self.questions = [question(comments=[other, decided], grounds=50)]
        for variant in ("comment:2", "comment 2", "Comment #2", "ref: comment:2", decided["id"]):
            self.recorded.clear()
            self.lead.answering._said.clear()
            self.said = {"kind": "answer", "choice": "house", "refs": [variant], "why": "Decided on the ticket: the house track (Q-41)."}
            self.lead.answering.pass_once()
            self.assertEqual((self.recorded[-1]["kind"], self.recorded[-1]["basis"]), ("answer", [{"kind": "comment", "ref": decided["id"]}]), variant)
        prompt = self.frontier_calls()[-1]["input"][0]["content"][0]["text"]
        self.assertIn('"short_id": "Q-41"', prompt, "the question's own Q-n, to match a decision that names it")
        rules = self.frontier_calls()[-1]["instructions"]
        self.assertIn("amends the ticket on the point it decides", rules)
        self.assertIn("The ticket's text, its done-when included, does not outrank a later decision by an allowed person", rules)
        self.assertIn("A decision that names another question (another Q-n) is not this question's basis", rules)
        self.assertEqual(answering.comment_ref("comment:9", {"comment:1": {}}), None)

    def line_comment(self, text, cid="e", at="2026-12-02T05:15:42Z"):
        return {"id": "msg_" + cid * 26, "by": "jordan-owner", "at": at, "text": text}

    def test_an_explicit_decision_line_is_applied_without_a_model(self):
        # Tonight's Q-7 shape: the ticket's text says only the bible's owner reviews; a later decision names this question's option.
        ticket = dict(TICKET, body="Only the bible owner reviews the design before it merges.\n\nDone when: the bible owner approved it.")
        decided = self.line_comment("Coordinator's decision (1 Dec 2026): the review against the private world bible is not this ticket's.\n"
                                    "The design merges from docs/worlds.md and the public lore export.\n\nAnswers Q-41 with option house")
        self.questions = [question(ticket=ticket, comments=[decided], grounds=60)]
        self.assertEqual(self.lead.answering.pass_once(), 1)
        self.assertEqual(self.frontier_calls(), [], "no model asked")
        (sent,) = self.recorded
        self.assertEqual((sent["kind"], sent["choice"], sent["basis"]), ("answer", "house", [{"kind": "comment", "ref": decided["id"]}]))
        self.assertTrue(sent["why"].startswith("Decided on the ticket by jordan-owner: Coordinator's decision (1 Dec 2026): the review against"))
        self.assertLessEqual(len(sent["why"]), 300)
        line = self.answered_lines()[-1]
        self.assertEqual((line["kind"], line["source"]), ("decision_line", "decision_line"), "its own kind in the counts")

    def test_a_line_for_another_question_or_not_an_option_is_not_used(self):
        for text in ("Decided.\n\nAnswers Q-40 with option house", "Decided.\n\nAnswers Q-41 with option split"):
            self.recorded.clear()
            self.lead.answering._said.clear()
            self.questions = [question(comments=[self.line_comment(text)], grounds=61)]
            self.said = {"kind": "no_basis", "choice": None, "refs": [], "why": "Nothing decides it."}
            self.lead.answering.pass_once()
            self.assertEqual(self.recorded[-1]["kind"], "no_basis", text)
            self.assertEqual(self.answered_lines()[-1]["source"], "model", "the model path runs as today")

    def test_two_decisions_the_newest_wins_and_says_so(self):
        older = self.line_comment("First word: no music.\n\nAnswers Q-41 with option none", cid="f", at="2026-12-02T04:00:00Z")
        newer = self.line_comment("Second word: the house track.\n\nAnswers Q-41 with option house", cid="g", at="2026-12-02T05:00:00Z")
        self.questions = [question(comments=[older, newer], grounds=62)]
        self.lead.answering.pass_once()
        (sent,) = self.recorded
        self.assertEqual((sent["choice"], sent["basis"][0]["ref"]), ("house", newer["id"]))
        self.assertIn("the newest of 2 decisions", sent["why"])
        self.assertIn("Second word: the house track.", sent["why"])

    def test_a_reserved_question_is_never_answered_from_a_line(self):
        line = self.line_comment("Spend it.\n\nAnswers Q-41 with option house")
        for changed in ({"category": "money"}, {"cost": {"amount_minor": 100, "currency": "USD"}}, {"eligible": {"roles": [], "subs": ["uid-owner"]}}):
            self.assertIsNone(answering.decision_line(question(comments=[line], **changed)), changed)

    def test_a_comment_that_says_no_option_fits_stays_no_basis(self):
        # Tonight's Q-17 shape: the decision is recorded, and it says no option fits.
        text = "Coordinator's decision (1 Dec 2026): no person checks the pictures; the design judge does. No option of Q-41 says that."
        self.questions = [question(comments=[self.line_comment(text)], grounds=63)]
        self.said = {"kind": "no_basis", "choice": None, "refs": [], "why": "Decided on the ticket, but no option says it."}
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "no_basis")
        self.assertEqual(len(self.frontier_calls()), 1, "the model path, since no line answers it")

    def test_a_widening_option_from_a_line_is_still_a_persons(self):
        options = [{"id": "skip", "label": "Skip the failing tests", "kind": "choose"}, {"id": "none", "label": "No", "kind": "decline"}]
        self.questions = [question(options=options, comments=[self.line_comment("Decided.\n\nAnswers Q-41 with option skip")], grounds=64)]
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "for_a_person")

    def test_a_design_question_never_from_files_alone(self):
        self.questions = [question(category="design")]
        self.said = {"kind": "answer", "choice": "house", "refs": ["src/video/config.yaml"], "why": "The config looks right."}
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "no_basis")
        self.assertIn("never from your own taste", self.frontier_calls()[0]["instructions"])

    def test_a_files_only_retry_with_nothing_new_asks_no_model_and_records_nothing(self):
        self.basis_refused = "no_token:no_app"
        self.questions = [question(files_retry=True, grounds=12)]
        self.assertEqual(self.lead.answering.pass_once(), 0)
        self.assertEqual((self.frontier_calls(), self.recorded), ([], []))
        self.assertEqual(self.answered_lines()[-1]["kind"], "files_retry")
        self.assertEqual(self.lead.answering.waiting(), [], "not checked again before the wait")
        # A first no_basis for want of files asks to be offered again.
        self.questions = [question(request_id="req_" + "f" * 26, grounds=3)]
        self.said = {"kind": "no_basis", "choice": None, "refs": [], "why": "The config file decides it, and it could not be read."}
        self.lead.answering.pass_once()
        self.assertEqual((self.recorded[-1]["kind"], self.recorded[-1].get("retry")), ("no_basis", "files"))
        self.assertEqual(self.recorded[-1]["grounds"], 3, "the note names the grounds it was made on")

    def test_a_refused_question_read_is_said_once_per_change(self):
        # Between two pin steps an older store refuses `rules=`: the lead must look refused, not idle.
        self.questions_status = 400
        for _ in range(3):
            self.lead.answering.pass_once()
        lines = [json.loads(l) for l in self.lines if '"lead_questions"' in l]
        self.assertEqual([(l["result"], l["route"]) for l in lines], [("refused_400", "/v1/questions")], "once, status and route only")
        self.questions_status = 200
        self.lead.answering.pass_once()
        lines = [json.loads(l) for l in self.lines if '"lead_questions"' in l]
        self.assertEqual([l["result"] for l in lines], ["refused_400", "ok"], "and when it reads again")

    def test_no_ticket_and_no_files_is_no_basis_without_a_model(self):
        self.questions = [question(ticket=None, issue=None)]
        self.lead.answering.pass_once()
        self.assertEqual((self.recorded[-1]["kind"], self.frontier_calls()), ("no_basis", []))

    def test_named_paths_are_only_what_the_words_say(self):
        self.assertEqual(answering.named_paths("See src/a.py and docs/README.md, not https://x.io/b.py or ../etc/passwd.txt", "a.py"),
                         ["src/a.py", "docs/README.md", "a.py"])
        self.assertEqual(answering.repository_of("example-org/app#12"), "app")
        self.assertEqual(answering.repository_of("app#12"), "")


class VectorDecides(Answering):
    """docs/lead.md, "Answering a ghost": a question nothing on record
    settles and no founder keeps is VECTOR's to decide (two readings that
    agree), while the company's feed carries `unstick`; a disagreement is
    "VECTOR is sorting this out" and read again; twice, it is the founder's.
    The other company's Q-5 (2026-12-02): a design question with the ghost's own pick
    and a reason waited for a founder; now VECTOR decides it."""

    def setUp(self):
        super().setUp()
        self.questions = [question(category="design", question="Which status code before the hold?",
                                   options=[{"id": "400", "label": "400 before the hold", "kind": "choose"},
                                            {"id": "409", "label": "409 after the hold", "kind": "alternative"}], recommendation="400")]
        self.said = {"kind": "no_basis", "choice": None, "refs": [], "why": "Nothing on record decides the status code."}
        self.decision = {"choice": "400", "why": "Refusing early costs nothing and needs no stored object; it keeps the change smallest."}
        self.local = lambda body: (200, json.dumps(self.decision))

        def frontier(model, body):
            text = str((body or {}).get("instructions") or "") if isinstance(body, dict) else ""
            return (200, json.dumps(self.decision if "you decide it" in text else self.said))
        self.frontier = frontier
        self.lead = self.make()

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "unstick": {"day": {}, "pick_after_hours": 2}}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_both_readings_agree_and_vector_decides(self):
        self.lead.answering.pass_once()
        sent = self.recorded[-1]
        self.assertEqual((sent["kind"], sent["choice"], sent["basis"]), ("decided", "400", []))
        self.assertIn("smallest", sent["why"])

    def test_a_disagreement_is_sorted_out_then_the_founders(self):
        self.local = lambda body: (200, json.dumps({"choice": "409", "why": "Conflict after the hold matches what the store already does."}))
        self.lead = self.make()
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "sorting")
        self.assertNotIn("grounds", self.recorded[-1], "a sorting note never holds")
        self.assertEqual(self.lead.answering.waiting(), [], "not read again before the wait")
        self.lead.answering._sorting[REQ] = (1, 0.0)
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "for_a_person", "the second disagreement: the founder's, decision-ready")

    def test_a_founders_question_is_never_decided(self):
        for words in ("Which price for the paid plan?", "Post the change to customers now?", "Which API key does it read?"):
            self.assertTrue(answering.founders_only(question(question=words)), words)
        self.assertEqual(answering.founders_only(self.questions[0]), "")
        self.questions = [question(category="design", question="Which price shows on the plan page?", recommendation="house")]
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "no_basis", "left for the founder, as before")


    def test_an_option_nobody_chose_never_sends_it_to_a_person(self):
        """#317 (2 Dec 2026): one "skip the failing check" option sent a
        question to a founder that VECTOR could decide with the other option."""
        self.questions = [question(question="Issue #317 needs every switcher check to pass, but one already fails on main. Which way?",
                                   options=[{"id": "fix", "label": "Fix the failing switcher case too", "kind": "choose"},
                                            {"id": "skip", "label": "Skip the failing check", "kind": "alternative"}], recommendation="fix")]
        self.decision = {"choice": "fix", "why": "Fixing the one failing case keeps every check meaningful and the change small."}
        self.lead = self.make()
        self.lead.answering.pass_once()
        self.assertEqual((self.recorded[-1]["kind"], self.recorded[-1]["choice"]), ("decided", "fix"))
        self.decision = {"choice": "skip", "why": "Skipping the failing check is the fastest way to finish this ticket today."}
        self.questions = [dict(self.questions[0], request_id="req_" + "y" * 26)]
        self.lead = self.make()
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "for_a_person", "the chosen option still widens: a person's")

    def test_a_possessive_change_is_not_a_request_to_change_a_test(self):
        """#722: "May issue #722's change add a new test file" read as
        "may … change … test file"."""
        self.assertFalse(answering.widens("May issue #722's change add a new test file beyond its bound of scripts/agentlib/pagefile.py?"))
        self.assertTrue(answering.widens("May I change the existing test file tests/test_video.py?"))

    def test_has_a_person_looked_at_the_art_is_vectors_with_the_design_judge(self):
        """#49: "Has a person looked at the 17 Rime art files?" waited for a
        founder; pictures are the design judge's. A founders' word in an option does not keep
        it; one in the question's own words does."""
        art = question(category="design", question="Has a person looked at the 17 Rime art files and /download's index (#49)?",
                       options=[{"id": "go", "label": "Go on; the design judge scores the art", "kind": "choose"},
                                {"id": "wait", "label": "Wait for a person to check each file's licence", "kind": "alternative"}],
                       recommendation="go")
        self.assertTrue(answering.design_look(art))
        self.assertEqual(answering.founders_only(art), "", "a licence word in an option only")
        self.assertTrue(answering.founders_only(dict(art, question="Has a person checked the licence of the 17 Rime art files?")))
        self.questions = [art]
        self.decision = {"choice": "go", "why": "The design judge reviews pictures and renders; founders do not judge design, so the work goes on."}
        self.lead = self.make()
        self.lead.answering.pass_once()
        self.assertEqual((self.recorded[-1]["kind"], self.recorded[-1]["choice"]), ("decided", "go"))
        self.assertGreaterEqual(answering.RULES, 4, "old questions are offered once more")


    def test_past_the_companys_time_the_ghosts_own_pick_goes_ahead_marked(self):
        """The readings disagree, but the question has the ghost's own pick and its
        reason and was asked 3 hours ago (the company's time is 2): the pick goes ahead, marked."""
        self.local = lambda body: (200, json.dumps({"choice": "409", "why": "Conflict after the hold matches what the store already does."}))
        self.questions = [dict(self.questions[0], asked_at="2027-01-15T05:00:00Z", why="Refusing before the hold costs nothing.")]
        self.lead = self.make()
        self.lead.answering.pass_once()
        sent = self.recorded[-1]
        self.assertEqual((sent["kind"], sent["choice"]), ("decided", "400"))
        self.assertTrue(sent["why"].startswith("Not decided within 2 h, so the ghost's own pick goes ahead: Refusing before the hold"), sent["why"])
        self.assertTrue(sent["why"].endswith("A review can still turn it."))

    def test_a_question_whose_pick_is_not_due_yet_is_never_given_up_before_its_time(self):
        """The readings disagreed twice half an hour after the question,
        so it was noted "for a person", a note the store never offers again, and
        the 2-hour pick was never reached (Q-49). While the pick may
        still go ahead, the question stays "sorting" and is read again; at its
        time the pick goes ahead."""
        self.local = lambda body: (200, json.dumps({"choice": "409", "why": "Conflict after the hold matches what the store already does."}))
        self.questions = [dict(self.questions[0], asked_at="2027-01-15T07:30:00Z", why="Refusing before the hold costs nothing.")]
        self.lead = self.make()
        self.lead.answering.pass_once()
        self.lead.answering._sorting[REQ] = (1, 0.0)
        self.lead.answering.pass_once()
        sent = self.recorded[-1]
        self.assertEqual(sent["kind"], "sorting", "the second disagreement does not give it up before the pick's time")
        self.assertIn("by 1:30 AM Pacific, the ghost's own pick goes ahead", sent["why"])
        self.assertNotIn("grounds", sent, "a sorting note never holds: the store offers it again")
        self.assertEqual(self.lead.answering.waiting(), [], "read again only after the wait")
        self.lead.answering.clock = lambda: 1800000000.0 + 2 * 3600
        self.lead.answering.pass_once()
        self.assertEqual((self.recorded[-1]["kind"], self.recorded[-1]["choice"]), ("decided", "400"))
        # Without a reason the pick never may: the second disagreement is the founder's, as before.
        self.recorded = []
        self.questions = [dict(self.questions[0], request_id="req_" + "y" * 26, why=None)]
        self.lead = self.make()
        self.lead.answering.pass_once()
        self.lead.answering._sorting["req_" + "y" * 26] = (1, 0.0)
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "for_a_person")

    def test_the_pick_waits_its_time_and_never_for_a_founders_matter_or_without_a_reason(self):
        self.local = lambda body: (200, json.dumps({"choice": "409", "why": "Conflict after the hold matches what the store already does."}))
        for changes in ({"asked_at": "2027-01-15T07:00:00Z", "why": "Refusing early costs nothing."},
                        {"asked_at": "2027-01-15T05:00:00Z", "why": None},
                        {"asked_at": "2027-01-15T05:00:00Z", "why": "Refusing early costs nothing.", "question": "Which price shows on the plan page?"}):
            self.recorded = []
            self.questions = [dict(self.questions[0], **changes)]
            self.lead = self.make()
            self.lead.answering.pass_once()
            self.assertNotEqual((self.recorded or [{}])[-1].get("kind"), "decided", changes)

    def clarify(self, **changes):
        """A clarify question with the ghost's own pick and its reason, the local reading
        choosing another option: the two readings do not agree."""
        self.local = lambda body: (200, json.dumps({"choice": "409", "why": "Conflict after the hold matches what the store already does."}))
        self.recorded = []
        self.questions = [dict(self.questions[0], **{"category": "clarify", "why": "Refusing early costs nothing and needs no stored object.", **changes})]
        self.lead = self.make()
        self.lead.answering.pass_once()
        return self.recorded[-1] if self.recorded else {}

    def test_a_clarify_question_goes_with_the_ghosts_pick_at_once(self):
        """The coordinator, 2026-12-12: Q-162..Q-173 waited on Needs you until a person said
        "go with your pick". A clarify or direction question the readings do not settle takes
        the ghost's own pick in the same pass, recorded as the lead's decision with a one-line why."""
        for number, category in enumerate(("clarify", "direction")):
            sent = self.clarify(category=category, request_id="req_" + "abc"[number] * 26)
            self.assertEqual((sent["kind"], sent["choice"], sent["basis"]), ("decided", "400", []), category)
            self.assertTrue(sent["why"].startswith("Went with the ghost's own pick; nothing on record says otherwise: Refusing early"), sent["why"])
            self.assertLessEqual(len(sent["why"]), 300)
            self.assertNotIn("\n", sent["why"], "one line")
            self.assertEqual(sent["rules"], answering.RULES)

    def test_readings_that_agree_on_another_option_win_over_the_pick(self):
        self.decision = {"choice": "409", "why": "Conflict after the hold matches what the store already does today."}
        sent = self.clarify()
        self.assertEqual((sent["kind"], sent["choice"]), ("decided", "409"))

    def test_the_pick_never_goes_at_once_for_a_founders_matter_a_widening_or_another_category(self):
        self.recorded_ids = []
        for changes in ({"category": "design"}, {"category": "priority"}, {"why": None},
                        {"question": "Which price shows on the plan page?"},
                        {"question": "Should the ghost print the API token in the log?"},
                        {"recommendation": "skip", "options": [{"id": "skip", "label": "Skip the failing check", "effect": "one check is left out", "kind": "choose"},
                                                               {"id": "409", "label": "409 after the hold", "kind": "alternative"}]},
                        {"recommendation": "elsewhere"}):
            sent = self.clarify(**changes, request_id="req_" + "%026d" % len(self.recorded_ids))
            self.recorded_ids.append(sent.get("request_id"))
            self.assertIn(sent.get("kind"), ("sorting", "no_basis", "for_a_person"), changes)

    def test_a_tickets_acceptance_contract_is_not_a_founders(self):
        # 2026-12-18: a ghost's question about a builder ticket's contract was passed on as legal terms.
        said = ("The second-cap helper is on main, but docs/how-it-works.md:871 says tick wiring is still to land and I found no production writer "
                "for the Reviews requeue marker. Which builder ticket tracks that wiring, and does its contract write the marker only after a "
                "successful return?")
        self.assertEqual(answering.founders_only({"question": said}), "")
        self.assertEqual(answering.founders_only({"question": "Is the acceptance contract met?"}), "")
        self.assertEqual(answering.founders_only({"question": "Should the ticket sign the vendor's contract?"}), "it touches legal terms")
        self.assertEqual(answering.founders_only({"question": "May we accept the contract terms?"}), "it touches legal terms")

    def test_an_interfaces_contract_and_a_token_a_part_holds_are_not_a_founders(self):
        """Q-162, Q-166, Q-168 (the store's answer contract) and Q-163, Q-172 (a token the
        watch holds or lacks) went to a person on those two words alone (founderwords.py)."""
        for words in ("this repo has no copy of a multi-select field in the store's contract",
                      "It can be built now without inventing a store contract.",
                      "Give the contract: someone names the store's exact fields and answer body",
                      "How should the watch learn it lacks ghosts:send, since it holds no store token?",
                      "the bridge has no person token for POST /v1/t/{co}/sessions/{id}/messages",
                      "the phone sends with its own token to the notes route"):
            self.assertEqual(answering.founders_only(question(question=words)), "", words)
        for words in ("Should we sign the vendor contract?", "Which contract terms do we accept from the supplier?",
                      "Which API token should the watch use?", "May the ghost print the token in the log?", "Should the bridge share its token with the phone?",
                      "Put the token in the repo config?", "Is the token logged anywhere?", "Rotate the GitHub token now?", "Keep the secret in Vault?",
                      "the bridge relays with its writer token and the price changes"):
            self.assertTrue(answering.founders_only(question(question=words)), words)

    def test_a_machines_budget_is_not_a_founders(self):
        """Q-203, Q-242, Q-373 and Q-534 waited for a person on the word "budget" alone (founderwords.py)."""
        for words in ("nothing booking the budget can shrink (forge runner: ~550 MiB max)",
                      "Reserve capacity for one runner. Requires a measured budget and a choice of which workloads yield.",
                      "The clip is 1806 KiB with no size budget under the 256 KB binary cap. Plan: give the clip a budget under the cap.",
                      "File one ticket for the suite's 5-minute budget: the budget belongs to the engine's own suite."):
            self.assertEqual(answering.founders_only(question(question=words)), "", words)
        for words in ("What budget should the ads have?", "Raise the monthly budget?", "Is there a budget for a bigger node with 64 GiB of memory at the cloud provider?",
                      "The memory budget is full. Is $40 for another node all right?", "Give the model budget more tokens for longer requests?",
                      "The 5-minute budget is too short; should the marketing budget grow?", "Shall we set a budget?", "A budget of 40 dollars for 3 runners?",
                      "The memory budget is full: should we buy another node?",
                      # both meanings in one text, the money far from the budget
                      "The memory budget is full on this node, and every pod that could be moved has been moved already by the last run. A second one costs more.",
                      "The 5-minute budget is too short for this suite, so the tests end early on every run that we have seen today. The hosting bill grows.",
                      "The memory budget is full, as the last measurement of all the pods on it shows quite clearly. Another machine is 900 euros."):
            self.assertTrue(answering.founders_only(question(question=words)), words)

    def test_a_real_money_question_stays_a_founders_beside_a_machines_budget(self):
        """Every kind of money card asked so far, each with a machine's budget in the same text."""
        for words in ("Should we pay for an API key to try the new model?", "Raise GPU time to 1.5x cost and publish the prices?", "Add yearly plans and a cheaper off-peak rate?",
                      "Pay lenders only from customers' revenue?", "Who gets the credits of a closed faction?", "A 7-day refund for hosted labs?",
                      "Price out three providers without spending?", "Start a creator programme at 10% recurring payments?", "Take test payments with a sandbox account?",
                      "Sell off-site backup, with prices from cold storage?", "Rent verified machines after the launch?"):
            both = words + " The check's memory budget is 2,944 MiB and nothing booked on it can shrink."
            self.assertTrue(answering.founders_only(question(question=both)), both)


# Only its own tests: the inherited ones are Answering's, read without `unstick`.
for _name in [n for n in vars(Answering) if n.startswith("test_")]:
    setattr(VectorDecides, _name, None)


RECORD_A = """# 20261202-170000 — The launch video uses the house track

Status: accepted (the owner, 2026-12-02)
Applies to: repos app; paths src/video/**

The launch video's soundtrack is the house track.
"""
RECORD_B = """# 20261202-170001 — Pages are static

Status: accepted (the owner, 2026-12-02)
Applies to: repos site

The site serves static pages only.
"""


class TheRecordsThatApply(Answering):
    """The lead loads the company's decision records a question
    routes to (the feed's index, by the ticket's repository and the files it
    names), whole through the broker, and the rest by title; an answer may
    cite one (`decision:<id>`), and only one it read."""

    def setUp(self):
        super().setUp()
        self.index = {"repo": "control", "folder": "docs/decisions", "omitted": 0, "items": [
            {"id": "20261202-170001", "file": "20261202-170001-pages-static.md", "title": "Pages are static", "applies": {"repos": ["site"]}},
            {"id": "20261202-170000", "file": "20261202-170000-house-track.md", "title": "The launch video uses the house track",
             "applies": {"repos": ["app"], "paths": ["src/video/**"]}}]}
        self.texts = {"docs/decisions/20261202-170000-house-track.md": RECORD_A, "docs/decisions/20261202-170001-pages-static.md": RECORD_B}
        self.said = {"kind": "answer", "choice": "house", "refs": ["decision:20261202-170000"], "why": "The company decided the house track."}

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z",
                                                            "feed": {"schema": 1, "repos": self.repos, "records": self.index}}]}).encode(), "application/json"
        if path == "/v1/lead/basis" and json.loads(body)["repository"] == "control":
            data = json.loads(body)
            self.basis_asked.append(data)
            files = [{"path": p, "text": self.texts.get(p), "why": "" if p in self.texts else "not_found"} for p in data["files"]]
            return 200, json.dumps({"schema": 1, "repository": "example-org/control", "commit": COMMIT, "files": files, "calls": 2}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def test_the_record_that_applies_is_read_whole_and_cited(self):
        self.assertEqual(self.lead.answering.pass_once(), 1)
        control = [a for a in self.basis_asked if a["repository"] == "control"]
        self.assertEqual([a["files"] for a in control], [["docs/decisions/20261202-170000-house-track.md"]], "only the record this ticket routes to")
        (sent,) = self.recorded
        self.assertEqual((sent["kind"], sent["choice"], sent["basis"]), ("answer", "house", [{"kind": "decision", "ref": "20261202-170000"}]))
        prompt = self.frontier_calls()[0]["input"][0]["content"][0]["text"]
        self.assertIn("DECISION RECORD 20261202-170000 (ref: decision:20261202-170000)", prompt)
        self.assertIn("The launch video's soundtrack is the house track.", prompt)
        self.assertIn("- 20261202-170001: Pages are static", prompt, "the rest by title")
        self.assertNotIn("The site serves static pages only.", prompt)
        self.assertEqual(self.answered_lines()[-1]["records"], 1)

    def test_a_record_it_did_not_read_is_no_basis(self):
        self.said = {"kind": "answer", "choice": "house", "refs": ["decision:20261202-170001"], "why": "x"}
        self.lead.answering.pass_once()
        self.assertEqual((self.recorded[-1]["kind"], self.recorded[-1]["basis"]), ("no_basis", []))

    def test_a_file_that_is_not_the_record_it_claims_is_not_loaded(self):
        self.texts["docs/decisions/20261202-170000-house-track.md"] = RECORD_B
        self.said = {"kind": "answer", "choice": "house", "refs": ["decision:20261202-170000"], "why": "x"}
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "no_basis")
        self.assertNotIn("(ref: decision:", self.frontier_calls()[0]["input"][0]["content"][0]["text"])

    def test_no_index_no_records(self):
        self.index = None
        self.said = {"kind": "answer", "choice": "house", "refs": ["ticket", "src/video/config.yaml"], "why": "The config names the house track."}
        self.lead.answering.pass_once()
        self.assertEqual(self.recorded[-1]["kind"], "answer")
        self.assertEqual([a["repository"] for a in self.basis_asked], ["app"])


# Only its own tests: the inherited ones are Answering's, read without records.
for _name in [n for n in vars(Answering) if n.startswith("test_")]:
    setattr(TheRecordsThatApply, _name, None)


class TheImageCarriesTheRouting(unittest.TestCase):
    def test_decisions_py_needs_only_the_standard_library(self):
        """The lead's image carries agentlib/decisions.py beside responses.py
        and nothing else of the engine (lead/Dockerfile)."""
        import ast
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "agentlib", "decisions.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module}
        self.assertFalse([n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level], "no relative import")
        self.assertLessEqual(imported, {"__future__", "os", "re"})


if __name__ == "__main__":
    unittest.main()
