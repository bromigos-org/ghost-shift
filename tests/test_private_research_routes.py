"""OS scout and Tool coverage stay on their private routes (ticket 1661,
control#4079, from control#653 "Give the research jobs a page each instead of
an unread issue").

Their output names other distributions, so it stays in this private
repository and the company's tracker (schedules/os-scout.md and
schedules/tool-coverage.md, "PRIVATE"; docs/schedules.md). Page settings
cannot make a page owners-only for a job that files (an owners-only page
needs an owners-only job, scripts/agentlib/schedules.py `page_audience`,
and such a job files nothing), so control#653's page rollout covers only the
four non-private jobs: Model watch, Model watch daily, Rice watch and World
keeper. The lead narrowed this ticket (2026-12-18) to holding that here:
each of the two keeps its private route and is left out of that rollout
(Q-310: the exclusion is from the rollout, and each keeps the members' page
it has on main). The filing engine (scripts/schedule.py) is read, never
changed; no network.

What holds them out of that rollout is checked on what the filing engine
files for a run of each (`FiledByTheRealEngine`), so it fails however the
rollout is marked, in the job files or in the engine."""
import os
import unittest
from html.parser import HTMLParser
from unittest import mock

import fake_github as fx  # (puts scripts/ on the path)
from agentlib import miniyaml, pagefile, schedroute, schedules, trackeritems
import schedule as schedule_script  # noqa: E402  (scripts/schedule.py, the filing engine)
from test_research_pages import GRANT, broker_like_the_store, real_broker
from test_review_and_schedule import Base
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PRIVATE = ("os-scout", "tool-coverage")

# Each job's own settings as its file has them on main (49ca6a6). control#653's
# narrowed "Done when" keeps OS scout and Tool coverage unchanged, so any
# setting the rollout adds to either (a link-only digest, a page change, an
# owners' page) changes this set and fails the test.
SETTINGS = {
    "os-scout": {"category", "citations", "feeds", "file_to", "ghost_role", "may_file", "model", "name", "no_public", "page",
                 "purpose", "read_files", "repos", "shape", "tools", "when"},
    "tool-coverage": {"category", "citations", "file_to", "ghost_role", "may_file", "model", "name", "no_public", "purpose",
                      "read_files", "repos", "shape", "skip_unchanged", "tools", "when"},
}

# This business's own jobs, checked where this business is the one whose
# files these are (the same marker as tests/test_research_pages.py): a copy
# of the engine for another business carries neither job.
THIS_BUSINESS = fx.own_business().org == "bromigos-org" and not fx.taken_copy()
NOT_HERE = "a copy of the engine for another business, without this business's research jobs"


def load(job_id):
    return schedules.load_one(os.path.join(ROOT, "schedules"), job_id)


def targets(cfg, job, repos):
    """Where the filing engine lets this job's tickets go, for a run that
    read only the web (no snapshot, no control files): scripts/schedule.py
    `allowed_targets`, called as the run calls it."""
    return schedule_script.allowed_targets(cfg, job, repos, [], [], False, False)


@unittest.skipUnless(THIS_BUSINESS, NOT_HERE)
class PrivateRoutes(unittest.TestCase):
    def test_each_files_to_the_tracker_and_never_to_a_public_repository(self):
        cfg = fx.own_business()
        self.assertIsNotNone(schedroute.tracker(cfg), "this business files to its tracker")
        for job_id in PRIVATE:
            with self.subTest(job=job_id):
                job = load(job_id)
                self.assertEqual((job.file_to, job.shape, job.citations, job.no_public, job.may_file),
                                 ("tracker", "ticket", True, True, 3))
                self.assertTrue(schedroute.to_tracker(cfg, job))
                self.assertIn("PRIVATE:", job.prompt, "its brief keeps the private rule")
                # bromigOS is public and is in each job's `repos`: `no_public` alone keeps it out.
                self.assertIn("bromigOS", job.repos)
                repos = [fx.repo("bromigOS", public=True), fx.repo("agents")]
                allowed = targets(cfg, job, repos)
                self.assertNotIn("bromigOS", allowed)
                self.assertTrue(all(not cfg.is_public(r) for r in repos if r["name"] in allowed))
        # Against a real non-private peer with bromigOS in its `repos` (Rice watch), the same engine call lets the
        # public repository in: what keeps it out above is the two jobs' own settings, not the call or the inputs.
        peer = load("rice-watch")
        self.assertFalse(peer.no_public)
        self.assertIn("bromigOS", peer.repos)
        self.assertIn("bromigOS", targets(cfg, peer, [fx.repo("bromigOS", public=True), fx.repo("agents")]))

    def test_each_keeps_the_page_it_has_on_main(self):
        cfg = fx.own_business()
        for job_id in PRIVATE:
            with self.subTest(job=job_id):
                job = load(job_id)
                # Never an owners-only job or page: an owners-only job files nothing, which would end its private route.
                self.assertEqual((job.audience, job.page_audience), ("members", "members"))
        scout = load("os-scout")
        self.assertTrue(scout.page)
        self.assertEqual(pagefile.load(ROOT, "os-scout")["title"], "OS scout")
        self.assertFalse(schedroute.rolling_page(cfg, scout), "a job with its own page keeps no rolling page")
        coverage = load("tool-coverage")
        self.assertFalse(coverage.page)
        # The lab's own model since 2026-12-22, by its two blind trials (docs/schedules.md, "Cheap jobs on the lab").
        self.assertEqual(coverage.model, "local")
        self.assertEqual(load("founders-brief").model, "frontier", "the founders' brief stays on Claude")
        self.assertFalse(os.path.exists(os.path.join(ROOT, "pages", "tool-coverage.json")))
        self.assertTrue(schedroute.rolling_page(cfg, coverage))

    def test_their_settings_are_as_on_main(self):
        for job_id, keys in SETTINGS.items():
            with self.subTest(job=job_id):
                with open(os.path.join(ROOT, "schedules", f"{job_id}.md"), encoding="utf-8") as handle:
                    meta, _body = miniyaml.split_front_matter(handle.read())
                self.assertEqual(set(meta), keys, "a setting was added to or taken from a private job")
                self.assertEqual((meta["file_to"], meta["shape"], meta["no_public"]), ("tracker", "ticket", True))
        # OS scout's own page file is as on main: one note widget the run writes, for the members.
        page = pagefile.load(ROOT, "os-scout")
        self.assertEqual([(w["id"], w["kind"]) for w in page["widgets"]], [("note", "note")])


# A run's digest as the model's job hands it to the file job: the job's
# findings, then the page's section, each with a line only this text holds.
# control#653's shared rollout files a link-only digest (the page's link in
# place of this text); these two keep filing the whole text.
DIGEST = """**TL;DR**
- Two distributions now ship a tiling default that bromigOS lacks. [src: https://example.org/release-notes]

## Findings
- The status bar most riced setups use moved to a new config format this week. [src: https://example.org/bar]
- Palette counts: the dark warm palettes lead for the third week running.

## For the page
- The top gap to close next is the bar's new config format."""


class DigestBody(HTMLParser):
    """Find the plain Markdown fixture outside comments and collapsed details."""

    def __init__(self):
        super().__init__()
        self.details_open = []
        self.visible_chunks = []

    def handle_starttag(self, tag, attrs):
        if tag == "details":
            self.details_open.append(any(name == "open" for name, _ in attrs))

    def handle_endtag(self, tag):
        if tag == "details" and self.details_open:
            self.details_open.pop()

    def handle_data(self, data):
        if all(self.details_open):
            self.visible_chunks.append(data)


def has_visible_digest(body: str, digest: str) -> bool:
    parsed = DigestBody()
    parsed.feed(body)
    parsed.close()
    # Check each chunk separately so removing hidden HTML cannot join pieces
    # into a full digest that was never present as one piece.
    return any(digest in chunk for chunk in parsed.visible_chunks)


ITEM = {"title": "Support the bar's new config format", "text": "What: the bar moved to a new config format.",
        "labels": ["feature"], "assignee": ""}  # the shape trackeritems.item takes (assignee a string)


@unittest.skipUnless(THIS_BUSINESS, NOT_HERE)
class FiledByTheRealEngine(Base):
    """Each private job's run, through the filing engine's own `file` step
    (scripts/schedule.py), with only GitHub replaced (tests/fake_github.py,
    the repository's GitHub stand-in). What it holds is the output, not a
    setting: however control#653 marks its rollout (a job setting, a list in
    the engine, a default for every page job), sweeping either job into it
    changes what this run files, and this fails."""
    module = schedule_script

    def setUp(self):
        # This business's business.yml, read before Base.setUp stands the generic config in for it.
        self.cfg = fx.own_business()
        super().setUp()
        self.assertEqual(self.cfg.org, "bromigos-org")
        self.assertIsNotNone(schedroute.tracker(self.cfg), "this business files to its tracker")
        patcher = mock.patch.object(schedule_script.config, "load", lambda path=None: self.cfg)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_file(self, job_id: str, page: dict) -> tuple:
        self.env(IN_SCHEDULE=job_id, IN_ACCOUNT="1", GITHUB_REPOSITORY=f"{self.cfg.org}/{self.cfg.control_repo}")
        self.put("schedule-file", "tickets.json", {"digest": DIGEST, "tracker": [ITEM], "result": {"ok": True, "page": page}})
        self.assertEqual(schedule_script.file(), 0)
        job = load(job_id)
        digests = [e for e in self.control.did("create_issue") if self.cfg.label("digest") in e[4]]
        self.assertEqual(len(digests), 1, "one digest for the run")
        return job, digests[0]

    def test_each_files_its_whole_digest_and_asks_the_tracker(self):
        page = {"written": True, "version": 3, "why": "Page written: version 3."}
        for job_id in PRIVATE:
            with self.subTest(job=job_id):
                self.control.log.clear()
                job, (_kind, repo, title, body, labels, _who) = self.run_file(job_id, page)
                self.assertEqual(repo, self.cfg.control_repo, "the digest stays in this private repository")
                self.assertTrue(title.startswith(f"{job.name}: "))
                self.assertIn(f"schedule:{job_id}", labels)
                # The whole text, in one piece, where a reader of the issue sees it: not a link-only digest
                # with the text kept in an HTML comment or a collapsed block, not an owners' stub, not moved to
                # comments.
                self.assertTrue(has_visible_digest(body, schedule_script.prompts.neutralise(DIGEST)),
                                "the full digest is visible in the issue body")
                self.assertEqual(self.control.did("comment"), [], "nothing of the digest went to comments")
                # Its finding goes to the company's private tracker, as on main: the request the tick reads.
                self.assertEqual([(sid, items) for sid, _run, items in trackeritems.requests(body)], [(job_id, [ITEM])])
                # No ticket was filed in any repository from this run: only the digest and the job's own anchor.
                made = {e[1] for e in self.control.did("create_issue")}
                self.assertEqual(made, {self.cfg.control_repo})
                self.assertEqual(self.gh.did("create_issue"), [])

    def test_os_scout_writes_its_own_members_page_and_tool_coverage_its_members_rolling_page(self):
        # The page save goes through tests/test_research_pages.py's `broker_like_the_store`: the real broker's
        # routes, verbs and grant check (broker/broker.py `SessionPort.ROUTES`, `_BEARER_TICKET_RE`, `NOT_FOUND`,
        # `NOT_ALLOWED`, `FORBIDDEN`) and the session store's own `check_declaration` (sessions/pages.py), tested
        # there against the real broker (`TheStandIn`, `TheRealBroker`).
        sent = []
        real = real_broker()
        grant = {"grant": GRANT, "url": "http://127.0.0.1:1"}
        self.env(IN_SCHEDULE="tool-coverage", RUNNER_TEMP=self.tmp.name)
        with mock.patch("ghosts_mcp.with_retries", broker_like_the_store(sent)):
            own = schedule_script.write_page(load("os-scout"), DIGEST, grant, root=ROOT, run="9-1")
            rolling = schedule_script.write_rolling_page(self.cfg, load("tool-coverage"), DIGEST, grant)
        self.assertTrue(own["written"] and rolling["written"], (own, rolling))
        saves = [(method, body) for method, path, body in sent if path == "/v1/session/page"]
        self.assertEqual([m for m, _b in saves], ["POST", "POST"])
        self.assertEqual([(b["name"], b["audience"]) for _m, b in saves], [("os-scout", "members"), ("tool-coverage", "members")])
        self.assertEqual([b["title"] for _m, b in saves], ["OS scout", load("tool-coverage").name])
        # The same saves without the grant the broker issued are refused, as the real broker refuses them: no page.
        refused = broker_like_the_store([])
        for _m, body in saves:
            self.assertEqual(refused({"grant": "T" * 43}, "POST", "/v1/session/page", body), real.FORBIDDEN)
        with mock.patch("ghosts_mcp.with_retries", refused):
            denied = schedule_script.write_rolling_page(self.cfg, load("tool-coverage"), DIGEST, {"grant": "T" * 43, "url": "http://127.0.0.1:1"})
        self.assertFalse(denied["written"])

class ReaderVisibleBody(unittest.TestCase):
    """The check above refuses a link-only digest that keeps the text out of
    the reader's sight, so its pass means the text is shown."""

    def test_nested_details_do_not_reveal_text_before_the_outer_close(self):
        text = schedule_script.prompts.neutralise(DIGEST)
        for inner in ("<details>", "<details open>"):
            with self.subTest(inner=inner):
                nested = f"<details><summary>Archive</summary>\n\n{inner}Inner notes</details>"
                self.assertFalse(has_visible_digest(f"{nested}\n\n{text}\n</details>", text))
                self.assertTrue(has_visible_digest(f"{nested}\n</details>\n\n{text}", text))

    def test_text_hidden_in_a_comment_or_a_collapsed_block_is_not_shown(self):
        text = schedule_script.prompts.neutralise(DIGEST)
        link = "Dossier: [OS scout](https://example.org/pages/os-scout), version 3."
        for hidden in (f"{link}\n<!-- {text} -->", f"{link}\n<details><summary>Digest</summary>\n\n{text}\n</details>"):
            with self.subTest(hidden=hidden[:60]):
                self.assertIn(text, hidden)
                self.assertFalse(has_visible_digest(hidden, text))
        self.assertTrue(has_visible_digest(f"{text}\n<!-- agent-schedule-found yes why=filed -->", text))
        self.assertTrue(has_visible_digest(f"<details open><summary>Digest</summary>\n\n{text}\n</details>", text))


if __name__ == "__main__":
    unittest.main()
