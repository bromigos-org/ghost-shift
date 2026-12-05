#!/usr/bin/env python3
"""What the agents are doing right now, in a terminal.

    python3 scripts/status.py            # the picture, 80 columns
    python3 scripts/status.py --json     # the feed document, nothing else

It reads the `Status` issue of the control repository (business.yml says
which; `--repo owner/name` names another) and prints the feed the tick wrote
there: docs/status-feed.md. The picture leads with the feed's headline and
shows the work in the feed's lanes (Needs you, Proposed, Working, Waiting,
Done), each item with the phrase the feed gives it: the same words as the
Status issue and every other screen. It needs read access to that
repository's issues and nothing more: through `gh` if that is installed and
signed in, else with the token in GH_TOKEN. It changes nothing.

    CONTROL_TOKEN=... python3 scripts/status.py --update plan.json --feed-out feed.json   # tick.yml only

writes the issue: a late step of the tick, with the workflow's own token.
`--feed-out` also leaves the feed it built in a file, for the tick's next
step (scripts/feed_mirror.py), which posts that file and reads no issue.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, feed, feedtext, ledgerread, prompts, runtime, schedules  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError  # noqa: E402

_REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")


class ReadError(Exception):
    pass


def state_issues(repo: str, label: str) -> list[dict]:
    """The issues of `repo` that carry the state label, open or closed:
    through `gh` when it is there, else with GH_TOKEN."""
    path = f"repos/{repo}/issues?labels={label}&state=all&per_page=100"
    if shutil.which("gh"):
        done = subprocess.run(["gh", "api", "--paginate", path], capture_output=True, text=True, timeout=120, check=False)
        if done.returncode != 0:
            raise ReadError(f"`gh api` could not read {repo}: {prompts.one_line(done.stderr or 'no message', 200)}")
        # With --paginate, gh prints one JSON list per page, one after another.
        out, at, text, decoder = [], 0, done.stdout, json.JSONDecoder()
        try:
            while at < len(text):
                if text[at].isspace():
                    at += 1
                    continue
                page, at = decoder.raw_decode(text, at)
                out += page if isinstance(page, list) else []
        except ValueError:
            raise ReadError("`gh api` did not answer with JSON") from None
        return out
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        raise ReadError("`gh` is not installed and GH_TOKEN is not set: one of the two is needed to read the Status issue")
    owner, name = repo.split("/", 1)
    try:
        return GitHub(token, api=runtime.env("GITHUB_API_URL", "https://api.github.com")).issues(owner, name, labels=label, state="all")
    except GitHubError as error:
        raise ReadError(f"could not read {repo}: {error.status} {error.message}") from None


def read_feed(repo: str, label: str) -> dict:
    """The feed in the Status issue: the one a workflow opened, as the tick
    finds it."""
    for issue in state_issues(repo, label):
        if issue.get("title") == feed.STATUS_TITLE and (issue.get("user") or {}).get("login") == ACTIONS_BOT:
            try:
                return feedtext.parse_body(issue.get("body") or "")
            except feedtext.FeedError as error:
                raise ReadError(f"the Status issue (#{issue.get('number')}) holds no feed: {error}") from None
    raise ReadError(f"{repo} has no Status issue yet: the tick writes it on its first run after this was merged")


def keep(path: str, document: dict) -> None:
    """The feed, as a file only this user can read: what the tick's mirror
    step posts and the session step reads. It is the document the Status
    issue gets, from this process: nothing is read back from the issue,
    which anyone who can edit issues here can change. Whole, not cut to an
    issue's length: cut only to what the broker's mirror takes
    (feed.fit_file), so the session step sees every entry (2026-12-01)."""
    document = feed.fit_file(document)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump(document, out, ensure_ascii=True, separators=(",", ":"))


def update(plan_path: str, feed_path: str = "", ledgers_path: str = "") -> int:
    """A late step of tick.yml. Whatever goes wrong here is a warning on
    the run, never a failed tick: the status is a display."""
    if feed_path:
        # Whatever happens below, no file from an earlier time is left for
        # the mirror step to post.
        with contextlib.suppress(OSError):
            os.remove(feed_path)
    if not os.path.exists(plan_path):
        # The Plan made none this tick (GitHub's allowance ran out: scripts/plan.py
        # `no_allowance`): the Status issue stays as the last tick left it.
        print("No plan this tick (the Plan step says why): the Status issue is left as it was.")
        return 0
    # What this tick's acts made, on the digests that asked (whatever becomes
    # of the Status issue below).
    acts_on_digests(plan_path)
    try:
        cfg = config.load()
        runtime.require_control_repo(cfg)
        with open(plan_path, encoding="utf-8") as handle:
            plan = json.load(handle)
        control = runtime.github_from_env("CONTROL_TOKEN")
        schedule_list = schedules.load_all(os.path.join(config.repo_root(), "schedules"))
        now = runtime.now()
        driver = feed.driver_of(runtime.env("GITHUB_EVENT_NAME"), runtime.env("TICK_BY"), runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR"))
        document = feed.build(cfg, control, plan, schedule_list, now, enabled=runtime.env("AGENTS_ENABLED") == "true", run_id=runtime.run_id(), driver=driver,
                              ledgers=ledgerread.load_file(ledgers_path))
        if feed_path:
            # Before the issue is written: the mirror has this tick's feed
            # even if GitHub does not take the issue this time.
            try:
                keep(feed_path, document)
            except Exception as error:  # noqa: BLE001
                print(f"::warning::the status feed was not kept for the mirror: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")
        what, number = feed.publish(cfg, control, document, now)
    except runtime.Stop:
        return 0
    except Exception as error:  # noqa: BLE001
        print(f"::warning::the Status issue was not updated: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")
        runtime.summary("### Status\n\nThe Status issue was not updated this tick; see the step's log.\n")
        return 0
    runtime.summary(f"### Status\n\nStatus issue #{number}: {what}.\n")
    print(f"Status issue #{number}: {what}.")
    return 0


def acts_on_digests(plan_path: str) -> None:
    """What this tick's acts made and what they cost (docs/tools.md), said
    on the digest that asked for them: one comment per digest, from the
    results the tracker step left beside the plan (`tracker-results.json`,
    kind `act`, shaped by the broker). A warning, never a failed tick."""
    from agentlib import actrequests

    try:
        with open(os.path.join(os.path.dirname(plan_path), "tracker-results.json"), encoding="ascii") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    by_digest: dict = {}
    for result in (data.get("results") if isinstance(data, dict) else None) or []:
        if isinstance(result, dict) and result.get("kind") == actrequests.RESULT_KIND and isinstance(result.get("number"), int) and not isinstance(result.get("number"), bool):
            by_digest.setdefault(result["number"], []).append(result)
    if not by_digest:
        return
    try:
        cfg = config.load()
        control = runtime.github_from_env("CONTROL_TOKEN")
        for number, results in sorted(by_digest.items())[:10]:
            note = actrequests.digest_note(results)
            if note:
                control.comment(cfg.org, cfg.control_repo, number, note)
    except Exception as error:  # noqa: BLE001
        print(f"::warning::what the acts made was not said on their digests: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the feed document only")
    parser.add_argument("--repo", help="the control repository, as owner/name (default: business.yml)")
    parser.add_argument("--width", type=int, default=80, help="columns of the plain-text picture (default 80)")
    parser.add_argument("--update", metavar="PLAN", help="tick.yml: build the feed from this plan and write the Status issue")
    parser.add_argument("--feed-out", metavar="FILE", default="", help="tick.yml, with --update: also leave the feed in this file, for the mirror step")
    parser.add_argument("--ledgers", metavar="FILE", default="", help="tick.yml, with --update: the ledgers' lines in the session store (scripts/ledgers_fetch.py)")
    args = parser.parse_args(argv)
    if args.update:
        return update(args.update, args.feed_out, args.ledgers)

    label = "agent-state"
    repo = args.repo
    try:
        # The time zone is not needed to find the issue; the feed names its own.
        cfg = config.load(need_timezone=False)
        label = cfg.label("state")
        repo = repo or f"{cfg.org}/{cfg.control_repo}"
    except (config.ConfigError, OSError) as error:
        if not repo:
            print(f"error: business.yml could not be read ({error}); name the repository with --repo owner/name", file=sys.stderr)
            return 1
    if not _REPO.match(repo):
        print("error: --repo must look like owner/name", file=sys.stderr)
        return 1
    try:
        document = read_feed(repo, label)
    except (ReadError, OSError, subprocess.SubprocessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(document, indent=2, ensure_ascii=True))
        return 0
    if document.get("schema") != feed.SCHEMA:
        print(f"note: this feed is schema {document.get('schema')}; this script was written for schema {feed.SCHEMA} (docs/status-feed.md)", file=sys.stderr)
    try:
        sys.stdout.write(feedtext.render_text(document, runtime.now(), args.width))
    except (TypeError, ValueError, KeyError, AttributeError):
        print("error: the feed is not in the shape this script knows; `--json` prints it as it is", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
