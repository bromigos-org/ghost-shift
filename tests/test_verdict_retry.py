"""A finished review whose verdict write meets GitHub's rate limit is not
lost (ticket 1230, control#3791): end to end, from the report step to the
tick after next.

test_kept_verdict.py checks each step on its own, with an artifact built by
hand (`kept_zip`). This test joins the real steps: review.py `report` meets
`403 API rate limit exceeded for installation` on its write to the Reviews
ledger and keeps the verdict in its run's artifact; the file it wrote,
packed the way review.yml's upload step packs it (the one file at the zip's
root, GitHub's sha256 digest on the record), is what the next tick's planner
reads. That tick plans no new review and Act writes the kept verdict to the
ledger; the tick after that counts it and merges the approved head.
"""

import hashlib
import io
import json
import os
import unittest
import zipfile
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, NOW, SHA, FakeGitHub
from test_kept_verdict import ControlRepo, limited
from test_review_and_schedule import Base

import act as act_script
import review
from agentlib import keptverdict, markers, planner
from agentlib.github import ACTIONS_BOT


class VerdictRetry(Base):
    """One review run, a rate-limited write, and the two ticks after it."""

    module = review

    def setUp(self):
        super().setUp()
        # The review run as GitHub lists it: our own review.yml on the
        # default branch, dispatched for app#12 at SHA (starts.run_checks_out).
        self.run = fx.register(7_100_000 + len(fx.RUN_INFOS), "review.yml", f"review app#12 {SHA}")
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=SHA, IN_ACCOUNT="1", GITHUB_RUN_ID=str(self.run),
                 RUN_URL=f"https://github.com/acme/control/actions/runs/{self.run}")
        self.gh.pulls[("app", 12)] = fx.pull(12, 7)
        self.assertEqual(review.fetch(), 0)
        self.put("agent-review", "engine.json", {"status": "ok", "note": "", "engine": "gate"})
        self.put("agent-review", "answer.txt", fx.answer("approve", "low", ["Does what #7 asks."],
                                                        reviewed=json.loads(self.get("agent-review", "meta.json"))["changed"]))

    # -- the review run ---------------------------------------------------
    def report_rate_limited(self):
        """The report step, whose ledger write GitHub refuses for two hours."""
        repo = ControlRepo([limited(2 * 3600)])
        self.tokens["CONTROL_TOKEN"] = repo.client
        with repo.opener():
            code = review.report()
        return code, repo

    def uploaded(self):
        """The artifact review.yml's "Keep the unwritten verdict" step uploads:
        the one file the report step wrote, at the zip's root, and GitHub's
        record of it with the sha256 digest it reports."""
        path = os.path.join(self.tmp.name, keptverdict.FOLDER, keptverdict.FILE)
        with open(path, "rb") as handle:
            data = handle.read()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(keptverdict.FILE, data)
        raw = buffer.getvalue()
        record = {"id": self.run + 7, "name": f"{keptverdict.ARTIFACT}-{self.run:016x}", "created_at": markers.iso(NOW),
                  "digest": f"sha256:{hashlib.sha256(raw).hexdigest()}"}
        return record, raw, json.loads(data)

    # -- the ticks after it -----------------------------------------------
    def lab(self, task):
        """The repositories as the next tick reads them: the pull request,
        green, an empty Reviews ledger, the work's start for `task`, and the
        review run, which ended in failure."""
        lab = FakeGitHub()
        lab.add_repo("app")
        lab.add_repo(CONTROL)
        pull = lab.add_pull("app", 12, 7)
        lab.checks[("app", pull["head"]["sha"])] = [fx.check()]
        lab.state_issue("Reviews", 2, [])
        lab.run_ledger(fx.started("app", 7, epoch="0", task=task))
        lab.runs.append(dict(fx.RUN_INFOS[self.run], conclusion="failure"))
        return lab

    def tick(self, lab):
        return planner.build_plan(fx.cfg(), lab, NOW, 2, ())

    def act(self, lab, plan):
        actor = act_script.Actor(fx.cfg(), lab, lab, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}), mock.patch.object(act_script.runtime, "now", lambda: NOW):
            actor.run({"actions": plan["actions"]})
        return actor

    def test_a_rate_limited_verdict_is_kept_and_published_on_a_later_tick_without_a_new_review(self):
        # 1. The review run: its write meets the limit, so it keeps the verdict and fails.
        code, repo = self.report_rate_limited()
        self.assertEqual(code, 1)
        self.assertEqual(repo.written, [], "the ledger write was refused")
        record, raw, document = self.uploaded()
        kept = markers.parse_review_marker(document["comment"])
        self.assertEqual((kept["verdict"], kept["risk"], kept["sha"], kept["run"]), ("approve", "low", SHA, str(self.run)))

        # 2. The next tick: it finds the kept verdict and plans its write, and no new review.
        lab = self.lab(document["binding"]["task_hash"])
        lab.artifacts[(self.run, keptverdict.ARTIFACT)] = (record, raw)
        plan = self.tick(lab)
        app = [a for a in plan["actions"] if a.get("repo") == "app"]
        self.assertEqual([a["type"] for a in app], ["kept_verdict"], app)
        actor = self.act(lab, plan)
        self.assertEqual(actor.results[-1][0], "kept verdict written")
        self.assertEqual([d for d in lab.did("dispatch") if d[1] == "review.yml"], [], "the review is not run again")
        # Exactly one write, and it went to the control repository's Reviews ledger (issue 2).
        writes = [entry[1:] for entry in lab.log if entry[0] == "comment"]
        self.assertEqual([(name, number) for name, number, _body in writes], [(CONTROL, 2)], writes)
        ((_name, _number, published),) = writes
        fields = markers.parse_review_marker(published)
        self.assertEqual((fields["verdict"], fields["sha"], fields["run"], fields["posted"]),
                         ("approve", SHA, str(self.run), str(fx.TICK_RUN)))
        # What the review run would have written itself, under the tick's `posted=`.
        self.assertEqual(published, keptverdict.posted(document["comment"], fx.TICK_RUN))

        # 3. The tick after: the published verdict counts, the approved head merges, nothing is reviewed or written again.
        # The comments as GitHub then lists them: each write lands where Act sent it, by the Actions bot.
        for name, number, body in writes:
            lab.comment_map.setdefault((name, number), []).append(fx.comment(body, user=ACTIONS_BOT, at=markers.iso(NOW)))
        lab.log.clear()
        plan = self.tick(lab)
        app = [a for a in plan["actions"] if a.get("repo") == "app"]
        self.assertEqual([a["type"] for a in app], ["merge"], app)
        self.assertEqual(app[0]["approved_run"], self.run)

    def test_without_the_kept_verdict_the_next_tick_reviews_again(self):
        # The same run and the same failure, but no artifact (as before
        # ticket 1230): the finished review is lost and a new one starts.
        code, _repo = self.report_rate_limited()
        self.assertEqual(code, 1)
        _record, _raw, document = self.uploaded()
        lab = self.lab(document["binding"]["task_hash"])
        plan = self.tick(lab)
        self.assertEqual([a["type"] for a in plan["actions"] if a.get("repo") == "app"], ["review"])


if __name__ == "__main__":
    unittest.main()
