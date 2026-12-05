"""The lead's grooming of the backlog (docs/lead.md, "Grooming the backlog";
agentlib/groom.py decides, Planner.groom carries it out): what makes an item
decision-ready, the order, the repository read from an item's words, closing
what a merged pull request finishes, returning what stopped, the public
issue, the plan's count by reason, and the Command Center's next and later."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import config, groom, planner, policy as policies, task as tasks, trackers

import test_plane as tp
import test_triage as tt

GOOD = ("<h3>What this is</h3><p>The parser drops the last line of a file that has no newline at the end.</p>"
        "<h3>Why it matters</h3><p>People upload such files every day, and their last line goes missing without a word.</p>"
        "<h3>If you accept</h3><p>A ghost fixes the parser and adds a test with such a file.</p>"
        "<h3>If you decline</h3><p>Files without a final newline keep losing their last line.</p>"
        "<h3>Size and risk</h3><p>Small: about 30 lines. Low risk.</p>"
        "<h3>Details for whoever does the work</h3><p>Repository: app. Kind: fix. Done when: a test reads a file without a final newline "
        "and gets every line.</p>")
GROOM = """
groom:
  enabled: true
  per_tick: 2
  per_day: 8
"""
MEMBERS = [{"id": tp.MEMBER, "role": 20}]


def pol(extra: str = GROOM, lead: bool = True):
    return tt.policy(lead=lead, extra=extra)


def row(n=21, **over) -> dict:
    base = {"id": tp.uid(n), "sequence_id": n, "name": "Stop the parser from dropping a file's last line", "labels": [],
            "state": {"name": "Todo", "group": "unstarted"}, "priority": "none", "created_at": fx.ago(days=3), "updated_at": fx.ago(days=2),
            "assignees": [], "system": False, "description_html": GOOD, "truncated": False, "written_by": MEMBERS}
    base.update(over)
    return base


def document(*rows, items=()) -> dict:
    doc = tp.document(*items)
    doc["groom"] = True
    doc["projects"][0]["backlog"] = list(rows)
    return doc


class Decisions(unittest.TestCase):
    def fields(self, html=GOOD, title="Stop the parser from dropping a file's last line"):
        return groom.parse_text(title, html)

    def test_the_ticket_is_read_back_from_its_text(self):
        f = self.fields()
        self.assertEqual((f["repository"], f["kind"], f["done"], f["depends"], f["not_ghost"]), ("app", "fix", True, [], False))
        self.assertTrue(f["what"].startswith("The parser drops"))
        self.assertTrue(f["if_declined"].startswith("Files without"))
        plain = groom.parse_text("t", "## What this is\nA thing.\n\n**Why it matters.** Because.\n")
        self.assertEqual((plain["what"], plain["why"]), ("A thing.", "Because."))

    def test_a_decision_ready_item_has_no_reason(self):
        repo = {"name": "app", "private": True}
        self.assertEqual(groom.reasons(self.fields(), row(), "app", repo, pol(), set(), 20000), [])

    def test_every_reason(self):
        repo = {"name": "app", "private": True}
        f = self.fields()
        self.assertEqual(groom.reasons(f, row(), "", None, pol(), set(), 20000), ["no-repo"])
        self.assertEqual(groom.reasons(f, row(), "app", None, pol(), set(), 20000), ["repo-not-ghosts"])
        self.assertEqual(groom.reasons(f, row(), "app", {"name": "app", "private": False}, pol(), set(), 20000), ["repo-public"])
        self.assertEqual(groom.reasons(f, row(), "infra", {"name": "infra", "private": True}, pol(), set(), 20000)[0], "repo-always-ask")
        no_done = self.fields(GOOD.replace("Done when:", "Then:"))
        self.assertEqual(groom.reasons(no_done, row(), "app", repo, pol(), set(), 20000), ["no-done"])
        money = self.fields(GOOD.replace("A ghost fixes the parser", "A ghost buys a parser licence for $40 a month and fixes the parser"))
        self.assertIn("owner", groom.reasons(money, row(), "app", repo, pol(), set(), 20000))
        sign_in = self.fields(GOOD.replace("Repository: app.", "Repository: app. Rotate the sign-in for the parser's account."))
        self.assertIn("owner", groom.reasons(sign_in, row(), "app", repo, pol(), set(), 20000))
        release = self.fields(GOOD.replace("Kind: fix", "Kind: feature-large"))
        self.assertEqual(groom.reasons(release, row(), "app", repo, pol(), set(), 20000), ["owner"], "an always_ask kind the coordinator's list doesn't name")
        not_ghost = self.fields(GOOD + "<p>Who can start it: Not a ghost ticket.</p>")
        self.assertEqual(groom.reasons(not_ghost, row(), "app", repo, pol(), set(), 20000), ["not-ghost"])
        self.assertEqual(groom.reasons(f, row(written_by=None), "app", repo, pol(), set(), 20000), ["writers"])
        self.assertEqual(groom.reasons(f, row(written_by=[{"id": tp.GUEST, "role": 5}]), "app", repo, pol(), set(), 20000), ["writers"])
        waits = self.fields(GOOD + "<p>It depends on ACME-3 for the new reader.</p>")
        self.assertEqual(groom.reasons(waits, row(), "app", repo, pol(), {"ACME-3"}, 20000), ["depends"])
        self.assertEqual(groom.reasons(waits, row(), "app", repo, pol(), set(), 20000), [], "a closed item waits for nothing")
        self.assertEqual(groom.reasons(f, row(truncated=True), "app", repo, pol(), set(), 20000), ["too-long"])
        short = self.fields("<p>Fix it.</p><p>Repository: app. Done when: fixed.</p>", title="parser")
        self.assertIn("style", groom.reasons(short, row(), "app", repo, pol(), set(), 20000))

    def test_an_item_assigned_to_the_ghost_that_runs_the_shift_is_builders_work(self):
        vector = row(assignees=[{"id": tp.uid(90), "ghost": "vector", "bot": True}])
        works = lambda ghost: ghost != "vector"  # noqa: E731
        self.assertEqual((groom.waiting(vector, works), groom.builders(vector, works)), ("", True))
        coder = row(assignees=[{"id": tp.uid(91), "ghost": "deepwire", "bot": True}])
        self.assertEqual((groom.waiting(coder, works), groom.builders(coder, works)), ("assigned", False))

    def test_who_waits_from_the_row_alone(self):
        self.assertEqual(groom.waiting(row()), "")
        self.assertEqual(groom.waiting(row(system=True)), "system")
        self.assertEqual(groom.waiting(row(labels=["for:lead"])), "lane")
        self.assertEqual(groom.waiting(row(labels=["needs-owner"])), "lane")
        self.assertEqual(groom.waiting(row(labels=["queued"])), "", "queued is grooming's own: next")
        self.assertEqual(groom.waiting(row(assignees=[{"id": tp.MEMBER, "ghost": None, "bot": False}])), "assigned")
        self.assertEqual(groom.waiting(row(assignees=[{"id": tp.uid(90), "ghost": "vector", "bot": True}])), "assigned")
        self.assertEqual(groom.waiting(row(assignees=[{"id": tp.uid(91), "ghost": "ghosts", "bot": True}])), "", "the shared account is no one")
        self.assertEqual(groom.waiting(row(state={"name": "In Progress", "group": "started"})), "started")

    def test_the_repository_from_the_items_own_words(self):
        names = ["app", "site", "platform"]
        self.assertEqual(groom.guess_repo(self.fields(), names), ("app", ""))
        f = groom.parse_text("Give the site a dark mode", "<h3>What this is</h3><p>The site has only a light theme.</p>")
        self.assertEqual(groom.guess_repo(f, names), ("site", ""))
        f = groom.parse_text("Move the site's data to the platform", "<h3>What this is</h3><p>One thing.</p>")
        self.assertEqual(groom.guess_repo(f, names), ("", "repo-ambiguous"))
        f = groom.parse_text("Make it faster", "<h3>What this is</h3><p>Everything is slow.</p>")
        self.assertEqual(groom.guess_repo(f, names), ("", "no-repo"))
        f = groom.parse_text("Fix the app.config reader", "<h3>What this is</h3><p>One thing.</p>")
        self.assertEqual(groom.guess_repo(f, names), ("", "no-repo"), "a file name is not the repository")

    def test_done_only_by_a_pull_request_that_says_it_finishes_the_item(self):
        pulls = [{"repo": "app", "number": 4, "title": "Parser", "body": "Mentions ACME-21 in passing.", "merged_at": fx.ago(days=1)},
                 {"repo": "app", "number": 5, "title": "Parser", "body": "Closes ACME-210.", "merged_at": fx.ago(days=1)},
                 {"repo": "app", "number": 6, "title": "Parser", "body": "Fixes ACME-21.", "merged_at": fx.ago(days=9)},
                 {"repo": "app", "number": 7, "title": "Done: ACME-21", "body": "", "merged_at": fx.ago(hours=5)}]
        self.assertEqual(groom.done_by("ACME-21", fx.ago(days=3), pulls)["number"], 7, "mentions, another item and a merge before it was made prove nothing")
        self.assertIsNone(groom.done_by("ACME-21", fx.ago(days=3), pulls[:3]))

    def test_what_a_pull_request_claims(self):
        cases = [("Receipts: a false claim holds the approval (ACME-740)", "", ["ACME-740"]),
                 ("Review: the ledger records it (ACME-741 follow-up)", "", []),
                 ("Four Dossiers", "They cover ACME-740 and ACME-12.", []),
                 ("The learning loop (ACME-715/717)", "", ["ACME-715", "ACME-717"]),
                 ("Two at once (ACME-735, ACME-742)", "", ["ACME-735", "ACME-742"]),
                 ("ACME-12: the parser", "", ["ACME-12"]),
                 ("Parser", "Closes ACME-9\nPlane: ACME-10\nPlane ACME-25 was promoted from the backlog", ["ACME-9", "ACME-10"]),
                 ("Parser", "Closes ACME-210.", ["ACME-210"]),
                 ("Parser", "- Fixes ACME-7", ["ACME-7"]),
                 ("Docs", "| a line `Closes/Fixes/Plane: ACME-12` | Done |\nThis quotes Closes ACME-13 mid-sentence.", [])]
        for title, body, want in cases:
            self.assertEqual(groom.claims(title, body), want, title)

    def test_what_a_pull_request_does_a_part_of(self):
        cases = [("The store side (ACME-1121, part)", "", ["ACME-1121"]), ("The store side (part of ACME-1121)", "", ["ACME-1121"]),
                 ("The store side (ACME-1121 part 2)", "", ["ACME-1121"]), ("Store side", "Part of ACME-1121", ["ACME-1121"]),
                 ("The store side (ACME-1121)", "", []), ("Store", "a part of ACME-1121 is here", [])]
        for title, body, want in cases:
            self.assertEqual(groom.parts(title, body), want, title)
            if want:
                self.assertEqual(groom.claims(title, body), [], f"a part finishes nothing: {title}")

    def test_stale_asked_once_then_returned(self):
        started = {"name": "In Progress", "group": "started"}
        quiet = row(state=started, updated_at=fx.ago(days=8))
        self.assertEqual(groom.stale_step(quiet, NOW, 7), "ask")
        self.assertEqual(groom.stale_step(row(state=started, updated_at=fx.ago(days=6)), NOW, 7), "")
        asked = row(state=started, updated_at=fx.ago(days=8), asked_at=fx.ago(days=8, minutes=-5))
        self.assertEqual(groom.stale_step(asked, NOW, 7), "return", "the ask itself is the only change")
        self.assertEqual(groom.stale_step(row(state=started, updated_at=fx.ago(days=3), asked_at=fx.ago(days=3)), NOW, 7), "")
        moved = row(state=started, updated_at=fx.ago(days=2), asked_at=fx.ago(days=8))
        self.assertEqual(groom.stale_step(moved, NOW, 7), "", "changed after the ask")
        answered = row(state=started, updated_at=fx.ago(days=8), asked_at=fx.ago(days=3), answered=True)
        self.assertEqual(groom.stale_step(answered, NOW, 7), "", "a person answered")
        self.assertEqual(groom.stale_step(row(updated_at=fx.ago(days=30)), NOW, 7), "", "only In Progress")

    def test_best_first(self):
        rows = [row(1, created_at=fx.ago(days=9)), row(2, priority="urgent", created_at=fx.ago(days=1)), row(3, created_at=fx.ago(days=20))]
        for r in rows:
            r["ref"] = f"ACME-{r['sequence_id']}"
        texts = {"ACME-9": {"depends": ["ACME-1"]}, "ACME-8": {"depends": ["ACME-1"]}}
        ordered = sorted(rows, key=lambda r: groom.order_key(r, groom.waited_on(texts)))
        self.assertEqual([r["ref"] for r in ordered], ["ACME-1", "ACME-2", "ACME-3"], "what others wait on, then priority, then the oldest")

    def test_the_public_issue(self):
        f = self.fields(GOOD.replace("their last line goes missing", "their last line goes missing (see ACME-4)"))
        body = groom.public_body(trackers.PLANE, {"id": tp.uid(21)}, f)
        self.assertIn("(tracked internally)", body)
        self.assertNotIn("ACME-4", body)
        self.assertEqual([line for line in body.split("\n") if line.startswith("### ")], ["### What this is", "### Why it matters", "### Done when"],
                         "written for a public reader: what, why, done when, nothing else")
        self.assertNotIn("Kind: fix", body)
        self.assertIn(f"Plane item: tracked internally ({tp.uid(21)})", body)
        # bromigOS#298, 1 Dec 2026: a placeholder is shown, so the issue is not refused as hidden text.
        f = self.fields(GOOD.replace("their last line goes missing", "`bromigos theme set <world>` and then <world> again"))
        body = groom.public_body(trackers.PLANE, {"id": tp.uid(21)}, f)
        self.assertNotRegex(body, r"(?<!`)<world>")
        self.assertEqual(tasks.hidden_text("t", body, system_text=True), "")
        self.assertFalse(groom.private_marks(body))
        for text in ("Plan: /mnt/" + "work/build/x.md", "on " + ".".join(("192", "168", "1", "20")), "ACME-12", "https://plane.lab" + ".local/x", "vault/secret/plane"):
            self.assertTrue(groom.private_marks(text), text)

    def test_the_count(self):
        line = groom.summary({"repo-public": 3, "no-done": 1}, 6, 2)
        self.assertEqual(line, "Backlog: 6 open item(s); 2 promoted this tick. Not promoted: 3 its repository is public, and an item's text is the "
                               "company's own words; 1 does not say when it is done.")


# An item as filed (docs/ticket-style.md, example 5): a real decision for the owner.
BROMI_45 = (
    "**The question.** Will you grant the ghosts' GitHub app two new permissions: to cancel its own running jobs, and the one the network lockdown "
    "work needs?\n\n**The options.** *Grant both*: Stop can end a ghost's job on GitHub. *Not now*: Stop stays \"no more attempts\".\n\n"
    "**What we recommend.** Grant both.\n\n**What this is.** A settings change on the GitHub app the ghosts use. Only you can make it: it's on your "
    "GitHub account, and each installation has to accept it.\n\n**Why it matters.** Stopping a ghost properly (Steer phase 2) needs the system to cancel "
    "the job running on GitHub.\n\n**If you accept.** You approve the new permissions on the app's settings page.\n\n**If you decline.** Stop can't end a "
    "job already running.\n\n**Size and risk.** A few minutes of your time. Low risk: the new permissions cover only the system's own jobs.\n\n"
    "**Who raised it.** The coordinator, from the Steer and switch plan.\n\n**Details for whoever does the work.** Permission: Actions, write. "
    "Done when: the App's permission page shows the new grants.")


class CardWords(unittest.TestCase):
    """The owner's card for a proposal the system filed (docs/sessions.md,
    "Cards"): read back from the ticket's own sections, never a pick."""

    def test_a_real_proposal_reads_as_its_card(self):
        words = groom.card_words("Give the ghosts' GitHub app permission to cancel a running job", BROMI_45, None)
        self.assertEqual(words["what"], "A settings change on the GitHub app the ghosts use. Only you can make it: it's on your GitHub account, and each "
                                        "installation has to accept it.")
        self.assertEqual(words["checked"], "A few minutes of your time. Low risk: the new permissions cover only the system's own jobs.")
        self.assertIsNone(words["why_you"], "no reason policy gives: the store says where it waits instead")
        self.assertNotIn("pick", words)
        money = groom.card_words("Buy a licence", "**What this is.** Buy the music licence for $24.", pol())
        self.assertEqual(money["why_you"], "It is yours to decide: it is about money.")
        self.assertIsNone(groom.card_words("A bare item", "Just a line of text with no sections.", None), "no What this is: no card words")

    def test_a_coordinators_reason_is_never_yours_to_decide(self):
        """2026-12-02: 18 owner cards read "It is yours to decide: it is a
        kind of change the coordinator handles (ci-fix)."."""
        policy = pol()
        kind = sorted(policy.triage.coordinator.kinds)[0]
        text = f"**What this is.** Run the memory undo tests in CI.\n\nKind: {kind}"
        self.assertEqual(groom.parse_text("Run the memory undo tests in CI", text)["kind"], kind)
        self.assertIsNone(groom.card_words("Run the memory undo tests in CI", text, policy)["why_you"], "the store says where it waits instead")
        money = groom.card_words("Buy a licence for CI", f"**What this is.** Buy the CI licence for $24.\n\nKind: {kind}", policy)
        self.assertEqual(money["why_you"], "It is yours to decide: it is about money.", "the owner's reason still wins")


class Policy(unittest.TestCase):
    def test_off_unless_switched_on(self):
        self.assertIsNone(pol(extra="").groom)
        self.assertIsNone(pol(extra="\ngroom:\n  enabled: false\n  per_tick: 3\n").groom)
        g = pol().groom
        self.assertEqual((g.per_tick, g.per_day, g.stale_days, g.close_done, g.public), (2, 8, 7, True, False))

    def test_strict(self):
        for bad in ("\ngroom:\n  enabled: yes\n", "\ngroom:\n  enabled: true\n  per_tick: 31\n", "\ngroom:\n  enabled: true\n  stale_days: 0\n",
                    "\ngroom:\n  enabled: true\n  other: 1\n", "\ngroom:\n  enabled: false\n  per_day: 501\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                pol(extra=bad)


class Sized(unittest.TestCase):
    def test_the_size_question_from_the_ticket_itself(self):
        def fields(risk, done=1):
            html = GOOD.replace("Small: about 30 lines. Low risk.", risk).replace("Done when:", "Kind: fix.")
            return groom.parse_text("t", html + "<p>Done when: it works.</p>" * done)
        self.assertIn("about 30 lines", groom.sized(fields("Small: about 30 lines. Low risk."), 400))
        self.assertIn("small", groom.sized(fields("Small. Low risk: one test."), 400))
        self.assertEqual(groom.sized(fields("About 900 lines. Medium risk."), 400), "", "over the limit")
        self.assertEqual(groom.sized(fields("Size not estimated. Low risk."), 400), "")
        self.assertEqual(groom.sized(fields("Large: several modules, about 80 lines each."), 400), "")
        self.assertEqual(groom.sized(fields("Small: about 30 lines.", done=2), 400), "", "two proofs of done: maybe two things")


class SizePass(unittest.TestCase):
    """A promoted ticket arrives sized: its first start does not wait for the
    lead's model when its own ticket answers the size question."""

    def plan(self, by_member=False, body=None):
        import test_sizecheck as ts
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.checks[("app", fx.TIP)] = [fx.check()]
        gh.commits[("app", "main")] = {"sha": fx.TIP}
        gh.add_issue("app", 501, labels=("agent-filed", "agent-plane", "agent-ready"), actor=fx.BOT, user=fx.BOT, labeled_at=fx.ago(minutes=5))
        issue = gh.items["app"][-1]
        issue.update(title="Stop the parser from dropping a file's last line (ACME-21)",
                     body=(body or trackers.html_text(GOOD)) + "\n\n---\n" + trackers.PLANE.footer_start + "\nPlane item: ACME-21")
        line = tp.ledger_line(issue=501, n=21, at=fx.ago(minutes=6))
        if by_member:
            line["body"] = line["body"].replace(" -->", f" by={tp.MEMBER} -->", 1)
        gh.state_issue("Plane", tp.PLANE_ISSUE, [line])
        gh.state_issue("Split", 11, [])
        policy = policies.parse(tt.POLICY + ts.SPLIT.format(per_tick=2, per_day=6) + GROOM)
        return planner.build_plan(tp.cfg(), gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": [], "policy": policy, "autostart": True})

    def test_a_promoted_small_ticket_starts_without_waiting(self):
        p = self.plan()
        (size,) = [a for a in p["actions"] if a["type"] == "size"]
        self.assertEqual((size["outcome"], size["rule"]), ("whole", "groom.sized"))
        self.assertEqual(len([a for a in p["actions"] if a["type"] == "work"]), 1)
        self.assertEqual(p["size_queue"], [])

    def test_a_members_hand_over_or_an_unsized_ticket_is_checked_as_always(self):
        for p in (self.plan(by_member=True), self.plan(body=trackers.html_text(GOOD.replace("Small: about 30 lines.", "Size not estimated.")))):
            self.assertEqual([a for a in p["actions"] if a["type"] in ("size", "work")], [])
            self.assertEqual(len(p["size_queue"]), 1)


class Request(unittest.TestCase):
    def test_the_backlog_is_asked_for_only_with_grooming_on(self):
        import tickets_tick
        plain = tickets_tick.items_request(tp.cfg(), trackers.PLANE, tp.cfg().plane)
        self.assertNotIn("backlog", plain)
        with mock.patch.dict("os.environ", {"GITHUB_RUN_NUMBER": "7"}):
            asked = tickets_tick.items_request(tp.cfg(), trackers.PLANE, tp.cfg().plane, pol().groom)
        self.assertEqual((asked["backlog"], asked["offset"]), (True, 7 * tickets_tick.GROOM_TEXTS), "the texts read move on every tick")
        self.assertEqual(tickets_tick.GROOM_TEXTS, 300, "the broker's MAX_PLANE_BACKLOG_TEXTS (60 until 2 Dec 2026)")


class Planned(tp.Base):
    def plan(self, *rows, items=(), autostart=True, policy=None, pulls=None, doc=None, open_pulls=None):
        def found(_planner, identifiers, state="merged"):
            return {"ACME": list((pulls if state == "merged" else open_pulls) or [])}
        with mock.patch.object(planner._Planner, "groom_pulls", found):
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc if doc is not None else document(*rows, items=items),
                                      ghost_policy={"policy": policy or pol(), "autostart": autostart})

    def note(self, p) -> str:
        return next(n["why"] for n in p["plane_notes"] if n["ref"] == "backlog")

    def test_system_builder_handoffs_reach_the_coordinator_without_starting_work(self):
        handoffs = [row(21, system=True, key="builder/app/7", name="Builder: Fix the workflow"),
                    row(22, system=True, key="unstick/app/8/follow", name="Builder: Fix the workflow")]
        controls = [row(23, key="builder/app/9", name="Builder: A manual card"),
                    row(24, system=True, key="ghost/app/9", name="Builder: Another proposal"),
                    row(25, system=True, key="unstick/app/10/follow", name="A ghost can do this"),
                    row(26, system=True, key="builder/app/11", name="Builder: Assigned", assignees=[{"bot": False}]),
                    row(27, system=True, key="builder/app/12", name="Builder: Owner", labels=["needs-owner"]),
                    row(28, system=True, key="builder/app/13/follow", name="Builder: Invalid key"),
                    row(29, system=True, key="builder/app/14", name="Builder: Different repo", labels=["repo:site"])]
        p = self.plan(*handoffs, *controls, autostart=False)
        recovered = [u for u in p["plane_updates"] if u["key"].startswith("handoff/")]
        self.assertEqual([(u["item"], u["lane"], u["repo"]) for u in recovered],
                         [(tp.uid(21), "for:coordinator", "app"), (tp.uid(22), "for:coordinator", "app")])
        self.assertEqual(self.filed(p), [])
        for entry in handoffs:
            entry["labels"] = ["for:coordinator", "repo:app"]
        again = self.plan(*handoffs, autostart=False, policy=pol(GROOM + "\nkeep:\n  enabled: true\n"))
        self.assertEqual([u for u in again["plane_updates"] if u["key"].startswith("handoff/")], [])
        self.assertEqual({c["card"] for c in again["keeper_queue"]}, {"ACME-21", "ACME-22"})
        self.assertEqual(self.filed(again), [])

    def test_builder_handoff_recovery_keeps_the_existing_lane_budget(self):
        rows = [row(100 + n, system=True, key=f"builder/app/{n + 1}", name="Builder: Fix the workflow")
                for n in range(planner.GROOM_LANES_PER_TICK + 1)]
        first = self.plan(*rows)
        recovered = [u for u in first["plane_updates"] if u["key"].startswith("handoff/")]
        self.assertEqual(len(recovered), planner.GROOM_LANES_PER_TICK)
        for entry in rows[:planner.GROOM_LANES_PER_TICK]:
            entry["labels"] = ["for:coordinator", "repo:app"]
        second = self.plan(*rows)
        self.assertEqual([u["item"] for u in second["plane_updates"] if u["key"].startswith("handoff/")], [rows[-1]["id"]])
        self.assertEqual(self.filed(second), [])

    def test_a_decision_ready_item_is_promoted_through_the_take_path(self):
        p = self.plan(row())
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["how"], action["by"], action["by_id"], action["item"]["ref"]), ("app", "lead", "the lead", "", "ACME-21"))
        self.assertIn("promoted from the backlog by the lead", action["why"])
        self.assertIs(action["public"], False)
        self.assertFalse(action["vouched"], "no member handed it over: its agent-may-edit lines never count")
        self.assertEqual(self.note(p), "Backlog: 1 open item(s); 1 promoted this tick.")

    def test_open_at_once_counts_only_what_a_ghost_could_start_now(self):
        # Stuck, blocked on a question, or on the lead's lane: open, but none
        # of them takes a place (agents, 30 Nov 2026: 24 ready, 0 promoted).
        held = (("agent-filed", "agent-plane", "agent-ready", "agent-stuck"), ("agent-filed", "agent-plane", "agent-ready", "agent-blocked"),
                ("agent-filed", "agent-plane", "for:lead"))
        self.ledger(*[tp.ledger_line(issue=600 + k, n=10 + k) for k in range(len(held))])
        for k, labels in enumerate(held):
            self.mirror(600 + k, labels=labels, n=10 + k)
        p = self.plan(row(21))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-21"])
        self.assertEqual(self.note(p), "Backlog: 1 open item(s); 1 promoted this tick.")

    def test_ready_and_unstarted_mirrors_close_the_door_and_the_line_says_so(self):
        # Five ready mirrors, two work slots: three wait as ready issues.
        self.ledger(*[tp.ledger_line(issue=600 + k, n=10 + k) for k in range(5)])
        for k in range(5):
            self.mirror(600 + k, n=10 + k)
        p = self.plan(row(21))
        self.assertEqual(self.filed(p), [])
        self.assertEqual(len([a for a in p["actions"] if a["type"] == "work"]), 2)
        self.assertIn("promoted 0 (3 already ready and unstarted, open_at_once 3);", p["groom_report"][0])
        self.assertTrue(self.note(p).startswith("Backlog: 1 open item(s); 0 promoted this tick (3 already ready and unstarted, open_at_once 3)."), self.note(p))

    def test_a_ready_item_people_handed_over_goes_first(self):
        p = self.plan(row(21), items=[tp.item(7)])
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-7", "ACME-21"])

    def test_the_caps_and_the_switch(self):
        rows = [row(n, created_at=fx.ago(days=30 - n)) for n in (21, 22, 23)]
        p = self.plan(*rows)
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-21", "ACME-22"], "per_tick, oldest first")
        queued = [u for u in p["plane_updates"] if u.get("lane") == "queued"]
        self.assertEqual([u["item"] for u in queued], [tp.uid(23)], "the third is next")
        self.assertIn("Promoted: ACME-21 to app; ACME-22 to app (decision-ready under policy.yml; best first: what waits on it, then priority, then age).",
                      p["groom_report"])
        self.assertIn("Decision-ready, waiting for room: ACME-23 (room this tick 2: per_tick 2, per_day 8 with 0 promoted in 24 hours, open_at_once 3 "
                      "with 0 ready and unstarted, LEAD_AUTOSTART on).", p["groom_report"])
        p = self.plan(*rows, autostart=False)
        self.assertEqual(self.filed(p), [])
        self.assertEqual(len([u for u in p["plane_updates"] if u.get("lane") == "queued"]), 3)
        self.assertIn("3 is decision-ready and waits for a free place (next)", self.note(p))
        # per_day: two lines without a member's name in the last day
        self.ledger(tp.ledger_line(issue=601, n=40, at=fx.ago(hours=2)), tp.ledger_line(issue=602, n=41, at=fx.ago(hours=3)))
        self.assertEqual(len(self.filed(self.plan(*rows, policy=pol(GROOM.replace("per_day: 8", "per_day: 3"))))), 1)

    def test_not_promoted_items_are_counted_and_asked_about_once(self):
        rows = [row(21, description_html=GOOD.replace("Repository: app. ", "")), row(22, description_html=GOOD.replace("Done when:", "Then:")),
                row(23, labels=["for:coordinator"]), row(24, description_html=None), row(25, system=True),
                row(26, description_html=GOOD.replace("A ghost fixes the parser", "A ghost buys a parser licence for $40 and fixes the parser"))]
        p = self.plan(*rows)
        self.assertEqual(self.filed(p), [])
        keys = {u["item"]: u["key"] for u in p["plane_updates"]}
        self.assertTrue(keys[tp.uid(21)].startswith("askrepo/"))
        self.assertNotIn(tp.uid(22), keys, "no question: the lead writes the missing Done when")
        self.assertEqual([w["key"] for w in p["groom_words"]], [f"plane/{tp.uid(22)}"])
        self.assertTrue(keys[tp.uid(26)].startswith("lane/owner/"))
        owner = next(u for u in p["plane_updates"] if u["item"] == tp.uid(26))
        self.assertEqual(owner["lane"], "needs-owner")
        self.assertIn("about money", owner["text"])
        self.assertEqual(self.note(p), "Backlog: 6 open item(s); 0 promoted this tick. Not promoted: 1 waits on the lead, the coordinator or the owner; "
                                       "1 does not say when it is done; 1 does not say which repository; 1 its text was not read this tick; 1 is the "
                                       "owner's to decide; 1 is the system's own proposal (it follows its own path).")

    def test_the_repository_its_words_name_is_labelled(self):
        text = GOOD.replace("Repository: app. ", "").replace("The parser drops", "The app's parser drops")
        p = self.plan(row(description_html=text))
        (action,) = self.filed(p)
        self.assertEqual(action["repo"], "app")
        (label,) = [u for u in p["plane_updates"] if u.get("repo")]
        self.assertEqual((label["repo"], label["key"]), ("app", "repo/app"))

    def public(self, mode="propose", per_day=4):
        return policies.parse(tt.POLICY.replace("provenance:", "public_repos: true\n  provenance:") + tt.TRIAGE.format(lead="true") + GROOM
                              + f"  public: true\n  public_mode: {mode}\n  public_per_day: {per_day}\n")

    def test_a_public_item_is_counted_and_worded_by_what_holds_it(self):
        """2 Dec 2026: "its repository is public" came first among an item's
        reasons, so 73 items were counted as public, hiding what held them,
        though ghosts may work in the public repositories."""
        text = GOOD.replace("Repository: site.", "").replace("Repository: app. Kind: fix. Done when: a test reads a file without a final newline "
                                                              "and gets every line.", "Repository: site. Kind: fix.")
        p = self.plan(row(description_html=text), policy=self.public("start"))
        self.assertEqual(self.filed(p), [])
        self.assertNotIn("its repository is public", self.note(p))
        self.assertIn("does not say when it is done", self.note(p))
        self.assertEqual([w["ref"] for w in p["groom_words"]], ["ACME-21"], "the lead is asked for its Done when")

    def test_a_public_item_short_of_the_standard_is_restructured_and_filed_public(self):
        text = ("<p>Repository: site.</p><p>Let a reader pick the parser's language from a menu on the upload page; the default stays "
                "English and the choice is kept for the next upload.</p><p>Done when: the upload page has a language menu and the "
                "choice is kept.</p>")
        (action,) = self.filed(self.plan(row(description_html=text), policy=self.public("start")))
        self.assertIs(action["public"], True)
        self.assertIn("### What this is", action["body"])
        self.assertIn("Let a reader pick the parser's language", action["body"])

    def test_an_item_with_a_long_title_is_restructured_and_filed_under_a_shorter_one(self):
        """2 Dec 2026: 9 of 10 owner's asks the watchdog named had titles over
        70 characters, so the lead's structure never fit them."""
        long_title = "When one ticket of a project merges, the next is readied: for Linear too, and in the project's own order"
        text = ("<p>Repository: app.</p><p>When a ticket of a project merges, the planner readies the next one in the project's own order, "
                "for Linear projects as well as Plane ones.</p><p>Done when: merging the first ticket of a two-ticket project readies the second.</p>")
        (action,) = self.filed(self.plan(row(name=long_title, description_html=text)))
        self.assertEqual(action["title"], "When one ticket of a project merges, the next is readied (ACME-21)")
        self.assertIn("### What this is", action["body"])
        self.assertIn(long_title, action["body"], "the title it was filed under stays in its text")

    def test_public_repositories_wait_for_the_switch(self):
        text = GOOD.replace("Repository: app.", "Repository: site.")
        p = self.plan(row(description_html=text))
        self.assertEqual(self.filed(p), [])
        self.assertIn("its repository is public", self.note(p))

    def test_public_first_drafted_for_the_coordinator(self):
        text = GOOD.replace("Repository: app.", "Repository: site.")
        p = self.plan(row(description_html=text), policy=self.public("propose"))
        self.assertEqual(self.filed(p), [], "propose: nothing filed")
        (draft,) = [u for u in p["plane_updates"] if u["key"].startswith("public/")]
        self.assertEqual(draft["lane"], "for:coordinator")
        self.assertIn("word for word", draft["text"])
        self.assertIn("### Done when", draft["text"])
        self.assertNotIn("Kind: fix", draft["text"])
        (line,) = [a for a in p["actions"] if a["type"] == "groom_public"]
        self.assertEqual((line["ref"], line["mode"]), ("ACME-21", "propose"))
        self.assertIn("drafted and waits for the coordinator", self.note(p))

    def test_public_per_day(self):
        text = GOOD.replace("Repository: app.", "Repository: site.")
        filed = [fx.comment(groom.draft_comment(tp.uid(30 + n), f"ACME-{30 + n}", "site", "start", fx.TICK_RUN), user=tp.ACTIONS_BOT,
                            at=fx.ago(hours=2)) for n in range(2)]
        self.ledger(*filed)
        p = self.plan(row(description_html=text), policy=self.public("start", per_day=2))
        self.assertEqual(self.filed(p), [])
        self.assertIn("waits for a free place", self.note(p))
        self.assertIn("Decision-ready in a public repository, waiting for tomorrow's drafts: ACME-21 (groom.public_per_day 2, all filed in the last "
                      "24 hours; public_mode start: each is filed and started).", p["groom_report"])
        self.assertIn("Promotion is limited by: the public allowance (groom.public_per_day 2, used).", p["groom_report"])

    def test_a_draft_that_filed_nothing_uses_none_of_the_allowance(self):
        """2026-12-01: four drafts for the coordinator used half of the day's
        allowance of eight and filed nothing."""
        text = GOOD.replace("Repository: app.", "Repository: site.")
        drafts = [fx.comment(groom.draft_comment(tp.uid(30 + n), f"ACME-{30 + n}", "site", "propose", fx.TICK_RUN), user=tp.ACTIONS_BOT,
                             at=fx.ago(hours=2)) for n in range(2)]
        self.ledger(*drafts)
        (action,) = self.filed(self.plan(row(description_html=text), policy=self.public("start", per_day=2)))
        self.assertEqual((action["item"]["ref"], action["public"]), ("ACME-21", True))

    def test_public_straight_through(self):
        text = GOOD.replace("Repository: app.", "Repository: site.")
        p = self.plan(row(description_html=text), policy=self.public("start"))
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["public"], action["title"]), ("site", True, "Stop the parser from dropping a file's last line"),
                         "no internal number in a public title")
        self.assertNotIn("plane.example", action["body"])
        (event,) = [u for u in p["plane_updates"] if u["key"].startswith("publicfiled/")]
        self.assertIn(action["body"][:200], event["text"], "the item says exactly what was filed")
        self.assertNotIn("lane", event, "an item nobody drafted keeps its labels")
        p = self.plan(row(description_html=text.replace("Kind: fix.", "Kind: fix. Done when: /mnt/" + "work/build/check.sh passes.")),
                      policy=self.public("start"))
        self.assertEqual(self.filed(p), [])
        self.assertIn("its text holds something private", self.note(p))

    def test_a_proposal_drafted_for_the_coordinator_is_taken_back_and_filed(self):
        """public_mode was propose: the lead drafted ACME-21's public issue and
        put it on the coordinator's lane. Now start: it is taken back, filed,
        and the lane comes off, and it does not count twice against the day."""
        text = GOOD.replace("Repository: app.", "Repository: site.")
        self.ledger(fx.comment(groom.draft_comment(tp.uid(21), "ACME-21", self.cfg.control_repo, "propose", fx.TICK_RUN), user=tp.ACTIONS_BOT,
                               at=fx.ago(hours=2)))
        p = self.plan(row(description_html=text, labels=["for:coordinator"]), policy=self.public("start", per_day=1))
        (action,) = self.filed(p)
        self.assertEqual((action["item"]["ref"], action["repo"], action["public"], action["how"]), ("ACME-21", "site", True, "lead"))
        (event,) = [u for u in p["plane_updates"] if u["key"].startswith("publicfiled/")]
        self.assertEqual(event["lane"], "none", "off the coordinator's lane")
        self.assertIn("drafted for the coordinator before", event["text"])
        # Still propose: it stays where it is.
        p = self.plan(row(description_html=text, labels=["for:coordinator"]), policy=self.public("propose"))
        self.assertEqual(self.filed(p), [])
        # A coordinator's lane a person gave (no draft line of the lead's) is left alone.
        self.ledger()
        p = self.plan(row(description_html=text, labels=["for:coordinator"]), policy=self.public("start"))
        self.assertEqual(self.filed(p), [])

    def test_a_public_item_whose_shown_text_names_something_private_is_held(self):
        # Built from parts: the repository's own scan refuses these written out.
        for private in ("It shows on http://lantern.lab" + ".local first.", "The log is in /mnt/" + "work/build/iso/install.log.",
                        "The sample files are on 192" + ".168.1.20.", "Ask vault kv" + " get secret/" + "data/parser for the sample key."):
            text = GOOD.replace("Repository: app.", "Repository: site.").replace("People upload such files every day", f"{private} People upload such files")
            p = self.plan(row(description_html=text), policy=self.public("start"))
            self.assertEqual(self.filed(p), [], private)
            self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith(("public", "publicfiled"))], [], private)
            # Held, never filed, and said why: private text, a private subject, or (a secret's path) the owner's to decide.
            self.assertRegex(self.note(p), "its text holds something private|its subject is itself private|the owner's to decide", private)
        # An item number is not held: it is written as "tracked internally".
        text = GOOD.replace("Repository: app.", "Repository: site.").replace("People upload such files every day", "It follows ACME-3. People upload")
        (action,) = self.filed(self.plan(row(description_html=text), policy=self.public("start")))
        self.assertIn("It follows (tracked internally).", action["body"])
        self.assertNotIn("ACME-3", action["body"])

    def test_promoted_with_no_account_free_it_waits_as_ready_work(self):
        benched = {1: NOW + timedelta(hours=3), 2: NOW + timedelta(hours=5)}
        with mock.patch("agentlib.markers.benched", return_value=benched), mock.patch("agentlib.markers.bench_until", return_value=benched):
            p = self.plan(row())
        (action,) = self.filed(p)
        self.assertEqual(action["item"]["ref"], "ACME-21", "promoted all the same: ready work for when an account frees")
        line = next(line for line in p["groom_report"] if line.startswith("No Claude account has room"))
        self.assertIn("waits as a ready issue, queued, and starts when one has room", line)

    def test_a_private_subject_never_goes_public(self):
        text = GOOD.replace("Repository: app.", "Repository: site.").replace("The parser drops", "A security finding: the parser drops")
        p = self.plan(row(description_html=text), policy=self.public("start"))
        self.assertEqual(self.filed(p), [])
        (lane,) = [u for u in p["plane_updates"] if u.get("lane")]
        self.assertEqual((lane["lane"], lane["key"][:13]), ("for:coordinator", "lane/private/"))
        self.assertIn("a security finding", lane["text"])

    def test_nothing_goes_to_the_coordinator_by_its_words_alone(self):
        """2026-12-01: the builders and fleet word rule, and an assignment to
        VECTOR, kept putting ghost tickets on the coordinator's lane (three
        items). Now: "not a ghost ticket" holds an item where it is (counted),
        lab words and VECTOR on it change nothing, and only the owner's own act
        goes to anyone's list (his)."""
        mark = "<p>Who can start it: Not a ghost ticket.</p>"
        rows = [row(21, name="Upgrade the lab's model server", description_html=GOOD.replace("The parser", "The lab's model server") + mark),
                row(22, description_html=GOOD + mark),
                row(23, name="Publish the store pictures", description_html=GOOD.replace(
                    "A ghost fixes the parser", "The upload itself is yours: you upload the pictures") + mark)]
        p = self.plan(*rows)
        self.assertEqual(self.filed(p), [])
        lanes = {u["item"]: u for u in p["plane_updates"] if u.get("lane")}
        self.assertEqual(set(lanes), {tp.uid(23)}, "no coordinator's lane by words")
        self.assertEqual((lanes[tp.uid(23)]["lane"], lanes[tp.uid(23)]["key"][:15]), ("needs-owner", "lane/owner-act/"))
        self.assertIn("2 says it is not a ghost ticket", self.note(p))

    def test_an_open_blocker_in_the_tracker_keeps_an_item_on_the_coordinators_lane(self):
        waits = "<p><code>waits-on: date 2020-01-01</code></p>"
        p = self.plan(row(21, labels=["for:coordinator"], description_html=GOOD + waits, blocked_by=[22]), row(22, labels=["for:lead"]))
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("waitsmet/")], [])
        self.assertEqual(p["waiting_on"][0]["lines"], ["ticket ACME-22 done"])

    def test_the_keeper_hands_back_an_item_on_the_coordinators_lane_when_what_it_waits_on_holds(self):
        """docs/lead.md, "What a ticket waits on": decided by code, no model,
        with one comment saying what was met."""
        lane = ["for:coordinator"]
        waits = "<p><code>waits-on: pr app#7 merged</code></p><p><code>waits-on: date 2020-01-01</code></p>"
        self.gh.pulls[("app", 7)] = dict(fx.pull(7, 0, "app"), merged_at=fx.ago(hours=1))
        p = self.plan(row(21, labels=lane, description_html=GOOD + waits),
                      row(22, labels=lane, description_html=GOOD + "<p><code>waits-on: owner-step r2-bucket-token</code></p>", created_at=fx.ago(days=9)),
                      row(23, labels=lane, description_html=GOOD))
        (back,) = [u for u in p["plane_updates"] if u["key"].startswith("waitsmet/")]
        self.assertEqual((back["item"], back["lane"]), (tp.uid(21), "none"))
        self.assertIn("What it waited on holds now: pr app#7 merged; date 2020-01-01.", back["text"])
        self.assertIn("Checked by code, no model.", back["text"])
        self.assertEqual([w["ref"] for w in p["waiting_on"]], ["ACME-22"], "a person clears an owner's step; ACME-23 says nothing it waits on")
        self.assertEqual(p["lane_by_itself"], {"readied": ["ACME-21"], "closed": []}, "for the owner's daily line")
        self.assertIn("The coordinator's lane: 1 item(s) wait on a line code checks (1 on owner-step), oldest first: ACME-22 (owner-step "
                      "r2-bucket-token). By itself this tick: 1 handed back to the ghosts (ACME-21), 0 closed by a merged pull request.", p["groom_report"])

    def test_with_the_gate_a_ghost_builds_in_the_control_repository_but_never_what_decides_what_it_may_do(self):
        """2026-12-01: `scope.control_repo: gated`. A ticket there is a
        ghost's, unless it names code closed to ghosts (config.CONTROL_CLOSED):
        then it needs a builder."""
        self.cfg = config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n")
                                + tp.PLANE)
        self.gh.add_repo(self.cfg.control_repo)
        engine = GOOD.replace("Repository: app.", f"Repository: {self.cfg.control_repo}.")
        (action,) = self.filed(self.plan(row(description_html=engine)))
        self.assertEqual(action["repo"], self.cfg.control_repo, "the rest of the engine is a ghost's")
        for named in ("It is in broker/broker.py.", "It changes scripts/agentlib/github.py."):
            p = self.plan(row(description_html=engine.replace("People upload such files every day", f"{named} People upload such files")))
            self.assertEqual(self.filed(p), [], named)
            (lane,) = [u for u in p["plane_updates"] if u.get("lane")]
            self.assertIn("needs a builder", lane["text"])

    def test_engine_work_in_the_control_repository_is_a_builders(self):
        control = self.cfg.control_repo
        p = self.plan(row(description_html=GOOD.replace("Repository: app.", f"Repository: {control}.")))
        self.assertEqual(self.filed(p), [])
        (lane,) = [u for u in p["plane_updates"] if u.get("lane")]
        self.assertEqual((lane["lane"], lane["key"][:13]), ("for:coordinator", "lane/control/"))
        self.assertIn("which no ghost ever changes", lane["text"])

    def relations_doc(self, *rows):
        doc = document(*rows)
        doc["relations"] = True
        return doc

    def test_the_tracker_s_own_blocked_by_holds_an_item(self):
        """A blocked-by a person set in Plane's relations panel
        holds the item while the blocker is open; the text stays the fallback."""
        p = self.plan(doc=self.relations_doc(row(21, blocked_by=[22]), row(22, labels=["for:lead"])))
        self.assertEqual(self.filed(p), [])
        self.assertIn("waits on another open item", self.note(p))
        (action,) = self.filed(self.plan(doc=self.relations_doc(row(21, blocked_by=[]))))
        self.assertEqual(action["item"]["ref"], "ACME-21", "no open blocker")

    def test_what_the_text_says_it_waits_on_is_written_as_a_relation(self):
        text = GOOD + "<p>Depends on ACME-22.</p><p><code>waits-on: ticket ACME-23 done</code></p>"
        p = self.plan(doc=self.relations_doc(row(21, description_html=text, blocked_by=[]), row(22, labels=["for:lead"]), row(23, labels=["for:lead"])))
        (rel,) = [u for u in p["plane_updates"] if u.get("blocked_by")]
        self.assertEqual((rel["item"], rel["blocked_by"]), (tp.uid(21), ["ACME-22", "ACME-23"]))
        p = self.plan(doc=self.relations_doc(row(21, description_html=text, blocked_by=[22, 23]), row(22, labels=["for:lead"]), row(23, labels=["for:lead"])))
        self.assertEqual([u for u in p["plane_updates"] if u.get("blocked_by")], [], "written once: the relations hold them now")
        p = self.plan(row(21, description_html=text), row(22, labels=["for:lead"]), row(23, labels=["for:lead"]))
        self.assertEqual([u for u in p["plane_updates"] if u.get("blocked_by")], [], "a broker that does not say `relations`: nothing is sent")

    def test_this_week_s_cycle_goes_first_and_is_counted(self):
        """Blockers first, then this week's cycle, then next, then
        priority, then age; the tick says how much of the week is promoted."""
        rows = [row(21, created_at=fx.ago(days=9), priority="high"), row(22, created_at=fx.ago(days=1), cycle="next"),
                row(23, created_at=fx.ago(days=2), cycle="current")]
        p = self.plan(*rows)
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-23", "ACME-22"], "per_tick 2: this week, then next, before priority")
        self.assertIn("This week's cycle: 1 of its 1 open item(s) promoted (1 this tick).", p["groom_report"])

    def test_a_parent_with_an_open_part_is_never_promoted(self):
        """Its parts are done first; once none is open, it is an
        ordinary item again."""
        p = self.plan(row(21), row(22, parent=21, labels=["for:lead"]))
        self.assertEqual(self.filed(p), [])
        self.assertIn("1 has open sub-items (its parts are done first)", self.note(p))
        (action,) = self.filed(self.plan(row(21)))
        self.assertEqual(action["item"]["ref"], "ACME-21", "no open part: promoted")

    def test_engine_and_lab_words_decide_nothing(self):
        p = self.plan(row(name="Stop the lab cluster's ghost sessions from timing out in the engine",
                          description_html=GOOD.replace("The parser drops", "The engine's session parser in the lab drops")))
        (action,) = self.filed(p)
        self.assertEqual((action["item"]["ref"], action["repo"]), ("ACME-21", "app"), "it names its repository and passes every check")

    def test_waits_on_lines_hold_an_item_on_the_coordinators_lane_until_they_hold(self):
        def text(line):
            return GOOD + f"<p><code>waits-on: {line}</code></p>"
        self.gh.pulls[("app", 7)] = fx.pull(7, 0, "app")
        p = self.plan(row(description_html=text("pr app#7 merged")))
        (lane,) = [u for u in p["plane_updates"] if u.get("lane")]
        self.assertEqual((lane["lane"], lane["key"][:11]), ("for:coordinator", "lane/waits/"))
        self.assertIn("pr app#7 merged", lane["text"])
        self.assertEqual(self.filed(p), [])
        self.gh.pulls[("app", 7)]["merged_at"] = fx.ago(hours=1)
        (action,) = self.filed(self.plan(row(description_html=text("pr app#7 merged"))))
        self.assertEqual(action["item"]["ref"], "ACME-21", "once it holds, an ordinary item")
        for line, ready in (("date 2020-01-01", True), ("date 2999-01-01", False), ("owner-step r2-bucket-token", False), ("coordinator lab", False),
                            ("ticket ACME-99 done", True), ("ticket ACME-22 done", False)):
            rows = [row(description_html=text(line))] + ([row(22, labels=["for:lead"])] if line.endswith("ACME-22 done") else [])
            self.assertEqual(bool(self.filed(self.plan(*rows))), ready, line)

    def test_the_repository_from_the_code(self):
        self.gh.trees = {"app": ["src/parser.py", "tests/test_parser.py"], "paused": ["src/other.py"]}
        text = GOOD.replace("Repository: app. ", "Change `src/parser.py`. ")
        p = self.plan(row(description_html=text))
        (action,) = self.filed(p)
        self.assertEqual(action["repo"], "app")

    def test_done_items_are_closed_with_the_evidence(self):
        pulls = [{"repo": "app", "number": 88, "title": "Keep a file's last line", "merged_at": fx.ago(hours=4),
                  "body": "Closes ACME-21\n\n**What was delivered**\n> The parser keeps the last line.\n"}]
        p = self.plan(row(), pulls=pulls)
        self.assertEqual(self.filed(p), [])
        (done,) = [u for u in p["plane_updates"] if u["key"].startswith("done/")]
        self.assertEqual((done["key"], done["state"]), ("done/app/88", "group:completed"))
        self.assertIn("app#88 was merged on", done["text"])
        self.assertIn("The parser keeps the last line.", done["text"])

    def test_a_title_that_names_the_item_in_brackets_closes_it(self):
        pulls = [{"repo": "app", "number": 89, "title": "Keep a file's last line (ACME-21)", "merged_at": fx.ago(hours=1), "body": ""},
                 {"repo": "app", "number": 90, "title": "More on the parser (ACME-21 follow-up)", "merged_at": fx.ago(hours=1), "body": ""}]
        p = self.plan(row(), pulls=pulls)
        self.assertEqual(self.filed(p), [])
        self.assertEqual([u["key"] for u in p["plane_updates"] if u["key"].startswith("done/")], ["done/app/89"])
        p = self.plan(row(), pulls=pulls[1:])
        self.assertEqual([u["key"] for u in p["plane_updates"] if u["key"].startswith("done/")], [], "a follow-up finishes nothing")

    def test_an_open_pull_request_puts_the_item_in_review_and_it_is_not_promoted(self):
        open_pulls = [{"repo": "app", "number": 91, "title": "Keep a file's last line (ACME-21)", "merged_at": None, "body": "", "created_at": fx.ago(hours=2)}]
        p = self.plan(row(), open_pulls=open_pulls)
        self.assertEqual(self.filed(p), [])
        (review,) = [u for u in p["plane_updates"] if u["key"].startswith("review/")]
        self.assertEqual((review["key"], review["state"]), ("review/app/91", "group:started"), "no review state configured: a waiting item goes In Progress")
        self.assertIn("app#91 is open", review["text"])
        started = {"name": "In Progress", "group": "started"}
        p = self.plan(row(state=started, updated_at=fx.ago(hours=1), description_html=None), open_pulls=open_pulls)
        (review,) = [u for u in p["plane_updates"] if u["key"].startswith("review/")]
        self.assertEqual(review["state"], "", "never moved back or sideways")
        self.assertIn("open pull request", self.note(p))

    def test_a_part_moves_the_item_in_progress_and_never_closes_it(self):
        pulls = [{"repo": "app", "number": 93, "title": "The store side (ACME-21, part)", "merged_at": fx.ago(hours=1), "body": ""}]
        p = self.plan(row(), pulls=pulls)
        self.assertEqual(self.filed(p), [])
        (part,) = [u for u in p["plane_updates"] if u["key"].startswith("part/")]
        self.assertEqual((part["key"], part["state"]), ("part/app/93", "group:started"))
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("done/")], [])

    def test_an_item_the_backlog_did_not_list_is_closed_by_its_reference(self):
        pulls = [{"repo": "app", "number": 92, "title": "The new screen (ACME-1500)", "merged_at": fx.ago(hours=1), "body": ""}]
        doc = document(row())
        doc["projects"][0]["backlog_more"] = 400
        p = self.plan(pulls=pulls, doc=doc)
        (done,) = [u for u in p["plane_updates"] if u["key"] == "done/app/92"]
        self.assertEqual((done["item"], done["project"], done["state"]), ("ref:ACME-1500", "ACME", "group:completed"))
        p = self.plan(row(), pulls=pulls)
        self.assertEqual([u for u in p["plane_updates"] if u["key"] == "done/app/92"], [], "every open item listed: an unlisted one is not open")

    def test_stale_items_are_asked_about_then_returned(self):
        started = {"name": "In Progress", "group": "started"}
        p = self.plan(row(state=started, updated_at=fx.ago(days=9), description_html=None))
        (ask,) = p["plane_updates"]
        self.assertTrue(ask["key"].startswith("stale/"))
        p = self.plan(row(state=started, updated_at=fx.ago(days=9), asked_at=fx.ago(days=9), description_html=None))
        (back,) = p["plane_updates"]
        self.assertEqual((back["key"][:9], back["state"]), ("returned/", "group:unstarted"))

    def test_an_item_handed_to_a_ghost_before_never_comes_back_this_way(self):
        self.ledger(tp.ledger_line(n=21, at=fx.ago(days=20)))
        self.assertEqual(self.filed(self.plan(row())), [])

    def test_nothing_without_the_policy_or_the_broker(self):
        self.assertEqual(self.filed(self.plan(row(), policy=pol(extra=""))), [])
        doc = document(row())
        del doc["groom"]
        self.assertEqual(self.filed(self.plan(doc=doc)), [], "a broker from before grooming")


class Words(tp.Base):
    """The lead writes the missing "Done when" (lead/wording.py): the tick
    lists the items for it, checks the line by code, and the broker appends
    it; never a question to a person."""

    NO_DONE = GOOD.replace("Done when: a test reads a file without a final newline and gets every line.", "")

    def plan(self, *rows, requests=()):
        policy = pol()
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=document(*rows), ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": list(requests), "policy": policy, "autostart": True})

    def request(self, body="a test reads a file without a final newline and gets every line.", n=21, request_id="d" * 32):
        return {"request_id": request_id, "business": "acme", "kind": "words", "repo": "", "title": "Done when for ACME-21: keep the last line",
                "body": body, "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_words", "quote": "Done when for ACME-21"},
                "agreement": "agreed", "decided_at": "2026-11-30T20:00:00Z", "target": "words", "key": f"plane/{tp.uid(n)}", "decision": "done_when"}

    def test_the_shape_of_a_line(self):
        self.assertEqual(groom.done_shape("a test reads a file without a final newline and gets every line."), "")
        for bad, why in (("short", "not one line"), ("It is done when everyone is happy with how it looks overall.", "nothing anyone could check"),
                         ("the page at https://x.example shows it, which anyone can check", "an address"), ("a. b. c. d. the test passes.", "more than three")):
            self.assertIn(why, groom.done_shape(bad), bad)

    def test_an_item_without_it_is_listed_for_the_lead_not_asked_about(self):
        p = self.plan(row(description_html=self.NO_DONE))
        (entry,) = p["groom_words"]
        self.assertEqual((entry["key"], entry["ref"], entry["repo"]), (f"plane/{tp.uid(21)}", "ACME-21", "app"))
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("askwords/")], [], "no question to a person")

    def test_the_leads_line_is_checked_and_appended(self):
        p = self.plan(row(description_html=self.NO_DONE), requests=[self.request()])
        (added,) = [u for u in p["plane_updates"] if u.get("done_when")]
        self.assertEqual(added["done_when"], "a test reads a file without a final newline and gets every line.")
        self.assertIn('"Done when: a test reads', added["text"])
        self.assertIn({"request_id": "d" * 32, "outcome": "never", "rule": "words.added", "repo": "", "issue": 0}, p["lead_results"])
        self.assertEqual(len(self.filed(p)), 1, "with its line the item is decision-ready in the same pass")

    def test_a_line_that_fails_the_check_is_refused(self):
        p = self.plan(row(description_html=self.NO_DONE), requests=[self.request(body="It is done when everyone agrees it looks good now.")])
        self.assertEqual([u for u in p["plane_updates"] if u.get("done_when")], [])
        self.assertIn("words.refused", [r["rule"] for r in p["lead_results"]])

    def test_a_line_for_an_item_no_longer_open(self):
        p = self.plan(row(n=22), requests=[self.request(n=21)])
        self.assertIn("words.gone", [r["rule"] for r in p["lead_results"]])


if __name__ == "__main__":
    unittest.main()


class WordsFeed(unittest.TestCase):
    def test_the_feed_carries_every_item_the_planner_asks_the_lead_to_word(self):
        """2 Dec 2026: the planner chose 24 (#1070) and the feed cut them to 4,
        so the lead wrote 3 lines while 82 items waited for one."""
        from agentlib import feed
        words = [{"key": f"plane/{n:08d}-0000-4000-8000-000000000000", "ref": f"BROMI-{n}", "repo": "app", "title": f"Item {n}",
                  "what": "What it is.", "why": "", "if_accepted": "", "details": ""} for n in range(30)]
        self.assertEqual(planner.GROOM_WORDS_ASKED, feed.FOR_WORDS, "the feed carries what the planner asks")
        built = feed._Feed(fx.cfg(), None, {"groom_words": words}, (), NOW, True).for_words()
        self.assertEqual([w["ref"] for w in built], [f"BROMI-{n}" for n in range(feed.FOR_WORDS)])


class ShortTitle(unittest.TestCase):
    def test_a_title_within_the_standard_in_its_own_words(self):
        from agentlib import ticketstyle
        cases = {
            "Fix the parser": "Fix the parser",
            "Build Pages: live pages and dashboards an agent makes on the fly, with widgets on connected data":
                "Build Pages: live pages and dashboards an agent makes on the fly",
            "When one ticket of a project merges, the next is readied: for Linear too, and in the project's own order":
                "When one ticket of a project merges, the next is readied",
            "Merge the event stream and stop the screens and VECTOR asking on a timer":
                "Merge the event stream and stop the screens and VECTOR asking",
        }
        for title, short in cases.items():
            self.assertEqual(groom.short_title(title), short, title)
            self.assertLessEqual(len(groom.short_title(title)), ticketstyle.MAX_TITLE)
