"""A narrowing opens the closed files its words need (docs/security.md, "How
long VECTOR's grant holds"). It ends what VECTOR opened before it, so on
2026-12-24 control#5364, narrowed, was refused scripts/work.py twice before
VECTOR was asked for it again. No network."""

import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, NOW, FakeGitHub

import act
from agentlib import feed, grants, markers, planner, unstick, unstickplan

import test_unstick as tu

TITLE, BODY = "Keep the parser's last line", "The parser drops a file's last line."
TEXT = markers.task_hash(TITLE, BODY)
FILE, OTHER, THIRD = "tests/test_parser.py", "tests/test_lines.py", "tests/test_words.py"
WHY, DONE = "Only the last line, which the parser test has to say.", "The parser test fails for a file without a final newline."
STOP = "The agent says this cannot be done honestly as asked, and why:\n\n> The first and the last line need two different changes."
ago = lambda minutes: markers.iso(NOW - timedelta(minutes=minutes))  # noqa: E731
epoch = lambda minutes: markers.epoch_of(NOW - timedelta(minutes=minutes))  # noqa: E731


def ledger(text, at, number):
    return fx.comment(text, user=ACTIONS_BOT, at=at, id=number)


def granted(path=FILE, minutes=300, start=360, repo="app", **more):
    return ledger(grants.line(repo, 7, epoch(start), path, fx.TICK_RUN, "it needs it", "lead", task=TEXT, **more), ago(minutes), 100 + int(minutes))


def narrowed(minutes, files=(), run=fx.TICK_RUN, request="d" * 32, repo="app"):
    fields = {"why": WHY, "done_when": DONE, "title": "", "files": list(files), "task_card": f"{repo}#7", "task_hash": TEXT, "task_at": ago(minutes + 5)}
    return ledger(unstick.comment((repo, 7), "aged", "narrow", False, "issue", 0, request, run, fields, None), ago(minutes), 900 + int(minutes))


def label(minutes, who=BOT, event="labeled", name="agent-ready"):
    return dict(fx.labeled(name, at=ago(minutes), actor=who), event=event)


class Narrows(unittest.TestCase):
    def setUp(self):
        self.gh = gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_repo(fx.CONTROL)
        gh.trees = {"app": [FILE, OTHER, THIRD, "src/parser.py", "AGENTS.md", ".github/workflows/ci.yml"]}
        gh.add_issue("app", 7, labels=("agent-ready", "agent-blocked"))
        self.item = gh.items["app"][-1]
        self.item.update(title=TITLE, body=BODY)
        gh.events[("app", 7)] = [label(360, fx.OWNER)]
        gh.comment_map[("app", 7)] = [fx.comment(STOP, user=BOT, at=ago(60))]
        gh.state_issue("Grants", 81, [granted()])
        gh.state_issue("Unstick", 88, [])

    def plan(self, *requests, cfg=None):
        policy = tu.pol()
        return planner.build_plan(cfg or fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def offered(self):
        (entry,) = self.plan()["unstick_queue"]
        return entry

    def answer(self, *files, **changes):
        read = {key: self.offered()[key] for key in unstick.TASK_FIELDS}
        return tu.request("app#7", move="narrow", text=json.dumps({"why": WHY, "done_when": DONE, "title": "", **read, "files": list(files), **changes}))

    def carried_out(self, *files):
        """VECTOR's answer, planned and carried out: ([the ledgers' lines], what the ticket was told and labelled, in order)."""
        (move,) = [a for a in self.plan(self.answer(*files))["actions"] if a["type"] == "unstick"]
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        write.issue = lambda owner, name, number: dict(self.item)
        write.opt_comments = self.gh.opt_comments
        both = []
        for name, gh in (("ledger", control), ("ticket", write)):
            for call in ("comment", "add_labels"):
                real = getattr(gh, call)
                setattr(gh, call, lambda *args, _n=name, _c=call, _r=real, **kw: (both.append((_n, _c, args[-1])), _r(*args, **kw))[1])
        with mock.patch.object(act.runtime, "now", return_value=NOW), mock.patch.dict("os.environ", {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            act.Actor(fx.cfg(), write, control, "main").run({"actions": [move]})
        return [text for name, _call, text in both if name == "ledger"], both

    def after(self, *lines, minutes=10, events=None):
        """The next tick, with these ledger lines written `minutes` ago and the label put on a second or more after them."""
        lines = [text.replace(markers.iso(NOW), ago(minutes + 5)) for text in lines]            # what VECTOR read, read before it answered
        opened = [text for text in lines if "agent-grant " in text]
        self.gh.state_issue("Grants", 81, [granted(), *(ledger(text, ago(minutes + 0.05), 500 + n) for n, text in enumerate(opened))])
        self.gh.state_issue("Unstick", 88, [ledger(text, ago(minutes + 0.05), 700) for text in lines if "agent-unstick " in text])
        self.item["labels"] = [{"name": "agent-ready"}]
        self.gh.events[("app", 7)] = [label(360, fx.OWNER), label(minutes, event="unlabeled"), label(minutes)] + list(events or ())
        self.last = p = self.plan()
        return ([(a["path"], a["by"], a["since"]) for a in p["actions"] if a["type"] == "grant"], [w["kind"] for w in p["waiting"] if w.get("number") == 7],
                [a["issue"] for a in p["actions"] if a["type"] == "work"])

    # ---- what VECTOR is shown

    def test_the_card_names_what_was_open_what_the_stop_asks_for_and_what_the_text_names(self):
        self.assertEqual(self.offered()["files"], [FILE])
        self.item["body"] = f"{BODY} {OTHER} says so."
        self.gh.comment_map[("app", 7)] = [fx.comment(f"{STOP}\n>\n> agent-may-edit: {THIRD}", user=BOT, at=ago(60))]
        self.assertEqual(self.offered()["files"], [THIRD, FILE, OTHER])

    def test_never_one_vector_may_not_open(self):
        self.item["body"] = f"{BODY} AGENTS.md and .github/workflows/ci.yml say so, and src/parser.py, and tests/test_gone.py."
        self.assertEqual(self.offered()["files"], [FILE])
        for line in (FILE, FILE.rsplit("/", 1)[0] + "/*"):
            self.gh.opt_comments[("app", 7)] = [fx.opt_comment(f"agent-may-not-edit: {line}")]
            self.assertNotIn("files", self.offered(), "a person took it back")

    def test_never_on_a_text_vector_does_not_read_whole(self):
        self.item["body"] = BODY + " The last one." * 200
        self.assertEqual(self.offered()["text"], self.item["body"], "with files to open it is shown whole")
        self.item["body"] = BODY + "x" * unstickplan.OPEN_TEXT
        self.assertNotIn("files", self.offered())

    def test_the_card_says_when_it_does_not_list_them_all(self):
        self.item["body"] = f"{BODY} {THIRD} and {OTHER} say so."
        self.assertNotIn("not listed here", self.offered()["stop"])
        with mock.patch.object(unstickplan, "FILES_SHOWN", 1):
            entry = self.offered()
        self.assertEqual(entry["files"], [FILE])
        self.assertIn("that are not listed here, so no narrow opens them: 2, the first ", entry["stop"])
        self.assertLessEqual(len(entry["stop"]), unstick.STOP_CHARS)

    def test_the_feed_carries_them(self):
        f = feed._Feed.__new__(feed._Feed)
        f.now, f.plan = NOW, self.plan()
        (entry,) = f.for_unstick()
        self.assertEqual(entry["files"], [FILE])
        # The feed names each field it passes on. One it does not know is lost without a word: `leftovers` from 22 to 26
        # December 2026, and `why_chars` on its first day.
        self.assertEqual(set(f.plan["unstick_queue"][0]) - set(entry), set(), "a field of the queue the lead never gets")
        self.assertEqual((entry["leftovers"], entry["why_chars"]), (True, unstick.REASON_CHARS))

    # ---- what comes of its answer

    def test_the_file_is_open_for_the_start_the_narrowing_makes(self):
        lines, both = self.carried_out(FILE)
        self.assertEqual(["agent-unstick " in lines[0], "agent-grant " in lines[1]], [True, True], "the narrowing first: it ends what was open before it")
        self.assertIn(f"path={FILE} run={fx.TICK_RUN} by=lead task={TEXT} narrowing={'d' * 32} -->", lines[1])
        self.assertLess(both.index(("ledger", "comment", lines[1])), next(i for i, step in enumerate(both) if step[1] == "add_labels"), "and the label after both")
        self.assertIn(f"It starts again on that, with `{FILE}` open for it.", " ".join(str(text) for name, _call, text in both if name == "ticket"))
        self.assertEqual(self.after(*lines), ([(FILE, "lead", epoch(10.05))], [], [7]))

    def test_the_run_itself_finds_it_open(self):
        first = narrowed(10, [FILE])
        again = fx.register(1_002_078, "work.yml", "a work run", event="workflow_dispatch", created=ago(12))
        for narrow, opened, why in (([first], [FILE], "the narrowing it came with is in force"),
                                    ([first, narrowed(8, [FILE], request="e" * 32)], [], "another narrowing ends it, whatever it names"),
                                    ([first, narrowed(8, [FILE])], [], "and so does the same answer carried out again"),
                                    ([dict(first, updated_at=ago(5))], [], "its line was edited: the ticket goes by its words from before"),
                                    ([dict(first, user={"login": "mallory"})], [], "its line is nobody's"), ([], [], "or gone"),
                                    ([narrowed(10, [OTHER])], [], "it names another file"), ([narrowed(10, [FILE], run=again)], [], "or no tick wrote it")):
            self.assertEqual(self.found(*narrow), opened, why)

    def found(self, *narrow, path=FILE, repo="app"):
        self.gh.state_issue("Grants", 81, [granted(path, minutes=9, start=10, since=epoch(10), narrowing="d" * 32, repo=repo)])
        self.gh.state_issue("Unstick", 88, list(narrow))
        return [g["path"] for g in grants.trusted(self.gh, fx.cfg(), repo, 7, epoch(10), NOW, text=TEXT, history=lambda: [])]

    def test_a_file_a_person_lands_is_never_opened_with_a_narrowing(self):
        """Who may approve, money, the settings: VECTOR opens one only as a decision of its own. Asked at the card, by Act and at the start."""
        repo = fx.CONTROL
        self.gh.trees[repo] = shut = ["scripts/agentlib/approvals.py", "tests/test_approvals.py", "scripts/review.py", "business.yml", "policy.yml",
                                      ".github/workflows/ci.yml", ".github/CODEOWNERS", "AGENTS.md", "prompts/house-rules.md", "scripts/agentlib/moneylimits.py"]
        self.gh.trees[repo] = [*shut, "scripts/work.py", FILE]
        for path in shut:
            self.assertTrue(grants.narrow_opens(path, repo, repo), path)
            self.assertEqual(self.found(narrowed(10, [path], repo=repo), path=path, repo=repo), [], path)
        for path in ("scripts/work.py", FILE):
            self.assertEqual(grants.narrow_opens(path, repo, repo), "")
            self.assertEqual(self.found(narrowed(10, [path], repo=repo), path=path, repo=repo), [path])
        self.assertEqual(grants.grantable("scripts/agentlib/approvals.py", repo, repo, "lead"), "", "by itself, as before: a ghost writes it, a person lands it")
        planned = planner._Planner.__new__(planner._Planner)
        planned.cfg, planned.gh, planned.grant_lines = fx.gated_cfg(), self.gh, []
        with mock.patch.object(planner._Planner, "stop_files", return_value=[]), mock.patch.object(planner._Planner, "on_default", lambda _s, _r, path: path in self.gh.trees[repo]):
            item = dict(self.item, body=" and ".join(f"`{path}`" for path in self.gh.trees[repo]))
            self.assertEqual(planned.may_open(repo, 7, item, item["body"], None), ["scripts/work.py", FILE])
        act_ = act.Actor(fx.cfg(), self.gh, self.gh, "main")
        with mock.patch.object(act.runtime, "now", return_value=NOW), self.assertRaisesRegex(act.NotAsRead, "with a narrowing"):
            act_.still_as_read(repo, 7, {"task_card": f"{repo}#7", "task_hash": TEXT, "task_at": markers.iso(NOW)}, files=["policy.yml"])

    def test_the_tick_does_not_write_such_a_file_again_for_the_start_either(self):
        repo = fx.CONTROL
        for path, opened in (("scripts/work.py", ["scripts/work.py"]), ("scripts/review.py", []), ("policy.yml", [])):
            self.setUp()
            self.gh.items["app"].clear()
            self.gh.trees[repo] = [path]
            self.gh.add_issue(repo, 7, labels=("agent-ready",))
            self.gh.items[repo][-1].update(title=TITLE, body=BODY)
            self.gh.events[(repo, 7)] = [label(360, fx.OWNER), label(10, event="unlabeled"), label(10)]
            self.gh.state_issue("Grants", 81, [granted(path, minutes=10.05, start=10.05, narrowing="d" * 32, repo=repo)])
            self.gh.state_issue("Unstick", 88, [narrowed(10.05, [path], repo=repo)])
            p = self.plan(cfg=fx.gated_cfg())
            self.assertEqual([a["path"] for a in p["actions"] if a["type"] == "grant"], opened, path)

    def test_it_lives_over_the_systems_own_restart_as_any_other(self):
        lines, _both = self.carried_out(FILE)
        again = unstick.comment(("app", 7), "starts", "again", False, "issue", 0, "", fx.TICK_RUN, {"why": "One more try.", "done_when": "", "title": ""}, None)
        self.after(*lines, minutes=30)
        self.gh.comment_map[(fx.CONTROL, 88)].append(ledger(again, ago(10.05), 701))
        self.gh.events[("app", 7)] += [label(10, event="unlabeled"), label(10)]
        (line,) = [a for a in self.plan()["actions"] if a["type"] == "grant"]
        self.assertEqual((line["path"], line["epoch"], line["since"], line["narrowing"]), (FILE, epoch(10), epoch(30.05), "d" * 32))

    def test_a_ledger_that_tells_parts_of_a_second(self):
        """The store does, and a permission's first moment is kept in whole seconds."""
        (g,) = grants.lines([granted(minutes=9, start=10, since=epoch(10), narrowing="d" * 32)], ACTIONS_BOT)
        (m,) = unstick.lines([narrowed(9, [FILE])], ACTIONS_BOT)
        self.assertEqual(grants.over(g, NOW, TEXT, [dict(m, at=g["since"] + timedelta(milliseconds=300))]), "")
        self.assertIn("narrowed", grants.over(g, NOW, TEXT, [m, dict(m, at=g["since"] + timedelta(seconds=1))]))

    def test_without_a_word_on_files_every_narrowing_ends_them(self):
        lines, _both = self.carried_out()
        self.assertEqual(len(lines), 1)
        self.assertEqual(self.after(*lines), ([], [], [7]))

    def test_another_file_than_the_one_it_named_is_not_open(self):
        lines, _both = self.carried_out(FILE)
        other = [lines[0], lines[1].replace(FILE, OTHER)]
        self.assertEqual(self.after(*other)[0], [], "the grant is the narrowing's own only for a file on its line")
        run = [lines[0], lines[1].replace(f"run={fx.TICK_RUN}", f"run={fx.register(1_002_077, 'tick.yml', 'tick', event='schedule', created=ago(12))}")]
        self.assertEqual(self.after(*run)[0], [], "and only one its own tick wrote")

    def test_what_ends_any_permission_ends_this_one(self):
        lines, _both = self.carried_out(FILE)
        for event in (label(5, fx.OWNER, "unlabeled"), {"event": "closed", "actor": {"login": BOT}, "created_at": ago(5)}):
            opened, waits, started = self.after(*lines, events=[event, label(4)])
            self.assertEqual((opened, waits, started), ([], ["needs-file"], []), (event, self.last["waiting"]))

    def test_a_file_the_card_did_not_offer_is_left_out(self):
        p = self.plan(self.answer(OTHER, FILE))
        (move,) = [a for a in p["actions"] if a["type"] == "unstick"]
        self.assertEqual(move["fields"]["files"], [FILE])
        self.assertIn(f"the lead's narrow names {OTHER}", " ".join(p["warnings"]))
        for bad in ([FILE] * 2 + [OTHER, THIRD], "x", ["a b"], [7]):
            self.assertIsNone(unstick.files_of(bad))
            p = self.plan(self.answer(files=bad))
            self.assertEqual([a for a in p["actions"] if a["type"] == "unstick"], [], bad)

    def test_a_narrowing_that_only_reviews_an_open_pull_request_opens_nothing(self):
        """No writer starts on it (scopereconcile.py)."""
        request, receipt = self.answer(FILE), mock.Mock(document=lambda: {"pr": 40})
        with mock.patch.object(planner._Planner, "same_head_anchor", return_value=(mock.Mock(pr=40, head="a" * 40), None)), \
                mock.patch.object(planner._Planner, "no_review_left", return_value=""), \
                mock.patch.object(unstickplan.scopereconcile, "make", return_value=receipt), mock.patch.object(unstickplan.scopereconcile, "validate"):
            (move,) = [a for a in self.plan(request)["actions"] if a["type"] == "unstick"]
        self.assertEqual(("reconcile" in move["fields"], "files" in move["fields"]), (True, False))

    def test_a_person_who_takes_it_back_meanwhile_is_heard(self):
        (move,) = [a for a in self.plan(self.answer(FILE))["actions"] if a["type"] == "unstick"]
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        write.issue = lambda owner, name, number: dict(self.item)
        write.opt_comments[("app", 7)] = [fx.opt_comment(f"agent-may-not-edit: {FILE}")]
        with mock.patch.object(act.runtime, "now", return_value=NOW):
            act.Actor(fx.cfg(), write, control, "main").run({"actions": [move]})
        self.assertEqual((control.did("comment"), write.did("add_labels")), ([], []), "nothing is narrowed on words that need it")

    def test_the_words_name_each_file(self):
        said = [unstick.words("narrow", {"why": WHY, "done_when": DONE, "files": files}) for files in ([], ["a"], ["a", "b"], ["a", "b", "c"])]
        self.assertEqual([text.split("It starts again on that")[1] for text in said], [".", ", with `a` open for it.", ", with `a` and `b` open for it.",
                                                                                       ", with `a`, `b` and `c` open for it."])


if __name__ == "__main__":
    unittest.main()
