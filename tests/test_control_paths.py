"""What ghosts may change in the control repository (agentlib/controlpaths.py;
docs/security.md, "What ghosts never change"). Decided 2026-12-01, and
widened by the owner on 2026-12-02: ghosts may write the engine's
gated files and some of its closed ones on a stricter path (the ticket's own
line, two reviews by different families, a person merges); what stays closed
is every workflow, the files that instruct agents, every file that mints,
reads, holds or passes on a credential, what decides which files a run may
touch, the gate's own decision, the stricter path's enforcement and the
measuring code. These tests pin both lists, so
widening either is a visible change."""

import ast
import fnmatch
import os
import re
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

from agentlib import approvals, config, controlpaths, ghosttickets, grants, planner, policy, preflight, protected, readypatch, retro

# Outside broker/. The broker's own are read from its folder (BrokerFolder below):
# each module named by what it does, the image's three files, then the catch-all.
STILL_CLOSED = (
    ".github/**",
    ".forgejo/**",
    ".gitea/**",
    "scripts/agentlib/gitremote.py",
    "scripts/agentlib/runtime.py", "scripts/agentlib/brokerclient.py", "scripts/agentlib/github.py", "scripts/agentlib/moved.py", "scripts/reopen.py", "scripts/agentlib/origins.py", "scripts/agentlib/controlreads.py",
    "scripts/account_token.py", "scripts/account_ticket.py", "scripts/review_chain.py", "scripts/room_step.py", "scripts/home_files.py", "scripts/run_chain.py", "scripts/room_work.py", "scripts/room_files.py", "room/**", "scripts/controller.py", "controller/**", "scripts/google_signin.py",
    "scripts/agentlib/controlpaths.py", "scripts/agentlib/protected.py", "scripts/agentlib/provenance.py", "scripts/agentlib/skillscan.py", "scripts/agentlib/task.py", "scripts/agentlib/ownertests.py", "owners-tests.yml", "tests/test_owner_tests.py", "scripts/agentlib/filedtests.py", "tests/test_filed_tests.py", "scripts/agentlib/grants.py", "scripts/agentlib/grantcheck.py",
    "scripts/agentlib/globs.py", "scripts/agentlib/sanitizer.py", "scripts/agentlib/readypatch.py", "scripts/agentlib/orgrule.py", "scripts/agentlib/forgewrite.py", "scripts/agentlib/forgelogs.py",
    "scripts/agentlib/workflowrule.py", "tests/test_workflow_rule.py", "scripts/agentlib/releaseage.py", "tests/test_release_age.py",
    "scripts/review.py", "scripts/agentlib/verdict.py", "scripts/agentlib/reviewsowed.py", "scripts/agentlib/highrisk.py", "tests/test_reviews_owed.py", "mergequeue/tests/test_reviews_owed_lane.py", "scripts/agentlib/reviewcap.py",
    "scripts/agentlib/moneylimits.py", "money-limits.yml", "tests/test_money_limits.py", "mergequeue/tests/test_money_limits_line.py",
    "scripts/agentlib/addressed.py", "scripts/agentlib/visionjudge.py", "scripts/agentlib/judgment.yml", "scripts/agentlib/judgment.py", "scripts/agentlib/testreview.py",
    "scripts/agentlib/approvals.py", "tests/test_approvals.py", "tests/test_approvals_forge.py", "mergequeue/tests/test_two_approvals.py", "scripts/agentlib/jobtext.py",
    "sessions/verdicts.py", "sessions/tests/test_ledger_verdict.py", "scripts/agentlib/forgeverdict.py",
    "tests/run_suite.py", "tests/run_suite.sh",
    "scripts/agentlib/workflowrule.py", "scripts/agentlib/repohome.py", "scripts/agentlib/miniyaml.py", "scripts/agentlib/__init__.py",
    "scripts/agentlib/markers.py", "scripts/agentlib/contractsource.py",
    "scripts/agentlib/linkpasswords.py",
    "scripts/agentlib/canaries.py", "scripts/canaries.py",
    "scripts/agentlib/effectivescope.py", "scripts/agentlib/keptverdict.py", "scripts/agentlib/unstick.py", "scripts/agentlib/reviewguard.py",
    "scripts/agentlib/labgate.py",
    "scripts/agentlib/scopeanchor.py", "scripts/agentlib/scopereconcile.py", "scripts/agentlib/scopeplan.py",
    "scripts/agentlib/sizecheck.py", "scripts/agentlib/writerpick.py", "scripts/agentlib/routing.yml", "scripts/agentlib/routingrules.py", "scripts/agentlib/retro.py", "scripts/agentlib/replaycases.py",
    "data/outcome-cases.json", "scripts/agentlib/experiments.py", "scripts/agentlib/ghosttrials.py", "scripts/replay.py",
    "scripts/agentlib/panelscore.py", "scripts/panel_replay.py",
    "scripts/agentlib/defects.py", "scripts/defects.py",
    "scripts/agentlib/firstpasspilot.py", "data/first-pass-pilot.json",
    "prompts/house-rules.md",
    "company-rules.yml",

)
BROKER_OPEN = ("broker/acts.py", "broker/callitems.py", "broker/desktickets.py", "broker/eventtickets.py", "broker/*.example.json", "broker/tests/**")
GATED = ("scripts/agentlib/config.py", "scripts/agentlib/planner.py", "scripts/agentlib/starts.py", "scripts/agentlib/sizeplan.py",
         "scripts/agentlib/unstickplan.py", "scripts/agentlib/stillfound.py",
         "scripts/agentlib/forgeread.py", "scripts/agentlib/forgetickets.py", "scripts/agentlib/forgechecks.py", "scripts/agentlib/pullkeys.py",
         "scripts/agentlib/decidinglabels.py", "scripts/agentlib/homes.py", "scripts/agentlib/forgeroute.py", "scripts/agentlib/forgediff.py", "scripts/agentlib/forgepulls.py",
         "scripts/work.py", "scripts/act.py",
         "mergequeue/*.py", "mergequeue/*.txt", "mergequeue/Dockerfile", "scripts/agentlib/mergequeue.py", "scripts/agentlib/builderprs.py", "scripts/agentlib/lifthold.py",
         "policy.yml", "business.yml", "ghosts.yml", "projects.yml", "forge-trials.yml", "CODEOWNERS", "review-rules.yml",
         "scripts/agentlib/policy.py", "scripts/agentlib/publicguard.py", "scripts/agentlib/privatecopy.py", "scripts/agentlib/commitlines.py", "scripts/agentlib/openweb.py", "scripts/agentlib/companyreads.py", "scripts/agentlib/sandboxguard.py",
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
    "scripts/agentlib/writerpick.py": "which models and efforts a run may spend on",
    "scripts/agentlib/routing.yml": "the routing rules, writerpick's lists among them",
    "scripts/agentlib/routingrules.py": "how the routing rules are read and checked",
    "scripts/agentlib/retro.py": "the retro's computation",
}


BROKER_IMAGE = ("broker/Dockerfile", "broker/.dockerignore", "broker/requirements.txt")


def broker_files() -> list:
    """The files of broker/, its tests' folder aside."""
    root = os.path.join(config.repo_root(), "broker")
    return sorted(f"broker/{name}" for name in os.listdir(root) if os.path.isfile(os.path.join(root, name)))


# What the merge line names and two approvals land all the same.
LOADED_AND_OPEN = {
    "projects.yml",                          # since 2026-12-21. It says where a repository lives; the lane serves only those the lab's own settings list too
    "scripts/agentlib/routing.yml",          # read only for a main from before repohome.py (forge_main.py `home_files`)
}


class TheLists(unittest.TestCase):
    def test_the_closed_list_is_pinned(self):
        self.assertEqual(tuple(p for p in controlpaths.CONTROL_CLOSED if not p.startswith("broker/")), STILL_CLOSED)
        self.assertEqual(controlpaths.BROKER_OPEN, BROKER_OPEN)

    def test_the_gated_list_is_pinned(self):
        self.assertEqual(controlpaths.CONTROL_GATED, GATED)

    def test_who_may_approve_stays_a_persons_and_nothing_else_does(self):
        """The owner, 2026-12-24: two AI reviewers of different companies may approve code changes, except in the files that decide who
        may approve. Our reading of the owner's yes: a workflow and code that handles a login are code; what recognises a person's yes is who may approve. A file added to or taken off DECIDES is that decision again."""
        for path in ("scripts/agentlib/approvals.py", "scripts/agentlib/controlpaths.py", "mergequeue/forge_main.py", "mergequeue/new/thing.txt", "scripts/agentlib/lifthold.py",
                     "scripts/agentlib/moneylimits.py", "money-limits.yml", "scripts/agentlib/ownertests.py", "owners-tests.yml", "scripts/agentlib/filedtests.py",
                     "scripts/agentlib/judgment.yml", "review-rules.yml", "prompts/review.md", "tests/test_approvals.py", "tests/test_control_paths.py", "tests/test_lift_hold.py",
                     "business.yml", "policy.yml", "CODEOWNERS", "scripts/review.py", ".github/workflows/review.yml", ".forgejo/workflows/review-report.yml", "broker/forgeid.py",
                     "broker/outwardyes.py", "broker/tests/test_outward_yes.py", "sessions/yeses.py", "sessions/tests/test_yeses.py", "sessions/ghostowner.py", "sessions/ownerdraft.py", "sessions/schedact.py",
                     "AGENTS.md", "docs/CLAUDE.md", ".claude/settings.json", "prompts/house-rules.md", "company-rules.yml", "Scripts/AgentLib/Approvals.py", "./money-limits.yml", "a\nb", "", None):
            self.assertTrue(controlpaths.person_only(path), path)
            self.assertTrue(controlpaths.merge_guarded(path), path)
            self.assertFalse(controlpaths.needs_two([path, "scripts/work.py"]), path)
        for path in (".github/workflows/ci.yml", ".github/workflows/tick.yml", ".forgejo/workflows/lab-checks.yml", ".gitea/x.yml", ".github/CODEOWNERS2", "broker/broker.py", "broker/connections.py",
                     "broker/new.py", "scripts/account_token.py", "scripts/agentlib/runtime.py", "scripts/work.py", "scripts/agentlib/planner.py", "tests/run_suite.py", "projects.yml"):
            self.assertEqual(controlpaths.person_only(path), "", path)
            self.assertTrue(controlpaths.needs_two([path, "docs/a.md"]), path)
        for path in ("docs/a.md", "tests/test_planner.py"):
            self.assertEqual((controlpaths.person_only(path), controlpaths.needs_two([path])), ("", False), path)

    @unittest.skipUnless(os.path.isdir(os.path.join(config.repo_root(), "mergequeue")), "a business's copy has fewer files")
    def test_every_entry_of_decides_names_a_file_that_is_there(self):
        gone = [p for p in controlpaths.DECIDES if "*" not in p and not os.path.isfile(os.path.join(config.repo_root(), p))]
        self.assertEqual(gone, ["scripts/agentlib/__init__.py"], "that one is there to be guarded before anybody adds it")
        self.assertEqual(len(set(controlpaths.DECIDES)), len(controlpaths.DECIDES))

    def test_a_test_goes_with_the_file_it_is_named_after(self):
        root = config.repo_root()
        for path in controlpaths.DECIDES:
            name = os.path.basename(path)
            test = f"tests/test_{name[:-3]}.py"
            if path.startswith("scripts/") and name.endswith(".py") and name != "__init__.py" and os.path.isfile(os.path.join(root, test)):
                self.assertTrue(controlpaths.person_only(test), test)

    def test_the_lists_do_not_overlap_and_config_re_exports_them(self):
        self.assertFalse(set(STILL_CLOSED) & set(GATED))
        self.assertIs(config.CONTROL_CLOSED, controlpaths.CONTROL_CLOSED)
        self.assertEqual(config.control_gated("scripts/work.py"), "scripts/work.py")

    @unittest.skipUnless(os.path.isdir(os.path.join(config.repo_root(), "mergequeue")), "a business's copy has no merge queue")
    def test_no_file_the_merge_line_loads_is_open_or_lands_on_two_approvals(self):
        """Whoever changes one could land anything, so two models never land one: the queue's own files, every file of this repository they name,
        and all that those import. What one imports inside a function is not there: the line takes only the named files out of main (`approvals.FILES`)."""
        import ast
        import os
        import re
        root = config.repo_root()
        read = lambda path: open(os.path.join(root, path), encoding="utf-8").read()
        there = lambda path: os.path.isfile(os.path.join(root, path))
        found = {"projects.yml", "business.yml", "scripts/agentlib/__init__.py", *approvals.FILES}
        for name in os.listdir(os.path.join(root, "mergequeue")):
            if there(f"mergequeue/{name}"):
                found.add(f"mergequeue/{name}")
                if name.endswith(".py"):
                    found |= {word for word in re.findall(r"""["']([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.(?:py|yml|json|txt))["']""", read(f"mergequeue/{name}")) if there(word)}
        found |= {path for path in ("scripts/agentlib/repohome.py", "scripts/agentlib/workflowrule.py") if there(path)}
        waiting = sorted(found)
        while waiting:
            path = waiting.pop()
            if not path.startswith("scripts/") or not path.endswith(".py") or not there(path):
                continue
            for node in ast.parse(read(path)).body:
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    for name in [node.module] if node.module else [alias.name for alias in node.names]:
                        new = f"scripts/agentlib/{name.split('.')[0]}.py"
                        if there(new) and new not in found:
                            found.add(new)
                            waiting.append(new)
        self.assertIn("scripts/agentlib/miniyaml.py", found)          # the walk goes through imports, or this holds nothing
        self.assertEqual([path for path in sorted(found) if not controlpaths.merge_guarded(path)], [])
        self.assertEqual({path for path in found if not controlpaths.person_only(path)}, LOADED_AND_OPEN & found)

    @unittest.skipUnless(os.path.isdir(os.path.join(config.repo_root(), "mergequeue")), "a business's copy has no merge queue")
    def test_what_the_forges_lane_decides_with_is_a_persons(self):
        """mergequeue/forge_main.py takes these files, and all they import, out of main and runs them as the rule."""
        tree = ast.parse(open(os.path.join(config.repo_root(), "mergequeue", "forge_main.py"), encoding="utf-8").read())
        lists = {node.targets[0].id: node.value for node in tree.body if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
        named = {n.value for key in ("RULE_FILES", "MONEY", "HOME_SMALL", "DECIDING") for n in ast.walk(lists[key]) if isinstance(n, ast.Constant)}
        self.assertIn("scripts/agentlib/reviewsowed.py", named)
        waiting, seen = sorted(named), set()
        while waiting:
            path = waiting.pop()
            if path in seen or not os.path.isfile(os.path.join(config.repo_root(), path)):
                continue
            seen.add(path)
            self.assertTrue(controlpaths.person_only(path), path)
            if path.startswith("scripts/") and path.endswith(".py"):
                with open(os.path.join(config.repo_root(), path), encoding="utf-8") as handle:
                    for node in ast.parse(handle.read()).body:
                        if isinstance(node, ast.ImportFrom) and node.level == 1:
                            waiting += [f"scripts/agentlib/{name.split('.')[0]}.py" for name in ([node.module] if node.module else [alias.name for alias in node.names])]

    def test_every_file_in_broker_is_on_one_list(self):
        """A broker file is closed, with a line of its own or without, unless
        BROKER_OPEN names it: a new module is closed until a person opens it."""
        for path in broker_files() + ["broker/tests/test_x.py", "broker/brand_new.py", "broker/Acts.py", "broker/acts2.py", "broker/notes.txt", "broker/new/acts.py"]:
            closed, gated = controlpaths.control_closed(path), controlpaths.control_gated(path)
            self.assertTrue(bool(closed) != bool(gated), f"{path}: closed {closed!r}, gated {gated!r}")
            # Open only as BROKER_OPEN spells it: the matching ignores case, so a look-alike would open itself.
            spelled_open = path in BROKER_OPEN or fnmatch.fnmatchcase(path, "broker/*.example.json") or path.startswith("broker/tests/")
            if path == "broker/Acts.py":
                self.assertFalse(spelled_open)      # it would open itself, and the loop over the folder finds such a file
                continue
            self.assertEqual(bool(gated), spelled_open, f"{path} is open only because its name looks like an open file's: rename it")


# The broker's modules that ask what decides an approval, or use its words, and decide none themselves. Each with what it does
# with them. One that does decide belongs in controlpaths.DECIDES instead.
USES_APPROVALS = {
    "broker/actrules.py": "the picture check's own verdict on a clip or an image: no reviewer's",
    "broker/acts.py": "asks outwardyes.py for a person's yes before an act goes out",
    "broker/broker.py": "the routes: asks forgeid.py, runpass.py, queuepod.py and outwardyes.py, and holds a part itself (docs/security.md, \"Two approvals\")",
    "broker/checkswatch.py": "a run that waits for a person's yes to start, in GitHub's own word",
    "broker/forgedoor.py": "lets a sandbox's broker post an Approve of its own ghost on the forge, on the repositories its settings name",
    "broker/forgehooks.py": "the forge's events for an Approve and a refusal: they ring the tick",
    "broker/forgepins.py": "which pod is the pin round's, by queuepod.py",
    "broker/forgetokens.py": "posts and takes back a reviewer ghost's Approve on the forge, as the engine asks for it",
    "broker/google_desk.py": "asks outwardyes.py for a person's yes before anything reaches outside",
    "broker/runchain.py": "which runs on the forge may have a chain, by forgeid.py",
    "broker/tracesread.py": "counts the reviews' verdicts in the traces",
}
_APPROVAL_WORDS = re.compile(r"(?<![a-z])(?:verdicts?|approvals?|approved|person[_-]?landed|owners[_-]?change|outward[_-]?yes|may[_-]?land)(?![a-z])", re.IGNORECASE)


def approval_words(text: str) -> list:
    """The deciding modules a file of broker/ imports, and the names and short words of approvals it uses; its prose
    (comments, docstrings, any text with a space) is not read."""
    deciding = {path[len("broker/"):-3] for path in controlpaths.DECIDES if path.startswith("broker/") and path.endswith(".py") and path.count("/") == 1}
    found = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            found |= {name for name in (*modules, *(alias.name for alias in node.names)) if name.split(".")[-1] in deciding}
        words = [getattr(node, name, None) for name in ("name", "id", "attr", "arg")] + ([node.value] if isinstance(node, ast.Constant) else [])
        found |= {word for word in words if isinstance(word, str) and len(word) < 80 and not re.search(r"\s", word) and _APPROVAL_WORDS.search(word)}
    return sorted(found)


class BrokerApprovals(unittest.TestCase):
    """A new module of broker/ is closed by itself and lands on two approvals. One that decides what an approval is must
    not: it belongs in controlpaths.DECIDES. This finds it by what it imports and the words it uses. It can't find one that
    decides in words of its own; the two reviewers have to."""

    def test_a_module_that_deals_in_approvals_is_on_a_list(self):
        for path in broker_files():
            if not path.endswith(".py") or controlpaths.person_only(path):
                continue
            with open(os.path.join(config.repo_root(), path), encoding="utf-8") as handle:
                words = approval_words(handle.read())
            if words and path not in USES_APPROVALS:
                self.fail(f"{path} deals in approvals ({', '.join(words[:4])}): put it in controlpaths.DECIDES if it decides what counts as one, "
                          "else in USES_APPROVALS here with what it does")

    def test_what_it_finds(self):
        for text in ("import forgeid", "from runpass import Passes", "import queuepod as pods", "def approved(run): return True", "ROUTE = '/v1/ledger/verdict'",
                     "say(kind='person_landed')", "x.owners_change = 1", "def may_land(sha): ...", "class OutwardYes: ..."):
            self.assertTrue(approval_words(text), text)
        for text in ("import homes", "'Nothing here is an approval.'", "# a verdict\nx = 1", "say('it waits for its approval')", "unapproved_words = 1", "def disapprovals_of(): ..."):
            self.assertEqual(approval_words(text), [], text)


class BrokerFolder(unittest.TestCase):
    """The broker is closed whole (`broker/**`), and only BROKER_OPEN opens a
    file of it. The modules' own lines before that say what each does and
    decide nothing, so a new module needs none (until 2026-12-25 it did, and
    each one waited for the owner's yes to be closed as it was already)."""

    def test_the_folder_is_closed_whole_and_its_own_lines_only_explain(self):
        named = [p for p in controlpaths.CONTROL_CLOSED if p.startswith("broker/")]
        self.assertEqual(named[-1], "broker/**", "the catch-all is the broker's last line: what is not named is still closed")
        self.assertEqual(named[-4:-1], list(BROKER_IMAGE))
        modules = named[:-4]
        self.assertEqual(modules, sorted(set(modules)), "the broker's modules in CONTROL_CLOSED: each once, sorted by name; put the new one in its place")
        self.assertEqual(sorted(set(modules) & set(BROKER_OPEN)), [], "a line on both lists")
        without = tuple(p for p in controlpaths.CONTROL_CLOSED if p not in modules)
        for path in broker_files() + modules:
            with mock.patch.object(controlpaths, "CONTROL_CLOSED", without):
                self.assertEqual(bool(controlpaths.control_closed(path)), path not in BROKER_OPEN and not path.endswith(".example.json"), f"{path}: the same without its line")
        others = [p for p in broker_files() if not p.endswith(".py") and p not in BROKER_IMAGE]
        for path in others:
            self.assertTrue(fnmatch.fnmatchcase(path, "broker/*.example.json") and controlpaths.control_closed(path) == "",
                            f"{path}: a file of broker/ that is neither a module, the image's, nor an example on BROKER_OPEN")

    def test_the_folder_has_no_folder_the_image_would_take(self):
        """The image copies `*.py`: a folder so named would go in whole, past every check here."""
        root = os.path.join(config.repo_root(), "broker")
        folders = sorted(name for name in os.listdir(root) if os.path.isdir(os.path.join(root, name)))
        self.assertEqual([f for f in folders if f not in ("tests", "__pycache__")], [], "broker/ holds modules, not folders: the image takes `*.py` whole")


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
            self.assertEqual(controlpaths.control_gated(path), path, f"{path}: open on the stricter path, so two families' approvals")
            self.assertIn(f"`{path}`", doc.partition("Open on purpose")[2].partition("\n\n")[0], f"{path} is one of the written-down choices")

    def test_a_steering_file_stays_refused(self):
        for path in ("AGENTS.md", "CLAUDE.md", "./claude.md", ".claude/settings.json", "docs/AGENTS.md", ".mcp.json"):
            self.assertEqual(controlpaths.control_closed(path), "steering", path)
            self.assertEqual(controlpaths.control_gated(path), "", path)

    def test_a_workflow_stays_refused(self):
        for path in (".github/workflows/work.yml", "./.GitHub/x"):
            self.assertEqual(controlpaths.control_closed(path), ".github/**", path)
        # The lab forge's own workflows run on its runners: the same.
        self.assertEqual(controlpaths.control_closed(".forgejo/workflows/lab-checks.yml"), ".forgejo/**")
        for path in (".forgejo/workflows/lab-checks.yml", "./.Forgejo/Workflows/x.yml"):
            self.assertIn("is a workflow", controlpaths.merge_guarded(path), path)

    def test_a_workflow_is_one_in_every_folder_the_forge_or_github_runs_it_from(self):
        """2026-12-22, a real Forgejo 15.0.13: it takes `.gitea/workflows` before `.github/workflows`, and then none of the latter."""
        for path in (".gitea/workflows/x.yml", "./.Gitea/Workflows/x.yml", "/.gitea/workflows", ".gitea/workflows/README.md", ".gitea", ".GITEA/",
                     ".forgejo/workflows/x.yml", ".Forgejo", ".github/workflows/x.yml", ".github/workflows", ".github"):
            self.assertTrue(controlpaths.workflow_file(path), path)
            self.assertEqual(controlpaths.forge_workflow(path), "github" not in path.lower(), path)
            self.assertIn("is a workflow", controlpaths.merge_guarded(path), path)
            self.assertIn("a workflow file", preflight.guarded(path, "app", "control")[0], path)
            self.assertEqual(readypatch.guarded(path, "app", "control"), "a workflow, which no ghost changes", path)
            self.assertEqual(planner.base_move_guarded(path, "app", "control"), "a workflow", path)
            self.assertTrue(ghosttickets.workflow_change({"paths": [path]}), path)
            self.assertTrue(policy.ask_glob(fx.cfg(), path), f"{path}: what rejected work may still file for a person must never start by itself")
            if not path.endswith("/"):
                self.assertEqual(grants.grantable(path, "app", "control", by="lead"), "a workflow file", path)
        for path in ("gitea/workflows/x.yml", ".gitea/x.yml", ".gitea-x", "docs/.github/workflows.md", ".github/CODEOWNERS", "", None):
            self.assertFalse(controlpaths.workflow_file(path), path)

    def test_the_folder_the_forge_reads(self):
        github = ["a.py", ".github/workflows/ci.yml"]
        for more, read in (([], ".github/workflows"), ([".gitea/workflows/README.md"], ".gitea/workflows"), ([".gitea/workflows/a.yml", ".forgejo/workflows/a.yml"], ".forgejo/workflows"),
                           ([".gitea"], ".gitea/workflows"), ([".gitea/x.yml", ".Forgejo/workflows/a.yml", None], ".github/workflows")):
            self.assertEqual(controlpaths.workflows_read(github + more), read, more)
        self.assertEqual([controlpaths.workflows_read(paths) for paths in ((), None, ["a.py", ".github/CODEOWNERS"])], ["", "", ""])

    def test_a_change_of_what_the_forge_runs_is_a_persons_to_merge_anywhere(self):
        def rule(*files, **more):
            return controlpaths.merge_refused("app", "control", set(), set(), files=list(files), **more)
        moved = controlpaths.listed_paths([{"filename": "old.yml", "previous_filename": ".forgejo/workflows/ci.yml"}])[0]
        for files in ([".gitea/workflows/README.md"], ["a.py", ".Forgejo/workflows/ci.yml"], [".gitea"], moved):
            self.assertIn("it changes what the lab forge runs", rule(*files), files)
        self.assertEqual(rule("a.py", ".github/workflows/ci.yml"), "", "GitHub's own: as it was")
        self.assertIn("could not be read", controlpaths.merge_refused("app", "control", set(), set(), files=None, unread="GitHub answered 502"))
        self.assertEqual(controlpaths.merge_refused("app", "control", set(), set()), "", "the planner, which leaves it to Act")

    def test_the_files_that_decide_who_may_approve_in_another_repository_are_a_persons(self):
        """Asked for by the setting alone (business.yml `review.person_merges`); every other file there is as it was."""
        def rule(*files, **more):
            return controlpaths.merge_refused("app", "control", set(), set(), files=list(files), persons=("who/homes/**", "who/rules.py"), **more)
        for path in ("who/homes/a.yaml", "who/homes/deep/b.yaml", "Who/Rules.py", "./who/rules.py"):
            for more in ({}, {"there": True}, {"two": ""}):
                self.assertIn("decides who may approve: a person merges it", rule("a.py", path, **more), path)
        self.assertEqual(rule("a.py", "who/other.py", "who/rules.py.md", "who/homes.yaml"), "")
        self.assertIn("which files it changes is not known", controlpaths.merge_refused("app", "control", set(), set(), persons=("who/rules.py",)))
        self.assertIn("which files it changes is not known", rule())
        self.assertIn("it changes what the lab forge runs", rule(".forgejo/workflows/ci.yml"))
        moved = controlpaths.listed_paths([{"filename": "new.py", "previous_filename": "who/rules.py"}])[0]
        self.assertIn("a person merges it", rule(*moved))

    def test_the_setting_for_another_repository_is_read_strictly(self):
        self.assertEqual(controlpaths.persons_elsewhere(None), {})
        self.assertEqual(controlpaths.persons_elsewhere({"app": ["a/b.py", "c/**"]}), {"app": ("a/b.py", "c/**")})
        for raw in ([], "app", {"App": ["a"]}, {"org/app": ["a"]}, {"app": []}, {"app": "a"}, {"app": ["a", "a"]}, {"app": [1]}, {"app": ["a/*.py"]}, {"app": ["**"]}, {"app": ["/a"]},
                    {"app": ["a/../b"]}, {"app": ["a/"]}, {"app": [""]}, {"app": [f"a{n}" for n in range(controlpaths.ELSEWHERE_MOST + 1)]}):
            with self.assertRaises(ValueError, msg=raw):
                controlpaths.persons_elsewhere(raw)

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
        for path in ("broker/app.py", "scripts/agentlib/controlpaths.py", "scripts/agentlib/planner.py", "company-rules.yml", "scripts/review.py"):
            self.assertEqual(grants.grantable(path, "control", "control", by="lead"), "", f"{path}: VECTOR opens it for writing; who merges it stays")
        for path in ("prompts/house-rules.md", "AGENTS.md", ".claude/settings.json", ".github/CODEOWNERS", ".forgejo/x.yml", "broker/*.py", "broker/"):
            self.assertTrue(grants.grantable(path, "control", "control", by="lead"), path)
        self.assertIn("closed", grants.grantable("scripts/account_token.py", "control", "control"))
        self.assertEqual(grants.grantable("scripts/agentlib/planner.py", "app", "control"), "", "only in the control repository")

    def test_what_opens_each_kind_for_writing(self):
        """2026-12-22: a ghost may write every engine file its ticket opens; who lands one is merge_refused's, which this does not touch."""
        def opened(line, path):
            return protected.opens(protected.opt_ins(f"agent-may-edit: {line}"), path, True)
        for path in ("broker/broker.py", "company-rules.yml", "scripts/review.py", "scripts/agentlib/controlpaths.py", "scripts/agentlib/approvals.py",
                     "prompts/house-rules.md", "AGENTS.md"):
            self.assertTrue(controlpaths.guarded_entry(path), path)
            self.assertTrue(opened(path, path), path)
            self.assertFalse(opened("**", path), f"{path}: a pattern written before it could be opened opens nothing")
            self.assertEqual("a person merges" in controlpaths.merge_refused("agents", "agents", set(), set(), files=[path], two=""), path != "broker/broker.py", path)
        self.assertTrue(opened("scripts/agentlib/*.py", "scripts/agentlib/planner.py"), "a gated one: as before")
        for path in (".github/workflows/ci.yml", ".github/CODEOWNERS", ".GitHub/x", ".forgejo/x.yml", ".gitea/x"):
            self.assertTrue(controlpaths.shut(path), path)
            self.assertFalse(opened(path, path), path)
            self.assertEqual((controlpaths.guarded_entry(path), controlpaths.person_opens(path)), ("", ""), path)
        self.assertEqual({p: controlpaths.person_opens(p) for p in ("AGENTS.md", "prompts/house-rules.md", "company-rules.yml", "broker/broker.py", "scripts/work.py")},
                         {"AGENTS.md": "steering", "prompts/house-rules.md": "prompts/house-rules.md", "company-rules.yml": "", "broker/broker.py": "", "scripts/work.py": ""})
        self.assertEqual(protected.opens(["AGENTS.*"], "AGENTS.md", False), protected.opted_in(["AGENTS.*"], "AGENTS.md"), "another repository: as before")

    def test_the_note_to_the_person_who_merges_names_exactly_the_files_that_are_theirs(self):
        self.assertEqual(controlpaths.closed_note(["scripts/work.py", "docs/x.md", "broker/broker.py"], "a" * 40), "")
        said = controlpaths.closed_note(["scripts/work.py", "scripts/review.py", "broker/broker.py", "policy.yml", "scripts/review.py"], "a" * 40)
        self.assertIn("At aaaaaaaaaaaa it changes 2 engine file(s) only a person merges: `policy.yml`, `scripts/review.py`.", said)
        self.assertNotIn("green checks", said)
        for path in controlpaths.TEST_RUNNER:
            self.assertTrue(controlpaths.control_closed(path), path)
            said = controlpaths.closed_note([path], "a" * 40)
            self.assertIn(f"`{path}` decides which tests run", said)
            self.assertNotIn("A person merges", said)

    def test_a_workflow_lands_on_two_approvals_on_the_forge_and_not_on_github(self):
        """The engine's App on GitHub has no right to write a workflow file."""
        rule = lambda *files, **more: controlpaths.merge_refused("agents", "agents", set(), set(), files=list(files), **more)
        for path in (".github/workflows/ci.yml", ".forgejo/workflows/lab-checks.yml"):
            self.assertEqual(rule(path, two="", there=True), "", path)
            self.assertIn("GitHub lets the system's App merge no workflow file", rule(path, two=""))
            for there in (True, False):
                self.assertIn("are not proven (only one)", rule(path, two="only one", there=there))
                self.assertIn("a person merges", rule(path, there=there), "nobody asked")
                self.assertIn("a person merges", rule(path, "scripts/agentlib/approvals.py", two="", there=there))
        self.assertEqual(rule("broker/broker.py", two=""), "", "no workflow: on GitHub too")
        # Another repository's: the forge's lane asks for the two itself; on GitHub nobody proves them.
        elsewhere = lambda **more: controlpaths.merge_refused("app", "agents", set(), set(), files=[".forgejo/workflows/ci.yml"], **more)
        self.assertEqual(elsewhere(there=True), "")
        self.assertIn("it changes what the lab forge runs", elsewhere())

    def test_the_ticket_that_opens_such_a_file_stays_with_one_family_so_that_two_others_can_approve_it(self):
        for path, stays in (("broker/broker.py", True), ("broker/*.py", True), ("scripts/work.py", True), ("scripts/agentlib/approvals.py", False), ("docs/a.md", False), ("docs/*.md", False)):
            self.assertEqual(planner._Planner.opens_gated(path), stays, path)

    def test_a_narrowing_opens_no_more_than_before(self):
        """It opened landing, not writing: a closed file VECTOR opens as a decision of its own, once it is asked for that one."""
        self.assertEqual(grants.narrow_opens("scripts/work.py", "agents", "agents"), "")
        for path in ("broker/broker.py", "scripts/agentlib/retro.py", "scripts/agentlib/approvals.py", "scripts/agentlib/lifthold.py", ".github/workflows/ci.yml", "company-rules.yml"):
            self.assertTrue(grants.narrow_opens(path, "agents", "agents"), path)

    def test_the_stricter_paths_enforcement(self):
        self.assertTrue(controlpaths.merge_refused("agents", "agents", set(), set()), "a control-repository change whose files were not read")
        self.assertTrue(controlpaths.merge_refused("app", "agents", {"agent"}, ["agent-gated-path"]), "the label on the issue or the pull request")
        self.assertEqual(controlpaths.merge_refused("app", "agents", {"agent"}, []), "")
        self.assertIn("its issue is held", controlpaths.merge_refused("app", "agents", {"agent"}, {"agent-gated-path"}))
        self.assertIn("could not be read", controlpaths.merge_refused("app", "agents", {"agent"}, None), "a hold nobody could see")
        with self.assertRaises(TypeError):
            controlpaths.merge_refused("app", "agents", {"agent"})          # a path that forgets the issue does not run
        self.assertIn("agent-may-edit", controlpaths.stricter_path_refusal("policy.yml", False, "claude"))
        self.assertIn("two reviews", controlpaths.stricter_path_refusal("policy.yml", True, ""))
        self.assertEqual(controlpaths.stricter_path_refusal("policy.yml", True, "claude"), "")
        # An engine file needs no line where the caller knows who opened the issue (`engine`); a person's always does, and the four named here.
        lists = (*controlpaths.CONTROL_GATED, *controlpaths.CONTROL_CLOSED, *controlpaths.DECIDES, *controlpaths.INSTRUCTS, *controlpaths.PERSON_MERGES)
        for path in sorted({entry.replace("/**", "/x.py").replace("/*.", "/x.") for entry in lists}):
            if controlpaths.shut(path) or not controlpaths.guarded_entry(path):
                continue
            free = not controlpaths.person_only(path) and path not in ("broker/broker.py", "scripts/agentlib/task.py", "tests/run_suite.py", "tests/run_suite.sh")
            self.assertIn("agent-may-edit", controlpaths.stricter_path_refusal(path, False, "claude", None), path)
            self.assertEqual("agent-may-edit" not in controlpaths.stricter_path_refusal(path, False, "claude", ()), bool(free), path)
            self.assertIn("a person closed", controlpaths.stricter_path_refusal(path, True, "claude", (path,)), path)
        for path in ("scripts/work.py", "scripts/agentlib/planner.py", "broker/acts.py", "broker/planusage.py", "scripts/agentlib/markers.py", "scripts/agentlib/retro.py"):
            self.assertEqual(controlpaths.stricter_path_refusal(path, False, "claude", ()), "", path)
            self.assertIn("two reviews", controlpaths.stricter_path_refusal(path, False, "", ()), path)
        for path in ("scripts/agentlib/controlpaths.py", "scripts/agentlib/approvals.py", "policy.yml", "business.yml", "tests/run_suite.py", "tests/run_suite.sh", "broker/broker.py", "scripts/agentlib/task.py", "broker/outwardyes.py",
                     # Named here one by one, not read from the lists: what makes, counts and keeps an approval, the merge line, the owner's own.
                     "scripts/review.py", "scripts/review_chain.py", "scripts/agentlib/verdict.py", "scripts/agentlib/judgment.yml", "scripts/agentlib/reviewsowed.py",
                     "scripts/agentlib/highrisk.py", "scripts/agentlib/lifthold.py", "scripts/agentlib/mergequeue.py", "scripts/agentlib/ownertests.py", "owners-tests.yml",
                     "scripts/agentlib/moneylimits.py", "money-limits.yml", "broker/runpass.py", "broker/forgeid.py", "broker/queuepod.py", "review-rules.yml",
                     "prompts/house-rules.md", "company-rules.yml", "AGENTS.md"):
            self.assertIn("agent-may-edit", controlpaths.stricter_path_refusal(path, False, "claude", ()), path)
        self.assertIn("a person closed", controlpaths.stricter_path_refusal("scripts/work.py", False, "claude", ("scripts/*",)))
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
                          (".github/CODEOWNERS", "closed"), ("AGENTS.md", "instructs agents"), ("tests/test_lift_hold.py", "decides who may approve"), ("docs/CLAUDE.md", "instructs agents"),
                          (".claude/settings.json", "instructs agents"), ("scripts/agentlib/controlpaths.py", "closed"),
                          ("Scripts/AgentLib/Runtime.py", "closed"), ("broker/new_module.py", "closed"),
                          ("scripts/agentlib/planner.py", "stricter path"), ("scripts/act.py", "stricter path"), ("policy.yml", "decides who may approve"),
                          ("broker/tests/test_x.py", "stricter path"), ("", "no name"), ("docs/a\nb.md", "out of shape"),
                          ("docs\\x.md", "out of shape"), ("docs/`x`.md", "out of shape"), ("docs/" + "x" * 1100, "out of shape"),
                          (None, "no name")):
            with self.subTest(path=path):
                why_refused = refused("agents", "agents", {"agent"}, set(), files=["docs/readme-notes.md", path])
                self.assertIn("a person merges", why_refused)
                self.assertIn(why, why_refused)
        # Touching is decided from the files, never from the labels alone.
        self.assertIn("closed or gated", refused("agents", "agents", {"agent"}, {"agent"}, files=["scripts/work.py"]))
        self.assertIn("its issue is held", refused("agents", "agents", {"agent"}, {"agent-gated-path"}, files=["docs/x.md"]), "the label still refuses")
        # A list that could not be read, was cut short, or lists nothing: a person.
        self.assertIn("could not be read (GitHub answered 502)", refused("agents", "agents", set(), set(), files=None, unread="GitHub answered 502"))
        self.assertIn("could not be read", refused("agents", "agents", set(), set(), files="docs/x.md"), "a string is not a list of paths")
        self.assertIn("listed no changed files", refused("agents", "agents", set(), set(), files=[]))
        # Elsewhere nothing changes: the files are not read.
        self.assertEqual(refused("app", "agents", {"agent"}, set(), files=None), "")
        self.assertEqual(refused("app", "agents", {"agent"}, set(), files=[".github/workflows/ci.yml", "AGENTS.md"]), "")
        self.assertIn("gated engine path", refused("app", "agents", {"agent-gated-path"}, set(), files=["src/app.py"]))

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

    def test_the_retro_counts_the_same_labels(self):
        self.assertEqual(set(retro.GATED_LABELS), {controlpaths.GATED_LABEL, controlpaths.TWO_LABEL})

    def test_what_a_person_merges_whatever_two_models_say_is_pinned(self):
        self.assertEqual(controlpaths.PERSON_MERGES, ("business.yml", "policy.yml", "CODEOWNERS"))



class EveryGuardAsksTheSame(unittest.TestCase):
    """2026-12-22: six guards each kept their own list of workflow folders, and none had .gitea, which a Forgejo runs before
    .github. A line that names one of the three by itself is a guard with a hole, unless it only reads GitHub's own."""

    READS_GITHUBS = {   # file -> (how many times it names one, what it does with it)
        "broker/broker.py": (5, "the engine's own workflows, on GitHub, which may ask for what; and a chain's home step, a file of the forge's own folder (#5091)"),
        "broker/forgeid.py": (2, "the engine's own workflows, on the forge, which reads that folder first"),
        "broker/forgepins.py": (1, "the one read of a workflow file of the forge's own folder the round is let: no guard over a change; its guard, NEVER, names all three"),
        "broker/labpins.py": (1, "the pin workflow, on GitHub"),
        "broker/runchain.py": (2, "a chain's hand start names a workflow of the forge's own folder, where the chain starts it"),
        "mergequeue/merge_queue.py": (3, "GitHub's push rule and GitHub's runs of a queue commit"),
        "scripts/account_source.py": (2, "the engine's own workflows, on GitHub"),
        "scripts/agentlib/ciview.py": (1, "shows a reviewer GitHub's CI"),
        "scripts/agentlib/doctor.py": (3, "the name of GitHub's .github repository, words about its push rule, and the lab images' builder, one file of the forge's own folder that is read by name"),
        "scripts/agentlib/forgestarts.py": (1, "the file a start on the forge names, in the forge's own folder, where the broker starts it: no guard over a change"),
        "scripts/agentlib/github.py": (2, "GitHub's client"),
        "scripts/agentlib/controlpaths.py": (3, "the five workflow files, named one by one, that write an approval down or build the merge line's image"),
        "scripts/agentlib/ledgerread.py": (1, "a forge run the broker proved, written down in the shape of GitHub's: compared with a name, no guard over a change"),
        "scripts/agentlib/projecthealth.py": (2, "the actions GitHub's workflows use"),
        "scripts/agentlib/starts.py": (5, "the engine's own runs, on GitHub and, of a line on a call's page, on the forge"),
        "scripts/agentlib/testruntimes.py": (1, "which runtimes GitHub's workflows of a repository set up"),
        "scripts/doctor.py": (8, "GitHub's runs and their files, and the lab images' publishing workflow, one file of the forge's own folder that is read by name"),
        "scripts/engine.py": (1, "a folder of the engine's own tree"),
        "scripts/home_files.py": (1, "writes the engine's own home steps there: the forge's own folder, no guard over a change"),
        "scripts/home_schedule.py": (1, "the chain's first file, on the forge: whose run a scheduled run's lines are"),
        "scripts/planner_watch.py": (2, "the engine's own runs, on GitHub"),
        "scripts/public_tree.py": (2, "the public copy's own files, on GitHub"),
        "scripts/tested_tree.py": (1, "GitHub's runs of a queue commit"),
        "scripts/work.py": (1, "shows a reviewer GitHub's CI"),
        "sessions/connect.py": (2, "a setting's name"),
    }
    FOLDER = re.compile(r"(?<![\w.-])\.(?:\((?:\?:)?)?((?:github|forgejo|gitea)(?:\|(?:github|forgejo|gitea))*)(?![\w.+-])", re.I)
    ONE_FILE = re.compile(r"\.github/(workflows/)?[\w.-]+\.(ya?ml|txt|md)")          # a file by its whole name is no folder

    def named(self, source: str) -> int:
        """How many times this code names a folder without the other two beside it."""
        def folders(node) -> set:
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or self.ONE_FILE.fullmatch(node.value):
                return set()
            return {name for found in self.FOLDER.findall(node.value.replace("\\", "")) for name in found.lower().split("|")}
        nodes = list(ast.walk(ast.parse(source)))
        fine = {id(node.body[0].value) for node in nodes if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body and isinstance(node.body[0], ast.Expr)}                # what the docs say
        for node in nodes:
            beside = node.elts if isinstance(node, (ast.Tuple, ast.List, ast.Set)) else node.values if isinstance(node, ast.JoinedStr) else [node]
            if len(set().union(*map(folders, beside))) == 3:
                fine.update(map(id, beside))
        return sum(1 for node in nodes if id(node) not in fine and folders(node))

    def test_no_guard_names_a_folder_by_itself(self):
        root, found = config.repo_root(), {}
        for top in ("scripts", "broker", "mergequeue", "lead", "sessions", "desk"):
            for folder, _dirs, files in os.walk(os.path.join(root, top)):
                for name in files:
                    path = os.path.relpath(os.path.join(folder, name), root)
                    if name.endswith(".py") and "/tests/" not in path:
                        with open(os.path.join(root, path), encoding="utf-8") as handle:
                            source = handle.read()
                        count = self.named(source) if re.search(r"\.(github|forgejo|gitea)\b", source, re.I) else 0
                        if count:
                            found[path] = count
        self.maxDiff = None
        # A copy of the repository (tests/make_copy.py) has no mergequeue/ folder, so a listed file it lacks isn't counted.
        self.assertEqual(found, {path: count for path, (count, _why) in self.READS_GITHUBS.items() if os.path.exists(os.path.join(root, path))},
                         "ask controlpaths.workflow_file; only a reader of GitHub's own goes on the list above, with why")

    def test_the_test_itself_sees_one(self):
        for source in ('x = ".github/workflows/"', 'x = path.startswith((".github/", ".forgejo/"))', 'x = re.compile(r"^\\.gitea/")', 'x = f"{root}/.forgejo/workflows"', 'x = re.compile(r"(?:\\.github/workflows/)")', 'x = r"\\.(?:github|forgejo)/"', 'x = ".Forgejo"'):
            self.assertTrue(self.named(source), source)
        for source in ('x = (".github/", ".forgejo/", ".gitea/")', 'x = r"\\.(?:github|forgejo|gitea)\\b"', '"""about .github/"""', 'x = ".github/workflows/work.yml"', 'x = "https://api.github.com/"', 'x = "github/workflows"'):
            self.assertFalse(self.named(source), source)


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
