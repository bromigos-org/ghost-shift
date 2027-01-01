"""Nothing sensitive in a step's env (docs/security.md, "Nothing sensitive in
a step's env").

GitHub prints every step's `env:` in the run's log, value by value, before
the step starts, and the `with:` of a step that uses an action, and a `run:`
script with its expressions filled in. A value is hidden there only when it
is a workflow secret (`${{ secrets.X }}`), the job's own token, or was masked
earlier in the same job (a step output that `::add-mask::` hid first). A job
output can be none of these: the runner refuses to hand on one that holds a
masked value. So a call's record, a snapshot, a ticket or a grant handed on
as a job output and taken in a step's env is in the log for anyone who can
read the repository's runs (a tenant's run on engine 8a78a120, 2026-12-09: a
call's record in two steps' env, and a broker ticket in clear in a third).

Such a value goes between jobs in a sealed file instead (agentlib/sealed.py).
These tests hold every workflow to that, by its text (no YAML library, as
tests/test_workflows.py), and run a call's record and a ticket through the
real producing steps into a simulated log of the steps that take them.

    python3 -m unittest discover -s tests -v
"""

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (sets up the import path)

import account_source
import account_ticket
import desk_records
import doctor
import schedule
from agentlib import brokerclient, config, meetingread, sealed

ROOT = config.repo_root()
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")

# A name that holds something not for the log: a call's words, a snapshot,
# the business's numbers, customer data, or a credential of any kind.
SENSITIVE = re.compile(r"""^(?:
    MEETING_RECORD | (?:.*_)?TRANSCRIPTS? | (?:.*_)?NOTES | DESK_RECORD_[0-9]+ | (?:.*_)?RECORDS? |
    OWNERS_DIGEST | TRACKER_SNAPSHOT | GOOGLE_DATA | FEEDBACK_WINDOW | ADMIN_NUMBERS | LAB_NUMBERS | LAB_UNREAD | TRACES_COSTS | CAPABILITY_CARD | OUTSIDE_USERS | PAYING_COUNT |
    (?:.*_)?CUSTOMERS? (?:_.*)? |
    (?:.*_)?TICKETS? | (?:.*_)?GRANTS? | (?:.*_)?TOKEN | (?:.*_)?KEY | .*SECRET.* | .*PASSWORD.* | (?:.*_)?CREDENTIALS? | (?:.*_)?COOKIES? |
    (?:.*_)?PASS
)$""", re.X)
# A job output's (or a step output's) name that carries such a thing, as the
# workflows called them before 2026-12-09: never again a job output.
SENSITIVE_OUTPUT = re.compile(r"^(?:meeting|tracker|admin|google|lab|traces|feedback|desk_notes|owners_digest|r[0-9]|record|records|transcript|notes|"
                              r"token|gateway_key|scout_key|api_key|private_key|grant|secret|password|credentials?|(?:ledger_|run_)?pass)$")
# What may stand in such a name's value: a workflow secret, the job's own token,
# or a comparison (a choice between them, never a value).
ALLOWED_ATOM = re.compile(r"^(?:secrets\.[A-Za-z0-9_]+|github\.token|vars\.[A-Z0-9_]+ *[!=]= *'[^']*'|'[^']*')$")
# A step output that the step that wrote it masked first: an App token
# (actions/create-github-app-token masks its token), or an account's token or
# key from the broker (scripts/account_token.py masks each before it writes it),
# or a scheduled run's token from its own App (scripts/schedule_github.py token
# masks it before it writes it).
MASKING_STEP = re.compile(r"uses: actions/create-github-app-token@|/scripts/account_token\.py\"?$|^ +run: python3 scripts/schedule_github\.py token ", re.M)
STEP_OUTPUT = re.compile(r"^steps\.([A-Za-z0-9_-]+)\.outputs\.[A-Za-z0-9_-]+$")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def workflows():
    """The engine's workflows; a company's own (its `.engine-business`) are
    its own to hold, as in test_workflows."""
    own = account_source.own_workflows(ROOT)
    return {name: read(os.path.join(WORKFLOWS, name)) for name in sorted(os.listdir(WORKFLOWS)) if name.endswith((".yml", ".yaml")) and name not in own}


def uncommented(text):
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def mapping(lines, at, indent):
    """The `key: value` entries of the block whose header is lines[at], one
    indent deeper; a block scalar's lines are joined to its key's value."""
    found, i = [], at + 1
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        depth = len(line) - len(line.lstrip(" "))
        if depth <= indent:
            break
        match = re.match(rf"^ {{{indent + 2}}}([A-Za-z0-9_-]+):\s?(.*)$", line)
        if match:
            key, value = match.groups()
            if value.strip() in ("|", ">", "|-", ">-"):
                body, i = [], i + 1
                while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip(" ")) > indent + 2):
                    body.append(lines[i])
                    i += 1
                found.append((key, "\n".join(body)))
                continue
            found.append((key, value.strip()))
        i += 1
    return found


def jobs(text):
    """{job: its block}, as tests/test_workflows.py reads them."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.rstrip() == "jobs:")
    found, current = {}, None
    for line in lines[start + 1:]:
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            found[current] = []
        elif current and (line.startswith("    ") or not line.strip() or line.lstrip().startswith("#")):
            found[current].append(line)
        elif current and not line.startswith(" "):
            current = None
    return {job: "\n".join(body) for job, body in found.items()}


def steps(job_text):
    """Each step's text, `- ` and all, in order."""
    parts = re.split(r"\n(?=      - )", "\n" + job_text)
    return [part.strip("\n") for part in parts[1:]]


def blocks(text, header, indent):
    lines = uncommented(text).splitlines()
    return [entry for i, line in enumerate(lines) if line == " " * indent + header for entry in mapping(lines, i, indent)]


def step_env(step):
    lines = uncommented(step).splitlines()
    return [entry for i, line in enumerate(lines) if line.strip() == "env:" and len(line) - len(line.lstrip()) == 8 for entry in mapping(lines, i, 8)]


def step_with(step):
    lines = uncommented(step).splitlines()
    return [entry for i, line in enumerate(lines) if line.strip() == "with:" and len(line) - len(line.lstrip()) == 8 for entry in mapping(lines, i, 8)]


def step_run(step):
    lines = uncommented(step).splitlines()
    for i, line in enumerate(lines):
        match = re.match(r"^ {6}(?:- )? {0,2}run:\s?(.*)$", line)
        if match:
            if match.group(1).strip() in ("|", ">"):
                return "\n".join(rest for rest in lines[i + 1:] if not re.match(r"^ {6,8}[A-Za-z-]+:", rest))
            return match.group(1)
    return ""


def step_id(step):
    match = re.search(r"(?m)^ {8}id: ([A-Za-z0-9_-]+)$|^      - id: ([A-Za-z0-9_-]+)$", step)
    return (match.group(1) or match.group(2)) if match else ""


def atoms(expression):
    return [atom.strip().strip("()").strip() for atom in re.split(r"\|\||&&", expression)]


class NothingSensitiveInAStepsEnv(unittest.TestCase):
    """Every workflow, every job, every step: a name that holds something not
    for the log takes only a secret, the job's own token or a value an
    earlier step of the same job masked. Never another job's output."""

    def allowed(self, value, masked):
        """(ok, why) for one value of a sensitive name."""
        found = EXPRESSION.findall(value)
        if not found:
            return True, ""                   # plain text, written in the file: nothing of a run's
        if EXPRESSION.sub("", value).strip():
            return False, "an expression inside other text"
        for expression in found:
            for atom in atoms(expression):
                if ALLOWED_ATOM.fullmatch(atom):
                    continue
                step = STEP_OUTPUT.fullmatch(atom)
                if step and step.group(1) in masked:
                    continue
                return False, f"`{atom}` is not a secret, the job's token or an output an earlier step masked"
        return True, ""

    def check(self, where, name, value, masked):
        if not SENSITIVE.fullmatch(name.upper().replace("-", "_")):
            return
        ok, why = self.allowed(value, masked)
        self.assertTrue(ok, f"{where}: {name}: {value}: {why} (GitHub prints it in the log; hand it on in a sealed file, agentlib/sealed.py)")

    def test_no_sensitive_name_takes_anything_but_a_secret_or_a_masked_value(self):
        seen = 0
        for name, text in workflows().items():
            for key, value in blocks(text, "env:", 0):
                seen += 1
                self.check(f"{name}: the workflow's env", key, value, set())
            for job, body in jobs(text).items():
                for key, value in blocks(body, "env:", 4):
                    seen += 1
                    self.check(f"{name}: job {job}'s env", key, value, set())
                masked = set()
                for step in steps(body):
                    where = f"{name}: job {job}: step {step.splitlines()[0].strip()}"
                    for key, value in step_env(step) + step_with(step):
                        seen += 1
                        self.check(where, key, value, masked)
                    if MASKING_STEP.search(step) and step_id(step):
                        masked.add(step_id(step))
        self.assertGreater(seen, 500, "the reader found the workflows' env and with")

    def test_no_job_output_is_content_or_a_credential(self):
        """A job output is printed wherever it is taken: never a call's words, a
        snapshot, the business's numbers, a ticket, a token, a key or a grant.
        Only names, ids, hashes and choices."""
        seen = 0
        for name, text in workflows().items():
            for job, body in jobs(text).items():
                for key, value in blocks(body, "outputs:", 4):
                    seen += 1
                    where = f"{name}: job {job}: output {key}"
                    self.assertFalse(SENSITIVE_OUTPUT.fullmatch(key), f"{where}: content or a credential as a job output")
                    for expression in EXPRESSION.findall(value):
                        for atom in atoms(expression):
                            step = STEP_OUTPUT.fullmatch(atom)
                            if step:
                                output = atom.rsplit(".", 1)[1]
                                self.assertFalse(SENSITIVE_OUTPUT.fullmatch(output), f"{where}: from the step output `{output}`")
                            self.assertNotRegex(atom, r"^secrets\.|^github\.token$", where)
        self.assertGreater(seen, 100)

    def test_no_other_jobs_content_is_taken_anywhere_it_is_printed(self):
        """Not in an env under another name, not in a `with:`, not in a script."""
        for name, text in workflows().items():
            for job, body in jobs(text).items():
                for step in steps(body):
                    where = f"{name}: job {job}: step {step.splitlines()[0].strip()}"
                    printed = [value for _key, value in step_env(step) + step_with(step)] + [step_run(step)]
                    for value in printed:
                        for output in re.findall(r"needs\.[A-Za-z0-9_-]+\.outputs\.([A-Za-z0-9_-]+)", value):
                            self.assertFalse(SENSITIVE_OUTPUT.fullmatch(output), f"{where}: needs.*.outputs.{output}")

    def test_the_names_it_knows_are_what_the_scripts_seal(self):
        """The reads the observe job seals are the names the model and file
        jobs take, and each is a name this test holds to the rule."""
        self.assertEqual(set(doctor.SEALED.values()), set(schedule.OBSERVED))
        for name in list(schedule.OBSERVED) + ["DESK_NOTES", "OWNERS_DIGEST", "DESK_RECORD_0", "ACCOUNT_TICKET", "GATE_TICKET", "TRANSCRIPT",
                                               "MEETING_NOTES", "SESSION_GRANT", "CLAUDE_CODE_OAUTH_TOKEN", "REVIEW_GATEWAY_KEY", "AGENT_APP_PRIVATE_KEY", "LEDGER_PASS"]:
            self.assertTrue(SENSITIVE.fullmatch(name), name)
        for name in ("MEETING_RECORD_SHA256", "ACCOUNT_TICKET_SHA256", "ACCOUNT_TICKET_SLOT", "GATE_TICKET_SHA256", "EXPECTED_SHA256", "SCOPE_DIGEST",
                     "DESK_GATEWAY_KEY_FILE", "MEETING_READ", "TICKET_PURPOSE"):
            self.assertFalse(SENSITIVE.fullmatch(name), name)

    def test_the_rule_catches_what_leaked(self):
        """The two shapes of 2026-12-09 fail, and the fixed ones pass."""
        self.assertFalse(self.allowed("${{ needs.observe.outputs.meeting }}", set())[0])
        self.assertFalse(self.allowed("${{ needs.ticket.outputs.ticket }}", set())[0])
        self.assertFalse(self.allowed("${{ steps.account.outputs.token }}", set())[0], "an unmasked step's output")
        self.assertTrue(self.allowed("${{ steps.account.outputs.token }}", {"account"})[0])
        self.assertTrue(self.allowed("${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}", set())[0])
        self.assertTrue(self.allowed("${{ vars.AGENT_APP == 'none' && github.token || steps.read-token.outputs.token }}", {"read-token"})[0])
        self.assertFalse(self.allowed("Bearer ${{ secrets.X }}", set())[0])


def outputs_of(path):
    """A step's outputs as the runner reads $GITHUB_OUTPUT (both forms)."""
    found, lines, i = {}, read(path).splitlines() if os.path.exists(path) else [], 0
    while i < len(lines):
        match = re.match(r"^([A-Za-z0-9_-]+)<<(.+)$", lines[i])
        if match:
            name, end, body, i = match.group(1), match.group(2), [], i + 1
            while lines[i] != end:
                body.append(lines[i])
                i += 1
            found[name] = "\n".join(body)
        elif "=" in lines[i]:
            name, value = lines[i].split("=", 1)
            found[name] = value
        i += 1
    return found


def simulated_log(workflow, job, needs):
    """What GitHub prints for each step of `job` before it runs: the `run:`
    script and every `env:` and `with:` value, with each `${{ needs.<job>.
    outputs.<name> }}` filled in from `needs` and anything else left as a
    placeholder (a secret or a masked value would print as ***)."""
    def fill(value):
        def one(match):
            expression = match.group(1).strip()
            ref = re.fullmatch(r"needs\.([a-z_]+)\.outputs\.([a-z_0-9-]+)", expression)
            if ref:
                return needs.get(ref.group(1), {}).get(ref.group(2), "")
            return "***" if expression.startswith(("secrets.", "steps.account")) or expression == "github.token" else f"<{expression}>"
        return EXPRESSION.sub(one, value)
    log = []
    for step in steps(jobs(workflow)[job]):
        log.append("##[group]Run " + fill(step_run(step)))
        for key, value in step_with(step):
            log.append(f"  {key}: {fill(value)}")
        env = step_env(step)
        if env:
            log.append("env:")
            log += [f"  {key}: {fill(value)}" for key, value in env]
        log.append("##[endgroup]")
    return "\n".join(log)


def job_outputs(workflow, job, step_outputs, artifact_id="901"):
    """A job's outputs as GitHub computes them from its steps' outputs."""
    found = {}
    for key, value in blocks(jobs(workflow)[job], "outputs:", 4):
        def one(match):
            parts = [atom for atom in atoms(match.group(1))]
            for atom in parts:
                ref = re.fullmatch(r"steps\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)", atom)
                if ref and ref.group(2) == "artifact-id":
                    return artifact_id
                if ref and step_outputs.get(ref.group(1), {}).get(ref.group(2)):
                    return step_outputs[ref.group(1)][ref.group(2)]
            return ""
        found[key] = EXPRESSION.sub(one, value)
    return found


class ARecordAndATicketNeverReachTheLog(unittest.TestCase):
    """The real producing steps, then the steps that take their work as GitHub
    would print them: the record and the ticket are in neither log, and still
    reach the script that needs them, through the sealed file."""

    WORDS = "Founder A: the private number is 4417, keep it off the log."

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.output = os.path.join(self.dir.name, "github_output")

    def observe(self):
        """doctor.py observe, for a `meeting-read` wrap-up, against a broker
        that answers with the call's record."""
        cfg = config.parse(fx.BUSINESS + "\ntickets:\n  linear:\n    workspace: acme\n    documents: Founders meetings\n    teams:\n      ENG:\n        default_repo: \"\"\n")
        record = {"date": "2026-12-08", "title": "Founders call", "ref": None, "url": "https://linear.app/acme/document/call", "updated_at": None,
                  "text": self.WORDS, "truncated": False}

        def answer(request, max_bytes, timeout):
            if request.full_url.endswith("/v1/google/read"):
                return 404, {"error": "not found"}
            return 200, {"schema": 1, "kind": "linear", "meeting": record, "why": ""}

        env = {"RUNNER_TEMP": self.dir.name, "GITHUB_OUTPUT": self.output, "AGENT_BROKER_URL": "http://broker:8080", "MEETING_READ": "true", "LAB_READ": "false"}
        printed = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(config, "load", lambda *a, **k: cfg), mock.patch.object(brokerclient, "answer", answer), \
                mock.patch.object(brokerclient, "identity_token", lambda audience: "id-token"), contextlib.redirect_stdout(printed):
            for name in ("MEETING_CALLS", "MEETING_DATE", "DESK_NOTES", "TRACKER_READ", "ADMIN_READ", "GOOGLE_READS", "TRACES_READ"):
                os.environ.pop(name, None)
            self.assertEqual(doctor.observe(), 0)
        return printed.getvalue()

    def test_a_calls_record_goes_through_the_sealed_file_and_never_the_log(self):
        printed = self.observe()
        out = os.path.join(self.dir.name, sealed.OUT, sealed.FILE)
        with open(out, encoding="utf-8") as handle:
            packed = json.load(handle)["MEETING_RECORD"]
        self.assertEqual(meetingread.unpack(packed)["text"], self.WORDS)
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)
        step = outputs_of(self.output)
        needles = (self.WORDS, "4417", packed[:64])
        # The observe step's own log and its outputs: a hash, a suffix, never the record.
        for needle in needles:
            self.assertNotIn(needle, printed)
            self.assertNotIn(needle, read(self.output))
        self.assertEqual(set(step), {"meeting_sha256", "sealed_sha256", "suffix"})
        text = workflows()["schedule.yml"]
        observe = job_outputs(text, "observe", {"observe": step})
        self.assertEqual(observe["sealed_sha256"], step["sealed_sha256"])
        # Every step of the jobs that take what the observe job read, as GitHub prints it.
        for job in ("model", "file", "keep"):
            log = simulated_log(text, job, {"observe": observe})
            if job != "keep":
                self.assertIn("MEETING_RECORD_SHA256: " + step["meeting_sha256"], log, f"job {job}: only the record's hash")
            for needle in needles:
                self.assertNotIn(needle, log, f"job {job}")
        # And the record still reaches the model's script: the fetch puts the file
        # where it reads it, its hash is the one announced, and it is taken once.
        fetched = os.path.join(self.dir.name, "sealed-observe")
        os.makedirs(fetched)
        shutil.copy(out, os.path.join(fetched, "sealed.json"))
        self.assertEqual(sealed.sha256(os.path.join(fetched, "sealed.json")), observe["sealed_sha256"])
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.dir.name}):
            os.environ.pop("MEETING_RECORD", None)
            self.assertIn("MEETING_RECORD", sealed.into_environ("observe", schedule.OBSERVED))
            record, problem = meetingread.handed(os.environ["MEETING_RECORD"], observe["meeting_sha256"])
        self.assertEqual((record["text"], problem), (self.WORDS, ""))
        self.assertFalse(os.path.exists(os.path.join(fetched, "sealed.json")), "taken once: no copy left for the model's step")

    def test_the_old_way_would_have_failed_this_test(self):
        """The simulated log does catch a record handed on as a job output."""
        old = workflows()["schedule.yml"].replace("          MEETING_RECORD_SHA256: ${{ needs.observe.outputs.meeting_sha256 }}\n",
                                                  "          MEETING_RECORD: ${{ needs.observe.outputs.meeting }}\n", 1)
        packed = meetingread.pack({"date": "2026-12-08", "title": "Founders call", "text": self.WORDS, "truncated": False})
        log = simulated_log(old, "model", {"observe": {"meeting": packed}})
        self.assertIn("MEETING_RECORD: " + packed, log)

    def test_a_ticket_goes_through_the_sealed_file_and_never_the_log(self):
        ticket = "T1cket_-" + "q" * 35
        cfg = config.parse(fx.BUSINESS + "\naccounts:\n  source: broker\n")
        env = {"RUNNER_TEMP": self.dir.name, "GITHUB_OUTPUT": self.output, "AGENT_BROKER_URL": "http://broker:8080", "TICKET_PURPOSE": "schedule",
               "GITHUB_ACTION": "ticket", "GITHUB_EVENT_PATH": "", "GITHUB_EVENT_NAME": "workflow_dispatch"}
        printed = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(account_ticket.config, "load", lambda need_timezone=True: cfg), \
                mock.patch.object(account_ticket.runtime, "require_enabled", lambda: None), mock.patch.object(account_ticket.runtime, "require_control_repo", lambda cfg: None), \
                mock.patch.object(account_ticket.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(account_ticket, "ask_ticket", lambda *a, **k: (ticket, 1800000000)), contextlib.redirect_stdout(printed):
            self.assertEqual(account_ticket.main(), 0)
        step = outputs_of(self.output)
        self.assertNotIn(ticket, read(self.output))
        # Printed once, in the command that masks it; nowhere else.
        self.assertEqual(printed.getvalue().count(ticket), 1)
        self.assertIn(f"::add-mask::{ticket}", printed.getvalue())
        for name in ("schedule.yml", "work.yml", "review.yml", "desk.yml", "bench.yml"):
            text = workflows()[name]
            for ticket_job, model_job in {"schedule.yml": [("ticket", "model")], "work.yml": [("ticket", "agent"), ("ticketreview", "claude"), ("gateticket", "gate")],
                                          "review.yml": [("ticket", "claude"), ("gateticket", "gate")], "desk.yml": [("ticket", "desk")],
                                          "bench.yml": [("ticket", "bench")]}[name]:
                handed = job_outputs(text, ticket_job, {"ticket": step})
                self.assertNotIn(ticket, json.dumps(handed), f"{name}: {ticket_job}")
                self.assertEqual(handed["ticket"], "901", "the sealed file's artifact id")
                log = simulated_log(text, model_job, {ticket_job: handed})
                self.assertNotIn(ticket, log, f"{name}: {model_job}")
                self.assertIn("_TICKET_SHA256: " + step["ticket_sha256"], log, f"{name}: {model_job}: only the hash")

    def test_the_desks_call_records_go_through_the_sealed_file_and_never_the_log(self):
        cfg = config.parse(fx.BUSINESS)
        record = {"date": "2026-12-08", "title": "Founders call", "ref": None, "url": None, "updated_at": None, "text": self.WORDS, "truncated": False,
                  "kind": "linear"}
        env = {"RUNNER_TEMP": self.dir.name, "GITHUB_OUTPUT": self.output, "AGENT_BROKER_URL": "http://broker:8080", "DESK_DATES": '[""]'}
        printed = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(desk_records.config, "load", lambda need_timezone=True: cfg), \
                mock.patch.object(desk_records.runtime, "require_enabled", lambda: None), mock.patch.object(desk_records.runtime, "require_control_repo", lambda cfg: None), \
                mock.patch.object(desk_records.runtime, "summary", lambda text: None), \
                mock.patch.object(desk_records.meetingread, "fetch", lambda *a, **k: (dict(record), [])), contextlib.redirect_stdout(printed):
            self.assertEqual(desk_records.fetch(), 0)
        step = outputs_of(self.output)
        self.assertEqual(set(step), {"sealed_sha256", "suffix"})
        self.assertNotIn(self.WORDS, printed.getvalue() + read(self.output))
        text = workflows()["desk.yml"]
        handed = job_outputs(text, "records", {"records": step})
        log = simulated_log(text, "desk", {"records": handed})
        self.assertNotIn(self.WORDS, log)
        self.assertNotIn("DESK_RECORD_0", log)
        # The desk's step takes them from the fetched file and writes them for the brain.
        fetched = os.path.join(self.dir.name, "sealed-records")
        os.makedirs(fetched)
        shutil.copy(os.path.join(self.dir.name, sealed.OUT, sealed.FILE), os.path.join(fetched, sealed.FILE))
        calls = os.path.join(self.dir.name, "calls")
        os.makedirs(calls)
        with open(os.path.join(calls, "call.json"), "w", encoding="utf-8") as handle:
            json.dump({"date": "2026-12-09"}, handle)
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.dir.name, "DESK_CALLS": calls}), contextlib.redirect_stdout(io.StringIO()):
            os.environ.pop("DESK_RECORD_0", None)
            self.assertEqual(desk_records.write(), 0)
        with open(os.path.join(calls, "record-2026-12-08.md"), encoding="utf-8") as handle:
            self.assertIn(self.WORDS, handle.read())
        self.assertFalse(os.path.exists(os.path.join(fetched, sealed.FILE)))


class TheSealedFile(unittest.TestCase):
    """agentlib/sealed.py: written with mode 600 in a folder of mode 700, read
    only with the announced hash, taken once."""

    def test_written_checked_and_taken_once(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"RUNNER_TEMP": temp, "GITHUB_OUTPUT": os.path.join(temp, "out")}):
            path = sealed.put("MEETING_RECORD", "words")
            sealed.put("ticket", "T")
            self.assertEqual((os.stat(path).st_mode & 0o777, os.stat(os.path.dirname(path)).st_mode & 0o777), (0o600, 0o700))
            digest = sealed.announce()
            self.assertEqual(outputs_of(os.path.join(temp, "out"))["sealed_sha256"], digest)
            os.makedirs(os.path.join(temp, "sealed-observe"))
            shutil.copy(path, os.path.join(temp, "sealed-observe", "sealed.json"))
            with self.assertRaises(sealed.SealError):
                sealed.read("observe", "0" * 64)
            self.assertEqual(sealed.read("observe", digest), {"MEETING_RECORD": "words", "ticket": "T"})
            self.assertEqual(sealed.into_environ("observe", ("MEETING_RECORD", "LAB_NUMBERS"), digest), ["MEETING_RECORD"])
            self.assertFalse(os.path.exists(os.path.join(temp, "sealed-observe", "sealed.json")))
            # Announced and not there: said, never read as "nothing".
            with self.assertRaisesRegex(sealed.SealError, "did not reach this job"):
                sealed.read("observe", digest)
            self.assertEqual(sealed.read("observe"), {})
            for bad in ("not a name", "../x", ""):
                with self.assertRaises(sealed.SealError):
                    sealed.put(bad, "x")
            with self.assertRaises(sealed.SealError):
                sealed.path_of("../ticket")

    def test_a_trials_second_ticket_has_its_own_slot(self):
        self.assertEqual([account_ticket.ticket_slot(action) for action in ("ticket", "ticket_local", "", "__run", "ticketx")],
                         ["ticket", "ticket_local", "ticket", "ticket", "ticket"])


if __name__ == "__main__":
    unittest.main()
