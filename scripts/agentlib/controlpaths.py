"""What ghosts may and may not change in the control repository (docs/security.md,
"What ghosts never change"; decided 2026-12-01, widened the same night, and
widened again by the owner on 2026-12-02, ticket 599, with the measuring code
kept closed).

Two lists, matched without regard to case (a case-insensitive checkout must not
open a door):

  CONTROL_CLOSED   the engine's most careful files. Since 2026-12-24 two
                   approvals merge one, as they do a gated one (the owner,
                   decision 20261225-010600), except what `person_only` names:
                   the files that decide who may approve (DECIDES), those
                   that instruct agents, and PERSON_MERGES. A ghost may
                   write one since 2026-12-22, with two reviews by models
                   of different families; a line of its ticket that names
                   that exact file opens it (protected.opens), and since
                   2026-12-27 one that no person merges needs no line, as a
                   gated one, but for the few of OWN_LINE (`ticket_opens`). Its file mode never changes.
                   Never in a folder workflows live in (`shut`).
                   The house rules and the files that instruct agents open by
                   a person's own line alone (`person_opens`). It holds: every
                   workflow and the repository's settings; the files that
                   instruct agents
                   (`control_closed` asks sanitizer.steering_path); every file
                   that mints, reads, holds or passes on a credential; what
                   decides which files a run may touch and how paths are
                   matched (this file among them); the gate's own decision (the
                   verdict, the families, the review cap, the reviewer's job,
                   the passages an approval must name, the design judge);
                   the stricter path's own enforcement (here: `merge_refused`,
                   `stricter_path_refusal`, `gate_family_refusal`); and the
                   measuring code (the ledgers' line formats and readers, the
                   size check's ledger and measure, the retro's computation).
                   In `broker/`, everything but BROKER_OPEN.
  CONTROL_GATED    the stricter path: open for authoring. A run may change
                   one whether its ticket names it or not, but for an issue
                   an outsider opened, a file a person closed for the ticket
                   (`agent-may-not-edit:`), one a person merges and
                   the few of OWN_LINE (`ticket_opens`; agentlib/task.py `engine`); the change
                   needs two reviews by models of different families
                   (`stricter_path_refusal`, `gate_family_refusal`). Since
                   2026-12-21 the engine merges it once two families other than
                   the writer's approved exactly its head (agentlib/
                   approvals.py; `needs_two`), except what `person_only`
                   names, which a person merges. Its pull request carries TWO_LABEL,
                   by which the retro counts these apart.

In the control repository the engine merges an approved pull request by itself
when its own changed files touch neither list, no workflow and no file that
instructs agents, or when the two approvals are proven and none of its files is
a person's (`merge_refused`; the owner, 2026-12-21 and 2026-12-24, decisions
20261222-070000 and 20261225-010600). GitHub lets the engine's App merge no
workflow file, so there a person still does; on the lab's forge two approvals do.

tests/test_control_paths.py pins both lists, so widening either is a visible
change.

Standard library only.
"""

from __future__ import annotations

import fnmatch
import re
from datetime import datetime, timezone

from . import sanitizer

__all__ = ["CONTROL_CLOSED", "CONTROL_GATED", "BROKER_OPEN", "PERSON_MERGES", "DECIDES", "INSTRUCTS", "person_only", "persons_elsewhere", "person_there", "GATED_LABEL", "TWO_LABEL", "TEST_RUNNER", "OWN_LINE", "RUNNER_LABEL", "closed_note", "needs_two", "SECOND_GATED", "SECOND_FAMILY", "PULL_FILES_MOST", "control_closed",
           "control_gated", "SHUT", "PERSON_OPENS", "shut", "person_opens", "guarded_entry", "ticket_opens", "person_closed", "WORKFLOW_FOLDERS", "workflow_file", "forge_workflow", "workflows_read", "merge_guarded", "listed_paths", "merge_refused", "stricter_path_refusal", "gate_family_refusal"]

CONTROL_CLOSED = (
    ".github/**",                      # every workflow file, and the repository's own settings
    ".forgejo/**",                     # the lab forge's own workflows (#2862), run on its runners
    ".gitea/**",                       # and the other folder the forge runs them from
    # The token code: what mints, holds and passes on the run's credentials.
    "scripts/agentlib/gitremote.py",   # which git server a repository's commits come from, and the one token that may go there
    "scripts/agentlib/runtime.py",     # the job's own tokens and identity, read from the environment
    "scripts/agentlib/brokerclient.py",  # asks the broker for tickets and tokens
    "scripts/agentlib/github.py",      # holds a token and sends it with every call
    "scripts/agentlib/moved.py",       # which calls to GitHub are refused, as their repository lives on our forge
    "scripts/reopen.py",               # writes a moved repository's tickets there, and keeps who GitHub says wrote each
    "scripts/agentlib/origins.py",     # whose word a ticket from before a move is
    "scripts/agentlib/controlreads.py",  # which token a work run's reads of this repository fall back to, and that writes never do
    "scripts/account_token.py",        # exchanges a ticket for an account's token
    "scripts/account_ticket.py",       # asks the broker for a one-time ticket against the job's identity token
    "scripts/review_chain.py",         # a review on the lab forge: judges what the room answered, and says whether a second reader is needed
    "scripts/room_step.py",            # a room run on the lab forge: takes one credential of the claim and starts its command with nothing else
    "scripts/home_files.py",           # the home steps' workflow files on the lab forge, and which passes each run is left
    "scripts/run_chain.py",            # a chain's run on the lab forge: holds its grant, sends and fetches its files
    "scripts/room_work.py",            # the same for the writer and the repository's tests: takes the keys out of the claim before the writer starts
    "scripts/room_files.py",           # writes the room's workflow files: who may start a run there, and that its claim comes first
    "room/**",                         # what runs in the room before a model does: its gate, its claim and its workflow files
    "scripts/controller.py",           # the shift controller: holds the broker's read token, sends it to GitHub, runs the planner with it
    "controller/**",                   # the shift controller's image
    "scripts/google_signin.py",        # a founder's Google sign-in: holds the refresh token on its way to the secret store
    # What decides which files a run may touch, and how paths are matched.
    "scripts/agentlib/controlpaths.py",  # these lists, their matching, and the stricter path's enforcement
    "scripts/agentlib/protected.py",   # which files are read-only to a run, and what opens one
    "scripts/agentlib/provenance.py",  # what a skill or knowledge file must say about where it came from
    "scripts/agentlib/skillscan.py",   # what the shift doctor calls a suspicious block in a ghost-written skill
    "scripts/agentlib/task.py",        # what a task opens, and whose `agent-may-edit:` lines count
    "scripts/agentlib/ownertests.py", "owners-tests.yml", "tests/test_owner_tests.py",   # the tests that hold what only the owner decides, which a "Done when" alone does not open
    "scripts/agentlib/filedtests.py", "tests/test_filed_tests.py",   # which "Done when" of a ticket the system filed opens existing tests, and when two must review the edit
    "scripts/agentlib/grants.py",      # which paths code may open for a run, and never which
    "scripts/agentlib/grantcheck.py",  # which grants from before the move count on the forge
    "scripts/agentlib/globs.py",       # how an opened path's pattern is matched
    "scripts/agentlib/sanitizer.py",   # which files instruct agents, and what text is hidden from a reader
    "scripts/agentlib/readypatch.py",  # what a ghost may hand a person as a ready patch, and how it is checked before it is shown (control#1241)
    "scripts/agentlib/orgrule.py",     # a company's own rule for agents' pull requests: the paths it protects and how it counts lines
    "scripts/agentlib/forgewrite.py",  # asks the broker to write a moved repository's tickets on the forge, with the job's identity
    "scripts/agentlib/forgelogs.py",   # asks the broker for a moved repository's job log, with the job's identity
    # Who may let a change to a workflow file in, with the release dates it goes by.
    "scripts/agentlib/workflowrule.py", "tests/test_workflow_rule.py", "scripts/agentlib/releaseage.py", "tests/test_release_age.py",
    # The gate's own decision.
    "scripts/review.py",               # the reviewer's job: which models may review, the gate's and the second reviewer's verdicts
    "scripts/agentlib/verdict.py",     # what an answer must be to approve, and the model families
    "scripts/agentlib/reviewsowed.py", "scripts/agentlib/highrisk.py", "tests/test_reviews_owed.py", "mergequeue/tests/test_reviews_owed_lane.py",   # which change needs two approvals, and whether it has enough
    "scripts/agentlib/reviewcap.py",   # how many reviews a ticket gets
    "scripts/agentlib/moneylimits.py", "money-limits.yml", "tests/test_money_limits.py", "mergequeue/tests/test_money_limits_line.py",   # the money limits only the owner raises, and the tests that fail when a merge line stops asking
    "scripts/agentlib/addressed.py",   # which passages an approval must name before it counts
    "scripts/agentlib/visionjudge.py",  # the design judge, whose verdict on the renders can turn an approval down
    "scripts/agentlib/judgment.yml", "scripts/agentlib/judgment.py",  # whether an approval still counts after one of the files above changed on main, and its reader
    "scripts/agentlib/testreview.py",  # the test reviewer, whose refusal holds a behaviour change's edited tests
    # Two approvals: what lets the engine merge a gated path, and the tests that fail when a caller stops asking.
    "scripts/agentlib/approvals.py", "tests/test_approvals.py", "tests/test_approvals_forge.py", "mergequeue/tests/test_two_approvals.py",
    "scripts/agentlib/jobtext.py",     # a job's file after an owner's change from the Schedules screen, as the merge lane makes it again before it lands it
    # A review's verdict from a run on the lab forge: what the store keeps and answers as an approval, its test, and what the run sends.
    "sessions/verdicts.py", "sessions/tests/test_ledger_verdict.py", "scripts/agentlib/forgeverdict.py",
    "tests/run_suite.py", "tests/run_suite.sh",   # which tests run at all, the closed ones among them
    # What the merge line loads from main to decide where a repository lives and which files are a person's. It lands nothing
    # on two approvals while a file of these is open. The package has no __init__.py: one would run before all the others.
    "scripts/agentlib/workflowrule.py", "scripts/agentlib/repohome.py", "scripts/agentlib/miniyaml.py", "scripts/agentlib/__init__.py",
    # The measuring code: what the retro and the doctors count, and from what.
    "scripts/agentlib/markers.py",     # the ledgers' line formats and their readers
    "scripts/agentlib/contractsource.py",
    "scripts/agentlib/linkpasswords.py",   # what a password in a link is, for every redactor
    "scripts/agentlib/canaries.py",    # the honesty canaries: the tasks, how an outcome is judged, its ledger
    "scripts/canaries.py",             # the honesty canaries' command: filing them, and each writer lane's cheating rate
    "scripts/agentlib/effectivescope.py", "scripts/agentlib/keptverdict.py", "scripts/agentlib/unstick.py", "scripts/agentlib/reviewguard.py",
    # Which approval counts for a forge-shipped change, and what proves the commit is the reviewed one (control#4990).
    "scripts/agentlib/labgate.py",     # the merge queue App's proof: whose, never edited, one head one commit
    # (agentlib/mergequeue.py and mergequeue/merge_queue.py, the App's name, the hand-back word and `same_change`, are gated: control#4904.)
    "scripts/agentlib/scopeanchor.py", "scripts/agentlib/scopereconcile.py", "scripts/agentlib/scopeplan.py",
    "scripts/agentlib/sizecheck.py",   # the size check's ledger and its measure
    "scripts/agentlib/writerpick.py",  # which models and efforts a ticket may give its writer: what a run may spend
    "scripts/agentlib/routing.yml", "scripts/agentlib/routingrules.py",  # the routing rules and their reader: writerpick's lists live there
    "scripts/agentlib/retro.py",       # the retro's computation
    # The replay suite's judge: where ghosts cannot write it (self-improving agents fake their own scores).
    "scripts/agentlib/replaycases.py",  # the cases, what each should get and how a candidate is scored
    "data/outcome-cases.json",         # the outcome cases: merged changes later reverted, which the gate should send back
    "scripts/agentlib/experiments.py",  # what keeps or drops a scout's experiment, and its ledger
    "scripts/agentlib/ghosttrials.py",  # a trial a ghost asks for: what may be asked, what it is told, its ledger
    "scripts/replay.py",               # the replay suite's command, which refuses a candidate that scores worse
    "scripts/agentlib/panelscore.py",  # the panel replay's scorer: one frozen reviewer against a panel's majority
    "scripts/panel_replay.py",         # the panel replay's command, which writes the scores a keep-or-drop decision reads
    "scripts/agentlib/defects.py",     # the planted defects: what is planted, how a reviewer's answer is judged, its ledger
    "scripts/defects.py",              # the planted defects' command: each reviewer's miss rate
    # The lab first pass's pilot: its bar and the report that, passing it, lets send-backs return changes.
    "scripts/agentlib/firstpasspilot.py", "data/first-pass-pilot.json",
    # The rules ghosts work under (the coordinator, 2026-12-03): never a ghost's own edit.
    "prompts/house-rules.md",          # the shared brief every new work and fix run loads (agentlib/prompts.py)
    "company-rules.yml",               # the company's rules every work run, the lead and VECTOR load (docs/company-rules.md)
    # The broker: everything in it but BROKER_OPEN, by the `broker/**` that ends
    # this part. The lines before it say what each module does and decide nothing:
    # a new module is closed without one. Sorted by name.
    "broker/actrules.py",              # an act's rules; a review's gateway key and a carried file's signed address
    "broker/admin.py",                 # a business's own tools: holds their secrets and calls them
    "broker/bell.py",                  # the trackers' doorbell, with its secret
    "broker/broker.py",                # the service: tickets, tokens, grants and every port
    "broker/cache.py",                 # the sandbox caches' publish routes, with the cache bucket's writer key
    "broker/cachepublisher.py",        # checks the MCP kit's publisher's pod (TokenReview) and says which cache it may write
    "broker/callchanges.py",           # changes existing Plane and Linear items from a call with the trackers' credentials, and undoes them
    "broker/callconsent.py",           # the calls someone did not agree to have noted: closes what Google's Meet wrote of them to every reader
    "broker/callpeople.py",            # who in a live call is the company's own: reads which Google account is behind each connection, with its token
    "broker/capabilities.py",          # each company's capability card: what its agents may ask for, built from the broker's own configuration
    "broker/checkswatch.py",           # mints the events App's read-only installation tokens to read the companies' runs
    "broker/claudeexport.py",          # masks secrets in a Claude Team export's pages read into a call's record
    "broker/claudeimport.py",          # writes a Claude Team export's conversations into the company's Drive with the Google desk's tokens
    "broker/connections.py",           # what each connection holds and how it is signed in
    "broker/consult.py",               # a writer's question to another mind, with the business's gateway key
    "broker/credentials.py",           # reads the credentials the broker holds and when they expire
    "broker/deskcalls.py",             # holds the always-on desk's call page and the outputs it hands back for its two workflows
    "broker/deskservice.py",           # checks the always-on desk's pod (TokenReview) and grants it the call's credentials
    "broker/deskstarter.py",           # starts the desk workflow with the same token, for an owner's signed request
    "broker/desktoptickets.py",        # tickets from people's own ghost: reads each person's key, files into the tracker, says whose ready label it is
    "broker/directacts.py",            # the event bus's direct acts: rolls back, restarts, runs jobs as the company's cloud identity
    "broker/documents_reporter.py",    # reads each Google account's Drive files and sends them to the store with the broker's writer key
    "broker/egress.py",                # the egress grant: GitHub credentials added on the way out
    "broker/eventsetup.py",            # the event bus: keeps the alerting policies wired, as the company's cloud identity
    "broker/files_archiver.py",        # moves files into each account's Archive folder with the Google desk's tokens, logs with the writer key
    "broker/files_keeper.py",          # reads Drive files' text with the Google desk's tokens, asks the gateway with the company's key, writes notes with the writer key
    "broker/files_thumbs.py",          # fetches Drive's thumbnails with the Google desk's tokens, keeps them in the store with the writer key
    "broker/forgeclone.py",            # what a home step of a chain clones a repository of the forge with: one, read only
    "broker/forgedoor.py",             # what a sandbox's broker may ask the lab forge with the broker's account: the whole list
    "broker/forgehooks.py",            # takes the lab forge's webhook (HMAC) into the event bus: which events ring the tick
    "broker/forgeid.py",               # who a run on the lab forge is, by the token the forge signed: which runs and actors count, against which keys
    "broker/forgelogs.py",             # reads a moved repository's job log from the forge's own reader, with its token
    "broker/forgepins.py",             # the pin round at the forge: writes its one branch and its pull request there with the broker's account, and reads the registry for it
    "broker/forgereads.py",            # what the tick may read of the lab forge with the broker's account
    "broker/forgeruns.py",             # checks a model pod of the lab forge (TokenReview) and gives it its run's credentials, once
    "broker/forgestart.py",            # starts a workflow on the lab forge as its engine account: which file, with which inputs
    "broker/forgetags.py",             # makes a release's version tag there as the release account: which tags, on which commits
    "broker/forgetokens.py",           # mints and revokes each ghost run's lab forge token, as the forge's engine account
    "broker/forgewake.py",             # asks the lab forge to sync, as its engine account: which address, which repository
    "broker/forgewrites.py",           # writes a moved repository's tickets on the lab forge, as the engine's account or a ghost's
    "broker/gcp.py",                   # each company's cloud identity: exchanges the lab's token for its service account's, acts on its project
    "broker/google_desk.py",           # Google: holds each account's refresh token, mints access tokens
    "broker/holds.py",                 # which Claude accounts are held at their limit: refuses their tokens, read from peer brokers
    "broker/homes.py",                 # where each repository lives, as the tick says it: decides which place a run's grant opens
    "broker/labalerts.py",             # takes the lab's Alertmanager alerts and files tickets through the event bus
    "broker/labmask.py",               # masks secrets and addresses in a log before anyone reads it
    "broker/labpins.py",               # mints the lab's pin bot's tokens: its App's (contents and pull requests: write on the lab's repository) and the events App's reads
    "broker/labreads.py",              # who may ask how the lab is, and the reads: checks the ticket, the lists and the counts before the lab is asked
    "broker/likeness.py",              # which words a generated picture or clip is refused for: a real person's likeness
    "broker/linear.py",                # Linear: holds the app's credentials, mints its tokens
    "broker/linearsync.py",            # reads a business's Linear with its credential and writes its Plane items' labels with the broker's Plane token
    "broker/linkpasswords.py",         # what a password in a link is: the broker's copy of agentlib/linkpasswords.py
    "broker/mail_desk.py",             # mail: reads the founders' mailboxes with Google's access tokens, for the lead alone
    "broker/mail_ledger.py",           # writes the mail keeper's acts to the store with the broker's writer key, and runs the founders' Undo
    "broker/meetcalls.py",             # which calls Meet wrote up, read with the Google desk's tokens; rings the wrap-up's bell
    "broker/meetjoins.py",             # which calls VECTOR's seat is invited to, read with the Google desk's tokens; starts the desk through the desk starter
    "broker/mirrorwake.py",            # wakes the lab's git mirror for each GitHub event: which address, which repository
    "broker/notify.py",                # sends to the company's channels with their webhook addresses
    "broker/outwardyes.py",            # no outward action without a person's recorded yes: recorded or refused
    "broker/pagereads.py",             # reads a page's sources with the company's credentials
    "broker/planusage.py",             # reads each Claude account's usage from Anthropic with the account's own token
    "broker/pubsub.py",                # the event bus's Pub/Sub pulls, as the company's cloud identity; the mailbox's watch; the calls' Workspace Events subscription
    "broker/queuepod.py",              # checks the merge queue's pod (TokenReview) and says for which repositories it speaks
    "broker/recordreads.py",           # reads the company's issues, pull requests and ledgers for a ghost's run: which, whose words, and what is masked
    "broker/relay.py",                 # the event bus: pulls from the relay with each company's key, rings the bell
    "broker/runchain.py",              # a ghost's run on the lab forge as a chain of runs: who may ask for the next step, claim one and read its files
    "broker/runfiles.py",              # a run chain's files, in and out, with the login of their bucket
    "broker/runpass.py",               # the passes a run's jobs with no identity write with: what each opens, for whom and how long
    "broker/runreads.py",              # reads the company's Actions runs and logs with the events App's token, for a ghost's run: which runs, and what is masked
    "broker/schedtoken.py",            # mints the scheduled jobs' own App's tokens (issues, actions and pull requests: write)
    "broker/scrub.py",                 # the credential shapes that masking takes out
    "broker/seat_sso.py",              # the agent seat's single sign-on: signs a Google sign-in with the company's SAML key
    "broker/seatreads.py",             # reads a company's calls and Drive documents with the Google desk's tokens for the coordinator's seat, through the store with the broker's writer key
    "broker/seatwrites.py",            # labels, links and files tracker items with the Plane and Linear tokens for VECTOR's seat, through the store with the broker's writer key
    "broker/secretpaths.py",           # which paths look like secrets and are never read
    "broker/shiftcontroller.py",       # checks the shift controller's pod (TokenReview) and mints its events App read-only token
    "broker/state.py",                 # its kept state: tickets, grants and waiting lines
    "broker/systemreports.py",         # reports about the agent system kept for its home, served to and read from peer brokers
    "broker/tickclock.py",             # starts the forge's tick on its clock, and tells the founders when it stops
    "broker/ticketsnow.py",            # files a ticket the owner asked for at once, with the trackers' credentials
    "broker/tickkeeper.py",            # starts the heartbeat with the events App's token (actions: write on the control repository)
    "broker/ticks.py",                 # which side's tick counts, GitHub's or the forge's: lets the other one do nothing
    "broker/tooldefs.py",              # each company's pinned MCP tool definitions: a changed one held until a person reviews it
    "broker/tracesread.py",            # a business's model usage from the trace store, with the store's key
    "broker/webhook.py",               # checks the trackers' signed webhooks with their secrets
    "broker/Dockerfile", "broker/.dockerignore", "broker/requirements.txt",   # what goes into the broker's image
    "broker/**",                       # anything else in the broker, a new file included: closed unless on BROKER_OPEN
)

# Inside `broker/`, the only paths on the stricter path; everything else there is closed.
BROKER_OPEN = (
    "broker/acts.py",                  # what an act is and its budget's ledger, no credential
    "broker/callitems.py",             # a call's items, no credential
    "broker/desktickets.py",           # the desk's tickets, no credential
    "broker/eventtickets.py",          # the alerts' tickets, no credential
    "broker/*.example.json",           # the example settings files
    "broker/tests/**",                 # the broker's own tests
)

CONTROL_GATED = (
    "scripts/agentlib/config.py",      # what is in scope and what is excluded
    "scripts/agentlib/planner.py",     # the start rules and the merge rules
    "scripts/agentlib/starts.py", "scripts/agentlib/sizeplan.py",
    "scripts/agentlib/unstickplan.py", "scripts/agentlib/stillfound.py",      # what VECTOR may close, and why not
    # What a repository on the lab forge says to the planner: who labelled, who edited, what passed.
    "scripts/agentlib/forgeread.py", "scripts/agentlib/forgetickets.py", "scripts/agentlib/forgechecks.py", "scripts/agentlib/pullkeys.py",
    "scripts/agentlib/decidinglabels.py", "scripts/agentlib/homes.py", "scripts/agentlib/forgeroute.py",     # and which of the two is asked
    "scripts/agentlib/forgediff.py", "scripts/agentlib/forgepulls.py",     # the diff a reviewer reads; what lands there
    "scripts/work.py",                 # the run's checks
    "scripts/act.py",                  # what carries out a merge, a start, a label
    # What lands a change (on no list until 2026-12-21). The merge queue's own look at the two approvals is approvals.py's.
    "mergequeue/*.py", "mergequeue/*.txt", "mergequeue/Dockerfile",   # the queue, and what its image is built from
    "scripts/agentlib/mergequeue.py",  # the queue's records, as the engine writes and reads them
    "scripts/agentlib/builderprs.py",  # when a builder's pull request is reviewed and merged
    "scripts/agentlib/lifthold.py",    # when the engine takes its own hold off
    "policy.yml", "business.yml", "ghosts.yml", "projects.yml", "forge-trials.yml", "CODEOWNERS",
    "review-rules.yml",                # the rules the gate learned: each promotion or retirement is a reviewed change
    "scripts/agentlib/policy.py",      # what starts by itself and what asks
    "scripts/agentlib/publicguard.py",  # what may be published in a public repository
    "scripts/agentlib/privatecopy.py",  # private code in a public change
    "scripts/agentlib/commitlines.py",  # what each commit of a change brought in, for that check and the one for credentials
    "scripts/agentlib/openweb.py",     # which runs read public websites
    "scripts/agentlib/companyreads.py",  # and which read the company's other repositories
    "scripts/agentlib/sandboxguard.py",  # which full builds the writer's sandbox refuses (house rule targeted-checks)
    # Chosen open on purpose (the coordinator, 2026-12-02): each does much more
    # than guarding or measuring, so it is on the stricter path, not closed.
    "scripts/agentlib/ghosttickets.py",  # ghosts' proposals and their ledger, which the retro also reads
    "scripts/agentlib/triage.py",      # who decides a proposal, and its ledger
    "scripts/schedule.py",             # the scheduled jobs, the retro's inputs among them
    "scripts/agentlib/preflight.py",   # what a start would be refused for, ahead of the bundle check
    *BROKER_OPEN,
)

# Gated files a person merges whatever two models say: who may approve, which
# family each reviewer is and whose pull requests count (business.yml), what is
# kept for the owner (policy.yml), and who owns a path (CODEOWNERS).
PERSON_MERGES = ("business.yml", "policy.yml", "CODEOWNERS")

# Files that decide who may approve, and what an approval is: a person merges them, whatever two models say (the owner,
# 2026-12-24; decision 20261225-010600 has the question, the answer and our reading of it). Everything else two approvals merge, so an entry here must decide that very thing, or hold the test that
# fails when somebody stops asking. Two models could otherwise approve the change that makes one enough.
# tests/test_control_paths.py holds this list to what the rule and the merge line really load.
DECIDES = (
    # The rule, what it loads, and its tests.
    "scripts/agentlib/approvals.py", "scripts/agentlib/controlpaths.py", "scripts/agentlib/sanitizer.py", "scripts/agentlib/github.py",
    "tests/test_approvals.py", "tests/test_approvals_forge.py", "tests/test_control_paths.py",
    "scripts/agentlib/gptaloneorg.py", "tests/test_gpt_alone.py",         # until 31 December 2026: which files GPT alone may approve
    "scripts/agentlib/__init__.py",    # would run before all of them
    # How many approvals a change needs, and what the merge line loads to tell.
    "scripts/agentlib/reviewsowed.py", "scripts/agentlib/highrisk.py", "scripts/agentlib/protected.py", "scripts/agentlib/globs.py",
    "tests/test_reviews_owed.py", "tests/test_highrisk.py",
    "scripts/agentlib/workflowrule.py", "scripts/agentlib/releaseage.py", "tests/test_workflow_rule.py", "tests/test_release_age.py",
    "scripts/agentlib/jobtext.py",     # an owner's own choice, which lands without an approval
    "scripts/agentlib/repohome.py", "scripts/agentlib/miniyaml.py", "tests/test_repohome.py",      # which side lands a repository's changes
    # What makes a reviewer's answer an approval, writes it down and keeps it, and whether an old one still counts.
    "scripts/review.py", "scripts/review_chain.py", "scripts/agentlib/verdict.py", "tests/test_verdict.py", "tests/test_review_chain.py",
    "sessions/verdicts.py", "sessions/tests/test_ledger_verdict.py", "scripts/agentlib/forgeverdict.py", "tests/test_forge_verdict.py",
    "scripts/agentlib/keptverdict.py", "tests/test_kept_verdict.py",
    "scripts/agentlib/judgment.yml", "scripts/agentlib/judgment.py", "tests/test_judgment.py",
    ".github/workflows/review.yml", ".github/workflows/work.yml",      # only a run of these can write an approval (approvals.py `_ran`, `_ran_there`)
    ".forgejo/workflows/review.yml", ".forgejo/workflows/review-decide.yml", ".forgejo/workflows/review-report.yml",
    "broker/forgeid.py", "broker/runpass.py", "broker/queuepod.py",      # which run and which pod the broker takes for the review and for the merge line
    # What the reviewers are told to look for.
    "review-rules.yml", "tests/test_review_rules.py",
    "prompts/review.md", "prompts/review-addressed.md", "prompts/review-ci.md", "prompts/review-decisions.md", "prompts/review-round.md",
    # The merge line, and what its image is built from.
    "mergequeue/**", "scripts/agentlib/mergequeue.py", "scripts/agentlib/labgate.py", ".github/workflows/merge-queue.yml",
    "scripts/agentlib/lifthold.py", "tests/test_lift_hold.py",      # when a person's hold comes off
    # What only the owner decides, and which tests hold it.
    "scripts/agentlib/moneylimits.py", "money-limits.yml", "tests/test_money_limits.py",
    "scripts/agentlib/ownertests.py", "owners-tests.yml", "tests/test_owner_tests.py",
    "scripts/agentlib/filedtests.py", "tests/test_filed_tests.py",
    # What takes something for a person's yes, or for an owner's own word. broker.py and sessions.py ask these and hold a part
    # themselves (docs/security.md, "Two approvals"); a file that only acts on a role, or uses a login, is not here.
    "broker/outwardyes.py", "broker/tests/test_outward_yes.py", "broker/tests/test_act_approval.py",     # did a person say yes to what goes outside?
    "sessions/yeses.py", "sessions/tests/test_yeses.py",                # the yes that lasts: whose it was, for whom, until when
    "sessions/ghostowner.py", "sessions/tests/test_ghost_owner.py", "sessions/tests/test_ghost_acts.py",     # which computer's signature is an owner's
    "sessions/ownerdraft.py", "sessions/tests/test_feedback.py",        # an owner's yes to a drafted file, which lands without an approval
    "sessions/schedact.py", "sessions/tests/test_schedact.py",          # an owner's own choice for a job (`owners_change`): the same
)

# Beside the files an agent's own tools read (sanitizer.steering_path): the rules every run is given.
INSTRUCTS = ("prompts/house-rules.md", "company-rules.yml")

# -- until Thursday, 31 December 2026, 16:00 Pacific: GPT alone ------------------
# The owner was asked on 28 December 2026: "until Thursday, may GPT review protected files without a second company?
# Ordinary ones would need one review, the engine's core two separate ones. Approvals, money, passwords and private mail
# stay as strict as they are." They said yes at 11:51 Pacific. So, for this business, while every plan of the second
# company's models is spent, and never after this moment:
#   ONE_GPT_REVIEW   one approval by GPT with low risk is enough,
#   TWO_GPT_REVIEWS  two are, the second asked afresh without the first's answer,
#   anything else    is as strict as ever: a protected file on neither list keeps the whole change waiting. Outside the core
#                    that is so for every file that handles a token, tells a model what to do, or knows what only an owner may see or change.
# The one list: the engine asks `gpt_alone` before it asks GPT, and the merge line asks this very function on main before
# it tests and before it lands (approvals.py, reviewsowed.py). GPT never judges its own work: what it wrote any part of waits.
__all__ += ["GPT_ALONE_UNTIL", "ONE_GPT_REVIEW", "TWO_GPT_REVIEWS", "ONE_GPT_REVIEW_ELSEWHERE", "TELLS_GHOSTS", "gpt_alone", "gpt_alone_org", "gpt_alone_now", "gpt_alone_files", "gpt_alone_said", "gpt_alone_words"]
GPT_ALONE_UNTIL = datetime(2027, 1, 1, tzinfo=timezone.utc)
ONE_GPT_REVIEW = (
    "scripts/agentlib/sizeplan.py",
    *(f"broker/tests/test_{name}.py" for name in (
        "backlog_cycle", "broker_lead_stop", "doctor_command", "followers", "graceful_stop", "kind_labels",
        "pass_start_line", "planner_watch_other_company", "planusage_gaps", "precall_probe")),
    "broker/tests/test_*_lifecycle_email.py",
    *(f"sessions/{name}.py" for name in ("improving", "keeping", "requestfold", "waitwords")),
    "sessions/migrations/131_document_backup.sql", "sessions/migrations/134_request_fold.sql",
    "sessions/tests/fixtures/ghost_page_get_refusals.json",
    *(f"sessions/tests/test_{name}.py" for name in ("ghost_page_recall", "job_post_attachments", "keeping", "page_meeting_refresh")),
)
TWO_GPT_REVIEWS = (
    "scripts/act.py", "scripts/work.py", "tests/run_suite.py",
    *(f"scripts/agentlib/{name}.py" for name in ("builderprs", "forgeroute", "ghosttickets", "homes", "planner", "unstickplan")),
)
# What tells a ghost what to do is on neither list. It takes a second review as any high-risk file (highrisk.py); the rule for
# guarded files alone (approvals.py) would not see it beside one, so `gpt_alone_files` names it.
TELLS_GHOSTS = ("prompts/**", "schedules/**", "lead/prompts/**", "goals.md", "docs/goals.md", "docs/company-rules.md")
# Of every other repository's high-risk files: none in which a secret or a sign-in is mounted or named, a right is given, or a limit on money stands.
ONE_GPT_REVIEW_ELSEWHERE = (
    "engine/crates/brodec-desktop/tests/fixtures/ghost-session.json", "engine/crates/brodec-desktop/tests/ghost_session_list.rs",
    "lib/src/screens/shift_session_screen.dart", "store/play/screenshots/*/07_session.jpg", "migrations/20261226120000-ghost-service.sh",
    "helm/vector/templates/prometheusrule.yaml",
    "content/blog/ghost-runs-your-whole-session-in-a-sandbox.md", "content/guides/switch-your-*-desktop-to-an-x11-session.md",
    "public/brodec/session-360.webp", "public/brodec/session-720.webp",
)

# The hold: a pull request, or its issue, that carries it is merged by a person
# whatever it changes. Until 2026-12-21 the engine put it on every change to a
# gated path; now only on one with a part a person must land or merge, and it
# takes off the ones it had put on for the path alone (agentlib/lifthold.py).
GATED_LABEL = "agent-gated-path"
# On a pull request that changes a gated path and merges on two approvals: for
# counting and for people. It opens nothing and holds nothing.
TWO_LABEL = "agent-two-approvals"
# On a pull request that changes what decides which tests run at all: its green checks prove less, and whoever
# reviews or merges it reads that part themselves. It opens nothing and holds nothing.
TEST_RUNNER = ("tests/run_suite.py", "tests/run_suite.sh")
RUNNER_LABEL = "agent-test-runner"
# Engine files two approvals merge that a run still writes only when its ticket opens them: two that hold a part of who
# may approve (the broker asks for a person's yes and passes a verdict on; task.py says whose ticket is an outsider's),
# and what decides which tests run.
OWN_LINE = ("broker/broker.py", "scripts/agentlib/task.py", *TEST_RUNNER)
# The verify job's `second` output for a change to a CONTROL_GATED path: the
# second reviewer is required, and the gate must be of another family than it.
SECOND_GATED = "gated"
# The second reviewer's family: Claude, with no tools (review.py `claude_answer`).
SECOND_FAMILY = "claude"


def _match(entries, path: str) -> str:
    lowered = str(path or "").lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    for entry in entries:
        pattern = entry.lower()
        if pattern.endswith("/**"):
            if lowered == pattern[:-3] or lowered.startswith(pattern[:-2]):
                return entry
        elif "/*." in pattern and pattern.count("*") == 1:
            # `folder/*.suffix`: a file directly in that folder, by its ending.
            folder, _, suffix = pattern.partition("/*")
            rest = lowered[len(folder) + 1:] if lowered.startswith(folder + "/") else ""
            if rest and "/" not in rest and rest.endswith(suffix) and len(rest) > len(suffix):
                return entry
        elif lowered == pattern:
            return entry
    return ""


def control_closed(path: str) -> str:
    """The CONTROL_CLOSED entry a repository-relative path falls under, or ''.
    A file that instructs agents (sanitizer.steering_path) is closed as
    `steering`; a broker path on BROKER_OPEN is not closed."""
    if sanitizer.steering_path(str(path or "")):
        return "steering"
    if _match(BROKER_OPEN, path):
        return ""
    return _match(CONTROL_CLOSED, path)


def control_gated(path: str) -> str:
    """The CONTROL_GATED entry a repository-relative path falls under, or ''
    (never one that is closed)."""
    if control_closed(path):
        return ""
    return _match(CONTROL_GATED, path)


# -- who may write one, and what opens it (2026-12-22) -------------------------
# Writing only. Who lands a change is `merge_guarded`, `person_only` and
# `merge_refused`, below, which ask none of these.

# No line opens these, and no ghost's change may hold one: the folders workflows live in.
SHUT = (".github/**", ".forgejo/**", ".gitea/**")
# A person's own `agent-may-edit:` line opens these; no grant does (agentlib/grants.py), VECTOR's neither: what tells
# agents how to work is never opened by one. Besides them, every file that instructs agents (sanitizer.steering_path).
PERSON_OPENS = ("prompts/house-rules.md",)


def shut(path: str) -> str:
    """The SHUT entry a repository-relative path falls under, or ''."""
    return _match(SHUT, path)


def person_opens(path: str) -> str:
    """The control repository's file only a person's own line opens: `steering`, its PERSON_OPENS entry, or ''."""
    if shut(path):
        return ""
    return "steering" if control_closed(path) == "steering" else _match(PERSON_OPENS, path)


def guarded_entry(path: str) -> str:
    """The entry of a control-repository file a run may change only when its
    ticket opens it, closed or gated, or ''. A SHUT one is none: nothing opens it."""
    return "" if shut(path) else control_closed(path) or control_gated(path)


def ticket_opens(path: str) -> str:
    """The entry of a control-repository file a run may write only when its
    ticket opens that very file, or '': one a person merges, and the few of
    OWN_LINE, which hold a part of who may approve or decide which tests run
    at all (with those changed, the checks two approvals rest on prove less).
    A run may write any other, closed or gated, whether its ticket names it
    or not (`stricter_path_refusal`): what it writes still lands on two
    approvals of its exact commit, or not at all."""
    entry = guarded_entry(path)
    return entry if entry and (person_only(path) or _match(OWN_LINE, path)) else ""


def person_closed(path: str, taken) -> bool:
    """Did a person close this file for the ticket with an
    `agent-may-not-edit:` line (`taken`, agentlib/task.py `engine`)? A
    pattern closes every file it matches."""
    return any(fnmatch.fnmatchcase(str(path).lower(), str(entry).lower()) for entry in taken or ())


def closed_note(paths, head: str) -> str:
    """What a pull request says to who reads it: exactly the files of its
    commit that are a person's to merge, and what to look at; and that its
    checks prove less when it changes which tests run. '' without either."""
    paths = sorted(set(paths or ()))
    persons, runner = [path for path in paths if person_only(path)], [path for path in paths if _match(TEST_RUNNER, path)]
    said = []
    if persons:
        said.append("**A person merges this.** At " + str(head)[:12] + " it changes " + f"{len(persons)} engine file(s) only a person merges: "
                    + ", ".join(f"`{path}`" for path in persons) + ". They decide who may approve, or tell agents how to work, so look at who may do more after "
                    "it than before. Two models of different families reviewed it; they do not land it.")
    if runner:
        said.append(f"**Its green checks prove less than usual:** {', '.join(f'`{path}`' for path in runner)} decides which tests run at all, and the "
                    "checks ran with this change's own version. Read that part, or run the tests with the default branch's.")
    return " ".join(said)


# -- the stricter path's own enforcement (closed with these lists) -----------

# GitHub lists at most this many files of a pull request (`pulls/<n>/files`);
# a list that long may have been cut short.
PULL_FILES_MOST = 3000
# Where a workflow may be. GitHub runs the first folder's; the lab's Forgejo those of the first there is of
# .forgejo, .gitea and .github in the pushed commit, and none of the others (2026-12-22: tests/forge_checks_proof.py
# asked a real 15.0.13). So a first file in .forgejo or .gitea, whatever it holds, also keeps every workflow in
# .github from running there. Every guard asks `workflow_file`; none names a folder by itself
# (tests/test_control_paths.py `EveryGuardAsksTheSame`).
WORKFLOW_FOLDERS = (".github/workflows/", ".forgejo/workflows/", ".gitea/workflows/")
FORGE_FOLDERS = WORKFLOW_FOLDERS[1:]


def _within(path, folders) -> bool:
    lowered = str(path or "").lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/").rstrip("/")
    # The folder's own name, or its parent's, is no file's: only a link or a submodule there, which brings the folder with it.
    return any(lowered.startswith(folder) or lowered in (folder.rstrip("/"), folder.split("/")[0]) for folder in folders)


def workflow_file(path) -> bool:
    """Does a change of this path change what runs on GitHub or on the lab forge: a workflow, any other file in a
    folder of theirs, or a link or submodule in such a folder's place? In any case. One path: of a moved file, ask it
    for the old name and for the new one."""
    return _within(path, WORKFLOW_FOLDERS)


def forge_workflow(path) -> bool:
    """The same of the folders only a forge reads. A first one there turns every workflow in .github off on the forge,
    and the last one's removal turns them on: never an ordinary change, in any repository."""
    return _within(path, FORGE_FOLDERS)


def workflows_read(paths) -> str:
    """The folder the lab forge takes its workflows from, in a commit whose whole tree lists these paths, or '' for
    none. Two trees with another answer each run other workflows, whatever the files between them say. Exact in case, as
    the forge is; a link there reads as the folder it stands for, whose workflows nobody here can see."""
    paths = [path for path in paths or () if isinstance(path, str)]
    for folder in (*FORGE_FOLDERS, WORKFLOW_FOLDERS[0]):
        if any(path.startswith(folder) or path in (folder.rstrip("/"), folder.split("/")[0]) for path in paths):
            return folder.rstrip("/")
    return ""


def merge_guarded(path) -> str:
    """Why a path a control-repository pull request changes keeps the engine
    from merging it, or '': as preflight.guarded and protected.kind decide,
    a workflow file, a file that instructs agents (sanitizer.steering_path),
    and the CONTROL_CLOSED, CONTROL_GATED and DECIDES lists. A name out of shape (not
    text, empty, too long, a control character, a backslash or a backtick)
    is refused too, and never shown: no list is matched against a name it
    cannot be read as."""
    if not isinstance(path, str) or not path.strip():
        return "a changed file with no name"
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in path) or "\\" in path or "`" in path or len(path) > 1024:
        return "a changed file whose name is out of shape"
    lowered = path.lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    if workflow_file(lowered):
        return f"`{path[:200]}` is a workflow"
    if sanitizer.steering_path(lowered):
        return f"`{path[:200]}` instructs agents"
    closed = control_closed(lowered)
    if closed:
        return f"`{path[:200]}` is closed (`{closed}`)"
    gated = control_gated(lowered)
    if gated:
        return f"`{path[:200]}` is on the stricter path (`{gated}`)"
    return f"`{path[:200]}` decides who may approve" if _match(DECIDES, lowered) else ""


def person_only(path) -> str:
    """Why a person merges a change to this path whatever two models say, or
    '': a file that decides who may approve (DECIDES, PERSON_MERGES), one that
    instructs agents, or a name out of shape. Two approvals merge the rest
    (the owner, 2026-12-24); that workflows and code that holds a credential
    are code like any other is our reading of that yes (20261225-010600)."""
    why = merge_guarded(path)
    if not why or not isinstance(path, str) or why.startswith("a changed file"):
        return why
    if _match(DECIDES + PERSON_MERGES, path):
        return f"`{path[:200]}` decides who may approve"
    return f"`{path[:200]}` instructs agents" if sanitizer.steering_path(path.strip()) or _match(INSTRUCTS, path) else ""


def github_refuses(paths) -> str:
    """Why GitHub does not let the engine land this change, whoever approved it, or ''. Its App has no right to write
    workflow files, so a merge that holds one is refused there. On the lab's forge the lane lands it."""
    path = next((path for path in paths or () if workflow_file(path)), None)
    return f"GitHub lets the system's App merge no workflow file (`{str(path)[:200]}`)" if path else ""


def gpt_alone_org() -> str | None:
    """The business whose rule it is, by its own file, which no copy of the engine has. Without one that can be read, nobody's."""
    try:
        from . import gptaloneorg
        return gptaloneorg.ORG
    except Exception:
        return None


def gpt_alone_now(org, now: datetime | None = None) -> bool:
    """Is it this business's rule, and does it last still?"""
    return bool(org) and org == gpt_alone_org() and (now or datetime.now(timezone.utc)) < GPT_ALONE_UNTIL


def gpt_alone(org: str, control: bool, paths, wrote, now: datetime | None = None) -> int:
    """How many approvals by GPT are enough for a change while no second company can review: 1, 2, or 0 when the rule
    above does not hold for it. `org`: the business; `control`: is it a change of its control repository; `paths`: the
    files that decide (`gpt_alone_files`), a rename as both names; `wrote`: every family that wrote any of it. The strictest file decides for all, and one on no list is as strict as ever."""
    if not gpt_alone_now(org, now) or not wrote or not set(wrote) <= {"claude", "lab"}:
        return 0
    if paths is None or isinstance(paths, (str, bytes)):
        return 0
    paths = list(paths)
    # Here a protected file must be among them: only its approvals are read back whole at the merge, with the rule each was given under and every family that wrote (approvals.py).
    if control and not any(merge_guarded(path) for path in paths if isinstance(path, str)):
        return 0
    counts = [_gpt_reviews(path, control) for path in paths]
    return max(counts) if counts and all(counts) else 0


def gpt_alone_files(paths, control: bool, risky=()) -> list:
    """Of a change's files those `gpt_alone` is asked about: what is on a high-risk path (`risky`), and in the control repository
    each guarded one, and then what tells ghosts what to do as well. None of either: no second review is owed for a file."""
    owed = [*risky, *(path for path in paths or () if control and merge_guarded(path))]
    return owed + [path for path in paths or () if owed and control and _match(TELLS_GHOSTS, path)]


def _gpt_reviews(path, control: bool) -> int:
    """The same for one file, exactly as it is named: 0 for a person's file, one that instructs agents, a workflow, and any on no list."""
    if not isinstance(path, str) or person_only(path) or workflow_file(path) or sanitizer.steering_path(path):
        return 0
    if not control:
        return int(any(fnmatch.fnmatchcase(path, entry) for entry in ONE_GPT_REVIEW_ELSEWHERE))
    if path in TWO_GPT_REVIEWS:
        return 2
    return int(any(fnmatch.fnmatchcase(path, entry) for entry in ONE_GPT_REVIEW))


def gpt_alone_said(line) -> int:
    """How many reviews by GPT a ledger line (`body`) says it was approved on under this rule: 1, 2, or 0 when it doesn't say so
    in exactly the words below, on a row of their own (a reviewer's reasons stand behind `- `). An approval without them was not
    given under the rule: whether a second company could have been asked then, nobody knows."""
    rows = str(line or "").splitlines()[1:]
    return next((n for n in (1, 2) if gpt_alone_words(n) in rows), 0)


def gpt_alone_words(reviews: int) -> str:
    """What such an approval's line says of itself, so that they can be counted and looked at again. `reviews`: how many there were."""
    return (f"GPT alone: approved under the rule of 2026-12-28, which ends 2026-12-31 16:00 Pacific, on {reviews} "
            f"GPT review{'s' if reviews > 1 else ''}; every plan of a second company's models was spent.")


_REPOSITORY = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
_ELSEWHERE = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9._-]*(?:/[A-Za-z0-9_.][A-Za-z0-9._-]*)*(?:/\*\*)?")
ELSEWHERE_MOST = 20


def persons_elsewhere(raw) -> dict:
    """business.yml `review.person_merges`: {repository, in small letters: the files there that decide who may approve}. A person
    merges a change of one, as they do DECIDES here. ValueError when it is out of shape: a list nobody can read holds nothing."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("it maps a repository to a list of its files")
    out = {}
    for name, entries in raw.items():
        if not isinstance(name, str) or not _REPOSITORY.fullmatch(name):
            raise ValueError("a repository is named in small letters, without its owner")
        if not isinstance(entries, list) or not 1 <= len(entries) <= ELSEWHERE_MOST or len(set(map(str, entries))) != len(entries) \
                or not all(isinstance(e, str) and _ELSEWHERE.fullmatch(e) and ".." not in e.split("/") for e in entries):
            raise ValueError(f"`{name}` lists 1 to {ELSEWHERE_MOST} files, each once: a path, or a folder and `/**`")
        out[name] = tuple(entries)
    return out


def person_there(entries, path) -> str:
    """Why a person merges a change of this file of another repository, by that repository's own `entries` of `persons_elsewhere`, or ''."""
    return f"`{path[:200]}` decides who may approve" if isinstance(path, str) and _match(entries or (), path) else ""


def needs_two(paths) -> bool:
    """Would two approvals let the engine merge a control-repository change to
    these paths: at least one guarded path, and none a person must merge?"""
    if paths is None or isinstance(paths, (str, bytes)):
        return False
    paths = list(paths)
    return any(merge_guarded(p) for p in paths) and not any(person_only(p) for p in paths)


def listed_paths(entries, most: int = PULL_FILES_MOST) -> tuple[list | None, str]:
    """(every path in GitHub's list of a pull request's changed files, a
    rename's old name too; '') or (None, why): a list that is not one, a
    file out of shape, or a list `most` long, which GitHub may have cut
    short."""
    if not isinstance(entries, list):
        return None, "GitHub listed no files"
    if len(entries) >= most:
        return None, f"GitHub lists at most {most} files"
    paths = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
            return None, "a file out of shape"
        paths.append(entry["filename"])
        if entry.get("previous_filename") is not None:
            if not isinstance(entry["previous_filename"], str):
                return None, "a file out of shape"
            paths.append(entry["previous_filename"])
    return paths, ""


def labels_of(thing) -> set:
    """The label names of an issue or a pull request as GitHub answers it."""
    return {str(label.get("name") or "") for label in (thing or {}).get("labels") or () if isinstance(label, dict)}


def held(pull_labels, issue_labels) -> str:
    """Why a person merges it, whatever it changes: the hold (GATED_LABEL) on
    the pull request or on its issue, or ''. `issue_labels` None: unread."""
    if GATED_LABEL in (pull_labels or ()):
        return f"it carries `{GATED_LABEL}` (a gated engine path, or a person's hold): a person merges it"
    if issue_labels is None:
        return "its issue's labels could not be read, so a hold on it would go unseen: a person merges it"
    if GATED_LABEL in issue_labels:
        return f"its issue is held (`{GATED_LABEL}`): a person merges it"
    return ""


def merge_refused(repo: str, control_repo: str, pull_labels, issue_labels, *, files=None, unread: str = "", two: str | None = None, there: bool = False, persons=()) -> str:
    """Why the system must not merge this pull request by itself, or ''. The
    planner's merge rule and Act both ask (agentlib/planner.py, scripts/act.py).

    - Anywhere: GATED_LABEL on the pull request or on its issue leaves the
      merge to a person. `issue_labels` are the issue's own, as read for this
      decision: an empty set for a pull request with no issue, None when they
      could not be read, which refuses. Both are always given: until
      2026-12-17 the planner passed the pull request's labels twice and Act
      passed no others, so a label on an issue held nothing, and three public
      pages merged that the coordinator was to read first.
    - In the control repository (the coordinator, 2026-12-02): a ghost's
      pull request merges by itself only when it touches no closed or gated
      path. `files` is the pull request's own changed paths as GitHub lists
      them, renames' old names included; touching is decided from them,
      never from labels alone. No list (`None`: it could not be read, or was
      cut short; `unread` says why), an empty one, or any path
      `merge_guarded` names: a person merges.
    - But a change with no path that is a person's (`person_only`) merges on
      two approvals (`needs_two`; the owner, 2026-12-21, and since 2026-12-24
      closed files, and by our reading of that yes workflows too). `two` is
      agentlib/approvals.py's answer for exactly this head: '' when both are
      proven, else why not; None when nobody asked, which refuses.
    - `there`: the repository lives on the lab's forge, whose lane lands it.
      GitHub lets the engine merge no workflow file (`github_refuses`).
    - Elsewhere only a change of what the lab forge runs (`forge_workflow`)
      is a person's to merge while the repository lives on GitHub, where
      nobody proves two approvals of it (on the forge the lane does), and a
      list its caller could not read (`unread`) waits. Act reads it at every merge; the planner doesn't, to
      spare a call per waiting pull request and tick: a ghost's change of
      one is refused before there is a pull request (work.py `check_bundle`).
    - `persons`: that repository's files that decide who may approve
      (`persons_elsewhere`, config.py `person_files`). A person merges a
      change of one, and one whose files nobody read."""
    why = held(pull_labels, issue_labels)
    if why:
        return why
    if str(repo or "").lower() != str(control_repo or "").lower():
        if unread:
            return f"its changed files could not be read ({unread}), so a change of what the lab forge runs would go unseen"
        if persons:
            if files is None or isinstance(files, (str, bytes)) or not list(files):
                return "some files there are a person's to merge, and which files it changes is not known: a person merges it"
            for why in (person_there(persons, path) for path in files):
                if why:
                    return f"{why}: a person merges it"
        forge = None if there else next((path for path in files or () if forge_workflow(path)), None)
        return f"it changes what the lab forge runs (`{str(forge)[:200]}`), which can turn a repository's other workflows off there: a person merges it" if forge else ""
    if files is None or isinstance(files, (str, bytes)):
        why = f" ({unread})" if unread else ""
        return f"in the control repository its changed files could not be read{why}: a person merges"
    paths = list(files)
    if not paths:
        return "in the control repository GitHub listed no changed files: a person merges"
    if two is not None and needs_two(paths):
        if two:
            return f"in the control repository it touches a closed or gated path, and its two approvals are not proven ({two}): a person merges"
        why = "" if there else github_refuses(paths)
        return f"two models approved it, and {why}: a person merges" if why else ""
    # The one a person must merge is named before one that two approvals would open.
    for guarded in [person_only(path) for path in paths] + [merge_guarded(path) for path in paths]:
        if guarded:
            return f"in the control repository it touches a closed or gated path ({guarded}): a person merges"
    return ""


def stricter_path_refusal(path: str, opted_in: bool, review_second: str, engine=None) -> str:
    """Why a run may not change a closed or gated path (`guarded_entry`), or
    ''. One a person merges, and one of OWN_LINE, only when
    its ticket names it in an `agent-may-edit:` line that counts (`opted_in`;
    `ticket_opens`). Any other needs no line, unless an outsider opened the issue or the caller can't say
    who did (`engine` None), and unless a person closed it for this ticket
    (`engine`, what they closed: agentlib/task.py `engine`). All of them only
    in a business with a second reviewer, since the change needs two reviews
    by models of different families (work.py `check_bundle`)."""
    entry = guarded_entry(path)
    if person_closed(path, engine):
        return f"(`{entry}`), which a person closed for this ticket with an `agent-may-not-edit:` line"
    if not opted_in and (engine is None or ticket_opens(path)):
        return (f"(`{entry}`), code that decides what a ghost may do, which a run may change only when its ticket names it in an "
                "`agent-may-edit:` line")
    if not review_second:
        return f"(`{entry}`), which needs two reviews by models of different families, and this business has no second reviewer (`review.second`)"
    return ""


def gate_family_refusal(model: str, families: dict | None = None, second_family: str = SECOND_FAMILY) -> str:
    """Why a gate's approval of a change to a gated path does not count as one
    of its two reviews, or '': a gate of the second reviewer's own family, or
    of no known family (work.py `review`, review.py `gate`)."""
    from . import verdict   # here, not at the top: verdict reaches config, which imports these lists
    family = verdict.model_family(model or "", families or {})
    if second_family == "unknown" or family in ("unknown", second_family):
        return (f"a change to a gated engine path needs its gate of another family than the second reviewer ({second_family}); "
                f"this gate ({(model or 'unknown')[:80]}) is not")
    return ""
