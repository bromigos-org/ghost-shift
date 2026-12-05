"""Pinned downloads, in one place.

The Claude Code CLI that every model run uses (agent runs, the second
reviewer, scheduled jobs). It is downloaded from npm as the platform package
(one native binary, no Node, no install script) and checked against the
SHA-512 npm publishes for it (`dist.integrity`, in hex) before it runs.

One platform package per machine architecture (`ARCHES`: x64 for x86_64,
arm64 for aarch64; agentlib/machine.py): the job's own machine chooses, and
each has its own SHA-512 here. A machine of any other architecture stops
before anything is downloaded.

To bump: for each architecture take `version` and `dist.integrity` from
https://registry.npmjs.org/@anthropic-ai/claude-code-linux-<arch>/<version>
(and https://registry.npmjs.org/@openai/codex/<version>-linux-<arch>),
convert the base64 after `sha512-` to hex, and change the version and every
architecture's line together.
"""

ARCHES = ("x64", "arm64")

CLAUDE_CLI_VERSION = "2.1.332"
CLAUDE_CLI_SHA512 = {
    "x64": ("7f8256873c18bad2481d2702eff75838f5fab36f2db7b6400e1b0e8bccf0387a"
            "b97c53c4b94782861d8d31f8a74a0d06ad472463169e79b0b88740ea88accb73"),
    "arm64": ("0651cd12d2b7f0a04f594df5178954492f6c1dc942c9f59b4e14f5084aefc711"
              "fcf977258d82d9950c1dc970644c3eb6af0d5381f135bb56beaae3164b435226"),
}
# OpenAI's Codex CLI for a ghost's run on GPT (agentlib/codex_cli.py): the
# linux-<arch> platform package of @openai/codex on npm,
# https://registry.npmjs.org/@openai/codex/-/codex-<version>-linux-<arch>.tgz,
# whose SHA-512 is checked before anything of it runs.
CODEX_CLI_VERSION = "0.172.0"
CODEX_CLI_SHA512 = {
    "x64": ("609aba5b3dcf1575792d9d0e41cdffa3e829337a4b990ffc9fcb8cdb317f9b43"
            "bff33103fae48f4fc2e7d4a191aea47c43a7a89fd61d5a586e780ba755367e7a"),
    "arm64": ("a8b1f955d79390f9649d680a914d7522518ccb2c4a5e9f6f723eb99626d3dd9a"
              "783f72adee011b2b86035e50c1a96b40d3df9f1a7214a56111b3a05a368f3a0c"),
}
# OpenCode for a ghost's run on the lab's models (agentlib/opencode_cli.py):
# the release asset opencode-linux-<arch>.tar.gz of
# https://github.com/anomalyco/opencode/releases/tag/v<version>, checked
# against the SHA-256 the release's SHA256SUMS lists before anything of it is
# unpacked. To bump: take each architecture's line of that release's
# SHA256SUMS and change the version and both lines together.
OPENCODE_VERSION = "2.4.3"
OPENCODE_SHA256 = {
    "x64": "1bf509e8055b00693bf14d1623fd74712a7c6c107565e2acf38044944e7535d7",
    "arm64": "6c7390a391917b0c241a1530b2efb40ac7255d9a2c49dd363f5c7dc8178adaeb",
}
