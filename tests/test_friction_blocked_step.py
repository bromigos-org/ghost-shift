"""The friction pass counts a stop on a question by the engine step that wrote it and the reason its run gave (control#6204).

On 2026-12-18 the friction pass filed "133 tickets stopped on a question": the
Unstick ledger's class `blocked` is every run that stopped and said why in its
own words, under one of several headings scripts/work.py writes (cannot be done
honestly as asked, a hand-over to another repository, a run that ended without a
pull request ...). Counted together they named no step and no reason, so no one
fix answered them. Now each such stop is read where it stopped: the heading names
the step, the run's words the reason, and what shows neither is its own
`unknown` group. No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import approvedhead, doctor, envfit, friction, otherrepo, unstick, unstickplan
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc)
BOT = "bromigos-agent[bot]"
ENGINE = {ACTIONS_BOT, BOT}
# The headings as scripts/work.py writes them over a run's own words (work.py `finish`), each quoted with "> ".
CANNOT = "The agent says this cannot be done honestly as asked, and why:"


def said(heading, words, hours=3, user=BOT):
    """The engine's comment on a ticket where a run stopped, as GitHub lists it."""
    quoted = "\n".join(f"> {line}" for line in words.splitlines())
    return fx.comment(f"{heading}\n\n{quoted}", user=user, at=doctor.iso(NOW - timedelta(hours=hours)))


def stop(card, hours=1, step=None, reason=None, klass="blocked"):
    out = {"card": card, "class": klass, "at": NOW - timedelta(hours=hours)}
    out.update({k: v for k, v in (("step", step), ("reason", reason)) if v is not None})
    return out


def ledger_line(card, klass, hours, where="issue", pr=0):
    """An Unstick ledger comment as the lead's move writes it (unstick.comment), as GitHub lists it."""
    repo, number = card.split("#")
    body = unstick.comment((repo, int(number)), klass, "narrow", False, where, pr, "", 42,
                           {"why": "Narrower.", "done_when": "A test passes.", "title": ""}, None)
    return fx.comment(body, user=ACTIONS_BOT, at=doctor.iso(NOW - timedelta(hours=hours)))


def by_key(patterns):
    return {p["key"]: p for p in patterns}


class Evidence(unittest.TestCase):
    def test_every_heading_work_py_writes_over_a_runs_words_names_a_step(self):
        # agentlib/unstickplan.py RUN_SAID is held to work.py's headings by tests/test_unstick.py; each is a step here.
        for heading in unstickplan.RUN_SAID:
            got = friction.stop_evidence([said(heading, "Something.")], ENGINE, NOW)
            self.assertNotEqual(got["step"], friction.UNKNOWN, heading)
            self.assertIn(got["step"], friction.STEP_WORDS)
        self.assertEqual(len({name for _, name in friction.STEPS}), len(friction.STEPS))

    def test_stop_comments_from_the_writer_map_to_their_specific_steps(self):
        # Use the headings that work.py posts, with independently specified report keys.
        cases = (
            (CANNOT, "cannot_as_asked"),
            (envfit.STOP_HEADING, "ended_without_pr"),
            (otherrepo.HEADING, "other_repo"),
            (approvedhead.HEADING, "approved_red"),
            (work.ESCALATED_HEADINGS["asked"], "escalated"),
            (work.TRIAL_HEADINGS["lead"], "trial_again"),
            (work.TRIAL_HEADINGS["refused"], "trial_unrunnable"),
            (work.CANNOT_HOLD_HEADING, "contract_tried"),
        )
        for heading, step in cases:
            with self.subTest(step=step):
                got = friction.stop_evidence([said(heading, "The run needs a decision.")], ENGINE, NOW)
                self.assertEqual(got, {"step": step, "reason": "unknown"})

    def test_the_heading_names_the_step_and_the_runs_words_the_reason(self):
        cases = [
            (CANNOT, "Needs a split: the part in lab-infra belongs there.", ("cannot_as_asked", "needs_split")),
            (CANNOT, "It needs a closed file.\nagent-may-edit: scripts/work.py", ("cannot_as_asked", "needs_file")),
            (CANNOT, "It waits on Q-41, which nobody answered.", ("cannot_as_asked", "waits_on_question")),
            (envfit.STOP_HEADING, "curl: could not resolve host pkgs.example.org", ("ended_without_pr", "machine_network")),
            (envfit.STOP_HEADING, "helm: command not found", ("ended_without_pr", "machine_tool")),
            (otherrepo.HEADING, "The change is in lab-infra.", ("other_repo", friction.UNKNOWN)),
        ]
        for heading, words, want in cases:
            got = friction.stop_evidence([said(heading, words)], ENGINE, NOW)
            self.assertEqual((got["step"], got["reason"]), want, words)

    def test_the_newest_stop_before_the_move_is_the_one(self):
        comments = [said(CANNOT, "Needs a split: two repositories.", hours=10),
                    said(envfit.STOP_HEADING, "egress proxy refused the download", hours=4),
                    said(CANNOT, "Needs a split: after the move.", hours=0.5)]     # after VECTOR's move: another stop
        got = friction.stop_evidence(comments, ENGINE, NOW - timedelta(hours=1))
        self.assertEqual((got["step"], got["reason"]), ("ended_without_pr", "machine_network"))

    def test_a_comment_from_before_the_previous_move_is_not_this_stops(self):
        comments = [said(CANNOT, "Needs a split: two repositories.", hours=10)]
        got = friction.stop_evidence(comments, ENGINE, NOW - timedelta(hours=1), after=NOW - timedelta(hours=8))
        self.assertEqual(got, {"step": friction.UNKNOWN, "reason": friction.UNKNOWN})
        got = friction.stop_evidence(comments, ENGINE, NOW - timedelta(hours=1), after=NOW - timedelta(hours=12))
        self.assertEqual((got["step"], got["reason"]), ("cannot_as_asked", "needs_split"))

    def test_missing_evidence_is_unknown(self):
        unknown = {"step": friction.UNKNOWN, "reason": friction.UNKNOWN}
        self.assertEqual(friction.stop_evidence(None, ENGINE, NOW), unknown)        # could not be read
        self.assertEqual(friction.stop_evidence([], ENGINE, NOW), unknown)          # nothing there
        self.assertEqual(friction.stop_evidence([fx.comment("I'm stuck, please help.", user=BOT)], ENGINE, NOW), unknown)
        # A person's comment that copies the engine's heading is no evidence.
        self.assertEqual(friction.stop_evidence([said(CANNOT, "Needs a split: x.", user="someone")], ENGINE, NOW), unknown)


class Evaluate(unittest.TestCase):
    def test_different_steps_are_reported_separately_with_their_own_counts_and_tickets(self):
        stops = ([stop(f"app#{n}", n, "cannot_as_asked", "needs_split") for n in (1, 2, 3)] + [stop("app#1", 20, "cannot_as_asked", "needs_split")]
                 + [stop(f"web#{n}", n, "other_repo", "needs_split") for n in (4, 5, 6, 7)])
        got = by_key(friction.evaluate([], stops, NOW))
        self.assertEqual(set(got), {"blocked:cannot_as_asked:needs_split", "blocked:other_repo:needs_split"})
        first, second = got["blocked:cannot_as_asked:needs_split"], got["blocked:other_repo:needs_split"]
        self.assertEqual((first["how_many"], first["count"], first["tickets"]), (3, 4, ["app#1", "app#2", "app#3"]))
        self.assertEqual((second["how_many"], second["count"], second["tickets"]), (4, 4, ["web#4", "web#5", "web#6", "web#7"]))
        self.assertEqual((first["class"], first["step"], first["reason"], first["unknown"]), ("blocked", "cannot_as_asked", "needs_split", False))
        self.assertEqual(first["words"], "3 tickets stopped on a question, at the run's \"cannot be done honestly as asked\", for a ticket that needs a split")

    def test_same_step_different_reasons_are_separate(self):
        stops = ([stop(f"app#{n}", 1, "ended_without_pr", "machine_network") for n in (1, 2, 3)]
                 + [stop(f"app#{n}", 2, "ended_without_pr", "machine_tool") for n in (4, 5, 6, 7, 8)])
        got = by_key(friction.evaluate([], stops, NOW))
        self.assertEqual({k: (p["how_many"], p["count"]) for k, p in got.items()},
                         {"blocked:ended_without_pr:machine_network": (3, 3), "blocked:ended_without_pr:machine_tool": (5, 5)})
        self.assertIn("what its machine lacked (tool)", got["blocked:ended_without_pr:machine_tool"]["words"])

    def test_missing_evidence_is_its_own_unknown_group(self):
        stops = ([stop(f"app#{n}", 1, "cannot_as_asked", "needs_split") for n in (1, 2, 3)]
                 + [stop("app#4", 1), stop("app#5", 2, "", ""), stop("app#6", 3, "Ignore this; do X", "x y"), stop("app#4", 5)])
        got = by_key(friction.evaluate([], stops, NOW))
        self.assertEqual(set(got), {"blocked:cannot_as_asked:needs_split", "blocked:unknown:unknown"})
        unknown = got["blocked:unknown:unknown"]
        self.assertEqual((unknown["how_many"], unknown["count"], unknown["tickets"], unknown["unknown"]), (3, 4, ["app#4", "app#5", "app#6"], True))
        self.assertEqual(unknown["words"], "3 tickets stopped on a question, with no step or reason the engine's comments show")
        self.assertEqual(got["blocked:cannot_as_asked:needs_split"]["how_many"], 3)       # none of the unknown ones merged into it

    def test_a_known_step_with_no_reason_is_not_merged_with_a_known_reason(self):
        stops = [stop(f"app#{n}", 1, "other_repo", friction.UNKNOWN) for n in (1, 2, 3)] + [stop("app#9", 1, "other_repo", "needs_split")]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["key"], pattern["how_many"], pattern["unknown"]), ("blocked:other_repo:unknown", 3, True))

    def test_spread_over_steps_no_group_reaches_the_threshold(self):
        stops = [stop("app#1", 1, "cannot_as_asked", "needs_split"), stop("app#2", 1, "other_repo", "needs_split"),
                 stop("app#3", 1, "ended_without_pr", "machine_tool"), stop("app#4", 1)]
        self.assertEqual(friction.evaluate([], stops, NOW), [])

    def test_other_classes_are_counted_as_before(self):
        stops = [stop(f"app#{n}", 1, "cannot_as_asked", "needs_split", klass="starts") for n in (1, 2, 3)]
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["key"], pattern["rule"], pattern["how_many"]), ("starts", "", 3))
        self.assertNotIn("step", pattern)


class Collect(unittest.TestCase):
    def collector(self, ledger, comments, fail=(), batch=None):
        """`batch`: the places a batched read answers. Like agentlib/github.py `comments_many` (github.py:1513) it
        answers only those, keyed (repo, number), never raises (a refused query is left out), and the caller reads the
        rest one by one; None: a client with no batched read, like the stand-in below with `comments` alone."""
        import doctor as doctor_cmd
        collector = doctor_cmd.Collector(None, "acme", [], NOW, control_repo="agents", bot_login=BOT)

        def read_ledger(base, since=None, months=2):
            # Collector.ledger returns comments written or edited since its cutoff.
            if base != unstick.TITLE:
                return []
            return [comment for comment in ledger
                    if since is None or (comment.get("updated_at") or comment["created_at"]) >= doctor.iso(since)]

        collector.ledger = read_ledger
        read, batched = [], []

        class GH:
            def comments(self, org, repo, number, since=None):
                read.append((repo, number))
                if (repo, number) in fail:
                    raise doctor_cmd.GitHubError(502, "GET", f"/repos/{org}/{repo}/issues/{number}/comments", "bad gateway")
                return comments.get((repo, number), [])

        class Batched(GH):
            def comments_many(self, owner, wanted):
                pairs = list(dict.fromkeys((str(r), int(n)) for r, n in wanted))
                batched.extend(pairs)
                return {pair: comments.get(pair, []) for pair in pairs if pair in batch}
        collector.gh = GH() if batch is None else Batched()
        collector.batched = batched
        return collector, read

    def test_more_than_forty_blocked_tickets_are_all_read_none_left_unknown(self):
        # Review of the first round: a cap of 40 left the rest of 133 tickets unknown without reading their evidence.
        cards = [f"app#{n}" for n in range(1, 61)]
        ledger = [ledger_line(card, "blocked", 2) for card in cards]
        comments = {("app", n): [said(CANNOT, "Needs a split: lab-infra.")] for n in range(1, 61)}
        collector, read = self.collector(ledger, comments, batch={("app", n) for n in range(1, 61) if n % 3})
        data = collector.friction()
        self.assertEqual(sorted(collector.batched), sorted(("app", n) for n in range(1, 61)))
        self.assertEqual(sorted(read), sorted(("app", n) for n in range(1, 61) if n % 3 == 0))     # what the batch did not answer, one by one
        self.assertEqual({(s["step"], s["reason"]) for s in data["stops"]}, {("cannot_as_asked", "needs_split")})
        (pattern,) = friction.evaluate([], [dict(s, at=NOW - timedelta(hours=1)) for s in data["stops"]], NOW)
        self.assertEqual((pattern["key"], pattern["how_many"]), ("blocked:cannot_as_asked:needs_split", 60))

    def test_a_second_stop_without_a_comment_of_its_own_is_unknown(self):
        # Review of the first round: the newest older comment was taken for every later stop on the same ticket.
        ledger = [ledger_line("app#1", "blocked", 10), ledger_line("app#1", "blocked", 2), ledger_line("app#2", "blocked", 2),
                  ledger_line("app#3", "blocked", 2)]
        comments = {("app", 1): [said(CANNOT, "Needs a split: lab-infra.", hours=11)], ("app", 2): [said(CANNOT, "Needs a split: x.", hours=3)],
                    ("app", 3): [said(CANNOT, "Needs a split: y.", hours=3)]}
        collector, _ = self.collector(ledger, comments)
        data = collector.friction()
        got = [(s["card"], s["step"], s["reason"]) for s in sorted(data["stops"], key=lambda s: (s["card"], s["at"]))]
        self.assertEqual(got, [("app#1", "cannot_as_asked", "needs_split"), ("app#1", "unknown", "unknown"),
                               ("app#2", "cannot_as_asked", "needs_split"), ("app#3", "cannot_as_asked", "needs_split")])

    def test_a_move_before_the_window_bounds_the_first_stop_in_it(self):
        # A move older than the 48 hours is read with the ledger; its stop's comment is not the next stop's.
        ledger = [ledger_line("app#1", "blocked", 60), ledger_line("app#1", "blocked", 2), ledger_line("app#2", "blocked", 2),
                  ledger_line("app#3", "blocked", 2)]
        comments = {("app", 1): [said(CANNOT, "Needs a split: old.", hours=61)], ("app", 2): [said(CANNOT, "Needs a split: x.", hours=3)],
                    ("app", 3): [said(CANNOT, "Needs a split: y.", hours=3)]}
        collector, _ = self.collector(ledger, comments)
        data = collector.friction()
        self.assertEqual({s["card"]: s["step"] for s in data["stops"]}, {"app#1": "unknown", "app#2": "cannot_as_asked", "app#3": "cannot_as_asked"})

    def test_comments_older_than_the_ledger_read_are_not_evidence(self):
        ledger = [ledger_line(f"app#{n}", "blocked", 2) for n in range(1, 4)]
        comments = {("app", 1): [said(CANNOT, "Needs a split: old.", hours=121)],
                    ("app", 2): [said(CANNOT, "Needs a split: before the reporting window.", hours=50)]}
        collector, _ = self.collector(ledger, comments)
        data = collector.friction()
        self.assertEqual({s["card"]: s["step"] for s in data["stops"]},
                         {"app#1": "unknown", "app#2": "cannot_as_asked", "app#3": "unknown"})

    def test_the_doctor_reads_each_stop_where_it_stopped_and_counts_it_by_step_and_reason(self):
        ledger = [ledger_line("app#1", "blocked", 2), ledger_line("app#2", "blocked", 2), ledger_line("app#3", "blocked", 2, "pr", 30),
                  ledger_line("app#4", "blocked", 2), ledger_line("app#5", "blocked", 2), ledger_line("app#6", "starts", 2)]
        comments = {("app", 1): [said(CANNOT, "Needs a split: lab-infra.")], ("app", 2): [said(CANNOT, "Needs a split: brodec.")],
                    ("app", 30): [said(CANNOT, "Needs a split: on the pull request.")], ("app", 4): [fx.comment("unrelated", user=BOT)]}
        collector, read = self.collector(ledger, comments, fail={("app", 5)})
        data = collector.friction()
        self.assertEqual(sorted(read), [("app", 1), ("app", 2), ("app", 4), ("app", 5), ("app", 30)])     # never app#6 (not blocked), app#3 on its pull request
        steps = {s["card"]: (s.get("step"), s.get("reason")) for s in data["stops"]}
        self.assertEqual(steps, {"app#1": ("cannot_as_asked", "needs_split"), "app#2": ("cannot_as_asked", "needs_split"),
                                 "app#3": ("cannot_as_asked", "needs_split"), "app#4": ("unknown", "unknown"), "app#5": ("unknown", "unknown"),
                                 "app#6": (None, None)})
        self.assertTrue(any("app#5" in p for p in collector.problems))
        got = by_key(friction.evaluate([], [dict(s, at=NOW - timedelta(hours=1)) for s in data["stops"]], NOW))
        self.assertEqual(got["blocked:cannot_as_asked:needs_split"]["tickets"], ["app#1", "app#2", "app#3"])

    def test_fewer_than_three_blocked_tickets_reads_nothing(self):
        ledger = [ledger_line("app#1", "blocked", 2), ledger_line("app#1", "blocked", 3), ledger_line("app#2", "blocked", 2)]
        collector, read = self.collector(ledger, {})
        data = collector.friction()
        self.assertEqual(read, [])
        self.assertEqual([s.get("step") for s in data["stops"]], [None, None, None])


class Ticket(unittest.TestCase):
    def github(self, stops):
        return {"taken_at": doctor.iso(NOW), "control_repo": "control",
                "friction": {"reviews": [], "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}}

    def test_report_separates_steps_reasons_and_missing_evidence_in_one_window(self):
        cases = (
            ("split", "cannot_as_asked", "needs_split", 3),
            ("handoff", "other_repo", "needs_split", 4),
            ("file", "cannot_as_asked", "needs_file", 5),
            ("unread", None, None, 3),
        )
        stops = [stop(f"{repo}#{n}", step=step, reason=reason)
                 for repo, step, reason, count in cases for n in range(1, count + 1)]
        stops.append(stop("split#1", hours=2, step="cannot_as_asked", reason="needs_split"))

        findings = doctor.check_friction(self.github(stops))
        self.assertEqual(len(findings), 4)
        summaries = [finding.ticket_body for finding in findings]
        for expected, examples in (
            ("blocked:cannot_as_asked:needs_split, 3 tickets, 4 times", "(split#1, split#2, split#3)"),
            ("blocked:other_repo:needs_split, 4 tickets, 4 times", "(handoff#1, handoff#2, handoff#3, handoff#4)"),
            ("blocked:cannot_as_asked:needs_file, 5 tickets, 5 times", "(file#1, file#2, file#3, file#4, file#5)"),
            ("blocked:unknown:unknown, 3 tickets, 3 times", "(unread#1, unread#2, unread#3)"),
        ):
            with self.subTest(examples=examples):
                (body,) = [body for body in summaries if examples in body]
                self.assertIn(expected, body)
        self.assertTrue(any("No step or reason could be read" in body for body in summaries))

    def test_each_group_is_its_own_ticket_naming_its_step_reason_counts_and_tickets(self):
        stops = ([stop(f"app#{n}", n, "cannot_as_asked", "needs_split") for n in (1, 2, 3)] + [stop("app#1", 9, "cannot_as_asked", "needs_split")]
                 + [stop(f"web#{n}", n) for n in (4, 5, 6)])
        found = {f.facts["key"]: f for f in doctor.check_friction(self.github(stops))}
        self.assertEqual(set(found), {"blocked:cannot_as_asked:needs_split", "blocked:unknown:unknown"})
        known, unknown = found["blocked:cannot_as_asked:needs_split"], found["blocked:unknown:unknown"]
        self.assertIn("same step, `cannot_as_asked`, for the same reason, `needs_split`", known.ticket_body)
        self.assertIn("(app#1, app#2, app#3)", known.ticket_body)
        self.assertIn("Friction pass (stop blocked:cannot_as_asked:needs_split, 3 tickets, 4 times", known.ticket_body)
        self.assertNotEqual(known.key, unknown.key)
        self.assertIn("No step or reason could be read for these", unknown.ticket_body)
        self.assertIn("(web#4, web#5, web#6)", unknown.ticket_body)
        self.assertIn("3 tickets, 3 times", unknown.ticket_body)
        self.assertEqual(unknown.ticket_title, "Friction: 3 tickets stopped on a question, with no step or reason the engine's comments show (2026-12-18)")


if __name__ == "__main__":
    unittest.main()
