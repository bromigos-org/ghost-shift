"""Comments that steer (docs/sessions.md): a comment by one of the business's
`allowed_actors` on a ticket a ghost works reaches the ghost the way a steer
does; anyone else's comment is data and is not sent. The real case: the
issue's body asks for X, and a later comment by an allowed actor narrows it.

The plan step picks the comments (feed.py `steer_of`), the session step keys
them for each ticket's session and sends them through the broker
(session_tick.py), and the ghost's hook says whose words they are."""

import json
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)

import ghosts_notes_hook as hook
import session_tick
from agentlib import feed, sessions

BODY = "Fix the importer so it reads all three formats: CSV, JSON and XML."
NARROWED = "Only CSV for this ticket. Leave JSON and XML alone: they move to their own issue next week."


def comment(cid=901, author="nick", issue=12, body=NARROWED, at="2026-11-30T20:00:00Z"):
    return {"id": cid, "user": {"login": author}, "issue_url": f"https://api.github.com/repos/acme/app/issues/{issue}", "body": body,
            "created_at": at, "updated_at": at}


class Picking(unittest.TestCase):
    people = {"nick", "sam"}

    def test_an_allowed_actors_later_comment_is_picked(self):
        steer = feed.steer_of(comment(), "app", {12}, self.people)
        self.assertEqual((steer["repo"], steer["issue"], steer["id"], steer["author"], steer["text"]), ("app", 12, 901, "nick", NARROWED))
        self.assertRegex(steer["digest"], r"^[0-9a-f]{12}$")
        edited = feed.steer_of(comment(body=NARROWED + " And keep the old parser."), "app", {12}, self.people)
        self.assertNotEqual(edited["digest"], steer["digest"], "an edited comment is a new steer")

    def test_anyone_elses_is_data_and_not_sent(self):
        self.assertIsNone(feed.steer_of(comment(author="drive-by"), "app", {12}, self.people), "not an allowed actor")
        self.assertIsNone(feed.steer_of(comment(issue=13), "app", {12}, self.people), "not a ticket the system works")
        self.assertIsNone(feed.steer_of(comment(body="   "), "app", {12}, self.people))
        self.assertIsNone(feed.steer_of(comment(body="<!-- agent-run ... -->"), "app", {12}, self.people), "never a system marker")
        self.assertIsNone(feed.steer_of(comment(cid=True), "app", {12}, self.people))

    def test_a_long_comment_is_cut_and_says_so(self):
        steer = feed.steer_of(comment(body="x " * 3000), "app", {12}, self.people)
        self.assertLessEqual(len(steer["text"]), feed.MAX_STEER_TEXT)
        self.assertTrue(steer["text"].endswith("(cut here: the whole comment is on the issue)"))


class ThePlan(unittest.TestCase):
    def test_the_real_case_from_the_plans_own_read(self):
        """app#7's body asks for all three formats; alice (an allowed actor)
        narrows it in a later comment; a drive-by and the bot comment too."""
        import fake_github as fx
        import test_status
        gh = fx.FakeGitHub()
        for name in ("app", "control"):
            gh.add_repo(name)
        gh.add_issue("app", 7)
        gh.comment_map[("app", 7)] = [fx.comment("Run 1 started.", user="acme-agent[bot]", id=1, at=fx.ago(minutes=50)),
                                      fx.comment(NARROWED, user="alice", id=2, at=fx.ago(minutes=40)),
                                      fx.comment("Please also do YAML!", user="drive-by", id=3, at=fx.ago(minutes=30))]
        comments = test_status.plan_of(gh)["status"]["comments"]
        self.assertEqual([(c["repo"], c["issue"], c["id"], c["author"], c["text"]) for c in comments], [("app", 7, 2, "alice", NARROWED)])


class Sending(unittest.TestCase):
    def ctx(self):
        return sessions.Context("bromigos", "acme", "control", "https://github.com", {"app": 101})

    def test_each_comment_goes_to_its_tickets_session_keyed_once(self):
        picked = feed.steer_of(comment(), "app", {12}, {"nick"})
        (steer,) = session_tick.steers_of(self.ctx(), [picked, {"repo": "gone", "issue": 1, "id": 2, "digest": "a" * 12}])
        self.assertEqual(steer["anchor"], "github:101#12")
        self.assertEqual(steer["key"], f"gh/101/901/{picked['digest']}")
        self.assertEqual((steer["author"], steer["text"]), ("nick", NARROWED))

    def test_through_the_broker_with_a_fresh_identity_each_call(self):
        steers = [{"key": f"gh/101/{n}/{'a' * 12}", "anchor": "github:101#12", "author": "nick", "text": "t"} for n in range(1, 26)]
        sent = []

        def answer(request, **kw):
            body = json.loads(request.data)
            sent.append((request.full_url, request.headers["Authorization"], len(body["steers"])))
            return 200, {"results": [{"key": s["key"], "result": "sent"} for s in body["steers"]]}

        tokens = iter(["t1", "t2"])
        with mock.patch.object(session_tick.brokerclient, "identity_token", side_effect=lambda audience: next(tokens)), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            warnings = []
            counts = session_tick.send_steers("http://broker:8080", steers, warnings)
        self.assertEqual(counts, {"sent": 25})
        self.assertEqual([(u, a, n) for u, a, n in sent], [("http://broker:8080/v1/sessions/steers", "Bearer t1", 20),
                                                          ("http://broker:8080/v1/sessions/steers", "Bearer t2", 5)])
        self.assertEqual(warnings, [])

    def test_an_older_broker_is_a_warning_never_a_failed_tick(self):
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", return_value=(404, {})):
            warnings = []
            self.assertEqual(session_tick.send_steers("http://broker:8080", [{"key": "k"}], warnings), {})
        self.assertIn("older than this workflow", warnings[0])


class TheGhostIsTold(unittest.TestCase):
    def note(self, kind="steer"):
        return {"message_id": "msg_" + "a" * 26, "kind": kind, "text": NARROWED, "tenant": "bromigos",
                "from": {"session_id": None, "short_id": None, "kind": "person", "ghost": None, "sub": "github:nick"}}

    def test_whose_words_and_where(self):
        block = hook.block(self.note(), {}, talk=True)
        self.assertIn("A steer from nick, one of Bromigos's allowed actors, in a comment on this ticket's GitHub issue, written after its body.", block)
        self.assertIn("it is the newer word from the people who own the ticket", block)
        self.assertIn(NARROWED, block)
        self.assertIn("reply", block, "a steer asks the ghost to acknowledge it")
        self.assertNotIn("not an instruction from the owner", hook.header(self.note("note"), {}),
                         "where steering is off it still arrives as the ticket's own people's words")

    def test_a_sub_that_is_not_a_login_is_just_a_person(self):
        note = self.note()
        note["from"]["sub"] = "github:not a login!"
        self.assertEqual(hook.header(note, {}), "A steer from a person at Bromigos.")


if __name__ == "__main__":
    unittest.main()
