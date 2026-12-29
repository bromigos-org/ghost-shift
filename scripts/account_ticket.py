#!/usr/bin/env python3
"""A trusted job's one step when `accounts.source` is `broker`: get the
one-time ticket that a model's job will exchange for its account's Claude
token.

Why two jobs. Whatever can ask GitHub for an identity token (OIDC) can ask
for one made out to anybody, and a model's job is a machine an agent is root
on. So the job that asks is this one: no model runs here, and nothing of a
target repository is on this machine, only this repository's own scripts.
The model's job gets a ticket instead: a random value that is good for one
exchange, at the broker, from inside the lab, for a few hours.

What this step does:
  * asks GitHub for an identity token made out to the broker (its audience
    is the broker's address) and masks it in the log;
  * shows it to the broker with the purpose this job was written for
    (TICKET_PURPOSE: which model job of this workflow the ticket is for);
    the broker reads the repository, the workflow file, the branch, the
    runner and the `agent-account-<n>` environment from the token, and the
    account's number from that environment and from nowhere else;
  * keeps the ticket in this job's sealed file (agentlib/sealed.py:
    $RUNNER_TEMP/sealed-out/sealed.json, mode 600), under its slot (the
    step's id: `ticket`, or `ticket_local` for a trial's second), announces
    the file's hash as the step output `ticket_sha256` and its slot as the
    step output `ticket`, and prints nothing of it. The job's next step
    uploads the file as an artifact of this run; the model's job fetches it
    by id and checks that hash. The ticket never goes through a job output
    or a step's `env:`, which GitHub prints in the log.

The session anchor. A work run is given its session store anchor as the
input `session_anchor` (the planner computes it from the ledgers). This
step reads it from the run's own dispatch (the event file the runner
writes, $GITHUB_EVENT_PATH) and sends it in the ticket request, so that
the broker binds the run's session grant to that session and to no other
(docs/media.md, "The session grant"). Nothing from the model's job decides
it: the input is covered by the start line's digest, which the first job
of the run checked before this job started. A workflow without the input,
or an empty one, sends none.

The run's repository and issue. When the business's model jobs run on its
shell pool (the repository variable AGENT_SHELL, passed to this step as
EGRESS_TARGET), this step also sends the repository the run works on
(`<organisation>/<name>`: the input `repo`, in this repository's own
organisation) and its issue (the input `issue`), read from the same event
file, so that the broker binds the run's egress grant to them: the lane's
egress proxy then lets the run read that repository, with a token it adds
on the way out, and no other (docs/security.md, "The egress grant"). Only
names and a number, never anything of the repository itself. Without
AGENT_SHELL nothing is sent, as before: a broker image from before the
egress grant refuses a ticket request that names a repository.

The ticket is masked here too, before anything else is printed. It leaves
this job only in the sealed file, never as a job output: a job output is
printed in the `env:` of the step that takes it, for anyone who can read
this repository's runs (a tenant's run, 2026-12-09; docs/
security.md, "Nothing sensitive in a step's env").

On the lab's own forge (AGENT_RUN_PLACE is `forge`; docs/security.md, "A
model's run on the forge") this step registers the run instead, with the
account's number from RUN_ACCOUNT and the name of the job that may claim it
from RUN_JOB, and gets no ticket: nothing is handed on, and that job's pod
claims the run itself (scripts/account_token.py). Which
repository and who started the run, the broker checks there.

Reads: AGENT_BROKER_URL (a repository variable), TICKET_PURPOSE, the
runner's own ACTIONS_ID_TOKEN_REQUEST_URL and ACTIONS_ID_TOKEN_REQUEST_TOKEN
(present only when the job has `permissions: id-token: write`), and the
dispatch's inputs from GITHUB_EVENT_PATH.

Standard library only, and no time zone data: nothing is installed on this
job's machine (scripts/ensure-runner.sh --check-only).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, runtime, sealed  # noqa: E402
from agentlib.brokerclient import NoToken  # noqa: E402

PURPOSE_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
# The slot a ticket is kept under in the sealed file: the asking step's id
# (GITHUB_ACTION), `ticket` or a trial's second, `ticket_local`.
SLOT_RE = re.compile(r"ticket(_local)?")


def ticket_slot(action: str) -> str:
    """The sealed file's slot for this step's ticket: its id, when it is one
    of the two a ticket job has, else `ticket`."""
    return action if SLOT_RE.fullmatch(action or "") else "ticket"


MAX_EVENT_BYTES = 1024 * 1024


_REPO_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_OWNER_RE = re.compile(r"[A-Za-z0-9-]{1,39}")


def _inputs(event_path: str, event_name: str) -> dict:
    if event_name != "workflow_dispatch" or not event_path:
        return {}
    try:
        with open(event_path, "rb") as handle:
            raw = handle.read(MAX_EVENT_BYTES + 1)
        event = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_EVENT_BYTES else {}
    except (OSError, ValueError):
        return {}
    inputs = event.get("inputs") if isinstance(event, dict) else None
    return inputs if isinstance(inputs, dict) else {}


def work_target(event_path: str, event_name: str, owner: str) -> tuple[str, int]:
    """(<owner>/<repo>, issue) of a work run, from its dispatch's inputs;
    ("", 0) when the run has none, or when either is not of its shape (then
    with a warning: the run's egress grant names no repository, and the
    proxy gives it no repository to read)."""
    inputs = _inputs(event_path, event_name)
    repo, issue = inputs.get("repo"), inputs.get("issue")
    if not isinstance(repo, str) or not repo.strip():
        return "", 0
    repo, issue = repo.strip(), str(issue or "").strip()
    # Work with no issue (a Plane item's, P4b 3c-2): issue 0 and its subject; the grant names the repository alone.
    item = issue == "0" and re.fullmatch(r"plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}", str(inputs.get("subject") or "").strip()) is not None
    if not _OWNER_RE.fullmatch(owner or "") or not _REPO_NAME_RE.fullmatch(repo) or repo in (".", "..") or not (item or re.fullmatch(r"[1-9][0-9]{0,8}", issue)):
        print("::warning::the inputs repo and issue are not a repository name and an issue number; this run's egress grant names no repository.")
        return "", 0
    return f"{owner}/{repo}", int(issue)


def session_anchor(event_path: str, event_name: str) -> str:
    """The run's session anchor, from its dispatch's inputs: "" when there
    is none (another workflow, an empty input, no event file). One that is
    not of the shapes the broker takes is left out, with a warning: the run
    then has no session grant, and everything else is the same."""
    if event_name != "workflow_dispatch" or not event_path:
        return ""
    try:
        with open(event_path, "rb") as handle:
            raw = handle.read(MAX_EVENT_BYTES + 1)
        event = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_EVENT_BYTES else {}
    except (OSError, ValueError):
        return ""
    inputs = event.get("inputs") if isinstance(event, dict) else None
    value = inputs.get("session_anchor") if isinstance(inputs, dict) else None
    if not isinstance(value, str) or not value.strip():
        return ""
    value = value.strip()
    if not brokerclient.SESSION_ANCHOR_RE.fullmatch(value):
        print("::warning::the input session_anchor is not a session anchor; this run gets no session grant (docs/media.md).")
        return ""
    return value


# A ghost at work, on Claude (`author`) or on GPT through the gateway
# (`author-gpt`; docs/how-it-works.md, "Which model writes").
AUTHOR_PURPOSES = ("author", "author-gpt")


def create_acts(event_path: str, event_name: str, anchor: str, purpose: str) -> int:
    """How many acts the run's ghost may ask for (docs/tools.md), from its
    dispatch's input `create_acts`, which the planner sets only for a ticket
    a person allowed them on: 1 to 3, only for the author with a session
    anchor; 0 otherwise (with a warning for a value of another shape)."""
    if event_name != "workflow_dispatch" or not event_path or not anchor or purpose not in AUTHOR_PURPOSES:
        return 0
    try:
        with open(event_path, "rb") as handle:
            raw = handle.read(MAX_EVENT_BYTES + 1)
        event = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_EVENT_BYTES else {}
    except (OSError, ValueError):
        return 0
    inputs = event.get("inputs") if isinstance(event, dict) else None
    value = str(inputs.get("create_acts") or "").strip() if isinstance(inputs, dict) else ""
    if not value:
        return 0
    if not re.fullmatch(r"[1-3]", value):
        print("::warning::the input create_acts is not 1 to 3; this run may make nothing (docs/tools.md).")
        return 0
    return int(value)


def google_accounts(event_path: str, event_name: str, purpose: str) -> list:
    """Only these of the business's Google accounts for the run's session
    grant (docs/google.md, "Several accounts"): a schedule's `google:` line
    (the prepare job's output, GOOGLE_ACCOUNTS, JSON), or an author run's
    dispatch input `google_accounts` (comma-separated names). [] for none:
    the broker then grants every account the business connected for its
    agents. A narrowing only, never a way to more."""
    value = os.environ.get("GOOGLE_ACCOUNTS", "").strip()
    names = None
    if value:
        try:
            names = json.loads(value)
        except ValueError:
            names = None
    elif purpose in AUTHOR_PURPOSES and event_name == "workflow_dispatch" and event_path:
        try:
            with open(event_path, "rb") as handle:
                raw = handle.read(MAX_EVENT_BYTES + 1)
            event = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_EVENT_BYTES else {}
        except (OSError, ValueError):
            event = {}
        inputs = event.get("inputs") if isinstance(event, dict) else None
        text = str(inputs.get("google_accounts") or "").strip() if isinstance(inputs, dict) else ""
        if not text:
            return []
        names = [n.strip() for n in text.split(",") if n.strip()]
    else:
        return []
    if (not isinstance(names, list) or not 1 <= len(names) <= 8
            or not all(isinstance(n, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,30}", n) for n in names)):
        # Asking for a narrowing that cannot be read would grant every account: no ticket instead.
        raise NoToken("the run's Google accounts (`google:` or the input google_accounts) are not 1 to 8 account names.")
    return list(dict.fromkeys(names))


def desk_anchor(value: str) -> str:
    """The desk's session anchor (the prepare job's output): a `github:`
    anchor of the store's shape, or "" with a warning (no session grant)."""
    value = (value or "").strip()
    if not value:
        return ""
    if not brokerclient.SESSION_ANCHOR_RE.fullmatch(value) or not value.startswith("github:"):
        print("::warning::the desk's session anchor is not a call page's anchor; this run gets no session grant (docs/desk.md).")
        return ""
    return value


def schedule_anchor(value: str) -> str:
    """A scheduled job's own session anchor, for a run whose dispatch named
    none (a hand dispatch: only the planner knows the anchor): the prepare
    job's output `session_anchor`, its own issue under this repository's
    number (`github:<repo id>#<issue>`, as the planner computes it), or ""
    with a warning (no session grant)."""
    value = (value or "").strip()
    if not value:
        return ""
    if not brokerclient.SESSION_ANCHOR_RE.fullmatch(value) or not value.startswith("github:"):
        print("::warning::the job's own session anchor is not one of its issue; this run gets no session grant (docs/pages.md).")
        return ""
    return value


# The loop guard's bench (docs/bench.md): started by a person, never a
# workflow's own token, who is in allowed_actors or the business's case
# list's `started_by` (data/bench-cases.json, agentlib/benchcases.py).
BENCH_PURPOSE = "bench"


def require_bench_actor(cfg) -> None:
    from agentlib import benchcases
    from agentlib.github import ACTIONS_BOT

    try:
        data = benchcases.load(config.repo_root())
    except benchcases.BenchError as error:
        runtime.fail(f"{benchcases.FILE}: {error}")
    actors = (runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR"))
    if not benchcases.may_start(cfg.allowed_actors, data, actors, ACTIONS_BOT):
        runtime.fail(f"{actors[0] or 'an unknown account'} may not start the bench (allowed_actors in business.yml, `started_by` in {benchcases.FILE}).")


def desk_from_app(cfg) -> bool:
    """VECTOR's desk started by the account broker (docs/desk.md, "Start and
    stop from the app", "Joining by the calendar"): the desk's ticket, asked
    by a run that the business's events App (business.yml `events.app`)
    dispatched, naming the start request or join the run's prepare job
    checked. Such a run has no person in allowed_actors behind it (2026-12-10:
    a sign-in desk's run, 48657064916, passed prepare and was refused
    here), so the ticket's own check is the broker's: it makes the ticket only
    for a request it dispatched itself, once, within its time. Any other
    purpose, an App that is not the events App, or no request: False, and
    the ordinary check of who started the run applies."""
    if runtime.env("TICKET_PURPOSE") != "desk" or not runtime.events_app_dispatch(cfg):
        return False
    if not re.fullmatch(r"ds[rj]_[0-9a-f]{24}", os.environ.get("DESK_REQUEST_ID", "").strip()):
        runtime.fail(f"{runtime.env('GITHUB_ACTOR')} starts VECTOR's desk only for an owner's start request or a join by the calendar, "
                     "and this run's prepare job named neither.")
    return True


def ask_ticket(broker: str, token, purpose: str, sleep=time.sleep, anchor: str = "", repository: str = "",
               issue: int = 0, acts: int = 0, google=(), identity=None, desk_request: str = "", account: int = 0, job: str = "", web: bool | dict = False,
               reads: str = "", words: dict | None = None) -> tuple[str, int]:
    """(the ticket, when it expires) from the broker, or NoToken. With
    `anchor`, the run's session anchor goes with the purpose; with
    `repository` (and `issue`), the run's repository; with `acts`, how many
    acts its session grant may ask for; with `google`, only those of the
    business's Google accounts. A broker from before several accounts
    refuses `google` (403): the request goes once more without it, with a
    fresh identity token (`identity()`), and that broker grants its one
    account: less, never more. `token` is the identity token, or (as the
    job passes it) a callable that mints one for each try: the broker takes
    each once, so a try after its own 503 needs a new one.
    With `web`, the run may read the open web, where the broker has it on:
    True, or the runs it goes on from (agentlib/openweb.py `word`);
    with `reads`, the company's other repositories (agentlib/companyreads.py);
    with `words`, what the store keeps of an author's run (agentlib/readable.py).
    With `account`, a run on the forge: it is registered for its job `job`,
    and there is no ticket ("")."""
    body = {"purpose": purpose, **({"account": account, "job": job} if account else {}), **({"web": web} if web and repository else {}),
            **({"reads": reads} if reads and repository else {}), **({"words": words} if words and repository and issue else {})}
    if anchor:
        body["session_anchor"] = anchor
        if acts:
            body["acts"] = acts
    if repository:
        body["repository"] = repository
        if issue:
            body["issue"] = issue
    if google:
        body["google"] = list(google)
    # A desk started from the app names its start request (docs/desk.md, "Start and stop from the app").
    if desk_request:
        body["desk_request"] = desk_request
    status, data = brokerclient.post(broker, "/v1/ticket", token, body, sleep=sleep, wait_for=brokerclient.patience())
    if status == 403 and google and identity is not None:
        print("::notice::the account broker refused the Google accounts named for this run; asking once more without them "
              "(a broker from before several accounts grants the default account only).")
        body.pop("google")
        status, data = brokerclient.post(broker, "/v1/ticket", identity, body, sleep=sleep, wait_for=brokerclient.patience())
    if status == 403 and account:
        raise NoToken("the account broker did not register this run. It takes the first attempt of a run of the forge's listed workflow files on "
                      "main, started by the engine's own account. The broker's log has the reason.")
    if status == 403:
        raise NoToken("the account broker refused to make a ticket for this job. It makes one only for the ticket jobs of the work, "
                      "review and schedule workflows on the default branch, started by a dispatch, on the lab lane, in an "
                      "`agent-account-<n>` environment, once per run attempt and purpose. The broker's log has the reason.")
    if status == 409 and data.get("error") == "account_held":
        raise NoToken(brokerclient.held_words(data))
    if status == 409 and data.get("error") in ("home_not_known", "home_without_forge"):
        raise NoToken(f"the account broker does not know where {repository} lives, GitHub or our own forge: "
                      + ("the tick has not said it, or projects.yml could not be read or no longer lists it."
                         if data["error"] == "home_not_known" else "projects.yml says the forge, and the broker has no forge for this business.")
                      + " Nothing was started: a run would read neither (docs/security.md, \"A moved repository's runs\").")
    if status == 404 and data.get("error") == "no_review_key":
        raise NoToken("the account broker has no review key for this business: its accounts entry has no `review_key` (the review's "
                      "model-gateway key, which the lab's litellm-keys play writes; docs/security.md, \"The gate's key\").")
    if status == 404 and data.get("error") == "no_scout_key":
        raise NoToken("the account broker has no lab-only key for this business: its accounts entry has no `scout_key` (the key to the lab's "
                      "own models, which the lab's litellm-keys play writes; docs/bench.md).")
    if status == 404:
        raise NoToken("the account broker has no token for this account: the operator has not stored it yet, "
                      "or the account number is higher than the accounts that exist (docs/accounts.md).")
    if account and status == 200 and data.get("registered") is True and "ticket" not in data:
        return "", data["expires_at"] if isinstance(data.get("expires_at"), int) else 0
    if account:
        raise NoToken(f"the account broker answered {status} without saying that this run is registered: nothing could claim it.")
    ticket, expires = data.get("ticket"), data.get("expires_at")
    if status != 200 or not isinstance(ticket, str) or not brokerclient.TICKET_RE.fullmatch(ticket):
        raise NoToken(f"the account broker answered {status} without a usable ticket.")
    return ticket, expires if isinstance(expires, int) and not isinstance(expires, bool) else 0


def main() -> int:
    try:
        # Without the time zone check: it is the one thing here that needs
        # more than Python's standard library, and nothing is installed on a
        # machine that can ask for identity tokens.
        cfg = config.load(need_timezone=False)
    except (config.ConfigError, OSError) as error:
        runtime.fail(f"business.yml: {error}")
    # Like every job here that holds anything: the kill switch, the
    # repository, and who started the run.
    runtime.require_enabled()
    account, forge = 0, brokerclient.on_forge()
    if forge:
        if not re.fullmatch(r"[1-9][0-9]?", runtime.env("RUN_ACCOUNT")):
            runtime.fail("RUN_ACCOUNT is not an account's number: a run on the forge names the account it was started on.")
        account = int(runtime.env("RUN_ACCOUNT"))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}", runtime.env("RUN_JOB")):
            runtime.fail("RUN_JOB is not a job's name: it is the name, as the forge shows it, of the job that claims this run.")
    else:
        runtime.require_control_repo(cfg)
    if forge:
        pass    # the broker takes only what the engine's own account started
    elif runtime.env("TICKET_PURPOSE") == BENCH_PURPOSE:
        require_bench_actor(cfg)
    elif not desk_from_app(cfg):
        runtime.require_actor(cfg)
    if cfg.accounts_source != "broker":
        runtime.fail(f"business.yml says accounts.source is `{cfg.accounts_source}`, but this job asks the broker. "
                     "Run `python3 scripts/account_source.py --write` so that the workflows match business.yml.")
    output = os.environ.get("GITHUB_OUTPUT", "")
    if not output:
        runtime.fail("GITHUB_OUTPUT is not set: this step runs only inside a workflow job.")
    purpose = runtime.env("TICKET_PURPOSE")
    if not PURPOSE_RE.fullmatch(purpose):
        runtime.fail("TICKET_PURPOSE is missing: the workflow says which model job the ticket is for.")
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        runtime.fail("repository variable AGENT_BROKER_URL is missing or is not an address like http://host:port "
                     "(docs/setup.md). No ticket, so no model run.")
    anchor = session_anchor(os.environ.get("GITHUB_EVENT_PATH", ""), os.environ.get("GITHUB_EVENT_NAME", ""))
    # VECTOR's desk (docs/desk.md): its anchor is the call's page, which the
    # same run's prepare job made, so it comes from that trusted job's
    # output rather than from the dispatch. Only for the desk's purpose.
    desk_request = ""
    if purpose == "desk":
        anchor = desk_anchor(os.environ.get("DESK_SESSION_ANCHOR", ""))
        # Started from the app: the start request the prepare job checked, which
        # the broker dispatched and spends here, once.
        desk_request = os.environ.get("DESK_REQUEST_ID", "").strip()
        # Or the broker's own join of a calendar event (dsj_, "Joining by the calendar"), spent the same way.
        if desk_request and not re.fullmatch(r"ds[rj]_[0-9a-f]{24}", desk_request):
            runtime.fail("DESK_REQUEST_ID is not a start request's id.")
    elif not anchor and os.environ.get("SCHEDULE_SESSION_ANCHOR", "").strip():
        # A scheduled job's hand dispatch, which names no anchor (only the
        # planner knows it): a doctor's or a page job's own issue, as the
        # trusted prepare job of the same run found it. Without it the run
        # gets no session grant and writes no page.
        anchor = schedule_anchor(os.environ["SCHEDULE_SESSION_ANCHOR"])
    repository, issue = "", 0
    if os.environ.get("EGRESS_TARGET", "").strip():
        repository, issue = work_target(os.environ.get("GITHUB_EVENT_PATH", ""), os.environ.get("GITHUB_EVENT_NAME", ""),
                                        cfg.org if forge else os.environ.get("GITHUB_REPOSITORY_OWNER", ""))
    try:
        # The audience is the broker's own address: an identity token made
        # out to it is of no use anywhere else, and the broker accepts no
        # other.
        acts = create_acts(os.environ.get("GITHUB_EVENT_PATH", ""), os.environ.get("GITHUB_EVENT_NAME", ""), anchor, purpose)
        google = google_accounts(os.environ.get("GITHUB_EVENT_PATH", ""), os.environ.get("GITHUB_EVENT_NAME", ""), purpose)
        identity = lambda: brokerclient.identity_token(broker)  # noqa: E731  (a fresh one for each try and for a second ask)
        ticket, expires = ask_ticket(broker, identity, purpose, anchor=anchor, repository=repository, issue=issue, acts=acts,
                                     google=google, identity=identity, desk_request=desk_request, account=account, job=runtime.env("RUN_JOB") if forge else "",
                                     web=json.loads(os.environ.get("RUN_OPEN_WEB", "").strip() or "false"),
                                     reads=os.environ.get("RUN_COMPANY_READS", "").strip(),
                                     words=json.loads(os.environ.get("RUN_WORDS", "").strip() or "null"))
    except NoToken as error:
        runtime.fail(str(error))
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(expires)) if expires else "a few hours from now"
    if forge:
        print(f"The account broker registered this run for `{purpose}` on account {account}. Its job `{runtime.env('RUN_JOB')}` can claim it once, until {when}.")
        return 0
    # Masked at once (nothing here prints it), and handed on only in the
    # sealed file: never as a job output, which the taking job's log would
    # print in its step's `env:`.
    brokerclient.mask(ticket)
    slot = ticket_slot(os.environ.get("GITHUB_ACTION", ""))
    try:
        sealed.put(slot, ticket)
    except (sealed.SealError, OSError) as error:
        runtime.fail(f"the ticket could not be sealed for the model's job: {error}")
    digest = sealed.sha256(sealed.out_path())
    with open(output, "a", encoding="utf-8") as handle:
        # And a name part for its artifact, made for this run (the trial's second step's goes unused).
        handle.write(f"ticket={slot}\nticket_sha256={digest}\nsuffix={secrets.token_hex(8)}\n")
    print(f"The account broker made a one-time ticket for `{purpose}`. It is good for one exchange, until {when}.")
    if anchor:
        print(f"It names this run's session ({anchor}): a session grant, if this purpose has one, can write to that session only.")
    if repository:
        print(f"It names this run's repository ({repository}): an egress grant, if this purpose has one, can read that repository only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
