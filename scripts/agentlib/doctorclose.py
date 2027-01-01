"""A doctor's ticket closes itself when its check passes again (decided
2026-12-09, the pipeline audit's "Doctor findings close their ticket when
the finding clears"; docs/shift-doctor.md, "Tickets close when fixed").

Two doctors file tickets, and each closes its own:

  - a `kind: doctor` job (the shift doctor, the media doctor, a business's
    stopped-pods doctor): its state counts the runs in a row that a cleared
    finding's check passed (agentlib/doctor.py `track_clearing`); at
    CLOSE_AFTER_PASSES the file job closes the ticket with `shift_comment`;
  - the CI doctors (`ci-doctor`, `ci-doctor-public`), whose model files
    "CI: <workflow> fails on <branch>: ..." tickets: the tickets step reads
    the workflow's runs on that branch, and once its newest
    CLOSE_AFTER_PASSES completed runs since the ticket was filed all
    succeeded, the file job closes it with `ci_comment`.

Only the job's own tickets: filed by the App, carrying the job's footer.
One that a person closed already is left as it is. Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .doctor import CLOSE_AFTER_PASSES, pass_count
from .forgewrite import ENGINE_LOGIN

__all__ = ["CI_DOCTORS", "CLOSE_AFTER_PASSES", "ticket_ref", "shift_comment", "ci_ticket", "ci_workflow_file", "ci_passed", "ci_comment", "close"]

CI_DOCTORS = ("ci-doctor", "ci-doctor-public")
_REF = re.compile(r"\A(?P<org>[A-Za-z0-9][A-Za-z0-9-]{0,38})/(?P<repo>[A-Za-z0-9._-]{1,100})#(?P<number>[0-9]{1,9})\Z")
# The CI doctor's titles (schedules/ci-doctor.md): `CI: <workflow> fails on <default branch>: <cause>`
# (in the tracker with ` in <repository>` before the colon: schedroute.ci_title).
_CI_TITLE = re.compile(r"\ACI: (?P<workflow>.{1,200}?) fails on (?P<branch>[^\s:]{1,200})(?: in [A-Za-z0-9._-]{1,100})?:")
_FAILED = ("failure", "timed_out", "startup_failure")
# Runs that say nothing either way: neither a pass nor a fail.
_NEUTRAL = ("cancelled", "skipped", "neutral", "stale", "action_required")


def ticket_ref(org: str, ref) -> tuple[str, int] | None:
    """(repository, number) of a state's `org/repo#n` in this organisation."""
    match = _REF.match(str(ref or ""))
    if not match or match.group("org").lower() != str(org).lower():
        return None
    return match.group("repo"), int(match.group("number"))


def _when(value: str, tz) -> str:
    try:
        moment = datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return str(value or "")
    return moment.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z") if tz else moment.strftime("%Y-%m-%d %H:%M UTC")


def shift_comment(entry: dict, job: str, tz=None) -> str:
    """The comment on a `kind: doctor` job's ticket as it closes."""
    return (f"Closing: the {job}'s check `{entry.get('check') or 'unknown'}` passed again on {pass_count(entry)} runs in a row "
            f"(the latest at {_when(entry.get('passed_at') or '', tz)}), and the finding \"{entry.get('title') or entry.get('key')}\" is no longer "
            f"found since {_when(entry.get('gone_at') or '', tz)}.\n\nIf it comes back, the {job} files it again. If this was closed in error, "
            "reopen it.\n\n<!-- doctor-closed key=" + re.sub(r"[^A-Za-z0-9:_./-]", "_", str(entry.get("key") or ""))[:200] + " -->")


def ci_ticket(issue: dict, job_name: str, bot_login: str) -> tuple[str, str] | None:
    """(workflow, branch) of an open CI doctor ticket this job filed, or None:
    an issue (not a pull request) the App opened, with the CI doctor's title
    and this job's footer."""
    if not isinstance(issue, dict) or "pull_request" in issue or issue.get("state", "open") != "open":
        return None
    login = str((issue.get("user") or {}).get("login") or "")
    if login.lower() != str(bot_login).lower() and not ENGINE_LOGIN.fullmatch(login):
        return None
    if f"Filed by the scheduled job \"{job_name}\"" not in str(issue.get("body") or ""):
        return None
    match = _CI_TITLE.match(str(issue.get("title") or ""))
    return (match.group("workflow").strip(), match.group("branch")) if match else None


def ci_workflow_file(body: str) -> str:
    """The workflow file a CI doctor's ticket says is fixed when it is done
    (schedules/ci-doctor.md: its "Done when"), or ''. No ghost may change
    one, so such a ticket is a builder's."""
    text = re.sub(r"^ {0,3}(```+|~~~+).*?(?:^ {0,3}\1[`~]*\s*$|\Z)", "", str(body or ""), flags=re.M | re.S)       # a log's lines are no part of the ticket's
    done = re.split(r"^#{1,4}\s*Done when\s*$", text, flags=re.I | re.M)
    named = re.search(r"`(\.(?:github|forgejo)/workflows/[^`\n]+\.ya?ml)`|(?<![\w./-])(\.(?:github|forgejo)/workflows/[\w.-]+\.ya?ml)\b",
                      re.split(r"^#{1,4}\s", done[-1], maxsplit=1, flags=re.M)[0]) if len(done) > 1 else None
    return (named.group(1) or named.group(2)) if named else ""


def ci_passed(issue: dict, workflow: str, runs: list, passes: int = CLOSE_AFTER_PASSES) -> list[dict]:
    """The runs that show the workflow passes again: its newest `passes`
    completed runs, all created after the ticket and all successes (a
    cancelled or skipped run says nothing either way). One started again that
    isn't over, or was cancelled, is no success: what it was before no longer
    shows. [] when they do not."""
    opened = str(issue.get("created_at") or "")
    mine = [r for r in runs or () if isinstance(r, dict) and r.get("name") == workflow and str(r.get("created_at") or "") > opened
            and ((r.get("status") == "completed" and r.get("conclusion") not in _NEUTRAL) or (r.get("run_attempt") or 1) > 1)]
    mine.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    newest = mine[:passes]
    if len(newest) < passes or any(r.get("conclusion") != "success" for r in newest):
        return []
    return newest


def ci_comment(workflow: str, branch: str, runs: list, job: str, tz=None) -> str:
    """The comment on a CI doctor's ticket as it closes."""
    links = ", ".join(f"[{_when(r.get('created_at') or '', tz)}]({r.get('html_url') or r.get('url') or ''})" for r in runs)
    return (f"Closing: `{workflow}` passes on `{branch}` again: its last {len(runs)} runs succeeded ({links}).\n\n"
            f"If it fails again, the {job} files a new ticket. If this was closed in error, reopen it.\n\n"
            f"<!-- doctor-closed workflow={re.sub(r'[^A-Za-z0-9 _./-]', '_', workflow)[:200]} -->")


def close(gh, org: str, repo: str, number: int, body: str) -> str:
    """Comment and close one ticket; one that is closed already is left as
    it is. Returns what happened, in words. GitHubError is the caller's. A
    ticket from before its repository moved is answered with the number it
    has now, and that one is closed."""
    issue = gh.issue(org, repo, number) or {}
    number = issue["number"] if isinstance(issue.get("number"), int) else number
    if issue.get("state") == "closed":
        return f"{org}/{repo}#{number} was closed already"
    gh.comment(org, repo, number, body)
    gh.close_issue(org, repo, number, "completed")
    return f"closed {org}/{repo}#{number}"
