"""Decision records (docs/decisions/README.md, agentlib/decisions.py): this
repository's own records hold the shape; the gate is shown the records in
force on the default branch of the repository under review; a change it
says contradicts one goes to a person, not to another fix round."""

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (sets up the import path)

import work
from agentlib import config, decisions, projects, verdict

import test_rounds as rounds

FOLDER = os.path.join(config.repo_root(), "docs", "decisions")
RECORD = """# 20261129-000001 — Ghosts write code with the best model

Status: accepted (the owner, 2026-11-29)

The owner wants the best model writing the code.
"""


class OurRecords(unittest.TestCase):
    """Every file in docs/decisions/ but the README is one record of the
    shape the README gives, each id once, and every `superseded by` names a
    record that exists."""

    def test_every_record_holds_the_shape(self):
        names = sorted(name for name in os.listdir(FOLDER) if name != "README.md")
        found = []
        for name in names:
            with open(os.path.join(FOLDER, name), encoding="utf-8") as handle:
                record = decisions.parse(name, handle.read())
            self.assertIsNotNone(record, f"{name} is not a record of the shape docs/decisions/README.md gives")
            found.append(record)
        ids = [record["id"] for record in found]
        self.assertEqual(len(ids), len(set(ids)), "each id once")
        for record in found:
            if record["superseded_by"]:
                self.assertIn(record["superseded_by"], ids, f"{record['id']} names a record that does not exist")
                self.assertGreater(record["superseded_by"], record["id"], "a newer record supersedes an older one")


class Routing(unittest.TestCase):
    """A record names what it applies to and what it builds on; a run loads only the records that
    apply to it (and those they depend on, one level); a linter holds the set together."""

    def record(self, rid, applies="", depends="", body="A rule the reviewer holds a change to.", status="accepted (the coordinator, 2026-12-02)"):
        lines = [f"# {rid} — A decision about something", "", f"Status: {status}"]
        lines += [f"Applies to: {applies}"] if applies else []
        lines += [f"Depends on: {depends}"] if depends else []
        return decisions.parse(f"{rid}-a-decision.md", "\n".join(lines + ["", body]))

    def test_a_record_names_what_it_applies_to_and_depends_on(self):
        rec = self.record("20261202-220000", applies="repos agents; paths scripts/agentlib/**, docs/*.md; kinds fix", depends="20261202-100535")
        self.assertEqual(rec["applies"], {"repos": ["agents"], "paths": ["docs/*.md", "scripts/agentlib/**"], "kinds": ["fix"]})
        self.assertEqual(rec["depends_on"], ["20261202-100535"])
        self.assertNotIn("Applies to", rec["body"])
        self.assertIsNone(self.record("20261202-220001", applies="everything"), "a routing line of another shape is no record")
        self.assertIsNone(self.record("20261202-220002", depends="some time ago"))

    def test_a_ticket_in_one_repository_does_not_load_another_repositorys_records(self):
        mine = self.record("20261202-220000", applies="repos agents; paths scripts/agentlib/**")
        theirs = self.record("20261202-220001", applies="repos brodec")
        everyone = self.record("20261202-220002")
        builds_on = self.record("20261202-220003", applies="repos agents; kinds docs", depends="20261202-220001")
        records = [mine, theirs, everyone, builds_on]
        self.assertEqual([r["id"] for r in decisions.route(records, "agents", ["scripts/agentlib/planner.py"], "fix")], ["20261202-220002", "20261202-220000"])
        self.assertEqual([r["id"] for r in decisions.route(records, "brodec", ["src/app.rs"], "fix")], ["20261202-220002", "20261202-220001"])
        self.assertEqual([r["id"] for r in decisions.route(records, "agents", ["docs/lead.md"], "docs")],
                         ["20261202-220003", "20261202-220002", "20261202-220001"], "a record it depends on comes with it, one level")
        self.assertEqual(decisions.route(records, "agents", ["README.md"], "fix")[0]["id"], "20261202-220002", "outside its paths: not loaded")

    def test_the_linter_finds_what_breaks_the_set(self):
        a = self.record("20261202-220000", depends="20261202-220001")
        b = self.record("20261202-220001", depends="20261202-220000")
        lonely = self.record("20261202-220002", depends="20261202-229999")
        big = self.record("20261202-220003", body="x" * (decisions.MAX_ROUTED_RECORD_CHARS + 1))
        problems = decisions.lint([a, b, lonely, big], {"20261202-220004-bad.md": "# not a record"})
        for words in ("20261202-220004-bad.md: not a record", "20261202-220002: depends on 20261202-229999, which is not a record",
                      "20261202-220000: its dependencies come back to it (a cycle)", "20261202-220003: 4001 characters"):
            self.assertTrue(any(p.startswith(words) for p in problems), (words, problems))
        self.assertEqual(decisions.lint([a, a]), ["20261202-220000: the id is used twice", "20261202-220000: depends on 20261202-220001, which is not a record"])

    def test_our_own_records_lint_clean(self):
        files = {}
        for name in os.listdir(FOLDER):
            if name.endswith(".md"):
                with open(os.path.join(FOLDER, name), encoding="utf-8") as handle:
                    files[name] = handle.read()
        records = decisions.read_files({n: t for n, t in files.items() if n != "README.md"})
        self.assertEqual(decisions.lint(records, files, root=config.repo_root(), repo="agents"), [])

    def test_citations_and_orphans(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "src"))
            with open(os.path.join(root, "src", "parser.py"), "w", encoding="utf-8") as handle:
                handle.write("a\nb\nc\n")
            cited = decisions.parse("20261202-230000-a.md", "# 20261202-230000 — Parsers never raise\n\nStatus: accepted (the owner, 2026-12-02)\n"
                                                             "Cites: src/parser.py:2-3, src/gone.py, src/parser.py:9\n\nSaid so.\n")
            self.assertEqual(cited["cites"], [{"path": "src/parser.py", "start": 2, "end": 3}, {"path": "src/gone.py", "start": 0, "end": 0},
                                              {"path": "src/parser.py", "start": 9, "end": 9}])
            self.assertNotIn("Cites:", cited["body"])
            orphan = decisions.parse("20261202-230001-a.md", "# 20261202-230001 — Pages are static\n\nStatus: accepted (the owner, 2026-12-02)\n"
                                                             "Applies to: paths web/**\n\nSaid so.\n")
            elsewhere = decisions.parse("20261202-230002-a.md", "# 20261202-230002 — The site's pages are static\n\nStatus: accepted (the owner, 2026-12-02)\n"
                                                                "Applies to: repos site; paths web/**\n\nSaid so.\n")
            self.assertEqual(decisions.lint([cited, orphan, elsewhere], root=root, repo="app"), [
                "20261202-230001: applies to paths that match no file here (web/**), so no run loads it",
                "20261202-230000: cites src/gone.py, which is not in the repository",
                "20261202-230000: cites src/parser.py line 9, past its end (line 3)"],
                "another repository's paths are not checked here")
        for bad in ("Cites: ../etc/passwd", "Cites: src/a.py:3-1", "Cites: " + ", ".join(f"f{n}.py" for n in range(11)), "Cites: a b.py"):
            self.assertIsNone(decisions.parse("20261202-230003-a.md", f"# 20261202-230003 — X\n\nStatus: accepted (the owner, 2026-12-02)\n{bad}\n\nY\n"), bad)

    def test_a_record_whose_cited_code_changed_since(self):
        record = decisions.parse("20261202-230000-a.md", "# 20261202-230000 — Parsers never raise\n\nStatus: accepted (the owner, 2026-11-20)\n"
                                                         "Cites: src/parser.py:2-3, src/lexer.py\n\nSaid so.\n")
        days = {"src/parser.py": "2026-12-01", "src/lexer.py": "2026-11-19"}
        self.assertEqual(decisions.stale([record], days.get), [{"id": "20261202-230000", "path": "src/parser.py", "record": "2026-11-20", "changed": "2026-12-01"}])
        self.assertEqual(decisions.stale([record], lambda path: None), [])


class Records(unittest.TestCase):
    def test_a_record_and_what_is_not_one(self):
        record = decisions.parse("20261129-000001-ghosts-write-code-with-the-best-model.md", RECORD)
        self.assertEqual((record["id"], record["title"], record["status"], record["who"], record["date"]),
                         ("20261129-000001", "Ghosts write code with the best model", "accepted", "the owner", "2026-11-29"))
        self.assertIn("best model writing the code", record["body"])
        self.assertIsNone(decisions.parse("0073-best-model.md", RECORD), "a number, not a timestamp")
        self.assertIsNone(decisions.parse("20261129-000002-best-model.md", RECORD), "the heading's id is the file's")
        self.assertIsNone(decisions.parse("20261129-000001-best-model.md", RECORD.replace("Status: accepted (the owner, 2026-11-29)", "Status: accepted")),
                          "who and when are part of the status")
        self.assertIsNone(decisions.parse("20261129-000001-best-model.md", RECORD + "x" * decisions.MAX_RECORD_BYTES))

    def test_the_newest_in_force_first_and_a_superseded_one_left_out(self):
        old = RECORD.replace("Status: accepted", "Status: superseded by 20261201-090000")
        newer = RECORD.replace("20261129-000001", "20261201-090000").replace("the best model", "the lab's model")
        found = decisions.read_files({"20261129-000001-a.md": RECORD, "20261201-090000-b.md": newer + "\nSupersedes: 20261129-000001\n"})
        self.assertEqual([r["id"] for r in decisions.in_force(found)], ["20261201-090000"], "the new record names the one it supersedes")
        other = RECORD.replace("20261129-000001", "20261130-000000").replace("Ghosts write code", "Docs are written")
        found = decisions.read_files({"20261129-000001-a.md": old, "20261201-090000-b.md": newer, "20261130-000000-c.md": other, "README.md": "# Decision records"})
        self.assertEqual([r["id"] for r in decisions.in_force(found)], ["20261201-090000", "20261130-000000"])
        text, shown = decisions.prompt_block(found)
        self.assertEqual(shown, ["20261201-090000", "20261130-000000"])
        self.assertNotIn("20261129-000001", text)
        text, shown = decisions.prompt_block(found, most=len(text) - 10)
        self.assertEqual(shown, ["20261201-090000"], "a record not shown in full cannot be contradicted")
        self.assertIn("Not shown in full", text)


def record(rid: str, title: str, body: str = "Said so.") -> str:
    return f"# {rid} — {title}\n\nStatus: accepted (the coordinator, 2026-12-02)\n\n{body}\n"


def records_of(*pairs) -> list[dict]:
    return decisions.read_files({f"{rid}-r.md": record(rid, title, *rest) for rid, title, *rest in pairs})


class TwoSources(unittest.TestCase):
    """The block holds the company's records first, then the repository's;
    with too many, the company's are kept first, then the repository's
    newest; never more than the cap in whole records."""

    COMPANY = records_of(("20261202-100532", "A check red on main is not the ticket's"), ("20261202-100533", "Design sign-off is the judge's"))
    OWN = records_of(("20261101-000000", "The old rule of this repository"), ("20261201-000000", "The new rule of this repository"))

    def test_company_first_then_the_repositorys_each_newest_first(self):
        text, shown = decisions.sources_block(self.COMPANY, self.OWN, ".agents/decisions")
        self.assertEqual(shown, ["20261202-100533", "20261202-100532", "20261201-000000", "20261101-000000"])
        self.assertLess(text.index("Company-wide"), text.index("This repository's own (.agents/decisions/)"))
        self.assertLess(text.index("20261202-100532"), text.index("This repository's own"))

    def test_with_too_many_the_company_then_the_repositorys_newest(self):
        full, _ = decisions.sources_block(self.COMPANY, self.OWN)
        for most in range(200, len(full) + 1, 7):
            text, shown = decisions.sources_block(self.COMPANY, self.OWN, most=most)
            whole = text.partition("Not shown in full")[0]
            self.assertLessEqual(len(whole.rstrip("\n")), most, f"the whole records fit the cap ({most})")
            order = ["20261202-100533", "20261202-100532", "20261201-000000", "20261101-000000"]
            self.assertEqual(shown, [i for i in order if i in shown])
            if "20261101-000000" in shown:
                self.assertIn("20261201-000000", shown, "the repository's newest before its older")
            if any(i.startswith("20261201") or i.startswith("20261101") for i in shown):
                self.assertTrue({"20261202-100533", "20261202-100532"} <= set(shown), "the company's before the repository's")
            for missing in set(order) - set(shown):
                self.assertIn(missing, text.partition("Not shown in full")[2], "what is left out is still named")
        text, shown = decisions.sources_block(self.COMPANY, self.OWN, most=decisions.MAX_BLOCK_CHARS)
        self.assertEqual(len(shown), 4, "the cap is the block's usual one")

    def test_a_repository_record_with_a_company_records_id_is_left_out(self):
        same = records_of(("20261202-100532", "This repository says otherwise"))
        text, shown = decisions.sources_block(self.COMPANY, same)
        self.assertEqual(shown.count("20261202-100532"), 1)
        self.assertNotIn("This repository's own", text.partition("Not shown in full")[0])
        self.assertIn("the same id as a company-wide record", text)

    def test_either_source_alone(self):
        self.assertEqual(decisions.sources_block(self.COMPANY, [])[1], ["20261202-100533", "20261202-100532"])
        self.assertEqual(decisions.sources_block([], self.OWN)[1], ["20261201-000000", "20261101-000000"])
        self.assertEqual(decisions.sources_block([], []), ("", []))


class CompanyRecords(unittest.TestCase):
    """The control repository's own records reach every review, but only from
    its default branch: the checkout of a run dispatched on any other branch
    gives none."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = os.path.join(self.tmp.name, "docs", "decisions")
        os.makedirs(folder)
        for name, text in {"20261202-100532-red-on-main.md": record("20261202-100532", "A check red on main is not the ticket's"),
                           "README.md": "# Decision records\n", "20261202-100533-too-big.md": record("20261202-100533", "x", "y" * decisions.MAX_RECORD_BYTES)}.items():
            with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                handle.write(text)
        outside = os.path.join(self.tmp.name, "outside.md")
        with open(outside, "w", encoding="utf-8") as handle:
            handle.write(record("20261202-100534", "Through a link"))
        os.symlink(outside, os.path.join(folder, "20261202-100534-link.md"))
        self.event = os.path.join(self.tmp.name, "event.json")
        with open(self.event, "w", encoding="utf-8") as handle:
            json.dump({"repository": {"default_branch": "main"}}, handle)

    def read(self, ref, event=None):
        with mock.patch.dict(os.environ, {"GITHUB_REF_NAME": ref, "GITHUB_EVENT_PATH": event or self.event}):
            return work.company_decisions(self.tmp.name)

    def test_on_the_default_branch_the_folders_records(self):
        found, why = self.read("main")
        self.assertEqual(([r["id"] for r in found], why), (["20261202-100532"], ""), "not the oversized one, not one through a link")

    def test_on_another_branch_none(self):
        found, why = self.read("builder-branch")
        self.assertEqual(found, [])
        self.assertIn("not the control repository's default branch", why)

    def test_without_the_event_none(self):
        found, why = self.read("main", os.path.join(self.tmp.name, "missing.json"))
        self.assertEqual(found, [])
        self.assertIn("could not be read", why)


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class RepositoryRecords(unittest.TestCase):
    """The repository's own records come from `refs/remote/default` of the
    verify job's bare repository: the folder projects.yml names, else
    docs/decisions, else .agents/decisions; never a commit of the change."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.seed = os.path.join(self.tmp.name, "seed")
        os.makedirs(self.seed)
        git(self.seed, "init", "-q", "-b", "main")
        git(self.seed, "config", "user.email", "t@example.com")
        git(self.seed, "config", "user.name", "t")

    def commit(self, files: dict) -> str:
        for path, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.seed, path)), exist_ok=True)
            with open(os.path.join(self.seed, path), "w", encoding="utf-8") as handle:
                handle.write(text)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "c")
        return git(self.seed, "rev-parse", "HEAD")

    def bare(self, default: str, candidate: str = "") -> str:
        bare = os.path.join(self.tmp.name, "publish.git")
        git(self.tmp.name, "init", "-q", "--bare", bare)
        git(self.tmp.name, "--git-dir", bare, "fetch", "-q", self.seed, f"{default}:refs/remote/default")
        if candidate:
            git(self.tmp.name, "--git-dir", bare, "fetch", "-q", self.seed, f"{candidate}:refs/agent/candidate")
        return bare

    def test_the_fallback_folder_when_docs_is_published(self):
        sha = self.commit({"docs/index.md": "# Docs\n", ".agents/decisions/20261202-120000-a.md": record("20261202-120000", "Internal rule")})
        found, folder = work.base_decisions(self.bare(sha))
        self.assertEqual(([r["id"] for r in found], folder), (["20261202-120000"], ".agents/decisions"))

    def test_docs_decisions_first(self):
        sha = self.commit({"docs/decisions/20261202-120001-a.md": record("20261202-120001", "Docs rule"),
                           ".agents/decisions/20261202-120000-a.md": record("20261202-120000", "Internal rule")})
        found, folder = work.base_decisions(self.bare(sha))
        self.assertEqual(([r["id"] for r in found], folder), (["20261202-120001"], "docs/decisions"))

    def test_the_named_folder_alone(self):
        sha = self.commit({"docs/decisions/20261202-120001-a.md": record("20261202-120001", "Docs rule"),
                           "rules/decisions/20261202-120002-a.md": record("20261202-120002", "Named rule")})
        found, folder = work.base_decisions(self.bare(sha), ("rules/decisions",))
        self.assertEqual(([r["id"] for r in found], folder), (["20261202-120002"], "rules/decisions"))

    def test_a_record_the_change_adds_is_never_read(self):
        default = self.commit({"README.md": "x\n"})
        change = self.commit({".agents/decisions/20261202-130000-a.md": record("20261202-130000", "The change's own rule"),
                              "docs/decisions/20261202-130001-a.md": record("20261202-130001", "The change's other rule")})
        found, folder = work.base_decisions(self.bare(default, change))
        self.assertEqual((found, folder), ([], "docs/decisions"))


def routed_record(rid: str, title: str, applies: str = "", depends: str = "") -> str:
    lines = [f"# {rid} — {title}", "", "Status: accepted (the owner, 2026-12-02)"]
    lines += [f"Applies to: {applies}"] if applies else []
    lines += [f"Depends on: {depends}"] if depends else []
    return "\n".join(lines + ["", "Said so.", ""])


class TheWritersRecords(RepositoryRecords):
    """A writer is given the records that apply to its repository
    and to the paths its ticket may change, whole, with those they depend on,
    and every other record in force by id and title; the repository's own
    from its default branch in the clone, never the agent's branch."""

    COMPANY = [decisions.parse(f"{rid}-a.md", routed_record(rid, title, applies)) for rid, title, applies in (
        ("20261202-140000", "Every repository keeps a changelog", ""),
        ("20261202-140001", "The app's API answers JSON", "repos app"),
        ("20261202-140002", "The site's pages are static", "repos site"))]

    def clone(self, default: str, branch: str = "") -> str:
        clone = os.path.join(self.tmp.name, "clone")
        git(self.tmp.name, "init", "-q", clone)
        git(clone, "fetch", "-q", self.seed, f"{default}:refs/remotes/origin/main")
        if branch:
            git(clone, "fetch", "-q", self.seed, f"{branch}:refs/remotes/origin/agent/issue-7")
        return clone

    def words(self, clone: str, scope=None, repo="app", company=None) -> tuple:
        cfg = mock.Mock(control_repo="control")
        with mock.patch.object(work, "company_decisions", lambda root=None: (list(self.COMPANY if company is None else company), "")), \
                mock.patch.object(work, "decision_folders", lambda repo: decisions.FOLDERS), mock.patch("sys.stdout"):
            return work.writer_decisions(cfg, {"repo": repo}, clone, "main", scope)

    def test_the_records_that_apply_whole_and_the_rest_by_title(self):
        sha = self.commit({"docs/decisions/20261202-150000-a.md": routed_record("20261202-150000", "Parsers never raise", "paths src/parser/**",
                                                                                  depends="20261202-150001"),
                           "docs/decisions/20261202-150001-a.md": routed_record("20261202-150001", "Errors are values", "paths lib/**"),
                           "docs/decisions/20261202-150002-a.md": routed_record("20261202-150002", "Docs in plain words", "paths docs/**")})
        words, shown = self.words(self.clone(sha), {"paths": ["src/parser/**"]})
        self.assertEqual(shown, ["20261202-140001", "20261202-140000", "20261202-150001", "20261202-150000"],
                         "the company's that apply, then this repository's and the record it depends on, newest first")
        # A scope wider than a record's paths still loads it; a narrower one too.
        self.assertIn("20261202-150000", self.words(self.clone(sha), {"paths": ["src/**"]})[1])
        self.assertNotIn("20261202-150000", self.words(self.clone(sha), {"paths": ["web/**"]})[1])
        self.assertIn("DECISION RECORDS", words)
        self.assertIn("Parsers never raise\nStatus: accepted", words)
        self.assertIn("- 20261202-140002 — The site's pages are static (company-wide; repos site)", words, "another repository's: by title only")
        self.assertIn("- 20261202-150002 — Docs in plain words (docs/decisions/; paths docs/**)", words)
        self.assertNotIn("Said so.\n\n## 20261202-140002", words)

    def test_with_no_scope_every_path_matches(self):
        sha = self.commit({"docs/decisions/20261202-150000-a.md": routed_record("20261202-150000", "Parsers never raise", "paths src/parser/**")})
        _words, shown = self.words(self.clone(sha))
        self.assertIn("20261202-150000", shown)
        self.assertNotIn("20261202-140002", shown)

    def test_a_record_on_the_agents_branch_is_never_read(self):
        default = self.commit({"README.md": "x\n"})
        branch = self.commit({"docs/decisions/20261202-160000-a.md": routed_record("20261202-160000", "The agent's own rule")})
        words, shown = self.words(self.clone(default, branch), company=[])
        self.assertEqual((words, shown), ("", []))

    def test_the_control_repository_reads_its_records_once(self):
        sha = self.commit({"docs/decisions/20261202-140000-a.md": routed_record("20261202-140000", "Every repository keeps a changelog")})
        _words, shown = self.words(self.clone(sha), repo="control")
        self.assertEqual(shown, ["20261202-140000"])

    def test_the_index_has_a_budget(self):
        many = [decisions.parse(f"2026120{d}-1{n:05d}-a.md", routed_record(f"2026120{d}-1{n:05d}", "A long title " * 12, "repos elsewhere"))
                for d in range(1, 3) for n in range(80)]
        text = decisions.index_text(many, [], [])
        self.assertLessEqual(len(text), decisions.MAX_INDEX_CHARS + 200)
        self.assertTrue(text.rstrip().endswith("(no room)"))
        self.assertEqual(decisions.index_text(many[:1], [], [many[0]["id"]]), "", "nothing left out: no index")
class TheLeadsIndex(unittest.TestCase):
    """The status feed carries the company's records in force as
    an index the lead routes by (`records`), never their bodies, and the
    Status issue leaves it out."""

    def test_the_index_of_the_records_in_force(self):
        from agentlib import feed
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "docs", "decisions"))
            files = {"20261202-170000-a.md": "# 20261202-170000 — The video uses the house track\n\nStatus: accepted (the owner, 2026-12-02)\n"
                                             "Applies to: repos app; paths src/video/**\nDepends on: 20261202-160000\n\nSaid so.\n",
                     "20261202-160000-b.md": record("20261202-160000", "Music is licensed"),
                     "20261202-150000-c.md": "# 20261202-150000 — Old\n\nStatus: superseded by 20261202-160000 (the owner, 2026-12-02)\n\nGone.\n",
                     "notes.md": "not a record"}
            for name, text in files.items():
                with open(os.path.join(root, "docs", "decisions", name), "w", encoding="utf-8") as handle:
                    handle.write(text)
            with mock.patch.object(config, "repo_root", lambda: root):
                built = feed._Feed(fx.cfg(), None, {}, (), fx.NOW, True)
                index = built.records()
        self.assertEqual(index["repo"], fx.cfg().control_repo)
        self.assertEqual([i["id"] for i in index["items"]], ["20261202-170000", "20261202-160000"], "in force, newest first")
        self.assertEqual(index["items"][0], {"id": "20261202-170000", "file": "20261202-170000-a.md", "title": "The video uses the house track",
                                             "applies": {"repos": ["app"], "paths": ["src/video/**"]}, "depends_on": ["20261202-160000"]})
        self.assertNotIn("Said so.", json.dumps(index), "titles and routing only")

    def test_no_folder_no_index(self):
        from agentlib import feed
        with tempfile.TemporaryDirectory() as root, mock.patch.object(config, "repo_root", lambda: root):
            self.assertIsNone(feed._Feed(fx.cfg(), None, {}, (), fx.NOW, True).records())


class TheProjectsEntry(unittest.TestCase):
    BASE = "projects:\n  app:\n    status: paused\n    about: \"The company's web app.\"\n    visibility: private\n"

    def test_a_named_folder_and_the_default_order(self):
        registry = projects.parse(self.BASE + "    decisions: .agents/rules/\n")
        self.assertEqual(registry.decision_folders("app"), (".agents/rules",))
        self.assertEqual(projects.parse(self.BASE).decision_folders("app"), ("docs/decisions", ".agents/decisions"))
        self.assertEqual(registry.decision_folders("not-listed"), ("docs/decisions", ".agents/decisions"))

    def test_a_path_that_is_not_a_folder_in_the_repository_is_refused(self):
        for bad in ("../elsewhere", "/etc/decisions", "docs/../x", "./docs", "a b", "x" * 121):
            with self.assertRaises(projects.ProjectsError, msg=bad):
                projects.parse(self.BASE + f"    decisions: \"{bad}\"\n")


def answer(verdict_="request_changes", contradicts=None):
    data = json.loads(fx.answer(verdict_, "medium", ["Contradicts decision 20261129-000001: it switches agent runs to a smaller model."]))
    if contradicts is not None:
        data["contradicts"] = contradicts
    return json.dumps(data)


class Contradicts(unittest.TestCase):
    ONE = [{"decision": "20261129-000001", "why": "It switches agent runs to a smaller model."}]

    def test_kept_only_for_a_record_the_reviewer_was_shown(self):
        self.assertEqual(verdict.evaluate(answer(contradicts=self.ONE), changed=fx.CHANGED, decisions=["20261129-000001"])["contradicts"], self.ONE)
        self.assertEqual(verdict.evaluate(answer(contradicts=self.ONE), changed=fx.CHANGED, decisions=["20261130-000000"])["contradicts"], [])
        self.assertEqual(verdict.evaluate(answer(contradicts=self.ONE), changed=fx.CHANGED)["contradicts"], [], "no records shown, no contradiction")

    def test_of_another_shape_the_answer_is_refused(self):
        for bad in ({"decision": "20261129-000001"}, [{"decision": "0073", "why": "x"}], [{"decision": "20261129-000001", "why": ""}],
                    [{"decision": "20261129-000001", "why": "x", "extra": 1}], self.ONE * 4):
            self.assertEqual(verdict.evaluate(answer(contradicts=bad), changed=fx.CHANGED, decisions=["20261129-000001"])["verdict"], "unavailable", bad)
        self.assertEqual(verdict.evaluate(answer("approve", self.ONE), changed=fx.CHANGED, decisions=["20261129-000001"])["verdict"], "unavailable",
                         "an approval cannot name a contradicted record")

    def test_it_reaches_the_finish_job_through_the_review_jobs_output(self):
        result = verdict.evaluate(answer(contradicts=self.ONE), changed=fx.CHANGED, decisions=["20261129-000001"])
        self.assertEqual(work.read_contradicts_output(work.ticket_output(result)), self.ONE)
        self.assertNotIn("contradicts", json.loads(work.ticket_output(verdict.evaluate(answer(), changed=fx.CHANGED))))
        self.assertEqual(work.read_contradicts_output("not json"), [])
        self.assertEqual(work.read_contradicts_output(json.dumps({"contradicts": [{"decision": "x", "why": "y"}]})), [])


rounds.CASES["decision-contradicted"] = {
    "id": "decision-contradicted",
    "issue": {"title": "Use the small model for agent runs", "body": "Switch agent runs to the small model.\n\nDone when: business.yml names it."},
    "base": {"business.yml": "agent_model: opus\n", "docs/decisions/20261129-000001-ghosts-write-code-with-the-best-model.md": RECORD,
             "docs/decisions/README.md": "# Decision records\n"},
    "rounds": [{
        "author": {"files": {"business.yml": "agent_model: haiku\n"},
                   "out": {"acceptance.md": "business.yml names the small model.", "pr-title.txt": "Use the small model", "pr-body.md": "Switches the model."}},
        "gate": {"verdict": "request_changes", "risk": "medium",
                 "reasons": ["Contradicts decision 20261129-000001: it switches agent runs away from the best model."]},
    }],
}


class ContradictedDecisionGoesToAPerson(rounds.Replay):
    """A work run whose gate says the change goes against a decision record
    in force: the gate was shown the record; no fix round starts; the issue
    gets the reviewer's words and the blocked label, which is Needs you."""

    CASE = "decision-contradicted"

    def gate(self, cfg, prompt_text, key, family=None, addressed=()):
        status, note, text = super().gate(cfg, prompt_text, key)
        data = json.loads(text)
        if data["verdict"] == "approve":
            return status, note, text
        data["contradicts"] = [{"decision": "20261129-000001", "why": "It switches agent runs away from the best model."}]
        return status, note, json.dumps(data)

    def test_no_fix_round_and_a_card_for_a_person(self):
        self.replay()
        self.assertEqual(self.round_no, 1, "no fix round")
        (gate,) = self.prompts["gate"]
        records = gate.partition("BEGIN DECISION RECORDS")[2].partition("END DECISION RECORDS")[0]
        self.assertIn("20261129-000001 — Ghosts write code with the best model", records)
        self.assertIn("The decisions on record", gate)
        self.assertEqual(self.published(), [])
        said = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7]
        self.assertTrue(any("goes against a decision on record" in text and "20261129-000001" in text for text in said), said)
        self.assertIn(("add_labels", "app", 7, ("agent-blocked",)), self.gh.log)



_FIRST = rounds.CASES["decision-contradicted"]["rounds"][0]
rounds.CASES["no-records"] = dict(rounds.CASES["decision-contradicted"], id="no-records", base={"business.yml": "agent_model: opus\n"}, rounds=[
    _FIRST, {"author": {"files": {"business.yml": "agent_model: haiku  # the issue asks for it\n"}, "out": _FIRST["author"]["out"]},
             "gate": {"verdict": "approve", "risk": "low", "reasons": ["[ok] Does what the issue asks."]}}])


class NoRecordsNoContradiction(ContradictedDecisionGoesToAPerson):
    """The same answer from a gate that was shown no records: the
    contradiction does not count, and the request for changes is an
    ordinary fix round."""

    CASE = "no-records"

    def test_no_fix_round_and_a_card_for_a_person(self):
        self.replay()
        self.assertNotIn("DECISION RECORDS", self.prompts["gate"][0])
        self.assertEqual(self.round_no, 2)
        self.assertNotIn(("add_labels", "app", 7, ("agent-blocked",)), self.gh.log)


rounds.CASES["company-record"] = dict(rounds.CASES["decision-contradicted"], id="company-record", base={"business.yml": "agent_model: opus\n"})


class CompanyRecordReachesTheReviewer(ContradictedDecisionGoesToAPerson):
    """A record the company keeps in the control repository, none in the
    repository under review: the gate is shown it under Company-wide, and a
    contradiction of it goes to a person with the reviewer's words (a
    private repository)."""

    CASE = "company-record"

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(work, "company_decisions", lambda root=None: (decisions.read_files({"20261129-000001-a.md": RECORD}), ""))
        patch.start()
        self.addCleanup(patch.stop)

    def test_no_fix_round_and_a_card_for_a_person(self):
        super().test_no_fix_round_and_a_card_for_a_person()
        records = self.prompts["gate"][0].partition("BEGIN DECISION RECORDS")[2].partition("END DECISION RECORDS")[0]
        self.assertIn("Company-wide", records)
        self.assertNotIn("This repository's own", records)
        said = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7]
        self.assertTrue(any("away from the best model" in text for text in said), "a private repository gets the reviewer's words")


class OnlyTheRecordsThatApply(CompanyRecordReachesTheReviewer):
    """The company keeps a record for this repository and one for another; the gate is shown only the
    one that applies, and its Reviews line says which it was shown."""

    OTHER = ("# 20261129-000002 — Another product's own rule\n\nStatus: accepted (the owner, 2026-11-29)\nApplies to: repos brodec\n\n"
             "Only for the messenger.\n")

    def setUp(self):
        super().setUp()
        both = decisions.read_files({"20261129-000001-a.md": RECORD.replace("Status: accepted (the owner, 2026-11-29)",
                                                                             "Status: accepted (the owner, 2026-11-29)\nApplies to: repos app"),
                                     "20261129-000002-b.md": self.OTHER})
        patch = mock.patch.object(work, "company_decisions", lambda root=None: (both, ""))
        patch.start()
        self.addCleanup(patch.stop)

    def test_no_fix_round_and_a_card_for_a_person(self):
        super().test_no_fix_round_and_a_card_for_a_person()
        records = self.prompts["gate"][0].partition("BEGIN DECISION RECORDS")[2].partition("END DECISION RECORDS")[0]
        self.assertNotIn("20261129-000002", records, "another repository's record is not loaded")
        lines = [c["body"] for cs in self.control.comment_map.values() for c in cs if c["body"].startswith("<!-- agent-review ") and "issue=7" in c["body"]]
        self.assertTrue(any(" records=1 " in body and "Decision records shown: 20261129-000001" in body for body in lines), lines)


class CompanyRecordInAPublicRepository(CompanyRecordReachesTheReviewer):
    """The same in a public repository: the comment names the record by id
    only; the reviewer's words about a private record stay off it."""

    def setUp(self):
        super().setUp()
        # Public as the finish job asks it (policy.repo_public); the run's lane
        # stays the private one the harness dispatches on.
        patch = mock.patch.object(work.policies, "repo_public", lambda repo: True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_no_fix_round_and_a_card_for_a_person(self):
        self.replay()
        self.assertEqual(self.round_no, 1, "no fix round")
        said = [entry[3] for entry in self.gh.did("comment") if entry[2] == 7]
        comment = next(text for text in said if "goes against a decision on record" in text)
        self.assertIn("20261129-000001", comment)
        self.assertNotIn("away from the best model", comment)
        self.assertIn("this repository is public", comment)


if __name__ == "__main__":
    unittest.main()
