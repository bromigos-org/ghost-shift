# Running a business's ghosts from the command line

One page: what to type for each thing, and what it tells you. Every command is the installed
`bromigos` (bromigOS), signed in as yourself with `bromigos login`. None of them runs from a
checkout, none takes a secret as an option, and each ends by reading the system itself and
saying what it found.

## Is everything on?

| To see | Type | It answers |
|---|---|---|
| everything, per company | `bromigos ghosts status [--company NAME]` | what needs a look, each with the command that fixes it; then what's on, off and not connected, each model account (benched until when), each job with its model and next run, and the work. Exit 0: everything is on |
| why something is off, on this computer and the lab | `bromigos lab doctor` | the names a sign-in needs resolve here (and the fix when they don't), and the same findings as `status`, beside the lab's own checks |
| every connection's row | `bromigos connect [--company NAME]` | each row's state, as whom, when last used, or what it takes |
| the jobs | `bromigos ghosts schedule` | on or paused, the model, the next run |
| making things | `bromigos ghosts acts` | the switch, the outward switch, each budget: spent, left, caps, refused and held today |

What your sign-in can't see, and `status` says so: the stop-all switch and the timer
(`AGENTS_ENABLED`, `AGENT_TIMER`), the egress mode of the shells, and the engine version a
control repository carries (`.engine.json`; `python3 scripts/engine.py version`).

## To connect something

| To connect | Type | Then |
|---|---|---|
| Google Workspace | `bromigos connect google --company NAME` (first time: `--clients` with the two files Google offered) | your browser signs in; it waits until the lab says "Connected as …" |
| the admin system | `bromigos connect admin --company NAME [--name CONNECTION]` | asks the client id, then the secret without showing it; waits until the lab reports the row connected (about seven minutes) |
| a product's token (studio) | `bromigos connect token --company NAME --name studio [--project ID]` | asks the token without showing it; waits the same |

Which connection names a company takes is the lab's setting (`connect.businesses.<b>.tools` in
the lab's session-store values, beside the broker's `admin.connections`); an unknown one is
refused by name. The receiver writes each to the one path the broker reads
(`fleet/admin/<b>`, `fleet/admin/<b>-<name>`), so nobody types a Vault path.

## To act

| To | Type |
|---|---|
| run a job now | `bromigos ghosts schedule run ID --company NAME`: the next tick starts it on a Claude account with room and the command prints what happened |
| stop every act of a company | `bromigos ghosts acts stop --company NAME` (`acts start` lifts it): waits until the lab reports it |
| take a newer engine into a control repository | `python3 scripts/engine.py take --into DIR --commit SHA` from the engine fetched at that commit ([new-business.md](new-business.md#taking-a-newer-engine)); `bromigos business engine take` is its front, next |

## Which command runs what here

Which repository owns each command line, and a command whose work is a script in this repository,
with that script as a person runs it:

| Command | Owned by | Its script here |
|---|---|---|
| `bromigos` (every command) | bromigOS | none of its own |
| `bromigos shift doctor` | bromigOS | `python3 scripts/doctor.py local` |
| `bromigos business engine take` | bromigOS | `python3 scripts/engine.py take` |
| `bromigos defects check` | bromigOS | `python3 scripts/defects.py check` |

Grooming reads this table itself (`agentlib/clitools.py`): a row is only what is written here. A ticket here
whose "Done when" runs one of these is filed with the script in its place, and wiring the
command is filed for bromigOS as its own item. One whose "Done when" runs any other `bromigos`
command is not promoted: its filer is asked to name this repository's own entry point, or to
file it in bromigOS ([lead.md](lead.md#grooming-the-backlog)).

## How long things take

A founder's change reaches the broker in about seven minutes: the lab's secret store copies it
(every five), the kubelet a minute after, and the broker reports its connections every two. The
receiver says so in every answer (`synced_within_s`), the commands wait that long, and
`bromigos ghosts status` and the doctor flag a change still not picked up after ten.

## Exit codes, everywhere

0 done (or everything on), 1 something needs a look, 2 a bad option, 3 not signed in, not
allowed or refused (the reason is printed), 4 the lab didn't answer, 5 the lab didn't report a
change in the time it takes.
