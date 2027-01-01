"""A change to a job or to the goals, in a control repository that lives on
the lab's forge (docs/schedules.md, "On the lab's forge"): what an owner chose
on the Schedules screen, or said yes to when VECTOR drafted it.

On GitHub the tick's Act merges such a change itself. On the forge it can't:
nothing gets on a default branch there but by the merge lane, and the lane
lands only what the reviewer approved. So here:

  * Act has the broker open the pull request (forgepulls.py `draft_file`):
    one file, from the engine's working copy, by the engine's account;
  * while the owner's choice or yes is waiting, and only then, each plan
    takes the pull request through review and landing as a builder's
    (`carry_on`; builderprs.py `plan_pull`), held to one file with exactly
    the text they said yes to (`Own`), which Act reads again before it asks
    the lane;
  * it is done when the lane has landed it. A reviewer's no, a closed pull
    request, a file somebody else changed meanwhile, or GIVE_UP hours end it
    in plain words, and the pull request is closed.

Standard library only.
"""

from __future__ import annotations

import re

from . import builderprs, homes, prompts, scheduledraft
from .github import GitHubError

__all__ = ["BRANCH_RE", "from_draft_branch", "opened_here", "own", "screen_change", "wrong", "carry_on", "changes_asked", "GONE"]

# broker/forgetokens.py `_DRAFT_RE`: the broker opens one from no other branch.
BRANCH_RE = re.compile(r"(?:schedule-(?:edit|draft)/[a-z0-9][a-z0-9-]{0,80}|goals-draft/[0-9a-f]{8})")
GONE = "-"          # the text's hash, of a file that is taken away


def from_draft_branch(pull: dict) -> bool:
    return bool(BRANCH_RE.fullmatch(str((pull.get("head") or {}).get("ref") or "")))


def opened_here(cfg, pull: dict) -> bool:
    """One of these: opened by the engine's account, in the control repository, from a branch only such a change has."""
    base = str(((pull.get("base") or {}).get("repo") or {}).get("full_name") or "").lower()
    return from_draft_branch(pull) and (pull.get("user") or {}).get("login") == cfg.bot_login and base == f"{cfg.org}/{cfg.control_repo}".lower()


def own(path: str, text: str | None, branch: str) -> dict:
    """What the owner said yes to, as the plan hands it to Act."""
    return {"path": path, "sha256": GONE if text is None else scheduledraft.sha256(text), "branch": branch}


def screen_change(gh, org: str, control: str, base: str, kind: str, detail: dict) -> tuple:
    """(path, text, None for a removal; what the job was before; the file's blob on the default branch) of a change from the Schedules
    screen. DraftError as scheduledraft.screen_text."""
    job, blob = detail["job"], None
    if kind == "add_job":
        current = scheduledraft.template_text(detail.get("template") or job)
    else:
        current, blob = gh.file_text(org, control, scheduledraft.path_of(job), base)
    path, text = scheduledraft.screen_text(kind, detail, current)
    if path != scheduledraft.path_of(job) or kind == "add_job":
        _there, blob = gh.file_text(org, control, path, base)
    return path, text, current, blob


def wrong(gh, cfg, number: int, pull: dict, said: dict) -> str:
    """Why this pull request is not the change they said yes to, or ''. Read from its head, one file with exactly that text."""
    org, control = cfg.org, cfg.control_repo
    if not opened_here(cfg, pull) or (pull.get("head") or {}).get("ref") != said["branch"]:
        return "it is not the pull request the engine opened for it"
    files = [f.get("filename") for f in gh.pull_files(org, control, number)]
    if files != [said["path"]]:
        return "it changes more than that file"
    text, _blob = gh.file_text(org, control, said["path"], (pull.get("head") or {}).get("sha") or "")
    if (GONE if text is None else scheduledraft.sha256(text)) != said["sha256"]:
        return "its file is not the one that was said yes to"
    return ""


def changes_asked(p, number: int, sha: str) -> str:
    """The reviewer's no to exactly this head, in their words, or ''."""
    name = p.cfg.control_repo
    entries = builderprs.builder_verdicts(p.review_lines, name, sha, lambda e: p.run_ok(
        e.run, ("review.yml",), lambda r: r["kind"] == "review" and r["repo"] == name and r["sha"] == e.sha, at=e.at))
    real = [e for e in entries if e.verdict != "unavailable" and not e.error]
    if not real or real[-1].mergeable:
        return ""
    return "; ".join(prompts.one_line(reason, 160) for reason in real[-1].reasons[:2]) or f"{real[-1].verdict}, risk {real[-1].risk}"


def carry_on(p, said: dict) -> str:
    """One step of review and landing for the change's open pull request, when there is one (`p`: the planner). Called only
    while the owner's choice or yes waits, so without one nothing is reviewed or landed. The reviewer's no, or ''."""
    name = p.cfg.control_repo
    repo = next((r for r in p.included if r["name"].lower() == name.lower()), None)
    if not homes.on_forge(p.gh, name):
        return ""
    if repo is None:
        p.warnings.append(f"{name}, {said['path']}: a change an owner said yes to can't be reviewed or landed while `{name}` is out of scope "
                          "(business.yml `scope.control_repo: gated`)")
        return ""
    try:
        for pull in p.gh.pulls_for_branch(p.org, name, said["branch"], state="open"):
            if opened_here(p.cfg, pull):
                builderprs.plan_pull(p, repo, pull, said)
                return changes_asked(p, int(pull["number"]), str((pull.get("head") or {}).get("sha") or ""))
    except GitHubError as error:
        p.warnings.append(f"{name}, {said['path']}: {error.status} {error.message}; its pull request is looked at by the next tick")
    return ""
