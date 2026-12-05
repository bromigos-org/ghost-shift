"""A merged change is not yet a finished one (docs/plane.md, "Shipping";
the related change). Merged, it waits in **Shipping** until it runs where its
repository's release flow puts it, and until its "Done when" holds there.
Only then is the tracker item Done (the Live state where the project has
one). The GitHub issue still closes at the merge (GitHub's own link); the
tracker item is the truth.

Where a merged change runs, by the repository's entry in projects.yml:

  * the lab repository (the shift doctor's `lab_repo`): the lab applies its
    default branch by GitOps, so it is live at the merge;
  * a change to the paths of an image the lab pins (`lab_charts`: chart ->
    the paths that go into its image): live once every such chart's values
    (`helm/<chart>/values.yaml` on the lab's default branch) pin an image at
    or after the merge commit (`pin`), and that pin has been there ROLL_MINUTES,
    the time the lab takes to apply it (`roll`);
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

__all__ = ["STEPS", "ROLL_MINUTES", "SHIPPING_DAYS", "Later", "Stage", "charts_touched", "outside_charts", "live_where", "done_when_of", "check_kind",
           "done_check", "stage", "words", "page_refusal", "open_page", "Budget", "GitHubAsk"]

# What a merged change can wait for, in the order it meets them.
STEPS = ("pin", "roll", "publish", "check")
# The time the lab takes to apply a pin that landed on its default branch
# (Argo CD looks every three minutes); the shift doctor's `argo` check says
# when an application stays out of sync longer.
ROLL_MINUTES = 15
# How long after its merge a change is followed (the tracker's follow window).
SHIPPING_DAYS = 30
PAGE_SECONDS = 10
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


def live_where(project, lab_repo: str, files, merged_at: str, ask) -> tuple[str, str]:
    """(step, words): `live` with where it runs, or the step it waits for
    with what it waits for. `project`: its projects.yml entry, or None.
    Raises Later when a read could not be made."""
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
        if not any(ask.contains(pin) for pin in pins):
            return "pin", f"waits for the lab to pin {chart} at or after its merge (a {lab_repo} pull request)"
        if ask.pinned_lately(chart):
            return "roll", f"{chart} is pinned at or after it; waits for the lab to roll it out (Argo CD applies {lab_repo})"
        where.append(chart)
    shipped_by = getattr(project, "shipped_by", "") if project is not None else ""
    if outside_charts(lab_charts, files) or not charts:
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
        runs, where = ask.checks(), "the merge commit"
        if not runs:
            # A repository whose checks run on pull requests only: the change's own last commit.
            runs, where = ask.head_checks(), "the pull request's last commit (no check runs on the merge commit)"
        if not runs:
            return "waiting", f"its Done when names a test ({what}); no check has run on the merge commit yet"
        red = sorted({r.get("name") or "a check" for r in runs if r.get("status") == "completed"
                      and r.get("conclusion") not in ("success", "neutral", "skipped")})
        if red:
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


def stage(project, lab_repo: str, files, merged_at: str, done_when: str, ask) -> Stage:
    """Where a merged change stands: the step it waits for, or `live`.
    Raises Later."""
    step, why = live_where(project, lab_repo, files, merged_at, ask)
    if step != "live":
        return Stage(step, why)
    outcome, check_words = done_check(done_when, ask)
    if outcome in ("passed", "not_checkable"):
        return Stage("live", why, outcome, check_words)
    return Stage("check", why, outcome, check_words)


def words(where: str, found: Stage) -> str:
    """The tracker comment for a stage of the change `where` (`app#13`)."""
    if found.live:
        done = "its Done when passed there" if found.check == "passed" else "liveness alone decides"
        return f"Done: {where} is live ({found.why}), and {done}.\n\n{found.check_words}."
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

    def released(self, merged_at: str) -> bool:
        for release in self._read(("releases", self.repo), lambda: self.gh.releases(self.org, self.repo)) or []:
            if release.get("draft") or not release.get("tag_name") or str(release.get("published_at") or "") < str(merged_at or ""):
                continue
            if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
                raise Later("the merge commit is not known")
            tag = release["tag_name"]
            if self._read(("compare", self.repo, self.sha, tag), lambda: self.gh.compare_status(self.org, self.repo, self.sha, tag)) in ("ahead", "identical"):
                return True
        return False

    def deployed(self, workflow: str, merged_at: str) -> bool:
        runs = self._read(("runs", self.repo, workflow), lambda: self.gh.workflow_runs(self.org, self.repo, workflow)) or []
        return any(r.get("conclusion") == "success" and r.get("head_branch") == self.default_branch and str(r.get("created_at") or "") >= str(merged_at or "")
                   for r in runs)

    def checks(self) -> list:
        if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
            raise Later("the merge commit is not known")
        return self._read(("checks", self.repo, self.sha), lambda: self.gh.check_runs(self.org, self.repo, self.sha)) or []

    def head_checks(self) -> list:
        head = str((self.pull.get("head") or {}).get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", head):
            return []
        return self._read(("checks", self.repo, head), lambda: self.gh.check_runs(self.org, self.repo, head)) or []

    def page_refusal(self, url: str) -> str:
        return page_refusal(url, self.resolve)

    def page(self, url: str) -> int:
        if ("page", url) not in self.memo:
            self.budget.spend()
            self.memo[("page", url)] = self.fetch(url)
        return self.memo[("page", url)]


def _minutes(n: int):
    from datetime import timedelta
    return timedelta(minutes=n)
