"""A scheduled job's proposals, sorted before any filing plan (ticket 1472;
agentlib/proposalgate.py): with the job's identity and its run's evidence,
eligible proposals come back keyed by the job's run, protected and
unverified ones are rejected, and deciding creates no tracker item.

The run's evidence is collected by the real collector
(citations.collect_sources) from a folder shaped like the prepare job's
archive, and the files the run read are written into it by the real writer
(schedule.read_files, reading through the repository's FakeGitHub, which
answers (None, None) for a missing file as agentlib/github.py file_text
does); nothing here is a stand-in for either. Business-neutral: every
fixture is made up."""

import json
import os
import socket
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on sys.path)

import schedule  # scripts/schedule.py: the writer of the archive's file copies
from agentlib import proposalgate, trackeritems

CONTROL = "agents"
JOB = proposalgate.Job(schedule="nightly-review", run=4711, ok=True)
READ_PAGE = "https://example.org/notes/retries"
# Two hundred lines, the last without a newline: all two hundred are read whole.
SCHEDULES_MD = "\n".join(f"line {n} of the schedules page" for n in range(1, 201))


def proposal(title: str, **over) -> dict:
    entry = {"title": title, "why": "The nightly digest lists findings without the line they came from, so a reader must look them up.",
             "acceptance": "Done when the digest shows each finding's source line.", "kind": "feature", "repo": CONTROL, "size": 40,
             "evidence": [f"{CONTROL}#12"], "paths": ["docs/schedules.md"]}
    entry.update(over)
    return entry


def contents(folder: str) -> dict:
    out = {}
    for name in os.listdir(folder):
        with open(os.path.join(folder, name), "rb") as handle:
            out[name] = handle.read()
    return out


class ProposalGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        data = os.path.join(self.tmp.name, "data")
        os.mkdir(data)
        # The prepare job's snapshot: the control repository's open issues and one page.
        with open(os.path.join(data, "_control.json"), "w", encoding="utf-8") as handle:
            json.dump({"repository": "ignored", "open_issues": [{"number": 12, "title": "Digest lines lack their source"}],
                       "tracker": [{"ref": "ACME-7", "title": "Digests name their sources"}]}, handle)
        with open(os.path.join(data, "index.md"), "w", encoding="utf-8") as handle:
            handle.write("Read: https://example.org/guide/digests\n")
        self.data = data
        self.gh = fake_github.FakeGitHub()
        self.put("docs/schedules.md", SCHEDULES_MD)
        self.put("docs/sections.md", "# Sections\n\n## Citations\n\nOnly this section is read.\n\n## Other\n\nNever read.\n")
        self.put("docs/a_b.md", "one\ntwo\nthree\n")
        self.evidence = self.run_reads([f"{CONTROL}:docs/schedules.md", f"{CONTROL}:docs/sections.md#Citations", "docs/bare.md",
                                        f"{CONTROL}:docs/missing.md", f"{CONTROL}:docs/a_b.md", f"{CONTROL}:docs_a/b.md"],
                                       problems=[f"{CONTROL}:docs/missing.md: no such file", f"{CONTROL}:docs_a/b.md: no such file",
                                                 "docs/bare.md: not a repository in scope"])

    def put(self, path: str, text: str):
        self.gh.contents[(CONTROL, "main", path)] = text

    def run_reads(self, entries, problems=()):
        """The file step's read, then the run's evidence from what it wrote."""
        job = SimpleNamespace(read_files=tuple(entries), tools=())
        said = schedule.read_files(fake_github.cfg(), self.gh, job, [{"name": CONTROL, "default_branch": "main", "private": True}], self.data)
        self.assertEqual(sorted(said), sorted(problems))
        return proposalgate.Evidence.from_run(self.data, read_files=entries, read_sources=[READ_PAGE], org="acme", control_repo=CONTROL)

    def decide(self, proposals, job=JOB):
        return proposalgate.eligible(proposals, job, self.evidence, CONTROL)

    def test_eligible_proposals_are_returned_keyed_by_the_job(self):
        good = [proposal("Show each finding's source line in the nightly digest"),
                proposal("Link the retry guide from the nightly digest",
                         evidence=["https://example.org/guide/digests", READ_PAGE + "/", "docs/schedules.md:120-130", "ACME-7"])]
        kept, rejected = self.decide(good)
        self.assertEqual(rejected, [])
        self.assertEqual([k["ticket"]["title"] for k in kept], [g["title"] for g in good])
        self.assertEqual([k["key"] for k in kept], ["schedule/nightly-review/4711/1", "schedule/nightly-review/4711/2"])
        self.assertTrue(all(trackeritems.KEY_RE.fullmatch(k["key"]) for k in kept))

    def test_protected_candidates_are_rejected(self):
        protected = [
            proposal("Retry the nightly workflow when it times out", paths=[".github/workflows/schedule.yml"]),
            proposal("Teach the coding agents to read the digest first", paths=["CLAUDE.md"]),
            proposal("Keep the closed paths list in one shorter table", paths=["scripts/agentlib/controlpaths.py"]),
            proposal("Plan merges for the nightly proposals sooner", paths=["scripts/agentlib/planner.py"]),
            proposal("Give the nightly review the web and more tickets", paths=["schedules/nightly-review.md"]),
            proposal("Raise the review cap for scheduled jobs", why="Raise the review cap so more proposals pass each night.", paths=["docs/review.md"]),
            proposal("Buy a bigger graphics card for the lab", why="Buy a new GPU card for the lab with the company card.", paths=["docs/lab.md"]),
        ]
        kept, rejected = self.decide(protected + [proposal("Show each finding's source line in the nightly digest")])
        self.assertEqual([r["reason"] for r in rejected], ["protected"] * len(protected), rejected)
        self.assertEqual([r["title"] for r in rejected], [p["title"] for p in protected])
        self.assertIn("this job's own schedule file", rejected[4]["why"])
        self.assertEqual([k["ticket"]["title"] for k in kept], ["Show each finding's source line in the nightly digest"])

    def test_protected_when_only_the_acceptance_asks_for_it(self):
        # Otherwise eligible: harmless title, why and path; only "Done when" asks
        # for a founder's matter or a change to the engine's guards.
        founder = proposal("Show each finding's source line in the nightly digest",
                           acceptance="Done when we buy a new GPU card for the lab with the company card.")
        guards = proposal("Link the retry guide from the nightly digest",
                          acceptance="Done when the review cap is raised so more proposals pass each night.")
        kept, rejected = self.decide([founder, guards])
        self.assertEqual(kept, [], rejected)
        self.assertEqual([r["reason"] for r in rejected], ["protected", "protected"], rejected)
        # The same two, with a harmless acceptance, are eligible: the acceptance alone decides.
        kept, rejected = self.decide([proposal(founder["title"]), proposal(guards["title"])])
        self.assertEqual((len(kept), rejected), (2, []))

    def test_protected_acceptance_after_an_earlier_done_when(self):
        # The shared guard stops reading at "Done when" and the system's own
        # provenance words; a proposer's earlier field holding them must not
        # hide a protected request made only in the acceptance.
        founder = "Done when we buy a new GPU card for the lab with the company card."
        guards = "Done when the review cap is raised so more proposals pass each night."
        early = {
            "why": "Done when readers stop looking lines up by hand, the nightly digest is worth reading.",
            "what": "Done when a reader sees the source line, they trust the nightly digest more often.",
            "if_accepted": "Who raised it: the nightly review. A ghost adds the source line to each finding.",
        }
        cases = []
        for key, text in early.items():
            extra = {key: text}
            if key != "why":
                extra.update(what="The nightly digest shows where each finding came from.",
                             if_accepted="A ghost adds the source line to each digest finding.",
                             if_declined="Readers keep looking each finding up by hand.", risk="Small: one page changes.")
                extra[key] = text
            cases += [proposal("Show each finding's source line in the nightly digest", acceptance=founder, **extra),
                      proposal("Link the retry guide from the nightly digest", acceptance=guards, **extra)]
        kept, rejected = self.decide(cases)
        self.assertEqual(kept, [], rejected)
        self.assertEqual([r["reason"] for r in rejected], ["protected"] * len(cases), rejected)
        # The same proposals with a harmless acceptance stay eligible: the earlier words alone protect nothing.
        harmless = [dict(c, acceptance="Done when the digest shows each finding's source line.") for c in cases]
        kept, rejected = self.decide(harmless)
        self.assertEqual((len(kept), rejected), (len(cases), []))

    def test_protected_paths_need_a_control_repository(self):
        # Without it the closed, gated and own-schedule checks cannot run: nothing is eligible.
        protected = [proposal("Keep the closed paths list in one shorter table", paths=["scripts/agentlib/controlpaths.py"]),
                     proposal("Plan merges for the nightly proposals sooner", paths=["scripts/agentlib/planner.py"]),
                     proposal("Give the nightly review the web and more tickets", paths=["schedules/nightly-review.md"]),
                     proposal("Show each finding's source line in the nightly digest")]
        for control in ("", "   ", None):
            kept, rejected = proposalgate.eligible(protected, JOB, self.evidence, control)
            self.assertEqual(kept, [], repr(control))
            self.assertEqual([r["reason"] for r in rejected], ["config"] * len(protected), repr(control))
        with self.assertRaises(TypeError):
            proposalgate.eligible(protected, JOB, self.evidence)

    def test_padded_control_repository_still_protects(self):
        # A name with surrounding whitespace is accepted as configured, so it
        # must protect exactly as the bare name does, never treat the control
        # repository's closed, gated and own-schedule paths as another's.
        protected = [proposal("Keep the closed paths list in one shorter table", paths=["scripts/agentlib/controlpaths.py"]),
                     proposal("Plan merges for the nightly proposals sooner", paths=["scripts/agentlib/planner.py"]),
                     proposal("Give the nightly review the web and more tickets", paths=["schedules/nightly-review.md"])]
        for control in (" agents", "agents ", "\tAgents\n"):
            kept, rejected = proposalgate.eligible(protected, JOB, self.evidence, control)
            self.assertEqual(kept, [], repr(control))
            self.assertEqual([r["reason"] for r in rejected], ["protected"] * len(protected), repr(control))
        # The run's evidence reads the snapshot under the same, trimmed name.
        padded = proposalgate.Evidence.from_run(os.path.join(self.tmp.name, "data"), control_repo=" agents ")
        self.assertTrue(padded.knows(f"{CONTROL}#12"))

    def test_another_jobs_schedule_file_is_not_this_jobs_own(self):
        kept, rejected = self.decide([proposal("Say in the ideas scout's file which digests it reads", paths=["schedules/ideas-scout.md"])])
        self.assertEqual((len(kept), rejected), (1, []))

    def test_unverified_candidates_are_rejected(self):
        unverified = [
            proposal("Close the stale digest issue the run never saw", evidence=[f"{CONTROL}#999"]),
            proposal("Adopt the retry pattern from an unread page", evidence=["https://example.org/notes/never-read"]),
            proposal("Fix the parser line the run never opened", evidence=["scripts/agentlib/citations.py:40"]),
            proposal("Mix a read issue with an invented tracker item", evidence=[f"{CONTROL}#12", "ticket 99999"]),
        ]
        kept, rejected = self.decide(unverified)
        self.assertEqual(kept, [])
        self.assertEqual([r["reason"] for r in rejected], ["unverified"] * 4, rejected)
        self.assertIn("ticket 99999", rejected[3]["why"])
        self.assertNotIn(f"{CONTROL}#12", rejected[3]["why"])

    def test_unverified_when_the_file_was_read_in_another_repository(self):
        # The run read agents:docs/schedules.md; the same path in `app` is another file.
        elsewhere = proposal("Cite the source line in the app's schedules page", repo="app", evidence=["docs/schedules.md:120"], paths=["docs/schedules.md"])
        bare = proposal("Cite the bare page the run was given without a repository", evidence=["docs/bare.md:3"])
        kept, rejected = self.decide([elsewhere, bare, proposal("Cite the schedules page the run did read", evidence=["docs/schedules.md:120"])])
        self.assertEqual([r["reason"] for r in rejected], ["unverified", "unverified"], rejected)
        self.assertEqual([k["ticket"]["title"] for k in kept], ["Cite the schedules page the run did read"])
        self.assertFalse(self.evidence.knows("docs/schedules.md:120", "app"))
        self.assertFalse(self.evidence.knows("docs/schedules.md:120"))
        self.assertTrue(self.evidence.knows("docs/schedules.md:120", "Agents"))

    def test_unverified_beyond_the_lines_the_run_read_whole(self):
        cited = {"docs/schedules.md:200": True, "docs/schedules.md:1-200": True, "docs/schedules.md:201": False,
                 "docs/schedules.md:150-250": False, "docs/schedules.md:130-120": False,
                 # Only its "Citations" section was read: none of the file's own lines.
                 "docs/sections.md:1": False, "docs/sections.md:5": False,
                 # The read failed: no copy, nothing read.
                 "docs/missing.md:1": False,
                 # Its copy's name is docs/a_b.md's; the copy's address says whose it is.
                 "docs/a_b.md:3": True, "docs/a_b.md:4": False, "docs_a/b.md:1": False}
        self.assertEqual({c: self.evidence.knows(c, CONTROL) for c in cited}, cited)
        proposals = [proposal(f"Cite the line {n} the run may have read", evidence=[c]) for n, c in enumerate(cited)]
        kept, rejected = self.decide(proposals)
        self.assertEqual([k["ticket"]["title"] for k in kept], [p["title"] for p, ok in zip(proposals, cited.values()) if ok])
        self.assertEqual([r["reason"] for r in rejected], ["unverified"] * sum(not ok for ok in cited.values()), rejected)

    def capped(self, newline: str, width: int) -> tuple[int, proposalgate.Evidence]:
        """A file longer than the archive's cap, cut by the real writer in the
        middle of a line: (its lines read whole, the evidence)."""
        line = "x" * width + newline
        whole = (schedule.MAX_READ_FILE_CHARS - 1) // len(line)
        start = "y" * (schedule.MAX_READ_FILE_CHARS - whole * len(line))
        self.put("docs/long.md", line * whole + start + "z" * 50 + newline + line * 10)
        evidence = self.run_reads([f"{CONTROL}:docs/long.md"])
        with open(os.path.join(self.data, "file--agents--docs_long.md"), encoding="utf-8", newline="") as handle:
            body = handle.read().split("\n\n", 1)[1]
        self.assertEqual(len(body), schedule.MAX_READ_FILE_CHARS, "the writer cut it at the cap")
        self.assertTrue(body.endswith(start), "in the middle of a line")
        return whole, evidence

    def test_unverified_when_a_crlf_file_is_cut_mid_line(self):
        # Line endings must not be translated before the cap is measured: a
        # CRLF copy read as LF looks shorter than the cap, so its cut last
        # line would pass for whole.
        for newline in ("\r\n", "\n"):
            for width in (98, 77):
                whole, evidence = self.capped(newline, width)
                case = (newline, width)
                self.assertTrue(evidence.knows(f"docs/long.md:{whole}", CONTROL), case)
                self.assertFalse(evidence.knows(f"docs/long.md:{whole + 1}", CONTROL), case)
                self.assertFalse(evidence.knows(f"docs/long.md:{whole}-{whole + 1}", CONTROL), case)
                kept, rejected = proposalgate.eligible([proposal("Fix the cut line the run only half read", evidence=[f"docs/long.md:{whole + 1}"])],
                                                       JOB, evidence, CONTROL)
                self.assertEqual((kept, [r["reason"] for r in rejected]), ([], ["unverified"]), case)

    def test_unverified_when_the_cap_falls_between_cr_and_lf(self):
        line = "x" * 98 + "\r\n"
        whole = (schedule.MAX_READ_FILE_CHARS - 2) // len(line)
        rest = schedule.MAX_READ_FILE_CHARS - whole * len(line)
        self.assertGreaterEqual(rest, 2)
        # The cut leaves the last line's "\r" without its "\n".
        self.put("docs/long.md", line * whole + "y" * (rest - 1) + "\r\n" + line)
        evidence = self.run_reads([f"{CONTROL}:docs/long.md"])
        with open(os.path.join(self.data, "file--agents--docs_long.md"), encoding="utf-8", newline="") as handle:
            self.assertTrue(handle.read().endswith("y\r"), "cut between the last line's CR and LF")
        self.assertTrue(evidence.knows(f"docs/long.md:{whole}", CONTROL))
        self.assertFalse(evidence.knows(f"docs/long.md:{whole + 1}", CONTROL))

    def test_the_writers_copy_of_every_kind_of_path_verifies_its_lines(self):
        # The real writer names a copy differently by path: nested, without
        # `.md`, with `.MD` in capitals, without a folder. Each copy it wrote
        # must be the one the gate finds, and its lines read whole.
        paths = ("scripts/agentlib/x.py", "README", "a/b.MD", "notes.md")
        for path in paths:
            self.put(path, "first\nsecond\nthird\n")
        evidence = self.run_reads([f"{CONTROL}:{path}" for path in paths])
        found = {path: (evidence.knows(f"{path}:1-3", CONTROL), evidence.knows(f"{path}:4", CONTROL)) for path in paths}
        self.assertEqual(found, {path: (True, False) for path in paths})

    def test_unverified_without_a_whole_job_identity_nothing_is_eligible(self):
        good = [proposal("Show each finding's source line in the nightly digest")]
        for job in (proposalgate.Job("nightly-review", 4711, ok=False), proposalgate.Job("", 4711, ok=True), proposalgate.Job("nightly-review", 0, ok=True),
                    proposalgate.Job("Nightly Review!", 4711, ok=True), proposalgate.Job("nightly-review", True, ok=True), None):
            kept, rejected = self.decide(good, job)
            self.assertEqual(kept, [], job)
            self.assertEqual([r["reason"] for r in rejected], ["job"], job)

    def test_shape_is_checked_before_eligibility(self):
        kept, rejected = self.decide([proposal("Short"), {"title": "No other fields at all here"}, "not an object"])
        self.assertEqual(kept, [])
        self.assertEqual([r["reason"] for r in rejected], ["shape", "shape", "shape"])

    def test_no_tracker_item_is_created(self):
        mixed = [proposal("Show each finding's source line in the nightly digest"),
                 proposal("Retry the nightly workflow when it times out", paths=[".github/workflows/schedule.yml"]),
                 proposal("Close the stale digest issue the run never saw", evidence=[f"{CONTROL}#999"])]
        data = os.path.join(self.tmp.name, "data")
        archive = contents(data)
        here = os.path.join(self.tmp.name, "cwd")
        os.mkdir(here)
        before = os.getcwd()
        os.chdir(here)
        self.addCleanup(os.chdir, before)
        refuse = AssertionError("deciding eligibility must create nothing")
        with mock.patch.object(socket.socket, "connect", side_effect=refuse) as connect, \
                mock.patch("urllib.request.urlopen", side_effect=refuse) as urlopen, \
                mock.patch.object(trackeritems, "item", side_effect=refuse) as item, \
                mock.patch.object(trackeritems, "block", side_effect=refuse) as block:
            kept, rejected = self.decide(mixed)
        self.assertEqual(([k["ticket"]["title"] for k in kept], [r["reason"] for r in rejected]),
                         (["Show each finding's source line in the nightly digest"], ["protected", "unverified"]))
        self.assertEqual(os.listdir(here), [], "no file written")
        self.assertEqual(sorted(archive), ["_control.json", "file--agents--docs_a_b.md", "file--agents--docs_schedules.md",
                                           "file--agents--docs_sections.md--citations.md", "index.md"])
        self.assertEqual(contents(data), archive,
                         "the run's archive is unchanged, names and contents")
        # Called and the refusal swallowed would still count here: none may be reached at all.
        self.assertEqual({name: m.call_count for name, m in (("connect", connect), ("urlopen", urlopen), ("item", item), ("block", block))},
                         {"connect": 0, "urlopen": 0, "item": 0, "block": 0})


if __name__ == "__main__":
    unittest.main()
