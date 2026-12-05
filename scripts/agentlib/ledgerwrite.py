"""Capacity-aware monthly ledger shards; history stays on its original issue.

Shards keep the exact month title so existing whole and store-tail readers
include them. Closed shards remain readable and writable. No consolidation:
concurrent creators can leave two shards, both of whose lines are authoritative.
"""
from __future__ import annotations

from .config import Config
from .github import ACTIONS_BOT, GitHub, GitHubError

# Leave room for writers already holding an issue and cancellation lines.
# This is headroom, not a distributed reservation against concurrent writers.
WRITE_LIMIT = 2400
CAPACITY_MESSAGE = "Commenting is disabled on issues with more than 2500 comments"


def issue(gh: GitHub, cfg: Config, title: str, body: str, create: bool = True, excluded: frozenset[int] = frozenset()) -> dict | None:
    """Oldest shard with headroom, discovering lagging shards before creating."""
    from . import runtime

    counts = getattr(gh, '_ledger_counts', {})
    same = [i for i in runtime.state_issues(gh, cfg, titles=(title,)) if i.get('title') == title]

    def writable(candidates: list[dict]) -> dict | None:
        for candidate in sorted(candidates, key=lambda i: i['number']):
            number = int(candidate['number'])
            if number in excluded:
                continue
            count = candidate.get('comments')
            if count is None:
                # GraphQL's lag fallback does not include comment counts.
                count = gh.issue(cfg.org, cfg.control_repo, number).get('comments', 0)
            if max(int(count), counts.get(number, 0)) < WRITE_LIMIT:
                return dict(candidate, comments=count)
        return None

    selected = writable(same)
    if selected is not None or not create:
        return selected
    # An old full issue satisfies the title lookup, so state_issues would not
    # otherwise ask GraphQL about a newer shard hidden by REST lag.
    try:
        found = gh.labelled_issues_graphql(cfg.org, cfg.control_repo, cfg.label('state'))
    except AttributeError:  # Older test/in-process adapters have only REST.
        found = []
    lagging = [i for i in found if i.get('title') == title and (i.get('user') or {}).get('login') == ACTIONS_BOT]
    for candidate in lagging:
        runtime._remember(gh, candidate)
    selected = writable(lagging)
    if selected is not None:
        return selected
    made = gh.create_issue(cfg.org, cfg.control_repo, title, body, [cfg.label('state')])
    runtime._remember(gh, dict(made, title=title, state=made.get('state') or 'open',
                               user=made.get('user') or {'login': ACTIONS_BOT}))
    return made


def append(gh: GitHub, cfg: Config, base: str, line: str) -> dict:
    """Append once, retrying only a definite capacity rejection, at most once.

    The unchanged line carries the same event/nonce on retry. Other errors,
    including ambiguous transport failures, propagate without another POST.
    """
    from . import runtime

    counts = getattr(gh, '_ledger_counts', None)
    if counts is None:
        counts = gh._ledger_counts = {}
    title = runtime.ledger_title(base, runtime.now())
    body = 'Append-only ledger. All issues with this month title are read together.'
    selected = issue(gh, cfg, title, body)
    number = int(selected['number'])
    try:
        written = gh.comment(cfg.org, cfg.control_repo, number, line)
    except GitHubError as error:
        if error.status != 403 or error.message.rstrip('.') != CAPACITY_MESSAGE:
            raise
        counts[number] = 2500
        selected = issue(gh, cfg, title, body, excluded=frozenset((number,)))
        number = int(selected['number'])
        written = gh.comment(cfg.org, cfg.control_repo, number, line)
    counts[number] = max(counts.get(number, 0), int(selected.get('comments') or 0)) + 1
    return written
