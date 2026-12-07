<div align="center">

# 👻 Ghost Shift

**AI coding agents that take tickets from your GitHub organisation and open reviewed pull requests,<br>
on your own runners, models and accounts.**

[![CI](https://github.com/bromigos-org/ghost-shift/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/bromigos-org/ghost-shift/actions/workflows/ci.yml)
[![Licence: MIT OR Apache-2.0](https://img.shields.io/badge/licence-MIT%20OR%20Apache--2.0-blue)](#licence)

[What it does](#what-it-does) · [How a ticket becomes a pull request](#how-a-ticket-becomes-a-pull-request) ·
[Install](INSTALL.md) · [Docs](docs/how-it-works.md)

</div>

> **Looking for the coding agent you run in your own terminal?** That's
> **[ghost](https://github.com/bromigos-org/ghost)**, its own project:
> `curl -fsSL https://bromigos.org/ghost/install.sh | sh`. Ghost Shift is the crew that works
> without you; ghost is the tool you drive.

## What it does

- 🎫 **Tickets in, pull requests out.** A ticket labelled for the ghosts is picked up on the next shift,
  worked in an isolated runner, and opened as a pull request.
- 🔍 **A second model reviews every change** before anyone sees it, and sends it back with findings when
  it falls short.
- 🧭 **The right model for each job.** Your own local models for cheap work, paid plans for the hard
  parts, with fallbacks when a plan runs out.
- 🔐 **Your accounts, your infrastructure.** An account broker hands each run only the access it needs.
  No hosted service, no shared account.
- 🛑 **You stay in charge.** Autonomous starts are off until you turn them on, and every change is a
  pull request you can read before it merges.

## How a ticket becomes a pull request

![One ticket's path: you ask, the lead and the planner start a run, a ghost works it in its own runner,
a second model reviews it, and a pull request opens](docs/diagrams/ticket-path.svg)

The full story, step by step: [docs/how-it-works.md](docs/how-it-works.md).

[Loop guard benchmark protocol](docs/loop-guard-benchmark.md)

## Install

Ghost Shift is a bigger install than ghost: a cluster, GitHub Apps and model plans for your company.
[INSTALL.md](INSTALL.md) walks through it. This repository holds the engine with neutral examples; it
contains no working deployment and no credentials, and the example policy keeps autonomous starts off.

## Licence

MIT OR Apache-2.0, at your choice ([LICENSE-MIT](LICENSE-MIT), [LICENSE-APACHE](LICENSE-APACHE)).
Third-party notices: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Copyright 2026 Bromigos.
