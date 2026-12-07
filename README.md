# Ghost Shift

Ghost Shift runs a company's coding agents through GitHub Actions, with an account broker, independent model review, a session store, and a desktop view. Each installation uses its own company configuration, GitHub Apps, provider accounts, and infrastructure.

This repository is the public engine source. It contains neutral examples, not a working deployment or credentials. Begin with [your first ghost session](docs/first-session.md), from download to a working session with a local model, then [INSTALL.md](INSTALL.md) for a fleet. The `ghost` coding harness, an interactive coding session run by the same ghost jobs on the unmodified OpenCode 2 program, is in [harness/](harness/README.md) and works without an installation of the engine. The example policy disables autonomous starts; enable work only after checking your own installation and repository permissions.

Source is available under MIT OR Apache-2.0. See [LICENSE-MIT](LICENSE-MIT), [LICENSE-APACHE](LICENSE-APACHE), and [third-party notices](THIRD_PARTY_NOTICES.md). Copyright 2026 Bromigos.
