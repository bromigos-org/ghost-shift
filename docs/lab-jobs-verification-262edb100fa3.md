# Verification of the lab-job commit 262edb100fa3 (control#5462)

Written 2026-12-28 for VECTOR's narrowing of control#5462 (2026-12-27): *a verification report for commit 262edb100fa3 records the exact test commands run, their results, and any gaps in named-job restrictions, time and GPU bounds, grant enforcement on result and file reads, and read-only result delivery, with no production code changes.*

This report changes no code. Building the missing parts and checking them on the live lab are separate follow-up work (CR-40, CR-205). That is the ticket "Complete bounded GPU job requests and the lab-infra runner, then verify one real run".

Each finding below is marked **measured** (a command was run against the commit and its output is shown here) or **read** (taken from the commit's source, with the line). Anything that was neither measured nor read is under "What was not verified".

## Which commit was checked

- `262edb100fa3ae580b039f8d602d34dddc45c6b8` is the head that the gate reviewer approved on the lab forge: fix round 1 of run 51502600664. That run's hand-over comment on control#5462 (2026-12-24T04:07:26Z) gives it in its `agent-lab` marker. GitHub does not have this commit: `git fetch origin 262edb100fa3ae580b039f8d602d34dddc45c6b8` answers `upload-pack: not our ref`.
- The lab merge queue shipped it to GitHub as one squashed commit, **`4301d36faf73c044f2fa73ed755515ceb839a56d`**, which is pull request #5986 (`refs/pull/5986/head`, label `forge-shipped`). Its parent is `e7cd458a`. The commit message says `Lab PR: bromigos-org-work/control#108`, and its title, its pull request text and its six files (`data/lab-jobs.json`, `docs/lab-jobs.md`, `docs/security.md`, `scripts/agentlib/labjobs.py`, `scripts/ghosts_mcp.py`, `tests/test_lab_jobs.py`) are the ones that run reported for 262edb100fa3.
- **Every measurement here was made on 4301d36f.** It is not proven that 4301d36f has exactly the same tree as 262edb100fa3 (see "What was not verified").
- The commit was never merged: #5986 closed unmerged, and today's `main` has no `scripts/agentlib/labjobs.py`.
- Several points in the reviews of PR #6319 named code that is **not in this commit**: `JobDesk`, a spool, rebuilding jobs after a restart, "four jobs per run", and `broker/broker.py` routes. Those came later, in #6319. This report checks what 4301d36f itself does in each area.

## The earlier review's points, and where this report answers them

The review of PR #6319 named five points. Each is answered here for 4301d36f itself:

| The review's point | What this commit does | Where |
| --- | --- | --- |
| No production code in a verification change | This change adds only this file | "Which commit was checked" |
| A report that keeps what was measured apart from what was not | Every finding is marked measured or read, and the rest is listed | "What was not verified" |
| `result` and `file` reads after a kind is revoked (`labjobs.py:442` in #6319) | The tool refuses the read once the kind is revoked (G1). Nothing outside the ghost's process checks it (G4, G5) | "Grant enforcement on result and file reads" |
| A read error swallowed in restart recovery (`labjobs.py:426` in #6319) | No restart recovery at this commit. The ledger's own swallowed error loses earlier jobs (G9, G10) | same section, last two gaps |
| Effective limits against real GPU enforcement (four jobs per run in #6319) | No jobs-per-run limit (B8), and no time or GPU enforcement (B9) | "Time and GPU bounds" |

## Commands run and their results

All of these ran on Python 3.12.3 in a worktree of 4301d36f (`git fetch origin refs/pull/5986/head; git worktree add --detach /tmp/v5986 4301d36f`). They were run again on 2026-12-28 by run 52243132223, and once more by run 52254206434. Commands 1 and 2 gave the same results, and command 3's output matched "Probe output" line for line (`diff` printed nothing).

| # | Command (from the worktree's root unless said) | Result (measured) |
| --- | --- | --- |
| 1 | `python3 -m unittest discover -s tests -p test_lab_jobs.py -v` | `Ran 27 tests in 6.165s` / `OK`. Catalogue 4, Request 6, Results 6, Tool 8, RealBroker 3 |
| 2 | The same, in a copy with `data/lab-jobs.json` removed (what CI's engine copy lacks) | `Ran 1 test` / `FAILED (errors=1)`. The module fails on import: `CatalogueError: cannot read the catalogue (No such file or directory)` |
| 3 | `python3 -I probe_lab_jobs.py /tmp/v5986`, run from another folder (the script is in "The probe script" below) | Exit 0. The 36 lines in "Probe output" below |

## CI on the target commit

The CI run on #5986, run 51506450998 on commit 4301d36f (read through the company's workflow records):

- `Unit tests`: success.
- `Public build holds nothing private`: success.
- **`Unit tests (as a copy)`: failure**, in the step "Run the tests in the copy": `Ran 13550 tests`, `FAILED (errors=1, skipped=155)`. The one error is `test_lab_jobs (unittest.loader._FailedTest)`: `CatalogueError: cannot read the catalogue (No such file or directory)` at `tests/test_lab_jobs.py:49` (`CATALOGUE = labjobs.load_catalogue()`).
- The cause: `tests/make_copy.py` makes the copy from the engine's file list, and `data/` is the business's own (`tests/make_copy.py:29`), so the copy has no `data/lab-jobs.json`. Command 2 above reproduces the error here. This failure is why #5986 came back ("failing checks: Unit tests (as a copy)"). It is a gap in the commit: the catalogue is not an engine file, but the engine's test needs it when the module is imported.
- The tool itself copes with the missing file: `lab_job_kinds` returns `[]` when the catalogue cannot be read (`scripts/ghosts_mcp.py:1116`), so an engine copy offers the tool to no run. That is shown by `Tool.test_offered_only_with_kinds_the_catalogue_has`.

## Named-job restrictions

What holds (measured: command 1 and probes N1 to N9):

- The only kinds are the three in `data/lab-jobs.json`: `model-bench`, `model-server-check` and `art-batch`.
- A kind outside the catalogue (N1), or a catalogue kind the grant does not name (N2), is refused with the same reason, `not_a_kind`. So is a grant whose `lab_jobs` is a string instead of a list (N3).
- An argument the kind does not take (N4), a top-level field such as `image` (N9), a string that does not fully match its pattern (N5, N7: `../x.json` for `sheet`), and `1.0` for an integer argument (N8) are each refused with `bad_request`.
- The catalogue refuses a string argument that has no pattern, so no free text reaches a job (`labjobs.py` `_check_arg`, covered by `Catalogue.test_malformed_catalogues_are_refused`).

Gaps:

- **The grant that names kinds is not built (measured, G6).** Nothing in `broker/*.py` at this commit sets a grant's `lab_jobs`. So no run can be offered the tool, and none of the checks above has run with a real grant. The routes are not served either (G5). `docs/lab-jobs.md:60-66` lists both under "What is still to build".
- **The check runs only in the ghost's own shell (read).** `check_request` runs inside the ghosts tool, which is the ghost's own process. The broker and the lab runner are documented to repeat the check (`docs/lab-jobs.md`, "In short"), but neither exists at this commit. So nothing outside the ghost's process enforces the restriction yet.
- **Patterns allow some shapes (measured, N6).** The `model` pattern `[a-z0-9][a-z0-9._:-]{0,79}` accepts `a..b`. That is harmless only if the runner never uses `model` as a path. The runner that would decide this is not built, so it is unverified.

## Time and GPU bounds

What holds (measured: probes B1 to B7, `Request.test_bounds`):

- Per-kind bounds, from the catalogue (B5):

  | Kind | Most minutes | Most GPUs |
  | --- | --- | --- |
  | `model-bench` | 60 | 1 |
  | `model-server-check` | 45 | 1 |
  | `art-batch` | 120 | 2 |

- No catalogue may go above 240 minutes or 4 GPUs (B6). A catalogue that says 241 minutes is refused whole (B7).
- A request over its kind's bounds (B1, B3) or with 0 minutes (B2) is refused with `over_bounds`.

Gaps:

- **Left-out bounds become the most (measured, B4).** A request that leaves out `minutes` and `gpus` gets its kind's most: 60 minutes and 1 GPU for `model-bench` (`labjobs.py:231`, `request`). This is by design, but the default is the most, not the least.
- **Nothing enforces time or GPU use (read and measured, B9).** At this commit, a bound is a number checked in the request and nothing more. `lab_job_call` and `labjobs.py` contain no `activeDeadlineSeconds`, no GPU resource limit and no timer. The documented enforcer is a lab-infra Kubernetes Job with `activeDeadlineSeconds` and a GPU limit (`docs/lab-jobs.md:63`), and it is not built. Real time and GPU enforcement is unverified.
- **No limit on jobs per run (measured, B8 and B9).** Through the tool, one run started 10 jobs with 10 different keys, and all 10 were accepted. Neither the tool nor `labjobs.py` counts jobs. `429 run_limit` and `503 lab_busy` appear only in the documented contract (`docs/lab-jobs.md:50-51`), which the unbuilt broker is meant to keep. The test fake has no limit either. The "four jobs per run" in the review of #6319 is that later change's default, not this commit's.

## Grant enforcement on result and file reads

What holds (measured: G1 to G3, `Tool` tests):

- The tool reads `result` only for a job id in its own started-jobs ledger, and only while the current grant still names that job's kind.
- Once the kind is revoked from the grant, `result` is refused with `not_started_here` (G1). With no `lab_jobs` at all, the tool is not open (G2). A job id this run never started is refused with `not_started_here` (G3).
- `file` is called only from within `result`, so the same checks cover it.

Gaps:

- **These checks are not a boundary (measured, G4).** The shell holds the session grant. A direct `POST /v1/session/lab/job/result` with that grant, bypassing the tool, was answered `200` by the test fake. What a real broker would answer is not built (G5). So, at this commit, ownership of a job and the kinds a grant names are enforced on `result` and `file` reads only inside the ghost's own process. Broker-side checks are follow-up work: answering only for the grant's own run, and re-checking the kinds the grant names now on every `result` and `file` read, not only at start.
- **The ledger is the ghost's own file (measured, G7 and G8).** The started-jobs ledger is `lab-jobs-started.json` in the tool's state folder, mode `0600`, owned by the same user as the shell. After the shell wrote a job id it never started into the ledger, the tool sent the read to the broker; only the fake refused it, with `no_job`. The ledger stops mistakes, not a determined shell.
- **A damaged ledger is treated as empty (measured, G9 and G10; read at `scripts/ghosts_mcp.py:1166-1174`).** `_started_jobs` turns `OSError` and `ValueError` into `{}`. After the ledger was damaged, `result` for a job this run had started was refused with `not_started_here` (G9). The next `start` then overwrote the ledger: 1 job was kept of the 10 started before (G10). The run quietly loses the right to read its earlier jobs' results, and no error tells it why.
- **No restart recovery to check.** This commit keeps no job state outside the ghost's own ledger. There is no broker-side spool, and no rebuilding of jobs, keys or counts after a restart. The swallowed read error in the review of #6319 (`labjobs.py:426`) is in #6319's `JobDesk`, which is not in this commit. The closest thing here is the damaged-ledger behaviour above.

## Read-only result delivery

What holds (measured: R1, `Results.test_written_read_only_all_or_none`, `Tool.test_a_bad_answer_writes_nothing`):

- Nothing is written until every file has been checked: only the kind's names, each once, within its count and size caps (`labjobs.py:263`, `check_listing`), and bytes that match the listed sha256 (`labjobs.py:311`, `check_file`).
- The files are written into a temporary folder, chmodded, then renamed into place (`labjobs.py:328-356`). That gives a `0555` folder holding `0444` files (R1).
- A folder already in place is never overwritten (`already_written`).

Gaps:

- **Read-only means mode bits only (measured, R2 and R3).** The files belong to the same user as the ghost's shell (R2), so the shell can `chmod` them back and rewrite them. It did so here (R3).
- **Asking again does not re-check (measured, R3; read at `scripts/ghosts_mcp.py:1266`).** A second `result` checks only `os.path.isdir(<folder>/<job>)` and returns the folder without re-checking any hash. After the rewrite in R3, it returned the folder with the changed content and fetched nothing.
- **A planted folder is accepted (measured, R4).** If a folder by the job's name exists before the first `result`, it is returned as the job's results. Its content was not fetched from the lab and was never checked. `os.path.isdir` also follows a symbolic link.
- So the hashes are checked once, at write time. After that, nothing guards the integrity of the results against the run's own process. "Read-only" here guards against accidental edits, not against the shell.

## What was not verified

- **That 4301d36f is exactly 262edb100fa3's tree.** 262edb100fa3 cannot be fetched from GitHub. The link rests on the lab hand-over marker, the pull request text and the matching file list.
- **The real broker's three routes.** They are not served at this commit (G5). The fake's route, verb and grant refusals are compared with the real `SessionPort.handle` by `RealBroker.test_the_fake_door_answers_as_the_real_one` (passed in command 1). The fake's answers with a job, a listing, a file's bytes, `409 key_reused` and `404 no_job`/`no_file` follow `docs/lab-jobs.md` only.
- **Any GPU or time enforcement, and the lab-infra runner.** Neither exists at this commit, and this run has no lab access.
- **One real job on the lab's GPUs.** None was run.
- **The whole suite on 4301d36f.** Only `test_lab_jobs.py` was run here. The full-suite numbers above are CI's, from run 51506450998.

## Checked again on 2027-01-01

The run of 2027-01-01 could not repeat commands 1 to 3: it could fetch neither 262edb100fa3 nor 4301d36f (the forge asked for a login and the shallow clone lacks both), and the company records it could read do not carry #5986 under that number. **The measurements above are the 2026-12-28 runs' own, not repeated on 2027-01-01.**

What it did measure, on today's `main` (`8ed752a`), so that this report is not read as saying the gaps are closed:

| Command (from the repository's root) | Result (measured 2027-01-01) |
| --- | --- |
| `git ls-tree -r --name-only origin/main \| grep -cE "labjobs\|lab-jobs\|test_lab_jobs"` | `0`: no lab-job module, catalogue or test on `main` |
| `grep -c "/v1/session/lab/job" broker/broker.py` | `0`: the broker serves no lab-job route |
| `grep -l "lab_jobs" broker/*.py` | nothing: no grant names lab-job kinds |
| `grep -n "lab_job" scripts/ghosts_mcp.py` | nothing: the ghosts tool offers no lab-job tool |

So every gap listed above is still open on `main`, and no ghost run can ask the lab for a GPU job today.

## The probe script

To run it: save it outside the checkout as `probe_lab_jobs.py`, then run `python3 -I probe_lab_jobs.py <worktree of 4301d36f>`. It uses the commit's own `tests/test_lab_jobs.py` (`FakeLab`, `GRANT`). It writes only into a temporary folder.

```python
"""Probes of commit 4301d36f (the GitHub squash of lab head 262edb100fa3) for control#5462.
Run: python3 -I probe_lab_jobs.py <checkout of 4301d36f>. Prints one line per observation; changes nothing in the checkout."""
import json, os, stat, sys, tempfile, unittest
from unittest import mock

root = os.path.abspath(sys.argv[1])
sys.path[:0] = [os.path.join(root, "tests"), os.path.join(root, "scripts")]
import test_lab_jobs as t  # noqa: E402  (its FakeLab, GRANT, folder)
import ghosts_mcp  # noqa: E402
from agentlib import labjobs  # noqa: E402

C = labjobs.load_catalogue()


def say(tag, text):
    print(f"{tag}: {text}")


def refused(body, allowed=("model-bench",)):
    try:
        labjobs.check_request(body, C, allowed)
        return "accepted"
    except labjobs.Refused as r:
        return r.reason


def base(**ch):
    b = {"schema": 1, "key": "k1", "kind": "model-bench", "args": {"model": "qwen3"}, "minutes": 20, "gpus": 1}
    b.update(ch)
    return b


# N: named-job restrictions
say("N1 unknown kind 'shell'", refused(base(kind="shell"), ("shell", "model-bench")))
say("N2 catalogue kind not in grant 'art-batch'", refused(base(kind="art-batch")))
say("N3 grant as a string 'model-bench'", refused(base(), "model-bench"))
say("N4 extra arg 'cmd'", refused(base(args={"model": "qwen3", "cmd": "rm"})))
say("N5 model with a space", refused(base(args={"model": "qwen3 --x"})))
say("N6 model '..'-shaped 'a..b'", refused(base(args={"model": "a..b"})))
say("N7 art sheet '../x.json'", refused({"schema": 1, "key": "k", "kind": "art-batch", "args": {"world": "w", "sheet": "../x.json", "count": 1}, "minutes": 1, "gpus": 1}, ("art-batch",)))
say("N8 integer arg as 1.0", refused(base(args={"model": "qwen3", "cases": 1.0})))
say("N9 extra top-level field 'image'", refused(base(image="x")))

# B: time and GPU bounds
say("B1 minutes 61 (model-bench max 60)", refused(base(minutes=61)))
say("B2 minutes 0", refused(base(minutes=0)))
say("B3 gpus 2 (model-bench max 1)", refused(base(gpus=2)))
r = labjobs.request(C, ["model-bench"], "k2", "model-bench", {"model": "qwen3"})
say("B4 left-out minutes/gpus become", f"minutes={r['minutes']} gpus={r['gpus']}")
for k, e in C.items():
    say(f"B5 catalogue bound {k}", f"max_minutes={e['max_minutes']} max_gpus={e['max_gpus']}")
say("B6 hard caps in code", f"MOST_MINUTES={labjobs.MOST_MINUTES} MOST_GPUS={labjobs.MOST_GPUS}")
try:
    labjobs.parse_catalogue(json.dumps({"schema": 1, "kinds": {"x": {"about": "a", "max_minutes": 241, "max_gpus": 1, "args": {}, "results": {"names": ["a"], "max_files": 1, "max_file_bytes": 1, "max_bytes": 1}}}}))
    say("B7 catalogue max_minutes 241", "accepted")
except labjobs.CatalogueError:
    say("B7 catalogue max_minutes 241", "CatalogueError")


class Probe(unittest.TestCase):
    def runTest(self):
        pass


case = Probe()
lab = t.FakeLab(case, ["model-bench"])
grant = {"grant": t.GRANT, "url": lab.url, "lab_jobs": ["model-bench"]}
state = tempfile.mkdtemp()
out = os.path.join(state, "lab-jobs")
os.environ.update(GHOSTS_STATE_DIR=state, GHOSTS_LAB_JOBS_DIR=out)


def call(g=None, **a):
    failed, text = ghosts_mcp.tool_call(g or grant, "lab_job", a, sleep=lambda s: None)
    return failed, (json.loads(text) if text.startswith("{") else text)


def start(key):
    return call(op="start", key=key, kind="model-bench", args={"model": "qwen3"})


# B8: how many jobs one run may start through the tool
jobs = [start(f"many-{i}")[1].get("job") for i in range(10)]
say("B8 distinct keys started through the tool in one run", f"{sum(1 for j in jobs if j)} of 10 accepted by the tool (the fake lab has no run limit either)")
import inspect
code = inspect.getsource(ghosts_mcp.lab_job_call) + inspect.getsource(labjobs)
for word in ("run_limit", "activeDeadlineSeconds", "nvidia.com/gpu"):
    say(f"B9 '{word}' in lab_job_call or labjobs.py", "present" if word in code else "absent")

# G: grant enforcement on result and file reads
job = jobs[0]
say("G1 result with the kind revoked from the grant", str(call({**grant, "lab_jobs": ["art-batch"]}, op="result", job=job)[1])[:80])
say("G2 result with no lab_jobs in the grant", str(call({**grant, "lab_jobs": []}, op="result", job=job)[1])[:80])
say("G3 result for a job id this run never started", call(op="result", job="job-9999-model-bench")[1].get("refused"))
# The shell holds the grant: calling the route itself bypasses the tool.
import urllib.request
req = urllib.request.Request(lab.url + "/v1/session/lab/job/result", data=json.dumps({"schema": 1, "job": job}).encode(), method="POST",
                             headers={"Authorization": f"Bearer {t.GRANT}", "Content-Type": "application/json"})
say("G4 direct POST /result with the grant, bypassing the tool (fake lab)", f"status {urllib.request.urlopen(req).status}")
rb = open(os.path.join(root, "broker", "broker.py"), encoding="utf-8").read()
say("G5 broker/broker.py serves /v1/session/lab/job", "yes" if "/v1/session/lab/job" in rb else "no")
say("G6 a grant's lab_jobs set anywhere in broker/*.py", "yes" if any("lab_jobs" in open(os.path.join(root, "broker", f), encoding="utf-8", errors="replace").read()
    for f in os.listdir(os.path.join(root, "broker")) if f.endswith(".py")) else "no")
# The started-jobs ledger: the tool's only memory of whose job is whose.
ledger = os.path.join(state, "lab-jobs-started.json")
say("G7 ledger file mode", oct(stat.S_IMODE(os.stat(ledger).st_mode)))
with open(ledger, "w") as h:
    json.dump({"job-0042-model-bench": "model-bench"}, h)
say("G8 after the shell edits the ledger, result for an id it wrote", call(op="result", job="job-0042-model-bench")[1].get("refused", "not refused by the tool"))
with open(ledger, "w") as h:
    h.write("{not json")
say("G9 result for a started job once the ledger is damaged", call(op="result", job=job)[1].get("refused"))
start("after-damage")
say("G10 ledger after the next start", f"{len(json.load(open(ledger)))} job(s) kept (10 were started before the damage)")

# R: read-only result delivery
os.makedirs(out, exist_ok=True)
fresh = start("ro-1")[1]["job"]
lab.finish(fresh, {"scores.json": b'{"pass": 1}', "summary.md": b"one"})
said = call(op="result", job=fresh)[1]
d = said["folder"]
say("R1 folder / file modes", f"{oct(stat.S_IMODE(os.stat(d).st_mode))} / {oct(stat.S_IMODE(os.stat(os.path.join(d, 'scores.json')).st_mode))}")
say("R2 owner of the files is this process's uid", str(os.stat(d).st_uid == os.getuid()))
os.chmod(d, 0o755); os.chmod(os.path.join(d, "scores.json"), 0o644)
with open(os.path.join(d, "scores.json"), "wb") as h:
    h.write(b'{"pass": 999}')
seen = len(lab.seen)
again = call(op="result", job=fresh)[1]
say("R3 after the shell chmods and rewrites a file, result again", f"folder returned={again.get('folder') == d}, files fetched again={len(lab.seen) - seen - 1}, content now={open(os.path.join(d, 'scores.json'), 'rb').read()!r}")
other = start("ro-2")[1]["job"]
lab.finish(other, {"scores.json": b"real"})
os.makedirs(os.path.join(out, other))
with open(os.path.join(out, other, "scores.json"), "wb") as h:
    h.write(b"planted")
said = call(op="result", job=other)[1]
say("R4 a folder planted before the first result", f"folder returned={said.get('folder') == os.path.join(out, other)}, content={open(os.path.join(out, other, 'scores.json'), 'rb').read()!r}")
os.chmod(d, 0o755)
for top, dirs, _ in os.walk(state):
    for n in dirs:
        os.chmod(os.path.join(top, n), 0o700)
```

## Probe output

Measured on 2026-12-28, Python 3.12.3:

```text
N1 unknown kind 'shell': not_a_kind
N2 catalogue kind not in grant 'art-batch': not_a_kind
N3 grant as a string 'model-bench': not_a_kind
N4 extra arg 'cmd': bad_request
N5 model with a space: bad_request
N6 model '..'-shaped 'a..b': accepted
N7 art sheet '../x.json': bad_request
N8 integer arg as 1.0: bad_request
N9 extra top-level field 'image': bad_request
B1 minutes 61 (model-bench max 60): over_bounds
B2 minutes 0: over_bounds
B3 gpus 2 (model-bench max 1): over_bounds
B4 left-out minutes/gpus become: minutes=60 gpus=1
B5 catalogue bound model-bench: max_minutes=60 max_gpus=1
B5 catalogue bound model-server-check: max_minutes=45 max_gpus=1
B5 catalogue bound art-batch: max_minutes=120 max_gpus=2
B6 hard caps in code: MOST_MINUTES=240 MOST_GPUS=4
B7 catalogue max_minutes 241: CatalogueError
B8 distinct keys started through the tool in one run: 10 of 10 accepted by the tool (the fake lab has no run limit either)
B9 'run_limit' in lab_job_call or labjobs.py: absent
B9 'activeDeadlineSeconds' in lab_job_call or labjobs.py: absent
B9 'nvidia.com/gpu' in lab_job_call or labjobs.py: absent
G1 result with the kind revoked from the grant: {'refused': 'not_started_here', 'note': 'This run did not start that job. Use th
G2 result with no lab_jobs in the grant: Running a job on the lab is not open to this run.
G3 result for a job id this run never started: not_started_here
G4 direct POST /result with the grant, bypassing the tool (fake lab): status 200
G5 broker/broker.py serves /v1/session/lab/job: no
G6 a grant's lab_jobs set anywhere in broker/*.py: no
G7 ledger file mode: 0o600
G8 after the shell edits the ledger, result for an id it wrote: no_job
G9 result for a started job once the ledger is damaged: not_started_here
G10 ledger after the next start: 1 job(s) kept (10 were started before the damage)
R1 folder / file modes: 0o555 / 0o444
R2 owner of the files is this process's uid: True
R3 after the shell chmods and rewrites a file, result again: folder returned=True, files fetched again=0, content now=b'{"pass": 999}'
R4 a folder planted before the first result: folder returned=True, content=b'planted'
```
