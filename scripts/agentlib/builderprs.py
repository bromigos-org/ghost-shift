"""Builders' pull requests: reviewed by another model family and merged on
green, like a ghost's (docs/how-it-works.md, "Builders' pull requests";
orchestrator plan P2-1, coordinator-jobs #1).

A builder is a person-run Claude Code session that the company starts for
work no ghost can do yet (engine work, lab work). It pushes as its own
GitHub account (business.yml `builders.logins`), never the agents' bot, so
the planner's ghost rules never touch its pull requests. Until now each one
waited for the coordinator to read it, gate it and merge it by hand.

With `builders` in business.yml, a builder's pull request that carries the
review label (`builders.label`, `builder-review`) goes the ghost's way from
review on:

  * green, with no verdict that counts for its head: the tick starts
    review.yml for it, as for a ghost's pull request a person pushed to.
    The writer's family is `builders.family` (Claude), so the gate and any
    second reviewer are of another family (review.py `gate_models`,
    `gateway_second`). The verdict is written to the Reviews ledger with
    issue 0: a builder's pull request has no ticket of the agents';
  * approved with low risk, for exactly its head, green (every check, status
    and workflow run of the head finished, none red), mergeable, not a draft:
    Act merges it pinned to that head, or queues it at that head where the
    merge queue serves the repository (always in the control repository).
    Act reads the pull request and its checks again first, so a head that
    moved, or a check that turned, refuses the merge;
  * in the control repository, one that touches a closed or gated path merges
    on two approvals of its exact head, exactly as a ghost's would (agentlib/
    approvals.py); one that touches a file a person merges (who may approve,
    what instructs agents; on GitHub a workflow too), or whose files cannot be
    read whole, waits for a person (controlpaths.merge_refused);
  * in the lab repository, a config change that needs engine code waits until
    the lab pins an engine image that contains that code (`engine_wait`):
    Argo CD applies the lab's default branch at once, and the image arrives
    only with the pin bot's roll (2026-12-12: lab-infra#932 set a broker limit
    the running broker refused, and the broker crash-looped for an hour);
  * in the control repository, one that says "Needs <lab>#N" waits until the
    lab runs that change (`waits_for_lab`), a ghost's as well.

A builder's pull request on the lab's forge goes the same way, with two
differences the forge makes (measured on Forgejo 15.0.13): the builders'
account can open one there and can't label it, so one that is no draft is
sent (`sent`); and the runs of a pull request from the working copy wait for
someone's approval, so its checks are the runs of its own push in that copy
(forgechecks.py `branch_checks`). Those say it is worth a review. What lands
is decided by the forge lane's own run of the candidate.

VECTOR may name the head it read when it sends a builder's pull request in
(`queue_pr` with `sha`; control#6475). The builder host, which works as the
builders' account, then writes one comment that says so (`pin_record`), and
the pull request merges only at that head (`vector_pin`, `pin_waits`). A pin
adds this one condition and takes none away: the review of the exact head, its
checks and every rule above hold as they do without one.

Red, conflicting, changes asked: it waits, with the reason in the tick's
waits; the builder fixes and pushes, and the new head is reviewed again.

Pure helpers here, and `plan_pull`, which the planner calls for each one (its
reads are the planner's, counted against the tick's budget).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import approvals, controlpaths, github, markers, mergequeue, prompts, pullkeys, shipping, spentplans, starts

__all__ = ["Builders", "parse", "on_forge", "own_branch", "looked_at", "sent", "builder_verdicts", "unavailable_since", "dead_starts", "engine_needs", "touched_charts", "pins_in",
           "engine_wait", "lab_engine_hold", "lab_needs", "lab_live", "waits_for_lab", "plan_pull", "merge_message", "NEED_WORDS", "PIN_BY",
           "pin_record", "vector_pin", "pin_waits"]

_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._ -]{0,49}$")
FAMILIES = ("claude", "gpt", "lab")

# The words that make a reference to an engine change a dependency, at the
# start of a line of the pull request's body ("Needs control#2811 pinned").
# Any other mention of an engine pull request is context and holds nothing.
NEED_WORDS = ("needs engine", "needs", "depends on", "requires", "after", "pairs with", "paired with")
_NEED_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]*)?(?:\*\*)?(" + "|".join(re.escape(w) for w in sorted(NEED_WORDS, key=len, reverse=True)) + r")\b", re.I | re.M)
_SHA_PIN = re.compile(r"\bsha-([0-9a-f]{7,40})\b")

# Who may name a head: whoever asks through VECTOR's own tools (the store's `builder_ask.by`). The lead and the doctor
# queue without one, so a comment that names them is no record and an earlier pin stands.
PIN_BY = ("vector", "owner", "ghost-owner")
# The first line of the comment. The builder host writes it (docs/sessions.md, "VECTOR's builders"): a change here is one there too.
_PIN = re.compile(r"\A<!-- builder-queue by=(" + "|".join(PIN_BY) + r") sha=([0-9a-f]{40}) -->(?:\r?\n|\Z)")


@dataclass(frozen=True)
class Builders:
    """business.yml `builders`."""
    logins: tuple[str, ...]
    label: str = "builder-review"
    family: str = "claude"


def parse(data) -> Builders | None:
    """`builders` from business.yml's data, or None when it is not there.
    Raises ValueError on a value out of shape (config.py turns it into the
    file's error)."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("`builders` must be a mapping")
    unknown = set(data) - {"logins", "label", "family"}
    if unknown:
        raise ValueError(f"`builders` has unknown keys: {', '.join(sorted(unknown))}")
    logins = data.get("logins")
    if not isinstance(logins, list) or not logins:
        raise ValueError("`builders.logins` must list at least one GitHub account")
    for login in logins:
        if not isinstance(login, str) or not _LOGIN.match(login) or login.endswith("[bot]"):
            raise ValueError(f"`builders.logins` entry out of shape: {login!r}")
    label = data.get("label", "builder-review")
    if not isinstance(label, str) or not _LABEL.match(label):
        raise ValueError("`builders.label` must be a label name")
    family = data.get("family", "claude")
    if family not in FAMILIES:
        raise ValueError(f"`builders.family` must be one of {', '.join(FAMILIES)}")
    return Builders(tuple(logins), label, family)


def on_forge(pull: dict) -> bool:
    """Is this a pull request, or its line in a list, that the forge's client gave?"""
    return pull.get("place") == pullkeys.FORGE


def counted(control: str, pull: dict, entries: list) -> list:
    """The verdicts of one head that count for this pull request, a ghost's or a builder's. On our own forge an approval
    counts only from a review run there (`review-report.yml`), as the store says of the line it took from that run: the
    store's own answer and the merge lane count no other, so with none the head gets a review of its own. A
    refusal from before the repository moved still counts. On GitHub: all of them."""
    if not on_forge(pull):
        return list(entries)
    runs = getattr(github, "FORGE_RUNS", {})
    path = lambda entry: (runs.get((str(control).lower(), entry.run)) or {}).get("path")
    return [entry for entry in entries if not entry.mergeable or path(entry) == ".github/workflows/review-report.yml"]


def own_branch(pull: dict) -> str | None:
    """The branch whose own push made the checks of a pull request on the forge, for `commit_state`; None for one on GitHub."""
    return str((pull.get("head") or {}).get("ref") or "") if on_forge(pull) else None


def looked_at(settings: Builders | None, pull: dict) -> bool:
    """Does the planner say something of this one? One with the label, whoever
    opened it, and a builder's on the forge, also a draft."""
    if settings is None:
        return False
    return (settings.label in {label.get("name") for label in pull.get("labels") or [] if isinstance(label, dict)}
            or on_forge(pull) and (pull.get("user") or {}).get("login") in settings.logins)


def sent(settings: Builders | None, bot_login: str, pull: dict) -> bool:
    """Is this pull request, or its line in a list of open ones, a builder's
    that is sent to the review? Never the bot's own. On GitHub the builder says
    so with the label. On the forge its account can set none: there each of its
    pull requests is, once it is no draft (`WIP:` in front of the title)."""
    if settings is None:
        return False
    login = (pull.get("user") or {}).get("login") or ""
    if login not in settings.logins or login == bot_login:
        return False
    if on_forge(pull):
        return pull.get("draft") is False
    return settings.label in {label.get("name") for label in pull.get("labels") or [] if isinstance(label, dict)}


# ------------------------------------------------------------------ VECTOR's pin

def pin_record(by: str, sha: str) -> str:
    """The first line of the comment that says who sent a pull request in and which head they read (control#6475)."""
    if by not in PIN_BY or not re.fullmatch(r"[0-9a-f]{40}", str(sha or "")):
        raise ValueError("a pin names who asked (PIN_BY) and a full commit")
    return f"<!-- builder-queue by={by} sha={sha} -->"


def vector_pin(settings: Builders | None, comments: list) -> dict | None:
    """{by, sha, at} of the newest pin on a pull request, or None. Anyone may write the words, so only a comment by a
    builders' account counts, and only one nobody edited: GitHub moves `updated_at` past `created_at` with every edit,
    also one by somebody else."""
    found = None
    for comment in comments if settings is not None else ():
        made = str(comment.get("created_at") or "")
        if (comment.get("user") or {}).get("login") not in settings.logins or not made or comment.get("updated_at") != made:
            continue
        match = _PIN.match(str(comment.get("body") or ""))
        if match and (found is None or (made, comment.get("id") or 0) >= (found["at"], found["id"])):
            found = {"by": match[1], "sha": match[2], "at": made, "id": comment.get("id") or 0}
    return found


def pin_waits(p, name: str, number: int, pull: dict, sha: str) -> tuple[bool, str]:
    """(pinned at this head, why it waits). No pin: (False, ""), and it goes on as it always did. A pin of another head,
    or comments that can't be read: it waits, since nothing merges on a guess. None is read on the lab's forge: the
    builders' tool can't comment there, so the host refuses to send one in with a head named."""
    if on_forge(pull):
        return False, ""
    try:
        found = vector_pin(p.cfg.builders, p.gh.comments(p.org, name, number))
    except github.GitHubError as error:
        return False, f"whether VECTOR pinned it to one commit could not be read (GitHub answered {error.status}): the next tick reads it again"
    if found is None:
        return False, ""
    if found["sha"] != sha:
        return False, f"VECTOR pinned it at {found['sha'][:12]}, and its head is {sha[:12]} now: it merges once VECTOR has read that head and pins it (`queue_pr` with `sha`)"
    return True, ""


# ------------------------------------------------------------------ verdicts

def builder_verdicts(review_lines, repo: str, sha: str, run_ok) -> list:
    """The Reviews ledger's verdicts for a builder's pull request at `sha`
    (issue 0), oldest first, from lines a review run of exactly that commit
    wrote (`run_ok(run, at)`, the planner's check of the writing run)."""
    return [e for e in review_lines if e.repo == repo and e.issue == 0 and not getattr(e, "subject", "") and e.sha == sha and not getattr(e, "posted", 0) and run_ok(e)]


def verdicts_of(p, name: str, sha: str) -> list:
    """`builder_verdicts` of the planner's lines, each by a review run of that commit that was started for no ticket."""
    def ok(entry) -> bool:
        return p.run_ok(entry.run, ("review.yml",), lambda r: r["kind"] == "review" and r["repo"] == name and r["sha"] == sha and starts.ticket_is(r, 0), at=entry.at)
    return builder_verdicts(p.review_lines, name, sha, ok)


def unavailable_since(verdicts) -> list:
    """The verdicts since the last real one that are "unavailable": the tries
    the reviewer could not answer."""
    out = []
    for entry in verdicts:
        if entry.verdict == "unavailable" or entry.error:
            out.append(entry)
        else:
            out = []
    return out


def dead_starts(start_lines, repo: str, number: int, sha: str, since, run_ok) -> int:
    """Review starts for this head, written by a tick that checks out, since
    the last verdict of any kind for it (`since`), cancelled starts taken off:
    reviews that died with no verdict."""
    count = 0
    for line in start_lines:
        if line["repo"] != repo or line["pr"] != number or line["sha"] != sha:
            continue
        if since is not None and (line["at"] is None or line["at"] <= since):
            continue
        if run_ok(line):
            count += 1 if line["kind"] == "start" else -1
    return max(0, count)


# ------------------------------------------------- the lab waits for the engine

def engine_needs(body: str, org: str, engine_repo: str) -> tuple[list[int], list[str]]:
    """(engine pull request numbers, engine commits) a lab pull request's body
    says it needs, from its dependency lines only (NEED_WORDS at a line's
    start): `control#2811`, `<org>/control#2811`, a link to that pull request,
    or `agents@<commit>` / a bare commit of 7 to 40 hex digits after
    "needs engine"."""
    numbers, commits = [], []
    repo = re.escape(engine_repo)
    owner = re.escape(org)
    for match in _NEED_LINE.finditer(body or ""):
        line = (body or "")[match.start():].split("\n", 1)[0]
        for found in re.finditer(rf"(?<![\w/-])(?:{owner}/)?{repo}#(\d{{1,7}})\b", line, re.I):
            numbers.append(int(found.group(1)))
        for found in re.finditer(rf"github\.com/{owner}/{repo}/pull/(\d{{1,7}})\b", line, re.I):
            numbers.append(int(found.group(1)))
        for found in re.finditer(rf"(?<![\w/-])(?:{owner}/)?{repo}@([0-9a-f]{{7,40}})\b", line, re.I):
            commits.append(found.group(1).lower())
        if match.group(1).lower() == "needs engine":
            for found in re.finditer(r"(?<![0-9a-f@#/])\b([0-9a-f]{7,40})\b", line[match.end() - match.start():]):
                commits.append(found.group(1).lower())
    return sorted(set(numbers)), sorted(set(commits))


def touched_charts(paths) -> list[str]:
    """The lab charts a pull request's files are in (`helm/<chart>/...`)."""
    return sorted({p.split("/")[1] for p in paths or () if isinstance(p, str) and p.startswith("helm/") and p.count("/") >= 2})


def pins_in(values_text: str | None) -> list[str]:
    """The commits a chart's values pin images at (`sha-<commit>` tags)."""
    return sorted(set(_SHA_PIN.findall(values_text or "")))


def engine_wait(gh, org: str, lab_repo: str, engine_repo: str, engine_charts, pull: dict, files, default_branch: str) -> str:
    """Why a builder's lab pull request must wait for the engine, or ''.

    It needs engine code (`engine_needs`) and touches a chart that runs an
    engine image (`engine_charts`: projects.yml's `lab_charts` of the engine).
    Every such chart's pins on the lab's default branch must contain every
    needed commit (GitHub's compare: `ahead` or `identical`); a needed pull
    request must have merged (its merge commit is the needed commit).
    Anything that cannot be read waits too: never merged on a guess."""
    numbers, commits = engine_needs(pull.get("body") or "", org, engine_repo)
    if not numbers and not commits:
        return ""
    charts = [c for c in touched_charts(files) if c in set(engine_charts)]
    if not charts:
        return ""
    needed = [(c, f"{engine_repo}@{c[:12]}") for c in commits]
    for number in numbers:
        engine_pull = gh.pull(org, engine_repo, number)
        if not engine_pull.get("merged_at") or not engine_pull.get("merge_commit_sha"):
            return f"it needs {engine_repo}#{number}, which has not merged; it merges once the lab runs that engine change"
        needed.append((str(engine_pull["merge_commit_sha"]), f"{engine_repo}#{number}"))
    for chart in charts:
        text, _blob = gh.file_text(org, lab_repo, f"helm/{chart}/values.yaml", default_branch)
        pins = pins_in(text)
        if not pins:
            return f"it needs {needed[0][1]} in helm/{chart}, and the lab's values pin no engine image there that could be read"
        for commit, said in needed:
            if not any(gh.compare_status(org, engine_repo, commit, pin) in ("ahead", "identical") for pin in pins):
                return (f"it needs {said}, and helm/{chart} on {default_branch} pins {', '.join('sha-' + p[:12] for p in pins)}, which does not contain it yet; "
                        "it merges once the pin bot rolls an engine image with that change (Argo CD applies the config at once)")
    return ""


def lab_engine_hold(p, name: str, pull: dict, files, unread: str, default: str) -> str:
    """Why a pull request on the lab's repository waits for the engine, or ''
    (`engine_wait` over the engine's `lab_charts`). Every lab pull request
    the engine merges or queues goes through it, a builder's or a ghost's:
    a config change that needs engine code merges only once the lab's pinned
    image has it (2026-12-12: a broker crash loop from config merged first).
    Files that could not be read wait too."""
    numbers, commits = engine_needs(pull.get("body") or "", p.org, p.cfg.control_repo)
    if not numbers and not commits:
        return ""
    if files is None:
        return f"it says it needs engine code, and its files could not be read ({unread or 'no list'}), so whether it waits for the engine is not known"
    registry = p.project_registry()
    engine = registry.get(p.cfg.control_repo) if registry is not None and hasattr(registry, "get") else None
    charts = [chart for chart, _paths in getattr(engine, "lab_charts", ()) or ()]
    return engine_wait(p.gh, p.org, name, p.cfg.control_repo, charts, pull, files, default)


# ------------------------------------------------- the engine waits for the lab

# Fewer words than NEED_WORDS. An engine pull request that "pairs with" a lab
# change, or says what comes "after" it, is most often the one that goes first
# (of 700 up to 2026-12-26 the only line NEED_WORDS found was control#6086's
# "After it lands: lab-infra#2017 goes live with the first pin": the other way round).
_LAB_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]*)?(?:\*\*)?(?:needs|depends on|requires)\b[^\n]*", re.I | re.M)
# What a page shows as an example, or not at all, asks for nothing. One that is never closed stays read.
_NOT_SAID = re.compile(r"<!--.*?-->|^[ \t]*(```|~~~).*?^[ \t]*\1[^\n]*$", re.S | re.M)


def lab_needs(body: str, org: str, lab_repo: str) -> list[int]:
    """The lab pull requests an engine pull request's body says it needs, each
    on a line that starts with Needs, Depends on or Requires: `lab-infra#2811`,
    `<org>/lab-infra#2811` or a link to it. Not in a quote, a comment or a code block."""
    owner, repo = re.escape(org), re.escape(lab_repo)
    named = re.compile(rf"(?:(?<![\w/-])(?:{owner}/)?{repo}#|github\.com/{owner}/{repo}/pull/)(\d{{1,7}})\b", re.I)
    return sorted({int(found) for line in _LAB_LINE.findall(_NOT_SAID.sub("\n", body or "")) for found in named.findall(line)})


def lab_live(gh, org: str, lab_repo: str, number: int, engine_repo: str, pull: int, now) -> tuple[str, str]:
    """(where, why) of a lab pull request that engine pull request `pull`
    needs: `live`, `waits`, or `never` when waiting longer won't do it.

    Live by the lab's own word (`lab/verify`, agentlib/shipping.py: Argo CD
    applied the merge and its checks passed), which also says when it isn't.
    A merge with no such word VERIFY_GRACE_MINUTES later is from before that
    check, or its run never came: the lab applies its default branch by itself."""
    said = f"{lab_repo}#{number}"
    try:
        lab_pull = gh.pull(org, lab_repo, number)
    except github.GitHubError as error:
        if error.status == 404:
            return "never", f"there is no pull request {said}"
        return "waits", f"it needs {said}, which could not be read this time"
    if not lab_pull.get("merged_at"):
        if lab_pull.get("state") == "closed":
            return "never", f"{said} was closed without being merged"
        if pull in engine_needs(lab_pull.get("body") or "", org, engine_repo)[0]:
            return "never", f"{said} says that it needs {engine_repo}#{pull} itself, so each waits for the other"
        return "waits", f"it needs {said}, which has not merged; it merges once the lab runs that change"
    sha = str(lab_pull.get("merge_commit_sha") or "")
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("no merge commit")
        state, words = shipping.lab_verified(gh.commit_statuses(org, lab_repo, sha), org, lab_repo)
        minutes = (now - markers.parse_time(str(lab_pull["merged_at"]))).total_seconds() / 60
    except (github.GitHubError, ValueError):
        return "waits", f"it needs {said}, and whether the lab runs it could not be read this time"
    if state == "success" or (not state and minutes >= shipping.VERIFY_GRACE_MINUTES):
        return "live", ""
    if state == "failure":
        return "never", f"{said} has merged, and the lab's check of it failed ({shipping.VERIFY_CONTEXT}: {words})"
    if state and minutes >= shipping.VERIFY_LOOKBACK_MINUTES:
        return "never", f"{said} has merged, and the lab stopped looking before it ran it ({shipping.VERIFY_CONTEXT} {state}: {words})"
    return "waits", f"it needs {said}, which has merged; it merges once the lab runs that change and has checked it"


def waits_for_lab(p, name: str, number: int, pull: dict) -> bool:
    """Does this engine pull request wait for the lab? The wait is said here
    (`lab-live`). One that would wait for ever is `lab-gone`, with one comment
    on it for each thing it waits for in vain. Every engine pull request the engine queues
    comes through here, a ghost's or a builder's; one with no such line costs no read."""
    lab = p.lab_repo()
    if not lab or name.lower() != p.cfg.control_repo.lower():
        return False
    found = [(n, *lab_live(p.gh, p.org, lab, n, name, number, p.now)) for n in lab_needs(pull.get("body") or "", p.org, lab)]
    gone = [(n, why) for n, where, why in found if where == "never"]
    if gone:
        why = "; ".join(why for _n, why in gone)
        p.wait(name, number, "lab-gone", f"{why}. Its line \"Needs {lab}#{gone[0][0]}\" has to name the change that brings it, or go")
        mark = f"<!-- agent-note lab-gone {','.join(str(n) for n, _why in gone)} -->"
        if not any((c.get("user") or {}).get("login") == p.cfg.bot_login and mark in (c.get("body") or "") for c in p.gh.comments(p.org, name, number)):
            p.act("note", why, repo=name, number=number, comment=(
                f"{mark}\nThis pull request is reviewed and green, but it says it needs a change that waiting won't bring: {why}.\n\n"
                "Change that line in the description to the pull request that brings it, or take the line out. Then it goes on by itself."))
        return True
    waiting = [why for _n, where, why in found if where == "waits"]
    if waiting:
        p.wait(name, number, "lab-live", "; ".join(waiting))
    return bool(waiting)


# ------------------------------------------------------------------ the plan

def merge_message(login: str, sha: str, queue: bool) -> str:
    how = "by the merge queue when every check on the default branch with it was green" if queue else "by the system when every check was green"
    return (f"Written by a builder ({login}), reviewed at {sha[:12]} by another model family than its writer's, merged {how}.")


WHOSE = ("a builder's change", "a change an owner said yes to")


def plan_pull(p, repo: dict, item: dict, chosen: dict | None = None) -> None:
    """The planner's step for one builder's pull request with the review
    label (`p` is the planner; every read is its own). `chosen`: the engine's
    own, for a change an owner said yes to on the forge (owndrafts.py): the
    same steps, with that change in place of the label."""
    from .planner import _labels, commit_state, only_stopped  # the planner imports this module; read at call time

    settings = p.cfg.builders if chosen is None else Builders(logins=(p.cfg.bot_login,))
    fixes = "the builder fixes it; the new head is reviewed again" if chosen is None else "it is closed, and the owner told, unless that changes"
    name, number = repo["name"], item["number"]
    labels = _labels(item)
    pull = p.gh.pull(p.org, name, number)
    head, base = pull.get("head") or {}, pull.get("base") or {}
    login = (pull.get("user") or {}).get("login") or ""
    if login not in settings.logins:
        p.wait(name, number, "ignored", f"labelled `{settings.label}` but opened by {login or 'someone else'}, not a builder")
        return
    if (head.get("repo") or {}).get("full_name") != (base.get("repo") or {}).get("full_name"):
        p.wait(name, number, "ignored", "a builder's pull request from another repository: a person merges it")
        return
    default = repo.get("default_branch") or ""
    if base.get("ref") != default:
        p.wait(name, number, "builder", f"targets `{base.get('ref')}`, not `{default}`: retarget it (a stacked pull request merges after the one below it)")
        return
    if pull.get("draft"):
        p.wait(name, number, "builder", "a draft: it is reviewed once it is marked ready")
        return
    if p.cfg.label("stuck") in labels:
        p.wait(name, number, "stuck", f"labelled `{p.cfg.label('stuck')}`; the builder takes it off after fixing what it says")
        return
    sha = head.get("sha") or ""
    if mergequeue.LABEL in labels:
        p.wait(name, number, "merge", f"in the merge queue at {sha[:12]}: tested on `{default}` with the entries ahead of it, merged when every check there is green")
        return
    ci: dict = {}
    own = own_branch(pull) if chosen is None else None         # the engine's own change is checked as its pull request
    state, failed, pending = commit_state(p.gh, p.org, name, sha, default, number, seen=ci, own=own)
    stopped = only_stopped(state, pending)
    if stopped and pull.get("mergeable") is False:
        p.wait(name, number, "builder", f"conflicts with `{default}`, so no checks run on it: the builder rebases it; the new head is reviewed again")
        return
    if stopped and own is not None:
        # They ran for the builder's own push: the broker starts no checks again but those of the engine's own pull requests.
        p.wait(name, number, "builder", f"cancelled on {sha[:12]} ({', '.join(stopped[:5])}), so without a result: the builder pushes again to start them")
        return
    if stopped:
        if not p.start_stopped(name, 0, number, sha, stopped, ci):
            p.wait(name, number, "builder", f"cancelled twice on {sha[:12]} ({', '.join(stopped[:5])}), so without a result: the builder looks why (a job out of its time ends so)")
        return
    if state == "pending":
        p.wait(name, number, "checks", f"checks still running on {sha[:12]}: {', '.join(pending[:5])}")
        return
    if state == "failure":
        p.wait(name, number, "builder", f"red on {sha[:12]} ({', '.join(failed[:5])}): {fixes}")
        return
    if state == "none":
        p.wait(name, number, "checks", f"no checks on {sha[:12]} yet: a builder's pull request merges only on its own green checks")
        return
    if pull.get("mergeable") is False:
        p.wait(name, number, "builder", f"conflicts with `{default}`: {fixes}")
        return

    verdicts = counted(p.control, pull, verdicts_of(p, name, sha))
    real = [e for e in verdicts if e.verdict != "unavailable" and not e.error]
    latest = real[-1] if real else None
    if latest is None or latest is not verdicts[-1]:
        review(p, settings, name, number, sha, verdicts)
        return
    if not latest.mergeable:
        reasons = "; ".join(prompts.one_line(r, 160) for r in latest.reasons[:3]) or "no reason given"
        p.wait(name, number, "builder", f"the reviewer asked for changes at {sha[:12]} ({latest.verdict}, risk {latest.risk}): {reasons}. "
                                        f"{fixes[0].upper()}{fixes[1:]}")
        return
    pinned, why = pin_waits(p, name, number, pull, sha) if chosen is None else (False, "")
    if why:
        p.wait(name, number, "vector-pin", why)
        return
    # On the forge every change goes through its lane, which tests it on the newest default branch itself: a queue whose word isn't on GitHub.
    lane = on_forge(pull)
    queue = lane or p.merge_queue(name) or name.lower() == p.cfg.control_repo.lower()
    kind, what = p.queue_says(repo, number, sha) if queue and not lane else ("", "")
    if kind in ("person", "wait"):
        p.wait(name, number, "person-merge" if kind == "person" else "merge", what)
        return
    if kind:
        p.wait(name, number, "builder", f"{what}: {fixes}")
        return
    if not queue and latest.base:
        tip = (p.gh.commit(p.org, name, default) or {}).get("sha", "")
        if tip and tip != latest.base:
            # An approval is for a diff against one base; without the queue to test it on the new tip, it is reviewed again.
            review(p, settings, name, number, sha, verdicts, why=f"approved against {latest.base[:12]}, and `{default}` moved to {tip[:12]}")
            return
    files, unread = None, ""
    persons = p.cfg.person_files(name)
    if name.lower() == p.cfg.control_repo.lower() or name == p.lab_repo() or persons:
        files, unread = p.compare_files(name, default, sha)
    found, two = p.two_approvals(name, files, verdicts, {settings.family}, sha)
    if two and not approvals.asked_twice(verdicts) and not approvals.refused(p.review_lines, sha) and not controlpaths.merge_refused(name, p.cfg.control_repo, labels, set(), files=files, unread=unread, two="", there=lane, persons=persons):
        review(p, settings, name, number, sha, verdicts, why=f"it changes a gated path, and its two approvals are not on record ({two})")
        return
    refused = controlpaths.merge_refused(name, p.cfg.control_repo, labels, set(), files=files, unread=unread, two=two, there=lane, persons=persons) or p.public_wording(name, number, asked=False)
    if refused:
        asked = p.owner_merge(name, 0, pull, sha, files, verdicts, {settings.family}, held=controlpaths.held(labels, set()), there=lane)
        p.wait(name, number, "person-merge", f"approved by another family at {sha[:12]} and green, and a person merges it: {refused}{asked}")
        return
    if name == p.lab_repo():
        why = lab_engine_hold(p, name, pull, files, unread, default)
        if why:
            p.wait(name, number, "engine-pin", why)
            return
    if waits_for_lab(p, name, number, pull):
        return
    p.act("builder_merge", f"{WHOSE[chosen is not None]}{', pinned by VECTOR at that head' if pinned else ''}, approved by another family at {sha[:12]} with low risk, every check green",
          repo=name, pr=number, sha=sha, base=default, queue=queue, method=p.cfg.merge_method, title=pull.get("title") or "", approved_run=latest.run,
          **({"own": chosen} if chosen is not None else {}),
          **({"approvals": list(found.comments), "writers": [settings.family], "approved_by": found.words} if found else {}))


def review(p, settings, name: str, number: int, sha: str, verdicts: list, why: str = "") -> None:
    """Start the review of this head, or wait: as `review_or_wait` does for a
    ghost's pull request, with a builder's caps (no ladder: the builder or a
    person moves one no reviewer could judge)."""
    if p.outage:
        p.wait(name, number, "review", f"no review started while {p.outage}")
        return
    if (name, number, sha) in p.active_review:
        p.wait(name, number, "review", p.going("a review is in progress", name, number, sha))
        return
    elsewhere = p.forge_holds("review", name)
    if elsewhere:
        p.wait(name, number, "review", elsewhere)
        return
    tries = p.cfg.limit("review_tries")
    unavailable = unavailable_since(verdicts)
    held = p.plans_hold(name, number, unavailable)
    if held is not None and held.until is not None:
        p.wait(name, number, "review", spentplans.said(held))
        return
    unavailable = [entry for entry in unavailable if not spentplans.ours(entry) and not markers.lost_review(entry)]
    if len(unavailable) >= tries:
        p.wait(name, number, "builder", f"the reviewer could not give a verdict on {sha[:12]} {len(unavailable)} times; a person reviews it, "
                                        "or the builder pushes again")
        return
    since = max((e.at for e in verdicts if e.at), default=None)
    dead = dead_starts(p.review_start_lines, name, number, sha, since, lambda line: p.run_ok(line["run"], ("tick.yml",), at=line["at"]))
    if dead >= tries:
        p.wait(name, number, "builder", f"{dead} review runs for {sha[:12]} ended without a verdict; a person looks at the review workflow")
        return
    if unavailable and unavailable[-1].at:
        from datetime import timedelta
        if p.now - unavailable[-1].at < timedelta(minutes=p.cfg.limit("review_retry_minutes")):
            p.wait(name, number, "review", f"the reviewer was unavailable; trying again {p.cfg.limit('review_retry_minutes')} min after the last try")
            return
    family = settings.family
    gateway = p.cfg.gateway_second(family)
    account = 0 if gateway else p.pick_account() or 0
    p.act("review", (why or f"a builder's pull request, green, with no verdict for {sha[:12]}") + (f" (try {len(unavailable) + 1} of {tries})" if unavailable else ""),
          repo=name, pr=number, sha=sha, runner=p.lanes.review_runner(name), account=account, task_hash="", epoch="0",
          author_family=family if family in markers.OTHER_WRITERS else "")
