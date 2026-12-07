"""Rules every workflow in this repository must keep. Plain text checks (no
YAML library): triggers, pinned actions, no expression inside a script, the
kill switch on every job, where a model's job gets its Claude token (the
account broker or the environment's secret: both forms are checked), which
jobs may ask GitHub for an identity token (the ticket jobs and the tick's
job, with the broker; none without), and nothing business-specific outside
business.yml, schedules/ and the docs."""

import json
import os
import re
import unittest

import fake_github  # noqa: F401  (sets up the import path)
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)

import account_source
from agentlib import config

ROOT = config.repo_root()
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
# Engine CI holds no model credentials and uses repository-owned runners.
PLAIN = ("ci.yml", "broker.yml", "lead.yml", "shell.yml", "sessions.yml", "diagrams.yml", "deskview.yml")
# Pull request and push jobs: GitHub-hosted in a public repository (no pull
# request ever reaches a self-hosted runner there), the repository's own runner
# in a private one (where hosted minutes are billed unseen).
PAID = "${{ github.event.repository.private && fromJSON(format('[\"self-hosted\",\"{0}\"]', vars.CI_RUNNER || 'ghost-shift')) || 'ubuntu-latest' }}"
LEAD_PUBLISH_RUNNER = "${{ github.event.repository.private && fromJSON(format('[\"self-hosted\",\"{0}\"]', vars.CI_RUNNER_DOCKER || 'ghost-shift-docker')) || 'ubuntu-latest' }}"
LEAD_TEST_RUNNER = PAID
# Started by hand only (qa-environment.yml): the lab's Docker runner. (public-release.yml
# runs on GitHub's hosted runner: tests/test_public_release.py.)
OWN_DOCKER = "[self-hosted, \"${{ vars.CI_RUNNER_DOCKER || 'ghost-shift-docker' }}\"]"


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def workflows():
    """Agent and legacy build policies; public release has test_public_release.py.
    Business-owned workflows are listed by .engine-business.
    """
    own = account_source.own_workflows(ROOT)
    return {name: read(os.path.join(WORKFLOWS, name)) for name in sorted(os.listdir(WORKFLOWS)) if name.endswith((".yml", ".yaml")) and name not in own and name != "public-release.yml"}


def triggers(text):
    """The keys directly under the top-level `on:`."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.rstrip() == "on:")
    found = []
    for line in lines[start + 1:]:
        if line and not line.startswith(" ") and not line.startswith("#"):
            break
        match = re.match(r"^  ([a-z_]+):", line)
        if match:
            found.append(match.group(1))
    return sorted(found)


def run_scripts(text):
    """Every `run:` script, as text."""
    lines = text.splitlines()
    scripts = []
    i = 0
    while i < len(lines):
        match = re.match(r"^(\s*)(- )?run:\s*(.*)$", lines[i])
        if not match:
            i += 1
            continue
        indent = len(match.group(1)) + (2 if match.group(2) else 0)
        rest = match.group(3)
        if rest and rest[0] not in "|>":
            scripts.append(rest)
            i += 1
            continue
        body = []
        i += 1
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
            body.append(lines[i])
            i += 1
        scripts.append("\n".join(body))
    return scripts


def code(text):
    """The text without its comment lines."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def without_paid_runner(text):
    """The text with the paid runner's line read as GitHub's runner, and the
    engine's own-build guard (`vars.ENGINE_BUILDS`, test_the_engines_own_
    builds_never_run_in_a_copy) read as a plain condition: the only `vars.`
    a plain workflow may hold."""
    text = text.replace(f"runs-on: {PAID}", "runs-on: ubuntu-latest")
    text = text.replace(f"runs-on: {LEAD_PUBLISH_RUNNER}", "runs-on: ghost-shift-docker")
    text = text.replace(f"runs-on: {LEAD_TEST_RUNNER}", "runs-on: ghost-shift")
    return text.replace("if: vars.ENGINE_BUILDS == 'true' && (", "if: (").replace("if: vars.ENGINE_BUILDS == 'true'\n", "if: engine-builds\n")


def jobs(text):
    """{job name: its block of text}."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.rstrip() == "jobs:")
    found, current = {}, None
    for line in lines[start + 1:]:
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            found[current] = []
        elif current:
            found[current].append(line)
    return {name: "\n".join(body) for name, body in found.items()}


class PermissionsNotUnderstood(AssertionError):
    """A `permissions:` this reader does not take for one of the two shapes
    the workflows use. It is refused, never guessed at."""


def permissions(text):
    """Every `permissions:` of a workflow, read strictly:
    {None: the workflow's own, "<job>": that job's}, each {scope: access}.

    Only two shapes are understood, at only two places (the workflow, and a
    job): `permissions: {}`, and `permissions:` followed by its scopes, one
    per line, `<scope>: read|write|none`. Anything else is refused: a scalar
    (`write-all`, `read-all`, anything), a mapping written on one line, an
    empty block (GitHub then uses the repository's default), a quoted or
    oddly spaced key, a second block, a block anywhere else, a scope given
    twice, a YAML anchor or merge that could bring one in from elsewhere."""
    lines = code(text).splitlines()
    found, job, in_jobs = {}, None, False
    index = 0
    for banned in ("write-all", "read-all", "<<:"):
        if banned in "\n".join(lines):
            raise PermissionsNotUnderstood(f"`{banned}`")
    if re.search(r"(?m):[ \t]+[&*][A-Za-z_]", "\n".join(lines)):
        raise PermissionsNotUnderstood("a YAML anchor or alias")
    while index < len(lines):
        line = lines[index]
        index += 1
        if line.rstrip() == "jobs:":
            in_jobs, job = True, None
            continue
        header = re.fullmatch(r"  ([A-Za-z0-9_-]+):[ \t]*", line)
        if in_jobs and header:
            job = header.group(1)
            continue
        if "permissions" not in line.lower():
            continue
        block = re.fullmatch(r"( *)permissions:(.*)", line)
        if block is None:
            raise PermissionsNotUnderstood(f"not a plain `permissions:` line: {line.strip()!r}")
        indent, value = len(block.group(1)), block.group(2)
        where = None if (indent == 0 and not in_jobs) else job if (indent == 4 and in_jobs and job) else ...
        if where is ...:
            raise PermissionsNotUnderstood(f"`permissions:` in a place that is neither the workflow nor a job: {line!r}")
        if where in found:
            raise PermissionsNotUnderstood(f"a second `permissions:` for {where or 'the workflow'}")
        if value == " {}":
            found[where] = {}
            continue
        if value != "":
            raise PermissionsNotUnderstood(f"`permissions:{value}` is neither `{{}}` nor a list of scopes")
        scopes = {}
        while index < len(lines) and (not lines[index].strip() or len(lines[index]) - len(lines[index].lstrip()) > indent):
            inner = lines[index]
            index += 1
            if not inner.strip():
                continue
            scope = re.fullmatch(rf" {{{indent + 2}}}([a-z-]+): (read|write|none)", inner)
            if scope is None or scope.group(1) in scopes:
                raise PermissionsNotUnderstood(f"not one scope and its access: {inner.strip()!r}")
            scopes[scope.group(1)] = scope.group(2)
        if not scopes:
            raise PermissionsNotUnderstood("an empty `permissions:` block")
        found[where] = scopes
    return found


KEPT_UPLOAD = "steps.finish.outputs.keep_name"


class Workflows(unittest.TestCase):
    def test_cleanup_can_delete_read_only_files_and_never_decides_the_run(self):
        """Go's module cache is read-only by design; a plain `rm -rf` failed on it and a
        finished run was thrown away with its cleanup (two EXAMPLECO runs, 2026-12-01)."""
        import subprocess, tempfile
        steps = []
        for name, text in workflows().items():
            for script in run_scripts(text):
                body = [line.strip() for line in script.splitlines() if line.strip() and not line.strip().startswith("#")]
                if body and body[0].startswith("chmod -R u+w \"$RUNNER_TEMP/"):
                    steps.append((name, script))
                # a step that is nothing but the delete must be one of the guarded ones
                self.assertFalse(len(body) == 1 and body[0].startswith("rm -rf \"$RUNNER_TEMP/"), (name, body[0][:80]))
        self.assertGreaterEqual(len(steps), 14)
        for name, script in steps:
            lines = [line.strip() for line in script.splitlines() if line.strip() and not line.strip().startswith("#")]
            self.assertTrue(lines[0].startswith("chmod -R u+w ") and lines[0].endswith("|| true"), (name, lines[0][:80]))
            self.assertTrue(lines[1].startswith("rm -rf ") and "|| echo \"::warning::" in lines[1], (name, lines[1][:80]))
            # the chmod and the rm name the same folders
            self.assertEqual(lines[0][len("chmod -R u+w "):].split(" 2>/dev/null")[0], lines[1][len("rm -rf "):].split(" || echo")[0], name)
        # and it works: a 0444 file in a 0555 folder, as Go leaves them
        name, script = next(step for step in steps if "agent-home" in step[1])
        with tempfile.TemporaryDirectory() as temp:
            cache = os.path.join(temp, "agent-home", "go", "pkg", "mod", "example.com", "x@v1.0.0")
            os.makedirs(cache)
            with open(os.path.join(cache, "x.go"), "w", encoding="utf-8") as handle:
                handle.write("package x\n")
            os.chmod(os.path.join(cache, "x.go"), 0o444)
            for folder in (cache, os.path.dirname(cache)):
                os.chmod(folder, 0o555)
            done = subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=dict(os.environ, RUNNER_TEMP=temp), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr[-400:])
            self.assertFalse(os.path.exists(os.path.join(temp, "agent-home")))

    def test_the_expected_workflows_exist(self):
        self.assertEqual(sorted(workflows()), ["broker.yml", "cache.yml", "ci.yml", "desk.yml", "deskview.yml", "diagrams.yml", "heartbeat.yml", "lead.yml", "qa-environment.yml", "review.yml", "schedule.yml",
                                             "sessions-tick.yml", "sessions.yml", "shell.yml", "tick.yml", "work.yml"])

    def test_only_schedule_and_dispatch_trigger_anything_with_credentials(self):
        for name, text in workflows().items():
            if name in PLAIN:
                # merge_group, and the push to the merge queue's branches (merge-queue/**):
                # the coordinator's merge queue tests a queued pull request there, merged
                # onto main with the ones ahead of it. Never a publish (the publish jobs
                # need a push to main, check_image_workflow).
                self.assertEqual(triggers(text), ["merge_group", "pull_request", "push"])
                self.assertIn('branches: [main, "merge-queue/**"]', text, name)
            elif name in ("tick.yml", "heartbeat.yml", "sessions-tick.yml"):
                # The tick, and the heartbeat that starts it: each also has
                # GitHub's schedule, as the restarter. The session store's
                # run too: the tick rings it, and its schedule is the backstop.
                self.assertEqual(triggers(text), ["schedule", "workflow_dispatch"])
            else:
                self.assertEqual(triggers(text), ["workflow_dispatch"], name)
            for banned in ("pull_request_target", "issue_comment", "workflow_run", "repository_dispatch"):
                self.assertNotRegex(text, rf"(?m)^\s*{banned}\s*:", f"{name} must not trigger on {banned}")

    # The engine repository's own builds: images and packages of the engine.
    # A business's copy carries them (they are engine files) but never runs
    # them: every job is guarded by a variable set on the engine's repository
    # alone. The guard also keeps publishers out of every copy (a hosted
    # runner in a copy spent unseen on 2026-12-01).
    ENGINE_BUILDS = ("broker.yml", "lead.yml", "shell.yml", "sessions.yml", "diagrams.yml", "deskview.yml")

    def test_the_engines_own_builds_never_run_in_a_copy(self):
        for name in self.ENGINE_BUILDS:
            for job, body in jobs(workflows()[name]).items():
                where = f"{name}: job {job}"
                ifs = re.findall(r"(?m)^    if: (.*)$", body)
                self.assertEqual(len(ifs), 1, where)
                self.assertTrue(ifs[0] == "vars.ENGINE_BUILDS == 'true'" or ifs[0].startswith("vars.ENGINE_BUILDS == 'true' && ("), where)
                runner = LEAD_TEST_RUNNER if name == "lead.yml" and job != "publish" else LEAD_PUBLISH_RUNNER
                self.assertIn(f"    runs-on: {runner}\n", body, where)
        self.assertEqual(sorted(set(self.ENGINE_BUILDS) & set(workflows())), sorted(self.ENGINE_BUILDS), "they exist")

    def test_the_layer_comes_from_ghost_at_its_pin(self):
        """The OpenCode layer is ghost's (bromigos-org/ghost, opencode-layer/):
        the prepare job checks ghost out into harness/ at the commit
        ghost.lock.json pins, after the start check and before the prepare
        step copies harness/ into the agent's area, with no credential kept.
        Its tests run in ghost's own CI, so this engine's CI runs no node."""
        pin = json.load(open(os.path.join(ROOT, "ghost.lock.json"), encoding="utf-8"))
        self.assertEqual(pin["repository"], "bromigos-org/ghost")
        self.assertRegex(pin["commit"], r"^[0-9a-f]{40}$")
        body = jobs(workflows()["work.yml"])["prepare"]
        read, checkout = body.index("- name: Read ghost's pin"), body.index("- name: Check out ghost at its pin")
        self.assertLess(body.index("- name: Check that the planner started this run"), read)
        self.assertLess(read, checkout)
        self.assertLess(checkout, body.index("run: python3 scripts/work.py prepare"))
        step = body[checkout:body.index("- name:", checkout + 1)]
        for line in ("repository: ${{ steps.ghost.outputs.repository }}", "ref: ${{ steps.ghost.outputs.commit }}", "path: harness", "persist-credentials: false"):
            self.assertIn(line, step)
        self.assertNotIn("token:", step)
        self.assertNotIn("node ", workflows()["ci.yml"])
        self.assertFalse(os.path.exists(os.path.join(ROOT, "harness")), "the layer is not kept here")

    def test_ci_gets_nothing(self):
        text = workflows()["ci.yml"]
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read\n")
        code = without_paid_runner("\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")))
        for banned in ("environment:", "secrets", "vars.", "write", "inputs."):
            self.assertNotIn(banned, code, banned)
        self.assertEqual(text.count(f"runs-on: {PAID}"), 2)

    def test_the_shell_workflow_gets_nothing(self):
        """The media kit's tests (docs/media.md): on pull requests, so like
        ci.yml it holds nothing of the agents' and pushes no image."""
        text = workflows()["shell.yml"]
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read\n")
        code = without_paid_runner("\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")))
        for banned in ("environment:", "secrets", "vars.", "write", "inputs.", "docker push", "docker login", "id-token"):
            self.assertNotIn(banned, code, banned)
        self.assertIn(f"runs-on: {LEAD_PUBLISH_RUNNER}", text)
        self.assertIn("--require-hashes", text)

    def test_the_broker_image_workflow_gets_only_a_package_token(self):
        """It builds the account broker's image. It runs on pull requests, so
        it holds nothing of the agents': no environment, no secret, no
        variable, no identity token. One job may push to the registry, with
        this run's own token, and only for a push to the default branch."""
        self.check_image_workflow("broker.yml", "agent-broker", "broker", ["--require-hashes"])

    def test_the_lead_image_workflow_gets_only_a_package_token(self):
        """The same for the lead's image (lead/): its tests need nothing
        installed, and it is built from the repository's root, with only
        the paths lead/Dockerfile.dockerignore lets through."""
        self.check_image_workflow("lead.yml", "agent-lead", "-f lead/Dockerfile", [])
        text = workflows()["lead.yml"]
        self.assertIn('docker build --pull -f lead/Dockerfile -t agent-lead:test .', text)
        self.assertIn("bash tests/run_suite.sh lead/tests", text)
        for banned in ("pip ", "npm ", "apt-get"):
            self.assertNotIn(banned, code(text))
        with open(os.path.join(ROOT, "lead", "Dockerfile.dockerignore"), encoding="utf-8") as handle:
            allowed = [line for line in handle.read().splitlines() if line and not line.startswith("#")]
        self.assertEqual(allowed, ["*", "!lead/lead.py", "!lead/resolutions.py", "!lead/storewake.py", "!lead/scheduling.py", "!lead/ghostcoord.py", "!lead/goaling.py", "!lead/triaging.py", "!lead/sizing.py", "!lead/wording.py", "!lead/splitting.py", "!lead/purposing.py", "!lead/stewarding.py", "!lead/learner.py", "!lead/keeping.py", "!lead/unsticking.py", "!lead/answering.py", "!lead/mailing.py", "!lead/prompts/", "!scripts/agentlib/responses.py",
                                   "!scripts/agentlib/decisions.py", "!scripts/agentlib/pipeline.py", "!scripts/agentlib/coordination.py"])

    def test_the_session_store_image_workflow_gets_only_a_package_token(self):
        """The same for the session store's image (sessions/): its
        dependencies installed by hash, its database a throwaway service
        container whose tests must run, built from the repository's root
        with only the paths sessions/Dockerfile.dockerignore lets through."""
        self.check_image_workflow("sessions.yml", "agent-sessions", "-f sessions/Dockerfile", ["--require-hashes", 'SESSIONS_REQUIRE_DB: "1"'])
        text = workflows()["sessions.yml"]
        self.assertIn("docker build --pull -f sessions/Dockerfile -t agent-sessions:test .", text)
        self.assertRegex(text, r"image: postgres:[0-9.]+-alpine@sha256:[0-9a-f]{64}")
        with open(os.path.join(ROOT, "sessions", "Dockerfile.dockerignore"), encoding="utf-8") as handle:
            allowed = [line for line in handle.read().splitlines() if line and not line.startswith("#")]
        self.assertEqual(allowed, ["*", "!sessions/sessions.py", "!ghosts/public-index.json", "!sessions/objstore.py", "!sessions/publisher.py", "!sessions/cfkeys.py", "!sessions/overview.py", "!sessions/tracker.py", "!sessions/stats.py", "!sessions/calendar_feed.py", "!sessions/sources.py", "!sessions/calls.py",
                                   "!sessions/transcripts.py", "!sessions/connection_feed.py", "!sessions/documents.py", "!sessions/mailstore.py", "!sessions/progress.py", "!sessions/connect.py", "!sessions/attention.py", "!sessions/learning.py", "!sessions/wheels.py", "!sessions/schedboard.py", "!sessions/schedpreview.py", "!sessions/schedact.py", "!sessions/schedtemplates.py", "!templates/schedules/", "!sessions/keeping.py", "!sessions/waitwords.py", "!sessions/questions.py", "!sessions/links.py", "!sessions/pages.py", "!sessions/diagram.py", "!sessions/diagram_fonts.json", "!sessions/engines.py", "!sessions/emoji.py", "!sessions/screen.py", "!sessions/screen_names.txt", "!sessions/sealed.py", "!sessions/lines.py", "!sessions/linestatus.py", "!sessions/channelwork.py", "!sessions/wakes.py", "!sessions/plans.py", "!sessions/outbound.py", "!sessions/otelspans.py", "!sessions/deskrequests.py", "!sessions/coordination.py", "!sessions/requirements.txt",
                                   "!sessions/migrations/", "!scripts/agentlib/sessionids.py", "!scripts/agentlib/scrub.py",
                               "!scripts/agentlib/whenwords.py", "!scripts/agentlib/coordination.py"])

    def check_image_workflow(self, name, image, build, extra):
        text = workflows()[name]
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read\n")
        plain = without_paid_runner(code(text))
        for banned in ("environment:", "secrets", "vars.", "inputs.", "id-token", "workflow_dispatch", "pull_request_target", "CLAUDE", "AGENT_"):
            self.assertNotIn(banned, plain, banned)
        self.assertIn('branches: [main, "merge-queue/**"]', text)
        found = jobs(text)
        self.assertEqual(sorted(found), ["publish", "test"])
        self.assertEqual(set(re.findall(r"(?m)^      ([a-z-]+): (read|write)$", text)), {("contents", "read"), ("packages", "write")})
        self.assertNotIn("permissions", found["test"])
        self.assertNotIn("github.token", found["test"])
        self.assertNotIn("docker push", found["test"])
        self.assertNotIn("docker login", found["test"])
        self.assertRegex(found["publish"], r"(?m)^    needs: test$")
        self.assertRegex(found["publish"], r"(?m)^    if: vars\.ENGINE_BUILDS == 'true' && \(github\.event_name == 'push' && github\.ref == 'refs/heads/main'\)$")
        self.assertEqual(found["publish"].count("github.token"), 1)
        self.assertIn("--password-stdin", found["publish"])
        # Lead publication defaults to the lab pool that provides Docker.
        self.assertIn(f"runs-on: {LEAD_TEST_RUNNER if name == 'lead.yml' else LEAD_PUBLISH_RUNNER}", found["test"])
        publisher = LEAD_PUBLISH_RUNNER
        self.assertIn(f"    runs-on: {publisher}\n", found["publish"])
        for body in found.values():
            self.assertLessEqual(set(re.findall(r"uses:\s*([A-Za-z0-9._/-]+)@", body)), {"actions/checkout", "actions/setup-python"})
        # Any dependency is installed by hash, and the image is tried the way
        # the lab runs it, and pushed under its own name.
        for needle in extra:
            self.assertIn(needle, found["test"])
        self.assertIn("--read-only --cap-drop ALL", found["test"])
        self.assertIn(f'image="ghcr.io/${{OWNER,,}}/{image}"', found["publish"])
        self.assertIn(build, found["publish"])

    def test_no_expression_is_ever_interpolated_into_a_script(self):
        for name, text in workflows().items():
            scripts = run_scripts(text)
            self.assertTrue(scripts, name)
            for script in scripts:
                self.assertNotIn("${{", script, f"{name}: pass values through env, never into the script")

    def test_the_script_scanner_sees_block_and_inline_scripts(self):
        sample = "steps:\n  - run: echo ${{ inputs.x }}\n  - name: b\n    run: |\n      echo one\n      echo ${{ github.event.issue.title }}\n    env:\n      A: ${{ inputs.ok }}\n"
        scripts = run_scripts(sample)
        self.assertEqual(len(scripts), 2)
        self.assertTrue(all("${{" in s for s in scripts))
        self.assertNotIn("inputs.ok", "".join(scripts))

    def test_every_action_is_pinned_to_a_full_commit(self):
        for name, text in workflows().items():
            uses = re.findall(r"(?m)^\s*(?:- )?uses:\s*(\S+)", text)
            self.assertTrue(uses, name)
            for ref in uses:
                self.assertRegex(ref, r"^[A-Za-z0-9._/-]+@[0-9a-f]{40}$", f"{name}: {ref}")

    MODEL_JOBS = {"work.yml": ("agent", "claude"), "review.yml": ("claude",), "schedule.yml": ("model",), "desk.yml": ("desk",)}
    # Jobs that run what a model wrote, with no credential and no model:
    # work.yml's tests job runs the repository's tests on the agent's commits
    # (docs/how-it-works.md, "Tests before the gate").
    SANDBOX_JOBS = {"work.yml": ("tests",), "cache.yml": ("build",)}
    # The security ghost's scan (docs/security-ghost.md): open scanners over
    # the bundles the prepare job made, on the lab's scanner pool
    # (vars.AGENT_SCANNER), with an empty job token, no environment, no
    # secret and no model. Its one output file is read by the model and file
    # jobs only after its hash matched the one it announced.
    SCANNER_JOBS = {"schedule.yml": ("scan",)}
    # The gate (agents #408): asks the models over HTTP. With the account
    # broker it is held to a model job's rules (no environment, an empty job
    # token, its key from its own `review-gate` ticket); with github-secrets
    # it reads REVIEW_GATEWAY_KEY in the `agents` environment and gets no
    # ticket. Never any GitHub credential in either.
    GATE_JOBS = {"work.yml": "gate", "review.yml": "gate"}
    # With the account broker: the trusted job in front of each model job,
    # {ticket job: (the model job it is for, the purpose it asks for)}. These
    # are the only jobs anywhere that may ask GitHub for an identity token.
    TICKET_JOBS = {
        # The gate's ticket (agents #408): the `gate` job, which holds no GitHub credential, exchanges it for the gateway key.
        "work.yml": {"ticket": ("agent", "author"), "ticketreview": ("claude", "second-review"), "gateticket": ("gate", "review-gate")},
        "review.yml": {"ticket": ("claude", "review"), "gateticket": ("gate", "review-gate")},
        "schedule.yml": {"ticket": ("model", "schedule")},
        "desk.yml": {"ticket": ("desk", "desk")},
    }

    # With the account broker: the one other job that may ask for an identity
    # token, {workflow file: job}. The tick's job leaves a copy of the status
    # feed with the broker (scripts/feed_mirror.py), and proves what it is the
    # way a ticket job does. It runs no model and has nothing of a target
    # repository on its machine. The broker gives its identity no ticket.
    MIRROR_JOBS = {"tick.yml": "tick"}
    # With the account broker: a doctor's observe job (docs/shift-doctor.md),
    # The caches' publish job's one artifact and its check (cache.yml), as code() leaves them.
    CACHE_FETCH = """\
      - name: Fetch the checked store
        uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          artifact-ids: ${{ needs.scan.outputs.ok_id }}
          path: ${{ runner.temp }}/ok
"""
    CACHE_CHECK = """\
      - name: Check it against the scan job's hash
        env:
          EXPECTED_SHA256: ${{ needs.scan.outputs.ok_sha256 }}
        run: |
          set -euo pipefail
          echo "${EXPECTED_SHA256}  $RUNNER_TEMP/ok/cache-ok.tar" | sha256sum -c -
          mv "$RUNNER_TEMP"/ok/cache-ok.tar "$RUNNER_TEMP/cache-ok.tar"
"""
    # {workflow file: job}. It asks the broker for the lab's numbers with its
    # identity token; it runs no model, holds no GitHub token, touches no
    # artifact, and has nothing of a target repository on its machine. The
    # broker gives its identity no ticket and no feed.
    # VECTOR's desk (docs/desk.md): its records job reads the call records
    # through the broker the same way, and hands on nothing but its outputs.
    # The sandbox caches (docs/caches.md): cache.yml's publish job signs no
    # ticket and runs nothing of a repository; it sends one checked archive,
    # which it never opens, through the broker's cache routes.
    OBSERVE_JOBS = {"schedule.yml": "observe", "desk.yml": "records", "cache.yml": "publish"}
    # With the account broker: an owners-only schedule's keep job (docs/
    # schedules.md, "Owners only") hands its digest's text to the broker for
    # the session store with its identity token; it runs no model, holds no
    # GitHub token, touches no artifact, and has nothing of a target
    # repository on its machine.
    KEEP_JOBS = {"schedule.yml": "keep"}
    # With the account broker: the heartbeat's one job asks it whether Plane
    # rang the bell (the early tick, docs/plane.md) with its identity token;
    # it runs no model, holds only its own job token, and gets one bit.
    WAKE_JOBS = {"heartbeat.yml": "beat"}
    # With the account broker: the session store's run (docs/sessions.md,
    # "The session store's run"), the tick's old session step in a workflow
    # of its own. It asks the broker with its identity token for the session
    # step's routes only; it runs no model, holds no App key and no secret
    # (no environment), and has nothing of a target repository on its
    # machine. The one file it reads is the tick's own (`check_sessions_job`).
    SESSIONS_JOBS = {"sessions-tick.yml": "sessions"}
    # With the account broker: the `ledgers` job of a work, review or schedule
    # run (docs/security.md, "The engine's ledgers"; EXAMPLE-732, slice 4). It
    # reads the ledgers from the session store with its identity token and
    # hands the run's first job one file, its artifact by id and hash; it runs
    # no model, holds no GitHub token and has nothing of a target repository.
    # The first job holds the GitHub token and never an identity token.
    READER_JOBS = {"work.yml": "ledgers", "review.yml": "ledgers", "schedule.yml": "ledgers"}
    # The same job again later in a work run, just before publish and record,
    # whose copy the first job's is too old for by then (EXAMPLE-1276).
    LATE_READER_JOBS = {"work.yml": "ledgers_publish"}
    # Its one artifact: the file it wrote, under a name made for this run, kept a day.
    LEDGERS_UPLOAD = ("      - name: Hand them to this run's next job\n"
                      "        id: upload\n"
                      "        if: steps.fetch.outputs.out_sha256 != ''\n"
                      "        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2\n"
                      "        continue-on-error: true\n"
                      "        timeout-minutes: 2\n"
                      "        with:\n"
                      "          name: ledgers-${{ steps.fetch.outputs.suffix }}\n"
                      "          path: ${{ runner.temp }}/ledgers/ledgers.json\n"
                      "          retention-days: 1\n"
                      "          if-no-files-found: ignore\n"
                      "          overwrite: true\n")
    # The one artifact step of a job that may ask for an identity token: the
    # tick's, out of its job (docs/sessions.md, "The session store's run").
    SESSIONS_UPLOAD = ("      - name: Upload what the session store needs\n"
                       "        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''\n"
                       "        continue-on-error: true\n"
                       "        timeout-minutes: 2\n"
                       "        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2\n"
                       "        with:\n"
                       "          name: sessions-input\n"
                       "          path: ${{ runner.temp }}/sessions-input.json\n"
                       "          retention-days: 1\n"
                       "          if-no-files-found: ignore\n"
                       "          overwrite: true\n")
    # The tick's other artifact step: what Plan read of this repository's
    # ledgers and finished runs, for the next tick's Plan (agentlib/kept.py;
    # docs/how-it-works.md, "What Plan cost"). A file Plan wrote itself, out
    # of the job; the next tick fetches it by the API (scripts/plan_kept.py)
    # from a tick.yml run that checks out, every answer checked against its
    # digest. In both forms of the tick.
    PLAN_KEPT_UPLOAD = ("      - name: Keep what Plan read for the next tick\n"
                        "        if: (!cancelled())\n"
                        "        continue-on-error: true\n"
                        "        timeout-minutes: 2\n"
                        "        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2\n"
                        "        with:\n"
                        "          name: plan-kept\n"
                        "          path: ${{ runner.temp }}/plan-kept.json\n"
                        "          retention-days: 1\n"
                        "          if-no-files-found: ignore\n"
                        "          overwrite: true\n")
    PLAN_KEPT_FETCH = ("      - name: Fetch what the last Plan kept\n"
                       "        continue-on-error: true\n"
                       "        timeout-minutes: 2\n"
                       "        env:\n"
                       "          CONTROL_TOKEN: ${{ github.token }}\n"
                       "          READ_TOKEN: ${{ steps.read-token.outputs.token }}\n"
                       '        run: python3 scripts/plan_kept.py fetch "$RUNNER_TEMP/plan-kept-in.json"\n')
    PERMISSION = r"(?m)^      ([a-z-]+): (read|write)$"
    TICK_GRANTS = [("contents", "read"), ("actions", "write"), ("issues", "write")]
    # With the broker, the lead's jobs: the drafted job's file, its pull
    # request and its merge on the owner's yes (docs/lead.md).
    TICK_BROKER_GRANTS = [("contents", "write"), ("pull-requests", "write"), ("actions", "write"), ("issues", "write")]

    def ticket_jobs(self, name, text):
        """The ticket jobs this workflow text has (none in the github-secrets form)."""
        return {job: spec for job, spec in self.TICKET_JOBS.get(name, {}).items() if job in jobs(text)}

    def mirror_jobs(self, name, text):
        """The job of this workflow text that mirrors the status feed: the
        one that runs the mirror's script (none in the github-secrets form)."""
        job = self.MIRROR_JOBS.get(name)
        return {job} if job and "scripts/feed_mirror.py" in code(jobs(text)[job]) else set()

    # Every `permissions:` there may be, with the account broker: per
    # workflow, the workflow's own (None) and each job's, scope by scope.
    # This is the whole allow-list: a job, a scope or an access that is not
    # here fails the tests. `INHERITS` is a job with no block of its own; only
    # the two plain workflows have such jobs, under `contents: read`.
    INHERITS = "no block: the workflow's"
    READ = {"contents": "read"}
    LEDGER = {"contents": "read", "issues": "write"}
    LAST = {"contents": "read", "issues": "write", "actions": "write"}
    TICKET = {"contents": "read", "id-token": "write"}
    GRANTS = {
        "ci.yml": {None: READ, "test": INHERITS, "copy": INHERITS},
        "broker.yml": {None: READ, "test": INHERITS, "publish": {"contents": "read", "packages": "write"}},
        "lead.yml": {None: READ, "test": INHERITS, "publish": {"contents": "read", "packages": "write"}},
        "shell.yml": {None: READ, "test": INHERITS},
        "diagrams.yml": {None: READ, "test": INHERITS},
        "sessions.yml": {None: READ, "test": INHERITS, "publish": {"contents": "read", "packages": "write"}},
        "tick.yml": {None: {}, "tick": {"contents": "write", "pull-requests": "write", "actions": "write", "issues": "write", "id-token": "write"}},
        # The heartbeat: checks out this repository's scripts, starts the
        # tick and itself. Nothing else, in either form.
        "heartbeat.yml": {None: {}, "beat": {"contents": "read", "actions": "write", "id-token": "write"}},
        # The first job of each of these three checks that the planner
        # started the run (scripts/start_check.py): it reads the run ledger
        # (`issues`) and the runs the check asks about (`actions: read`).
        "work.yml": {None: {}, "ledgers": TICKET, "prepare": {"contents": "read", "issues": "read", "actions": "read"}, "ticket": TICKET, "agent": {}, "verify": {**LEDGER, "actions": "read"}, "tests": {}, "review": {**LEDGER, "actions": "read"},
                     "ticketreview": TICKET, "gateticket": TICKET, "gate": {}, "claude": {}, "ledgers_publish": TICKET, "finish": LAST},
        # `wake` starts the tick once the verdict is in (scripts/wake_tick.py).
        "review.yml": {None: {}, "ledgers": TICKET, "review": {"contents": "read", "issues": "write", "actions": "read"}, "gateticket": TICKET, "gate": {}, "ticket": TICKET, "claude": {}, "report": LAST,
                       "wake": {"contents": "read", "actions": "write"}},
        "schedule.yml": {None: {}, "ledgers": TICKET, "prepare": {"contents": "read", "issues": "read", "actions": "read"}, "observe": TICKET, "ticket": TICKET, "model": {},
                         "file": LAST, "keep": TICKET, "scan": {}},
        # VECTOR's desk (docs/desk.md): the prepare job makes the call's page
        # and sees whether another desk run is under way; the finish job
        # writes the call's page and the Reviews ledger, and starts a tick for
        # the call's wrap-up (docs/meetings.md).
        "desk.yml": {None: {}, "prepare": {"contents": "read", "issues": "write", "actions": "read"}, "records": TICKET, "ticket": TICKET, "desk": {},
                     "finish": {**LEDGER, "actions": "write"}},
        "deskview.yml": {None: READ, "test": INHERITS, "publish": {"contents": "read", "packages": "write"}},
        # The session store's run: reads this repository (its files, its
        # ledgers, tick.yml's runs and their kept file), and an identity token
        # for the broker's session routes.
        "sessions-tick.yml": {None: {}, "sessions": {"contents": "read", "issues": "read", "actions": "read", "id-token": "write"}},
        # The sandbox caches (docs/caches.md): the lock files read with the
        # App's read token; the build in the sandbox and the check of its
        # hand-over with nothing; the publish job's identity token for the
        # broker's cache routes.
        "cache.yml": {None: {}, "prepare": {"contents": "read"}, "build": {}, "scan": {}, "publish": TICKET},
        "qa-environment.yml": {None: {}, "publish": {"contents": "read", "packages": "write"}},
    }

    def allowed_grants(self, name, source):
        """The allow-list for one workflow in one form. Without the broker:
        no ticket jobs, and no identity token for the tick's job."""
        allowed = dict(self.GRANTS[name])
        if source != "broker":
            for job in self.TICKET_JOBS.get(name, {}):
                del allowed[job]
            for held in (self.MIRROR_JOBS, self.OBSERVE_JOBS, self.WAKE_JOBS, self.KEEP_JOBS, self.SESSIONS_JOBS, self.READER_JOBS, self.LATE_READER_JOBS):
                if name in held:
                    job = held[name]
                    allowed[job] = {scope: access for scope, access in allowed[job].items() if scope != "id-token"}
            if name in self.MIRROR_JOBS:
                # The lead's jobs (docs/lead.md): without the broker there is
                # no lead, and the tick's job only reads this repository.
                job = self.MIRROR_JOBS[name]
                allowed[job] = {**{scope: access for scope, access in allowed[job].items() if scope != "pull-requests"}, "contents": "read"}
        return allowed

    def check_permissions(self, name, text, source):
        """Every job of this workflow text has exactly the grants on the
        allow-list, the workflow's own are what they must be, and nothing
        about any `permissions:` is in a shape the reader does not know."""
        granted = permissions(text)
        for job in jobs(text):
            granted.setdefault(job, self.INHERITS)
        self.assertEqual(granted, self.allowed_grants(name, source), f"{name} ({source})")
        if name not in PLAIN:
            # Nothing by default, and no job leans on a default.
            self.assertEqual(granted[None], {}, name)
            self.assertNotIn(self.INHERITS, granted.values(), name)

    def both_forms(self):
        """(name, source, text) for every workflow in both forms, whichever is on disk."""
        for name, text in workflows().items():
            for source in ("broker", "github-secrets"):
                yield name, source, account_source.convert(text, name, source)

    def test_every_permissions_block_is_on_the_allow_list(self):
        """In every workflow, at the top and in every job, in both forms:
        the grants are exactly the listed ones. `write-all`, `read-all`, any
        other scalar, any scope that is not listed and any access other
        than the listed one fail here, whatever the other tests look for."""
        self.assertEqual(sorted(self.GRANTS), sorted(workflows()))
        source = own_business().accounts_source
        for name, text in workflows().items():
            self.check_permissions(name, text, source)
        for name, form, text in self.both_forms():
            self.check_permissions(name, text, form)
        # Who holds what, read off the allow-list itself.
        holders = {(name, job) for name, found in self.GRANTS.items() for job, scopes in found.items() if isinstance(scopes, dict) and "id-token" in scopes}
        self.assertEqual(holders, {(name, job) for name, found in self.TICKET_JOBS.items() for job in found} | set(self.MIRROR_JOBS.items())
                         | set(self.OBSERVE_JOBS.items()) | set(self.WAKE_JOBS.items()) | set(self.KEEP_JOBS.items()) | set(self.SESSIONS_JOBS.items())
                         | set(self.READER_JOBS.items()) | set(self.LATE_READER_JOBS.items()))
        for name, found in self.GRANTS.items():
            for job, scopes in found.items():
                if not isinstance(scopes, dict):
                    continue
                self.assertLessEqual(set(scopes.values()), {"read", "write"}, f"{name}: {job}")
                if (name, job) in self.MIRROR_JOBS.items():
                    # The one exception, the tick's job with the broker: a
                    # drafted job's file on its own branch, its pull request,
                    # and the merge on the owner's signed yes (docs/lead.md,
                    # "Jobs: the schedule kind"; docs/security.md). No model
                    # runs there.
                    self.assertLessEqual(set(scopes), {"contents", "issues", "actions", "id-token", "pull-requests"}, f"{name}: {job}")
                    continue
                self.assertNotEqual(scopes.get("contents"), "write", f"{name}: {job}: no job token writes to this repository's contents")
                self.assertLessEqual(set(scopes), {"contents", "issues", "actions", "id-token", "packages"}, f"{name}: {job}")
                if job in self.MODEL_JOBS.get(name, ()):
                    self.assertEqual(scopes, {}, f"{name}: {job}: a model's job has an empty job token")
        self.assertEqual([(name, job) for name, found in self.GRANTS.items() for job, scopes in found.items() if isinstance(scopes, dict) and "packages" in scopes],
                         [("broker.yml", "publish"), ("lead.yml", "publish"), ("sessions.yml", "publish"), ("deskview.yml", "publish"), ("qa-environment.yml", "publish")])

    def test_a_permissions_value_that_is_not_understood_is_refused(self):
        """`permissions: write-all` on any job grants everything, the
        identity token included, without the word `id-token` appearing
        anywhere. So the tests do not look for words: they read every
        `permissions:` and refuse what is not on the allow-list."""
        # (Without their comment lines, so that a block's lines are together.)
        work, tick, ci = (code(workflows()[name]) + "\n" for name in ("work.yml", "tick.yml", "ci.yml"))
        source = own_business().accounts_source
        prepare = "    permissions:\n      contents: read\n      issues: read\n      actions: read\n"
        self.assertEqual(work.count(prepare), 1)
        model = "    permissions: {}\n"
        cases = {
            "write-all on a job": (work, "work.yml", prepare, "    permissions: write-all\n"),
            "read-all on a job": (work, "work.yml", prepare, "    permissions: read-all\n"),
            "write-all on a model's job": (work, "work.yml", model, "    permissions: write-all\n"),
            "read-all on a model's job": (work, "work.yml", model, "    permissions: read-all\n"),
            "write-all for the workflow": (work, "work.yml", "\npermissions: {}\n", "\npermissions: write-all\n"),
            "read-all for the workflow": (tick, "tick.yml", "\npermissions: {}\n", "\npermissions: read-all\n"),
            "write-all for a plain workflow": (ci, "ci.yml", "\npermissions:\n  contents: read\n", "\npermissions: write-all\n"),
            "no permissions for the workflow": (work, "work.yml", "\npermissions: {}\n", "\n"),
            "any other scalar": (work, "work.yml", prepare, "    permissions: all\n"),
            "a scalar with a comment": (work, "work.yml", prepare, "    permissions: write-all  # for now\n"),
            "a quoted scalar": (work, "work.yml", prepare, "    permissions: 'write-all'\n"),
            "null": (work, "work.yml", prepare, "    permissions: null\n"),
            "an empty block": (work, "work.yml", prepare, "    permissions:\n"),
            "a mapping on one line": (work, "work.yml", prepare, "    permissions: {contents: read, id-token: write}\n"),
            "a quoted key": (work, "work.yml", prepare, '    "permissions": write-all\n'),
            "a key with a space": (work, "work.yml", prepare, "    permissions : write-all\n"),
            "another case": (work, "work.yml", prepare, "    Permissions: write-all\n"),
            "an unexpected scope": (work, "work.yml", prepare, prepare + "      packages: write\n"),
            "the identity token for a job that prepares a clone": (work, "work.yml", prepare, prepare + "      id-token: write\n"),
            "an unexpected scope in the tick": (tick, "tick.yml", "      issues: write\n", "      issues: write\n      packages: write\n"),
            "more than the listed access": (work, "work.yml", prepare, "    permissions:\n      contents: write\n      issues: read\n      actions: read\n"),
            "the ledger for a job that only reads it": (work, "work.yml", prepare, "    permissions:\n      contents: read\n      issues: write\n      actions: read\n"),
            "starting workflows for a job that only reads runs": (work, "work.yml", prepare, "    permissions:\n      contents: read\n      issues: read\n      actions: write\n"),
            "less is not the list either": (work, "work.yml", prepare, "    permissions:\n      contents: read\n"),
            "a scope given twice": (work, "work.yml", prepare, prepare + "      issues: write\n"),
            "an access that is not one": (work, "work.yml", prepare, "    permissions:\n      contents: read\n      issues: admin\n      actions: read\n"),
            "a second block in the job": (work, "work.yml", prepare, prepare + "    timeout-minutes: 5\n    permissions: write-all\n"),
            "a second block that is harmless": (work, "work.yml", prepare, prepare + "    timeout-minutes: 5\n" + prepare),
            "a block in a step": (work, "work.yml", "        with:\n          persist-credentials: false\n", "        with:\n          persist-credentials: false\n        permissions: write-all\n"),
            "a job with no block": (work, "work.yml", prepare, ""),
            "a merge key": (work, "work.yml", prepare, "    <<: *everything\n"),
            "an alias": (work, "work.yml", prepare, "    permissions: *everything\n"),
            "an anchor": (work, "work.yml", "\npermissions: {}\n", "\npermissions: &everything {}\n"),
            "a new job with everything": (tick, "tick.yml", "\njobs:\n", "\njobs:\n  extra:\n    runs-on: ubuntu-latest\n    permissions: write-all\n    steps:\n      - run: true\n"),
            "a new job with nothing said": (tick, "tick.yml", "\njobs:\n", "\njobs:\n  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: true\n"),
            "a new job with an allowed-looking block": (tick, "tick.yml", "\njobs:\n", "\njobs:\n  extra:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n    steps:\n      - run: true\n"),
        }
        for label, (text, name, old, new) in cases.items():
            self.assertGreaterEqual(text.count(old), 1, label)
            changed = text.replace(old, new, 1)
            self.assertNotEqual(changed, text, label)
            with self.assertRaises(AssertionError, msg=label):
                self.check_permissions(name, changed, source)
        # What was reported: `write-all` on work.yml's prepare job. No word
        # the older tests looked for is in it, and it is refused.
        reported = work.replace(prepare, "    permissions: write-all\n", 1)
        self.assertNotIn("id-token", code(jobs(reported)["prepare"]))
        with self.assertRaises(PermissionsNotUnderstood):
            permissions(reported)
        # And the files as they are, unchanged, pass.
        for name, text in workflows().items():
            self.check_permissions(name, text, source)

    def test_the_permissions_reader_reads_what_the_workflows_write(self):
        sample = ("name: x\npermissions: {}\n# permissions: write-all\njobs:\n  one:\n    # permissions: write-all\n    permissions:\n      contents: read\n"
                  "      # id-token: write\n\n      issues: none\n    steps:\n      - run: true\n  two:\n    permissions: {}\n  three:\n    steps: []\n")
        self.assertEqual(permissions(sample), {None: {}, "one": {"contents": "read", "issues": "none"}, "two": {}})
        self.assertEqual(permissions("name: x\njobs:\n  one:\n    steps: []\n"), {})
        for broken in ("permissions: write-all\n", "permissions:\njobs:\n", "jobs:\n  one:\n    permissions:\n    steps: []\n", "jobs:\npermissions: {}\n",
                       "jobs:\n  one:\n      permissions: {}\n", "permissions: {}\npermissions: {}\n", "permissions:\n  contents: read\n    issues: read\n",
                       "permissions:\n  contents: Read\n", "permissions:\n  - contents\n", "env:\n  permissions: {}\n", "x: &a 1\n", "x:\n  <<: {}\n"):
            with self.assertRaises(PermissionsNotUnderstood, msg=broken):
                permissions(broken)

    def test_default_permissions_are_empty_and_grants_are_small(self):
        for name, text in workflows().items():
            if name in PLAIN:
                continue
            self.assertRegex(text, r"(?m)^permissions: \{\}$", name)
            tickets = self.ticket_jobs(name, text)
            mirrors = self.mirror_jobs(name, text)
            for job, body in jobs(text).items():
                where = f"{name}: job {job}"
                granted = set(re.findall(r"(?m)^      ([a-z-]+): (?:read|write)$", body))
                if job in self.MODEL_JOBS.get(name, ()):
                    # A model's job: an empty job token. Never an identity token.
                    self.assertEqual(granted, set(), where)
                    self.assertRegex(body, r"(?m)^    permissions: \{\}$", where)
                    self.assertNotIn("id-token", code(body), where)
                elif job in tickets:
                    self.assertEqual(set(re.findall(self.PERMISSION, body)), {("contents", "read"), ("id-token", "write")}, where)
                elif job in mirrors:
                    # The tick's job, with the broker: exactly what it had
                    # before, and the identity token its mirror step shows
                    # the broker. `check_mirror_job` holds the rest.
                    self.assertEqual(re.findall(self.PERMISSION, body), self.TICK_BROKER_GRANTS + [("id-token", "write")], where)
                elif self.OBSERVE_JOBS.get(name) == job or self.KEEP_JOBS.get(name) == job or self.READER_JOBS.get(name) == job or self.LATE_READER_JOBS.get(name) == job:
                    # A doctor's observe job: its checkout, and in the
                    # broker form the identity token for the lab's numbers.
                    expected = [("contents", "read")] + ([("id-token", "write")] if own_business().accounts_source == "broker" else [])
                    self.assertEqual(re.findall(self.PERMISSION, body), expected, where)
                elif self.SESSIONS_JOBS.get(name) == job:
                    # The session store's run: reading only, and in the broker
                    # form the identity token for the session step's routes.
                    expected = [("contents", "read"), ("issues", "read"), ("actions", "read")] + (
                        [("id-token", "write")] if own_business().accounts_source == "broker" else [])
                    self.assertEqual(re.findall(self.PERMISSION, body), expected, where)
                elif self.WAKE_JOBS.get(name) == job:
                    # The heartbeat: its checkout, its two workflows, and in
                    # the broker form the identity token for the one bit.
                    expected = [("contents", "read"), ("actions", "write")] + ([("id-token", "write")] if own_business().accounts_source == "broker" else [])
                    self.assertEqual(re.findall(self.PERMISSION, body), expected, where)
                elif (name, job) == ("qa-environment.yml", "publish"):
                    self.assertEqual(set(re.findall(self.PERMISSION, body)), {("contents", "read"), ("packages", "write")}, where)
                else:
                    self.assertLessEqual(granted, {"contents", "actions", "issues"}, where)
                    self.assertNotIn("id-token", code(body), f"{where}: only a ticket job and the tick's job may ask for an identity token")
            # Only the tick's job, with the broker (the lead's jobs), writes
            # this repository's contents.
            self.assertNotRegex(text.replace(account_source.LEAD_WRITE_PERMISSION, ""), r"(?m)^      contents: write$", name)
            self.assertNotRegex(text, r"(?m)^      id-token: read$", name)

    def test_exactly_the_ticket_jobs_and_the_ticks_job_may_ask_for_an_identity_token(self):
        """With the broker: the four ticket jobs and the tick's one job, and
        no other job of any workflow. Never a job that runs a model, never
        one that handles a target repository's files. Without the broker:
        no job at all."""
        source = own_business().accounts_source
        # Read from every `permissions:` (the strict reader refuses a value
        # that could grant it without naming it), and by the word as well.
        granted = {(name, job) for name, text in workflows().items() for job, scopes in permissions(text).items() if "id-token" in scopes}
        holders = {(name, job) for name, text in workflows().items() for job, body in jobs(text).items() if "id-token" in code(body)}
        allowed = ({(name, job) for name, found in self.TICKET_JOBS.items() for job in found} | set(self.MIRROR_JOBS.items())
                   | set(self.OBSERVE_JOBS.items()) | set(self.WAKE_JOBS.items()) | set(self.KEEP_JOBS.items()) | set(self.SESSIONS_JOBS.items())
                   | set(self.READER_JOBS.items()) | set(self.LATE_READER_JOBS.items()))
        self.assertEqual(holders, allowed if source == "broker" else set())
        self.assertEqual(granted, holders)
        # 12: the keeper's job, and the gates' tickets (agents #408), one in each review workflow, joined the nine.
        # 13: the session store's run, the tick's old session step in a workflow of its own.
        # 14: the sandbox caches' publish job (docs/caches.md).
        # 17: the `ledgers` job of each work, review and schedule run (EXAMPLE-732, slice 4).
        # 18: a work run's `ledgers_publish` job, the same just before publish (EXAMPLE-1276).
        self.assertEqual(len(allowed), 18, "a new job that may ask for an identity token must be added to this test's count on purpose")
        for name, text in workflows().items():
            self.assertEqual(code(text).count("id-token"), len([1 for held in holders if held[0] == name]), f"{name}: nowhere else, not at the top level either")
        # None of them runs a model: the two lists never meet.
        models = {(name, job) for name, found in self.MODEL_JOBS.items() for job in found}
        self.assertEqual(allowed & models, set())
        self.assertNotIn("tick.yml", self.MODEL_JOBS)
        self.assertNotIn("tick.yml", self.TICKET_JOBS)
        # And none handles a target repository's files. In an agent run those
        # are in the prepare, agent, verify and finish jobs (the clone, the
        # bundle); in a review, a schedule and the tick nothing is ever
        # cloned or unpacked (the checks below, per job, hold each to that).
        for name, job in sorted(allowed):
            body = code(jobs(workflows()[name]).get(job, "")) if source == "broker" else ""
            if (name, job) in self.MIRROR_JOBS.items() and source == "broker":
                # The one artifact such a job touches: the tick uploads the file
                # it wrote itself for the session store's run, and nothing comes
                # back in (`check_mirror_job` holds the step whole).
                self.assertEqual(body.count(self.SESSIONS_UPLOAD), 1, f"{name}: job {job}")
                self.assertEqual(body.count(self.PLAN_KEPT_UPLOAD), 1, f"{name}: job {job}")
                body = body.replace(self.SESSIONS_UPLOAD, "").replace(self.PLAN_KEPT_UPLOAD, "")
            if (name, job) in set(self.READER_JOBS.items()) | set(self.LATE_READER_JOBS.items()) and source == "broker":
                # The one artifact a `ledgers` job touches: the file it wrote itself,
                # handed to its own run's first job by id and hash; nothing comes in.
                # (The job's last step: its text ends with the job.)
                self.assertEqual(body.count(self.LEDGERS_UPLOAD.rstrip("\n")), 1, f"{name}: job {job}")
                body = body.replace(self.LEDGERS_UPLOAD.rstrip("\n"), "")
            if (name, job) == ("cache.yml", "publish") and source == "broker":
                # The one artifact it touches: the store the scan job checked,
                # fetched by that job's id and held to its hash; it sends the
                # bytes and never unpacks them (scripts/sandbox_cache.py `publish`).
                self.assertEqual(body.count(self.CACHE_FETCH), 1, f"{name}: job {job}")
                self.assertEqual(body.count(self.CACHE_CHECK), 1, f"{name}: job {job}")
                body = body.replace(self.CACHE_FETCH, "").replace(self.CACHE_CHECK, "")
            for handles in ("download-artifact", "upload-artifact", "git clone", "git fetch", "git init", "tar -x", "repository:", "work.py", "sha256sum"):
                self.assertNotIn(handles, body, f"{name}: job {job}: {handles}")

    def test_nothing_is_installed_in_a_job_that_can_ask_for_an_identity_token(self):
        """No package manager and no package's install script runs on such a
        machine. The runner check is the one script that can install (time
        zone data, with sudo): these jobs run it only in a mode that looks
        and never installs, and their own steps name no installer. Checked
        in the broker form of every workflow, whichever form is on disk."""
        modes = {"ledgers": " --check-only", "ledgers_publish": " --check-only", "ticket": " --check-only", "ticketreview": " --check-only", "gateticket": " --check-only", "tick": " --no-install", "observe": " --check-only", "records": " --check-only",
                 "keep": " --check-only", "sessions": " --no-install", "publish": " --check-only"}
        # The heartbeat's job runs the runner check not at all: it runs one
        # script of the standard library (check_heartbeat_job holds it).
        no_check = {("heartbeat.yml", "beat")}
        seen = 0
        for name, form, text in self.both_forms():
            for job, scopes in permissions(text).items():
                if job is None or "id-token" not in scopes:
                    continue
                seen += 1
                self.assertEqual(form, "broker")
                body = code(jobs(text)[job])
                self.assertEqual(re.findall(r"ensure-runner\.sh([^\n]*)", body), [] if (name, job) in no_check else [modes[job]], f"{name}: job {job}")
                for installer in ("apt-get", "apt ", "sudo", "pip ", "pip3", "npm ", "npx ", "curl ", "wget ", "dpkg", "setup-python", "setup-node"):
                    self.assertNotIn(installer, body, f"{name}: job {job}: {installer}")
        self.assertEqual(seen, 18)  # with the keeper's job, the gates' ticket jobs (agents #408), the session store's run, the caches' publish job, the ledgers jobs and a work run's ledgers_publish job
        # The script's two modes that install nothing are tested by running
        # it (tests/test_account_token.py). The tick's job uses its mode in
        # both forms: it holds the App's key in both.
        for name, form, text in self.both_forms():
            if name in self.MIRROR_JOBS:
                self.assertIn("        run: bash scripts/ensure-runner.sh --no-install\n", text, form)
                self.assertEqual(text.count("ensure-runner.sh"), 1, form)

    # The workflows a run of which can be started with a workflow's own token
    # (the tick's, a hand-over's, the heartbeat's): {file: (its first job,
    # what the start check is called with)}.
    STARTED = {"work.yml": ("prepare", "work"), "review.yml": ("review", "review --record-hand"), "schedule.yml": ("prepare", "schedule")}

    def check_started_workflow(self, name, text, where):
        """A run started by a workflow's own token proves, before anything
        else, that the planner decided it. The check is the first step after
        the checkout of the first job; that job waits for nothing; and no
        other job of the run does anything unless the check passed."""
        first, arguments = self.STARTED[name]
        found = jobs(text)
        # The run's `ledgers` job comes first (EXAMPLE-732, slice 4): identity only, it
        # reads the ledgers the start check needs and hands the first job one file,
        # by id and hash. It decides nothing and holds no GitHub token; the start
        # check still decides before anything of value happens.
        reader = self.READER_JOBS[name]
        self.assertEqual(list(found)[:2], [reader, first], f"{where}: the ledgers job, then the first job")
        body = code(found[first])
        self.assertRegex(body, rf"(?m)^    needs: {reader}$", f"{where}: the first job waits for the ledgers job only")
        # Work and review need the App to reach their target repository: a
        # business with none (AGENT_APP `none`) skips the first job, and so
        # the run (tests/test_no_app.py). A scheduled job runs without one.
        no_app = " && vars\\.AGENT_APP != 'none'" if name in ("work.yml", "review.yml") else ""
        self.assertRegex(body, rf"(?m)^    if: \$\{{\{{ !cancelled\(\) && vars\.AGENTS_ENABLED == 'true'{no_app} \}}\}}$", f"{where}: whatever became of the ledgers job")
        steps = self.steps(body)[1:]
        self.assertEqual(steps[0].rstrip("\n").split("\n")[:1], ["name: Check out this repository"], where)
        self.assertEqual(re.findall(r"(?m)^          ([a-z-]+): (.*)$", steps[0]), [("persist-credentials", "false")], f"{where}: this repository, and the token is not kept")
        # Then the hand-over, whole: the ledgers job's artifact by its id, after it
        # succeeded, held to its hash; never a failed run.
        self.assertEqual(steps[1].rstrip("\n").split("\n"), [
            "name: Take the ledgers from this run's ledgers job",
            "        if: needs.ledgers.result == 'success' && needs.ledgers.outputs.out_id != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 2",
            "        uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2",
            "        with:",
            "          artifact-ids: ${{ needs.ledgers.outputs.out_id }}",
            "          path: ${{ runner.temp }}/ledgers",
        ], f"{where}: the hand-over")
        self.assertEqual(steps[2].rstrip("\n").split("\n"), [
            "name: Check them against the ledgers job's hash",
            "        if: needs.ledgers.result == 'success' && needs.ledgers.outputs.out_id != ''",
            "        continue-on-error: true",
            "        env:",
            "          EXPECTED_SHA256: ${{ needs.ledgers.outputs.out_sha256 }}",
            "        run: |",
            "          set -euo pipefail",
            '          echo "${EXPECTED_SHA256}  $RUNNER_TEMP/ledgers/ledgers.json" | sha256sum -c -',
            '          mv "$RUNNER_TEMP/ledgers/ledgers.json" "$RUNNER_TEMP/ledgers.json"',
        ], f"{where}: the hash check")
        self.assertEqual(steps[3].rstrip("\n").split("\n"), [
            "name: Check that the planner started this run",
            "        id: start",
            "        env:",
            "          LEDGERS_FILE: ${{ runner.temp }}/ledgers.json",
            "          CONTROL_TOKEN: ${{ github.token }}",
            "          START_INPUTS: ${{ toJSON(inputs) }}",
            f"        run: python3 scripts/start_check.py {arguments}",
        ], f"{where}: the start check, whole: every input, this workflow's own token, the ledgers' file, and nothing else")
        # Nothing of value comes before it: no installer, no App token, no secret, no other script.
        before = "\n      - ".join(steps[:3])
        for early in ("ensure-runner", "create-github-app-token", "secrets.", "python3", "GH_TOKEN"):
            self.assertNotIn(early, before, f"{where}: {early} before the start check")
        self.assertEqual(before.count("download-artifact"), 1, f"{where}: the ledgers' hand-over, and no other download, before the start check")
        after = "\n      - ".join(steps[4:])
        self.assertIn("ensure-runner.sh", after, where)
        self.assertIn("create-github-app-token", after, where)
        # Once, here, and nowhere else; the nonce reaches it with the other inputs and no other way.
        plain = code(text)
        self.assertEqual(plain.count("start_check.py"), 1, where)
        self.assertEqual(plain.count("toJSON(inputs)"), 1, where)
        self.assertNotIn("inputs.nonce", plain, where)
        # review.yml too since its verdict is written by the `report` job,
        # which runs "always" (agents #408): through the check's output.
        self.assertEqual(plain.count("steps.start.outputs.start"), 1, where)
        # Every other job runs only if the check passed: through a job that
        # needs the first job's success, or, for the jobs that otherwise run
        # "always", through the check's own output.
        gate = f"needs.{first}.outputs.start != ''"
        # The ledgers job runs before the check by design: it reads, decides
        # nothing, and hands its file to the first job alone, which checks.
        passed = {first, reader}
        for _ in range(len(found)):
            for job, job_body in found.items():
                condition = (re.findall(r"(?m)^    if: (.*)$", code(job_body)) or [""])[0]
                if name == "work.yml" and job == "agent" and "||" in condition:
                    suffix = account_source._suffix("ticket", review_only=True)
                    self.assertTrue(condition.endswith(suffix), where)
                    condition = condition[:-len(suffix)]
                self.assertNotIn("||", condition, f"{where}: job {job}: a condition with an `or` is not read here")
                parts = [part.strip() for part in condition.split("&&")]
                if gate in parts or any(f"needs.{other}.result == 'success'" in parts for other in passed):
                    passed.add(job)
        self.assertEqual(passed, set(found), f"{where}: jobs that would run after a refused start: {sorted(set(found) - passed)}")
        if name != "review.yml":
            self.assertRegex(body, r"(?m)^    outputs:\n(?:      #.*\n)*      start: \$\{\{ steps\.start\.outputs\.start \}\}$", where)
            last = {"work.yml": "finish", "schedule.yml": "file"}[name]
            self.assertRegex(code(found[last]), rf"(?m)^    if: always\(\) && vars\.AGENTS_ENABLED == 'true' && {re.escape(gate)}$", f"{where}: the job that otherwise always runs")
            self.assertIn(first, re.search(r"(?m)^    needs: (.*)$", code(found[last])).group(1), where)

    # A workflow that runs a model but that the planner never starts: VECTOR's
    # desk (docs/desk.md), started by a person in allowed_actors. Its prepare
    # job refuses a run that a workflow's own token started, so no tick, no
    # hand-over and no other run can start one; nothing in scripts/ dispatches it.
    HAND_ONLY = {"desk.yml"}

    def test_a_hand_only_workflow_refuses_a_workflows_own_token(self):
        prepare = read(os.path.join(ROOT, "scripts", "desk_prepare.py"))
        self.assertIn('if ACTIONS_BOT in (runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR")):', prepare)
        self.assertIn("runtime.require_actor(cfg)", prepare)
        for name in os.listdir(os.path.join(ROOT, "scripts")):
            if name.endswith(".py"):
                self.assertNotRegex(read(os.path.join(ROOT, "scripts", name)), r'dispatch\([^\n]*"desk\.yml"', name)
        first = list(jobs(workflows()["desk.yml"]))[0]
        self.assertEqual(first, "prepare")
        self.assertIn("python3 scripts/desk_prepare.py", code(jobs(workflows()["desk.yml"])["prepare"]))

    def test_the_first_thing_a_started_run_does_is_check_that_the_planner_started_it(self):
        self.assertEqual(sorted(self.STARTED), sorted(set(self.MODEL_JOBS) - self.HAND_ONLY), "the workflows that run a model are the ones a start is checked for")
        for name, form, text in self.both_forms():
            if name in self.STARTED:
                self.check_started_workflow(name, text, f"{name} ({form})")
        # The tick and the heartbeat are not started that way: the tick is the planner, and the heartbeat starts only the tick.
        for name in ("tick.yml", "heartbeat.yml", "ci.yml", "broker.yml", "lead.yml", "shell.yml"):
            self.assertNotIn("start_check.py", workflows()[name], name)
        # A version without the check, or with a way round it, is refused.
        work = workflows()["work.yml"]
        step = work.split("      - name: Check that the planner started this run\n", 1)[1].split("\n\n", 1)[0]
        loosened = {
            "no check": work.replace("      - name: Check that the planner started this run\n" + step + "\n\n", "", 1),
            "the check after the runner is set up": work.replace("      - name: Check that the planner started this run\n" + step + "\n\n", "", 1).replace(
                "      - name: Preflight\n", "      - name: Check that the planner started this run\n" + step + "\n\n      - name: Preflight\n", 1),
            "only some inputs": work.replace("START_INPUTS: ${{ toJSON(inputs) }}", "START_INPUTS: ${{ inputs.repo }}", 1),
            "a check that cannot fail the job": work.replace("        id: start\n", "        id: start\n        continue-on-error: true\n", 1),
            "the last job runs whatever the check said": work.replace(" && needs.prepare.outputs.start != ''", "", 1),
            "the last job runs if the check said anything OR always": work.replace("&& needs.prepare.outputs.start != ''", "|| needs.prepare.outputs.start != ''", 1),
            "a ticket without the first job": work.replace("vars.AGENTS_ENABLED == 'true' && needs.prepare.result == 'success' && needs.prepare.outputs.status == 'ready' && needs.prepare.outputs.in_id != '' && needs.prepare.outputs.review_only != 'true'\n",
                                                           "vars.AGENTS_ENABLED == 'true'\n", 1),
            "a second way to start checking": work.replace("        run: python3 scripts/work.py preflight\n", "        run: python3 scripts/work.py preflight && python3 scripts/start_check.py work\n", 1),
        }
        for label, changed in loosened.items():
            self.assertNotEqual(changed, work, label)
            with self.assertRaises(AssertionError, msg=label):
                self.check_started_workflow("work.yml", changed, label)

    def test_whoever_starts_a_run_for_the_planner_writes_its_line_first(self):
        """Every dispatch of work.yml, review.yml and schedule.yml in the
        scripts carries a nonce, and its ledger line is written by the same
        function, before it (tests/test_starts.py runs them)."""
        folder = os.path.join(ROOT, "scripts")
        act_text, work_text = read(os.path.join(folder, "act.py")), read(os.path.join(folder, "work.py"))
        self.assertEqual(re.findall(r'\.dispatch\([^\n]*"(work|review|schedule)\.yml", self\.ref, ([^\n]*)\)', act_text),
                         # A work run's dispatch asks GitHub for the run's id, for its `dispatched` line (the ladder's trail).
                         [("work", '{**inputs, "nonce": nonce}, details=True'), ("review", '{**inputs, "nonce": nonce}'), ("schedule", '{**inputs, "nonce": nonce}')])
        self.assertEqual(act_text.count("nonce = starts.new_nonce()"), 3)
        for kind in ("work", "review", "schedule"):
            written = act_text.index(f'"{kind}", nonce, inputs')
            self.assertLess(written, act_text.index(f'"{kind}.yml", self.ref'), f"{kind}: the line is written before the dispatch")
        self.assertEqual(re.findall(r'\.dispatch\([^\n]*"work\.yml"[^\n]*', work_text), ['.dispatch(org, cfg.control_repo, "work.yml", env("GITHUB_REF_NAME", "main"), next_inputs)'])
        self.assertIn('return candidate, {**next_inputs, "nonce": nonce}', work_text)
        self.assertEqual(len(re.findall(r"\.dispatch\(", act_text + work_text)), 4, "a new dispatch needs its line, and is added here on purpose")

    # The fleet's clock: {workflow file, job}. It starts the tick, and itself.
    HEARTBEAT = ("heartbeat.yml", "beat")

    def check_heartbeat_job(self, text, where):
        """The heartbeat: one small job. It holds this workflow's own token
        with `actions: write` and `contents: read`, and an identity token it
        shows the account broker to ask one bit (did Plane ring the bell,
        the early tick), and nothing else: no environment (so no App key and
        no secret), no model, nothing of a target repository and nothing
        from another job.
        It runs on the timer pool the repository variable names and on
        nothing else, and it runs one script of this repository."""
        wake = {"id-token": "write"} if account_source.WAKE_PERMISSION in text else {}
        self.assertEqual(permissions(text), {None: {}, "beat": {"contents": "read", "actions": "write", **wake}}, where)
        self.assertEqual(sorted(jobs(text)), ["beat"], where)
        plain = code(text)
        body = code(jobs(text)["beat"])
        self.assertRegex(plain, r"(?m)^run-name: heartbeat$", where)
        self.assertRegex(plain, r"(?m)^concurrency:\n  group: agents-heartbeat\n  cancel-in-progress: false$", where)
        self.assertNotIn("queue:", plain, f"{where}: one run waiting at most, GitHub's default")
        self.assertEqual(triggers(text), ["schedule", "workflow_dispatch"], where)
        self.assertEqual(re.findall(r"cron: (.*)", plain), ['"43 * * * *"'], f"{where}: the restarter, hourly, off the hour")
        self.assertNotIn("inputs", plain, f"{where}: a beat is started with nothing")
        # The kill switch and the pool, in the one condition; the pool and nothing else to run on.
        self.assertRegex(body, r"(?m)^    if: vars\.AGENTS_ENABLED == 'true' && vars\.AGENT_TIMER != ''$", where)
        self.assertRegex(body, r"(?m)^    runs-on: \$\{\{ vars\.AGENT_TIMER \}\}$", where)
        self.assertEqual(set(re.findall(r"vars\.([A-Z0-9_]+)", plain)), {"AGENTS_ENABLED", "AGENT_TIMER", "AGENT_BROKER_URL", "AGENT_BROKER_WAKE_URL"}, where)
        self.assertNotIn("ubuntu-latest", plain, where)
        self.assertNotIn("||", plain, where)
        # Longer than the longest interval business.yml may set.
        timeout = int(re.search(r"(?m)^    timeout-minutes: ([0-9]+)$", body).group(1))
        low, high = config.LIMIT_RANGES["tick_minutes"]
        self.assertEqual((low, high, config.LIMIT_DEFAULTS["tick_minutes"]), (2, 30, 10))
        self.assertGreaterEqual(timeout, high + 5, where)
        # And room to wait out a GitHub rate limit (at most an hour) before starting the next beat (2 Dec 2026).
        self.assertLessEqual(timeout, high + 60, where)
        for banned in ("environment", "secrets", "needs:", "outputs:", "CLAUDE", "claude", "AGENT_APP", "REVIEW_GATEWAY_KEY", "AGENT_LANE",
                       "create-github-app-token", "download-artifact", "upload-artifact", "GH_TOKEN", "WRITE_TOKEN", "git clone", "git fetch", "tar ", "repository:",
                       "ref:", "apt-get", "sudo", "pip ", "npm ", "curl ", "wget ", "docker", "work.py", "review.py", "schedule.py", "plan.py", "act.py", "status.py",
                       "feed_mirror.py", "account_ticket.py", "account_token.py", "ensure-runner", "RUNNER_TEMP", "cache"):
            self.assertNotIn(banned, plain, f"{where}: {banned}")
        self.assertEqual(plain.count("github.token"), 1, where)
        steps = self.steps(body)[1:]
        self.assertEqual([step.rstrip("\n").split("\n") for step in steps], [
            ["name: Check out this repository's scripts",
             "        uses: actions/checkout@" + re.search(r"actions/checkout@([0-9a-f]{40})", workflows()["tick.yml"]).group(1) + " # v7.0.1",
             "        with:",
             "          persist-credentials: false",
             "          sparse-checkout: scripts"],
            ["name: Start the tick, wait, start the next beat",
             "        env:",
             "          CONTROL_TOKEN: ${{ github.token }}",
             "          AGENT_TIMER: ${{ vars.AGENT_TIMER }}",
             "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
             "          AGENT_BROKER_WAKE_URL: ${{ vars.AGENT_BROKER_WAKE_URL }}",
             "        run: python3 scripts/heartbeat.py"],
        ], f"{where}: the whole job, step by step: a new step or another script is added here on purpose")
        self.assertEqual(run_scripts(body.split("    steps:\n", 1)[1]), ["python3 scripts/heartbeat.py"], where)
        self.assertIn("    env:\n      AGENTS_ENABLED: ${{ vars.AGENTS_ENABLED }}\n", body, where)

    def test_the_heartbeat_holds_a_job_token_and_nothing_else(self):
        name, job = self.HEARTBEAT
        text = workflows()[name]
        self.check_heartbeat_job(text, name)
        # With the broker it asks it one bit (the early tick); with
        # github-secrets there is no broker and no identity token at all.
        self.assertEqual(account_source.form(text, name), own_business().accounts_source)
        for source in ("broker", "github-secrets"):
            other = account_source.convert(text, name, source)
            self.check_heartbeat_job(other, f"{name} as {source}")
            self.assertEqual(("id-token" in other), source == "broker", source)
            self.assertEqual(account_source.convert(other, name, account_source.form(text, name)), text, "both ways without loss")
        self.assertNotIn(name, account_source.SPECS)
        self.assertNotIn(name, account_source.MIRROR)
        self.assertNotIn(name, self.MODEL_JOBS)
        self.assertNotIn(name, self.TICKET_JOBS)
        self.assertNotIn(name, self.MIRROR_JOBS)
        # A looser heartbeat is refused.
        loosened = {
            "the lane as a fallback": text.replace("runs-on: ${{ vars.AGENT_TIMER }}", "runs-on: ${{ vars.AGENT_TIMER || vars.AGENT_LANE }}", 1),
            "a hosted runner as a fallback": text.replace("runs-on: ${{ vars.AGENT_TIMER }}", "runs-on: ${{ vars.AGENT_TIMER || 'ubuntu-latest' }}", 1),
            "the lane itself": text.replace("runs-on: ${{ vars.AGENT_TIMER }}", "runs-on: ${{ vars.AGENT_LANE }}", 1),
            "no pool, no condition": text.replace(" && vars.AGENT_TIMER != ''", "", 1),
            "the App's environment": text.replace("    timeout-minutes: 75\n", "    timeout-minutes: 75\n    environment: agents\n", 1),
            "a broader token": text.replace("      actions: write\n", "      actions: write\n      pull-requests: write\n", 1),
            "the ledger": text.replace("      actions: write\n", "      actions: write\n      issues: write\n", 1),
            "everything": text.replace("    permissions:\n", "    permissions: write-all\n", 1),
            "a full checkout with the token kept": text.replace("          persist-credentials: false\n          sparse-checkout: scripts\n", "", 1),
            "another script": text.replace("        run: python3 scripts/heartbeat.py\n", "        run: python3 scripts/act.py\n", 1),
            "a third step": text + "\n      - name: More\n        run: python3 scripts/plan.py --check\n",
            "runs that cancel each other": text.replace("  group: agents-heartbeat\n  cancel-in-progress: false", "  group: agents-heartbeat\n  cancel-in-progress: true", 1),
            "no kill switch": text.replace("if: vars.AGENTS_ENABLED == 'true' && ", "if: ", 1),
            "a time limit under the interval": text.replace("timeout-minutes: 75", "timeout-minutes: 30", 1),
            "an input": text.replace("  workflow_dispatch:\n", "  workflow_dispatch:\n    inputs:\n      ref:\n        type: string\n", 1),
        }
        for label, changed in loosened.items():
            self.assertNotEqual(changed, text, label)
            with self.assertRaises(AssertionError, msg=label):
                self.check_heartbeat_job(changed, label)

    def test_each_script_that_starts_workflows_runs_in_its_own_job(self):
        """Which script may run in which job. Starting a workflow takes a
        job token with `actions: write`; the scripts that do it, and the
        jobs they run in, are these and no others."""
        folder = os.path.join(ROOT, "scripts")
        dispatching = sorted(name for name in os.listdir(folder) if name.endswith(".py") and re.search(r"\.dispatch\(", read(os.path.join(folder, name))))
        self.assertEqual(dispatching, ["act.py", "heartbeat.py", "session_tick.py", "wake_tick.py", "work.py"])
        # The tick's last step (`session_tick.py --ring`) starts the session
        # store's run and nothing else, with one input: the tick's own run id.
        ringer = read(os.path.join(folder, "session_tick.py"))
        self.assertEqual(re.findall(r"gh\.dispatch\(([^)]*)\)", ringer),
                         ['cfg.org, cfg.control_repo, SESSIONS_WORKFLOW, ref, {"tick": run_id}'])
        self.assertIn('SESSIONS_WORKFLOW = "sessions-tick.yml"\n', ringer)
        self.assertEqual(ringer.count(".dispatch("), 1, "one dispatch, of the session store's run")
        # The tick's wake (scripts/wake_tick.py) starts the tick and nothing
        # else, with one input from its fixed list, and runs in the two jobs
        # that end a review and a run.
        waker = read(os.path.join(folder, "wake_tick.py"))
        self.assertEqual(re.findall(r"gh\.dispatch\(([^)]*)\)", waker), ['owner, repo, TICK, ref, {"by": by}'])
        self.assertIn('TICK = "tick.yml"\nREASONS = ("review", "work")\n', waker)
        self.assertIn("if len(argv) != 2 or argv[1] not in REASONS:", waker)
        for other in ("work.yml", "review.yml", "schedule.yml", "heartbeat.yml"):
            self.assertNotIn(other, waker.split('"""', 2)[2], f"wake_tick.py never names {other}")
        for banned in ("issues", "comment(", "create_issue", "update_issue", "add_labels", "merge(", "subprocess", "os.system", "eval(", "exec(", "urllib"):
            self.assertNotIn(banned, waker.split('"""', 2)[2], banned)
        heartbeat = read(os.path.join(folder, "heartbeat.py"))
        # The heartbeat starts two workflows, by their fixed names, with one
        # fixed input and none: nothing it read anywhere goes into a dispatch.
        # The tick's one input is one of two fixed words (heartbeat.BYS): a beat, or the doorbell's early tick.
        self.assertEqual(re.findall(r"gh\.dispatch\(([^)]*)\)", heartbeat), ['owner, repo, TICK, ref, {"by": by if by in BYS else BY}', "owner, repo, HEARTBEAT, ref, {}"])
        self.assertIn('BYS = ("heartbeat", "bell")', heartbeat)
        self.assertIn('TICK = "tick.yml"\nHEARTBEAT = "heartbeat.yml"\n', heartbeat)
        self.assertIn('BY = "heartbeat"\n', heartbeat)
        for other in ("work.yml", "review.yml", "schedule.yml"):
            self.assertNotIn(other, heartbeat.split('"""', 2)[2], f"heartbeat.py never names {other}")
        for banned in ("issues", "comment(", "create_issue", "update_issue", "add_labels", "merge(", "subprocess", "os.system", "eval(", "exec(", "urllib"):
            self.assertNotIn(banned, heartbeat.split('"""', 2)[2], banned)
        # The tick takes what the heartbeat sends, `by`, and one input a
        # person gives a business's own proof act (tests/test_tick_no_app.py).
        tick = workflows()["tick.yml"]
        self.assertEqual(re.findall(r"(?m)^    inputs:\n((?:      .*\n)+)", code(tick) + "\n"),
                         ['      by:\n        description: "Who started this tick (the heartbeat, or a review or run that ended, sets it; leave it empty)"\n'
                          '        required: false\n        default: ""\n        type: string\n'
                          '      act_proof:\n        description: "yes: ask for the business\'s proof act (only where scripts/act_proof.py exists)"\n'
                          '        required: false\n        default: ""\n        type: string\n'])
        # Where each of these scripts is run: per workflow, per job.
        where = {}
        for name, text in workflows().items():
            for job, body in jobs(text).items():
                for script in ("heartbeat.py", "act.py", "plan.py", "status.py", "feed_mirror.py", "lead_tick.py", "tickets_tick.py", "account_ticket.py",
                               "wake_tick.py"):
                    if re.search(rf"scripts/{re.escape(script)}\b", code(body)):
                        where.setdefault(script, set()).add((name, job))
        source = own_business().accounts_source
        self.assertEqual(where["heartbeat.py"], {self.HEARTBEAT})
        self.assertEqual(where["wake_tick.py"], {("review.yml", "wake"), ("work.yml", "finish")})
        self.assertEqual(run_scripts(code(jobs(workflows()["review.yml"])["wake"]).split("    steps:\n", 1)[1]), ["python3 scripts/wake_tick.py review"])
        for script in ("act.py", "plan.py", "status.py"):
            self.assertEqual(where[script], {("tick.yml", "tick")}, script)
        self.assertEqual(where.get("feed_mirror.py", set()), {("tick.yml", "tick")} if source == "broker" else set())
        self.assertEqual(where.get("lead_tick.py", set()), {("tick.yml", "tick")} if source == "broker" else set())
        self.assertEqual(where.get("tickets_tick.py", set()), {("tick.yml", "tick")} if source == "broker" else set())
        self.assertEqual(where.get("account_ticket.py", set()), {(name, job) for name, found in self.TICKET_JOBS.items() for job in found} if source == "broker" else set())
        # And the beat's job runs nothing else (`check_heartbeat_job` pins its steps).
        self.assertEqual(run_scripts(code(jobs(workflows()[self.HEARTBEAT[0]])[self.HEARTBEAT[1]]).split("    steps:\n", 1)[1]), ["python3 scripts/heartbeat.py"])

    def test_only_four_scripts_ask_for_an_identity_token(self):
        """The ticket job's step, the tick's mirror step, its session store step, the tick's two
        steps for the lead (one script) and its two for the trackers (one script).
        Each asks for a token made out to the broker's own address, and for
        nothing else."""
        folder = os.path.join(ROOT, "scripts")
        # Every Python file under scripts/, the library (scripts/agentlib) included.
        sources = {}
        own = account_source.own_files(ROOT)   # a business's own scripts (.engine-business): its responsibility
        for directory, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if name.endswith((".py", ".sh")):
                    path = os.path.join(directory, name)
                    if os.path.relpath(path, ROOT).replace(os.sep, "/") in own:
                        continue
                    sources[os.path.relpath(path, folder).replace(os.sep, "/")] = read(path)
        self.assertIn("agentlib/brokerclient.py", sources)
        self.assertGreater(len([name for name in sources if name.startswith("agentlib/")]), 10)
        # One function asks GitHub, in the library; it is defined once and
        # called from nowhere inside the library.
        named = sorted(name for name, text in sources.items() if "identity_token" in text)
        self.assertEqual(named, ["account_ticket.py", "agentlib/brokerclient.py", "desk_records.py", "doctor.py", "feed_mirror.py", "heartbeat.py", "lead_tick.py",
                                 "ledgers_fetch.py", "sandbox_cache.py", "session_tick.py", "tickets_tick.py"])
        library = sources["agentlib/brokerclient.py"]
        self.assertEqual(library.count("def identity_token(audience: str) -> str:"), 1)
        self.assertEqual(library.count("identity_token("), 1, "defined, and not called, in the library")
        for name, text in sources.items():
            if name.startswith("agentlib/"):
                self.assertNotRegex(text, r"(?<!def )identity_token\(", f"{name}: the library never asks for an identity token on its own")
        # The runner's two variables for it are read there and nowhere else.
        reads = sorted(name for name, text in sources.items()
                       if re.search(r"""(environ\.get\(|environ\[|getenv\(|\benv\()\s*["']ACTIONS_ID_TOKEN|\$\{?ACTIONS_ID_TOKEN""", text))
        self.assertEqual(reads, ["agentlib/brokerclient.py"])
        asking = sorted(name for name in named if not name.startswith("agentlib/"))
        self.assertEqual(asking, ["account_ticket.py", "desk_records.py", "doctor.py", "feed_mirror.py", "heartbeat.py", "lead_tick.py", "ledgers_fetch.py", "sandbox_cache.py",
                                  "session_tick.py", "tickets_tick.py"])
        for name in asking:
            text = sources[name]
            self.assertEqual(text.count("identity_token("), 1, name)
            self.assertIn("brokerclient.identity_token(broker)", text, f"{name}: the audience is the broker's address")
            self.assertNotIn("ACTIONS_ID_TOKEN_REQUEST_URL\"", text, f"{name}: only through brokerclient")
        used = {name: sorted(script for script in asking if f"scripts/{script}" in code(text)) for name, text in workflows().items()}
        source = own_business().accounts_source
        self.assertEqual({name: scripts for name, scripts in used.items() if scripts},
                         {"review.yml": ["account_ticket.py", "ledgers_fetch.py"], "schedule.yml": ["account_ticket.py", "doctor.py", "ledgers_fetch.py"],
                          "tick.yml": ["feed_mirror.py", "lead_tick.py", "ledgers_fetch.py", "session_tick.py", "tickets_tick.py"],
                          "desk.yml": ["account_ticket.py", "desk_records.py"], "sessions-tick.yml": ["session_tick.py"],
                          "work.yml": ["account_ticket.py", "ledgers_fetch.py"], "heartbeat.yml": ["heartbeat.py"], "cache.yml": ["sandbox_cache.py"]} if source == "broker"
                         # The `ledgers` jobs (slice 4) are in both forms; without the broker their script does nothing.
                         else {"heartbeat.yml": ["heartbeat.py"], "sessions-tick.yml": ["session_tick.py"], "cache.yml": ["sandbox_cache.py"],
                               "work.yml": ["ledgers_fetch.py"], "review.yml": ["ledgers_fetch.py"], "schedule.yml": ["doctor.py", "ledgers_fetch.py"]})

    def test_the_broker_takes_a_feed_from_the_ticks_job_as_it_is_written(self):
        """What the broker pins for POST /v1/feed is what tick.yml says:
        this workflow file, these triggers, this environment."""
        text = read(os.path.join(ROOT, "broker", "broker.py"))

        def constant(name):
            return re.search(rf"(?m)^{name} = (.+)$", text).group(1)

        tick = workflows()["tick.yml"]
        self.assertEqual(constant("FEED_WORKFLOW"), '".github/workflows/tick.yml"')
        self.assertEqual(list(self.MIRROR_JOBS), ["tick.yml"])
        self.assertEqual(sorted(re.findall(r'"([a-z_]+)"', constant("FEED_EVENTS"))), triggers(tick))
        environment = re.findall(r"(?m)^    environment: (.+)$", jobs(tick)["tick"])
        self.assertEqual(environment, ["agents"])
        self.assertEqual(constant("FEED_ENVIRONMENT"), '"agents"')
        # The same environment as every credentialed job: it is not an
        # account's, so the broker's ticket route refuses it by its shape.
        self.assertNotRegex(environment[0], r"agent-account-")
        self.assertRegex(constant("ENVIRONMENT_RE"), r"agent-account-")
        # The session store's run: its workflow file and triggers, as the
        # broker pins them for the session step's routes; it is in no
        # environment, and the broker refuses its token if it names one.
        sessions = workflows()["sessions-tick.yml"]
        self.assertEqual(constant("SESSIONS_WORKFLOW"), '".github/workflows/sessions-tick.yml"')
        self.assertEqual(sorted(re.findall(r'"([a-z_]+)"', constant("SESSIONS_EVENTS"))), triggers(sessions))
        self.assertNotIn("environment:", code(sessions))
        self.assertIn('if claims.get("environment") is not None:\n        raise Refused("bad_environment", claims)\n    if not _DIGITS_RE.fullmatch(claim("run_id"))',
                      text.split("def authorise_sessions(", 1)[1].split("\ndef ", 1)[0])

    def check_mirror_job(self, body, where):
        """The tick's job in the broker form: why it may ask GitHub for an
        identity token. It runs no model and takes nothing from any other
        job, so neither a clone of a target repository nor anything a model
        wrote is on its machine (it reads the organisation through the API,
        as data); it checks out this repository and nothing else; it has no
        job output; and one step, the mirror's, is written to use the
        identity: this repository's own script, which posts the file the
        status step left and holds no GitHub token at all."""
        plain = code(body)
        self.assertRegex(plain, r"(?m)^    environment: agents$", where)
        self.assertEqual(re.findall(r"(?m)^    permissions:(.*)\n((?:      .*\n)*)", plain),
                         [("", "      contents: write\n      pull-requests: write\n      actions: write\n      issues: write\n      id-token: write\n")], where)
        self.assertRegex(plain, r"(?m)^    if: vars\.AGENTS_ENABLED == 'true'(?: && \(github\.event_name != 'schedule' \|\| vars\.AGENT_TICK_CRON != 'off'\))?$", where)
        self.assertRegex(plain, r"(?m)^    runs-on: \$\{\{ vars\.AGENT_LANE \}\}$", f"{where}: on the lab lane, where the broker is")
        self.assertEqual(set(re.findall(r"uses:\s*([A-Za-z0-9._/-]+)@", plain)), {"actions/checkout", "actions/create-github-app-token", "actions/upload-artifact"}, where)
        self.assertNotRegex(plain, r"(?m)^    outputs:", f"{where}: nothing this job holds travels to another job")
        self.assertNotRegex(plain, r"(?m)^    needs:", f"{where}: and nothing reaches it from one")
        # The one artifact: the file the keep step wrote, for the session
        # store's run. Out of this job only; nothing comes back in.
        self.assertEqual(plain.count(self.SESSIONS_UPLOAD), 1, where)
        # And what Plan read of this repository, for the next tick's Plan,
        # with the step that fetches the last tick's, whole.
        self.assertEqual(plain.count(self.PLAN_KEPT_UPLOAD), 1, where)
        self.assertEqual(plain.count(self.PLAN_KEPT_FETCH), 1, where)
        self.assertEqual(plain.count("upload-artifact"), 2, where)
        self.assertEqual(plain.count("plan_kept.py"), 1, where)
        plain = plain.replace(self.SESSIONS_UPLOAD, "").replace(self.PLAN_KEPT_UPLOAD, "")
        for banned in ("download-artifact", "upload-artifact", "CLAUDE", "claude", "work.py", "review.py", "schedule.py", "account_ticket.py", "account_token.py",
                       "steps.account", ".outputs.ticket", "ACCOUNT_TICKET", "agent-account-", "git clone", "git fetch", "git init", "git checkout", "tar ",
                       "repository:", "ref:", "ACTIONS_ID_TOKEN", "ACTIONS_RUNTIME", "apt-get", "sudo", "pip ", "npm ", "curl ", "wget ", "docker"):
            self.assertNotIn(banned, plain, f"{where}: {banned}")
        # The workflow's one input reaches two steps' environment, as a word
        # each compares with fixed ones: Plan's pace (agentlib/pace.py) and
        # the feed. It names no repository, issue or commit, and no other
        # step sees it.
        # `act_proof` only gates a business's own proof step (tests/test_tick_no_app.py).
        self.assertEqual(re.findall(r"inputs\.[A-Za-z_]+", plain), ["inputs.act_proof", "inputs.by", "inputs.by"], where)
        self.assertEqual(plain.count("          TICK_BY: ${{ inputs.by }}\n"), 2, where)
        self.assertEqual([step.split("\n", 1)[0] for step in self.steps(plain) if "TICK_BY" in step], ["name: Plan", "name: Update the Status issue"], where)
        steps = self.steps(plain)[1:]
        names = [re.match(r"name: (.*)", step).group(1) for step in steps]
        # What Plan cost (scripts/plan_cost.py; docs/how-it-works.md, "What
        # Plan cost"): right after Plan, after a failed one too, with the
        # workflow's own token and nothing else; a time limit, never a failed
        # tick. Added to this job on purpose; the list below is the rest.
        self.assertEqual(names[names.index("Plan") + 1], "Write down what Plan cost", where)
        cost_step = steps.pop(names.index("Plan") + 1)
        names.remove("Write down what Plan cost")
        # The kept answers (PLAN_KEPT_FETCH, PLAN_KEPT_UPLOAD, held whole
        # above): fetched right before Plan, and the upload, gone from
        # `plain`, right after what Plan cost.
        self.assertEqual(names[names.index("Plan") - 1], "Fetch what the last Plan kept", where)
        steps.pop(names.index("Plan") - 1)
        names.remove("Fetch what the last Plan kept")
        self.assertEqual(cost_step.rstrip("\n").split("\n"), [
            "name: Write down what Plan cost",
            "        if: (!cancelled())",
            "        continue-on-error: true",
            "        timeout-minutes: 2",
            "        env:",
            "          CONTROL_TOKEN: ${{ github.token }}",
            '        run: python3 scripts/plan_cost.py write "$RUNNER_TEMP/plan-cost.json"',
        ], f"{where}: the whole step")
        self.assertEqual(names, ["Check out this repository", "Check the runner", "Preflight", "Ask for the business's proof act", "Fetch the lead's requests", "Fetch the ready tracker items",
                                 "Fetch the ledgers from the lab", "Mint a read-only token for the organisation", "Plan", "Mint a write token for the repositories in the plan", "Act",
                                 "File the tracker items", "Update the Status issue", "Mirror the status feed into the lab",
                                 "Tell the lead what became of its requests", "Tell the trackers what the ghosts did", "Keep what the session store needs",
                                 "Start the session store's run", "Remove the plan and the feed"],
                         f"{where}: a new step in the job that can ask for identity tokens is added here on purpose")
        # This repository, at the commit the run was started on, and the token is not left on disk.
        self.assertEqual(re.findall(r"(?m)^          ([a-z-]+): (.*)$", steps[0]), [("persist-credentials", "false")], where)
        mirror = steps[names.index("Mirror the status feed into the lab")]
        self.assertEqual(mirror.rstrip("\n").split("\n"), [
            "name: Mirror the status feed into the lab",
            "        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 2",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            '        run: python3 scripts/feed_mirror.py "$RUNNER_TEMP/feed.json"',
        ], f"{where}: the whole step: no token of any kind, no secret, no id, a time limit, never a failed tick")
        self.assertEqual(plain.count("feed_mirror.py"), 1, where)
        # The session store's run is not in this job (docs/sessions.md, "The
        # session store's run"): the tick keeps what it needs in one file,
        # uploads it, rings sessions-tick.yml and waits for none of it. No
        # step here asks the broker for the store, and none reads the
        # ledgers for it.
        kept = steps[names.index("Keep what the session store needs")]
        self.assertEqual(kept.rstrip("\n").split("\n"), [
            "name: Keep what the session store needs",
            "        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 1",
            "        env:",
            "          ACT_OUTCOME: ${{ steps.act.outcome }}",
            '        run: python3 scripts/session_tick.py --keep "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/feed.json" "$RUNNER_TEMP"',
        ], f"{where}: the whole step: no token of any kind (only the Act step's outcome word), a time limit, never a failed tick")
        ring = steps[names.index("Start the session store's run")]
        self.assertEqual(ring.rstrip("\n").split("\n"), [
            "name: Start the session store's run",
            "        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 1",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            "          CONTROL_TOKEN: ${{ github.token }}",
            "        run: python3 scripts/session_tick.py --ring",
        ], f"{where}: the whole step: this workflow's own token, to start one workflow")
        self.assertEqual(plain.count("session_tick.py"), 2, where)
        self.assertNotIn("SESSIONS_BACKFILL", plain, f"{where}: the backfill is the session store's run's")
        # The lead's two steps (scripts/lead_tick.py): written like the
        # mirror's, no token of any kind, a time limit, never a failed tick.
        # The fetch runs before any GitHub token is minted.
        fetch = steps[names.index("Fetch the lead's requests")]
        self.assertEqual(fetch.rstrip("\n").split("\n"), [
            "name: Fetch the lead's requests",
            "        if: vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 2",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            '        run: python3 scripts/lead_tick.py fetch "$RUNNER_TEMP/lead.json"',
        ], where)
        report = steps[names.index("Tell the lead what became of its requests")]
        self.assertEqual(report.rstrip("\n").split("\n"), [
            "name: Tell the lead what became of its requests",
            "        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 2",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            '        run: python3 scripts/lead_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/lead-results.json"',
        ], where)
        self.assertEqual(plain.count("lead_tick.py"), 2, where)
        # The trackers' two steps (scripts/tickets_tick.py, Plane and
        # Linear): written the same way. The fetch runs before any GitHub
        # token is minted. The trackers' tokens are with the broker: no step
        # here names one.
        fetch = steps[names.index("Fetch the ready tracker items")]
        self.assertEqual(fetch.rstrip("\n").split("\n"), [
            "name: Fetch the ready tracker items",
            "        if: vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 5",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            '        run: python3 scripts/tickets_tick.py fetch "$RUNNER_TEMP"',
        ], where)
        # The ledgers from the session store (scripts/ledgers_fetch.py;
        # docs/sessions.md, "The ledgers in the store"; EXAMPLE-732): written
        # like the lead's fetch, no token of any kind, before any GitHub
        # token is minted; its file is read by Plan only and removed last.
        runs = steps[names.index("Fetch the ledgers from the lab")]
        self.assertEqual(runs.rstrip("\n").split("\n"), [
            "name: Fetch the ledgers from the lab",
            "        if: vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 2",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            '        run: python3 scripts/ledgers_fetch.py fetch "$RUNNER_TEMP/ledgers.json"',
        ], where)
        self.assertLess(names.index("Fetch the ledgers from the lab"), names.index("Mint a read-only token for the organisation"), where)
        self.assertEqual(plain.count("ledgers_fetch.py"), 1, where)
        # Written by the fetch, read by Plan and the Status step (the status feed's ledger reads, store-first), removed last.
        self.assertEqual(plain.count('"$RUNNER_TEMP/ledgers.json"'), 4, where)
        report = steps[names.index("Tell the trackers what the ghosts did")]
        self.assertEqual(report.rstrip("\n").split("\n"), [
            "name: Tell the trackers what the ghosts did",
            "        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 5",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            '        run: python3 scripts/tickets_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"',
        ], where)
        # The items for the tracker (docs/tickets.md, "Creating items"):
        # after Act, which wrote their ledger lines; the same shape.
        create = steps[names.index("File the tracker items")]
        self.assertEqual(create.rstrip("\n").split("\n"), [
            "name: File the tracker items",
            "        if: (!cancelled()) && steps.plan.outcome == 'success' && vars.AGENT_BROKER_URL != ''",
            "        continue-on-error: true",
            "        timeout-minutes: 5",
            "        env:",
            "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
            '        run: python3 scripts/tickets_tick.py create "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"',
        ], where)
        self.assertEqual(plain.count("tickets_tick.py"), 3, where)
        self.assertEqual(plain.count('"$RUNNER_TEMP/tracker-create.json"'), 2, where)
        self.assertEqual(plain.count('"$RUNNER_TEMP/tracker-results.json"'), 1, where)
        for tracker in ("plane", "linear"):
            self.assertNotRegex(plain.lower(), tracker + r"[_-]?(api[_-]?)?(token|key)", f"{where}: the {tracker} token is with the broker")
        # The lead's files: the requests are read by the plan only, the
        # outcomes are written by Act and read by the report; both removed.
        # The trackers' the same way, in the folder the fetch and the report
        # are given (`<kind>.json`, `<kind>-results.json`).
        self.assertEqual(plain.count('"$RUNNER_TEMP/lead.json"'), 3, where)
        self.assertEqual(plain.count('"$RUNNER_TEMP/lead-results.json"'), 3, where)
        for tracker in ("plane", "linear"):
            self.assertEqual(plain.count(f'"$RUNNER_TEMP/{tracker}.json"'), 2, where)
            self.assertEqual(plain.count(f'"$RUNNER_TEMP/{tracker}-results.json"'), 2, where)
        # The switch reaches the job as AGENTS_ENABLED does: from the
        # repository's variables, and from nothing else.
        self.assertEqual(plain.count("LEAD_AUTOSTART"), 2, where)
        self.assertIn("      LEAD_AUTOSTART: ${{ vars.LEAD_AUTOSTART }}\n", plain, where)
        # The feed it posts is the file the step before left, in this job:
        # written by one step, read by one, removed by the last, always.
        self.assertEqual(plain.count('"$RUNNER_TEMP/feed.json"'), 4, where)
        self.assertIn('--feed-out "$RUNNER_TEMP/feed.json"', steps[names.index("Update the Status issue")], where)
        self.assertEqual(steps[-1].rstrip("\n").split("\n"), ["name: Remove the plan and the feed", "        if: always()",
                                                               '        run: rm -f "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/feed.json" "$RUNNER_TEMP/sessions-input.json" "$RUNNER_TEMP/lead.json" "$RUNNER_TEMP/lead-results.json" '
                                                               '"$RUNNER_TEMP/plane.json" "$RUNNER_TEMP/plane-results.json" "$RUNNER_TEMP/linear.json" "$RUNNER_TEMP/linear-results.json" '
                                                               '"$RUNNER_TEMP/tracker-create.json" "$RUNNER_TEMP/tracker-results.json" "$RUNNER_TEMP/plan-kept-in.json" '
                                                               '"$RUNNER_TEMP/plan-kept.json" "$RUNNER_TEMP/ledgers.json"'], where)
        # Every script of the job is this repository's own, run from its
        # checkout. The runner check looks and installs nothing.
        self.assertEqual(run_scripts(plain.split("    steps:\n", 1)[1]), [
            "bash scripts/ensure-runner.sh --no-install", "python3 scripts/plan.py --preflight",
            # A business's own proof act, only where it has the script (tests/test_tick_no_app.py).
            "python3 scripts/act_proof.py", 'python3 scripts/lead_tick.py fetch "$RUNNER_TEMP/lead.json"',
            'python3 scripts/tickets_tick.py fetch "$RUNNER_TEMP"', 'python3 scripts/ledgers_fetch.py fetch "$RUNNER_TEMP/ledgers.json"',
            'python3 scripts/plan_kept.py fetch "$RUNNER_TEMP/plan-kept-in.json"',
            'python3 scripts/plan.py --out "$RUNNER_TEMP/plan.json" --lead "$RUNNER_TEMP/lead.json" --plane "$RUNNER_TEMP/plane.json" --linear "$RUNNER_TEMP/linear.json" '
            '--ledgers "$RUNNER_TEMP/ledgers.json"',
            'python3 scripts/plan_cost.py write "$RUNNER_TEMP/plan-cost.json"',
            'python3 scripts/act.py "$RUNNER_TEMP/plan.json" --lead-results "$RUNNER_TEMP/lead-results.json" --tracker-create "$RUNNER_TEMP/tracker-create.json" '
            '--plane-results "$RUNNER_TEMP/plane-results.json" --linear-results "$RUNNER_TEMP/linear-results.json"',
            'python3 scripts/tickets_tick.py create "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"',
            'python3 scripts/status.py --update "$RUNNER_TEMP/plan.json" --feed-out "$RUNNER_TEMP/feed.json" --ledgers "$RUNNER_TEMP/ledgers.json"',
            'python3 scripts/feed_mirror.py "$RUNNER_TEMP/feed.json"',
            'python3 scripts/lead_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/lead-results.json"',
            'python3 scripts/tickets_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"',
            'python3 scripts/session_tick.py --keep "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/feed.json" "$RUNNER_TEMP"',
            'python3 scripts/session_tick.py --ring',
            'rm -f "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/feed.json" "$RUNNER_TEMP/sessions-input.json" "$RUNNER_TEMP/lead.json" "$RUNNER_TEMP/lead-results.json" "$RUNNER_TEMP/plane.json" '
            '"$RUNNER_TEMP/plane-results.json" "$RUNNER_TEMP/linear.json" "$RUNNER_TEMP/linear-results.json" "$RUNNER_TEMP/tracker-create.json" '
            '"$RUNNER_TEMP/tracker-results.json" "$RUNNER_TEMP/plan-kept-in.json" "$RUNNER_TEMP/plan-kept.json" "$RUNNER_TEMP/ledgers.json"'], where)

    def check_sessions_job(self, text, where):
        """The session store's run (docs/sessions.md, "The session store's
        run"): one job, which reads this repository with its own token
        (contents, issues, actions: read, nothing written) and, with the
        broker, asks it with an identity token for the session step's routes.
        No environment (so no App key and no secret), no model, no other
        job's output, no artifact action; it runs one script of this
        repository, on the lab lane where the broker is."""
        session = {"id-token": "write"} if account_source.SESSIONS_PERMISSION in text else {}
        self.assertEqual(permissions(text), {None: {}, "sessions": {"contents": "read", "issues": "read", "actions": "read", **session}}, where)
        self.assertEqual(sorted(jobs(text)), ["sessions"], where)
        plain = code(text)
        body = code(jobs(text)["sessions"])
        self.assertRegex(plain, r"(?m)^run-name: sessions$", where)
        self.assertRegex(plain, r"(?m)^concurrency:\n  group: agents-sessions\n  cancel-in-progress: false$", f"{where}: one run, one waiting, never cancelled")
        self.assertEqual(triggers(text), ["schedule", "workflow_dispatch"], where)
        self.assertEqual(re.findall(r"cron: (.*)", plain), ['"23,53 * * * *"'], f"{where}: the backstop, every half hour, off the hour")
        self.assertRegex(body, r"(?m)^    if: vars\.AGENTS_ENABLED == 'true' && vars\.AGENT_BROKER_URL != ''$", where)
        self.assertRegex(body, r"(?m)^    runs-on: \$\{\{ vars\.AGENT_LANE \}\}$", f"{where}: on the lab lane, where the broker is")
        self.assertEqual(set(re.findall(r"vars\.([A-Z0-9_]+)", plain)), {"AGENTS_ENABLED", "AGENT_BROKER_URL", "AGENT_LANE", "SESSIONS_BACKFILL"}, where)
        self.assertEqual(set(re.findall(r"uses:\s*([A-Za-z0-9._/-]+)@", plain)), {"actions/checkout"}, where)
        # Its one input is a run id, into one step's environment, compared with tick.yml's runs.
        self.assertEqual(re.findall(r"inputs\.[A-Za-z_]+", plain), ["inputs.tick"], where)
        for banned in ("environment:", "secrets", "needs:", "outputs:", "CLAUDE", "claude", "AGENT_APP", "REVIEW_GATEWAY_KEY", "create-github-app-token",
                       "download-artifact", "upload-artifact", "GH_TOKEN", "WRITE_TOKEN", "git clone", "git fetch", "tar ", "repository:", "ref:", "apt-get",
                       "sudo", "pip ", "npm ", "curl ", "wget ", "docker", "work.py", "review.py", "schedule.py", "plan.py", "act.py", "status.py",
                       "feed_mirror.py", "lead_tick.py", "tickets_tick.py", "account_ticket.py", "account_token.py", "ACTIONS_ID_TOKEN", "ACTIONS_RUNTIME",
                       "write-all", "cache"):
            self.assertNotIn(banned, plain, f"{where}: {banned}")
        self.assertNotRegex(plain, r"(?m)^      [a-z-]+: write$" if not session else r"(?m)^      (?!id-token)[a-z-]+: write$", f"{where}: it writes nothing on GitHub")
        steps = self.steps(body)[1:]
        self.assertEqual([step.rstrip("\n").split("\n") for step in steps], [
            ["name: Check out this repository",
             "        uses: actions/checkout@" + re.search(r"actions/checkout@([0-9a-f]{40})", workflows()["tick.yml"]).group(1) + " # v7.0.1",
             "        with:",
             "          persist-credentials: false"],
            ["name: Check the runner", "        run: bash scripts/ensure-runner.sh --no-install"],
            ["name: Tell the session store what the fleet did",
             "        timeout-minutes: 12",
             "        env:",
             "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}",
             "          CONTROL_TOKEN: ${{ github.token }}",
             "          SESSIONS_BACKFILL: ${{ vars.SESSIONS_BACKFILL }}",
             "          SESSIONS_TICK: ${{ inputs.tick }}",
             "        run: python3 scripts/session_tick.py"],
        ], f"{where}: the whole job, step by step: a new step is added here on purpose")
        self.assertIn("    env:\n      AGENTS_ENABLED: ${{ vars.AGENTS_ENABLED }}\n", body, where)

    def test_the_session_store_s_run_holds_what_the_ticks_step_did_and_no_more(self):
        name, job = next(iter(self.SESSIONS_JOBS.items()))
        text = workflows()[name]
        self.check_sessions_job(text, name)
        self.assertEqual(account_source.form(text, name), own_business().accounts_source)
        for source in ("broker", "github-secrets"):
            other = account_source.convert(text, name, source)
            self.check_sessions_job(other, f"{name} as {source}")
            self.assertEqual(("id-token" in other), source == "broker", source)
            self.assertEqual(account_source.convert(other, name, account_source.form(text, name)), text, "both ways without loss")
        for held in (account_source.SPECS, account_source.MIRROR, self.MODEL_JOBS, self.TICKET_JOBS, self.MIRROR_JOBS):
            self.assertNotIn(name, held)
        # The file it reads is the tick's own: by name, from a run of tick.yml
        # that checks out, read whole and checked to be that run's. Nowhere
        # else in scripts/ is an artifact read or a zip opened.
        folder = os.path.join(ROOT, "scripts")
        tick = read(os.path.join(folder, "session_tick.py"))
        self.assertIn('INPUT_ARTIFACT = "sessions-input"\n', tick)
        self.assertEqual(re.findall(r"\.run_artifact\(([^)]*)\)", tick), ['cfg.org, cfg.control_repo, run["id"], INPUT_ARTIFACT'])
        self.assertEqual(tick.count(".artifact_zip("), 1)
        self.assertIn("starts.run_checks_out(r, (TICK_WORKFLOW,), reader.branch)", tick)
        self.assertIn('document.get("run_id") != run["id"]', tick)
        # The other reader: the tick's own kept answers for its next Plan, by
        # name, from a run of tick.yml that checks out, checked whole
        # (agentlib/kept.py `Kept.load`, with the run's id).
        kept = read(os.path.join(folder, "plan_kept.py"))
        self.assertIn('ARTIFACT = "plan-kept"\n', kept)
        self.assertEqual(re.findall(r"\.run_artifact\(([^)]*)\)", kept), ['cfg.org, cfg.control_repo, run["id"], ARTIFACT'])
        self.assertEqual(kept.count(".artifact_zip("), 1)
        self.assertIn("starts.run_checks_out(r, (TICK_WORKFLOW,), branch)", kept)
        self.assertIn('run_id=run["id"]', kept)
        # The third: a review run's verdict GitHub's rate limit kept it from
        # writing, for the tick's planner (agentlib/keptverdict.py): from a
        # failed review.yml run of exactly the pull request's head that checks
        # out, checked whole (GitHub's digest, the one file, that run's own
        # verdict for that commit).
        plans = read(os.path.join(folder, "agentlib", "planner.py"))
        self.assertEqual(re.findall(r"\.run_artifacts?\(([^)]*)\)", plans), ["self.org, self.control, run_id"])
        self.assertEqual(plans.count(".artifact_zip("), 1)
        self.assertIn('starts.run_checks_out(run, ("review.yml",), self.control_branch,', plans)
        verdicts = read(os.path.join(folder, "agentlib", "keptverdict.py"))
        self.assertIn('if said != f"sha256:{hashlib.sha256(raw).hexdigest()}":', verdicts)
        self.assertIn("if archive.namelist() != [FILE]:", verdicts)
        self.assertIn("!= (int(run), repo, int(pr), int(issue), sha):", verdicts)
        readers = (os.path.join(folder, "session_tick.py"), os.path.join(folder, "plan_kept.py"), os.path.join(folder, "agentlib", "planner.py"),
                   os.path.join(folder, "agentlib", "keptverdict.py"), os.path.join(folder, "agentlib", "scopeanchor.py"))
        for directory, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for other in files:
                path = os.path.join(directory, other)
                if other.endswith(".py") and path not in readers:
                    text_of = read(path)
                    self.assertNotRegex(text_of, r"\.(run_artifact|artifact_zip)\(", path)
                    if not path.endswith(os.path.join("agentlib", "github.py")):
                        self.assertNotIn("zipfile", text_of, path)
        # A looser job is refused.
        loosened = {
            "the App's environment": text.replace("    timeout-minutes: 15\n", "    timeout-minutes: 15\n    environment: agents\n", 1),
            "writing the ledgers": text.replace("      issues: read\n", "      issues: write\n", 1),
            "starting workflows": text.replace("      actions: read\n", "      actions: write\n", 1),
            "everything": text.replace("    permissions:\n", "    permissions: write-all\n", 1),
            "an artifact action": text.replace("      - name: Check the runner\n", "      - name: Get\n        uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2\n\n      - name: Check the runner\n", 1),
            "runs that cancel each other": text.replace("  group: agents-sessions\n  cancel-in-progress: false", "  group: agents-sessions\n  cancel-in-progress: true", 1),
            "the tick's group": text.replace("  group: agents-sessions\n", "  group: agents-tick\n", 1),
            "no kill switch": text.replace("if: vars.AGENTS_ENABLED == 'true' && ", "if: ", 1),
            "a hosted runner": text.replace("runs-on: ${{ vars.AGENT_LANE }}", "runs-on: ubuntu-latest", 1),
            "another script": text.replace("        run: python3 scripts/session_tick.py\n", "        run: python3 scripts/act.py\n", 1),
            "the token kept on disk": text.replace("          persist-credentials: false\n", "", 1),
        }
        for label, changed in loosened.items():
            self.assertNotEqual(changed, text, label)
            with self.assertRaises((AssertionError, PermissionsNotUnderstood), msg=label):
                self.check_sessions_job(changed, label)

    def test_the_ticks_job_asks_for_an_identity_only_to_mirror_the_feed(self):
        source = own_business().accounts_source
        for name, job in self.MIRROR_JOBS.items():
            text = workflows()[name]
            self.assertEqual(account_source.form(text, name), source, f"{name}: run scripts/account_source.py --write")
            self.assertEqual(sorted(jobs(text)), [job], f"{name}: one job")
            if source == "broker":
                self.check_mirror_job(jobs(text)[job], f"{name}: job {job}")
            else:
                self.assertEqual(self.mirror_jobs(name, text), set())
                self.assertNotIn("id-token", code(text), name)

    def test_every_job_stops_at_the_kill_switch(self):
        for name, text in workflows().items():
            if name in PLAIN:
                continue
            for job, body in jobs(text).items():
                self.assertRegex(body, r"(?m)^    if: .*vars\.AGENTS_ENABLED == 'true'", f"{name}: job {job}")
            self.assertIn("AGENTS_ENABLED: ${{ vars.AGENTS_ENABLED }}", text, name)

    def check_model_job(self, body, where, source, ticket=None):
        """What a job that runs a model must look like, for either place its
        Claude token can come from. In both: an EMPTY job token (so it can
        neither touch GitHub nor ask it for an identity token), no App key,
        no token of any kind for GitHub, not even a checkout of this
        repository."""
        plain = code(body)
        self.assertEqual(re.findall(r"(?m)^    permissions:(.*)\n((?:      .*\n)*)", plain), [(" {}", "")], where)
        for banned in ("create-github-app-token", "github.token", "GITHUB_TOKEN", "GH_TOKEN", "actions/checkout", "AGENT_APP", "REVIEW_GATEWAY_KEY", "secrets[",
                       "ACTIONS_ID_TOKEN", "ACTIONS_RUNTIME", "id-token", "account_ticket.py", "TICKET_PURPOSE"):
            self.assertNotIn(banned, body, f"{where}: {banned}")
        used = set(re.findall(r"uses:\s*([A-Za-z0-9._/-]+)@", body))
        self.assertEqual(used, {"actions/download-artifact", "actions/upload-artifact"}, where)
        steps = self.steps(plain)
        model = [i for i, step in enumerate(steps) if re.search(r"(work|schedule)\.py\" run$|review\.py\" claude$|desk_run\.py\"$", step, re.M)]
        self.assertEqual(len(model), 1, f"{where}: one step runs the model")
        token_lines = re.findall(r"(?m)^ *CLAUDE_CODE_OAUTH_TOKEN: (.*)$", plain)
        if source == "broker":
            # No environment at all: nothing about this job is a credentialed
            # context. And no secret.
            self.assertNotIn("environment:", plain, where)
            self.assertNotIn("agent-account-", plain, where)
            self.assertNotIn("secrets", plain, where)
            self.assertEqual(set(re.findall(r"vars\.([A-Z0-9_]+)", plain)) - {"AGENT_SHELL", "AGENT_SHELL_ANY", "AGENT_DESK"}, {"AGENTS_ENABLED", "AGENT_BROKER_URL"}, where)
            # It waits for its ticket job, and runs only with a ticket.
            self.assertRegex(plain, rf"(?m)^    needs: \[[a-z, ]*\b{ticket}\]$", where)
            if where == "work.yml: job agent":
                self.assertRegex(plain, rf"(?m)^    if: {re.escape(account_source.REVIEW_ONLY_PREFIX)}.*{re.escape(account_source._suffix(ticket, True))}$", where)
            else:
                self.assertRegex(plain, rf"(?m)^    if: .* && needs\.{ticket}\.result == 'success' && needs\.{ticket}\.outputs\.ticket != ''$", where)
            # The step right before the model's exchanges the ticket, with
            # the script from the archive whose hash was checked. A scheduled
            # job's model trial (docs/schedules.md, "A model trial") has one
            # more step between them: its second ticket exchanged for the
            # gateway's key, only in a trial, and in exactly this shape.
            trial = where == "schedule.yml: job model"
            ask = steps[model[0] - (2 if trial else 1)]
            if trial:
                second = steps[model[0] - 1]
                self.assertRegex(second, r"(?m)^        id: account_local$", where)
                # A trial's, or a doctor's lab-model reads (docs/shift-doctor.md): never any other run's.
                self.assertRegex(second, rf"(?m)^        if: \(inputs\.trial != '' \|\| needs\.prepare\.outputs\.lab_key == 'true'\) && needs\.{ticket}\.outputs\.ticket_local != ''$", where)
                self.assertEqual(re.findall(r"(?m)^          ([A-Z_]+): (.*)$", second),
                                 [("AGENT_BROKER_URL", "${{ vars.AGENT_BROKER_URL }}"), ("ACCOUNT_TICKET", f"${{{{ needs.{ticket}.outputs.ticket_local }}}}")], where)
            self.assertRegex(ask, r"(?m)^        id: account$", where)
            self.assertEqual(re.findall(r"(?m)^          ([A-Z_]+): (.*)$", ask),
                             [("AGENT_BROKER_URL", "${{ vars.AGENT_BROKER_URL }}"), ("ACCOUNT_TICKET", f"${{{{ needs.{ticket}.outputs.ticket }}}}")], where)
            area = re.search(r'"\$RUNNER_TEMP/([a-z-]+)/control/scripts/', steps[model[0]]).group(1)
            self.assertRegex(ask, rf'(?m)^        run: python3 "\$RUNNER_TEMP/{area}/control/scripts/account_token\.py"$', where)
            if trial:
                self.assertRegex(second, rf'(?m)^        run: python3 "\$RUNNER_TEMP/{area}/control/scripts/account_token\.py"$', where)
            self.assertIn("sha256sum -c", "".join(steps[:model[0] - 1]), f"{where}: the script is used only after the archive's hash matched")
            # The ticket goes to that one step; the token goes from it to the
            # step that runs the model and nowhere else.
            self.assertEqual(plain.count(f"needs.{ticket}.outputs.ticket"), 4 if trial else 2, f"{where}: the condition and the one step (and the trial's)")
            self.assertEqual(plain.count("ACCOUNT_TICKET"), 2 if trial else 1, where)
            self.assertEqual(token_lines, ["${{ steps.account.outputs.token }}"], where)
            # A scheduled job's model step may instead be given the model
            # gateway's key (`model: local`), from the same step, and to that
            # one step only.
            gateway = "SCHEDULE_GATEWAY_KEY: ${{ steps.account.outputs.gateway_key || steps.account_local.outputs.gateway_key }}" in steps[model[0]]
            self.assertEqual(gateway, where == "schedule.yml: job model", where)
            # A ghost's run on GPT (docs/how-it-works.md, "Which model writes"):
            # the agent's model step may be given the gateway's key the broker
            # answered for an `author-gpt` ticket, from the same step, to that
            # one step only.
            work_gateway = "WORK_GATEWAY_KEY: ${{ steps.account.outputs.gateway_key }}" in steps[model[0]]
            self.assertEqual(work_gateway, where == "work.yml: job agent", where)
            self.assertEqual(plain.count("steps.account."), 2 if gateway or work_gateway else 1, where)
            self.assertEqual(plain.count("steps.account.outputs.gateway_key"), 1 if gateway or work_gateway else 0, where)
            self.assertIn("CLAUDE_CODE_OAUTH_TOKEN: ${{ steps.account.outputs.token }}", steps[model[0]], where)
            self.assertEqual(plain.count("account_token.py"), 2 if trial else 1, where)
            self.assertEqual(plain.count("steps.account_local."), 1 if trial else 0, f"{where}: the trial's key goes to the model's step only")
        else:
            self.assertEqual(source, "github-secrets")
            self.assertRegex(body, r"(?m)^    environment: agent-account-\$\{\{ inputs\.account \}\}$", where)
            self.assertEqual(set(re.findall(r"secrets\.([A-Z0-9_]+)", plain)), {"CLAUDE_CODE_OAUTH_TOKEN"}, where)
            self.assertEqual(token_lines, ["${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}"], where)
            self.assertIn("CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}", steps[model[0]], where)
            self.assertEqual(set(re.findall(r"vars\.([A-Z0-9_]+)", plain)) - {"AGENT_SHELL", "AGENT_SHELL_ANY", "AGENT_DESK"}, {"AGENTS_ENABLED"}, where)
            for banned in ("account_token.py", "steps.account", "AGENT_BROKER_URL", ".outputs.ticket", "ACCOUNT_TICKET"):
                self.assertNotIn(banned, plain, f"{where}: {banned}")

    def check_ticket_job(self, body, where, model_body, purpose):
        """The trusted job that asks GitHub for an identity token and the
        broker for a ticket. It runs no model, takes nothing from any other
        job (so no archive, no clone, nothing of a target repository), holds
        no secret, and runs exactly three steps: check out this repository,
        check the runner, ask."""
        plain = code(body)
        identity = "inputs.account == '0' && '1' || inputs.account" if purpose == "review-gate" else "inputs.account"
        self.assertRegex(plain, r"(?m)^    environment: agent-account-\$\{\{ " + re.escape(identity) + r" \}\}$", where)
        self.assertEqual(re.findall(r"(?m)^    permissions:(.*)\n((?:      .*\n)*)", plain), [("", "      contents: read\n      id-token: write\n")], where)
        self.assertRegex(plain, r"(?m)^    if: .*vars\.AGENTS_ENABLED == 'true'", where)
        self.assertRegex(plain, r"(?m)^    runs-on: \$\{\{ (inputs\.(runner|review_runner)|vars\.AGENT_LANE) \}\}$", f"{where}: on the lab lane, where the broker is")
        self.assertNotIn("secrets", plain, where)
        # AGENT_SHELL only as the author's egress gate (scripts/account_ticket.py,
        # EGRESS_TARGET): a name, never where the job runs.
        egress = purpose == "author"
        # The desk's ticket job names the lane by its variable (it has no `runner` input: a person starts it).
        self.assertEqual(set(re.findall(r"vars\.([A-Z0-9_]+)", plain)) - ({"AGENT_LANE"} if purpose == "desk" else set()),
                         {"AGENTS_ENABLED", "AGENT_BROKER_URL"} | ({"AGENT_SHELL"} if egress else set()), where)
        self.assertEqual(re.findall(r"uses:\s*([A-Za-z0-9._/-]+)@", plain), ["actions/checkout"], where)
        steps = self.steps(plain)[1:]
        # A scheduled job's ticket job asks for a model trial's second ticket
        # too (docs/schedules.md, "A model trial"): a fourth step, only in a
        # trial, for the one fixed purpose `schedule-local`.
        trial = purpose == account_source.TRIAL_PURPOSE
        self.assertEqual(len(steps), 4 if trial else 3, where)
        checkout, runner, ask = steps[:3]
        if trial:
            second = steps[3]
            self.assertRegex(second, r"(?m)^        id: ticket_local$", where)
            self.assertRegex(second, r"(?m)^        if: inputs\.trial != '' \|\| needs\.prepare\.outputs\.lab_key == 'true'$", where)
            self.assertEqual(re.findall(r"(?m)^          ([A-Z_]+): (.*)$", second),
                             [("AGENT_BROKER_URL", "${{ vars.AGENT_BROKER_URL }}"), ("TICKET_PURPOSE", "schedule-local")], where)
            self.assertRegex(second, r"(?m)^        run: python3 scripts/account_ticket\.py$", where)
        # This repository, at the commit the run was started on: no other
        # repository, no other ref, and the token is not left on disk.
        self.assertEqual(re.findall(r"(?m)^          ([a-z-]+): (.*)$", checkout), [("persist-credentials", "false")], where)
        # Looks, installs nothing: this machine can mint identity tokens.
        self.assertRegex(runner, r"(?m)^        run: bash scripts/ensure-runner\.sh --check-only$", where)
        self.assertRegex(ask, r"(?m)^        id: ticket$", where)
        # The purpose is the fixed word, except the scheduled job's: the one
        # word its prepare job decided (`schedule` or `schedule-local`),
        # which the broker checks against the purposes it lists.
        # And the author's: `author-gpt` for a run on GPT (the gateway's key;
        # docs/how-it-works.md, "Which model writes"), from the run's own input.
        asked = {"schedule": "${{ needs.prepare.outputs.purpose }}", "author": "${{ inputs.family == 'gpt' && 'author-gpt' || inputs.family == 'lab' && 'author-local' || 'author' }}"}.get(purpose, purpose)
        self.assertEqual(account_source.ASKED.get(purpose, purpose), asked, where)
        in_condition = re.search(r"(?m)^    if: (.*)$", plain).group(1).count("needs.")
        # The desk's ticket also names the call's session: the anchor its
        # prepare job made (scripts/account_ticket.py `desk_anchor`), and a start
        # from the app's request, which prepare checked (docs/desk.md, "Start and stop from the app").
        anchored = purpose == "desk"
        # A schedule's ticket also names its narrowing of the business's
        # Google accounts, the schedule's `google:` (docs/google.md, "Several accounts").
        narrowed = purpose == "schedule"
        # The author's egress target names the label the model's job asks
        # for, which follows the repository's `arch` (the prepare job's output).
        # And whether a doctor asks the lab's model, which takes the second ticket (`lab_key`, docs/shift-doctor.md).
        # And a schedule's own session anchor, for a hand run whose dispatch names none (scripts/account_ticket.py `schedule_anchor`).
        self.assertEqual(plain.count("needs."), in_condition + (1 if purpose == "schedule" or anchored else 0) + (1 if narrowed else 0) + (1 if anchored else 0)
                         + (1 if egress else 0) + (1 if purpose == "schedule" else 0) + (1 if narrowed else 0),
                         f"{where}: nothing from another job but that one word (and the anchor, the Google accounts, the arch, the lab key or "
                         "the job's own anchor)")
        self.assertEqual(re.findall(r"(?m)^          ([A-Z_]+): (.*)$", ask), [("AGENT_BROKER_URL", "${{ vars.AGENT_BROKER_URL }}"), ("TICKET_PURPOSE", asked)]
                         + ([("EGRESS_TARGET", "${{ needs.prepare.outputs.shell || vars.AGENT_SHELL }}")] if egress else [])
                         + ([("DESK_SESSION_ANCHOR", "${{ needs.prepare.outputs.anchor }}"),
                             ("DESK_REQUEST_ID", "${{ needs.prepare.outputs.request_id }}")] if anchored else [])
                         + ([("GOOGLE_ACCOUNTS", "${{ needs.prepare.outputs.google_accounts }}"),
                             ("SCHEDULE_SESSION_ANCHOR", "${{ needs.prepare.outputs.session_anchor }}")] if narrowed else []), where)
        self.assertRegex(ask, r"(?m)^        run: python3 scripts/account_ticket\.py$", where)
        self.assertEqual(run_scripts(plain.split("    steps:\n", 1)[1]), ["bash scripts/ensure-runner.sh --check-only", "python3 scripts/account_ticket.py"]
                         + (["python3 scripts/account_ticket.py"] if trial else []), where)
        # Its one output is the ticket. Nothing here is masked: a masked value
        # is not handed on between jobs.
        self.assertRegex(plain, r"(?m)^    outputs:\n      ticket: \$\{\{ steps\.ticket\.outputs\.ticket \}\}\n"
                         + (r"      ticket_local: \$\{\{ steps\.ticket_local\.outputs\.ticket \}\}\n" if trial else "") + "    defaults:", where)
        for banned in ("download-artifact", "upload-artifact", "create-github-app-token", "github.token", "GH_TOKEN", "CLAUDE", "work.py", "review.py", "schedule.py",
                       "account_token.py", "git clone", "tar ", "repository:", "ref:", "add-mask", "inputs.repo", "inputs.issue", "inputs.pr", "inputs.sha",
                       "RUNNER_TEMP", "AGENT_APP", "REVIEW_GATEWAY_KEY", "apt-get", "sudo", "pip ", "npm ", "curl ", "wget "):
            self.assertNotIn(banned, plain, f"{where}: {banned}")
        # It starts exactly when the model job would have: the same jobs
        # before it and the same condition, and the model job then waits for it.
        needs = re.search(r"(?m)^    needs: (.*)$", plain).group(1)
        condition = re.search(r"(?m)^    if: (.*)$", plain).group(1)
        model_plain = code(model_body)
        if where == "work.yml: job ticket":
            self.assertTrue(condition.endswith(account_source.REVIEW_ONLY_SKIP), where)
            condition = condition[:-len(account_source.REVIEW_ONLY_SKIP)]
            self.assertIn(f"    if: {account_source.REVIEW_ONLY_PREFIX}{condition}{account_source._suffix('ticket', True)}", model_plain, where)
        else:
            self.assertIn(f"    if: {condition} && needs.", model_plain, where)
        names = re.findall(r"[a-z]+", needs)
        self.assertEqual(re.findall(r"[a-z]+", re.search(r"(?m)^    needs: (.*)$", model_plain).group(1))[:-1], names, where)

    def model_jobs(self, convert=None):
        """(where, the model job's text, its ticket job's name or None, all jobs of that workflow)."""
        for name, names in self.MODEL_JOBS.items():
            text = workflows()[name]
            text = convert(text, name) if convert else text
            found = jobs(text)
            tickets = {model: job for job, (model, _purpose) in self.ticket_jobs(name, text).items()}
            for job in names:
                yield f"{name}: job {job}", found[job], tickets.get(job), found

    def check_form(self, source, convert=None):
        for where, body, ticket, found in self.model_jobs(convert):
            self.assertEqual(ticket is not None, source == "broker", where)
            self.check_model_job(body, where, source, ticket)
        for name, expected in self.TICKET_JOBS.items():
            text = workflows()[name]
            found = jobs(convert(text, name) if convert else text)
            for job, (model, purpose) in expected.items():
                if source == "broker":
                    self.check_ticket_job(found[job], f"{name}: job {job}", found[model], purpose)
                else:
                    self.assertNotIn(job, found, name)

    def test_a_model_never_shares_a_job_with_a_github_credential(self):
        """The workflows as they are, held to what business.yml says about
        where the Claude token comes from."""
        source = own_business().accounts_source
        for name in self.MODEL_JOBS:
            self.assertEqual(account_source.form(workflows()[name], name), source, f"{name}: run scripts/account_source.py --write")
        for name in set(workflows()) - set(self.MODEL_JOBS):
            self.assertEqual(account_source.form(workflows()[name], name), source if name in self.MIRROR_JOBS or name in self.WAKE_JOBS or name in self.SESSIONS_JOBS
                             or name in self.OBSERVE_JOBS else "none", name)
        self.check_form(source)

    # CLAUDE_CODE_SUBPROCESS_ENV_SCRUB, per job that runs Claude Code. "1":
    # the CLI keeps credentials out of the environment of every process its
    # tools start and runs them under bubblewrap. The author's agent says
    # "0": with "1" the pinned CLI forces the permission mode back to
    # `default` and plants stand-in files in the checkout (docs/security.md).
    SCRUB = {("work.yml", "agent"): "0", ("work.yml", "claude"): "1", ("review.yml", "claude"): "1", ("schedule.yml", "model"): "1", ("desk.yml", "desk"): "0"}

    def check_scrub(self, convert=None):
        seen = set()
        for name, text in workflows().items():
            text = convert(text, name) if convert and name in self.MODEL_JOBS else text
            for job, body in jobs(text).items():
                plain = code(body)
                found = re.findall(r'(?m)^ *CLAUDE_CODE_SUBPROCESS_ENV_SCRUB: (.*)$', plain)
                expected = self.SCRUB.get((name, job))
                if expected is None:
                    self.assertEqual(found, [], f"{name}: job {job} runs no model")
                    continue
                seen.add((name, job))
                where = f"{name}: job {job}"
                # Once, on the step that runs the model, next to its token.
                self.assertEqual(found, [f'"{expected}"'], where)
                steps = self.steps(plain)
                (model,) = [step for step in steps if re.search(r"(work|schedule)\.py\" run$|review\.py\" claude$|desk_run\.py\"$", step, re.M)]
                self.assertIn(f'CLAUDE_CODE_SUBPROCESS_ENV_SCRUB: "{expected}"', model, where)
                # With "1" the CLI does not start without bubblewrap: the
                # runner check in the unpack step installs it if missing.
                unpack = next(step for step in steps if "sha256sum -c" in step)
                self.assertEqual(unpack.count("ensure-runner.sh\" --bubblewrap"), 1 if expected == "1" else 0, where)
        self.assertEqual(seen, set(self.SCRUB))

    def test_every_job_that_runs_claude_code_says_how_its_tools_see_the_environment(self):
        self.check_scrub()
        self.check_scrub(account_source.to_broker)
        self.check_scrub(account_source.to_github_secrets)
        self.assertEqual({(name, job) for name, names in self.MODEL_JOBS.items() for job in names}, set(self.SCRUB))

    def test_the_tool_and_the_tests_name_the_same_jobs(self):
        for name, specs in account_source.SPECS.items():
            gate = {account_source.GATE[name][1]: (account_source.GATE[name][0], account_source.GATE_PURPOSE)} if name in account_source.GATE else {}
            self.assertEqual({**{ticket: (model, purpose) for model, ticket, purpose in specs}, **gate}, self.TICKET_JOBS[name], name)
            self.assertEqual(tuple(model for model, _ticket, _purpose in specs), self.MODEL_JOBS[name], name)
        self.assertEqual(set(account_source.SPECS), set(self.MODEL_JOBS))
        self.assertEqual(account_source.MIRROR, self.MIRROR_JOBS)
        self.assertEqual({name: model for name, (model, _ticket) in account_source.GATE.items()}, self.GATE_JOBS)

    def test_the_rules_hold_for_both_token_sources(self):
        """A business without a lab sets `accounts.source: github-secrets` and
        runs scripts/account_source.py --write. Both forms of every workflow
        are checked here, whichever one is on disk, and going there and back
        changes nothing."""
        self.check_form("broker", account_source.to_broker)
        self.check_form("github-secrets", account_source.to_github_secrets)
        for name in self.MODEL_JOBS:
            text = workflows()[name]
            broker, secret = account_source.to_broker(text, name), account_source.to_github_secrets(text, name)
            self.assertEqual((account_source.form(broker, name), account_source.form(secret, name)), ("broker", "github-secrets"), name)
            self.assertNotEqual(broker, secret, name)
            self.assertEqual(account_source.to_broker(secret, name), broker, name)
            self.assertEqual(account_source.to_github_secrets(broker, name), secret, name)
            self.assertIn(text, (broker, secret), name)
            # Only the model jobs differ, and the ticket jobs come and go; a
            # doctor's observe job differs by its one permission.
            changed = set(self.MODEL_JOBS[name]) | set(self.TICKET_JOBS[name]) | ({self.GATE_JOBS[name]} if name in self.GATE_JOBS else set())
            if name in self.OBSERVE_JOBS:
                changed.add(self.OBSERVE_JOBS[name])
            for held in (self.READER_JOBS, self.LATE_READER_JOBS):
                if name in held:
                    changed.add(held[name])
                    job = held[name]
                    self.assertEqual(jobs(broker)[job].replace(account_source.READER_PERMISSION, "", 1), jobs(secret)[job], name)
                    self.assertEqual(re.findall(self.PERMISSION, account_source.READER_PERMISSION), [("id-token", "write")])
            if name in self.KEEP_JOBS:
                changed.add(self.KEEP_JOBS[name])
                job = self.KEEP_JOBS[name]
                self.assertEqual(jobs(broker)[job].replace(account_source.KEEP_PERMISSION, "", 1), jobs(secret)[job], name)
                self.assertEqual(re.findall(self.PERMISSION, account_source.KEEP_PERMISSION), [("id-token", "write")])
            self.assertEqual(set(jobs(broker)) - set(jobs(secret)), set(self.TICKET_JOBS[name]), name)
            def without_the_next_jobs_comment(body):
                lines = body.split("\n")
                while lines and (not lines[-1].strip() or lines[-1].startswith("  #")):
                    lines.pop()
                return lines

            for job in set(jobs(secret)) - changed:
                self.assertEqual(without_the_next_jobs_comment(jobs(broker)[job]), without_the_next_jobs_comment(jobs(secret)[job]), f"{name}: job {job}")
            if name in self.OBSERVE_JOBS:
                job = self.OBSERVE_JOBS[name]
                permission = account_source.OBSERVE_PERMISSIONS[name]
                self.assertEqual(without_the_next_jobs_comment(jobs(broker)[job].replace(permission, "", 1)),
                                 without_the_next_jobs_comment(jobs(secret)[job]), name)
                self.assertEqual(re.findall(self.PERMISSION, permission), [("id-token", "write")])
            # With the secret there is no identity token and no ticket anywhere.
            self.assertNotIn("id-token", code(secret), name)
            for needle in (".outputs.ticket", "ACCOUNT_TICKET", "account_ticket.py", "TICKET_PURPOSE"):
                self.assertNotIn(needle, code(secret), name)

    def test_the_tick_has_both_forms_too(self):
        """With the broker the tick's job mirrors the status feed there and
        fetches and answers the lead's requests: three steps and one
        permission more. Without one, all are absent and the job may do
        exactly what it could before the mirror existed."""
        for name, job in self.MIRROR_JOBS.items():
            text = workflows()[name]
            broker, secret = account_source.to_broker(text, name), account_source.to_github_secrets(text, name)
            self.assertEqual((account_source.form(broker, name), account_source.form(secret, name)), ("broker", "github-secrets"), name)
            self.assertNotEqual(broker, secret, name)
            self.assertEqual(account_source.to_broker(secret, name), broker, name)
            self.assertEqual(account_source.to_github_secrets(broker, name), secret, name)
            self.assertEqual(account_source.convert(secret, name, "broker"), broker, name)
            self.assertEqual(account_source.convert(broker, name, "github-secrets"), secret, name)
            self.assertIn(text, (broker, secret), name)
            self.check_mirror_job(jobs(broker)[job], f"{name}: job {job} (broker)")
            # The two differ by exactly the six pieces.
            self.assertEqual(broker.replace(account_source.MIRROR_PERMISSION, "", 1).replace(account_source.MIRROR_STEP, "", 1).replace(account_source.SESSIONS_STEP, "", 1)
                             .replace(account_source.LEAD_FETCH_STEP, "", 1).replace(account_source.LEAD_REPORT_STEP, "", 1)
                             .replace(account_source.PLANE_FETCH_STEP, "", 1).replace(account_source.PLANE_REPORT_STEP, "", 1)
                             .replace(account_source.TRACKER_CREATE_STEP, "", 1).replace(account_source.LEDGERS_FETCH_STEP, "", 1)
                             .replace(account_source.LEAD_WRITE_PERMISSION, "      contents: read\n", 1), secret, name)
            self.assertEqual(re.findall(self.PERMISSION, account_source.MIRROR_PERMISSION), [("id-token", "write")])
            for piece in (account_source.MIRROR_STEP, account_source.LEAD_FETCH_STEP, account_source.LEAD_REPORT_STEP, account_source.PLANE_FETCH_STEP,
                          account_source.PLANE_REPORT_STEP, account_source.TRACKER_CREATE_STEP, account_source.LEDGERS_FETCH_STEP):
                self.assertEqual(piece.count("\n      - name: ") + piece.startswith("      - name: "), 1, "one step")
            # Without the broker: no identity token, no mirror, no lead, no broker address used for one.
            plain = code(secret)
            for needle in ("id-token", "feed_mirror.py", "Mirror the status feed", "lead_tick.py", "Fetch the lead", "Tell the lead",
                           "tickets_tick.py", "Fetch the ready tracker", "Tell the trackers", "session_tick.py", "ledgers_fetch.py", "Fetch the ledgers",
                           "upload-artifact"):
                self.assertNotIn(needle, plain.replace(self.PLAN_KEPT_UPLOAD, ""), f"{name}: {needle}")
            # The steps that may fail without failing the tick in both forms:
            # writing down what Plan cost (a measurement), and fetching and
            # keeping Plan's answers (without them every read is a full one).
            self.assertEqual(plain.count("continue-on-error"), 3, name)
            self.assertEqual((plain.count(self.PLAN_KEPT_FETCH), plain.count(self.PLAN_KEPT_UPLOAD)), (1, 1), name)
            self.assertIn("      - name: Write down what Plan cost\n        if: (!cancelled())\n        continue-on-error: true\n", plain, name)
            self.assertEqual(re.findall(self.PERMISSION, secret), self.TICK_GRANTS, name)
            self.assertEqual(self.mirror_jobs(name, secret), set())
            self.assertEqual(self.mirror_jobs(name, broker), {job})
            # Why the permission is there is said where it is granted.
            granted = broker.split("      id-token: write\n")[0].split("      issues: write\n")[1]
            self.assertTrue(all(line.startswith("      # ") for line in granted.splitlines()), name)
            for words in ("accounts.source: broker", "Mirror the status feed into", "Fetch the lead's", "Fetch the ready tracker items", "trackers' tokens", "identity token",
                          "no", "ticket", "runs no model", "target repository"):
                self.assertIn(words, " ".join(line.strip("# ") for line in granted.splitlines()), words)

    def test_a_tick_that_is_half_one_form_is_refused(self):
        name = "tick.yml"
        text = workflows()[name]
        broker, secret = account_source.to_broker(text, name), account_source.to_github_secrets(text, name)
        permission, step = account_source.MIRROR_PERMISSION, account_source.MIRROR_STEP
        run = '        run: python3 scripts/feed_mirror.py "$RUNNER_TEMP/feed.json"\n'
        update = '        run: python3 scripts/status.py --update "$RUNNER_TEMP/plan.json" --feed-out "$RUNNER_TEMP/feed.json" --ledgers "$RUNNER_TEMP/ledgers.json"\n'
        self.assertEqual((broker.count(run), secret.count(update)), (1, 1))
        broken = {
            "the permission without the step": broker.replace(step, "", 1),
            "the step without the permission": broker.replace(permission, "", 1),
            "the permission with no reason given": secret.replace("      issues: write\n", "      issues: write\n      id-token: write\n", 1),
            "the permission for the whole workflow": secret.replace("permissions: {}\n", "permissions:\n  id-token: write\n", 1),
            "an edited step": broker.replace(run, run.replace("feed.json", "plan.json"), 1),
            "a step that also holds the App's token": broker.replace("          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}\n" + run,
                                                                     "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}\n          WRITE_TOKEN: ${{ steps.write-token.outputs.token }}\n" + run, 1),
            "a step that holds the workflow's token": broker.replace("          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}\n" + run,
                                                                     "          AGENT_BROKER_URL: ${{ vars.AGENT_BROKER_URL }}\n          CONTROL_TOKEN: ${{ github.token }}\n" + run, 1),
            "a step that may fail the tick": broker.replace("        continue-on-error: true\n", "", 1),
            "a step with no time limit": broker.replace("        timeout-minutes: 2\n", "", 1),
            "the step twice": broker.replace(step, step + step, 1),
            "the step somewhere else": broker.replace(step, "", 1).replace("      - name: Act\n", step + "      - name: Act\n", 1),
            "the script in another step": secret.replace(update, '        run: |\n  ' + update[len("        run: "):-1].join(("        ", "\n")) + '          python3 scripts/feed_mirror.py "$RUNNER_TEMP/feed.json"\n', 1),
            "a second identity grant": broker + "\n# x\n      id-token: write\n",
            "a ticket job's step": broker.replace(run, run + "\n      - name: T\n        run: python3 scripts/account_ticket.py\n", 1),
            "an account's environment": broker.replace("    environment: agents\n", "    environment: agent-account-1\n", 1),
            "the lead's fetch without the rest": secret.replace("      - name: Plan\n", account_source.LEAD_FETCH_STEP + "      - name: Plan\n", 1),
            "the lead's report without the rest": secret.replace("      - name: Remove the plan", account_source.LEAD_REPORT_STEP + "      - name: Remove the plan", 1),
            "the broker form without the lead's fetch": broker.replace(account_source.LEAD_FETCH_STEP, "", 1),
            "the broker form without the lead's report": broker.replace(account_source.LEAD_REPORT_STEP, "", 1),
            "the lead's fetch after the plan": broker.replace(account_source.LEAD_FETCH_STEP, "", 1).replace("      - name: Act\n", account_source.LEAD_FETCH_STEP + "      - name: Act\n", 1),
            "the lead's fetch holding the read token": broker.replace('        run: python3 scripts/lead_tick.py fetch', "          GH_TOKEN: ${{ steps.read-token.outputs.token }}\n        run: python3 scripts/lead_tick.py fetch", 1),
            "the lead's script in another step": broker.replace(run, run.replace("feed_mirror.py \"$RUNNER_TEMP/feed.json\"", "lead_tick.py fetch x"), 1),
            "Plane's fetch without the rest": secret.replace("      - name: Plan\n", account_source.PLANE_FETCH_STEP + "      - name: Plan\n", 1),
            "Plane's report without the rest": secret.replace("      - name: Remove the plan", account_source.PLANE_REPORT_STEP + "      - name: Remove the plan", 1),
            "the broker form without Plane's fetch": broker.replace(account_source.PLANE_FETCH_STEP, "", 1),
            "the broker form without Plane's report": broker.replace(account_source.PLANE_REPORT_STEP, "", 1),
            "Plane's fetch holding the read token": broker.replace('        run: python3 scripts/tickets_tick.py fetch', "          GH_TOKEN: ${{ steps.read-token.outputs.token }}\n        run: python3 scripts/tickets_tick.py fetch", 1),
            "Plane's report holding the write token": broker.replace('        run: python3 scripts/tickets_tick.py report', "          WRITE_TOKEN: ${{ steps.write-token.outputs.token }}\n        run: python3 scripts/tickets_tick.py report", 1),
        }
        for label, changed in broken.items():
            self.assertNotIn(changed, (broker, secret), label)
            with self.assertRaises(account_source.FormError, msg=label):
                account_source.form(changed, name)
            with self.assertRaises(account_source.FormError, msg=label):
                account_source.convert(changed, name, "broker")
            with self.assertRaises(account_source.FormError, msg=label):
                account_source.convert(changed, name, "github-secrets")

    def test_a_workflow_that_is_half_one_form_is_refused(self):
        name = "work.yml"
        text = workflows()[name]
        broker, secret = account_source.to_broker(text, name), account_source.to_github_secrets(text, name)
        half = broker.replace(account_source.BROKER_TOKEN, account_source.SECRET_TOKEN, 1)
        model_with_identity = broker.replace("    permissions: {}\n", "    permissions:\n      id-token: write\n", 1)
        other_job = secret.replace("      contents: read\n", "      contents: read\n      id-token: write\n", 1)
        by_hand = secret.replace(account_source.SECRET_TOKEN, account_source.SECRET_TOKEN + "          OTHER: ${{ steps.account.outputs.token }}\n", 1)
        second_use = broker.replace(account_source.BROKER_TOKEN, account_source.BROKER_TOKEN + "          COPY: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}\n", 1)
        ticket_elsewhere = broker.replace("          HANDOFF_SHA256:", "          TICKET: ${{ needs.ticket.outputs.ticket }}\n          HANDOFF_SHA256:", 1)
        edited_ticket_job = broker.replace("        run: python3 scripts/account_ticket.py\n", "        run: python3 scripts/account_ticket.py --verbose\n", 1)
        one_ticket_job = account_source._to_broker(secret, name).replace("  ticketreview:", "  ticketreviewx:", 1)
        model_in_environment = broker.replace("    name: Agent\n", "    name: Agent\n    environment: agent-account-${{ inputs.account }}\n", 1)
        for label, broken in (("half", half), ("model with identity", model_with_identity), ("other job", other_job), ("by hand", by_hand), ("second use", second_use),
                              ("ticket elsewhere", ticket_elsewhere), ("edited ticket job", edited_ticket_job), ("one ticket job", one_ticket_job),
                              ("model in environment", model_in_environment)):
            self.assertNotIn(broken, (broker, secret), label)
            with self.assertRaises(account_source.FormError, msg=label):
                account_source.form(broken, name)
            with self.assertRaises(account_source.FormError, msg=label):
                account_source.convert(broken, name, "broker")
        with self.assertRaises(account_source.FormError):
            account_source.form(workflows()["tick.yml"] + "\n# x\n      id-token: write\n", "tick.yml")

    def steps(self, body):
        return body.split("\n      - ")

    def test_every_artifact_is_fetched_by_id_from_a_job_that_succeeded_and_checked(self):
        """Every download in every workflow. By name is never allowed: the
        agent's job (or anyone holding its upload token) can upload a name
        first. Each one goes by the artifact id that the uploading step
        reported, only after that job succeeded; and what a job of ours made
        is read only after its hash matched the one that job announced."""
        seen = 0
        for name, text in workflows().items():
            all_jobs = jobs(text)
            for job, body in all_jobs.items():
                steps = self.steps(body)
                for index, step in enumerate(steps):
                    if "actions/download-artifact@" not in step:
                        continue
                    seen += 1
                    where = f"{name}: job {job}"
                    options = dict(re.findall(r"(?m)^          ([a-z-]+): (.*)$", step))
                    if "run-id" in options:
                        # One download fetches another run's artifact: in a
                        # fix round, the prepare job takes the agent archive
                        # of the round before (docs/how-it-works.md, "Fix
                        # rounds"). By id, from the run and the id the first
                        # step read from the run's inputs (bound to its line
                        # in the run ledger by the start check), never with
                        # an empty id, and opened only by work.py prepare,
                        # after its hash matched the one that round's verify
                        # job announced (carried in `prior`).
                        self.assertEqual((name, job), ("work.yml", "prepare"), f"{where}: no other download reaches into another run")
                        with open(os.path.join(ROOT, "scripts", "work.py"), encoding="utf-8") as handle:
                            source = handle.read()
                        condition = " ".join(re.findall(r"(?m)^        if: (.*)$", step))
                        self.assertIn("steps.preflight.outputs.prior_run != ''", condition, where)
                        self.assertNotIn("tar -x", body, where)
                        if options.get("path") == "${{ runner.temp }}/prior-session":
                            # The writer's session the round before kept (docs/how-it-works.md,
                            # "The writer's session"): from the same run, by the id `prior`
                            # carries; never opened here, only hashed and handed on whole to
                            # the agent job when the hash is the one `prior` carries.
                            self.assertEqual(options, {"artifact-ids": "${{ steps.preflight.outputs.prior_session }}", "run-id": "${{ steps.preflight.outputs.prior_run }}",
                                                       "github-token": "${{ github.token }}", "path": "${{ runner.temp }}/prior-session"}, where)
                            self.assertIn("steps.preflight.outputs.prior_session != ''", condition, f"{where}: never with an empty id")
                            reader = source.split("def hand_session(", 1)[1].split("\ndef ", 1)[0]
                            self.assertLess(reader.index('digest != prior["session"]["sha256"]'), reader.index("shutil.copy("), where)
                            self.assertNotIn("handoff.take(", reader, f"{where}: nothing in it is read in this job")
                            continue
                        self.assertEqual(options, {"artifact-ids": "${{ steps.preflight.outputs.prior_artifact }}", "run-id": "${{ steps.preflight.outputs.prior_run }}",
                                                   "github-token": "${{ github.token }}", "path": "${{ runner.temp }}/prior"}, where)
                        self.assertIn("steps.preflight.outputs.prior_artifact != ''", condition, f"{where}: never with an empty id")
                        reader = source.split("def take_prior(", 1)[1].split("\ndef ", 1)[0]
                        self.assertLess(reader.index('handoff.sha256(tar) != prior["sha256"]'), reader.index("handoff.take("), f"{where}: its hash is checked before anything in it is read")
                        continue
                    self.assertEqual(sorted(options), ["artifact-ids", "path"], f"{where}: by id and nothing else (no name, no pattern, no other run)")
                    match = re.fullmatch(r"\$\{\{ needs\.([a-z_]+)\.outputs\.([a-z_]+) \}\}", options["artifact-ids"])
                    self.assertTrue(match, f"{where}: the id must be the uploading job's output")
                    producer, output = match.groups()
                    # The writer's session has its own upload step (`upload_session`); everything else, `upload`.
                    # The security ghost's second archive from prepare, for the scan job, has its own (`upload_scan`).
                    uploader = {"session_id": "upload_session", "scan_in_id": "upload_scan"}.get(output, "upload")
                    self.assertRegex(all_jobs[producer], rf"(?m)^      {output}: \$\{{\{{ steps\.{uploader}\.outputs\.artifact-id \}}\}}$", f"{where}: {producer}.{output} must be what its upload step reported")
                    self.assertRegex(all_jobs[producer], rf"(?m)^        id: {uploader}\n(        if: .*\n)?        uses: actions/upload-artifact@", where)
                    condition = " ".join(re.findall(r"(?m)^    if: (.*)$", body) + re.findall(r"(?m)^        if: (.*)$", step))
                    if producer in self.SANDBOX_JOBS.get(name, ()) and name == "cache.yml":
                        # The caches' build (docs/caches.md): a sandbox with no
                        # credential, so its store is hostile data. Read by the
                        # scan job alone, after the build succeeded, its hash
                        # checked first, and opened only by sandbox_cache.py's scan.
                        self.assertEqual((name, job), ("cache.yml", "scan"), where)
                        self.assertIn(f"needs.{producer}.result == 'success'", condition, where)
                        self.assertIn(f"needs.{producer}.outputs.{output} != ''", condition, where)
                        following = steps[index + 1]
                        self.assertIn("EXPECTED_SHA256: ${{ needs.build.outputs.out_sha256 }}", following, where)
                        self.assertIn("sha256sum -c", following, where)
                        self.assertNotIn('tar -xf "$RUNNER_TEMP/cache-out.tar"', body, where)
                        continue
                    if producer in self.SANDBOX_JOBS.get(name, ()):
                        # The tests' result (docs/how-it-works.md, "Tests before
                        # the gate"): red tests fail that job on purpose, so the
                        # review job reads it after a failure. Hostile, like a
                        # model's: by id, opened only by work.py's reader.
                        self.assertIn((name, job), (("work.yml", "review"), ("work.yml", "gate")), where)
                        if job == "gate":
                            # The contract's checks (EXAMPLE-742): green, their results go to the gate as the system's facts,
                            # read field by field by work.py's `qa_facts`.
                            self.assertIn(f"needs.{producer}.result == 'success'", condition, where)
                            self.assertIn(f"needs.{producer}.outputs.{output} != ''", condition, where)
                            self.assertIn("TESTS_TAR: ${{ runner.temp }}/tests/tests-out.tar", body, where)
                            self.assertNotIn("tar -x ", step, where)
                            continue
                        self.assertIn(f"needs.{producer}.result == 'failure'", condition, where)
                        self.assertIn(f"needs.{producer}.outputs.{output} != ''", condition, where)
                        self.assertNotIn("tar -x", body, where)
                        self.assertNotIn("sha256sum", body, where)
                        self.assertIn("TESTS_TAR: ${{ runner.temp }}/tests/tests-out.tar", body, where)
                        continue
                    self.assertIn(f"needs.{producer}.result == 'success'", condition, f"{where}: only after {producer} succeeded, never 'always() and the file is there'")
                    # With an empty id the action would download every
                    # artifact of the run, the agent's own uploads included.
                    self.assertIn(f"needs.{producer}.outputs.{output} != ''", condition, f"{where}: never with an empty id")
                    if producer in self.MODEL_JOBS.get(name, ()) and job in self.SANDBOX_JOBS.get(name, ()):
                        # The tests job (docs/how-it-works.md, "Tests before the
                        # gate") holds no credential at all, like the model's job
                        # whose commits it tests: it checks the hash the verify
                        # job announced, and only then runs anything.
                        self.assertRegex(body, r"(?m)^    permissions: \{\}$", where)
                        following = steps[index + 1]
                        self.assertIn("EXPECTED_SHA256: ${{ needs.verify.outputs.handoff_sha256 }}", following, where)
                        self.assertIn("sha256sum -c", following, where)
                    elif producer in self.MODEL_JOBS.get(name, ()):
                        # A model's job made it: hostile. It is only ever
                        # opened by the scripts' own careful reader.
                        self.assertNotIn("tar -x", body, where)
                        self.assertNotIn("sha256sum", body, where)
                    else:
                        # The first step after it that is not another download (the file
                        # job fetches the prepare job's archive and a security scan's
                        # findings in a row, and its one script opens both by hash).
                        following = next(step for step in steps[index + 1:] if "actions/download-artifact@" not in step)
                        announced = re.search(rf"needs\.{producer}\.outputs\.([a-z_]*sha256)", following)
                        self.assertTrue(announced, f"{where}: the step right after the download must check the hash {producer} announced")
                        self.assertRegex(all_jobs[producer], rf"(?m)^      {announced.group(1)}: \$\{{\{{ steps\.[a-z]+\.outputs\.{announced.group(1)} \}}\}}$", where)
                        if "sha256sum -c" in following and "tar -x" not in following:
                            # The writer's session, in the agent job: checked, then moved
                            # whole where the run step's reader (restore_session) takes it;
                            # a mismatch leaves no file, and the round starts cold.
                            # The security scan's one findings file, in the model job:
                            # checked, then moved where the script reads it (which checks
                            # the hash again and every finding's shape).
                            # The caches' checked store, in the publish job: checked, then
                            # moved whole; sandbox_cache.py `publish` sends it and never unpacks it.
                            # The ledgers a `ledgers` job fetched (EXAMPLE-732, slice 4), in its run's first
                            # job: checked, then moved where the scripts read it (which check that it
                            # names this run and that job, agentlib/ledgerread.py `use_file`).
                            self.assertTrue((name, job, output) in (("work.yml", "agent", "session_id"), ("cache.yml", "publish", "ok_id"),
                                                                    ("work.yml", "prepare", "out_id"), ("review.yml", "review", "out_id"),
                                                                    ("schedule.yml", "prepare", "out_id"))
                                            or (name, job, producer, output) == ("schedule.yml", "model", "scan", "out_id"), where)
                            self.assertLess(following.index("sha256sum -c"), following.index("mv "), where)
                        elif "sha256sum -c" in following:
                            self.assertLess(following.index("sha256sum -c"), following.index("tar -x"), f"{where}: checked before it is unpacked")
                        elif "schedule.py tickets" in following:
                            # A doctor's collection, in the job that also
                            # holds the model's answer: opened by the script
                            # (agentlib/handoff.unpack_verified), never by tar.
                            # A security scan's findings: read by the same script
                            # only when their hash is the one the scan job announced.
                            self.assertIn("IN_SHA256: ${{ needs.prepare.outputs.in_sha256 }}", following, where)
                            if producer == "scan":
                                self.assertIn("SCAN_SHA256: ${{ needs.scan.outputs.out_sha256 }}", following, where)
                        elif producer == self.LATE_READER_JOBS.get(name):
                            # The ledgers a work run's `ledgers_publish` job fetched
                            # (EXAMPLE-1276), in its publish job, which also holds the
                            # agent's archive: no shell hashes or moves it; the script
                            # reads it only with the hash that job announced
                            # (agentlib/ledgerread.py `use_file`, `sha256`).
                            self.assertEqual((name, job), ("work.yml", "finish"), where)
                            self.assertIn("LEDGERS_SHA256: ${{ needs.ledgers_publish.outputs.out_sha256 }}", following, where)
                            self.assertIn("work.py finish", following, where)
                        elif producer == self.GATE_JOBS.get(name):
                            # The gate's verdict (agents #408): opened by the
                            # script (agentlib/handoff.unpack_verified) after
                            # its hash matched, by the job that records it.
                            self.assertIn("GATE_SHA256: ${{ needs.gate.outputs.out_sha256 }}", following, where)
                            self.assertIn({"work.yml": "work.py review", "review.yml": "review.py report"}[name], following, where)
                        else:
                            self.assertIn("PROMPT_SHA256: ${{ needs.verify.outputs.prompt_sha256 }}", following, where)
                            self.assertIn("work.py review", following, where)
        # 17 (agents #408): in work.yml the gate's job fetches the prompt and the review job the gate's verdict;
        # in review.yml the gate's job fetches the review job's work, and the report job the gate's verdict.
        # 20: the tests job fetches the prepared checkout and the agent's commits, and the review job the tests' result.
        # 23: the writer's session: the prepare job fetches the one the round before kept, the agent job
        # the one the prepare job checked, and the finish job the one the agent kept, to hash it.
        # 24: the gate's job fetches the tests job's result too, for the contract's QA facts (EXAMPLE-742).
        # 27: the security ghost's scan job fetches the prepare job's bundles, and the model and file jobs the scan's findings.
        # 31: the caches' four (cache.yml).
        # 34: each work, review and schedule run's first job fetches its `ledgers` job's file (EXAMPLE-732, slice 4).
        # 35: a work run's publish job fetches its `ledgers_publish` job's file (EXAMPLE-1276).
        self.assertEqual(seen, 35, "a new download must be added to this test's count on purpose")

    def test_the_writers_session_reaches_only_the_writer(self):
        """The writer's session (docs/how-it-works.md, "The writer's
        session"): kept by the agent job, hashed by the finish job, handed on
        by the next round's prepare job to its agent job. No job that checks,
        tests or reviews the change ever fetches it or names it, so the
        reviewer's verdict is formed without the writer's conversation."""
        work = jobs(workflows()["work.yml"])
        for job in ("verify", "tests", "gateticket", "gate", "review", "ticketreview", "claude"):
            for word in ("session_id", "session_sha256", "agent-session-in", "agent-session-kept", "prior-session", "kept-session", "session-in"):
                self.assertNotIn(word, work[job], job)
        fetches = {job: [step for step in self.steps(body) if "actions/download-artifact@" in step and re.search(r"path: \$\{\{ runner\.temp \}\}/[a-z-]*session", step)]
                   for job, body in work.items()}
        self.assertEqual({job: len(found) for job, found in fetches.items() if found}, {"prepare": 1, "agent": 1, "finish": 1})
        for name, text in workflows().items():
            if name != "work.yml":
                self.assertNotIn("agent-session-kept", text, name)
                self.assertNotIn("agent-session-in", text, name)
        # The session goes up for one day, from the agent job (kept) and the prepare job (handed on), like the archive.
        for job, path in (("agent", "agent-session-kept.tar"), ("prepare", "agent-session-in.tar")):
            step = next(step for step in self.steps(work[job]) if "id: upload_session" in step)
            self.assertIn(f"path: ${{{{ runner.temp }}}}/{path}", step, job)
            self.assertIn("retention-days: 1", step, job)

    def test_the_scripts_are_told_which_jobs_succeeded(self):
        work = jobs(workflows()["work.yml"])
        for line in ("AGENT_RESULT: ${{ needs.agent.result }}", "VERIFY_RESULT: ${{ needs.verify.result }}", "REVIEW_RESULT: ${{ needs.review.result }}", "CLAUDE_RESULT: ${{ needs.claude.result }}",
                     "HANDOFF_SHA256: ${{ needs.verify.outputs.handoff_sha256 }}"):
            self.assertIn(line, work["finish"])
        self.assertIn("CLAUDE_RESULT: ${{ needs.claude.result }}", jobs(workflows()["review.yml"])["report"])
        self.assertIn("MODEL_RESULT: ${{ needs.model.result }}", jobs(workflows()["schedule.yml"])["file"])
        # No job that reads another job's work runs merely because a file
        # might be there.
        self.assertRegex(work["verify"], r"(?m)^    if: always\(\) && .*needs\.agent\.result == 'success' && ")
        self.assertRegex(work["review"], r"(?m)^    if: always\(\) && .*needs\.verify\.result == 'success' && needs\.verify\.outputs\.state == 'review' && ")
        self.assertRegex(work["claude"], r"(?m)^    if: always\(\) && .*needs\.verify\.result == 'success' && needs\.review\.result == 'success' && needs\.review\.outputs\.state == 'second' && ")

    def test_artifact_names_carry_a_suffix_made_for_this_run(self):
        for name, text in workflows().items():
            uploads = text.split("actions/upload-artifact@")[1:]
            for step in uploads:
                if name == "tick.yml" and any(("actions/upload-artifact@" + step).startswith(fixed.split("uses: ", 1)[1])
                                              for fixed in (self.SESSIONS_UPLOAD, self.PLAN_KEPT_UPLOAD)):
                    # The tick's file for the session store's run: the tick's run
                    # has one job, which runs no model, so no other job of it can
                    # upload under the name first; the reader takes it by the
                    # run's id from runs of tick.yml that check out.
                    continue
                if name == "work.yml" and KEPT_UPLOAD in step:
                    # Kept work (docs/how-it-works.md, "Kept work and the review cap"):
                    # kept-<repo>-<issue>-<attempt>, from the finish step, and the suffix.
                    self.assertRegex(step.split("\n      - name:")[0], r"(?m)^          name: \$\{\{ steps\.finish\.outputs\.keep_name \}\}-(session-)?\$\{\{ needs\.prepare\.outputs\.suffix \}\}$")
                    continue
                self.assertRegex(step.split("\n      - name:")[0], r"(?m)^          name: [a-z-]+-\$\{\{ (needs\.[a-z]+|steps\.[a-z]+)\.outputs\.suffix \}\}$", name)
            if name in self.MODEL_JOBS:
                self.assertGreaterEqual(len(uploads), 2, name)

    def test_a_model_jobs_only_output_is_the_id_of_its_artifact(self):
        for name, job in ((name, job) for name, names in self.MODEL_JOBS.items() for job in names):
            body = jobs(workflows()[name])[job]
            if (name, job) != ("work.yml", "agent"):
                self.assertRegex(body, r"(?m)^    outputs:\n      out_id: \$\{\{ steps\.upload\.outputs\.artifact-id \}\}\n    defaults:", f"{name}: job {job}")
            uses = re.findall(rf"needs\.{job}\.outputs\.([a-z_]+)", workflows()[name])
            self.assertTrue(uses)
            if (name, job) == ("work.yml", "agent"):
                # And the id of the writer's session it kept (docs/how-it-works.md,
                # "The writer's session"): an artifact id, which its upload step
                # reported, used to fetch that artifact and nothing else.
                self.assertRegex(body, r"(?m)^    outputs:\n      out_id: \$\{\{ steps\.upload\.outputs\.artifact-id \}\}\n(      #.*\n)*"
                                       r"      session_id: \$\{\{ steps\.upload_session\.outputs\.artifact-id \}\}\n    defaults:")
                self.assertEqual(set(uses), {"out_id", "session_id"}, f"{name}: nothing else a model's job says travels as a job output")
                for line in workflows()[name].splitlines():
                    if "needs.agent.outputs.session_id" in line:
                        self.assertRegex(line, r"^          artifact-ids: |^ +if: .*needs\.agent\.outputs\.session_id != ''|^          AGENT_SESSION_ID: \$\{\{ needs\.agent\.outputs\.session_id \}\}$", line)
            else:
                self.assertEqual(set(uses), {"out_id"}, f"{name}: nothing else a model's job says travels as a job output")
            for line in workflows()[name].splitlines():
                if f"needs.{job}.outputs.out_id" in line:
                    if (name, line) == ("work.yml", "          AGENT_OUT_ID: ${{ needs.agent.outputs.out_id }}"):
                        # The finish job names the agent's archive for the
                        # next fix round, whose prepare job fetches it: still
                        # one thing, fetching that artifact, and only after
                        # its hash matched the verify job's (`prior`).
                        self.assertIn(line, jobs(workflows()[name])["finish"])
                        continue
                    self.assertRegex(line, rf"^          artifact-ids: |^ +if: .*needs\.{job}\.outputs\.out_id != ''", "and that id is used for one thing: fetching the artifact")
        with open(os.path.join(ROOT, "scripts", "work.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertEqual(source.count('env("AGENT_OUT_ID")'), 3, "read in three places: to name it for the next round (start_round), to keep it "
                                                                 "(step 8), and, only as present or not, to know the model handed its work on "
                                                                 "(never \"did not start\" for a model that finished)")
        self.assertIn('elif agent_result != "success" and env("AGENT_OUT_ID"):', source, "the third read is a presence test, nothing more")

    def check_gate_job(self, name, job, body, broker):
        """The gate's job: an empty job token, no GitHub credential and no
        Claude token in either form; with the broker, no environment and its
        own ticket; with github-secrets, the `agents` environment for the one
        secret it names and no ticket."""
        where = f"{name}: job {job}"
        self.assertRegex(body, r"(?m)^    permissions: \{\}$", where)
        for needle in ("github.token", "GITHUB_TOKEN", "GH_TOKEN", "CONTROL_TOKEN", "create-github-app-token", "AGENT_APP", "CLAUDE_CODE_OAUTH_TOKEN", "id-token"):
            self.assertNotIn(needle, code(body), where)
        self.assertEqual(sorted(set(re.findall(r"secrets\.([A-Za-z0-9_]+)", code(body)))), [] if broker else ["REVIEW_GATEWAY_KEY"], where)
        if broker:
            self.assertNotIn("environment", code(body), where)
            self.assertIn("GATE_TICKET: ${{ needs.gateticket.outputs.ticket }}", body, where)
        else:
            self.assertRegex(body, r"(?m)^    environment: agents$", where)
            self.assertNotIn(".outputs.ticket", code(body), where)

    def test_jobs_with_github_credentials_never_hold_a_claude_token_or_run_a_model(self):
        for name, text in workflows().items():
            if name in PLAIN:
                continue
            tickets = self.ticket_jobs(name, text)
            for job, body in jobs(text).items():
                if job in self.MODEL_JOBS.get(name, ()):
                    continue
                where = f"{name}: job {job}"
                if job in self.SANDBOX_JOBS.get(name, ()) or job in self.SCANNER_JOBS.get(name, ()):
                    # No credential of any kind: an empty job token, no
                    # environment, no ticket, no key, no model.
                    self.assertRegex(body, r"(?m)^    permissions: \{\}$", where)
                    self.assertNotIn("environment:", code(body), where)
                    for needle in ("secrets.", ".outputs.ticket", "ACCOUNT_TICKET", "GATE_TICKET", "github.token", "token:", "work.py run", "account_token.py"):
                        self.assertNotIn(needle, code(body), where)
                    continue
                if job == self.GATE_JOBS.get(name):
                    self.check_gate_job(name, job, body, bool(tickets))
                    continue
                if job in tickets:
                    # Not in the `agents` environment: a ticket job holds no
                    # App key and no gateway key either.
                    self.assertNotIn("environment: agents", body, where)
                elif (name, job) == self.HEARTBEAT or (name, job) in self.SESSIONS_JOBS.items():
                    # In no environment at all: it holds its own job token and
                    # nothing else (`check_heartbeat_job`, `check_sessions_job`).
                    self.assertNotIn("environment", code(body), where)
                else:
                    self.assertRegex(body, r"(?m)^    environment: agents$", where)
                    for needle in (".outputs.ticket", "ACCOUNT_TICKET", "account_ticket.py"):
                        self.assertNotIn(needle, code(body), f"{where}: a ticket reaches the model's job and no other")
                self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", body, where)
                for model_step in ("work.py run", "schedule.py run", "review.py claude", "account_token.py", "steps.account"):
                    self.assertNotIn(model_step, body, where)

    def test_the_security_scan_holds_nothing_and_runs_only_on_the_scanner_pool(self):
        """docs/security-ghost.md: the scan job runs open scanners over our
        repositories' history. It holds no token of any kind, no environment
        and no secret, checks nothing out (its scripts come from the hashed
        archive), runs on the scanner pool and is skipped without it; and the
        variable that names the pool is read nowhere else but the prepare
        step (to bundle only when the scan will run)."""
        text = workflows()["schedule.yml"]
        body = code(jobs(text)["scan"])
        self.assertRegex(body, r"(?m)^    permissions: \{\}$")
        for banned in ("environment:", "secrets.", "github.token", "GH_TOKEN", "create-github-app-token", "actions/checkout", "id-token", ".outputs.ticket",
                       "schedule.py", "account_token.py", "CLAUDE"):
            self.assertNotIn(banned, body, banned)
        self.assertRegex(body, r"(?m)^    runs-on: \$\{\{ vars\.AGENT_SCANNER \}\}$")
        self.assertRegex(body, r"(?m)^    if: vars\.AGENTS_ENABLED == 'true' && vars\.AGENT_SCANNER != '' && needs\.prepare\.result == 'success' && ")
        self.assertIn('python3 "$RUNNER_TEMP/scan-area/control/scripts/security_scan.py" scan', body)
        self.assertEqual(set(re.findall(r"uses:\s*([A-Za-z0-9._/-]+)@", body)), {"actions/download-artifact", "actions/upload-artifact"})
        self.assertEqual([job for job, job_body in jobs(text).items() if "AGENT_SCANNER" in code(job_body)], ["prepare", "scan"])
        self.assertIn("          AGENT_SCANNER: ${{ vars.AGENT_SCANNER }}\n        run: python3 scripts/schedule.py prepare", code(jobs(text)["prepare"]))
        for name, other in workflows().items():
            if name != "schedule.yml":
                self.assertNotIn("AGENT_SCANNER", code(other), name)

    def test_no_secret_is_picked_by_a_computed_name(self):
        # A computed name would make GitHub hand the job every secret of its
        # environment. Each job names exactly the secrets it uses.
        for name, text in workflows().items():
            self.assertNotIn("secrets[", text, name)
            self.assertNotIn("toJSON(secrets", text.replace(" ", ""), name)
            self.assertNotIn("secrets: inherit", text, name)

    def test_review_only_jobs_skip_author_tickets_but_keep_review_credentials(self):
        work = jobs(account_source.to_broker(workflows()["work.yml"], "work.yml"))
        conditions = {job: re.search(r"(?m)^    if: (.*)$", work[job]).group(1)
                      for job in ("ticket", "agent", "verify", "gateticket")}
        conditions["exchange"] = re.search(r"id: account\n        if: (.*)", work["agent"]).group(1)
        default = {"vars.AGENTS_ENABLED": "true", "needs.prepare.result": "success", "needs.prepare.outputs.status": "ready",
                   "needs.prepare.outputs.in_id": "123", "needs.prepare.outputs.review_only": "true",
                   "needs.ticket.result": "skipped", "needs.ticket.outputs.ticket": "",
                   "needs.agent.result": "success", "needs.agent.outputs.out_id": "456",
                   "needs.verify.result": "success", "needs.verify.outputs.state": "review", "needs.verify.outputs.prompt_id": "789",
                   "needs.tests.result": "skipped"}

        def allowed(job, values, cancelled=False):
            expression = conditions[job]
            # Actions implicitly requires successful dependencies without a status function.
            if job == "agent" and "always()" not in expression and values["needs.ticket.result"] != "success":
                return False
            expression = re.sub(r"(?:vars|needs)\.[A-Za-z0-9_.]+", lambda m: repr(values[m.group(0)]), expression)
            expression = expression.replace("always()", "True").replace("!cancelled()", str(not cancelled))
            return bool(eval(expression.replace("&&", " and ").replace("||", " or "), {"__builtins__": {}}, {}))

        self.assertEqual({job: allowed(job, default) for job in conditions},
                         {"ticket": False, "agent": True, "verify": True, "gateticket": True, "exchange": False})
        for field, value in (("vars.AGENTS_ENABLED", "false"), ("needs.prepare.result", "failure"),
                             ("needs.prepare.outputs.status", "prior_gone"), ("needs.prepare.outputs.in_id", "")):
            with self.subTest(field=field):
                self.assertFalse(allowed("agent", dict(default, **{field: value})))
                self.assertFalse(allowed("ticket", dict(default, **{field: value})))
        self.assertFalse(allowed("agent", default, cancelled=True))
        for flag in ("false", "", "forged"):
            normal = dict(default, **{"needs.prepare.outputs.review_only": flag})
            self.assertTrue(allowed("ticket", normal))
            self.assertFalse(allowed("agent", normal))
            self.assertTrue(allowed("exchange", normal))
            normal.update({"needs.ticket.result": "success", "needs.ticket.outputs.ticket": "author-ticket"})
            self.assertTrue(allowed("agent", normal))
            normal["needs.ticket.outputs.ticket"] = ""
            self.assertFalse(allowed("agent", normal))

    def test_in_an_agent_run_only_the_finish_job_can_write_to_the_target(self):
        work = jobs(workflows()["work.yml"])
        self.assertEqual(sorted(set(work) - set(self.TICKET_JOBS["work.yml"])), ["agent", "claude", "finish", "gate", "ledgers", "ledgers_publish", "prepare", "review", "tests", "verify"])
        for job in ("prepare", "verify"):
            self.assertNotRegex(work[job], r"permission-[a-z-]+: write", job)
            self.assertRegex(work[job], r"permission-contents: read", job)
        self.assertNotIn("create-github-app-token", work["review"], "the review job holds no token for the target at all")
        self.assertNotIn("create-github-app-token", work["gate"], "nor the gate's job")
        self.assertEqual(sorted(re.findall(r"permission-([a-z-]+): write", work["finish"])), ["contents", "issues", "pull-requests"])
        self.assertIn("needs: [prepare, agent, verify, review, claude, ledgers_publish]", work["finish"])
        self.assertRegex(work["finish"], r"(?m)^    if: always\(\) && vars\.AGENTS_ENABLED == 'true' && needs\.prepare\.outputs\.start != ''$")
        condition = re.search(r"(?m)^    if: (.*)$", work["agent"]).group(1)
        base = "vars.AGENTS_ENABLED == 'true' && needs.prepare.result == 'success' && needs.prepare.outputs.status == 'ready' && needs.prepare.outputs.in_id != ''"
        self.assertIn(condition, (base, account_source.REVIEW_ONLY_PREFIX + base + account_source._suffix("ticket", True)))

    def test_the_review_stage_sits_between_the_agent_and_the_push(self):
        work = jobs(workflows()["work.yml"])
        self.assertIn("needs: [prepare, agent]", work["verify"])
        self.assertRegex(work["review"], r"needs\.verify\.outputs\.state == 'review'")
        self.assertRegex(work["review"], r"(?m)^    runs-on: \$\{\{ inputs\.review_runner \}\}$")
        self.assertRegex(work["claude"], r"needs\.review\.outputs\.state == 'second'")
        # The job that can push sees the verify job's commit and the review's
        # state, and nothing the model's job said through the environment.
        self.assertIn("VERIFIED_HEAD: ${{ needs.verify.outputs.head_sha }}", work["finish"])
        self.assertIn("REVIEW_STATE: ${{ needs.review.outputs.state }}", work["finish"])
        self.assertNotIn("LOCAL_NOTE", workflows()["work.yml"] + workflows()["review.yml"], "there is no fallback reviewer to pass a note to")

    def test_no_workflow_uses_a_cache(self):
        # A cache written by a model's job would be read by a job that holds
        # credentials.
        for name, text in workflows().items():
            code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
            self.assertNotIn("actions/cache", code, name)
            for setting in re.findall(r"(?m)^\s*(cache(?:-[a-z-]+)?):[ \t]*(.*)$", code):
                self.assertEqual(setting, ("cache", "false"), name)

    def test_artifacts_are_short_lived(self):
        kept = 0
        for name, text in workflows().items():
            for step in text.split("actions/upload-artifact@")[1:]:
                body = step.split("\n      - name:")[0]
                if name == "work.yml" and KEPT_UPLOAD in step:
                    # The one exception: the agent's archive of an attempt whose
                    # fix rounds ran out, kept 14 days so the next attempt can
                    # carry on from it; only when the finish step says so, and
                    # only the archive the verify job hashed. And the writer's
                    # session beside it, the bytes the finish job hashed.
                    kept += 1
                    self.assertIn("retention-days: 14", body)
                    self.assertTrue("path: ${{ runner.temp }}/out/agent-out.tar" in body
                                    or "path: ${{ runner.temp }}/kept-session/agent-session-kept.tar" in body, body)
                    continue
                self.assertIn("retention-days: 1", body, name)
        self.assertEqual(kept, 2)
        finish = jobs(workflows()["work.yml"])["finish"]
        keep = finish.split("      - name: Keep the work\n", 1)[1].split("\n      - name:")[0]
        self.assertIn("        if: steps.finish.outputs.keep == 'true'\n", keep)
        record = finish.split("      - name: Record the kept work\n", 1)[1].split("\n      - name:")[0]
        self.assertIn("KEPT_ID: ${{ steps.keep.outputs.artifact-id }}", record)
        keep_session = finish.split("      - name: Keep the writer's session with the work\n", 1)[1].split("\n      - name:")[0]
        self.assertIn("        if: steps.finish.outputs.keep == 'true' && steps.finish.outputs.keep_session == 'true'\n", keep_session)
        self.assertIn("KEPT_SESSION_ID: ${{ steps.keep_session.outputs.artifact-id }}", record)
        self.assertIn("run: python3 scripts/work.py kept", record)

    def test_runners_come_from_the_plan_never_from_a_literal_lab_label(self):
        allowed = {"${{ inputs.runner }}", "${{ inputs.review_runner }}", "${{ vars.AGENT_LANE || 'ubuntu-latest' }}", "ubuntu-latest",
                   # VECTOR's desk (docs/desk.md), started by a person: its trusted
                   # jobs on the lane, its machine on the lane's desk pool.
                   "${{ vars.AGENT_LANE }}", "${{ vars.AGENT_DESK }}", PAID,
                   # The security ghost's scan job (docs/security-ghost.md), on the lab's scanner pool.
                   "${{ vars.AGENT_SCANNER }}"}
        timer = "${{ vars.AGENT_TIMER }}"
        # The shell pool (the lab's docs/egress-proxy.md): for the jobs that
        # run a model and for no other job. Everything else of a run stays on
        # the lane, where no egress proxy sees its GitHub credentials.
        shell = {"${{ vars.AGENT_SHELL || inputs.runner }}", "${{ vars.AGENT_SHELL || inputs.review_runner }}",
                 # The author's: the wide shell label first for an `arch: any` repository.
                 "${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || inputs.runner }}"}
        model_jobs = {(name, job) for name, names in self.MODEL_JOBS.items() for job in names} | {(name, job) for name, names in self.SANDBOX_JOBS.items() for job in names}
        on_shell = set()
        for name, text in workflows().items():
            for job, body in jobs(text).items():
                for value in re.findall(r"(?m)^\s*runs-on:\s*(.+)$", body):
                    if value.strip() in shell:
                        on_shell.add((name, job))
        self.assertEqual(on_shell, {(n, j) for n, j in model_jobs if n in ("work.yml", "review.yml", "cache.yml")})
        for name, text in workflows().items():
            for value in re.findall(r"(?m)^\s*runs-on:\s*(.+)$", text):
                if value.strip() in shell:
                    continue
                if name == self.HEARTBEAT[0]:
                    # Its own pool, and nothing else: never the lane (whose
                    # machines reach the model gateway and the broker), never
                    # a hosted runner as a fallback.
                    self.assertEqual(value.strip(), timer, name)
                else:
                    self.assertIn(value.strip(), allowed | {LEAD_PUBLISH_RUNNER, LEAD_TEST_RUNNER, OWN_DOCKER}, name)
                if value.strip() == OWN_DOCKER:
                    self.assertEqual(triggers(text), ["workflow_dispatch"], f"{name}: a self-hosted runner only for a job started by hand")
                if value.strip() == PAID:
                    self.assertIn(name, PLAIN, "only a plain workflow, which holds nothing of the agents', runs on the paid runner")
        self.assertEqual(sorted(name for name, text in workflows().items() if "AGENT_TIMER" in code(text)), [self.HEARTBEAT[0]])
        self.assertNotIn("AGENT_LANE", workflows()[self.HEARTBEAT[0]])

    def test_only_the_known_secrets_are_read(self):
        allowed = {"AGENT_APP_ID", "AGENT_APP_PRIVATE_KEY", "REVIEW_GATEWAY_KEY"}
        if own_business().accounts_source == "github-secrets":
            allowed.add("CLAUDE_CODE_OAUTH_TOKEN")
        for name, text in workflows().items():
            # With the account broker no workflow names the Claude token as a
            # secret: there is none at GitHub to name.
            self.assertLessEqual(set(re.findall(r"secrets\.([A-Z0-9_]+)", code(text))), allowed, name)
        self.assertNotIn("secrets.", workflows()["tick.yml"].replace("secrets.AGENT_APP_ID", "").replace("secrets.AGENT_APP_PRIVATE_KEY", ""))

    def test_app_tokens_for_work_are_scoped_to_one_named_repository(self):
        for name in ("work.yml", "review.yml"):
            text = workflows()[name]
            mints = text.split("actions/create-github-app-token@")[1:]
            self.assertTrue(mints)
            for mint in mints:
                step = mint.split("\n      - name:")[0]
                self.assertNotIn("permission-workflows", step)
                self.assertNotIn("permission-administration", step)
                if "repositories: ${{ github.event.repository.name }}" in step:
                    # The one other shape (EXAMPLE-1276): this repository alone,
                    # read only, for the reads the workflow's own token is out
                    # of allowance for (agentlib/controlreads.py).
                    self.assertEqual(sorted(re.findall(r"permission-([a-z-]+): ([a-z]+)", step)),
                                     [("actions", "read"), ("contents", "read"), ("issues", "read"), ("metadata", "read")], name)
                    continue
                self.assertIn("repositories: ${{ inputs.repo }}", step, name)

    def test_this_repositorys_read_token_is_minted_only_where_its_reads_fall_back(self):
        work = jobs(workflows()["work.yml"])
        for job, text in work.items():
            minted = text.count("id: control-read-token")
            self.assertEqual(minted, 1 if job in ("prepare", "finish") else 0, job)
        # Never before the start check, never with a model, never in the review or gate job.
        prepare = work["prepare"]
        self.assertLess(prepare.index("scripts/start_check.py"), prepare.index("id: control-read-token"))
        for job, text in work.items():
            if "steps.control-read-token" in text:
                self.assertIn(job, ("prepare", "finish"), job)

    def test_review_report_can_revalidate_the_issue_before_publishing_its_verdict(self):
        for source in ("broker", "github-secrets"):
            report = jobs(account_source.convert(workflows()["review.yml"], "review.yml", source))["report"]
            mint = report.split("actions/create-github-app-token@", 1)[1].split("\n      - name:", 1)[0]
            self.assertEqual(dict(re.findall(r"permission-([a-z-]+): ([a-z]+)", mint)),
                             {"issues": "read", "pull-requests": "write"}, source)
            self.assertIn("repositories: ${{ inputs.repo }}", mint, source)

    # The steps that may hold this repository's read-only App token, exactly
    # (the coordinator, 2026-12-03, on accepting it): a later edit that hands it
    # to another step, or to a job that runs a model's output, fails here.
    CONTROL_READ_STEPS = {
        ("prepare", "Verify the target, fetch it, build the prompt"),
        ("finish", "Publish if approved, then label and record"),
        ("finish", "Record the kept work"),
    }

    def test_this_repositorys_read_token_reaches_only_its_three_steps(self):
        text = workflows()["work.yml"]
        holders = set()
        for job, body in jobs(text).items():
            step = None
            for line in body.splitlines():
                named = re.match(r"^      - name: (.+?)\s*$", line)
                if named:
                    step = named.group(1)
                if "control-read-token.outputs.token" in line or "CONTROL_READ_TOKEN" in line:
                    holders.add((job, step))
        self.assertEqual(holders, self.CONTROL_READ_STEPS)
        # No other workflow names it, and no job that runs a model's output (the
        # agent's own job, the review and the gate) mints or reads it.
        for name, other in workflows().items():
            if name != "work.yml":
                self.assertNotIn("control-read-token", other, name)
                self.assertNotIn("CONTROL_READ_TOKEN", other, name)
        for job in jobs(text):
            if job not in ("prepare", "finish"):
                self.assertNotIn("control-read-token", jobs(text)[job], job)
                self.assertNotIn("CONTROL_READ_TOKEN", jobs(text)[job], job)

    def test_the_tick_plans_with_a_read_only_token(self):
        text = workflows()["tick.yml"]
        read_mint = text.split("id: read-token")[1].split("- name:")[0]
        self.assertNotIn("write", read_mint)
        self.assertIn("cron: \"7,17,27,37,47,57 * * * *\"", text)
        self.assertRegex(text, r"(?m)^concurrency:\n  group: agents-tick\n  cancel-in-progress: false$")


class NothingBusinessSpecific(unittest.TestCase):
    """Another business gets a copy with a different business.yml. So the
    workflows, scripts and prompts must not carry this business's names."""

    # The engine's tests run in every copy (tests/make_copy.py). Reading this
    # repository's own business files is allowed in one module, which states
    # this business's values and which a copy drops; everywhere else only
    # through fake_github.own_business() / own_policy(), for what every
    # business's files hold. Four times a test asserted Bromigos' own values
    # and a copy failed (the last: public_guard terms, public starts,
    # schedule_filed listed), which this and the copy's differences stop.
    CONTENT_MODULE = "test_this_business.py"
    LOADERS = re.compile(r"\b(?:agentlib\.)?(?:config|policy|policies)\s*\.\s*load\s*\(\s*\)")

    def test_no_engine_test_reads_this_business_files_itself(self):
        found = []
        for root in ("tests", os.path.join("lead", "tests")):
            directory = os.path.join(ROOT, root)
            for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else ():
                if not name.endswith(".py") or name in (self.CONTENT_MODULE, "fake_github.py"):
                    continue
                with open(os.path.join(directory, name), encoding="utf-8") as handle:
                    for number, line in enumerate(handle, 1):
                        if self.LOADERS.search(line):
                            found.append(f"{root}/{name}:{number}")
        self.assertEqual(found, [], "read this business's files in tests/test_this_business.py, or with fake_github.own_business() / own_policy() "
                                    "for what every business's files hold; never assert this business's values elsewhere")
        with open(os.path.join(ROOT, "tests", "make_copy.py"), encoding="utf-8") as handle:
            self.assertIn(self.CONTENT_MODULE, handle.read(), "a copy drops this business's content tests")

    def test_no_business_values_outside_business_yml_schedules_and_docs(self):
        cfg = own_business()
        words = {cfg.org, cfg.business, cfg.lane, cfg.bot_login.replace("[bot]", ""), *cfg.allowed_actors}
        if cfg.review_gateway_url:
            words.add(cfg.review_gateway_url.split("//", 1)[1].split(":")[0].split("/")[0])
        # And the words the business keeps out of public text (public_guard's
        # terms: other companies, machines, unannounced names): the engine is
        # every business's, so it names none of them either. A term with a
        # space matches `-`, `_` or nothing too, as the guard does. (A
        # docstring named another company once and only that company's copy
        # failed: its own words were the only ones checked.)
        words |= {t.replace(" ", "") for t in cfg.public_terms} | {t for t in cfg.public_terms}
        words |= {t.replace(" ", sep) for t in cfg.public_terms if " " in t for sep in ("-", "_")}
        # Generic words a business might also use are not worth flagging.
        # Words the engine itself uses for its own things are not a business's value:
        # "agents" (the control repository), "sandbox" (the job's machine; and
        # the sandbox company's name), "ubuntu-latest", "github-actions" (GitHub's own bot, a
        # business's bot login when it has no App).
        words = {w.lower() for w in words if len(w) >= 5 and w.lower() not in ("ubuntu-latest", "agents", "sandbox", "github-actions")}
        hits = []
        own = account_source.own_files(ROOT)   # a business's own files (.engine-business): its values belong there
        for folder in (".github", "scripts", "prompts"):
            for directory, _dirs, files in os.walk(os.path.join(ROOT, folder)):
                if "__pycache__" in directory:
                    continue
                for name in files:
                    path = os.path.join(directory, name)
                    if os.path.relpath(path, ROOT).replace(os.sep, "/") in own:
                        continue
                    try:
                        text = read(path).lower()
                    except UnicodeDecodeError:
                        continue
                    if os.path.relpath(path, ROOT).replace(os.sep, "/") in (".github/workflows/public-release.yml", "scripts/public_release.py"):
                        text = text.replace("bromigos-org/ghost-shift", "public-engine").replace("bromigos.fleet-channel/v1", "public-channel/v1")
                    hits += [f"{os.path.relpath(path, ROOT)}: {word}" for word in words if word in text]
        self.assertEqual(hits, [])

    def test_no_addresses_or_tokens_in_the_repository(self):
        patterns = {
            "a private IPv4 address": r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b",
            "a GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b",
            "an Anthropic token": r"\bsk-ant-[A-Za-z0-9_-]{10,}\b",
            "a private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
            "a .local or .lan host": r"\b[a-z0-9-]+\.(?:infrastructure\.local|lan|internal)\b",
        }
        hits = []
        for directory, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
            for name in files:
                path = os.path.join(directory, name)
                try:
                    text = read(path)
                except UnicodeDecodeError:
                    continue
                for what, pattern in patterns.items():
                    if re.search(pattern, text) and not path.endswith("test_workflows.py"):
                        hits.append(f"{os.path.relpath(path, ROOT)}: {what}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
