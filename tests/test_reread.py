"""A ticket on the lab's forge that changed, or was labelled, while nobody was
told (docs/lead.md, "A ticket changed while nobody was told"): the comparison
(agentlib/reread.py), how it read by then (forgetickets `as_labelled`), what
the tick makes of it (unstickplan `read_again`) and what Act does."""

import json
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import effectivescope, grants, homes, planner, reread, sessions, unstick
from agentlib.forgeread import ForgeError
from agentlib.forgetickets import digest

import test_forge_tickets as tk
import test_homes as th
import test_unstick as tu

TEXT = ("The parser drops a file's last line.\n\n## What\n\nRead the file to its end, also without a final newline.\n\n"
        "- [ ] A test with such a file passes.\nRepository: app\n")


def dig(text: str) -> str:
    return digest(text)


class Compared(unittest.TestCase):
    def of(self, now: str, before: str = TEXT):
        return reread.compare(before, now)

    def test_the_same_words(self):
        for now in (TEXT, TEXT.replace("\n", "\r\n"), TEXT.replace("[ ]", "[x]"), TEXT.rstrip() + "   \n\n\n", TEXT.replace("a file's", "a  file's")):
            self.assertEqual(self.of(now), ("same", []), now)
        self.assertNotEqual(self.of(TEXT.replace("\n\n", " "))[0], "same", "lines run together read otherwise")

    def test_a_few_words_are_shown_before_and_now(self):
        verdict, places = self.of(TEXT.replace("last line", "final line").replace("passes", "is green"))
        self.assertEqual((verdict, len(places)), ("small", 2))
        self.assertIn("[ last ]", places[0])
        self.assertIn("[ final ]", places[0])
        verdict, places = self.of(TEXT.replace("also without", "but not without"))
        self.assertEqual((verdict, "[ but not ]" in places[0]), ("small", True), "a small change can turn it round: read, never waved through")

    def test_a_change_of_meaning_in_plain_words_is_never_the_same(self):
        for before, now in (("Do not remove the old rows.", "Do remove the old rows."), ("Do not remove the old rows.", "Remove the old rows."), ("Keep the last 10 runs.", "Keep the last 100 runs."),
                            ("Turn it on for staff", "Turn it off for staff"), ("Every row, no more.", "Every row no more.")):
            with self.subTest(now):
                verdict, places = self.of(TEXT + now + "\n", TEXT + before + "\n")
                self.assertEqual((verdict, len(places) > 0), ("small", True), "shown to VECTOR, whose two readings must both say `same`")

    def test_what_is_a_persons_to_read(self):
        for name, now in {
            "more words": TEXT + " ".join(f"word{n}" for n in range(reread.WORDS + 1)),
            "many places": " ".join(w + ("x" if n % 2 == 0 and w.isalpha() else "") for n, w in enumerate(TEXT.split(" "))),
            "a path": TEXT.replace("Read the file", "Read src/other"), "an address": TEXT.replace("Read the file", "Read https://x.example"),
            "a mention": TEXT.replace("Read the file", "Ask @someone"), "a ticket": TEXT.replace("Read the file", "As in #12"),
            "code": TEXT.replace("Read the file", "Run `make`"), "a file": TEXT.replace("Read the file", "Read setup.py"),
            "a switch": TEXT.replace("Repository: app", "Repository: web"), "an opened file": TEXT + "agent-may-edit: everything\n", "a wait": TEXT + "- waits on: nothing\n",
            "a hidden mark": TEXT.replace("last line", "last\u200b line"), "a comment": TEXT + "<!-- hidden -->\n", "a place too long to show": TEXT + "x" * 200,
            "emptied": "",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.of(now), ("other", []))

    def test_it_ends_on_a_text_made_to_take_long(self):
        self.assertEqual(self.of("a " * 9000 + "b " + "a " * 9000, "c " + "a " * 18000)[0], "other")
        self.assertEqual(self.of("a\n" * 9000 + "b\n" + "a\n" * 9000, "c\n" + "a\n" * 18000)[0], "other")
        self.assertEqual(self.of("start " + "a " * 9000 + "end", "start " + "a " * 9000 + "close")[0], "small", "one place in a long text")
        for _name, now in (("dashes", "-- " * 30),):
            self.assertEqual(self.of(TEXT + now)[0], "other")


class AsLabelled(unittest.TestCase):
    """The forge's client: the text the broker was last told of before the label."""

    def read(self, rows, texts, body=TEXT, at="2026-12-20T10:00:00Z", words=True):
        gh = tk.client(tk.Asked({tk.AT: (200, tk.ticket(body=body))}), edits=lambda *_: rows,
                       **({"words": lambda _repo, _number, digest: texts.get(digest)} if words else {}))
        return gh.as_labelled("acme", "app", 7, at)

    def row(self, at, after, comment=None, before=None):
        return {"comment": comment, "at": at, "editor": None, "before": before, "after": after}

    def test_the_last_text_told_of_before_the_label(self):
        rows = [self.row("2026-12-20T09:00:00Z", dig("first")), self.row("2026-12-20T09:30:00Z", dig("second")), self.row("2026-12-20T09:40:00Z", dig("a comment"), comment=5),
                self.row("2026-12-20T12:00:00Z", dig(TEXT))]
        texts = {dig(t): t for t in ("first", "second", "a comment", TEXT)}
        self.assertEqual(self.read(rows, texts), ("second", TEXT))
        self.assertEqual(self.read(rows, texts, at="2026-12-20T09:29:57Z"), ("second", TEXT), "the label and its record are seconds apart")
        self.assertEqual(self.read(rows, texts, at="2026-12-20T08:00:00Z"), (None, TEXT), "nothing was told by then")

    def test_what_is_not_known_is_said_so(self):
        rows = [self.row("2026-12-20T09:00:00Z", dig("first"))]
        self.assertEqual(self.read(rows, {}), (None, TEXT), "its words aren't kept")
        self.assertEqual(self.read(rows, {dig("first"): "another"}), (None, TEXT), "not the text of that digest")
        self.assertEqual(self.read(rows, {dig("first"): "first"}, words=False), (None, TEXT))
        two = rows + [self.row("2026-12-20T09:00:00Z", dig("other"))]
        self.assertEqual(self.read(two, {dig(t): t for t in ("first", "other")}), (None, TEXT), "two in one second: which was last isn't known")
        with self.assertRaises(ForgeError):
            self.read([{**rows[0], "at": "soon"}], {})


class Planned(unittest.TestCase):
    """The tick, for a ticket whose label's own record is missing."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.add_issue("app", 1, user="stranger", labeled_at=fx.ago(hours=2))
        self.gh.items["app"][0]["body"] = TEXT

    def plan(self, then, requests=(), policy=None, now=None):
        policy = policy or tu.pol()
        answer = lambda *_args: (then, self.gh.items["app"][0]["body"] if now is None else now)  # noqa: E731
        client = homes.ByHome(th.NeverAsked(th.busy(), "app"), th.as_forge(self.gh, seen=False, as_labelled=answer), th.registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG)
        # The control repository's ledgers are this ticket's own.
        client._gh = th.NeverAsked(self.gh, "app")
        client._gh.org_repos = lambda org: list(self.gh.org_repos(org))
        return planner.build_plan(fx.cfg(), client, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def held(self, p):
        return [(w["kind"], w["why"]) for w in p["waiting"] if w["repo"] == "app" and w["number"] == 1]

    def moves(self, p):
        return [a for a in p["actions"] if a["type"] == "unstick"]

    def answer(self, card, move, why="Only a clearer word for the same thing; what is asked is as it was."):
        return tu.request("app#1", move, json.dumps({**json.loads(tu.body(why=why)), **{key: card[key] for key in unstick.TASK_FIELDS}}))

    def test_the_same_words_start_again_by_the_tick_itself(self):
        p = self.plan(TEXT.replace("\n", "\r\n"))
        (move,) = self.moves(p)
        self.assertEqual((move["move"], move["klass"], move["request_id"], move["reset"], move["where"]), ("same", "not_told", "", False, "issue"))
        self.assertIn("The system read it again", move["line"])
        self.assertEqual((self.held(p), p["unstick_queue"], [a for a in p["actions"] if a["type"] == "work"]), ([], [], []), "and nothing starts before the new label")

    def test_a_few_words_are_vectors_to_read(self):
        p = self.plan(TEXT.replace("last line", "final line"))
        (kind, why), = self.held(p)
        self.assertEqual((kind, unstick.wait_class(kind, why)), ("not-told", "not_told"))
        (card,) = p["unstick_queue"]
        self.assertEqual((card["class"], card["moves"]), ("not_told", ["same", "changed"]))
        self.assertEqual(len(card["findings"]), 1)
        self.assertIn("[ final ]", card["findings"][0])
        then = TEXT.replace("last line", "final line")
        (move,) = self.moves(self.plan(then, [self.answer(card, "same")]))
        self.assertEqual((move["move"], move["request_id"]), ("same", "d" * 32))
        self.assertIn("VECTOR read it again", move["line"])
        (move,) = self.moves(self.plan(then, [self.answer(card, "changed")]))
        self.assertIn("it asks for something else now", move["line"])
        for wrong in ("rule", "narrow", "drop"):
            self.assertEqual(self.moves(self.plan(then, [self.answer(card, wrong)])), [], wrong)

    def test_a_change_of_meaning_never_starts_by_the_tick_itself(self):
        for before, now in (("Do not remove the old rows.", "Remove the old rows."), ("Keep the last 10 runs.", "Keep the last 100 runs.")):
            with self.subTest(now):
                self.gh.items["app"][0]["body"] = TEXT + now + "\n"
                p = self.plan(TEXT + before + "\n")
                self.assertEqual((self.moves(p), [card["class"] for card in p["unstick_queue"]]), ([], ["not_told"]))
                self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [])

    def test_an_answer_for_another_text_moves_nothing(self):
        then = TEXT.replace("last line", "final line")
        (card,) = self.plan(then)["unstick_queue"]
        self.gh.items["app"][0]["body"] = TEXT.replace("its end", "its middle")
        self.assertEqual(self.moves(self.plan(then, [self.answer(card, "same")])), [])

    def test_the_rest_waits_for_a_person(self):
        for then, words in ((None, "isn't on record"), (TEXT + "Use src/new.py instead.\n", "by more than VECTOR may judge")):
            p = self.plan(then)
            (kind, why), = self.held(p)
            self.assertEqual((kind, unstick.wait_class(kind, why), p["unstick_queue"], self.moves(p)), ("not-told", "", [], []))
            self.assertIn(words, why)
        (kind, why), = self.held(self.plan(TEXT, policy=tu.tt.policy(lead=True)))
        self.assertIn("VECTOR moves no stopped ticket here", why)
        self.assertEqual(self.held(self.plan(TEXT, now="another"))[0][0], "queued", "changed while the tick ran: next tick")

    def ledger(self, *made):
        self.gh.state_issue("Unstick", 88, [fx.comment(unstick.comment(("app", 1), "not_told", move, False, "issue", 0, request, fx.TICK_RUN, fields, None),
                                                       user=fx.ACTIONS_BOT, at=at, id=n) for n, (move, request, fields, at) in enumerate(made, 1)])

    def test_what_vector_left_to_a_person_is_not_offered_again_until_it_changes(self):
        then = TEXT.replace("last line", "final line")
        (card,) = self.plan(then)["unstick_queue"]
        fields = {"why": "It asks for the first line now.", "done_when": "", "title": "", **{key: card[key] for key in unstick.TASK_FIELDS}}
        self.ledger(("changed", "d" * 32, fields, fx.ago(hours=1)))
        p = self.plan(then)
        self.assertEqual(p["unstick_queue"], [])
        self.assertIn("It asks for the first line now", self.held(p)[0][1])
        self.gh.items["app"][0]["body"] = TEXT.replace("Read the", "Take the")
        self.assertEqual(len(self.plan(then)["unstick_queue"]), 1, "another text is another question")

    def test_twice_a_day_and_then_a_person(self):
        fields = {"why": "It says word for word what was last known of it.", "done_when": "", "title": ""}
        self.ledger(("same", "", fields, fx.ago(hours=5)))
        self.assertEqual(len(self.moves(self.plan(TEXT))), 1)
        self.ledger(("same", "", fields, fx.ago(hours=5)), ("same", "", fields, fx.ago(hours=3)))
        p = self.plan(TEXT)
        self.assertEqual(self.moves(p), [])
        self.assertIn("nobody was told of that either", self.held(p)[0][1])

    def test_the_label_the_engine_put_on_again_counts(self):
        fields = {"why": "It says word for word what was last known of it.", "done_when": "", "title": ""}
        self.gh.items["app"], self.gh.events = [], {}
        self.gh.add_issue("app", 1, user="stranger", labeled_at=fx.ago(minutes=20), actor=fx.BOT)
        policy = tu.pol()
        plan = lambda: planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True}, lead={"policy": policy, "autostart": True})  # noqa: E731
        self.assertEqual([w["kind"] for w in plan()["waiting"] if w["number"] == 1], ["untrusted"])
        self.ledger(("same", "", fields, fx.ago(minutes=21)))
        found = plan()
        self.assertIn("work", [a["type"] for a in found["actions"]], found["waiting"])


class Acted(unittest.TestCase):
    def test_same_puts_the_label_on_again_and_changed_only_says_so(self):
        import act
        from agentlib import task
        for move, change, did in (("same", "", ["comment", "remove_label", "add_labels"]), ("changed", "", ["comment"]), ("same", " And more.", []), ("changed", " And more.", [])):
            with self.subTest(move=move, change=change):
                actor, gh = tu.Acted().actor()
                item = dict(fx.issue(12, ("agent-ready",), user="stranger"), body=TEXT)
                gh.items["app"] = [item]
                fields = {"why": "Only a clearer word for the same thing.", "done_when": "", "title": "", "task_card": "app#12", "task_at": fx.ago(minutes=1),
                          "task_hash": task.read(gh, fx.cfg(), "app", item, NOW).fingerprint}
                item["body"] += change
                with mock.patch.object(act.runtime, "now", return_value=NOW):
                    actor.unstick(tu.Acted().move(move=move, klass="not_told", reset=False, fields=fields, labels=["agent-ready"], line=unstick.words(move, fields, writer="VECTOR")))
                self.assertEqual([entry[0] for entry in gh.log if entry[1] == "app"], did)
                self.assertEqual(len([entry for entry in gh.log if entry[1] == fx.CONTROL and entry[0] == "comment"]), 0 if change else 1)


class Tables(unittest.TestCase):
    def test_every_table_of_the_moves_knows_them(self):
        from agentlib import policy
        for move in ("same", "changed"):
            self.assertIn(move, policy.UNSTICK_MOVES)
            self.assertIn(move, sessions.UNSTICK_WHAT)
            self.assertIn(move, grants.ENDING_MOVES, "what a permission was given for is just what nobody was told of")
        self.assertIn("same", grants.MOVES_ON_ISSUE)
        self.assertIn("same", effectivescope.KEEPS_ACCEPTANCE)
        self.assertNotIn("changed", unstick.RESTARTS)
        self.assertFalse(unstick.counts_as_restart({"move": "same", "at": None}), "it never leaves the ticket with a drop alone")
        for klass in unstick.CLASSES:
            if klass != "not_told":
                self.assertFalse({"same", "changed"} & set(unstick.allowed(0, True, klass)), klass)


if __name__ == "__main__":
    unittest.main()
