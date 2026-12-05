"""What ghosts may change in the control repository (agentlib/controlpaths.py;
docs/security.md, "What ghosts never change"). Decided 2026-12-01, and
widened by the owner on 2026-12-02 (EXAMPLE-599): ghosts may write the engine's
gated files and some of its closed ones on a stricter path (the ticket's own
line, two reviews by different families, a person merges); what stays closed
is every workflow, the files that instruct agents, every file that mints,
reads, holds or passes on a credential, what decides which files a run may
touch, the gate's own decision, the stricter path's enforcement and the
measuring code. These tests pin both lists, so
widening either is a visible change."""

import unittest

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

from agentlib import config, controlpaths, grants, protected, retro

STILL_CLOSED = (
    ".github/**",
    "scripts/agentlib/runtime.py", "scripts/agentlib/brokerclient.py", "scripts/agentlib/github.py", "scripts/agentlib/controlreads.py",
    "scripts/account_token.py", "scripts/account_ticket.py", "scripts/google_signin.py",
    "scripts/agentlib/controlpaths.py", "scripts/agentlib/protected.py", "scripts/agentlib/provenance.py", "scripts/agentlib/skillscan.py", "scripts/agentlib/task.py", "scripts/agentlib/grants.py",
    "scripts/agentlib/globs.py", "scripts/agentlib/sanitizer.py",
    "scripts/review.py", "scripts/agentlib/verdict.py", "scripts/agentlib/reviewcap.py",
    "scripts/agentlib/addressed.py", "scripts/agentlib/visionjudge.py", "scripts/agentlib/testreview.py",
    "scripts/agentlib/markers.py", "scripts/agentlib/contractsource.py",
    "scripts/agentlib/effectivescope.py", "scripts/agentlib/keptverdict.py", "scripts/agentlib/unstick.py", "scripts/agentlib/reviewguard.py",
    "scripts/agentlib/scopeanchor.py", "scripts/agentlib/scopereconcile.py", "scripts/agentlib/scopeplan.py",
    "scripts/agentlib/sizecheck.py", "scripts/agentlib/retro.py", "scripts/agentlib/replaycases.py", "scripts/agentlib/experiments.py", "scripts/replay.py",
    "prompts/house-rules.md",
    "broker/broker.py", "broker/egress.py", "broker/state.py", "broker/admin.py", "broker/google_desk.py", "broker/gcp.py", "broker/mail_desk.py", "broker/linear.py",
    "broker/webhook.py", "broker/notify.py", "broker/credentials.py", "broker/holds.py", "broker/connections.py", "broker/bell.py", "broker/relay.py", "broker/pubsub.py", "broker/directacts.py", "broker/eventsetup.py", "broker/pagereads.py", "broker/documents_reporter.py", "broker/mail_ledger.py", "broker/tickkeeper.py",
    "broker/deskstarter.py",
    "broker/secretpaths.py", "broker/consult.py", "broker/tracesread.py", "broker/cache.py", "broker/labpins.py", "broker/actrules.py", "broker/Dockerfile", "broker/.dockerignore", "broker/requirements.txt",
    "broker/**",
)
BROKER_OPEN = ("broker/acts.py", "broker/callitems.py", "broker/desktickets.py", "broker/eventtickets.py", "broker/*.example.json", "broker/tests/**")
GATED = ("scripts/agentlib/config.py", "scripts/agentlib/planner.py", "scripts/agentlib/starts.py", "scripts/agentlib/sizeplan.py",
         "scripts/agentlib/unstickplan.py",
         "scripts/work.py", "scripts/act.py",
         "policy.yml", "business.yml", "ghosts.yml", "projects.yml", "CODEOWNERS", "review-rules.yml",
         "scripts/agentlib/policy.py", "scripts/agentlib/publicguard.py",
         "scripts/agentlib/ghosttickets.py", "scripts/agentlib/triage.py", "scripts/schedule.py", "scripts/agentlib/preflight.py", *BROKER_OPEN)
# Open on the stricter path by a decision (the coordinator, 2026-12-02): each does
# much more than guarding or measuring. docs/security.md says so, one line each.
DELIBERATELY_OPEN = ("scripts/agentlib/config.py", "scripts/agentlib/ghosttickets.py", "scripts/agentlib/triage.py", "scripts/schedule.py",
                     "scripts/agentlib/preflight.py")
# Closed again on 2026-12-02 (the coordinator, after the owner's yes): what
# measures and judges the ghosts' work, and what decides what a run may touch.
NEWLY_CLOSED = {
    "scripts/agentlib/controlpaths.py": "these lists, their matching and the stricter path's enforcement",
    "scripts/agentlib/protected.py": "which files are read-only to a run",
    "scripts/agentlib/task.py": "whose agent-may-edit lines count",
    "scripts/agentlib/grants.py": "which paths code may open",
    "scripts/agentlib/globs.py": "how an opened pattern is matched",
    "scripts/agentlib/sanitizer.py": "which files instruct agents",
    "scripts/review.py": "which models review, and their verdicts",
    "scripts/agentlib/verdict.py": "what approves, and the model families",
    "scripts/agentlib/reviewcap.py": "the review cap",
    "scripts/agentlib/addressed.py": "the passages an approval must name",
    "scripts/agentlib/visionjudge.py": "the design judge's verdict on an approval",
    "scripts/agentlib/markers.py": "the ledgers' formats and readers",
    "scripts/agentlib/sizecheck.py": "the size check's ledger and measure",
    "scripts/agentlib/retro.py": "the retro's computation",
}


class TheLists(unittest.TestCase):
    def test_the_closed_list_is_pinned(self):
        self.assertEqual(controlpaths.CONTROL_CLOSED, STILL_CLOSED)
        self.assertEqual(controlpaths.BROKER_OPEN, BROKER_OPEN)

    def test_the_gated_list_is_pinned(self):
        self.assertEqual(controlpaths.CONTROL_GATED, GATED)

    def test_the_lists_do_not_overlap_and_config_re_exports_them(self):
        self.assertFalse(set(STILL_CLOSED) & set(GATED))
        self.assertIs(config.CONTROL_CLOSED, controlpaths.CONTROL_CLOSED)
        self.assertEqual(config.control_gated("scripts/work.py"), "scripts/work.py")

    def test_every_file_in_broker_is_on_one_list(self):
        """A broker file is closed by name, or on the open list: a new module
        is closed until a person puts it on BROKER_OPEN."""
        import os
        root = os.path.join(config.repo_root(), "broker")
        for name in os.listdir(root):
            if os.path.isdir(os.path.join(root, name)) and name != "tests":
                continue
            path = f"broker/{name}" if name != "tests" else "broker/tests/test_x.py"
            closed, gated = controlpaths.control_closed(path), controlpaths.control_gated(path)
            self.assertTrue(bool(closed) != bool(gated), f"{path}: closed {closed!r}, gated {gated!r}")
            if closed:
                self.assertNotEqual(closed, "broker/**", f"{path} is closed only by the catch-all: name it by what it does")


class Classes(unittest.TestCase):
    """One case per class of path, in the control repository."""

    def test_a_gated_file_opens_on_the_stricter_path(self):
        for path in ("scripts/agentlib/planner.py", "policy.yml", "scripts/agentlib/publicguard.py",
                     "broker/acts.py", "broker/plane.example.json", "broker/tests/test_acts.py", "./Scripts/Work.py"):
            self.assertEqual(controlpaths.control_closed(path), "", path)
            self.assertTrue(controlpaths.control_gated(path), path)

    def test_a_credential_file_stays_refused(self):
        for path in ("scripts/agentlib/runtime.py", "scripts/agentlib/github.py", "scripts/account_token.py", "scripts/account_ticket.py",
                     "scripts/google_signin.py", "broker/broker.py", "broker/google_desk.py", "BROKER/Secretpaths.py", "broker/Dockerfile",
                     "broker/new_module.py", "broker/sub/x.example.json", "broker/x.example.json.py"):
            self.assertTrue(controlpaths.control_closed(path), path)
            self.assertEqual(controlpaths.control_gated(path), "", path)

    def test_what_measures_and_judges_the_work_stays_refused(self):
        for path, what in NEWLY_CLOSED.items():
            with self.subTest(path=path, what=what):
                self.assertEqual(controlpaths.control_closed(path), path, what)
                self.assertEqual(controlpaths.control_closed(path.upper()), path, "without regard to case")
                self.assertEqual(controlpaths.control_gated(path), "", what)
                self.assertIn("closed", grants.grantable(path, "control", "control"), what)

    def test_the_deliberate_open_choices_are_on_the_stricter_path_and_written_down(self):
        import os
        with open(os.path.join(config.repo_root(), "docs", "security.md"), encoding="utf-8") as handle:
            doc = handle.read()
        for path in DELIBERATELY_OPEN:
            self.assertEqual(controlpaths.control_closed(path), "", path)
            self.assertEqual(controlpaths.control_gated(path), path, f"{path}: open on the stricter path, so two reviews and a person's merge")
            self.assertIn(f"`{path}`", doc.partition("Open on purpose")[2].partition("\n\n")[0], f"{path} is one of the written-down choices")

    def test_a_steering_file_stays_refused(self):
        for path in ("AGENTS.md", "CLAUDE.md", "./claude.md", ".claude/settings.json", "docs/AGENTS.md", ".mcp.json"):
            self.assertEqual(controlpaths.control_closed(path), "steering", path)
            self.assertEqual(controlpaths.control_gated(path), "", path)

    def test_a_workflow_stays_refused(self):
        for path in (".github/workflows/work.yml", "./.GitHub/x"):
            self.assertEqual(controlpaths.control_closed(path), ".github/**", path)

    def test_the_rest_of_the_engine_is_on_neither(self):
        for path in ("tests/test_planner.py", "docs/security.md", "scripts/agentlib/groom.py", "brokerage.py", "lead/lead.py"):
            self.assertEqual((controlpaths.control_closed(path), controlpaths.control_gated(path)), ("", ""), path)

    def test_files_that_instruct_agents_stay_closed_everywhere(self):
        for path in ("AGENTS.md", "CLAUDE.md", ".claude/settings.json"):
            self.assertEqual(protected.kind(path, "M"), "steering", path)

    def test_code_never_grants_a_gated_or_closed_path(self):
        self.assertIn("gated", grants.grantable("scripts/agentlib/planner.py", "control", "control"))
        self.assertIn("gated", grants.grantable("policy.yml", "control", "control"))
        self.assertIn("closed", grants.grantable("scripts/agentlib/controlpaths.py", "control", "control"))
        self.assertIn("closed", grants.grantable("broker/app.py", "control", "control"))
        self.assertIn("closed", grants.grantable("scripts/account_token.py", "control", "control"))
        self.assertEqual(grants.grantable("scripts/agentlib/planner.py", "app", "control"), "", "only in the control repository")

    def test_the_stricter_paths_enforcement(self):
        self.assertTrue(controlpaths.merge_refused("agents", "agents"), "a control-repository change whose files were not read")
        self.assertTrue(controlpaths.merge_refused("app", "agents", {"agent"}, ["agent-gated-path"]), "the label on the issue or the pull request")
        self.assertEqual(controlpaths.merge_refused("app", "agents", {"agent"}, []), "")
        self.assertIn("agent-may-edit", controlpaths.stricter_path_refusal("policy.yml", False, "claude"))
        self.assertIn("two reviews", controlpaths.stricter_path_refusal("policy.yml", True, ""))
        self.assertEqual(controlpaths.stricter_path_refusal("policy.yml", True, "claude"), "")
        self.assertEqual(controlpaths.gate_family_refusal("big-model", {"big-model": "gpt"}), "")
        for model in ("claude-opus-5", "something-unknown", ""):
            self.assertIn("another family", controlpaths.gate_family_refusal(model, {"big-model": "gpt"}), model)

    def test_the_engine_merges_a_control_repository_change_outside_closed_and_gated_paths(self):
        """The coordinator, 2026-12-02: in the control repository the engine
        merges its own approved ghost pull requests that touch no closed or
        gated path; the rest waits for a person."""
        refused = controlpaths.merge_refused
        for files in (["docs/how-it-works.md"], ["tests/test_planner.py", "docs/security.md"], ("scripts/agentlib/groom.py",)):
            self.assertEqual(refused("Agents", "agents", {"agent"}, set(), files=files), "", files)
        for path, why in ((".github/workflows/ci.yml", "is a workflow"), ("./.GitHub/Workflows/x.yml", "is a workflow"),
                          (".github/CODEOWNERS", "closed"), ("AGENTS.md", "instructs agents"), ("docs/CLAUDE.md", "instructs agents"),
                          (".claude/settings.json", "instructs agents"), ("scripts/agentlib/controlpaths.py", "closed"),
                          ("Scripts/AgentLib/Runtime.py", "closed"), ("broker/new_module.py", "closed"),
                          ("scripts/agentlib/planner.py", "stricter path"), ("scripts/act.py", "stricter path"), ("policy.yml", "stricter path"),
                          ("broker/tests/test_x.py", "stricter path"), ("", "no name"), ("docs/a\nb.md", "out of shape"),
                          ("docs\\x.md", "out of shape"), ("docs/`x`.md", "out of shape"), ("docs/" + "x" * 1100, "out of shape"),
                          (None, "no name")):
            with self.subTest(path=path):
                why_refused = refused("agents", "agents", {"agent"}, files=["docs/readme-notes.md", path])
                self.assertIn("a person merges", why_refused)
                self.assertIn(why, why_refused)
        # Touching is decided from the files, never from the labels alone.
        self.assertIn("closed or gated", refused("agents", "agents", {"agent"}, {"agent"}, files=["scripts/work.py"]))
        self.assertIn("gated engine path", refused("agents", "agents", {"agent"}, {"agent-gated-path"}, files=["docs/x.md"]), "the label still refuses")
        # A list that could not be read, was cut short, or lists nothing: a person.
        self.assertIn("could not be read (GitHub answered 502)", refused("agents", "agents", files=None, unread="GitHub answered 502"))
        self.assertIn("could not be read", refused("agents", "agents", files="docs/x.md"), "a string is not a list of paths")
        self.assertIn("listed no changed files", refused("agents", "agents", files=[]))
        # Elsewhere nothing changes: the files are not read.
        self.assertEqual(refused("app", "agents", {"agent"}, files=None), "")
        self.assertEqual(refused("app", "agents", {"agent"}, files=[".github/workflows/ci.yml", "AGENTS.md"]), "")
        self.assertIn("gated engine path", refused("app", "agents", {"agent-gated-path"}, files=["src/app.py"]))

    def test_merge_guarded_follows_preflight(self):
        """Whatever the pre-flight calls a workflow, closed, gated or a file
        that instructs agents in the control repository, the merge rule
        refuses too."""
        from agentlib import preflight
        for path in (".github/workflows/ci.yml", "AGENTS.md", ".claude/settings.json", "scripts/agentlib/controlpaths.py", "scripts/work.py",
                     "CODEOWNERS", "review-rules.yml", "broker/acts.py", "scripts/agentlib/sanitizer.py"):
            with self.subTest(path=path):
                self.assertTrue(preflight.guarded(path, "agents", "agents")[0])
                self.assertTrue(controlpaths.merge_guarded(path))
        for path in ("docs/security.md", "scripts/agentlib/groom.py", "tests/test_new.py"):
            self.assertEqual(controlpaths.merge_guarded(path), "", path)

    def test_a_pull_requests_file_list_is_read_whole_or_not_at_all(self):
        listed = controlpaths.listed_paths
        self.assertEqual(listed([{"filename": "docs/new.md", "previous_filename": "AGENTS.md"}, {"filename": "tests/t.py"}]),
                         (["docs/new.md", "AGENTS.md", "tests/t.py"], ""), "a rename's old name counts")
        self.assertEqual(listed([{"filename": f"docs/{n}.md"} for n in range(5)], most=5), (None, "GitHub lists at most 5 files"))
        self.assertEqual(listed([{"filename": f"docs/{n}.md"} for n in range(4)], most=5)[1], "")
        for entries in (None, {"files": []}, [{"filename": 3}], ["docs/x.md"], [{"filename": "a", "previous_filename": 4}]):
            with self.subTest(entries=entries):
                self.assertIsNone(listed(entries)[0])
        self.assertEqual(controlpaths.PULL_FILES_MOST, 3000)

    def test_the_retro_counts_the_same_label(self):
        self.assertEqual(retro.GATED_LABEL, controlpaths.GATED_LABEL)


if __name__ == "__main__":
    unittest.main()


class HouseRules(unittest.TestCase):
    """The rules ghosts work under are never a ghost's own edit (the coordinator, 2026-12-03)."""

    def test_the_house_rules_are_closed(self):
        self.assertTrue(controlpaths.control_closed("prompts/house-rules.md"))
        self.assertTrue(controlpaths.control_closed("PROMPTS/House-Rules.md"), "matched without regard to case")

    def test_only_that_file_is_closed_by_it(self):
        self.assertFalse(controlpaths.control_closed("docs/house-rules.md"), "the docs about the rules stay open")
        self.assertFalse(controlpaths.control_closed("prompts/house-rules-draft.md"), "the exact path, not a prefix")
