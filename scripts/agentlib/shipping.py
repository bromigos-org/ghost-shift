"""A merged change is not yet a finished one (docs/plane.md, "Shipping"). Merged, it waits in **Shipping** until it runs where its
repository's release flow puts it, and until its "Done when" holds there.
Only then is the tracker item Done (the Live state where the project has
one). The GitHub issue still closes at the merge (GitHub's own link); the
tracker item is the truth.

Where a merged change runs, by the repository's entry in projects.yml:

  * the lab repository (the shift doctor's `lab_repo`): the lab applies its
    default branch by GitOps, and verifies each merge by itself (lab-infra
    docs/OPERATIONS.md, "The lab verifies a merge"): its
    `lab-verify` workflow waits until Argo CD has synced every application
    the merge touched, Synced and Healthy at or after it, then runs the
    checks fixed at the merge (`verify` blocks in the merge commit's message,
    `verify/*.yaml` files it adds, or what the message's Done when names as
    code; never a pull request's or issue's text) read-only, and says so in
    the commit status `lab/verify` on the
    merge commit (`lab_verified`, only the lab's own word). Live once it is
    `success` (`roll` while it waits; `check`, failed, with the failed check,
    once it is `failure`). A merge with no such status VERIFY_GRACE_MINUTES
    after it (from before the workflow, or a run that never came), or with a
    `pending` or `error` the lab stopped looking at (VERIFY_LOOKBACK_MINUTES),
    is live at the merge, as it was before;
  * a change to the paths of an image the lab pins (`lab_charts`: chart ->
    the paths that go into its image): live only from one recorded chain per
    chart (`Stage.chain`; orchestrator plan P2-3, field research idea 7: of
    45 merges, 3 had a deploy event naming them):
      1. merge: the merge commit;
      2. pin: the lab's default branch pins, in `helm/<chart>/values.yaml`,
         an image at or after it (`pin` until then), and the commit that last
         set that pin;
      3. running: the lab's running check (lab-infra
         .github/workflows/lab-running.yml, `lab/running/<source>`, the
         source being each pins/sources.yaml entry that pins that file) said
         `success` on a lab commit at or after that pin: every pod of the
         image's workloads runs the pinned digest, Ready, as Kubernetes
         reports it (`roll` until then);
      4. check: the Done when, below.
    No step is assumed from time: until 2026-12-14 a pin 15 minutes old
    counted as rolled;
  * a path of the project's `deployed_paths` (a workflow of its own deploys
    it, brodec.ai): live once that workflow succeeded on the default branch
    after the merge (`roll` until then);
  * every other file: `shipped_by: release`, live once a published release
    carries the merge commit (`publish`); `shipped_by: deploy`, once its
    `deploy_workflow` succeeded on the default branch after the merge
    (`roll`); otherwise it runs from its default branch: live at the merge.

That is the rule the coordinator's note.py already used for the control
repository ("waits for the lab to roll ..."), made the engine's: note.py's
LAB_IMAGES is projects.yml's `lab_charts` for `agents`, and `live_where`
here answers what its `live_where` answered.

Then the "Done when" (`done_check`), where the system can check it, never by
running anything from the ticket's text:

  * a test it names (a test file or test, or a test command such as
    `python3 -m unittest ...`): the checks GitHub ran on the merge commit
    are all green (`passed`), any is red (`failed`), or some still run;
  * a page (an https address): it answers 2xx or 3xx from the tick, only
    for a public host (never an address of the lab, `page_refusal`);
  * anything else (another command, words): "Done when not checkable by
    the system", and liveness alone decides.

Pure functions over an `Ask` (the planner's reads, each counted against the
tick's budget). An answer the tick could not get this time is `Later`: the
item says nothing new and the next tick asks again.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import globs

__all__ = ["STEPS", "RUNNING_CONTEXT", "ROLL_MINUTES", "SHIPPING_DAYS", "VERIFY_CONTEXT", "VERIFY_GRACE_MINUTES", "Later", "Stage", "charts_touched", "outside_charts",
           "live_where", "lab_wrote", "lab_verified", "lab_stage", "done_when_of", "check_kind", "done_check", "change_checks", "CHANGE_EVENTS", "stage", "words", "page_refusal", "open_page", "Budget",
           "GitHubAsk"]

# What a merged change can wait for, in the order it meets them.
STEPS = ("pin", "roll", "publish", "check")
# The time the lab takes to apply a pin that landed on its default branch
# (Argo CD looks every three minutes); the shift doctor's `argo` check says
# when an application stays out of sync longer.
ROLL_MINUTES = 15
# How long after its merge a change is followed (the tracker's follow window).
SHIPPING_DAYS = 30
# The lab's own verification of a merge to its repository (lab-infra
# .github/workflows/lab-verify.yml): the commit status it writes, who writes
# it (a workflow's token), and how long a merge may have none before the old
# rule (live at the merge) holds.
VERIFY_CONTEXT = "lab/verify"
VERIFY_CREATOR = "github-actions[bot]"
# Where the lab repository lives on the lab's own forge no workflow writes them: a round in the
# lab hands what it saw to the account broker, which writes the status as the engine's account
# (broker/forgepins.py `says`; docs/lab-pins.md, "At the forge"). `lab_wrote` knows both.
VERIFY_GRACE_MINUTES = 120
# How long after a merge the lab still looks at a status that is not final
# (lab-infra scripts/verify/verify.py LOOKBACK_HOURS: its runs take the commits
# of the last 24 hours), and a margin for its last run. Past it a `pending`
# or `error` will never change: the lab stopped looking.
VERIFY_LOOKBACK_MINUTES = 24 * 60 + 60
# The lab's running check (lab-infra scripts/pins/running.py): one status per
# image source on a lab commit, `success` when the lab runs what that commit
# pins. Written by the workflow's token. At most RUNNING_COMMITS lab commits
# since the pin are read for it, newest first.
RUNNING_CONTEXT = "lab/running"
RUNNING_COMMITS = 4
PAGE_SECONDS = 10
_DIGEST = re.compile(r"\bsha256:[0-9a-f]{64}\b")
_SHA_PIN = re.compile(r"\bsha-([0-9a-f]{7,40})\b")
_URL = re.compile(r"https://[A-Za-z0-9.-]{1,200}(?::[0-9]{1,5})?(?:/[^\s)>\]`'\"]*)?")
_TEST_COMMAND = re.compile(r"\A(?:python3?\s+-m\s+(?:unittest|pytest)|pytest|go\s+test|cargo\s+test|npm\s+(?:run\s+)?test|pnpm\s+(?:run\s+)?test|yarn\s+test"
                           r"|flutter\s+test|dart\s+test|make\s+test|bats)\b")
_TEST_NAME = re.compile(r"(?<![\w/.-])(?:[\w.-]+/)*(?:test_[\w-]+\.py|[\w-]+_test\.(?:py|go|dart)|[\w-]+\.(?:test|spec)\.[jt]sx?|tests?/[\w./-]+\.\w{1,5})"
                        r"|\btest_[a-z0-9_]{3,80}\b|\bTest[A-Z][A-Za-z0-9_]{2,80}\b")
_CODE = re.compile(r"`([^`\n]{2,300})`")
_PRIVATE_SUFFIXES = (".local", ".lan", ".internal", ".home", ".arpa", ".localhost", ".invalid", ".test", ".example")


class Later(Exception):
    """A read the tick could not make this time (its budget, or GitHub)."""


@dataclass(frozen=True)
class Stage:
    """Where a merged change stands. `step`: one of STEPS, or `live` when
    it runs and its Done when passed or cannot be checked. `why`: what it
    waits for, or where it runs, in words. `check`: `passed`, `failed`,
    `waiting`, `not_checkable`, or '' (not asked yet: it is not live).
    `check_words`: the check in words."""
    step: str
    why: str
    check: str = ""
    check_words: str = ""
    # The recorded chain, in order: (link, value) pairs, `merge`, then per
    # chart `pin:<chart>` and `running:<chart>`, then `check`. Only what was
    # seen; a lab-pinned change is live only with every link.
    chain: tuple = ()

    @property
    def live(self) -> bool:
        return self.step == "live"


def charts_touched(lab_charts, files) -> list:
    """The lab charts whose image takes any of these files, by name."""
    return sorted({chart for chart, patterns in lab_charts for path in files if any(globs.match(p, path) for p in patterns)})


def outside_charts(lab_charts, files) -> bool:
    """Does any file go into no image the lab pins (or are there no files)?"""
    files = list(files)
    return not files or any(not any(globs.match(p, path) for _chart, patterns in lab_charts for p in patterns) for path in files)


def live_where(project, lab_repo: str, files, merged_at: str, ask, chain: list | None = None) -> tuple[str, str]:
    """(step, words): `live` with where it runs, or the step it waits for
    with what it waits for. `project`: its projects.yml entry, or None.
    `chain`, when given, gets each link seen (`Stage.chain`). Raises Later
    when a read could not be made."""
    chain = [] if chain is None else chain
    name = project.name if project is not None else ""
    if lab_repo and name.lower() == lab_repo.lower():
        return "live", f"the lab applies {lab_repo} from its default branch by GitOps"
    lab_charts = tuple(getattr(project, "lab_charts", ()) or ())
    charts = charts_touched(lab_charts, files) if lab_repo else []
    where = []
    for chart in charts:
        pins = ask.pins(chart)
        if not pins:
            return "pin", f"waits for the lab to pin an image of it: {lab_repo}'s {chart} pins none by commit"
        held = [pin for pin in pins if ask.contains(pin)]
        if not held:
            return "pin", f"waits for the lab to pin {chart} at or after its merge (a {lab_repo} pull request)"
        pinned = ask.pin_commit(chart)
        if not pinned:
            return "pin", f"{lab_repo}'s {chart} pins it, but no commit of its default branch set that pin"
        digest = ask.digest(chart)
        chain.append((f"pin:{chart}", f"{lab_repo}@{pinned[0][:12]} pins sha-{held[0][:12]}" + (f"@{digest}" if digest else "")))
        sources = _sources(ask, chart)
        if not sources:
            return "roll", f"{chart} is pinned at or after it; no pins/sources.yaml source of {lab_repo} pins it, so no running check can show it runs"
        # Every source that pins the chart's values file (helm/brodec-vector pins the bridge and the
        # wake relay, 2026-12-16): each one's running check, since the commit that last set a pin there.
        ran = []
        for source in sources:
            state, said, seen_on = ask.running(source, pinned[1])
            if state != "success":
                waits = f"{RUNNING_CONTEXT}/{source} {state}: {said}" if state else f"no {RUNNING_CONTEXT}/{source} since the pin"
                return "roll", f"{chart} is pinned at or after it; waits for the lab to run that digest ({waits})"[:300]
            ran.append(f"{RUNNING_CONTEXT}/{source} success on {lab_repo}@{seen_on[:12]}: {said}")
        chain.append((f"running:{chart}", "; ".join(ran)[:300]))
        where.append(chart)
    # Paths a deploy workflow of the project's own puts out (`deployed_paths`): live once it ran.
    deployed = tuple(getattr(project, "deployed_paths", ()) or ()) if project is not None else ()
    hit = []
    for workflow, patterns in deployed:
        if any(globs.match(p, path) for path in files for p in patterns):
            if not ask.deployed(workflow, merged_at):
                return "roll", f"waits for {workflow} to deploy it from the default branch"
            hit.append(workflow)
            where.append(f"{workflow}'s deploy")
    rest = [path for path in files if not (lab_repo and any(globs.match(p, path) for _chart, patterns in lab_charts for p in patterns))
            and not any(globs.match(p, path) for _workflow, patterns in deployed for p in patterns)]
    shipped_by = getattr(project, "shipped_by", "") if project is not None else ""
    if not files or rest or (not charts and not hit):
        if shipped_by == "release":
            if not ask.released(merged_at):
                return "publish", f"waits for a published {name} release that carries it ({project.release_flow or 'its release flow'})"[:300]
            where.append("a published release")
        elif shipped_by == "deploy":
            if not ask.deployed(project.deploy_workflow, merged_at):
                return "roll", f"waits for {project.deploy_workflow} to deploy it from the default branch"
            where.append(f"{project.deploy_workflow}'s deploy")
        else:
            where.append("its default branch since the merge")
    return "live", "runs from " + " and ".join(f"the lab's {w}" if w in charts else w for w in where)


def _sources(ask, chart: str) -> list:
    """The pins/sources.yaml sources that pin the chart's values file: the
    ask's `sources_of`, or its one `source_of` (an ask from before)."""
    many = getattr(ask, "sources_of", None)
    if callable(many):
        return [s for s in many(chart) or [] if s]
    one = ask.source_of(chart)
    return [one] if one else []


def done_when_of(body: str) -> str:
    """The ticket's "Done when", as the lead's grooming reads it (groom.done_line)."""
    from . import groom
    return groom.done_line({"plain": str(body or "")})


def check_kind(done_when: str) -> tuple[str, str]:
    """(kind, what) of the check a "Done when" names: (`test`, its name or
    command), (`page`, its address), (`command`, the command: not run by the
    system) or ('', why there is none)."""
    text = str(done_when or "")
    if not text.strip():
        return "", "the ticket has no Done when"
    code = [c.strip() for c in _CODE.findall(text)]
    for snippet in code:
        if _TEST_COMMAND.match(snippet):
            return "test", snippet
    found = _URL.search(text)
    if found:
        return "page", found.group(0).rstrip(".,;:")
    named = _TEST_NAME.search(text)
    if named:
        return "test", named.group(0)
    commands = [c for c in code if re.match(r"\A[a-z][\w.-]*(?:\s+\S+)+\Z", c)]
    if commands:
        return "command", commands[0]
    return "", "it names no test, page or command"


def page_refusal(url: str, resolve=socket.getaddrinfo) -> str:
    """Why the tick does not open this page ('' when it may): only https on a
    public host, never an address of the lab or a private network."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or not host:
        return "not an https address"
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES) or "." not in host:
        return "a private host name"
    try:
        ipaddress.ip_address(host)
        return "an IP address, not a host name"
    except ValueError:
        pass
    try:
        addresses = {info[4][0] for info in resolve(host, 443, proto=socket.IPPROTO_TCP)}
    except (OSError, UnicodeError):
        return "its host name does not resolve"
    if not addresses or not all(ipaddress.ip_address(a.split("%", 1)[0]).is_global for a in addresses):
        return "its host resolves to a private address"
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a 3xx answers the check; it is never followed
        return None


def open_page(url: str) -> int:
    """The status the page answers (one GET, no redirect followed, no
    credential), or 0 when it could not be reached."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "ghosts-done-when-check"})
    try:
        with opener.open(request, timeout=PAGE_SECONDS) as answer:
            return int(answer.status)
    except urllib.error.HTTPError as error:
        return int(error.code)
    except (urllib.error.URLError, OSError, ValueError):
        return 0


def done_check(done_when: str, ask) -> tuple[str, str]:
    """(outcome, words) of the Done-when check on a live change: `passed`,
    `failed`, `waiting` or `not_checkable`. Raises Later."""
    kind, what = check_kind(done_when)
    if kind == "test":
        runs, where, head = ask.checks(), "the merge commit", False
        if not runs:
            # A repository whose checks run on pull requests only: the change's own last commit.
            runs, where, head = ask.head_checks(), "the pull request's last commit (no check runs on the merge commit)", True
        runs = change_checks(runs, ask, head)
        if not runs:
            return "waiting", f"its Done when names a test ({what}); no check has run on the merge commit yet"
        red_runs = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") not in ("success", "neutral", "skipped")]
        red = sorted({r.get("name") or "a check" for r in red_runs})
        if red:
            # A check that failed on the merge commit and passed again on a later commit of the
            # branch that carries the change: the Done when holds there (2026-12-16: control#3515's
            # merge commit kept a flaky "Unit tests (as a copy)" red, in a test it never touched,
            # and the change waited at the check for good while main ran green).
            passed_later = getattr(ask, "passed_later", None)
            later = passed_later(red_runs) if callable(passed_later) else ""
            if later:
                return "passed", f"its Done when names a test ({what}); {', '.join(red)[:120]} failed on {where}, then passed on {later}, which carries it"
            return "failed", f"its Done when names a test ({what}); on {where} {', '.join(red)[:200]} failed"
        if any(r.get("status") != "completed" for r in runs):
            return "waiting", f"its Done when names a test ({what}); the checks on {where} still run"
        return "passed", f"its Done when names a test ({what}): the checks on {where} passed"
    if kind == "page":
        refusal = ask.page_refusal(what)
        if refusal:
            return "not_checkable", f"Done when not checkable by the system: the page {what} is {refusal}"
        status = ask.page(what)
        if 200 <= status < 400:
            return "passed", f"its Done when names a page: {what} answered {status}"
        if status == 0:
            return "waiting", f"its Done when names a page: {what} could not be reached this time"
        return "failed", f"its Done when names a page: {what} answered {status}"
    if kind == "command":
        return "not_checkable", f"Done when not checkable by the system: it names a command (`{what[:120]}`), and the system runs none from a ticket"
    return "not_checkable", f"Done when not checkable by the system: {what}"


# The events whose runs check the change itself. A dispatch or a schedule that ran on the
# default branch while the merge commit was its head (a scheduled job of the control
# repository, every few minutes) checks nothing of the change: on 2026-12-13 control#2750's
# Done when read "failed" for a day because `schedule agent-summary` failed on its merge
# commit, and the card sat in the stuck middle at `check` with the change's CI green.
CHANGE_EVENTS = ("push", "pull_request", "pull_request_target", "merge_group")
_JOB_URL = re.compile(r"/actions/runs/([0-9]{1,15})/job/")


def change_checks(runs: list, ask, head: bool = False) -> list:
    """The check runs of `runs` that check the change: without the jobs of
    Actions runs another event started on the same commit (`side_runs`). Asked
    only when one of them is red or still running, so a green commit costs no
    read. An ask without `side_runs` keeps them all."""
    unsettled = [r for r in runs if r.get("status") != "completed" or r.get("conclusion") not in ("success", "neutral", "skipped")]
    side_runs = getattr(ask, "side_runs", None)
    if not unsettled or not callable(side_runs):
        return runs
    side = side_runs(head)
    if not side:
        return runs

    def run_of(check: dict) -> int | None:
        found = _JOB_URL.search(str(check.get("details_url") or ""))
        return int(found.group(1)) if found else None

    return [r for r in runs if run_of(r) not in side]


def lab_wrote(row) -> bool:
    """Is this commit status the lab's own word: a workflow's token at GitHub, the account broker's at the
    forge (agentlib/forgechecks.py `by_engine`)? Anyone who may write the repository can set one of any name."""
    return row.get("by_engine") is True if "by_engine" in row else (row.get("creator") or {}).get("login") == VERIFY_CREATOR


def lab_verified(statuses, org: str, lab_repo: str) -> tuple[str, str]:
    """(state, description) of the newest `lab/verify` status among a commit's
    statuses (newest first, with their creators) that the lab itself wrote
    (`lab_wrote`; at GitHub its target is a run of the lab repository's
    Actions too). ('', '') when there is none."""
    runs = f"https://github.com/{org}/{lab_repo}/actions/runs/".lower()
    for row in statuses or []:
        if not isinstance(row, dict) or row.get("context") != VERIFY_CONTEXT:
            continue
        if not lab_wrote(row) or "by_engine" not in row and not str(row.get("target_url") or "").lower().startswith(runs):
            continue
        return str(row.get("state") or ""), " ".join(str(row.get("description") or "").split())[:200]
    return "", ""


def lab_stage(lab_repo: str, merged_at: str, done_when: str, ask) -> Stage:
    """Where a merge to the lab repository stands, by the lab's own
    verification (`lab/verify`), then its Done when as for any change.
    Raises Later."""
    state, said = ask.lab_verify()
    if not state:
        if ask.minutes_since(merged_at) < VERIFY_GRACE_MINUTES:
            return Stage("roll", f"waits for Argo CD to sync it and for the lab to verify it ({lab_repo}'s {VERIFY_CONTEXT})")
        why = f"the lab applies {lab_repo} from its default branch by GitOps (no {VERIFY_CONTEXT} for it)"
    elif state == "success":
        why = f"Argo CD synced it and the lab verified it ({VERIFY_CONTEXT}: {said})"
    elif state == "failure":
        return Stage("check", f"Argo CD synced {lab_repo}'s change", "failed", f"the lab's verification failed ({VERIFY_CONTEXT}: {said})")
    elif ask.minutes_since(merged_at) < VERIFY_LOOKBACK_MINUTES:
        return Stage("roll", f"waits for the lab's verification ({VERIFY_CONTEXT} {state}: {said})"[:300])
    else:
        # The lab stopped looking with no final word (2026-12-16: lab-infra#1196's `error`, "Argo CD
        # has not synced neo4j", stood for good while neo4j waited days on a claim it keeps by
        # design, and the change sat at the roll-out). As with no status at all: live at the
        # merge by GitOps, the words saying the lab never verified it, and the Done when as for
        # any change. The shift doctor's `argo` check follows an application that stays out of sync.
        why = (f"the lab applies {lab_repo} from its default branch by GitOps; the lab stopped verifying it "
               f"at {VERIFY_CONTEXT} {state} ({said})")[:300]
    outcome, check_words = done_check(done_when, ask)
    if state == "success" and outcome == "not_checkable":
        # The lab ran what the Done when names as code, or found nothing it may check.
        outcome = "passed" if " passed" in said else "not_checkable"
        check_words = f"the lab's verification: {said}"
    if outcome in ("passed", "not_checkable"):
        return Stage("live", why, outcome, check_words)
    return Stage("check", why, outcome, check_words)


def stage(project, lab_repo: str, files, merged_at: str, done_when: str, ask) -> Stage:
    """Where a merged change stands: the step it waits for, or `live`, with
    the chain seen so far. Raises Later."""
    name = project.name if project is not None else ""
    if lab_repo and name.lower() == lab_repo.lower():
        return lab_stage(lab_repo, merged_at, done_when, ask)
    chain = [("merge", getattr(ask, "sha", "") or "")]
    step, why = live_where(project, lab_repo, files, merged_at, ask, chain)
    if step != "live":
        return Stage(step, why, chain=tuple(chain))
    outcome, check_words = done_check(done_when, ask)
    chain.append(("check", outcome))
    if outcome in ("passed", "not_checkable") and chain_complete(project, lab_repo, files, chain):
        return Stage("live", why, outcome, check_words, tuple(chain))
    if outcome in ("passed", "not_checkable"):
        return Stage("roll", "the chain from merge to running image is not whole", outcome, check_words, tuple(chain))
    return Stage("check", why, outcome, check_words, tuple(chain))


def chain_complete(project, lab_repo: str, files, chain) -> bool:
    """Every link a live mark needs: the merge commit, and for each lab chart
    the change touches its pin and its running proof, and the check."""
    links = dict(chain)
    charts = charts_touched(tuple(getattr(project, "lab_charts", ()) or ()), files) if lab_repo else []
    if not charts:
        return "check" in links
    return (bool(re.fullmatch(r"[0-9a-f]{40}", str(links.get("merge") or ""))) and "check" in links
            and all(f"pin:{c}" in links and f"running:{c}" in links for c in charts))


def chain_words(chain) -> str:
    """The chain as the tracker comment's record: one line per link."""
    return "\n".join(f"- {link}: {value}" for link, value in chain if value)


def words(where: str, found: Stage) -> str:
    """The tracker comment for a stage of the change `where` (`app#13`)."""
    if found.live:
        done = "its Done when passed there" if found.check == "passed" else "liveness alone decides"
        record = f"\n\nThe record:\n{chain_words(found.chain)}" if len(found.chain) > 2 else ""
        return f"Done: {where} is live ({found.why}), and {done}.\n\n{found.check_words}.{record}"
    if found.step == "check":
        return (f"Shipping, waiting for the Done-when check: {where} is live ({found.why}), and {found.check_words}. "
                "The item is Done once the check passes there.")
    names = {"pin": "the lab pin", "roll": "the roll-out", "publish": "the publish"}
    return (f"Shipping, waiting for {names[found.step]}: {where} was merged and {found.why}. "
            "The item is Done once it runs there and its Done when holds.")


class Budget:
    """The reads the tick may make for shipping, shared by every change."""

    def __init__(self, calls: int):
        self.left = calls

    def spend(self) -> None:
        if self.left <= 0:
            raise Later("the tick's reads for shipping are spent")
        self.left -= 1


class GitHubAsk:
    """The reads `stage` asks for one merged pull request, from GitHub, each
    counted against `budget` and each made once a tick (`memo`, shared by
    every change). A read GitHub refuses is Later, never an answer."""

    def __init__(self, gh, org: str, repo: str, pull: dict, lab_repo: str, now, budget: Budget, memo: dict, default_branch: str = "main",
                 resolve=socket.getaddrinfo, fetch=open_page):
        self.gh, self.org, self.repo, self.pull, self.lab_repo, self.now = gh, org, repo, pull, lab_repo, now
        self.sha = str(pull.get("merge_commit_sha") or "")
        self.budget, self.memo, self.default_branch, self.resolve, self.fetch = budget, memo, default_branch, resolve, fetch

    def _read(self, key, call):
        if key not in self.memo:
            from .github import GitHubError
            self.budget.spend()
            try:
                self.memo[key] = call()
            except GitHubError as error:
                raise Later(f"GitHub answered {error.status}") from error
        return self.memo[key]

    def pins(self, chart: str) -> list:
        text, _blob = self._read(("values", chart), lambda: self.gh.file_text(self.org, self.lab_repo, f"helm/{chart}/values.yaml", "HEAD"))
        return sorted(set(_SHA_PIN.findall(text or "")))[:5]

    def contains(self, pin: str) -> bool:
        if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
            raise Later("the merge commit is not known")
        return self._read(("compare", self.repo, self.sha, pin), lambda: self.gh.compare_status(self.org, self.repo, self.sha, pin)) in ("ahead", "identical")

    def pinned_lately(self, chart: str) -> bool:
        since = (self.now - _minutes(ROLL_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return bool(self._read(("lately", chart), lambda: self.gh.path_changed_since(self.org, self.lab_repo, f"helm/{chart}/values.yaml", since)))

    def pin_commit(self, chart: str) -> tuple[str, str] | None:
        """(sha, committed at) of the lab default branch's newest commit to the chart's values."""
        rows = self._read(("pin_commit", chart), lambda: self.gh.commits_touching(self.org, self.lab_repo, f"helm/{chart}/values.yaml", 1))
        for row in rows or []:
            sha = str((row or {}).get("sha") or "")
            at = str((((row or {}).get("commit") or {}).get("committer") or {}).get("date") or "")
            if re.fullmatch(r"[0-9a-f]{40}", sha) and at:
                return sha, at
        return None

    def digest(self, chart: str) -> str:
        text, _blob = self._read(("values", chart), lambda: self.gh.file_text(self.org, self.lab_repo, f"helm/{chart}/values.yaml", "HEAD"))
        found = _DIGEST.findall(text or "")
        return found[0] if len(set(found)) == 1 else ""

    def sources_of(self, chart: str) -> list:
        """The lab's pins/sources.yaml sources whose pins name helm/<chart>/values.yaml, in the file's order."""
        text, _blob = self._read(("sources",), lambda: self.gh.file_text(self.org, self.lab_repo, "pins/sources.yaml", "HEAD"))
        return list(sources_pinning(text or "").get(f"helm/{chart}/values.yaml", ()))

    def source_of(self, chart: str) -> str:
        """The one source that pins the chart's values file, or '' (none, or several: `sources_of`)."""
        found = self.sources_of(chart)
        return found[0] if len(found) == 1 else ""

    def running(self, source: str, since: str) -> tuple[str, str, str]:
        """(state, description, lab commit) of the newest `lab/running/<source>`
        status the lab's workflow wrote on a default-branch commit at or after
        `since` (the pin's commit time), newest commit first; ('', '', '') when none."""
        commits = self._read(("lab_commits", since), lambda: self.gh.commits_since(self.org, self.lab_repo, since, RUNNING_COMMITS))
        for row in (commits or [])[:RUNNING_COMMITS]:
            sha = str((row or {}).get("sha") or "")
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                continue
            statuses = self._read(("statuses", self.lab_repo, sha), lambda: self.gh.commit_statuses(self.org, self.lab_repo, sha))
            for st in statuses or []:
                if not isinstance(st, dict) or st.get("context") != f"{RUNNING_CONTEXT}/{source}":
                    continue
                if not lab_wrote(st):
                    continue
                return str(st.get("state") or ""), " ".join(str(st.get("description") or "").split())[:200], sha
        return "", "", ""

    def released(self, merged_at: str) -> bool:
        refused = None
        for release in self._read(("releases", self.repo), lambda: self.gh.releases(self.org, self.repo)) or []:
            if release.get("draft") or not release.get("tag_name") or str(release.get("published_at") or "") < str(merged_at or ""):
                continue
            if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
                raise Later("the merge commit is not known")
            tag = release["tag_name"]
            # A compare GitHub refuses (a tag it answers 404 for, every tick) is not "does not carry it": the
            # other releases are still compared, and the refusal is raised again only when none of them proves
            # the publish, so the change stays pending (control#6373). Reads that ran out stop the search at once.
            try:
                status = self._read(("compare", self.repo, self.sha, tag), lambda: self.gh.compare_status(self.org, self.repo, self.sha, tag))
            except Later as error:
                from .github import GitHubError
                if not isinstance(error.__cause__, GitHubError):
                    raise
                refused = refused or error
                continue
            if status in ("ahead", "identical"):
                return True
        if refused is not None:
            raise refused
        return False

    def deployed(self, workflow: str, merged_at: str) -> bool:
        runs = self._read(("runs", self.repo, workflow), lambda: self.gh.workflow_runs(self.org, self.repo, workflow)) or []
        return any(r.get("conclusion") == "success" and r.get("head_branch") == self.default_branch and str(r.get("created_at") or "") >= str(merged_at or "")
                   for r in runs)

    def lab_verify(self) -> tuple[str, str]:
        """The lab's own verification of this merge (`lab_verified`)."""
        if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
            raise Later("the merge commit is not known")
        rows = self._read(("statuses", self.repo, self.sha), lambda: self.gh.commit_statuses(self.org, self.repo, self.sha))
        return lab_verified(rows, self.org, self.repo)

    def minutes_since(self, when: str) -> float:
        from . import markers
        at = markers.parse_time(when) if when else None
        return (self.now - at).total_seconds() / 60 if at is not None else 0.0

    def checks(self) -> list:
        if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
            raise Later("the merge commit is not known")
        return self._read(("checks", self.repo, self.sha), lambda: self.gh.check_runs(self.org, self.repo, self.sha)) or []

    def head_checks(self) -> list:
        head = str((self.pull.get("head") or {}).get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", head):
            return []
        return self._read(("checks", self.repo, head), lambda: self.gh.check_runs(self.org, self.repo, head)) or []

    def side_runs(self, head: bool = False) -> set:
        """The ids of the Actions runs on the merge commit (the pull request's
        last commit, `head`) that another event than the change's started
        (CHANGE_EVENTS): a dispatch, a schedule."""
        sha = str((self.pull.get("head") or {}).get("sha") or "") if head else self.sha
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            return set()
        runs = self._read(("sha_runs", self.repo, sha), lambda: self.gh.runs_for_sha(self.org, self.repo, sha)) or []
        return {r["id"] for r in runs if isinstance(r, dict) and isinstance(r.get("id"), int) and r.get("event") not in CHANGE_EVENTS}

    def passed_later(self, red: list) -> str:
        """Where each of these red check runs (Actions jobs of the merge
        commit) passed again: for each one's workflow, the default branch's
        newest successful push run after it, on a commit that carries the
        merge commit, with every one of those checks green on that commit.
        `<branch>@<commit>`, or '' when any of them did not."""
        if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
            return ""
        by_run: dict = {}
        for check in red:
            found = _JOB_URL.search(str(check.get("details_url") or ""))
            if not found:
                return ""                           # a check of another app: nothing to compare it with
            by_run.setdefault(int(found.group(1)), set()).add(check.get("name"))
        where = ""
        for run_id, names in sorted(by_run.items()):
            run = self._read(("run", self.repo, run_id), lambda: self.gh.workflow_run(self.org, self.repo, run_id)) or {}
            workflow = run.get("workflow_id")
            if not workflow:
                return ""
            runs = self._read(("workflow_runs", self.repo, workflow), lambda: self.gh.workflow_runs(self.org, self.repo, str(workflow))) or []
            later = next((r for r in runs if r.get("head_branch") == self.default_branch and r.get("event") == "push"
                          and r.get("status") == "completed" and r.get("conclusion") == "success" and r.get("head_sha") != self.sha
                          and str(r.get("created_at") or "") > str(run.get("created_at") or "")), None)
            head = str((later or {}).get("head_sha") or "")
            if not re.fullmatch(r"[0-9a-f]{40}", head):
                return ""
            if self._read(("compare", self.repo, self.sha, head), lambda: self.gh.compare_status(self.org, self.repo, self.sha, head)) not in ("ahead", "identical"):
                return ""
            checks = self._read(("checks", self.repo, head), lambda: self.gh.check_runs(self.org, self.repo, head)) or []
            green = {c.get("name") for c in checks if c.get("status") == "completed" and c.get("conclusion") == "success"}
            if not names <= green:
                return ""
            where = f"{self.default_branch}@{head[:12]}"
        return where

    def page_refusal(self, url: str) -> str:
        return page_refusal(url, self.resolve)

    def page(self, url: str) -> int:
        if ("page", url) not in self.memo:
            self.budget.spend()
            self.memo[("page", url)] = self.fetch(url)
        return self.memo[("page", url)]


def sources_pinning(text: str) -> dict:
    """values file -> the names of the sources that pin it, in the file's
    order, from the lab's pins/sources.yaml (each `- name:` entry's `file:`
    lines). A chart can run several of the lab's images: helm/brodec-vector
    pins the vector bridge and the wake relay, helm/brodec-matrix the warden
    and the gif relay. Until 2026-12-16 a file two sources pinned was left
    out, and every change to those images waited at the roll-out for good
    ("no pins/sources.yaml source of lab-infra pins it")."""
    found: dict = {}
    name = ""
    for line in text.splitlines():
        entry = re.match(r"^\s*-\s+name:\s*([A-Za-z0-9._-]+)\s*$", line)
        if entry:
            name = entry.group(1)
            continue
        for path in re.findall(r"\bfile:\s*([A-Za-z0-9._/-]+\.ya?ml)", line):
            if name and name not in found.setdefault(path, []):
                found[path].append(name)
    return {k: tuple(v) for k, v in found.items() if v}


def _minutes(n: int):
    from datetime import timedelta
    return timedelta(minutes=n)
