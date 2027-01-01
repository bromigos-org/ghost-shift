"""The client the always-on desk's two runs write the call's page with
(docs/desk-always-on.md, "On the lab's forge").

On GitHub it is GitHub's: the call's page is one of the engine's records, which
stay there while the engine runs there (agentlib/moved.py). On the lab's forge
it is the forge's, asked through the account broker with the run's own pass
for this repository's tickets, and nothing of GitHub's: such a run has no
token for it.

Standard library only.
"""

from __future__ import annotations

from . import brokerclient, homes, runtime

__all__ = ["PASS_FILE", "client"]

PASS_FILE = "DESK_PASS_FILE"


def client(cfg):
    gh = runtime.github_from_env("GH_TOKEN")
    return homes.by_pass(gh, cfg, PASS_FILE, writes=True) if brokerclient.on_forge() else gh
