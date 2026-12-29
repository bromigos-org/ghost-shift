#!/usr/bin/env python3
"""What the agents are doing right now, in a terminal.

    python3 scripts/status.py            # the picture, 80 columns
    python3 scripts/status.py --json     # the feed document, nothing else

It reads the whole feed the newest tick kept, the artifact `sessions-input` of
its run in the control repository (business.yml says which; `--repo
owner/name` names another): docs/status-feed.md. Not the `Status` issue,
which is a short summary of it and holds no data. The picture leads with the feed's headline and
shows the work in the feed's lanes (Needs you, Proposed, Working, Waiting,
Done), each item with the phrase the feed gives it: the same words as the
Status issue and every other screen. It needs read access to that
repository's Actions runs and nothing more: through `gh` if that is installed and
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
import urllib.parse
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, feed, feedtext, forgewrite, grantcheck, homes, kept as kept_mod, ledgerread, ledgerwrite, prompts, runtime, schedules  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, api as github_api  # noqa: E402

_REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")


class ReadError(Exception):
    pass


class GhCli(GitHub):
    """The few reads `session_tick.newest_feed` makes, through `gh`."""

    def __init__(self):
        super().__init__("gh")           # `gh` holds the sign-in; no request of this class carries this word

    def _gh(self, path: str) -> bytes:
        done = subprocess.run(["gh", "api", path], capture_output=True, timeout=120, check=False)
        if done.returncode != 0:
            raise ReadError(f"`gh api` could not read {path.split('?')[0]}: {prompts.one_line(done.stderr.decode('utf-8', 'replace') or 'no message', 200)}")
        return done.stdout

    def get(self, path: str, **params):
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        try:
            return json.loads(self._gh(path + (f"?{query}" if query else "")))
        except ValueError:
            raise ReadError("`gh api` did not answer with JSON") from None

    def artifact_zip(self, owner: str, repo: str, artifact_id: int, max_bytes: int) -> bytes:
        return self._gh(f"repos/{owner}/{repo}/actions/artifacts/{int(artifact_id)}/zip")


def read_feed(repo: str) -> dict:
    """The whole feed the newest tick of `repo` kept."""
    import session_tick

    owner, name = repo.split("/", 1)
    token = os.environ.get("GH_TOKEN", "")
    if shutil.which("gh"):
        client = GhCli()
    elif token:
        client = GitHub(token, api=github_api())
    else:
        raise ReadError("`gh` is not installed and GH_TOKEN is not set: one of the two is needed to read the tick's feed")
    try:
        found, why = session_tick.newest_feed(client, SimpleNamespace(org=owner, control_repo=name))
    except GitHubError as error:
        raise ReadError(f"could not read {repo}: {error.status} {error.message}") from None
    if found is None:
        raise ReadError(why or f"{repo} has no tick yet: the feed is there after its first run")
    return found


def keep(path: str, document: dict) -> None:
    """The feed, as a file only this user can read: what the tick's mirror
    step posts and the session step reads and keeps for a day (the shift
    doctor's and this script's reads). It is the document the Status issue is
    a summary of, from this process: nothing is read back from the issue,
    which anyone who can edit issues here can change. Whole: cut only to what the broker's mirror takes
    (feed.fit_file), so the session step sees every entry (2026-12-01)."""
    document = feed.fit_file(document)
    cut = (document.get("omitted") or {}).get("proposed_more")
    if cut:
        print(f"::warning::{cut} open proposal(s) did not fit the feed's file: their cards in the session store hear nothing this tick")
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        json.dump(document, out, ensure_ascii=True, separators=(",", ":"))


# What this run's Plan kept of what it read (scripts/plan.py KEPT_OUT, beside the plan).
PLAN_KEPT = "plan-kept.json"


def _mint(broker: str) -> str:
    return brokerclient.identity_token(broker)


def _by_home(control, cfg):
    """`control` for this step's own writes, in the control repository wherever it lives (agentlib/homes.py)."""
    return homes.by_home(control, cfg, _mint, writer=lambda broker: forgewrite.ForgeWrite(broker, _mint))


def feed_reader(cfg, control, plan_path: str):
    """The client the feed is built with (2026-12-14: the Status step read
    with the workflow's own token, 24 to 148 calls a tick of the 5,000 an
    hour every job here shares and the tick's dispatches need; at 19:53Z it
    was 0 and no ghost could start). With READ_TOKEN, the tick's read-only
    App token, the one Plan read with: its reads go on the App's allowance,
    and with this run's own Plan's kept answers (PLAN_KEPT) what Plan read
    this tick is asked with the same token's ETag (a `304 Not Modified`
    GitHub does not count) or used without asking, as Plan's own rules say
    (agentlib/kept.py). GitHub's ETags are a token's, so only the same token
    in the same run gets 304s. Without READ_TOKEN: the workflow's own token,
    as before. The Status issue itself is always written with that one."""
    if not runtime.env("READ_TOKEN"):
        return control
    reader = runtime.github_from_env("READ_TOKEN")
    path = os.path.join(os.path.dirname(os.path.abspath(plan_path)), PLAN_KEPT)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(kept_mod.MAX_BYTES + 1)
        document = json.loads(raw.decode("utf-8")) if len(raw) <= kept_mod.MAX_BYTES else None
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return reader
    found, why = kept_mod.Kept.load(document, cfg.org, cfg.control_repo, cfg.label("state"), ACTIONS_BOT, run_id=runtime.run_id())
    if why:
        print(f"The feed is read with the App's token, without this run's Plan's answers ({why}).")
        return reader
    reader.kept = found
    return reader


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
    # The ledger lines written below (Findings, Tracker, Grants) go to the session store by this job's own identity token
    # (until 2026-12-23 to GitHub alone, which a ledger written to the store alone would have refused).
    ledgerwrite.identify(_mint)
    # What this tick's acts made, on the digests that asked (whatever becomes
    # of the Status issue below).
    acts_on_digests(plan_path)
    # Which tracker item each finding became, for the next tick's copy.
    findings_ledger(plan_path)
    capped_items(plan_path)
    try:
        cfg = config.load()
        runtime.require_control_repo(cfg)
        with open(plan_path, encoding="utf-8") as handle:
            plan = json.load(handle)
        control = runtime.github_from_env("CONTROL_TOKEN")
        schedule_list = schedules.load_all(os.path.join(config.repo_root(), "schedules"))
        now = runtime.now()
        driver = feed.driver_of(runtime.env("GITHUB_EVENT_NAME"), runtime.env("TICK_BY"), runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR"))
        ledgers = ledgerread.load_file(ledgers_path)
        # Before `control` follows the repository's home: only GitHub knows whether a comment there was edited.
        old_grants(control, cfg, ledgers, now)
        if plan.get("unshown"):
            # Plan's deadline came after its decisions (scripts/plan.py `stands`): it was acted on, and its details for the screens are missing.
            print("This tick's plan was cut after its decisions, so it has no status feed: the Status issue is left as it was.")
            return 0
        # Each repository read where it lives, and the Status issue written there: those clients themselves while none has moved.
        reader = homes.by_home(feed_reader(cfg, control, plan_path), cfg, _mint)
        control = _by_home(control, cfg)
        document = feed.build(cfg, reader, plan, schedule_list, now, enabled=runtime.env("AGENTS_ENABLED") == "true", run_id=runtime.run_id(), driver=driver,
                              ledgers=ledgers)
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


def old_grants(control, cfg, ledgers: dict | None, now) -> None:
    """The grants from before the ledger moved to the store, each asked of
    GitHub once (agentlib/grantcheck.py). At GitHub only: the forge's tick
    has nobody to ask. A warning, never a failed tick."""
    if brokerclient.on_forge():
        return
    try:
        said = grantcheck.record(control, cfg, ledgers, now, runtime.run_id())
    except Exception as error:  # noqa: BLE001
        print(f"::warning::the grants from before the move were not all checked; the next tick goes on: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")
        return
    if said:
        print(f"Grants from before the move: {said}.")


def findings_ledger(plan_path: str) -> None:
    """Which tracker item each scheduled job's finding became
    (agentlib/schedroute.py, the Findings ledger): one line per finding key
    the tracker step answered with its item and reference
    (`tracker-results.json`) that the plan did not know yet
    (`finding_refs_known`). The next tick files the finding's GitHub copy
    from it. A warning, never a failed tick."""
    from agentlib import schedroute

    try:
        with open(os.path.join(os.path.dirname(plan_path), "tracker-results.json"), encoding="ascii") as handle:
            data = json.load(handle)
        with open(plan_path, encoding="utf-8") as handle:
            known = json.load(handle).get("finding_refs_known") or []
    except (OSError, ValueError):
        return
    lines = schedroute.new_finding_lines((data.get("results") if isinstance(data, dict) else None) or [], known, runtime.run_id())
    if not lines:
        return
    try:
        cfg = config.load()
        control = _by_home(runtime.github_from_env("CONTROL_TOKEN"), cfg)
        for line in lines[:20]:
            ledgerwrite.append(control, cfg, schedroute.FINDINGS_TITLE, line, schedroute.FINDINGS_BODY)
    except Exception as error:  # noqa: BLE001
        print(f"::warning::which tracker item each finding became was not written down: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")


def capped_items(plan_path: str) -> None:
    """The items the tracker's daily cap still refused, written down once
    they are a day old (agentlib/trackeritems.py `waiting_comment`), so the
    tick goes on sending them past RESEND_HOURS: one line at most a tick, an
    item in it at most once a day. A warning, never a failed tick: the next
    tick writes what this one could not."""
    from agentlib import trackeritems

    try:
        with open(os.path.join(os.path.dirname(plan_path), "tracker-results.json"), encoding="ascii") as handle:
            data = json.load(handle)
        with open(plan_path, encoding="utf-8") as handle:
            sent = json.load(handle).get("tracker_resend") or []
    except (OSError, ValueError):
        return
    marks = [e["item"].get("key") for e in sent if isinstance(e, dict) and e.get("mark") is True and isinstance(e.get("item"), dict)]
    keys = trackeritems.capped((data.get("results") if isinstance(data, dict) else None) or [], marks)
    if not keys:
        return
    try:
        cfg = config.load()
        control = _by_home(runtime.github_from_env("CONTROL_TOKEN"), cfg)
        ledgerwrite.append(control, cfg, trackeritems.TITLE, trackeritems.waiting_comment(keys, runtime.run_id()), trackeritems.BODY)
    except Exception as error:  # noqa: BLE001
        print(f"::warning::{len(keys)} item(s) the daily cap holds were not written down; the next tick does: {prompts.one_line(f'{type(error).__name__}: {error}', 300)}")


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
        control = _by_home(runtime.github_from_env("CONTROL_TOKEN"), cfg)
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

    repo = args.repo
    try:
        # The time zone is not needed to find the feed; it names its own.
        cfg = config.load(need_timezone=False)
        repo = repo or f"{cfg.org}/{cfg.control_repo}"
    except (config.ConfigError, OSError) as error:
        if not repo:
            print(f"error: business.yml could not be read ({error}); name the repository with --repo owner/name", file=sys.stderr)
            return 1
    if not _REPO.match(repo):
        print("error: --repo must look like owner/name", file=sys.stderr)
        return 1
    try:
        document = read_feed(repo)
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
    print("\nCall decision status: unavailable")
    return 0


if __name__ == "__main__":
    sys.exit(main())
