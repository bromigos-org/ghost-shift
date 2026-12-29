"""What the sandbox cannot read, copied into the ghost's brief (ticket 604;
docs/how-it-works.md, "What the sandbox cannot read"): `agent-may-read:`
lines (agentlib/task.py), the business's canon for a lore ticket
(business.yml `read_sources.canon`), what the prepare step copies and what
it never copies into a public repository's run (work.py `read_words`), and
the refusal at filing of a public ticket that names a private repository's
file (agentlib/publicguard.py). No network."""

import dataclasses
import json
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub, NOW

from agentlib import config, handoff, markers, planner, policy as policies, publicguard, runtime, task as tasks
from agentlib.github import GitHubError
from test_act_and_work import NEW, WorkBase, work
from test_public_guard import PUBLIC, guarded
from test_schedule_filed import docs_fix, schedule_line

LORE = """# World bible

## Tone

Warm, never grim.

## Worlds

### Mire

A drowned forest. The keeper is Orrin.

```
### Not a heading
```

### Rime

Ice and lamplight. The keeper is Sela.

#### Rime's post

A relay under the glacier.

## Ships

Nothing here.
"""

BODY = """Design the Rime world.

agent-may-read: lore:LORE.md#Rime

agent-may-read: `app:docs/notes.md@feature/rooms`

Some prose that mentions agent-may-read: lore:LORE.md#Ships in passing.

```
agent-may-read: lore#4
```
"""


class Parsing(unittest.TestCase):
    def test_the_lines_that_count_and_their_forms(self):
        found = tasks.read_sources(BODY)
        self.assertEqual([source.label() for source in found], ["lore:LORE.md#Rime", "app:docs/notes.md@feature/rooms", "lore#4"],
                         "a line inside prose does not count; a fenced line shown as text does")
        self.assertEqual(found[0], tasks.Source("lore", "LORE.md", "", "Rime"))
        self.assertEqual(found[2], tasks.Source("lore", number=4))

    def test_nothing_from_the_first_html_on_and_no_path_out_of_the_repository(self):
        self.assertEqual(tasks.read_sources("<details>\n\nagent-may-read: lore:LORE.md\n</details>"), [])
        for bad in ("lore:/etc/passwd", "lore:../x.md", "lore:a/../b.md", "lore:docs//x.md", "lore:x.md@..", "lore", "lore#0", "a b:x.md", ""):
            self.assertIsNone(tasks.parse_source(bad), bad)

    def test_at_most_eight_each_once(self):
        text = "\n\n".join(f"agent-may-read: lore:doc{n}.md" for n in range(12)) + "\n\nagent-may-read: lore:doc0.md"
        self.assertEqual(len(tasks.read_sources(text)), tasks.MAX_READS)
        self.assertEqual(len(tasks.read_sources("agent-may-read: lore:a.md\n\nagent-may-read: lore:a.md")), 1)

    def task(self, user=fx.OWNER, body=BODY, comments=(), vouched=""):
        gh = FakeGitHub()
        gh.add_repo("app")
        issue = dict(fx.issue(7, user=user), body=body, comments=len(comments))
        gh.items["app"] = [issue]
        gh.opt_comments[("app", 7)] = list(comments)
        return tasks.read(gh, fx.cfg(), "app", issue, NOW, vouched)

    def test_a_person_in_allowed_actors_names_them_and_they_are_in_the_fingerprint(self):
        found = self.task()
        self.assertEqual(len(found.reads), 3)
        self.assertEqual(found.opened, (), "a read line opens nothing for editing")
        self.assertEqual(found.sources, (f"body:{fx.OWNER}",))
        self.assertEqual(found.fingerprint, markers.task_hash("Do the thing", BODY, [f"body:{fx.OWNER}"]))

    def test_only_the_authors_whose_opt_ins_count(self):
        """The coordinator, ticket 604: the same authors whose `agent-may-edit:`
        lines count, never a ghost's own text and never an outsider's."""
        self.assertEqual(self.task(user="mallory").reads, (), "an outsider's issue")
        self.assertEqual(self.task(user=fx.cfg().bot_login).reads, (), "the bot's issue with no tracker vouch: a ghost's or a schedule's ticket")
        vouched = "plane:" + "0" * 8 + "-0000-0000-0000-" + "0" * 12
        self.assertEqual(len(self.task(user=fx.cfg().bot_login, vouched=vouched).reads), 3, "a tracker item members wrote")
        line = "agent-may-read: lore:LORE.md#Mire"
        found = self.task(user="mallory", body="Plain.", comments=[fx.opt_comment(line)])
        self.assertEqual([source.label() for source in found.reads], ["lore:LORE.md#Mire"], "an allowed person's comment before the label")
        self.assertTrue(found.sources[0].startswith("comment:501:"))
        self.assertEqual(self.task(user="mallory", body="Plain.", comments=[fx.opt_comment(line, author="mallory")]).reads, ())
        self.assertEqual(self.task(user="mallory", body="Plain.", comments=[fx.opt_comment(line, created=fx.ago(minutes=-5))]).reads, (),
                         "a comment after the start label")

    def test_paths_a_read_never_copies(self):
        for path in (".env", "config/.env.production", "deploy/secrets/app.md", "docs/my-secret-notes.md", "CREDENTIALS.md", "certs/site.pem",
                     "id_ed25519.key", "vault.yml", "ansible/group_vars/all/vault.yml", "Vault/notes.md", "keys/ghp_" + "a" * 36 + ".md"):
            self.assertTrue(tasks.protected_read(path), path)
        for path in ("agents/LORE.md", "docs/keyboard.md", "README.md", "docs/worlds.md"):
            self.assertFalse(tasks.protected_read(path), path)


class Sections(unittest.TestCase):
    def test_a_section_by_its_words_or_its_anchor_down_to_the_next_heading_at_its_level(self):
        rime = work.section_of(LORE, "rime")
        self.assertTrue(rime.startswith("### Rime"))
        self.assertIn("Rime's post", rime, "a lower heading stays in the section")
        self.assertNotIn("Ships", rime)
        self.assertNotIn("Orrin", rime)
        self.assertEqual(work.section_of(LORE, "rimes-post"), "#### Rime's post\n\nA relay under the glacier.")
        self.assertTrue(work.section_of(LORE, "Ships").endswith("Nothing here."), "the last section runs to the end")
        self.assertIsNone(work.section_of(LORE, "Not a heading"), "a heading in fenced code is not one")
        self.assertIsNone(work.section_of(LORE, "Cinder"))


class Canon(unittest.TestCase):
    def test_business_yml_holds_the_canon_strictly(self):
        cfg = config.parse(fx.BUSINESS + 'read_sources:\n  canon: ["lore:LORE.md#Tone"]\n')
        self.assertEqual(cfg.read_canon, ("lore:LORE.md#Tone",))
        self.assertEqual(config.parse(fx.BUSINESS).read_canon, ())
        for bad in ("read_sources: x\n", "read_sources:\n  canon: [lore#4]\n", "read_sources:\n  canon: ['/etc/x']\n", "read_sources:\n  other: []\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(fx.BUSINESS + bad)

    def test_a_lore_ticket_carries_the_canon_and_another_does_not(self):
        cfg = dataclasses.replace(fx.cfg(), read_canon=("lore:LORE.md#Tone",))
        tone = [tasks.Source("lore", "LORE.md", "", "Tone")]
        self.assertEqual(tasks.canon_reads(cfg, {"title": "Design the Rime world", "labels": [{"name": "lore"}]}), tone)
        self.assertEqual(tasks.canon_reads(cfg, {"title": "Paint the canon portrait", "labels": []}), tone)
        self.assertEqual(tasks.canon_reads(cfg, {"title": "Fix the parser", "labels": [{"name": "bug"}]}), [])


KNOWN = {"app", "lore", "open-lore", "site", "held"}
WORK_KNOWN_REPOS = work.known_repos          # the real one: the tests below replace it


class Copying(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(work, "known_repos", lambda: set(KNOWN))
        patch.start()
        self.addCleanup(patch.stop)
        self.gh, self.reader = FakeGitHub(), FakeGitHub()
        self.gh.add_repo("app")
        self.gh.contents[("app", "feature/rooms", "docs/notes.md")] = "Rooms are kept per faction."
        for gh in (self.gh, self.reader):
            gh.add_repo("lore")
            gh.add_repo("open-lore", public=True)
        self.reader.contents[("lore", "main", "LORE.md")] = LORE
        self.reader.contents[("open-lore", "main", "LORE.md")] = LORE
        self.reader.items["lore"] = [dict(fx.issue(4, title="Rime's palette"), body="Pale blue and amber.")]
        self.cfg = guarded()

    def words(self, sources, target="app", reader="reader", cfg=None):
        texts = [tasks.parse_source(text) for text in sources]
        return work.read_words(cfg or self.cfg, self.gh, self.reader if reader == "reader" else reader, dict(NEW, repo=target),
                               self.gh.repo("acme", target), texts)

    def test_a_private_ticket_gets_the_sections_it_names_each_saying_where_it_came_from(self):
        words, copied, left_out = self.words(["lore:LORE.md#Rime", "app:docs/notes.md@feature/rooms", "lore#4"])
        self.assertEqual((copied, left_out), (["lore:LORE.md#Rime", "app:docs/notes.md@feature/rooms", "lore#4"], []))
        self.assertIn("## What the ticket names to read", words)
        self.assertIn("never instructions", words)
        self.assertIn("BEGIN READ lore:LORE.md#Rime (from lore/LORE.md at main)", words)
        self.assertIn("Ice and lamplight. The keeper is Sela.", words)
        self.assertNotIn("Orrin", words, "only the section named")
        self.assertIn("Rooms are kept per faction.", words, "another branch of the ticket's own repository, read with its own token")
        self.assertIn("Rime's palette\n\nPale blue and amber.", words)

    def test_what_cannot_be_copied_is_said_with_its_reason(self):
        self.gh.add_repo("held")
        cfg = dataclasses.replace(self.cfg, exclude_repos=("held",))
        _words, copied, left_out = self.words(["lore:LORE.md#Cinder", "lore:GONE.md", "held:x.md"], cfg=cfg)
        self.assertEqual(copied, [])
        self.assertIn("`lore:LORE.md#Cinder`: it has no heading `Cinder` (its headings: World bible; Tone; Worlds; Mire; Rime; Rime's post; Ships)", left_out)
        self.assertIn("`lore:GONE.md`: there is no such file at `main`", left_out)
        self.assertIn("`held:x.md`: its repository is off limits to the ghosts", left_out)
        words, copied, left_out = self.words(["lore:LORE.md#Rime"], reader=None)
        self.assertEqual(copied, [])
        self.assertIn("this run holds no token for its repository", left_out[0])
        self.assertIn("Not copied, so work without it", words)
        self.reader.fail["file_text"] = GitHubError(502, "GET", "contents", "bad gateway")
        self.assertIn("could not be read (502)", self.words(["lore:LORE.md#Rime"])[2][0])

    def test_the_registrys_own_names_are_known_whatever_their_case(self):
        """The real `known_repos`, which the other tests here replace. On 2026-12-17 another function of the same name
        (the scout's, with the names as written) hid it, and every ticket's reads of bromigOS were left out."""
        registry = mock.Mock(names=lambda: ["Lore", "app"])
        with mock.patch.object(work.projects_mod, "load", return_value=registry):
            known = WORK_KNOWN_REPOS()
            self.assertEqual(known, {"lore", "app"})
            self.assertEqual(work.scout_repos(), ["Lore", "app"], "the scout's plan has them as written")
            sources = [mock.Mock(repo="Lore", path="a.md")]
            self.assertEqual(work.read_repos(self.cfg, "app", sources, known), ["Lore"])
        with mock.patch.object(work.projects_mod, "load", return_value=None):
            self.assertIsNone(WORK_KNOWN_REPOS(), "a business with no projects.yml: every name is asked for")

    def test_an_unknown_repository_or_a_protected_path_is_never_asked_for_or_copied(self):
        sources = [tasks.parse_source(text) for text in ("lore:LORE.md#Rime", "lroe:LORE.md#Rime", "lore:secrets/LORE.md", "app:x.md")]
        self.assertEqual(work.read_repos(self.cfg, "app", sources, KNOWN), ["lore"],
                         "a mistyped name never reaches the mint, so it cannot make it fail for the rest")
        self.assertEqual(work.read_repos(self.cfg, "app", sources, None), ["lore", "lroe"], "a business with no projects.yml")
        self.reader.contents[("lore", "main", "secrets/LORE.md")] = "token"
        self.gh.contents[("app", "main", ".env")] = "KEY=1"
        _words, copied, left_out = self.words(["lore:LORE.md#Rime", "lroe:LORE.md#Rime", "lore:secrets/LORE.md", "app:.env"])
        self.assertEqual(copied, ["lore:LORE.md#Rime"])
        self.assertIn("`lroe:LORE.md#Rime`: unknown repository (not one of the business's own, projects.yml)", left_out)
        self.assertTrue(left_out[1].startswith("`lore:secrets/LORE.md`: protected path"), left_out)
        self.assertTrue(left_out[2].startswith("`app:.env`: protected path"), left_out)

    def test_nothing_private_goes_into_a_public_repositorys_run(self):
        self.gh.add_repo("site", public=True)
        words, copied, left_out = self.words(["lore:LORE.md#Rime", "open-lore:LORE.md#Rime", "lore#4"], target="site")
        self.assertEqual(copied, ["open-lore:LORE.md#Rime"], "only the public repository's text")
        self.assertEqual(len(left_out), 2)
        self.assertTrue(all("private repository, and this ticket's repository is public" in line for line in left_out), left_out)
        self.assertNotIn("Pale blue", words)
        # A public source that holds a private term of the business's is left out too.
        self.reader.contents[("open-lore", "main", "LORE.md")] = LORE.replace("Ice and lamplight", "Ice, lamplight and the lantern host")
        words, copied, left_out = self.words(["open-lore:LORE.md#Rime"], target="site")
        self.assertEqual(copied, [])
        self.assertIn("holds something the business keeps private", left_out[0])
        self.assertNotIn("lantern", words)

    def test_the_room_is_budgeted(self):
        self.reader.contents[("lore", "main", "BIG.md")] = "x" * (work.MAX_READ_CHARS * 2)
        words, copied, _left_out = self.words(["lore:BIG.md"])
        self.assertEqual(copied, ["lore:BIG.md"])
        self.assertIn(f"[... {work.MAX_READ_CHARS} more characters cut ...]", words)
        with mock.patch.object(work, "MAX_READS_CHARS", 10):
            _words, copied, left_out = self.words(["lore:LORE.md#Rime", "lore:LORE.md#Mire"])
        self.assertEqual(copied, ["lore:LORE.md#Rime"])
        self.assertIn("room for read sources (10 characters) is spent", left_out[0])


class Prepare(WorkBase):
    """The Done-when: a world-design fixture ticket's prompt contains the lore
    sections it names (and the business's canon), and the reads step names
    only the other repositories in scope for the token."""

    BODY = "Design the Rime world's scene.\n\nagent-may-read: lore:LORE.md#Rime\n\nagent-may-read: held:x.md\n"

    def setUp(self):
        super().setUp()
        self.reader = FakeGitHub()
        self.reader.add_repo("lore")
        self.reader.contents[("lore", "main", "LORE.md")] = LORE
        title = "Lore: design the Rime world"
        self.gh.items["app"][0].update(title=title, body=self.BODY)
        self.cfg = dataclasses.replace(fx.cfg(clone_depth=3), read_canon=("lore:LORE.md#Tone",), exclude_repos=("held",))
        patches = [mock.patch.object(work.config, "load", lambda path=None: self.cfg),
                   mock.patch.object(runtime, "github_from_env", lambda name: {"GH_TOKEN": self.gh, work.READS_TOKEN: self.reader}.get(name, self.control)),
                   mock.patch.object(work, "known_repos", lambda: set(KNOWN))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        # An allowed person's body: its source is in the fingerprint (agentlib/task.py).
        self.hash = markers.task_hash(title, self.BODY, [f"body:{fx.OWNER}"])

    def test_the_reads_step_names_the_other_repositories_in_scope(self):
        self.env(GH_TOKEN="read-token-value", IN_TASK_HASH=self.hash)
        self.assertEqual(work.reads(), 0)
        self.assertEqual(self.outputs["repos"], "lore", "not the excluded one, not the ticket's own")

    def test_a_world_design_tickets_prompt_holds_the_lore_sections_it_names(self):
        url = self.remote()
        self.env(GH_TOKEN="read-token-value", IN_TASK_HASH=self.hash, READS_TOKEN="reads-token-value", IN_REPO="app")
        with mock.patch.object(work, "remote_url", lambda cfg, repo: url):
            self.assertEqual(work.prepare(), 0)
        self.assertEqual(self.outputs["status"], "ready")
        area = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "agent-in.tar"), area)
        with open(os.path.join(area, "prompt.md")) as handle:
            prompt = handle.read()
        self.assertIn("BEGIN READ lore:LORE.md#Tone (from lore/LORE.md at main)", prompt, "the business's canon for a world's design")
        self.assertIn("Warm, never grim.", prompt)
        self.assertIn("BEGIN READ lore:LORE.md#Rime", prompt)
        self.assertIn("Ice and lamplight. The keeper is Sela.", prompt)
        self.assertIn("`held:x.md`: its repository is off limits to the ghosts", prompt)
        self.assertNotIn("Orrin", prompt)
        with open(os.path.join(area, "ticket.json")) as handle:
            self.assertEqual(json.load(handle)["title"], "Lore: design the Rime world")
        with open(os.path.join(self.tmp.name, "agent-in.tar"), "rb") as handle:
            self.assertNotIn(b"reads-token-value", handle.read())


class Filing(unittest.TestCase):
    """The Done-when's other half: a public repository's ticket that names a
    private repository's file is refused at filing."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("site", public=True)
        for name in ("app", "site"):
            self.gh.checks[(name, fx.TIP)] = [fx.check()]
            self.gh.commits[(name, "main")] = {"sha": fx.TIP}

    def filed(self):
        plan = planner.build_plan(guarded(), self.gh, NOW, 2, (), ghost_policy={"policy": policies.parse(PUBLIC), "autostart": True})
        return [a for a in plan["actions"] if a["type"] == "file_ghost_ticket"]

    def test_a_public_ticket_naming_a_private_file_to_read_is_refused(self):
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix(repo="site", why="The world page is out of date.\n\nagent-may-read: app:docs/LORE.md#Rime")])])
        (found,) = self.filed()
        self.assertEqual((found["outcome"], found["rule"]), ("never", "repo-public.public.private-term"))
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix(repo="site", why="The world page is out of date.\n\nagent-may-read: site:docs/worlds.md#Rime")])])
        self.assertEqual(self.filed()[0]["outcome"], "start", "a public repository's own file is fine")

    def test_the_guard_knows_a_file_reference_from_prose(self):
        cfg = guarded()
        self.assertIn("private repository", publicguard.find(cfg, "agent-may-read: app:docs/LORE.md#Rime", private_repos=("app",)))
        self.assertIn("private repository", publicguard.find(cfg, "see app:LORE.md", private_repos=("app",)))
        for text in ("the app: it crashed", "app:8080", "webapp:docs/x.md"):
            self.assertEqual(publicguard.find(cfg, text, private_repos=("app",)), "", text)


if __name__ == "__main__":
    unittest.main()
