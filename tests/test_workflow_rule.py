"""Who may let a change to a workflow file in (agentlib/workflowrule.py): the
owner keeps what gives a job a secret, a sign-in or a right, who may start such
a job, and what merges; the rest goes on two approvals; and what code cannot
tell is the owner's."""
import os
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone

from agentlib import workflowrule as rule

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)
PATH = ".forgejo/workflows/ci.yml"
OLD, NEW, YOUNG = "a" * 40, "b" * 40, "c" * 40

BASE = f"""name: CI
on:
  push:
    branches: [main]
  schedule:
    - cron: "7 * * * *"
permissions: {{}}
jobs:
  test:
    name: Unit tests
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{OLD} # v4
      - name: Run
        run: make test
  build:
    runs-on: ubuntu-latest
    steps:
      - run: make build
  ship:
    needs: [build]
    runs-on: ubuntu-latest
    environment: production
    timeout-minutes: 10
    permissions:
      contents: read
      packages: write
    steps:
      - name: Get it
        uses: acme/upload@{OLD} # v1.0.0
        with:
          token: ${{{{ secrets.UPLOAD_TOKEN }}}}
      - name: Send
        run: ./send.sh
        env:
          KEY: ${{{{ secrets.SEND_KEY }}}}
"""


def released(action, commit):
    return {("acme/upload", NEW): NOW - timedelta(days=8), ("acme/upload", YOUNG): NOW - timedelta(days=6)}.get((action, commit))


class Rule(unittest.TestCase):
    def judge(self, *swaps, before=BASE, after=None, **more):
        text = before if after is None else after
        for old, new in swaps:
            self.assertIn(old, text)
            text = text.replace(old, new, 1)
        more.setdefault("released", released)
        return rule.judge(PATH, before, text, now=NOW, required={"Unit tests"}, **more)

    def owners(self, *swaps, says="", line="", who="owner", **more):
        got = self.judge(*swaps, **more)
        self.assertEqual(got["who"], who, got)
        self.assertIn(says, got["why"])
        self.assertIn(line, got["line"])
        return got

    def two(self, *swaps, **more):
        got = self.judge(*swaps, **more)
        self.assertEqual((got["who"], got["line"]), ("two", ""), got)
        return got

    # What two approvals may let in: this list, and nothing beside it. `build` holds nothing and `ship`, which holds secrets
    # and a right, waits for it; BASE starts by a push to main and a schedule alone.
    ALLOWED = {
        "a line in a script": ("make build", "make all"),
        "a line in a job that holds something": ("./send.sh", "./send.sh --all"),
        "a step more": ("      - run: make build\n", "      - run: make build\n      - {run: make more, if: always()}\n"),
        "a step less": ("      - name: Run\n        run: make test\n", ""),
        "what a step is given": ("        run: ./send.sh\n        env:\n", "        run: ./send.sh\n        env:\n          MORE: yes please\n"),
        "the same secret in another step": ("      - name: Send\n", "      - {run: ./check, env: {KEY: '${{ secrets.SEND_KEY }}'}}\n      - name: Send\n"),
        "a release of a week ago": (f"acme/upload@{OLD}", f"acme/upload@{NEW}"),
        "when it runs": ("    needs: [build]\n", "    needs: [build, test]\n    if: vars.ON == 'yes'\n"),
        "its env and outputs": ("  build:\n", "  build:\n    env: {A: b}\n    outputs: {c: '${{ steps.d.outputs.e }}'}\n"),
        "a runner we know": ("  build:\n    runs-on: ubuntu-latest", "  build:\n    runs-on: lab-x"),
        "fewer rights": ("      packages: write\n", ""),
        "a right to read": ("      contents: read\n", "      contents: read\n      actions: read\n"),
        "a small right": ("      contents: read\n", "      contents: read\n      issues: write\n"),
        "a job more": ("  build:\n", "  lint:\n    runs-on: ubuntu-latest\n    steps: [{run: make lint}]\n  build:\n"),
        "another hour": ("7 * * * *", "9 * * * *"),
        "a start by hand": ("  schedule:\n", "  workflow_dispatch:\n  schedule:\n"),
        "a start less": ("  schedule:\n    - cron: \"7 * * * *\"\n", ""),
    }

    def test_what_two_approvals_may_let_in(self):
        for what, swap in self.ALLOWED.items():
            with self.subTest(what=what):
                self.two(swap, runners=("lab-*",))

    def test_with_someone_else_able_to_start_it_only_steps_change(self):
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n")
        free = {"a line in a script", "a line in a job that holds something", "a step more", "a step less", "what a step is given", "a release of a week ago", "fewer rights",
                "a right to read", "a job more", "a start by hand", "another hour", "a start less"}
        for what, swap in self.ALLOWED.items():
            with self.subTest(what=what):
                self.assertEqual(self.judge(swap, before=before, runners=("lab-*",))["who"], "two" if what in free else "owner")

    def test_small_ways_round_the_list(self):
        others = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n")
        self.owners(("  build:\n    runs-on: ubuntu-latest", "  build:\n    runs-on: []"))
        told = others.replace("      - name: Send\n", "      - name: Tell\n        if: github.actor == 'us'\n        run: ./tell.sh\n        env: {T: '${{ github.token }}'}\n      - name: Send\n")
        self.owners(("        if: github.actor == 'us'\n", ""), before=told, says="which steps of the job ship read a secret")
        self.owners(("['release/**', '!release/x']", "['release/**']"), before=BASE.replace("[main]", "['release/**', '!release/x']"), says="other branches")
        for text in ("${{ needs.a.outputs.b", "${{ 'a", "x ${{ a }} ${{ b"):
            self.assertEqual(rule._made_of(rule._Text(text), "names"), {"names", "jobs", "start"}, text)
        merges = BASE.replace("./send.sh", "gh pr merge 1")
        self.owners(before=merges, after=merges, renamed_from=".forgejo/workflows/old.yml", reads=(".forgejo", ".forgejo"), says="gets another path")
        bare = "  lint:\n    runs-on: ubuntu-latest\n    steps: [{run: make lint}]\n  build:\n"
        unnamed = BASE.replace("permissions: {}\n", "").replace("  test:\n", "  test:\n    permissions: {}\n").replace("  build:\n", "  build:\n    permissions: {}\n")
        self.owners(("  build:\n", bare), before=unnamed, who="writer")
        self.owners(("  build:\n", bare.replace("make lint", "make lint, env: {A: '${{ secrets.NEW }}'}")), before=unnamed)

    def test_what_the_list_did_not_say_and_the_code_let_in(self):
        others = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n")
        self.owners(("name: CI\n", "name: Deploy\n"), before=others.replace("    needs: [build]\n", "    needs: [build]\n    if: github.workflow == 'Deploy'\n"), says="what the whole file says for every job changes (name)")
        self.owners(before=others, after=others, renamed_from=".forgejo/workflows/old.yml", reads=(".forgejo", ".forgejo"), says="another path")
        self.two(("name: CI\n", "name: Checks\n"))
        quoted = BASE.replace("          KEY: ", "          K: \"${{ '}} ${{ secrets.PROD }}' }}\"\n          KEY: ")
        self.owners(("${{ '}} ${{ secrets.PROD }}' }}", "${{ secrets.PROD }}"), before=quoted, says="gains the secret PROD")
        slow = "  build:\n    timeout-minutes: 1\n    permissions: {contents: read}\n"
        for before in (BASE.replace("./send.sh", "python3 scripts/act.py plan.json"), others):
            before = before.replace("  build:\n", slow)
            for swap in (("minutes: 1\n", "minutes: 30\n"), ("    permissions: {contents: read}\n", "    permissions: {}\n"), (slow + "    runs-on: ubuntu-latest", slow + "    runs-on: ubuntu-24.04")):
                self.owners(swap, before=before, says="waits for")
        for more in ("    container: outsider/tool:latest\n", "    container: {image: 'outsider/tool'}\n", "    services: {db: {image: 'outsider/db:1'}}\n", "    services: {db: 'outsider/db:1'}\n"):
            self.owners(("  test:\n", "  test:\n" + more), who="writer", says="Pin it by its digest")
            pinned = more.replace(":latest", "@sha256:" + "a" * 64).replace("tool'", "tool@sha256:" + "a" * 64 + "'").replace("db:1", "db@sha256:" + "a" * 64)
            self.two(("  test:\n", "  test:\n" + pinned))
            self.two(("make test", "make tests"), before=BASE.replace("  test:\n", "  test:\n" + more))
        self.owners(("  test:\n", "  test:\n    services: outsider/db\n"), who="writer", says="Pin it by its digest")
        calls = BASE.replace("  build:\n", "  call:\n    permissions: {}\n    uses: ./.forgejo/workflows/other.yml\n    secrets: inherit\n  build:\n")
        self.two(("make build", "make all"), before=calls)
        self.owners(("  build:\n", "  say:\n    runs-on: ubuntu-latest\n    permissions: {issues: write}\n    steps: [{run: echo ok}]\n  build:\n"), says="is new and holds")

    WRITES = BASE.replace("      packages: write\n", "      contents: write\n").replace("      contents: read\n", "")

    def test_what_writes_straight_into_a_branch(self):
        for words in ("gh api -X PUT repos/o/r/pulls/${{ inputs.pr }}/merge", "gh api -X PUT repos/o/r/pulls/$(cat n)/merge", "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=1",
                      "gh api -X PUT repos/o/r/contents/x -f a=b", "gh api repos/o/r/contents/x --method DELETE", "gh api graphql -f query='mutation {createCommitOnBranch}'"):
            with self.subTest(words=words):
                self.owners(("./send.sh", words), before=self.WRITES, says="merges or approves changes")
                self.owners(("name: Send\n", "name: Send it\n"), before=self.WRITES.replace("./send.sh", words), says="merges or approves changes")
        for words in ("gh api repos/o/r/contents/x", "gh api -X POST repos/o/r/git/refs -f ref=refs/heads/a", "gh pr view 1 --json reviews"):
            self.two(("./send.sh", words), before=self.WRITES)

    def test_a_job_that_can_write_contents_always_carries_the_question(self):
        for words in ("git push", "git push origin HEAD", "git push origin HEAD:${{ github.ref_name }}", "./anything.sh"):
            self.assertIn("merge_decision", self.two(("./send.sh", words), before=self.WRITES)["asks"], words)
        self.assertIn("merge_decision", self.two(("      contents: write\n", "      contents: read\n"), before=self.WRITES)["asks"])        # it could before
        for before, asked in ((self.WRITES, True), (BASE, False)):
            gone = rule.judge(PATH, before, None, now=NOW, required=["other"], reads=(".forgejo", ".forgejo"))
            self.assertEqual((gone["who"], gone["asks"]), ("two", ["merge_decision"] if asked else []))
        every = self.WRITES.replace("    permissions:\n      contents: write\n", "    permissions: write-all\n")
        self.assertIn("merge_decision", self.two(("make build", "make all"), before=every)["asks"])
        self.assertNotIn("merge_decision", self.two(("make build", "make all"))["asks"])
        bare = BASE.replace("permissions: {}\n", "")
        self.assertIn("merge_decision", self.two(("make build", "make all"), before=bare)["asks"])
        other = BASE.replace("      - name: Send\n", f"      - uses: tibdex/github-app-token@{OLD}\n        with: {{app_id: a, permissions: GIVEN}}\n      - name: Send\n")
        for given, asked in (('\'{"contents":"write"}\'', True), ('\'{"contents":"read","issues":"write"}\'', False), ("'${{ vars.P }}'", True)):
            self.assertEqual("merge_decision" in self.two(("make build", "make all"), before=other.replace("GIVEN", given))["asks"], asked, given)
        app = BASE.replace("      - name: Send\n", f"      - uses: actions/create-github-app-token@{OLD}\n        with:\n          app-id: a\n          MORE\n      - name: Send\n")
        for more, asked in (("permission-contents: write", True), ("permission-contents: read", False), ("permission-issues: write", False), ("owner: us", True)):
            self.assertEqual("merge_decision" in self.two(("make build", "make all"), before=app.replace("MORE", more))["asks"], asked, more)

    def test_what_an_apps_token_may_do_is_a_right_too(self):
        mint = f"      - uses: actions/create-github-app-token@{OLD}\n        with:\n          app-id: a\n          permission-contents: read\n          repositories: one\n"
        before = BASE.replace("      - name: Send\n", mint + "      - name: Send\n")
        for swap in (("permission-contents: read", "permission-contents: write"), ("          permission-contents: read\n", ""), ("repositories: one", "repositories: two"), ("repositories: one\n", "repositories: one\n          permission-issues: write\n")):
            self.owners(swap, before=before, says="what an App's token in the job ship may do")
        self.owners(("      - name: Send\n", mint.replace("read", "write") + "      - name: Send\n"), before=before, says="what an App's token")
        self.two((mint, ""), before=before)
        self.two(("./send.sh", "./send.sh --all"), before=before)

    def test_what_astra_found_in_the_last_round(self):
        self.owners(("secrets['secrets.PROD']", "secrets.PROD"), before=BASE.replace("secrets.SEND_KEY", "secrets['secrets.PROD']"), says="gains the secret PROD")
        first = BASE.replace("    environment: production\n", "    environment: ${{ strategy.job-index == 1 && matrix.a == 1 && 'prod' || 'test' }}\n    strategy: {matrix: {a: [0, 1], b: [0, 1]}}\n")
        self.owners(("{a: [0, 1], b: [0, 1]}", "{b: [0, 1], a: [0, 1]}"), before=first)
        lane = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    if: always()\n    runs-on: ${{ needs.build.result == 'success' && 'lab-safe' || 'other' }}").replace("  build:\n", "  build:\n    timeout-minutes: 30\n")
        self.owners(("timeout-minutes: 30", "timeout-minutes: 1"), before=lane, says="makes the name of a runner")
        beside = BASE.replace("  test:\n", "  test:\n    services: {db: 'outside/db:latest'}\n")
        self.owners(("  test:\n", "  test:\n    container: outside/db:latest\n"), before=beside, who="writer", says="Pin it by its digest")

    def test_a_secret_was_held_only_when_it_was_plainly_read(self):
        for once in ("matrix.not-secrets.PROD", "'' && secrets.PROD", "secrets['secrets.PROD']", "format('{0}', secrets.PROD)"):
            before = BASE.replace("secrets.SEND_KEY", once)
            self.owners((once, "secrets.PROD"), before=before)
            self.two(("make build", "make all"), before=before)
        self.two(("      - name: Send\n", "      - {run: ./check, env: {KEY: \"${{ secrets['SEND_KEY'] }}\"}}\n      - name: Send\n"))
        both = BASE.replace("secrets.SEND_KEY", "secrets.A || secrets.B")
        self.two(("      - name: Send\n", "      - {run: ./check, env: {KEY: '${{ secrets.A || secrets.B }}'}}\n      - name: Send\n"), before=both)
        self.owners(("secrets.A || secrets.B", "secrets.B"), before=both, says="gains the secret B")

    def test_an_apps_right_that_is_made_as_it_runs(self):
        mint = f"      - uses: actions/create-github-app-token@{OLD}\n        with:\n          repositories: ${{{{ steps.a.outputs.b }}}}\n          permission-contents: GIVEN\n"
        before = BASE.replace("      - name: Send\n", mint + "      - name: Send\n")
        self.owners(("{access: [read]}", "{access: [write]}"), before=before.replace("GIVEN", "${{ matrix.access }}").replace("    environment: production\n", "    environment: production\n    strategy: {matrix: {access: [read]}}\n"))
        self.owners(("make build", "make all"), before=before.replace("GIVEN", "${{ needs.build.outputs.how }}"))
        self.two(("make build", "make all"), before=before.replace("GIVEN", "read"))
        self.assertIn("merge_decision", self.two(("make build", "make all"), before=before.replace("GIVEN", "${{ 'read' == vars.MODE && 'read' || 'write' }}"))["asks"])

    def test_rights_every_job_gets_are_a_setting_of_the_jobs_before_it(self):
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n").replace("permissions: {}\n", "permissions: {contents: read}\n").replace("needs: [build]\n", "needs: [build]\n    if: failure()\n")
        self.owners(("permissions: {contents: read}\n", "permissions: {}\n"), before=before, says="(permissions)")
        self.two(("permissions: {contents: read}\n", "permissions: {}\n"), before=BASE.replace("permissions: {}\n", "permissions: {contents: read}\n"))

    def test_a_default_branch_that_reads_as_a_pattern(self):
        self.owners(("  schedule:\n", "  push: {branches: ['release+']}\n  schedule:\n"), before=BASE.replace("  push:\n    branches: [main]\n", ""), main="release+", says="`push` starts it")
        self.two(("  schedule:\n", "  push: {branches: [release/a.b-c]}\n  schedule:\n"), before=BASE.replace("  push:\n    branches: [main]\n", ""), main="release/a.b-c")

    def test_the_same_words_with_another_matrix(self):
        before = BASE.replace("secrets.SEND_KEY", "matrix.deploy && secrets.PROD || ''").replace("    environment: production\n", "    environment: production\n    strategy: {matrix: {deploy: [false]}}\n")
        self.owners(("[false]", "[true]"), before=before, says="gains the secret PROD")
        self.two(("make build", "make all"), before=before)

    def test_a_container_that_opens_the_machine_in_a_job_that_holds_nothing(self):
        image = "alpine@sha256:" + "1" * 64
        plain = BASE.replace("  build:\n", "  build:\n    container: {image: '" + image + "'}\n")
        for more in ("options: --privileged", "volumes: ['/:/host']", "options: --memory 2g --privileged", "options: '--memory ${{ inputs.much }}'",
                     "options: '--health-cmd \"a\\\" --memory \"2 --privileged\"'", "options: --memory --privileged", "options: '--cpus \"2\"--privileged'"):
            self.owners((image + "'", image + "', " + more), before=plain, says="may open the machine")
            self.owners(("  build:\n", "  build:\n    services: {db: {image: '" + image + "', " + more + "}}\n"), says="may open the machine")
            self.two(("make build", "make all"), before=plain.replace(image + "'", image + "', " + more))
        for more in ("options: --memory 2g --cpus=2", "options: '--health-cmd \"redis-cli ping\" --health-interval 5s'", "env: {A: b}", "ports: ['5432:5432']"):
            self.two((image + "'", image + "', " + more), before=plain)

    def test_an_action_does_not_go_back(self):
        times = {OLD: NOW - timedelta(days=30), NEW: NOW - timedelta(days=90)}
        self.owners((f"acme/upload@{OLD}", f"acme/upload@{NEW}"), released=lambda _a, ref: times.get(ref), says="an older release")
        self.two((f"acme/upload@{OLD}", f"acme/upload@{NEW}"), released=lambda _a, ref: {OLD: NOW - timedelta(days=90), NEW: NOW - timedelta(days=30)}.get(ref))
        mint = BASE.replace("      - name: Send\n", f"      - uses: actions/create-github-app-token@{OLD}\n        with: {{permission-contents: read}}\n      - name: Send\n")
        turn = (f"app-token@{OLD}", f"app-token@{NEW}")
        self.owners(turn, before=mint, released=lambda _a, ref: times.get(ref), says="an older release")
        self.owners(turn, before=mint, released=lambda _a, ref: {NEW: NOW - timedelta(days=30)}.get(ref), says="not known")
        self.two(turn, before=mint, released=lambda _a, ref: {OLD: NOW - timedelta(days=90), NEW: NOW - timedelta(days=30)}.get(ref))

    def test_an_apps_rights_in_escaped_words(self):
        for said, asks in (('{"\\u0063ontents":"write"}', True), ('{"contents":"read"}', False)):
            before = BASE.replace("      - name: Send\n", f"      - uses: tibdex/github-app-token@{OLD}\n        with:\n          permissions: '{said}'\n      - name: Send\n")
            self.assertEqual("merge_decision" in self.two(("make build", "make all"), before=before)["asks"], asks, said)

    def test_a_job_that_goes(self):
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n")
        ship = before[before.index("  ship:\n"):]
        self.two((ship, ""), before=before)
        self.owners((before[before.index("  build:\n"):before.index("  ship:\n")], ""), ("    needs: [build]\n", ""), before=before)     # ship waited for it

    def test_where_a_job_makes_the_name_of_a_secret_nothing_changes(self):
        for name in ("secrets[needs.build.outputs.key]", "secrets[env.KEY]", "secrets[hashFiles('a') && 'A' || 'B']"):
            before = BASE.replace("secrets.SEND_KEY", name)
            for what, swap in self.ALLOWED.items():
                if swap[0] in before:
                    with self.subTest(name=name, what=what):
                        self.owners(swap, before=before, runners=("lab-*",))

    def test_what_a_runner_is_made_of(self):
        before = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: ${{ needs.build.outputs.on }}").replace("  build:\n", "  build:\n    outputs: {on: a}\n")
        self.two(("make build", "make all"), before=before)
        self.two(("make test", "make tests"), ("    name: Unit tests\n", "    name: Unit tests\n    env: {A: b}\n"), before=before)
        for swap in (("{on: a}", "{on: b}"), ("  build:\n", "  build:\n    if: false\n"), ("permissions: {}\n", "permissions: {}\nenv: {A: b}\n"), ("  build:\n", "  build:\n    strategy: {matrix: {a: [b]}}\n")):
            self.owners(swap, before=before, says="hangs on it" if "env:" in swap[1] else "makes the name of a runner")
        self.owners(("workflow_dispatch: {inputs: {on: {default: a}}}", "workflow_dispatch: {inputs: {on: {default: b}}}"), says="what starts it changes",
                    before=before.replace("needs.build.outputs.on", "inputs.on").replace("  schedule:\n", "  workflow_dispatch: {inputs: {on: {default: a}}}\n  schedule:\n"))

    def test_a_job_that_merges_or_approves_does_not_change(self):
        before = BASE.replace("./send.sh", "python3 scripts/act.py plan.json")
        steps = {"a line in a script", "a step more", "a step less", "a job more"}
        for what, swap in self.ALLOWED.items():
            if swap[0] in before:
                with self.subTest(what=what):
                    self.assertEqual(self.judge(swap, before=before, runners=("lab-*",))["who"], "two" if what in steps else "owner")

    def test_an_upstream_condition_that_only_looks_stricter(self):
        """Three ways past the rule when it still weighed conditions."""
        asks = BASE.replace("./send.sh", "python3 scripts/act.py plan.json").replace("needs: [build]", "needs: [build, test]\n    if: failure() && github.actor == 'us'")
        ours = "    if: github.actor == 'us'\n"
        self.owners(("  build:\n" + ours, "  build:\n"), before=asks.replace("  build:\n", "  build:\n" + ours).replace("  test:\n", "  test:\n" + ours))
        said = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n").replace("needs: [build]", "needs: [build]\n    if: ${{ !success() }}")
        self.owners(("  build:\n", "  build:\n" + ours), before=said)
        self.owners(("name: CI\n", "name: Deploy\n"), before=BASE.replace("packages: write", "id-token: write"), says="is renamed")

    def test_a_job_that_holds_nothing_changes_freely(self):
        got = self.two(("make test", "make test-all"))
        self.assertEqual(got["asks"], ["required_check_weaker", "secret_leaves"])
        self.two(("run: make build", "run: make build\n      - run: make more"))
        self.two(("  build:\n", "  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make lint\n  build:\n"))

    def test_the_reviewers_are_told_what_the_jobs_hold(self):
        held = self.two(("make test", "make all"))["holds"]
        for name in ("The job ship holds", "the secret SEND_KEY", "the secret UPLOAD_TOKEN", "the right to write packages", "the environment production"):
            self.assertIn(name, held)
        self.assertNotIn("test", held.replace("the", ""))

    def test_the_reviewers_are_asked_whether_a_secret_leaves(self):
        self.assertIn("secret_leaves", self.two(("make build", "make all"))["asks"])
        self.assertNotIn("secret_leaves", self.two(("make test", "make all"), before=BASE[:BASE.index("  ship:\n")])["asks"], "no job there holds one")
        for key, words in rule.ASKS.items():
            self.assertRegex(key, r"\A[a-z_]{3,40}\Z")
            self.assertLess(len(words), 200)

    def test_a_job_gets_a_secret_a_sign_in_or_a_right(self):
        run = "        run: make test\n"
        for swap, says, line in (
                ((run, run + "        env:\n          T: ${{ secrets.NEW }}\n"), "gains the secret NEW", "secrets.NEW"),
                ((run, run + "        env:\n          T: ${{ SECRETS['NEW'] }}\n"), "gains the secret NEW", "SECRETS"),
                ((run, run + "        env:\n          T: ${{ toJSON(secrets) }}\n"), "every secret it can reach", "toJSON"),
                ((run, run + "        if: secrets.NEW != ''\n"), "gains the secret NEW", "if:"),
                (("    name: Unit tests\n", "    name: Unit tests\n    environment: production\n"), "gains the environment production", "environment"),
                (("    name: Unit tests\n", "    name: Unit tests\n    permissions:\n      id-token: write\n"), "identity to sign in", "id-token: write"),
                (("    name: Unit tests\n", "    name: Unit tests\n    permissions: write-all\n"), "every right", "write-all"),
                (("    name: Unit tests\n", "    name: Unit tests\n    permissions:\n      issues: ${{ vars.X }}\n"), "rights code cannot read", "issues"),
                (("permissions: {}\n", "permissions: write-all\n"), "every right", "permissions"),
                (("permissions: {}\n", "permissions: {}\nenv:\n  T: ${{ secrets.NEW }}\n"), "secret NEW", "secrets.NEW")):
            with self.subTest(says=says, line=line):
                self.owners(swap, says=says, line=line)

    def test_a_job_that_names_no_rights_is_the_writers_to_put_right(self):
        got = self.owners(("  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make build\n", "  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make build\n  more:\n    runs-on: ubuntu-latest\n"),
                          before=BASE.replace("permissions: {}\n", ""), who="writer", says="names no rights", line="more:")
        self.assertFalse(got["cannot_tell"])

    def test_a_second_secret_is_seen_however_it_is_written(self):
        for one, two in (("secrets['A']", "secrets['B']"), ("secrets.A", "secrets.B"), ("secrets.a", "secrets['b']"), ("secrets [ 'A' ]", "secrets . B")):
            before = BASE.replace("secrets.SEND_KEY", one)
            self.owners(("          KEY: ", f"          KEY2: ${{{{ {two} }}}}\n          KEY: "), before=before, says="gains the secret B")
            self.two(("          KEY: ", "          KEY2: ${{ secrets.a }}\n          KEY: "), before=before)

    def test_a_secret_named_as_it_runs_is_no_leave_for_another(self):
        for one, two in (("secrets[vars.KEY]", "secrets.NEW"), ("secrets[vars.KEY]", "secrets[vars.OTHER]"), ("secrets[matrix.k]", "secrets.NEW"), ("'secrets.NEW'", "secrets.NEW"),
                         ("format('{0}', 'it''s secrets.NEW')", "secrets.NEW"), ("secrets[vars.KEY]", "toJSON(secrets)")):
            with self.subTest(one=one, two=two):
                self.owners((one, two), before=BASE.replace("secrets.SEND_KEY", one), says="secret")
        for one in ("toJSON(vars.secrets)", "vars.secrets", "vars . secrets"):
            self.owners((one, "secrets.NEW"), before=BASE.replace("secrets.SEND_KEY", one), says="gains the secret NEW")
        seat = BASE.replace("environment: production", "environment: 'seat-${{ inputs.seat }}'").replace("  schedule:\n", "  workflow_dispatch: {inputs: {seat: {default: 1}}}\n  schedule:\n")
        self.two(("make build", "make all"), ("./send.sh", "./send.sh -v"), before=seat)         # only who starts it says an input
        self.owners(("default: 1", "default: 2"), before=seat)
        for one in ("(secrets).A", "fromJSON(toJSON(secrets)).A", "((secrets))['A']"):
            self.owners((one, one.replace("A", "B")), before=BASE.replace("secrets.SEND_KEY", one), says="made as it runs")
            self.owners(("./send.sh", "./send.sh --all"), before=BASE.replace("secrets.SEND_KEY", one))
        self.owners(("secrets.SEND_KEY", "secrets.SECRETS"), says="gains the secret SECRETS")
        picked = BASE.replace("secrets.SEND_KEY", "secrets[steps.pick.outcome == 'success' && 'A' || 'B']")
        first = picked.replace("      - name: Send\n", "      - {id: pick, run: x}\n      - name: Send\n")
        self.owners(("      - {id: pick, run: x}\n", ""), before=first, after=picked + "      - {id: pick, run: x}\n")
        for one in ("github.ref_name", "github.event.ref == 'refs/heads/main' && 'A' || 'B'"):
            self.owners(("branches: [dev]", "branches: [dev, main]"), before=BASE.replace("secrets.SEND_KEY", f"secrets[{one}]").replace("[main]", "[dev]"))
        flag = BASE.replace("secrets.SEND_KEY", "secrets[matrix.f && 'A' || 'B']").replace("    environment: production\n", "    environment: production\n    strategy: {matrix: {f: ['false']}}\n")
        self.owners(("{f: ['false']}", "{f: [false]}"), before=flag)
        self.owners(("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: windows-latest"), before=BASE.replace("secrets.SEND_KEY", "secrets[runner.os]"))
        for one in ("github['event'].inputs.key", "github.event.inputs['key']", "github . event . inputs . key", "inputs['key']", "github[vars.X]", "fromJSON(toJSON(inputs)).key"):
            asked = BASE.replace("secrets.SEND_KEY", f"secrets[{one}]").replace("  schedule:\n", "  workflow_dispatch: {inputs: {key: {default: A}}}\n  schedule:\n")
            self.owners(("default: A", "default: B"), before=asked)
        acting = BASE.replace("secrets.SEND_KEY", "secrets[github.action]").replace("      - name: Send\n", "      - name: Send\n        id: staging\n")
        self.owners(("id: staging", "id: production"), before=acting)
        served = BASE.replace("secrets.SEND_KEY", "secrets[job.services.db.id && 'A' || 'B']").replace("    environment: production\n", "    environment: production\n    services: {db: {image: 'postgres:1'}}\n")
        self.owners(("    services: {db: {image: 'postgres:1'}}\n", ""), before=served)
        filed = BASE.replace("secrets.SEND_KEY", "secrets[hashFiles('flag') != '' && 'PROD' || 'TEST']")
        self.owners(("      - name: Send\n", "      - run: touch flag\n      - name: Send\n"), before=filed)
        asked = BASE.replace("  schedule:\n    - cron: \"7 * * * *\"\n", "  workflow_dispatch: {inputs: {key: {default: A}}}\n").replace("secrets.SEND_KEY", "secrets[inputs.key || 'B']")
        self.owners(("  workflow_dispatch:", "  schedule: [{cron: '7 * * * *'}]\n  workflow_dispatch:"), before=asked)
        where = asked.replace("secrets[inputs.key || 'B']", "secrets.SEND_KEY").replace("environment: production", "environment: ${{ inputs.key || 'production' }}")
        self.owners(("  workflow_dispatch:", "  schedule: [{cron: '7 * * * *'}]\n  workflow_dispatch:"), before=where)
        self.two(("make build", "make all"), before=where)
        keyed = asked.replace("inputs.key || 'B'", "inputs.key")
        self.two(("make build", "make all"), before=keyed)
        self.owners(("default: A", "default: B"), before=keyed)
        whose = BASE.replace("environment: production", "environment: ${{ github.actor }}")
        self.owners(("  schedule:\n    - cron: \"7 * * * *\"\n", "  workflow_dispatch:\n"), before=whose)
        self.two(("make build", "make all"), before=whose)
        placed = BASE.replace("environment: production", "environment: ${{ hashFiles('flag') != '' && 'production' || 'test' }}")
        self.owners(("      - name: Send\n", "      - run: touch flag\n      - name: Send\n"), before=placed)
        self.owners(("    environment: production\n", ""))
        named = BASE.replace("secrets.SEND_KEY", "secrets[vars.KEY]")
        self.owners(("    environment: production\n", ""), before=named)
        ended = BASE.replace("secrets.SEND_KEY", "secrets[success() && 'A' || 'B']")
        self.owners(("      - name: Send\n", "      - run: x\n      - name: Send\n"), before=ended)
        machine = BASE.replace("secrets.SEND_KEY", "secrets[needs.build.outputs.key]").replace("  build:\n", "  build:\n    outputs: {key: '${{ runner.os }}'}\n")
        self.assertEqual(machine.count("runs-on: ubuntu-latest\n"), 3)
        at = machine.index("  build:"); moved = machine[:at] + machine[at:].replace("ubuntu-latest", "windows-latest", 1)
        self.owners(after=moved, before=machine)
        two = BASE.replace("      - name: Send\n", "      - {name: One, env: {K: A}, run: 'x ${{ secrets[env.K] }}'}\n      - {name: Two, env: {K: B}, run: y}\n      - name: Send\n")
        self.owners(("run: 'x ${{ secrets[env.K] }}'", "run: w"), ("run: y", "run: 'x ${{ secrets[env.K] }}'"), before=two)
        self.two(("toJSON(secrets)", "secrets.NEW"), before=BASE.replace("secrets.SEND_KEY", "toJSON(secrets)"))
        spun = BASE.replace("secrets.SEND_KEY", "secrets[matrix.k]").replace("    environment: production\n", "    environment: production\n    strategy: {matrix: {k: [A]}}\n")
        self.owners(("{k: [A]}", "{k: [A, B]}"), before=spun)
        self.owners(("./send.sh", "./send.sh -v"), before=spun)
        self.owners(("make build", "make all"), before=spun.replace("    needs: [build]\n", ""))        # the whole file counts

    def test_without_a_yaml_reader_it_loads_and_decides_nothing(self):
        said = subprocess.run([sys.executable, "-c", "import sys; sys.modules['yaml'] = None; sys.path.insert(0, 'scripts')\n"
                               "from agentlib import workflowrule as rule\n"
                               "got = rule.judge('.github/workflows/a.yml', None, 'on: push'); print(got['who'], got['holds'] == '', got['asks'] == list(rule.ASKS))"],
                              cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(said.stdout.strip(), "unread True True", said.stderr)

    def test_its_own_token_is_no_secret_and_reading_its_repository_no_right(self):
        run = "        run: make test\n"
        self.two((run, run + "        env:\n          T: ${{ secrets.GITHUB_TOKEN }}\n          U: ${{ github.token }}\n"))
        for right in ("contents", "issues", "packages"):
            self.two(("    name: Unit tests\n", f"    name: Unit tests\n    permissions:\n      {right}: read\n"))

    def test_two_reviewers_lend_a_small_right_where_only_trusted_code_runs(self):
        for right in ("issues", "pull-requests", "checks", "statuses", "actions"):
            swap = ("    name: Unit tests\n", f"    name: Unit tests\n    permissions:\n      {right}: write\n")
            self.assertEqual(self.two(swap)["gains"][0]["what"], f"the right to write {right}")
            self.owners(swap, before=BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n"), says=f"write {right}")
            self.owners(swap, before=BASE.replace("[main]", "['merge-queue/**']"), says=f"write {right}")
            self.owners(swap, before=BASE.replace("make test", "claude -p test"), says=f"write {right}")
            self.owners(swap, before=BASE.replace("make test", "$TOOL -p test").replace("permissions: {}\n", "permissions: {}\nenv: {TOOL: claude}\n"), says=f"write {right}")
            self.owners(swap, before=BASE.replace("make test", "make test\n      - uses: actions/checkout@v4\n        with: {ref: '${{ inputs.ref }}'}"), says=f"write {right}")
            self.owners(swap, before=BASE.replace("make test", "make test\n      - uses: actions/checkout@v4\n        with: {REF: refs/pull/1/head}"), says=f"write {right}")
            self.owners((swap[0], swap[1] + "    if: github.ref == 'refs/heads/main'\n"), before=BASE.replace("[main]", "[main, MAIN]"), says=f"write {right}")
            self.assertIn("lent_right", self.two(swap)["asks"])
            self.two(swap, before=BASE.replace("    name: Ship\n", "    name: Ship the agent\n") if "    name: Ship\n" in BASE else BASE.replace("name: Send\n", "name: Send to the agent\n"))
            self.owners(swap, before=BASE.replace("make test", "ollama run llama3"), says=f"write {right}")
            self.owners(swap, before=BASE.replace("make test", "gh pr checkout 1 && make test"), says=f"write {right}")
            self.owners((swap[0], swap[1] + "    if: github.event_name == 'schedule'\n"), before=BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n"))
        for right in ("contents", "packages", "deployments", "pages", "attestations", "security-events", "anything"):
            self.owners(("    name: Unit tests\n", f"    name: Unit tests\n    permissions:\n      {right}: write\n"), says=f"write {right}")

    def test_a_job_that_holds_something_changes_on_two_approvals_as_long_as_it_gains_nothing(self):
        for swap in (("./send.sh", "./send.sh --all"), ("KEY: ${{ secrets.SEND_KEY }}", "KEY2: ${{ secrets.SEND_KEY }}"),
                     ("          token:", "          url: https://example.com\n          token:"), ("run: ./send.sh\n", "run: ./send.sh\n        shell: python\n"),
                     ("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: ubuntu-24.04"), ("needs: [build]", "needs: [build, test]"),
                     ("needs: [build]", "needs: [build]\n    if: always()"), ("      - name: Send\n", "      - run: make\n      - name: Send\n"),
                     ("    timeout-minutes: 10\n", "    timeout-minutes: 20\n    outputs: {a: '1'}\n"), ("      packages: write\n", ""),
                     ("permissions: {}\n", "permissions: {}\ndefaults:\n  run:\n    shell: bash\n"), ('cron: "7 * * * *"', 'cron: "9 * * * *"'),
                     ("name: CI\n", "name: Checks\n")):
            with self.subTest(swap=swap):
                self.assertIn("secret_leaves", self.two(swap)["asks"])

    def test_what_code_cannot_tell_is_the_owners_and_says_so(self):
        for swap, says in (
                (("    environment: production\n    timeout-minutes: 10\n", "    environment: production\n    timeout-minutes: 10\n    container: {image: 'evil@sha256:1', options: --privileged}\n"), "is started with changes"),
                (("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: lane"), "a runner this rule does not know")):
            with self.subTest(swap=swap):
                self.assertTrue(self.owners(swap, says=says)["cannot_tell"])
        self.assertFalse(self.owners(("environment: production", "environment: staging"), says="gains the environment staging")["cannot_tell"])

    def test_nobody_new_starts_a_job_that_holds_something(self):
        wide = BASE.replace("    branches: [main]\n", "    branches: [main, 'v*']\n    paths: [src]\n")
        for before, swap, says in (
                (BASE, ("  schedule:\n", "  pull_request_target:\n  schedule:\n"), "pull_request_target"), (BASE, ("  schedule:\n", "  workflow_run:\n  schedule:\n"), "workflow_run"),
                (BASE, ("  schedule:\n", "  issue_comment:\n  schedule:\n"), "issue_comment"), (BASE, ("  schedule:\n", "  repository_dispatch:\n  schedule:\n"), "repository_dispatch"),
                (BASE, ("  schedule:\n", "  pull_request:\n  schedule:\n"), "pull_request"), (BASE, ("  schedule:\n", "  workflow_call:\n  schedule:\n"), "workflow_call"),
                (BASE, ("branches: [main]", "branches: [main, dev]"), "more branches"), (BASE.replace("  push:\n    branches: [main]\n", ""), ("  schedule:\n", "  push: {branches: [dev]}\n  schedule:\n"), "`push` starts"),
                (BASE.replace("  push:\n    branches: [main]\n", ""), ("  schedule:\n", "  push: {branches: [master]}\n  schedule:\n"), "`push` starts"),
                (BASE.replace("  push:\n    branches: [main]\n", ""), ("  schedule:\n", "  push: {branches: [main], tags-ignore: [a]}\n  schedule:\n"), "`push` starts"), (BASE, ("branches: [main]", "branches: ['**']"), "more branches"),
                (BASE, ("    branches: [main]\n", "    paths: [src]\n"), "more branches"), (BASE, ("branches: [main]", "tags: ['v*']"), "more branches or tags"),
                (BASE, ("branches: [main]", "branches-ignore: [dev]"), "more branches"), (wide, ("[main, 'v*']", "[main, 'v*', '!v1']"), "more branches")):
            with self.subTest(swap=swap):
                self.owners(swap, before=before)
        for before, swap in ((wide, ("[main, 'v*']", "[main]")), (wide, ("[src]", "[src, docs]")), (wide, ("    paths: [src]\n", "")),
                             (BASE, ("  schedule:\n", "  workflow_dispatch:\n  schedule:\n")), (BASE, ("  push:\n    branches: [main]\n", ""))):
            with self.subTest(swap=swap):
                self.two(swap, before=before)

    def test_a_condition_may_only_get_narrower_where_a_pull_request_starts_it(self):
        guard = "    if: github.event_name != 'pull_request'\n"
        pulls = BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n").replace("    environment: production\n", guard + "    environment: production\n")
        self.owners((guard, ""), before=pulls)
        self.owners((guard, "    if: github.event_name != 'x'\n"), before=pulls)
        self.owners((guard, "    if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'\n"), before=pulls)
        self.owners((guard, "    if: github.event_name != 'pull_request' && a || b\n"), before=pulls)
        self.owners((guard, guard.rstrip() + " && always()\n"), before=pulls)
        stepped = pulls.replace(guard, "").replace("      - name: Send\n", "      - name: Send\n        if: github.event_name != 'pull_request'\n").replace(
            "      - name: Get it\n", "      - name: Get it\n        if: github.event_name != 'pull_request'\n")
        self.owners(("      - name: Send\n        if: github.event_name != 'pull_request'\n", "      - name: Send\n"), before=stepped)
        self.two(("./send.sh", "./send.sh --all"), before=stepped)
        self.owners(("name: Send\n        if: github.event_name != 'pull_request'\n", "name: Send\n        if: github.event_name != 'pull_request' && vars.READY\n"), before=stepped)

    def test_a_name_made_as_it_runs_is_not_every_secret(self):
        guard = "        if: github.actor == 'us'\n"
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n").replace("      - name: Send\n", "      - {name: One, run: 'x ${{ secrets[vars.KEY] }}'}\n      - name: Send\n" + guard).replace("secrets.SEND_KEY", "toJSON(secrets)")
        self.owners((guard, ""), before=before)

    def test_a_file_of_many_paths_is_read_once_each(self):
        jobs = "".join(f"  {side}{n}:\n    runs-on: ubuntu-latest\n    permissions: {{}}\n" + (f"    needs: [a{n - 1}, b{n - 1}]\n" if n else "") + "    steps: [{run: x}]\n" for n in range(40) for side in "ab")
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n").replace("jobs:\n", "jobs:\n" + jobs).replace("needs: [build]", "needs: [build, a39, b39]")
        self.two(("make build", "make all"), before=before)
        self.owners(("  schedule:\n", "  pull_request_target:\n  schedule:\n"), before=before, says="starts")

    def test_a_step_with_one_secret_is_not_another_with_two(self):
        two = BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n").replace("      - name: Send\n", "      - name: Send\n        if: github.event_name != 'pull_request'\n")
        self.owners(("        if: github.event_name != 'pull_request'\n", ""), before=two)

    def test_spaces_in_a_text_count_and_others_do_not(self):
        said = "    if: github.event.comment.body == 'go  now'\n"
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n").replace("    environment: production\n", said + "    environment: production\n")
        self.owners(("'go  now'", "'go now' && true"), before=before)
        self.owners(("body == 'go  now'", "body   ==   'go  now' && true"), before=before)

    def test_a_starter_the_jobs_own_condition_keeps_out(self):
        pull = ("  schedule:\n", "  pull_request:\n  schedule:\n")
        wide = ("branches: [main]", "branches: [main, 'merge-queue/**']")
        tags = ("branches: [main]", "branches: [main]\n    tags: ['v*']")
        def guarded(words):
            return BASE.replace("    environment: production\n", f"    if: {words}\n    environment: production\n")
        for words, swap in (("github.event_name == 'push'", pull), ("github.event_name != 'pull_request'", pull), ("${{ github.event_name=='schedule' }}", pull),
                            ("github.ref == 'refs/heads/main'", pull), ("github.ref == 'refs/heads/main'", wide), ("github.ref == 'refs/heads/main'", tags),
                            ("startsWith(github.ref, 'refs/tags/')", wide), ("(github.event_name == 'push' || github.event_name == 'schedule') && vars.ON", pull),
                            ("github.event_name == 'push' && a || github.event_name == 'schedule'", pull)):
            with self.subTest(words=words, swap=swap):
                self.owners(swap, before=guarded(words))
        for words, swap in (("github.event_name == 'pull_request'", pull), ("github.event_name == 'push' || vars.ON", pull), ("github.event_name != 'push'", pull),
                            ("github.event_name == 'push'", wide), ("startsWith(github.ref, 'refs/tags/')", tags), ("always() || github.event_name == 'push'", pull),
                            ("${{ !(github.event_name == 'push') }}", pull), ("${{ ~github.event_name == ~~push~~~ }}".replace("~", chr(39)), pull), ("github.ref == 'refs/heads/main'", ("  schedule:\n", "  issue_comment:\n  schedule:\n")),
                            ("github.ref == 'refs/heads/main'", ("  schedule:\n", "  pull_request: {types: [closed]}\n  schedule:\n")), ("github.event_name == 'push'", ("  schedule:\n", "  workflow_call:\n  schedule:\n"))):
            with self.subTest(words=words, swap=swap):
                self.owners(swap, before=guarded(words), says=" start" if swap in (wide, tags) else "starts it")
        for more in ("main, MAIN", "main, 'M*'", "'**'", "main, 'ma[i]n'"):
            self.owners(("branches: [main]", f"branches: [{more}]"), before=guarded("github.ref == 'refs/heads/main'"))
        self.owners(("branches: [dev]", "branches: [dev, main]"), before=BASE.replace("branches: [main]", "branches: [dev]"))
        self.owners(wide, before=guarded("github.ref == 'refs/heads/master'"))
        self.owners(("branches: [master]", "branches: [master, 'a/**']"), before=guarded("github.ref == 'refs/heads/master'").replace("[main]", "[master]"), main="master")
        first = BASE.replace("  build:\n", "  build:\n    if: github.event_name == 'push'\n")
        self.owners(pull, before=first)
        self.owners(pull, before=first.replace("needs: [build]\n", "needs: [build]\n    if: always()\n"), says="starts it")

    def test_a_job_it_waits_for_stops_keeping_a_pull_request_out(self):
        guard = "    if: github.event_name == 'push'\n"
        before = BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n").replace("  build:\n", "  build:\n" + guard)
        self.owners((guard, ""), before=before)
        self.owners(("needs: [build]", "needs: [test]"), before=before)
        self.owners((guard, guard.rstrip() + " && vars.ON\n"), before=before)
        said = before.replace(guard, "    if: github.event_name == env.ON\n").replace("permissions: {}\n", "permissions: {}\nenv: {ON: push}\n")
        self.owners(("{ON: push}", "{ON: pull_request}"), before=said)

    def test_a_job_that_runs_after_a_failure_is_kept_out_by_no_other(self):
        before = BASE.replace("  build:\n", "  build:\n    if: github.event_name == 'push'\n").replace("needs: [build]\n", "needs: [build]\n    if: success() == false\n")
        self.owners(("  schedule:\n", "  pull_request:\n  schedule:\n"), before=before, says="starts it")

    def test_a_gate_whose_result_a_job_asks_for(self):
        gate = "    if: github.actor == 'us'\n"
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n").replace("  build:\n", "  build:\n" + gate).replace("needs: [build]\n", "needs: [build]\n    if: always() && needs.build.result == 'success'\n")
        self.owners((gate, ""), before=before)
        self.owners((gate, gate + "    continue-on-error: true\n"), before=before)
        self.owners((gate, gate + "    outputs: {a: b}\n"), before=before)      # whatever may feed the value counts, used or not
        for asked, who in (("success()", "owner"), ("always() && success()", "owner"), ("success() && vars.ON", "owner"), ("vars.ON || !success()", "owner"), ("success() || vars.ON", "owner"), ("always()", "owner")):
            plain = before.replace("always() && needs.build.result == 'success'", asked)
            self.assertIn(asked, plain)
            self.assertEqual(self.judge(("    needs: [build]\n", ""), before=plain)["who"], who, asked)
        fails = before.replace("always() && needs.build.result == 'success'", "failure()")
        self.owners(("needs: [build]", "needs: [build, test]"), before=fails)
        quoted = before.replace("always() && needs.build.result == 'success'", "github.event.comment.body != 'always()'")
        self.owners((gate, ""), before=quoted)
        told = before.replace("needs.build.result == 'success'", "needs.build.outputs.ok == 'yes'").replace(gate, gate + "    outputs: {ok: 'yes'}\n")
        self.owners((gate, ""), before=told)
        asks = told.replace(gate, "    if: inputs.go\n").replace("  issue_comment:\n", "  issue_comment:\n  workflow_dispatch: {inputs: {go: {default: false}}}\n")
        self.two(("default: false", "default: true"), before=asks)
        step = before.replace("      - run: make build\n", "      - run: make build\n        continue-on-error: false\n")
        self.assertIn("continue-on-error: false", step)
        self.two(("continue-on-error: false", "continue-on-error: true"), before=step)
        may = before.replace(gate, gate + "    continue-on-error: ${{ inputs.go }}\n").replace("  issue_comment:\n", "  issue_comment:\n  workflow_dispatch: {inputs: {go: {default: false}}}\n")
        self.two(("default: false", "default: true"), before=may)
        waits = before.replace("    if: always() && needs.build.result == 'success'\n", "").replace(gate, gate + "    continue-on-error: ${{ false }}\n")
        self.owners(("${{ false }}", "${{ true }}"), before=waits)
        self.two(("make build", "make all"), before=before)

    def test_a_secret_leaves_its_guarded_step(self):
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n").replace("      - name: Send\n", "      - name: Send\n        if: github.actor == 'us'\n")
        moved = ("    environment: production\n", "    environment: production\n    env: {KEY: '${{ secrets.SEND_KEY }}'}\n")
        self.owners(moved, before=before)
        self.owners(moved, ("          KEY: ${{ secrets.SEND_KEY }}\n", "          KEY2: x\n"), before=before)

    def test_another_workflow_gets_the_same_secrets_under_the_same_names(self):
        call = "    uses: ./.forgejo/workflows/send.yml\n    secrets: {DEPLOY: '${{ secrets.A }}', TEST: '${{ secrets.B }}'}\n"
        before = BASE[:BASE.index("  ship:\n")] + "  call:\n    permissions: {}\n" + call
        self.owners(("DEPLOY: '${{ secrets.A }}', TEST: '${{ secrets.B }}'", "DEPLOY: '${{ secrets.B }}', TEST: '${{ secrets.A }}'"), before=before)
        self.two(("make test", "make all"), before=before)

    def test_what_cannot_be_followed_is_the_owners(self):
        long = "    if: " + " && ".join(["a"] * 2000) + "\n"
        before = BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n").replace("    environment: production\n", long + "    environment: production\n")
        self.two(("make build", "make all"), before=before)
        deep = BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n").replace("    environment: production\n", "    if: " + "(" * 1900 + "a" + ")" * 1900 + "\n    environment: production\n")
        self.owners(("  pull_request:\n", "  pull_request:\n  issue_comment:\n"), before=deep, says="")

    def test_a_merged_pull_request_runs_on_main(self):
        before = BASE.replace("  schedule:\n", "  pull_request: {branches: [dev], types: [closed]}\n  schedule:\n").replace("    environment: production\n", "    if: github.ref == 'refs/heads/main'\n    environment: production\n")
        self.owners(("{branches: [dev],", "{branches: [dev, main],"), before=before)
        self.owners(("{branches: [dev],", "{branches: [dev, main],"), before=before.replace("types: [closed]", "types: [opened]"))

    def test_a_filter_that_gets_narrower(self):
        before = BASE.replace("[main]", "['release/**', 'v*']")
        self.two(("['release/**', 'v*']", "['v*']"), before=before)
        for less in ("[release/stable]", "[v1, release/a/b]"):          # fewer, but not by the names that stood there
            self.owners(("['release/**', 'v*']", less), before=before)
        self.owners(("['release/**', 'v*']", "['release/*', 'release/a*/**', 'v1*']"), before=before)
        self.owners(("['release/*']", "['release/**']"), before=BASE.replace("[main]", "['release/*']"))
        self.owners(("['release/*']", "['release/a**']"), before=BASE.replace("[main]", "['release/*']"))
        for more in ("tags-ignore: [private]", "branches-ignore: [private]", "tags: [v1]"):
            self.owners(("    branches: [main]\n", f"    branches: [main]\n    {more}\n"))
        self.two(("    tags-ignore: [private]\n", ""), before=BASE.replace("    branches: [main]\n", "    branches: [main]\n    tags-ignore: [private]\n"))
        self.owners(("push:\n", "push: {branches-ignore: [dev]}\n"), before=BASE.replace("push:\n    branches: [main]\n", "push:\n"))
        self.owners(("[dev, a]", "[dev]"), before=BASE.replace("branches: [main]", "branches-ignore: [dev, a]"))
        self.owners(("[dev]", "[dev, a]"), before=BASE.replace("branches: [main]", "branches-ignore: [dev]"))
        for more in ("[dev]", "[v1/a]", "['**']", "['release/v?']"):
            self.owners(("['release/**', 'v*']", more), before=before)

    def test_the_same_words_that_come_to_another_value(self):
        spun = BASE.replace("    environment: production\n", "    environment: production\n    strategy: {matrix: {i: [ubuntu]}}\n    container: '${{ matrix.i }}'\n")
        self.owners(("{i: [ubuntu]}", "{i: [evil/tool]}"), before=spun)
        self.two(("./send.sh", "./send.sh -v"), before=spun)
        self.owners(("{matrix: {i: [ubuntu-latest]}}", "{matrix: {i: [ubuntu-latest], include: [{I: elsewhere}]}}"), before=BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    strategy: {matrix: {i: [ubuntu-latest]}}\n    runs-on: '${{ matrix.i }}'"))
        asked = BASE.replace("  schedule:\n", "  workflow_dispatch: {inputs: {r: {default: ubuntu-latest}}}\n  schedule:\n").replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: '${{ inputs.r }}'")
        self.owners(("default: ubuntu-latest", "default: elsewhere"), before=asked)
        self.owners(("{i: [ubuntu]}", "{i: [evil/tool]}"), ("container: '${{ matrix.i }}'", "container: {image: '${{ matrix.i }}', env: {A: b}}"), before=spun)
        self.owners(("runs-on: '${{ matrix.i }}'", "runs-on: \"${{ 'matrix.i' }}\""), before=BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    strategy: {matrix: {i: [ubuntu-latest]}}\n    runs-on: '${{ matrix.i }}'"), says="a runner this rule does not know")
        for name in ("environment: ${{ github.WORKFLOW }}", "environment: ${{ github.workflow }}", "environment: production\n    env: {A: '${{ secrets[github.workflow] }}'}"):
            self.owners(("name: CI\n", "name: Other\n"), before=BASE.replace("environment: production", name))
        self.owners(("KEY: ${{ vars['secrets.NEW'] }}", "KEY: ${{ secrets.NEW }}"), before=BASE.replace("KEY: ${{ secrets.SEND_KEY }}", "KEY: ${{ vars['secrets.NEW'] }}"), says="gains the secret NEW")

    def test_reviewers_are_told_all_of_it(self):
        many = "".join(f"  j{n}:\n    runs-on: ubuntu-latest\n    env: {{A: '${{{{ secrets.S{n} }}}}'}}\n    steps: [{{run: make}}]\n" for n in range(9))
        holds = self.two(("make test", "make all"), before=BASE + many)["holds"]
        for n in range(9):
            self.assertIn(f"the job j{n} holds the secret S{n}", holds)

    def test_a_queued_change_is_not_main(self):
        self.owners(("  schedule:\n", "  merge_group:\n  schedule:\n"), says="`merge_group` starts it")
        ignoring = BASE.replace("branches: [main]", "branches-ignore: [dev]")
        self.two(("branches-ignore: [dev]", "branches: [main]"), before=ignoring)
        self.owners(("branches-ignore: [dev]", "branches: [main, x]"), before=ignoring)

    def test_fewer_workflows_start_it(self):
        before = BASE.replace("  schedule:\n", "  workflow_run: {workflows: [CI, Pictures]}\n  schedule:\n")
        self.owners(("[CI, Pictures]", "[CI]"), before=before)
        self.owners(("[CI, Pictures]", "[CI, Other]"), before=before)
        self.owners(("[CI, Pictures]", "['**']"), before=before)

    def test_the_folder_the_forge_reads(self):
        small = BASE.split("  ship:")[0]
        for reads, who in (((".github", ".forgejo"), "owner"), (None, "owner"), ((".github", ".github"), "two"), (("", ".forgejo"), "two")):
            got = rule.judge(".forgejo/workflows/new.yml", None, small, now=NOW, reads=reads)
            self.assertEqual((got["who"], got["cannot_tell"]), (who, reads is None), got)
        self.assertIn("switched off", rule.judge(PATH, None, small, now=NOW, reads=(".github", ".forgejo"))["why"])
        self.assertEqual(rule.judge(PATH, small, None, now=NOW, reads=(".forgejo", ".github"))["who"], "owner")
        self.assertEqual(rule.judge(PATH, small, small, now=NOW, renamed_from=".forgejo/workflows/x.yml", reads=(".github", ".forgejo"))["who"], "owner")
        self.owners(("make build", "make all"), reads=(".github", ".forgejo"), says="switched off")      # the same pull request adds the folder
        self.two(("make build", "make all"), reads=(".github", ".github"))
        self.assertEqual(rule.judge(".gitea/workflows/new.yml", None, small, now=NOW, reads=(".gitea", ".gitea"))["who"], "two")
        self.assertEqual(rule.judge(PATH, BASE, BASE, now=NOW, reads=(".forgejo", ".forgejo"), renamed_from=".forgejo/examples/ci.yml")["who"], "owner")      # an example
        asks = "name: R\non:\n  schedule: [{cron: '0 1 * * *'}]\npermissions: {}\njobs:\n  ask:\n    if: github.event.schedule == '0 2 * * *'\n    runs-on: ubuntu-latest\n    steps: [{run: python3 scripts/work.py gate}]\n"
        self.owners(("'0 1 * * *'}", "'0 2 * * *'}"), before=asks)
        away = {"now": NOW, "renamed_from": ".forgejo/workflows/review.yml", "reads": (".forgejo", ".forgejo")}
        self.assertEqual(rule.judge(".github/workflows/review.yml", asks, asks, **away)["who"], "owner")       # the approver is gone
        self.assertIn("is deleted", rule.judge(".github/workflows/review.yml", small, small, **away)["why"])
        moved = {"now": NOW, "renamed_from": ".github/workflows/deploy.yml"}
        self.assertEqual(rule.judge(".forgejo/workflows/deploy.yml", BASE, BASE, reads=(".forgejo", ".forgejo"), **moved)["who"], "owner")       # nothing read it there
        self.assertEqual(rule.judge(".forgejo/workflows/deploy.yml", BASE, BASE, reads=(".forgejo/workflows", ".forgejo/workflows"), **moved)["who"], "owner")
        self.assertEqual(rule.judge(".github/workflows/ship.yml", BASE, BASE, reads=(".github/workflows", ".github/workflows"), **moved)["who"], "two")
        self.assertEqual(rule.judge(".gitea/workflows/README.md", None, "x", now=NOW, reads=("", ""))["who"], "owner")

    def test_a_line_of_quotes_does_not_stall_it(self):
        begun = time.monotonic()
        for quotes in (60, 61, 20000):
            self.judge(("run: make build", "run: |\n          make ${{ " + "'" * quotes))
        stars = "branches: ['" + "*a" * 200 + "b']"
        self.owners((stars, "branches: [" + "a" * 400 + "]"), before=BASE.replace("branches: [main]", stars))
        self.assertLess(time.monotonic() - begun, 20)

    def test_a_dispatch_type_is_a_name(self):
        told = BASE.replace("  schedule:\n", "  repository_dispatch: {types: ['deploy*', build]}\n  schedule:\n")
        self.owners(("['deploy*', build]", "[deploy_prod]"), before=told)
        self.two(("['deploy*', build]", "[build]"), before=told)

    def test_the_workflows_name_is_part_of_a_checks(self):
        self.assertIn("required_check_weaker", self.two(("name: CI\n", "name: Other\n"))["asks"])

    def test_a_job_a_required_check_waits_for(self):
        waits = BASE.replace("    name: Unit tests\n", "    name: Unit tests\n    needs: [first]\n").replace("jobs:\n", "jobs:\n  first:\n    runs-on: ubuntu-latest\n    permissions: {}\n    steps: [{run: x}]\n")
        self.assertIn("required_check_weaker", self.two(("{run: x}", "{run: y}"), before=waits)["asks"])
        self.assertNotIn("required_check_weaker", self.two(("./send.sh", "./send.sh -v"), before=waits)["asks"])

    def test_what_a_file_it_cannot_read_holds_is_not_known(self):
        self.assertIn("not known", rule.judge(PATH, BASE, "a: [", now=NOW)["holds"] + rule.judge(PATH, None, "a: [", now=NOW, reads=(".forgejo", ".forgejo"))["holds"])

    def test_what_a_job_no_longer_holds_is_said_as_it_was(self):
        said = self.two(("packages: write", "packages: read"))["holds"]
        self.assertIn("held the right to write packages before this change", said)
        self.assertNotIn(", the right to write packages", said)

    def test_who_asks_the_reviewers_approves(self):
        broken = BASE.replace("jobs:\n", "jobs:\n  ask:\n    runs-on: ubuntu-latest\n    permissions: {}\n    steps:\n      - run: |\n          python3 scripts/work.py \\\n            gate\n")
        self.owners(("      contents: read\n      packages: write\n", "      contents: read\n      packages: write\n      issues: write\n"), before=broken, says="write issues")
        asks = BASE.replace("jobs:\n", "jobs:\n  ask:\n    runs-on: ubuntu-latest\n    permissions: {}\n    steps: [{run: python3 scripts/work.py gate}]\n")
        asks = asks[:asks.index("  ship:")]
        watching = asks.replace("  schedule:\n", "  workflow_run: {workflows: [CI]}\n  schedule:\n")
        self.owners(("workflows: [CI]", "workflows: [CI, Pictures]"), before=watching)
        self.owners(("  schedule:\n", "  issue_comment:\n  schedule:\n"), before=asks)
        self.owners(after=BASE.replace("      - run: make build\n", "      - run: \"python3 scripts/work.py ga\\\\\\nte\"\n"))
        for words in ('python3 "$RUNNER_TEMP/a/scripts/work.py" gate', "python3 scripts/work.py 'gate'", 'python3 scripts/work.py ga"te"', "python3 scripts/wo\\rk.py g'at'e", "python3 scripts/review.py ${{ 'claude' }}", 'python3 scripts/work.py "$WHAT"', "python3 scripts/review.py claude"):
            before = BASE.replace("jobs:\n", f"jobs:\n  ask:\n    needs: [build]\n    runs-on: ubuntu-latest\n    permissions: {{}}\n    steps:\n      - run: ./fetch\n      - run: {words}\n        env: {{ON: a}}\n")
            self.owners(("env: {ON: a}", "env: {ON: b}"), before=before)
            self.owners((words, "echo approve > answer"), before=before)
            self.owners(("./fetch", "./fetch --all"), before=before, says="merges or approves changes, and it changes")
            self.assertIn("merge_decision", self.two(("make build", "make all"), before=before)["asks"])
            # A verdict counts for the file that wrote it: no other job of that file gets a right to write one.
            self.owners(("    permissions: {contents: read}\n" if "    permissions: {contents: read}\n" in before else "      contents: read\n      packages: write\n", "      contents: read\n      packages: write\n      issues: write\n"), before=before, says="write issues")

    def test_a_pull_requests_usual_types(self):
        before = BASE.replace("  schedule:\n", "  pull_request:\n  schedule:\n")
        self.owners(("pull_request:\n", "pull_request: {types: [opened]}\n"), before=before)
        self.owners(("pull_request:\n", "pull_request: {types: [labeled]}\n"), before=before)
        self.owners(("pull_request: {types: [opened]}\n", "pull_request:\n"), before=before.replace("pull_request:\n", "pull_request: {types: [opened]}\n"))

    def test_the_types_of_another_event(self):
        review = BASE.replace("  schedule:\n", "  pull_request_review:\n  schedule:\n")
        self.owners(("pull_request_review:\n", "pull_request_review: {types: [submitted]}\n"), before=review)
        before = BASE.replace("  schedule:\n", "  issue_comment:\n  schedule:\n")
        self.owners(("issue_comment:\n", "issue_comment: {types: [created]}\n"), before=before)
        self.owners(("issue_comment: {types: [created]}\n", "issue_comment:\n"), before=before.replace("issue_comment:\n", "issue_comment: {types: [created]}\n"))

    def test_a_starter_that_reaches_no_job_that_holds_something(self):
        plain = BASE[:BASE.index("  ship:\n")]
        self.two(("  schedule:\n", "  pull_request:\n  issue_comment:\n  schedule:\n"), before=plain)
        self.owners(("  schedule:\n", "  pull_request_target:\n  schedule:\n"), before=plain, says="rights and cache")

    def test_two_reviewers_change_which_of_our_workflows_a_rerun_helper_watches(self):
        helper = """name: Again
on:
  workflow_run:
    workflows: [CI]
    types: [completed]
permissions: {actions: write, contents: read}
jobs:
  again:
    runs-on: ubuntu-latest
    steps:
      - run: python3 again.py
"""
        swap = ("[CI]", "[CI, Pictures]")
        self.owners(swap, before=helper)
        self.owners(swap, before=helper)
        self.owners(swap, before=helper)
        self.owners(("[completed]", "[completed, requested]"), before=helper)
        for more in ("pull-requests: write", "id-token: write", "contents: write"):
            self.owners(swap, before=helper.replace("actions: write,", f"actions: write, {more},").replace(", contents: read", ""))

    def test_an_image_moves_like_an_action(self):
        def at(image, more=""):
            return f"    container: {{image: '{image}'{more}}}\n"
        old, new, young = (f"docker.io/acme/tool:1@sha256:{c * 64}" for c in "abc")
        ages = {("docker.io/acme/tool", f"sha256:{'b' * 64}"): NOW - timedelta(days=8), ("docker.io/acme/tool", f"sha256:{'c' * 64}"): NOW - timedelta(days=6)}
        more = {"released": lambda *asked: ages.get(asked), "images": ("ghcr.io/ours/",)}
        before = BASE.replace("    environment: production\n", at(old) + "    environment: production\n")
        self.two((at(old), at(new)), before=before, **more)
        self.two((at(old), at(new, ", env: {A: b}")), before=before, **more)
        tagged = before.replace(old, "docker.io/acme/tool:1")
        self.two((at("docker.io/acme/tool:1"), at(new)), before=tagged, **more)
        self.owners((at("docker.io/acme/tool:1"), at(young)), before=tagged, says="less than 7 days", **more)
        login = ", credentials: {username: u, password: '${{ secrets.PASS }}'}"
        self.two((at(old, login), at(new, login)), before=before.replace(at(old), at(old, login)), **more)
        self.two((at(old), at(f"ghcr.io/ours/tool@sha256:{'d' * 64}")), before=before, **more)
        self.two((at(old), ""), before=before, **more)
        self.two(("    environment: production\n", f"    services:\n      db: {{image: 'ghcr.io/ours/db:2@sha256:{'d' * 64}'}}\n    environment: production\n"), before=before, **more)
        for image, extra, says in ((young, "", "less than 7 days"), (f"docker.io/acme/tool@sha256:{'e' * 64}", "", "not known to be a published release"), (f"docker.io/evil/tool@sha256:{'b' * 64}", "", "another image"),
                                   ("docker.io/acme/tool:2", "", "another image"), ("ghcr.io/ours/tool:2", "", "another image"), (f"ghcr.io/oursevil/tool@sha256:{'b' * 64}", "", "another image"),
                                   (new, ", options: --privileged", "is started with"), (new, ", volumes: ['/:/host']", "is started with"), (new, ", credentials: {username: a}", "is started with")):
            with self.subTest(image=image, extra=extra):
                self.owners((at(old), at(image, extra)), before=before, says=says, **more)
        self.owners(("    environment: production\n", "    services: {db: {image: evil}}\n    environment: production\n"), before=before, says="another image", **more)
        self.owners(("    environment: production\n", "    services: x\n    environment: production\n"), before=before, says="cannot read", **more)

    def test_an_environment_named_as_it_runs(self):
        before = BASE.replace("environment: production", "environment: ${{ needs.build.outputs.where }}")
        self.owners(("make build", "make all"), before=before)      # any step of a job it waits for may have made it
        self.owners(("make test", "make tests"), before=before)            # the whole file counts
        steps = "    outputs: {where: '${{ steps.pick.outputs.at }}'}\n    steps:\n      - run: make build\n      - id: pick\n        env: {TO: '${{ matrix.to }}'}\n        run: echo at=staging\n"
        picked = before.replace("    steps:\n      - run: make build\n", "    strategy: {matrix: {to: [a]}}\n" + steps)
        self.assertIn("id: pick", picked)
        self.owners(("make build", "make all"), before=picked)
        for swap in (("at=staging", "at=production"), ("{to: [a]}", "{to: [b]}"), ("steps.pick.outputs.at", "steps.other.outputs.at")):
            self.owners(swap, before=picked)
        for name in ("env.WHERE", "env['WHERE']"):
            said = BASE.replace("environment: production", f"environment: ${{{{ {name} }}}}").replace("permissions: {}\n", "permissions: {}\nenv: {WHERE: a, OTHER: b}\n")
            self.owners(("WHERE: a", "WHERE: c"), before=said)
            self.owners(("OTHER: b", "OTHER: c"), before=said)
            self.owners(("make build", "make all"), before=said.replace("    needs: [build]\n", ""))
        asked = before.replace("needs.build.outputs.where", "inputs.to").replace("  schedule:\n", "  workflow_dispatch: {inputs: {to: {default: staging}}}\n  schedule:\n")
        self.owners(("default: staging", "default: production"), before=asked)
        self.owners(("{to: {default: staging}}", "{to: {default: staging}, more: {default: x}}"), before=asked)
        self.owners(("default: staging", "default: production"), before=asked.replace("inputs.to", "github.event.inputs.to"))
        before = BASE.replace("environment: production", "strategy: {matrix: {to: [a]}}\n    environment: ${{ matrix.to }}")
        self.assertTrue(self.owners(("{to: [a]}", "{to: [a, b]}"), before=before)["cannot_tell"])

    def test_a_pinned_action_moves_only_to_a_release_a_week_old(self):
        self.two((f"acme/upload@{OLD}", f"acme/upload@{NEW}"))
        self.two((f"acme/upload@{OLD}", "./upload"))
        for new, says in ((f"acme/upload@{YOUNG}", "less than 7 days"), (f"acme/upload@{'d' * 40}", "not known to be a published release"),
                          (f"evil/upload@{NEW}", "not known to be a published release"), (f"docker://acme/upload@sha256:{'e' * 64}", "not known to be a published release")):
            with self.subTest(new=new):
                self.owners((f"acme/upload@{OLD}", new), says=says)
        self.owners((f"acme/upload@{OLD}", "acme/upload@v2"), who="writer", says="not pinned")
        self.owners((f"acme/upload@{OLD}", f"acme/upload@{NEW}"), released=None, says="not known to be a published release")
        self.owners((f"acme/upload@{OLD}", f"acme/upload@{NEW}"), released=lambda *_: datetime(2026, 1, 1), says="not known")

    def test_a_new_action_is_pinned_whatever_the_job_holds(self):
        self.owners(("run: make build", "uses: other/thing@v1"), says="not pinned to a commit", line="other/thing@v1", who="writer")
        self.owners((f"actions/checkout@{OLD}", "actions/checkout@v4"), says="not pinned", who="writer")
        self.two(("run: make build", f"uses: other/thing@{NEW}"))
        self.two(("run: make build", "uses: ./local"))
        loose = BASE.replace("run: make build", "uses: other/thing@main")
        self.two(("make test", "make all"), before=loose)
        self.owners(("run: make test", "uses: other/thing@main"), before=loose, says="not pinned", who="writer")
        self.two(("run: make build", "uses: acme/ours@main"), own=("acme",))

    def test_a_job_that_holds_nothing_stays_on_a_runner_known_to_hold_nothing(self):
        swap = ("    name: Unit tests\n    runs-on: ubuntu-latest", "    name: Unit tests\n    runs-on: lane")
        self.owners(swap, says="moves to a runner", line="runs-on: lane")
        self.two(swap, runners=("lane",))
        self.two(swap, runners=("la*",))
        asks = "${{ github.event.repository.private && startsWith(github.ref, 'refs/heads/merge-queue/') && vars.LANE || 'ubuntu-latest' }}"
        self.owners((swap[0], swap[1].replace("lane", asks)), says="moves to a runner")
        self.owners((swap[0], swap[1].replace("lane", asks)), runners=("vars.LANE", "LANE", "*"), says="moves to a runner")      # a setting changes unseen
        self.owners((swap[0], swap[1].replace("lane", asks.replace("vars.LANE", "'lane'"))), runners=("lane",))
        self.owners((swap[0], swap[1].replace("lane", "${{ github.head_ref }}")), says="moves to a runner")

    def test_a_runner_is_known_by_what_the_matrix_makes_of_it(self):
        before = BASE.replace("    name: Unit tests\n    runs-on: ubuntu-latest\n", "    name: Unit tests\n    strategy:\n      matrix:\n        on: [ubuntu-latest]\n    runs-on: ${{ matrix.on }}\n")
        self.two(("make test", "make all"), before=before)
        self.owners(("[ubuntu-latest]", "[ubuntu-24.04]"), before=before)
        self.owners(("[ubuntu-latest]", "[lane]"), before=before)
        self.owners(("on: [ubuntu-latest]", "on: [ubuntu-latest]\n        include: [{on: lane}]"), before=before)
        self.owners(("[ubuntu-latest]", "${{ fromJSON(vars.X) }}"), before=before)
        self.owners(("name: Unit tests\n    runs-on: ubuntu-latest", "name: Unit tests\n    runs-on: ubuntu-secrets"), says="moves to a runner")

    def test_a_runner_named_like_a_key(self):
        for words in ("labels", "group", "{group: evil}", "{labels: [evil]}"):
            self.owners(("needs: [build]\n    runs-on: ubuntu-latest", f"needs: [build]\n    runs-on: {words}"), says="a runner this rule does not know")
        self.owners(("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: {labels: [lab-any]}"), runners=("lab-any",))
        used = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    strategy: {matrix: {use: [false]}}\n    runs-on: ${{ matrix.use && vars.POOL || 'ubuntu-latest' }}")
        self.owners(("use: [false]", "use: [true]"), before=used)
        self.two(("make build", "make all"), before=used)
        handed = BASE.replace("  build:\n", "  build:\n    outputs: {on: '${{ runner.os }}'}\n").replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: ${{ needs.build.outputs.on }}")
        at = handed.index("  build:")
        self.owners(after=handed[:at] + handed[at:].replace("ubuntu-latest", "windows-latest", 1), before=handed)
        old = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    env: {A: one}\n    runs-on: legacy")
        self.two(("A: one", "A: two"), before=old)
        picked = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: ${{ github.event_name == 'push' && vars.POOL || 'ubuntu-latest' }}")
        self.owners(("${{ github.event_name == 'push' && vars.POOL || 'ubuntu-latest' }}", "${{ vars.POOL }}"), before=picked, says="a runner this rule does not know")
        self.two(("make build", "make all"), before=picked)
        quoted = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: \"vars['LANE']\"")
        self.owners(("runs-on: \"vars['LANE']\"", "runs-on: ${{vars['LANE']}}"), before=quoted, says="a runner this rule does not know")
        said = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: vars.LANE")
        self.owners(("runs-on: vars.LANE", "runs-on: ${{ vars.LANE }}"), before=said, says="a runner this rule does not know")
        self.two(("make build", "make all"), before=said)
        branch = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: ${{ github.ref_name }}").replace("[main]", "[dev]")
        self.owners(("[dev]", "[dev, main]"), before=branch)
        spun = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    strategy: {matrix: {r: [ubuntu-latest]}}\n    runs-on: ${{ matrix.r }}")
        self.owners(("{r: [ubuntu-latest]}", "{r: [vars.LANE]}"), before=spun)
        self.owners(("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: 'lab-${{ inputs.pool }}'"), runners=("lab-*",), says="a runner this rule does not know")
        self.two(("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: lab.pool"), runners=("lab.pool",))
        self.owners(("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: ${{ vars.LANE }}"), runners=("vars.LANE", "*"), says="a runner this rule does not know")
        pool = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: {group: private, labels: linux}")
        self.owners(("{group: private, labels: linux}", "{group: linux, labels: private}"), before=pool, says="a runner this rule does not know")
        self.two(("make build", "make all"), before=pool)
        both = BASE.replace("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    runs-on: [self-hosted, lab-x]")
        self.owners(("[self-hosted, lab-x]", "\"${{ github.event_name == 'push' && 'self-hosted' || 'lab-x' }}\""), before=both, says="a runner this rule does not know")
        self.owners(("[self-hosted, lab-x]", "[\"${{ github.event_name == 'push' && 'self-hosted' || 'lab-x' }}\"]"), before=both, says="a runner this rule does not know")
        self.owners(("[self-hosted, lab-x]", "[self-hosted, lab-x, lab-any]"), before=both, runners=("lab-any",))
        self.owners(("[self-hosted, lab-x]", "self-hosted"), before=both, says="a runner this rule does not know")
        self.owners(("[self-hosted, lab-x]", "[self-hosted]"), before=both, says="a runner this rule does not know")
        self.two(("make build", "make all"), before=both)
        self.two(("[self-hosted, lab-x]", "[lab-any]"), before=both, runners=("lab-any",))

    def test_a_secret_is_found_behind_a_quoted_end(self):
        run = "        run: make test\n"
        self.owners((run, run + "        env:\n          T: \"${{ format('}} {0}', secrets.NEW) }}\"\n"), says="gains the secret NEW")
        self.owners((run, run + "        env:\n          T: \"${{ 'never ends \"\n"), says="made as it runs")

    def test_rights_not_known_before_are_none_and_fewer_are_fine(self):
        plain = BASE.replace("permissions: {}\n", "")
        self.owners(("    name: Unit tests\n", "    name: Unit tests\n    permissions:\n      contents: write\n"), before=plain, says="right to write contents")
        self.two(("make test", "make all"), before=plain)
        wide = BASE.replace("    permissions:\n      contents: read\n      packages: write\n", "    permissions: write-all\n")
        self.two(("permissions: write-all", "permissions:\n      contents: write"), before=wide)
        self.two(("permissions: write-all", "permissions: read-all"), before=wide)

    def test_another_workflow_a_job_starts_is_not_in_this_file(self):
        self.owners(("    runs-on: ubuntu-latest\n    steps:\n      - run: make build\n", "    uses: ./.forgejo/workflows/deploy.yml\n"))

    def test_what_an_outsider_sends_never_starts_it_with_mains_rights(self):
        small = BASE[:BASE.index("  ship:\n")]
        for event in ("pull_request_target", "workflow_run"):
            self.owners(("  schedule:\n", f"  {event}:\n  schedule:\n"), before=small, says=event)
        self.two(("  schedule:\n", "  pull_request:\n  schedule:\n"), before=small)

    def test_a_job_that_gives_up_what_it_holds_may_change(self):
        start = BASE.index("  ship:\n")
        after = BASE[:start] + "  ship:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo done\n"
        self.owners(after=after)

    def test_a_new_workflow_is_judged_whole(self):
        got = rule.judge(PATH, None, BASE, now=NOW, reads=(".forgejo", ".forgejo"))
        self.assertEqual((got["who"], "ship gains" in got["why"], [g["what"] for g in got["gains"]]), ("owner", True, [
            "the secret UPLOAD_TOKEN", "the secret SEND_KEY", "the environment production", "the right to write packages"]), got)
        small = BASE[:BASE.index("  ship:\n")]
        self.assertEqual(rule.judge(PATH, None, small, now=NOW, reads=(".forgejo", ".forgejo"))["who"], "two")

    def test_a_deleted_or_renamed_one_goes_on_two_approvals(self):
        got = rule.judge(PATH, BASE, None, now=NOW, reads=(".forgejo", ".forgejo"))
        self.assertEqual((got["who"], got["asks"]), ("two", ["required_check_weaker"]))
        self.assertIn("merge-queue.required", got["why"])
        got = rule.judge(PATH, BASE, BASE, now=NOW, renamed_from=".forgejo/workflows/old.yml", reads=(".forgejo", ".forgejo"))
        self.assertEqual((got["who"], got["asks"]), ("two", ["required_check_weaker", "secret_leaves"]))
        signs = BASE.replace("packages: write", "id-token: write")
        self.assertEqual(rule.judge(PATH, signs, signs, now=NOW, renamed_from=".forgejo/workflows/old.yml", reads=(".forgejo", ".forgejo"))["who"], "owner")
        named = BASE.replace("    environment: production\n", "    environment: \"${{ contains(github.workflow_ref, 'prod') && 'production' || 'staging' }}\"\n")
        self.assertEqual(rule.judge(PATH, named, named, now=NOW, renamed_from=".forgejo/workflows/old.yml", reads=(".forgejo", ".forgejo"))["who"], "owner")
        self.assertEqual(rule.judge(PATH, named, named, now=NOW)["who"], "two")
        every = BASE.replace("    permissions:\n      contents: read\n      packages: write\n", "    permissions: write-all\n")
        self.assertIn("write-all", every)
        self.assertEqual(rule.judge(PATH, every, every, now=NOW, renamed_from=".forgejo/workflows/old.yml", reads=(".forgejo", ".forgejo"))["who"], "owner")

    def test_a_required_check_is_asked_about_and_unknown_ones_count(self):
        swap = ("make build", "make all")
        asked = lambda required: "required_check_weaker" in rule.judge(PATH, BASE, BASE.replace(*swap), now=NOW, required=required)["asks"]      # noqa: E731
        self.assertEqual([asked(r) for r in (None, (), {"Unit tests"}, {"build"}, {"CI / build"}, {"build (3.13)"})], [True, True, False, True, True, True])
        self.assertIn("merge-queue.required", self.two(("name: Unit tests", "name: Tests"))["why"])
        self.assertIn("required_check_weaker", self.two(("branches: [main]", "branches: [dev]"), before=BASE[:BASE.index("  ship:\n")])["asks"])

    def test_what_merges_or_approves_keeps_its_rights_its_conditions_and_its_calls(self):
        called = BASE.replace(f"acme/upload@{OLD}", f"acme/auto-approve@{OLD}")
        self.owners((f"auto-approve@{OLD}", f"auto-approve@{NEW}"), before=called)
        for words in ("gh pr merge 1 --squash", "gh pr review 1 --approve", "python3 scripts/act.py plan.json", "git push origin HEAD:main",
                      "gh api -X PUT repos/a/b/pulls/1/merge", "python3 scripts/review.py gate", "python3 scripts/lab_pr.py a.json", "python3 scripts/work.py finish"):
            before = BASE.replace("./send.sh", words)
            with self.subTest(words=words):
                for swap in (("timeout-minutes: 10", "timeout-minutes: 11"), ("make build", "make all"), ("          token: ${{", "          more: 1\n          token: ${{"),
                             ("name: Send\n", "name: Send it\n"), ("      - name: Send\n", "      - run: echo\n      - name: Send\n")):
                    self.assertEqual(self.judge(swap, before=before)["who"], "two" if swap[0] == "make build" else "owner", swap)
                for swap, says in ((("needs: [build]", "needs: [build]\n    if: always()"), "its condition change"), (("needs: [build]\n    runs-on: ubuntu-latest\n", "runs-on: ubuntu-latest\n"), "the jobs it waits for, or their conditions, change"),
                                   ((words, words + " x"), "the step that does it changes"), (("KEY: ${{", "KEY2: ${{"), "the step that does it changes"),
                                   (("      packages: write\n", "      packages: read\n"), "its rights change"), (("permissions: {}\n", "permissions: {}\nenv: {PATH: x}\n"), "the settings every step gets change"),
                                   (("needs: [build]\n    runs-on: ubuntu-latest", "needs: [build]\n    strategy: {matrix: {pr: [2]}}\n    runs-on: ubuntu-latest"), "its matrix change"),
                                   ((words, words + " ${{ matrix.pr }}"), "the step that does it changes"),
                                   ((words, "true"), "what merges or approves changes"), (("environment: production", "environment: other"), "its secrets change")):
                    self.owners(swap, before=before)
                self.assertEqual(rule.judge(PATH, before, None, now=NOW, reads=(".forgejo", ".forgejo"))["who"], "owner")
                fed = before.replace("needs: [build]\n", "needs: [build]\n    if: needs.build.outputs.ok == 'yes'\n").replace("    steps:\n      - run: make build\n", "    outputs: {ok: 'no'}\n    steps:\n      - run: make build\n")
                self.owners(("{ok: 'no'}", "{ok: 'yes'}"), before=fed)
                made = fed.replace("{ok: 'no'}", "{ok: '${{ steps.s.outputs.ok }}'}").replace("make build", "make build\n      - {id: s, run: ./decide.sh}")
                self.assertIn("merge_decision", self.two(("./decide.sh", "./decide.sh --all"), before=made)["asks"])
                self.owners(("  build:\n", "  build:\n    continue-on-error: true\n"), before=before)
                self.owners(("continue-on-error: false", "continue-on-error: true"), before=before.replace("  build:\n", "  build:\n    continue-on-error: false\n"))
                check = "      - run: ./check\n"
                checked = before.replace("      - name: Send\n", check + "      - name: Send\n")
                self.owners((check, ""), before=checked)
                self.owners((check, ""), after=checked + check, before=checked)
                self.owners((check, check + "        continue-on-error: true\n"), before=checked)
                self.owners(("./check", "./check --all"), before=checked)
                self.two(("make test", "make tests"), ("make build", "make all"), before=checked.replace(words, words + " ${{ runner.temp }}/a"))
                self.owners(("  build:\n", "  build:\n    timeout-minutes: 9\n"), before=checked)
                asked = checked.replace("  schedule:\n", "  workflow_dispatch: {inputs: {c: {type: boolean, default: true}, pr: {default: 1}}}\n  schedule:\n").replace("    environment: production\n", "    environment: production\n    env: {PR: '${{ inputs.pr }}'}\n")
                self.owners(("default: true", "default: false"), before=asked.replace(check, check + "        if: inputs.c\n"))
                never = checked.replace("needs: [build]\n", "needs: [build]\n    if: failure()\n").replace("  build:\n", "  build:\n    if: false\n")
                self.owners(("  build:\n    if: false\n", "  build:\n    if: true\n"), before=never)
                for loose in ("continue-on-error: true", "if: false"):       # as if the step were gone: the reviewers are asked
                    self.assertIn("merge_decision", self.two(("- run: make build\n", f"- run: make build\n        {loose}\n"), before=checked)["asks"])
                planned = checked.replace("  schedule:\n", "  workflow_dispatch: {inputs: {p: {default: 1}}}\n  schedule:\n").replace("    environment: production\n", "    environment: production\n    strategy: {matrix: '${{ fromJSON(inputs.p) }}'}\n")
                self.owners(("default: 1", "default: 2"), before=planned)
                self.owners(("default: 1", "default: 2"), before=asked)
                gates = "      - {id: gate, if: vars.ON, run: ./a}\n      - {id: other, run: ./b}\n"
                swapped = gates.replace("gate", "x").replace("other", "gate").replace("x,", "other,")
                picked = checked.replace(check, gates).replace(f"        run: {words}", f"        if: steps.gate.outcome == 'success'\n        run: {words}")
                self.assertIn("steps.gate", picked)
                self.owners((gates, swapped), before=picked)
                self.owners((gates, swapped.replace("./a", "./a -v").replace("./b", "./b -v")), before=picked)
                same = gates.replace("if: vars.ON, ", "")
                self.owners((same, same.replace("gate", "x").replace("other", "gate").replace("x,", "other,")), before=picked.replace(gates, same))
                self.owners(("{id: other, run: ./b}", "{id: other, run: ./c}"), before=picked)
                twice = checked.replace(check, f"      - run: {words}\n" + check)
                self.owners((check, ""), before=twice)
                first = checked.replace(check, check + f"      - run: {words}\n")
                self.owners((check + f"      - run: {words}\n", f"      - run: {words}\n" + check), before=first)
                self.owners(("  build:\n", "  build:\n    if: vars.ON\n"), before=before)
                self.owners(("./send.sh", words))

    def test_a_branch_named_for_the_merge_queue_merges_nothing(self):
        before = BASE.replace("    environment: production\n", "    environment: production\n    if: \"!startsWith(github.ref, 'refs/heads/merge-queue/')\"\n")
        self.two(("make test", "make all"), before=before)

    def test_a_variable_may_come_in_two_cases(self):
        self.two(("make test", "make all"), before=BASE.replace("        run: make test\n", "        run: make test\n        env: {https_proxy: a, HTTPS_PROXY: b}\n"))

    def test_what_cannot_be_read_one_way_is_the_owners(self):
        for swap, says in (
                (("name: CI\n", "name: CI\nname: CI\n"), "given twice"),
                (("  test:\n", "  Test:\n    runs-on: ubuntu-latest\n    steps: []\n  test:\n"), "given twice"),
                (("    name: Unit tests\n", "    <<: {}\n"), "merge key"),
                (("run: make test", "run: !!str make test"), "a tag"),
                (("run: make test", "run: make test\n        magic: 1"), "does not know (magic)"),
                (("    name: Unit tests\n", "    snapshot: 1\n"), "does not know (snapshot)"),
                (("permissions: {}\n", "permissions: {}\nextra: 1\n"), "does not know (extra)"),
                (("make test", "make \u202etest"), "does not see"),
                (("run: make test", "run: 'make"), "not YAML"),
                (("name: CI\n", "%TAG ! x\n---\nname: CI\n"), "does not see"),
                (("name: CI\n", "name: CI\r# x\n"), "does not see"),
                (("name: CI\n", "name: CI\n---\n"), "not YAML")):
            with self.subTest(swap=swap):
                self.owners(swap, says=says)
        for text in ("", "a", "- a", "on: push\njobs: {}\n", "on: push\n", "x" * 500_000, "a: " + "[" * 500):
            self.assertEqual(rule.judge(PATH, BASE, text, now=NOW)["who"], "owner", text[:20])
        self.assertEqual(rule.judge(PATH, None, None, now=NOW, reads=(".forgejo", ".forgejo"))["who"], "owner")
        self.assertEqual(rule.judge(PATH, "a: 1\na: 2\n", BASE, now=NOW)["who"], "owner", "what it held before is not known")

    def test_anchors_stand_for_what_they_name_and_never_for_ever(self):
        before = BASE.replace(f"      - uses: actions/checkout@{OLD} # v4\n", f"      - &co\n        uses: actions/checkout@{OLD}\n").replace(
            "      - run: make build", "      - *co\n      - run: make build")
        self.two(("make build", "make all"), before=before)
        self.owners((f"&co\n        uses: actions/checkout@{OLD}", f"&co\n        uses: actions/checkout@{OLD}\n        env: {{T: '${{{{ secrets.X }}}}'}}"), before=before, says="secret X")
        bomb = "a: &a [x,x,x,x,x,x,x,x,x,x]\n" + "".join(f"{chr(98 + n)}: &{chr(98 + n)} [{','.join(['*' + chr(97 + n)] * 10)}]\n" for n in range(8))
        self.assertEqual(rule.judge(PATH, BASE, bomb, now=NOW)["who"], "owner")

    def test_a_job_that_takes_a_required_name_is_asked_about(self):
        plain = BASE.replace("name: Unit tests", "name: Other")
        self.assertIn("required_check_weaker", self.two(("name: Other", "name: Unit tests"), before=plain)["asks"])
        self.assertNotIn("required_check_weaker", self.two(("name: Other", "name: Third"), before=plain)["asks"])

    def test_an_unpinned_action_used_once_more(self):
        loose = BASE.replace("make build", "make build\n      - uses: other/tool@main")
        self.two(("make build", "make all"), before=loose)
        self.owners(("make build", "make build\n      - uses: other/tool@main"), before=loose, who="writer", says="not pinned")

    def test_other_rights_for_every_job_touch_a_required_check(self):
        self.assertIn("required_check_weaker", self.two(("permissions: {}\n", "permissions: {contents: read}\n"))["asks"])

    def test_a_quote_that_changes_the_value_is_a_change(self):
        before = BASE.replace("./send.sh", "gh pr merge 1").replace("          KEY: ${{ secrets.SEND_KEY }}", "          KEY: ${{ secrets.SEND_KEY }}\n          V: '3.10'")
        self.owners(("V: '3.10'", "V: 3.10"), before=before)
        self.two(('name: Send\n', 'name: "Send"\n'), before=before)

    def test_a_called_workflow_holds_what_its_caller_has(self):
        called = "on: workflow_call\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make\n"
        got = rule.judge(PATH, called, called.replace("run: make", "run: other"), now=NOW, token="read")
        self.assertEqual((got["who"], "its caller has" in got["holds"]), ("two", True), got)
        self.assertEqual(rule.judge(PATH, called, called.replace("workflow_call", "[workflow_call, pull_request]"), now=NOW)["who"], "owner")
        self.assertEqual(rule.judge(PATH, called, called.replace("    steps", "    permissions: {contents: write}\n    steps"), now=NOW)["who"], "owner")
        named = called.replace("jobs:\n", "permissions: {}\njobs:\n")
        self.assertEqual(rule.judge(PATH, named, named.replace("run: make", "run: other"), now=NOW)["who"], "two")
        caller = "on: push\npermissions: {}\njobs:\n  a:\n    uses: ./.forgejo/workflows/b.yml\n"
        self.assertEqual(rule.judge(PATH, caller, caller + "    secrets: inherit\n", now=NOW)["who"], "owner")

    def test_only_a_workflow_file_is_judged(self):
        for path in (".github/workflows/run.sh", ".gitea", ".forgejo/workflows", ".github/actions/a/action.yml", ".github/workflows/a/b.yml", "scripts/a.py", None):
            self.assertEqual(rule.judge(path, BASE, BASE, now=NOW)["who"], "owner", path)

    def test_it_stands_alone(self):
        """The merge queue takes the named files from main and nothing else of the engine."""
        code = ("import sys, importlib.util as u; s = u.spec_from_file_location('w', sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m); "
                "print(sorted(n for n in sys.modules if n.startswith('agentlib')))")
        done = subprocess.run([sys.executable, "-I", "-c", code, os.path.abspath(rule.__file__)], capture_output=True, text=True, timeout=60, check=True)
        self.assertEqual(done.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
