"""The ghosts' work as conversation in the line channels (agentlib/workposts.py,
docs/sessions.md "Work in the channels"): each step of a ticket a post as
the ghost that did it, the reviewer's findings to the writer, VECTOR's moves
and the ladder's hand-offs, messages and consults between ghosts, the run's
pictures, the daily status in General, the cards' edges; only what is
recent, each keyed by its record, and why a card waits in the same classes as
the Ready tickets line (agentlib/held.py)."""
import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # (puts scripts/ on the path)
from agentlib import config, held, sessions, workposts

NOW = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
ITEM = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
LINE = "6f1c2a9e-8b7d-4c5f-9e3a-2b1c0d9e8f7a"


class Roster:
    lead = "vector"
    names = {"fandroid": "FANDROID", "koschei": "KOSCHEI", "redline": "REDLINE", "vector": "VECTOR"}

    def known(self, ghost):
        return ghost in self.names

    def callsign(self, ghost):
        return self.names.get(ghost, "")


def ctx():
    return sessions.Context("example-co", "example-org", "agents", "https://github.com", {"app": 42}, plane={("app", 8): ITEM},
                            titles={("app", 7): "Fix the parser on empty input", ("app", 8): "Site copy"})


def at(minutes=20):
    return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def event(kind, payload, issue=7, key="1/2", minutes=20):
    return {"type": kind, "session": {"anchor": f"github:42#{issue}"}, "occurred_at": at(minutes), "source": {"key": key},
            "payload": {"repo": "app", "issue": issue, **payload}}


class WorkPosts(unittest.TestCase):
    def posts(self, events=(), plan=None, writers=None):
        context = ctx()
        modules, repo_line = workposts.lines_of(context, list(events))
        return workposts.posts_of(context, list(events), plan or {}, Roster(), {"github:42#7": "fandroid", "github:42#8": "fandroid"}
                                  if writers is None else writers, NOW, modules, repo_line)

    def test_a_tickets_steps_as_its_ghost_with_links(self):
        out = self.posts([
            event("attempt.started", {"workflow": "work", "mode": "new", "number": 1}, key="a"),
            event("contract.recorded", {"kind": "original", "done_means": "The parser takes an empty file and says so. More words."}, key="b"),
            event("pr.opened", {"pr": 9, "title": "Parser: handle empty input"}, key="c"),
            event("attempt.started", {"workflow": "review", "pr": 9, "sha": "abcdef1234567890"}, key="d"),
            event("pr.merged", {"pr": 9}, key="e")])
        (handed, *out) = out
        self.assertEqual((handed["kind"], handed["by"], handed["to"], handed["thread"]),
                         ("ruling", {"kind": "vector"}, {"kind": "ghost", "ghost": "fandroid"}, "app#7"),
                         "the lead hands the ticket to its ghost in the open, first, in the ticket's thread")
        self.assertEqual(handed["text"], "@FANDROID app#7 is yours. Fix the parser on empty input.")
        self.assertEqual([p["kind"] for p in out], ["started", "plan", "pr", "step", "merged"])
        self.assertEqual(out[0]["text"], "Starting on app#7: Fix the parser on empty input.")
        self.assertEqual(out[1]["text"], "My plan for app#7: done means The parser takes an empty file and says so.")
        self.assertEqual(out[3]["text"], "Pushed abcdef1 to PR #9; the reviewers are on it.")
        self.assertTrue(all(p["by"] == {"kind": "ghost", "ghost": "fandroid"} and p["thread"] == "app#7" for p in out))
        self.assertEqual(out[2]["links"], [{"kind": "ticket", "href": "https://github.com/example-org/app/issues/7", "title": "app#7"},
                                           {"kind": "pr", "href": "https://github.com/example-org/app/pull/9", "title": "PR #9"}])
        self.assertEqual(out[2]["pr"], {"number": 9, "url": "https://github.com/example-org/app/pull/9"})
        self.assertEqual(out[0]["anchor"], "github:42#7")
        self.assertEqual(len({p["key"] for p in [handed, *out]}), 6, "each its own key")
        self.assertEqual([p["key"] for p in self.posts([event("attempt.started", {"workflow": "work", "mode": "new", "number": 1}, key="a")])],
                         [handed["key"], out[0]["key"]], "the same record is the same key every tick")
        again = self.posts([event("attempt.started", {"workflow": "work", "mode": "new", "number": 2}, key="f")])
        self.assertEqual([p["kind"] for p in again], ["started"], "a second start is not handed out again")

    def test_the_lead_names_the_specialists_job_when_it_hands_out(self):
        class Cast(Roster):
            ghosts = {"fandroid": {"job": "Designer"}}

        context = ctx()
        events = [event("attempt.started", {"workflow": "work", "mode": "new", "number": 1}, key="a")]
        modules, repo_line = workposts.lines_of(context, events)
        handed = workposts.posts_of(context, events, {}, Cast(), {"github:42#7": "fandroid"}, NOW, modules, repo_line)[0]
        self.assertEqual(handed["text"], "@FANDROID app#7 is yours: it's a Designer job. Fix the parser on empty input.")
        Cast.ghosts = {"fandroid": {"job": "Ops"}}
        handed = workposts.posts_of(context, events, {}, Cast(), {"github:42#7": "fandroid"}, NOW, modules, repo_line)[0]
        self.assertEqual(handed["text"], "@FANDROID app#7 is yours: it's an Ops job. Fix the parser on empty input.")
        later = NOW + timedelta(minutes=workposts.HAND_OUT_MINUTES + 30)
        late = workposts.posts_of(context, events, {}, Cast(), {"github:42#7": "fandroid"}, later, modules, repo_line)
        self.assertEqual([p["kind"] for p in late], ["started"], "an old start is told, never handed out as new")
        for mode, workflow in (("new", "work"), ("fix", "work"), ("restart", "work"), ("review", "review")):
            start = event("attempt.started", {"workflow": workflow, "mode": mode, "number": 1, "pr": 9, "sha": "abcdef1234567890"}, key="a")
            days_late = workposts.posts_of(context, [start], {}, Cast(), {"github:42#7": "fandroid"},
                                           NOW + timedelta(hours=workposts.START_NEWS_HOURS, minutes=10), modules, repo_line)
            self.assertEqual(days_late, [], "a start heard of hours late is on its card, and no post says it")

    def test_the_planner_the_plan_reviewer_and_the_verifier_speak_in_the_thread(self):
        class Cast(Roster):
            names = {**Roster.names, "planner": "Planner · Owen", "plan_reviewer": "Plan Reviewer · Lena", "verifier": "Verifier · Vera"}

            def for_role(self, role):
                return role if role in self.names else None

        context = ctx()
        reviews = [{"key": "plan/app/7/e1", "repo": "app", "issue": 7, "at": NOW.isoformat(), "done_when": "The parser takes an empty file. More.",
                    "verdict": "disagree", "reason": "It never says what an empty file returns. More words."}]
        shipping = [{"repo": "app", "issue": 7, "pr": 9, "step": "live", "check": "passed", "why": "merged into main", "merged_at": NOW.isoformat()},
                    {"repo": "app", "issue": 8, "pr": 10, "step": "check", "check": "failed", "why": "the site still shows the old copy",
                     "merged_at": NOW.isoformat()},
                    {"repo": "app", "issue": 7, "pr": 3, "step": "live", "check": "passed", "merged_at": "2026-11-01T00:00:00Z"}]
        out = workposts.posts_of(context, [], {"plan_reviews": reviews}, Cast(), {context.anchor("app", 7): "fandroid", context.anchor("app", 8): "fandroid"}, NOW,
                                 {}, {}, feed={"shipping": shipping})
        said = [(p["by"].get("ghost"), p["kind"], p["text"]) for p in out]
        self.assertEqual(said, [
            ("planner", "plan", "The plan for app#7 before its first start: done means The parser takes an empty file."),
            ("plan_reviewer", "review", "@Planner · Owen the plan has a gap for app#7: It never says what an empty file returns."),
            ("verifier", "closed", "@FANDROID app#7 is live (merged into main) and its Done when holds there. Done."),
            ("verifier", "note", "@FANDROID app#8 is live, but its Done when does not hold yet: the site still shows the old copy. It stays open until it does.")])
        self.assertEqual(out[2]["to"], {"kind": "ghost", "ghost": "fandroid"})

    def test_the_reviewers_findings_go_to_the_writer_by_name(self):
        points = [{"status": "new", "severity": "should", "plain": "The docs do not say it."},
                  {"status": "new", "severity": "blocking", "plain": "An empty file still crashes. Here is why."},
                  {"status": "fixed", "severity": "blocking", "plain": "Old one."}]
        (post,) = self.posts([event("review.verdict", {"reviewer": "gate", "ghost": "koschei", "verdict": "request_changes", "pr": 9, "points": points})])
        self.assertEqual((post["kind"], post["by"], post["to"]), ("review", {"kind": "ghost", "ghost": "koschei"}, {"kind": "ghost", "ghost": "fandroid"}))
        self.assertEqual(post["text"], "@FANDROID 2 findings on PR #9: 1) An empty file still crashes. 2) The docs do not say it.")
        (post,) = self.posts([event("review.verdict", {"reviewer": "gate", "ghost": "koschei", "verdict": "approve", "risk": "low", "pr": 9})])
        self.assertEqual(post["text"], "@FANDROID approved PR #9, low risk.")
        self.assertEqual(self.posts([event("review.verdict", {"reviewer": "gate", "verdict": "approve", "pr": 9})]), [], "no reviewer known: no post")

    def test_a_fix_round_answers_the_reviewer_who_sent_it_back(self):
        # Ghost to ghost in the ticket's thread (docs/ghosts.md, "In the channels"): the writer answers the reviewer by name.
        out = self.posts([event("review.verdict", {"reviewer": "gate", "ghost": "koschei", "verdict": "request_changes", "pr": 9}, key="v"),
                          event("attempt.started", {"workflow": "work", "mode": "fix", "number": 2}, key="f", minutes=10)])
        fix = out[-1]
        self.assertEqual((fix["kind"], fix["by"], fix["to"]), ("fixing", {"kind": "ghost", "ghost": "fandroid"}, {"kind": "ghost", "ghost": "koschei"}))
        self.assertEqual(fix["text"], "@KOSCHEI Back on app#7: fixing what the review found.")

        class Seats(Roster):
            def review(self, tenant, anchor, author=None):
                return {"gate": {"id": "redline"}, "second": None}

        context = ctx()
        (alone,) = workposts.posts_of(context, [event("attempt.started", {"workflow": "work", "mode": "fix", "number": 2}, key="f")], {}, Seats(),
                                      {"github:42#7": "fandroid"}, NOW)
        self.assertEqual((alone["to"], alone["text"]), ({"kind": "ghost", "ghost": "redline"}, "@REDLINE Back on app#7: fixing what the review found."),
                         "no verdict in this batch: the gate seat's ghost")

    def test_a_post_shows_the_work_and_links_where_it_is(self):
        # The owner, 2026-12-15: the diff in short with a link to the whole of it, the ticket in its tracker, the
        # forge branch (for its readers only), and a hand-off says where the work is, what is done and what is left.
        context = ctx()
        context.trackers = {("app", 7): {"kind": "plane", "ref": "ACME-7", "url": "https://plane.example.com/acme/browse/ACME-7/"}}
        context.forge_web, context.forge_readers = "https://forge.example.com", "owners"
        summary = {"totals": {"files": 4, "added": 120, "removed": 30}, "truncated": False,
                   "files": [{"path": "scripts/a.py", "status": "modified", "added": 80, "removed": 10},
                             {"path": "tests/test_a.py", "status": "added", "added": 30, "removed": 0},
                             {"path": "docs/a.md", "status": "modified", "added": 10, "removed": 15},
                             {"path": "README.md", "status": "modified", "added": 0, "removed": 5}]}
        events = [event("pr.opened", {"pr": 9, "title": "Parser: handle empty input", "diff_summary": summary}, key="c"),
                  event("review.verdict", {"reviewer": "gate", "ghost": "koschei", "verdict": "approve", "risk": "low", "pr": 9, "round": 2,
                                           "sha": "d" * 40, "diff_summary": {"totals": {"files": 1, "added": 3, "removed": 1},
                                                                             "files": [{"path": "scripts/a.py", "added": 3, "removed": 1}]}}, key="v")]
        plan = {"handoff_notes": [{"repo": "app", "issue": 7, "run": 9, "at": at(5), "forge": "agent/issue-7", "head": "e" * 40, "stop": "cap",
                                   "work": "the parser takes empty input", "next": "the docs"}]}
        out = workposts.posts_of(context, events, plan, Roster(), {"github:42#7": "fandroid"}, NOW)
        opened, verdict, handoff = out
        self.assertEqual(opened["text"], "Opened PR #9: Parser: handle empty input. 4 files, +120 \u2212" "30: a.py (+80 \u221210), test_a.py (+30), "
                                         "a.md (+10 \u221215).")
        kinds = [link["kind"] for link in opened["links"]]
        self.assertEqual(kinds, ["ticket", "tracker", "pr", "diff", "forge"])
        self.assertEqual(opened["links"][1], {"kind": "tracker", "href": "https://plane.example.com/acme/browse/ACME-7/", "title": "ACME-7"})
        self.assertEqual(opened["links"][3]["href"], "https://github.com/example-org/app/pull/9/files")
        self.assertEqual(opened["links"][4], {"kind": "forge", "href": "https://forge.example.com/example-org/app/src/branch/agent/issue-7",
                                              "title": "agent/issue-7 on the lab forge", "audience": "owners"})
        self.assertEqual(verdict["text"], "@FANDROID approved PR #9, low risk. This round: 1 file, +3 \u22121: a.py (+3 \u22121).")
        self.assertIn({"kind": "diff", "href": "https://github.com/example-org/app/commit/" + "d" * 40, "title": "What round 2 changed"}, verdict["links"])
        self.assertEqual(handoff["text"], "Handing off app#7: stopped (at my time, turn or token limit); my work is on the lab forge's `agent/issue-7` "
                                          "(eeeeeee), not reviewed yet; the next attempt starts from it. Done: the parser takes empty input Left: the docs")
        self.assertIn({"kind": "forge", "href": "https://forge.example.com/example-org-work/app/src/branch/agent/issue-7",
                       "title": "agent/issue-7 on the lab forge", "audience": "owners"}, handoff["links"])
        # Without a forge in business.yml: no forge link anywhere.
        plain = workposts.posts_of(ctx(), events, plan, Roster(), {"github:42#7": "fandroid"}, NOW)
        self.assertFalse([link for post in plain for link in post["links"] if link["kind"] in ("forge", "tracker")])

    def test_the_forge_in_business_yml(self):
        self.assertEqual((config.parse(fx.BUSINESS).sessions_forge_web, config.parse(fx.BUSINESS).sessions_forge_readers), ("", "owners"))
        found = config.parse(fx.BUSINESS + "sessions:\n  forge:\n    web: https://forge.example.com/\n    readers: members\n")
        self.assertEqual((found.sessions_forge_web, found.sessions_forge_readers), ("https://forge.example.com", "members"))
        for bad in ("web: http://forge.example.com", "web: https://forge.example.com/x", "readers: everyone", "port: 3000"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(fx.BUSINESS + f"sessions:\n  forge:\n    {bad}\n")

    def test_old_records_and_unknown_tickets_post_nothing(self):
        self.assertEqual(self.posts([event("pr.opened", {"pr": 9}, minutes=60 * workposts.WINDOW_HOURS + 5)]), [])
        self.assertEqual(self.posts([{**event("pr.opened", {"pr": 9}), "payload": {"repo": "elsewhere", "issue": 3, "pr": 9}}]), [])

    def test_stuck_says_who_has_it_and_the_line_comes_from_the_tracker(self):
        tracker = {"type": "tracker.item", "payload": {"item": ITEM, "modules": [LINE]}}
        stuck = event("state.changed", {"lane": "needs_you", "plain": "Reviewed and sent back 2 times.",
                                        "held": {"class": "stuck", "words": "stuck", "who": "vector"}}, issue=8, key="s")
        (post,) = self.posts([tracker, stuck])
        self.assertEqual(post["text"], "Stuck on app#8: Reviewed and sent back 2 times. (VECTOR has it now).")
        self.assertEqual((post["line"], post["item"], post["to"]), (LINE, ITEM, {"kind": "vector"}))
        # A ticket of the same repository with no tracker item: the line most of its tickets are on.
        (post,) = self.posts([tracker, event("pr.opened", {"pr": 9}, key="p")])
        self.assertEqual(post["line"], LINE)
        self.assertNotIn("item", post)

    def test_the_ladder_and_vectors_moves_read_as_a_conversation(self):
        plan = {"unstick_lines": [
            {"card": "app#7", "move": "again", "why": "the reviewer turned it down twice.", "run": 1, "at": at(), "request": ""},
            {"card": "app#7", "move": "writer", "writer": "gpt", "why": "Claude tried and stopped: the empty case.", "run": 2, "at": at(), "request": ""},
            {"card": "app#7", "move": "narrow", "why": "Only the parser; the docs are their own ticket.", "run": 3, "at": at(), "request": "abc"},
            {"card": "app#7", "move": "builder", "why": "", "run": 4, "at": at(), "request": ""}]}
        out = self.posts(plan=plan)
        self.assertEqual([(p["kind"], p["by"]) for p in out], [("handoff", {"kind": "ghost", "ghost": "fandroid"}),
                                                              ("handoff", {"kind": "ghost", "ghost": "fandroid"}),
                                                              ("ruling", {"kind": "vector"}), ("handoff", {"kind": "vector"})])
        self.assertIn("Handing app#7 to the GPT writer with my notes", out[1]["text"])
        self.assertEqual(out[2]["text"], "@FANDROID I narrowed app#7: Only the parser; the docs are their own ticket.")
        self.assertEqual(out[2]["to"], {"kind": "ghost", "ghost": "fandroid"})

    def test_a_hand_off_to_another_family_is_one_ghost_to_another(self):
        plan = {"unstick_lines": [{"card": "app#7", "move": "writer", "writer": "gpt", "ghost": "redline", "from_ghost": "fandroid",
                                   "why": "Claude tried and stopped: the empty case.", "run": 2, "at": at(), "request": ""}]}
        (post,) = self.posts(plan=plan)
        self.assertEqual((post["by"], post["to"]), ({"kind": "ghost", "ghost": "fandroid"}, {"kind": "ghost", "ghost": "redline"}))
        self.assertEqual(post["text"], "@REDLINE, handing you app#7 (GPT takes the branch): Claude tried and stopped: the empty case. (rung 2 of 4)")
        # From then on the ticket's posts are the new ghost's.
        writers = workposts.writers_of([
            {"type": "ghost.assigned", "session": {"anchor": "github:42#7"}, "payload": {"id": "fandroid", "assigned_by": "rotation"}},
            {"type": "ghost.assigned", "session": {"anchor": "github:42#7"}, "payload": {"id": "redline", "assigned_by": "handoff", "from": "fandroid"}},
            {"type": "ghost.assigned", "session": {"anchor": "github:42#7"}, "payload": {"id": "koschei", "assigned_by": "registry", "seat": "gate"}}])
        self.assertEqual(writers, {"github:42#7": "redline"})

    def test_refused_work_kept_is_handed_on_in_the_thread_with_what_is_still_open(self):
        head = "c" * 40
        plan = {"kept_lines": [{"repo": "app", "issue": 7, "attempt": 2, "run": 55, "head": head, "converging": False, "at": at(),
                                "open": ["Stand-in more generous than the real thing: the fake accepts an empty key. More words.",
                                         "Done when not met: the empty file still fails."]},
                               {"repo": "app", "issue": 7, "attempt": 1, "run": 50, "head": head, "converging": False, "at": at(60 * 24)}]}
        (post,) = self.posts(plan=plan)
        self.assertEqual((post["kind"], post["by"]), ("handoff", {"kind": "ghost", "ghost": "fandroid"}))
        self.assertEqual(post["text"], "Handing app#7 on: my commits are kept at ccccccc. The reviewer still asks: 1) Stand-in more generous than the "
                                       "real thing: the fake accepts an empty key. 2) Done when not met: the empty file still fails. The next attempt "
                                       "carries them on as a fix round and answers these first, instead of starting over.")

    def test_a_message_between_ghosts_in_the_open(self):
        plan = {"ghost_messages": [{"key": "msg/77/1", "from": "redline", "to": "fandroid", "about": "app#7", "target": "app#7", "kind": "handoff",
                                    "text": "The tokenizer change lands first.", "at": at()}]}
        (post,) = self.posts(plan=plan)
        self.assertEqual(post["text"], "@FANDROID (a hand-over) The tokenizer change lands first.")
        self.assertEqual((post["by"], post["to"]), ({"kind": "ghost", "ghost": "redline"}, {"kind": "ghost", "ghost": "fandroid"}))

    def test_the_same_ghost_on_both_tickets_is_told_apart_by_its_work(self):
        # 2026-12-17: Builder to Builder is the usual case, and read as Max talking to himself.
        message = {"key": "msg/77/2", "from": "redline", "to": "redline", "about": "app#7", "target": "app#7", "kind": "question",
                   "text": "Is the reader final?", "from_anchor": ctx().anchor("app", 8), "at": at()}
        (post,) = self.posts(plan={"ghost_messages": [message]})
        self.assertEqual(post["text"], "REDLINE, on Site copy, asks REDLINE, on Fix the parser on empty input: Is the reader final?")
        self.assertNotIn("to", {k for k, v in post.items() if v})

    def test_the_runs_pictures_before_and_after_in_one_post(self):
        pictures = [event("artifact.recorded", {"run_id": 5, "key": f"example-co/5-1/{name}.png", "name": f"{name}.png", "kind": "render", "state": name,
                                                "caption": f"The page {name}"}, key=f"m{name}") for name in ("after", "before")]
        (post,) = self.posts(pictures)
        self.assertEqual(post["text"], "Before and after: The page before; The page after.")
        self.assertEqual([r["state"] for r in post["renders"]], ["before", "after"])

    def test_the_daily_status_in_general(self):
        feed = {"recent": [{"repo": "app", "issue": 7, "outcome": "merged", "at": at()}], "working": [{"repo": "app", "issue": 8, "pr": 10}],
                "waiting": [], "needs_person": [{"repo": "app", "issue": 9, "kind": "stuck"}, {"repo": "app", "issue": 11, "kind": "blocked",
                                                                                               "triage_lane": "owner", "title": "Pick a price"}]}
        plan = {"ready_held": {"line": "3 ready, 1 started this tick."}}
        post = workposts.status_post(ctx(), plan, feed, NOW, "America/Los_Angeles", "Example Co")
        self.assertEqual((post["key"], post["thread"], post["by"], post["kind"]), ("status-20261202", "status#20261202", {"kind": "vector"}, "status"))
        self.assertEqual(post["text"].split("\n"), ["Daily status for Example Co, Wed Dec 2.", "Moved: 1 merged (app#7), 1 at work, 1 pull request open.",
                                                    "Stuck: 1: app#9 (VECTOR has it now).", "Needs a founder: 1: app#11 Pick a price.",
                                                    "Ready tickets: 3 ready, 1 started this tick."])
        self.assertIsNone(workposts.status_post(ctx(), plan, feed, NOW.replace(hour=12), "America/Los_Angeles", "Example Co"), "before 08:00 there")

    def test_the_daily_status_names_each_pull_request_that_waits_within_one_post(self):
        items = [{"repo": "app", "number": n, "issue": n + 500, "pull": True, "bot": True, "updated_at": at()} for n in range(100, 180)]
        waits = [{"repo": "app", "number": n, "kind": "blocked", "why": "`agent-blocked` is off", "since": f"2026-11-{1 + (n - 100) // 4:02}T12:00:00Z"} for n in range(100, 180)]
        text = workposts.status_post(ctx(), {"status": {"items": items}, "waiting": waits, "ready_held": {"line": "the last line"}}, {}, NOW, "America/Los_Angeles", "X")["text"]
        line = next(l for l in text.split("\n") if l.startswith("Pull requests that wait"))
        self.assertTrue(line.startswith("Pull requests that wait: 80. its ticket was blocked and that is not settled: app#100 since Nov 1, app#101 since Nov 1, "), line)
        self.assertRegex(line, r"since Nov \d+; and \d+ more, on the fleet's screen\.$")
        self.assertLess(len(text), 1990)
        self.assertTrue(text.endswith("the last line"), "what comes after it is not cut away")

    def test_edges_from_the_plan_and_the_origin(self):
        context = ctx()
        context.calls = {("app", 7): "meeting/2026-12-02/L0042"}
        plan = {"status": {"items": [{"repo": "app", "number": 7}, {"repo": "app", "number": 9, "pull": True}]},
                "card_edges": [{"repo": "app", "issue": 7, "kind": "waits_on", "source": "issue", "to": {"kind": "ticket", "ref": "app#8", "repo": "app", "issue": 8}},
                               {"plane_item": ITEM, "kind": "waits_on", "source": "plane", "to": {"kind": "tracker", "ref": "SBX-4", "item": None}}]}
        complete, edges = workposts.edges_of(context, plan)
        self.assertEqual(complete, ["github:42#7"])
        self.assertEqual(edges[0], {"anchor": "github:42#7", "kind": "origin", "to": {"kind": "call", "ref": "meeting/2026-12-02/L0042"}, "source": "call"})
        self.assertEqual(edges[1]["to"], {"kind": "ticket", "ref": "app#8", "anchor": f"plane:{ITEM}", "title": "Site copy"})
        self.assertEqual(edges[2]["anchor"], f"plane:{ITEM}")


class WhyItWaits(unittest.TestCase):
    def test_one_classifier_for_the_line_and_the_cards(self):
        self.assertEqual(held.classify("queued", "ready; no free work slot (max_parallel_work 12)"), "queued-slots")
        self.assertEqual(held.classify("queued", "x", account_held=True), "queued-account")
        self.assertEqual(held.classify("parked", "waits on: pr app#3"), "parked")
        self.assertEqual(held.classify("parked", "the question it asked ended unanswered"), "blocked")
        self.assertEqual(held.classify("merge", "x"), "other")
        self.assertEqual(held.classify("merge", "x", keep_unknown=True), "merge")
        self.assertEqual(held.for_entry("waiting", {"kind": "has-pr"}), {"class": "has-pr", "words": held.READY_HELD["has-pr"], "who": "reviewer"})
        self.assertEqual(held.for_entry("needs_person", {"kind": "stuck", "triage_lane": "owner"})["who"], "founder")
        self.assertEqual(held.for_entry("working", {"stage": "checks"})["class"], "checks")
        self.assertIsNone(held.for_entry("proposed", {}))

    def test_a_card_carries_held_and_a_new_reason_is_a_new_state(self):
        context = ctx()
        feed = {"generated_at": at(1), "waiting": [{"repo": "app", "issue": 7, "lane": "waiting", "phrase": "Queued", "kind": "queued",
                                                    "why": "ready; no free work slot (max_parallel_work 12)"}]}
        (state,) = [e for e in sessions.feed_events(context, feed) if e["type"] == "state.changed"]
        self.assertEqual(state["payload"]["held"], {"class": "queued-slots", "words": held.READY_HELD["queued-slots"], "who": "system"})
        feed["waiting"][0]["why"] = "ready; this tick already started its share (max_new_work_per_tick 4)"
        (other,) = [e for e in sessions.feed_events(context, feed) if e["type"] == "state.changed"]
        self.assertNotEqual(state["source"]["key"], other["source"]["key"])


if __name__ == "__main__":
    unittest.main()
