"""Which of the company's other repositories a writer's run may read
(docs/security.md, "The company's other repositories").

With `scope.company_reads` in business.yml, and the lab's side on, the run's
git clones and fetches them by their GitHub address, through the lane's egress
proxy (lab-infra docs/egress-proxy.md). The prepare job asks `allowed`, and its
word goes to the broker with the run's ticket (scripts/account_ticket.py).

    company   every repository in the company's own git mirror: a run on a
              private repository whose ticket is the company's own words.
    public    what GitHub shows anyone: a run on a public repository, whose
              work is published, and a run that reads an outsider's words,
              which could ask it to carry private code out.
    ""        its own repository alone, as ever. Always so for a run on the lab's
              forge: the broker's run chain has no such word yet, so its prompt
              promises none.

What can't be read counts as an outsider's. Standard library only.
"""

from __future__ import annotations

import re

from . import forgejobs
from . import policy as policies
from .github import GitHubError

__all__ = ["PROMPTS", "WORDS", "allowed"]

WORDS = ("public", "company")
# A system's ticket made from what others may have written or said: an alert, a call.
_FROM_OUTSIDE = re.compile(r"\bghost/[0-9]{1,15}/(?:event|call)/[1-9]\b")
_FROM = re.compile(r"from:([A-Za-z0-9._-]{1,100})#[0-9]{1,9}")

_HOW = """

## You can read the company's other repositories

`git clone --depth 1 https://github.com/{org}/<name>` works on this machine for {which}. It is read-only: no push, and no `gh` or API there. Clone it outside your checkout, and change only your own repository. If git answers that a repository has moved, it can't be read from here yet: go on without it, don't look for another copy, and say in your handoff what you couldn't read. What another repository needs is a ticket of its own (your brief says how to propose one).
"""
PROMPTS = {
    "company": lambda org: _HOW.format(org=org, which="every repository of the company, private ones too")
    + "Don't copy private code or text into anything the public can read, and never into a web address.\n",
    "public": lambda org: _HOW.format(org=org, which="the company's public repositories; a private one is refused"),
}


def allowed(cfg, gh, repo: dict, issue: dict) -> tuple[str, str]:
    """("company" | "public" | "", why not more)."""
    switch = getattr(cfg, "company_reads", False)
    name = str(repo.get("name") or "")
    if not switch:
        return "", "off"
    if switch is not True and not cfg.is_trial(name):            # "trial": on, for those alone
        return "", "on for trial repositories only"
    if forgejobs.on_forge():
        return "", "a run on the lab's forge has no such reads yet"
    if policies.repo_public(repo):
        return "public", "its repository is public"
    outside = _outside(cfg, gh, name, issue)
    return ("public", outside) if outside else ("company", "")


def _outside(cfg, gh, repo: str, issue: dict) -> str:
    """Why the ticket's words may be an outsider's; "" when they are ours."""
    number = issue.get("number")
    if not isinstance(number, int) or number <= 0:
        return "it has no ticket"
    if _FROM_OUTSIDE.search(str(issue.get("body") or "")):
        return "its ticket comes from an alert or a call"
    bot = cfg.bot_login
    # On a trial repository its own starters too (`scope.trial_starters`): the builders' account, which reads every repository of ours itself.
    starters = cfg.trial_starters if cfg.is_trial(repo) else ()
    ours = {login.lower() for login in (*cfg.allowed_actors, *starters, bot, bot.removesuffix("[bot]")) if login}
    try:
        for label in issue.get("labels") or []:
            found = _FROM.fullmatch(str(label.get("name") if isinstance(label, dict) else label or ""))
            if found and found.group(1).lower() != repo.lower() and policies.repo_public(gh.repo(cfg.org, found.group(1))):
                return "its ticket comes from a public repository"
        trust = gh.issue_trust(cfg.org, repo, number)
        wrote = [trust["author"], *trust["editors"]]
        for comment in trust["comments"]:
            wrote += [comment["author"], *comment["editors"]]
    except (GitHubError, KeyError, TypeError):
        return "who wrote its ticket could not be read"
    return "" if all(isinstance(login, str) and login.lower() in ours for login in wrote) else "someone outside the company, or another app, wrote in its ticket"
