#!/usr/bin/env python3
"""The tick's question before it acts: is it still the one that counts?

    python3 scripts/tick_turn.py
    python3 scripts/tick_turn.py --shadow      # tick-shadow.yml: is a shadow wanted?

A business whose engine moves to the lab's forge has a tick on both sides for
a while, and one word in the account broker's configuration says whose counts
(docs/security.md, "Whose tick counts"). The broker refuses the other side's
tick on its own routes, but Act works with GitHub's tokens, which the broker
can't take away. So the tick asks `POST /v1/tick/turn`, with the identity
token of this job and nothing else, and sets the step output `turn`. Act runs
only on `yes`:

  the broker says that this side counts          yes
  the broker names this side as refused          no
  the sides have just changed (30 minutes)       no, whichever side asks
  no clear word in three minutes                 no on the forge (AGENT_RUN_PLACE
      is `forge`), and at GitHub when business.yml says `github_tick: asks`;
      else yes, as GitHub's tick has always gone on without the broker

`github_tick: asks` is merged before the lab's switch first leaves `github`:
a tick that can't reach the broker can't know the switch, so what silence
means is in the repository. A tick that hears of another switch without it
says so in a warning.

A shadow never acts, so it has no turn to ask for. `--shadow` asks for one of
its own reads instead (SHADOW_ROUTE, with an empty question the broker says 400
to), and `turn` is `no` only when the broker says that the switch is not
`shadow`: its file runs whenever the forge's tick does (tick-shadow.yml), and
once that tick counts there is nothing for a shadow to do.

Never fails the tick. Standard library only.
"""

from __future__ import annotations

import http.client
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, prompts, runtime  # noqa: E402
import lead_tick  # noqa: E402

ROUTE = "/v1/tick/turn"
SHADOW_ROUTE = "/v1/sessions/ledger/read"       # in broker/ticks.py SHADOW_READS
SHADOW_OFF = "forges_shadow_is_off"
WAIT_SECONDS = 120
# All of it, the tries and the identity tokens too: under the step's own four minutes, so what silence means is still said.
DEADLINE_SECONDS = 180
SIDES = {"github": "GitHub's tick", "forge": "the forge's tick"}
# The switches under which each side acts (broker/ticks.py `allows`).
ACTS = {"github": ("github", "shadow"), "forge": ("forge",)}
SWITCHES = ("github", "shadow", "forge")
# broker/ticks.py HANDOVER.
HANDOVER = "the_other_sides_tick_may_still_act"


def out_of_time(*_a) -> None:
    raise lead_tick.NotDone(f"no clear word in {DEADLINE_SECONDS} seconds")


def _ask(post, broker: str, route: str) -> tuple[int, dict]:
    """The one place that shows this job's identity: a token made out to the broker, a new one for each try."""
    return post(broker, route, lambda: brokerclient.identity_token(broker), {}, wait_for=WAIT_SECONDS)


def turn(cfg, post=brokerclient.post) -> tuple[bool, str]:
    """(may this tick act, one sentence)."""
    side = "forge" if os.environ.get("AGENT_RUN_PLACE", "").strip() == "forge" else "github"
    asks = side == "forge" or cfg.github_tick == config.TICK_ASKS
    silent = "so this tick starts, changes and merges nothing" if asks else "and GitHub's tick goes on without it"
    try:
        broker = lead_tick._broker(cfg)
        if not broker:
            return not asks, f"There is no account broker to ask, {silent}."
        status, data = _ask(post, broker, ROUTE)
    except (lead_tick.NotDone, brokerclient.NoToken, OSError, ValueError, http.client.HTTPException) as error:
        return not asks, f"The account broker could not be asked, {silent}: {prompts.one_line(str(error) or type(error).__name__, 300)}"
    switch = data.get("switch") if data.get("switch") in SWITCHES else None
    if switch is not None and data.get("side") == side:
        if status == 200 and type(data.get("schema")) is int and data["schema"] == 1 and data.get("turn") is True and switch in ACTS[side]:
            return True, f"This is the tick that counts (the switch in the lab says `{switch}`)." + (
                "" if asks or switch == "github" else " business.yml has no `github_tick: asks`, so a broker that does not answer would not stop it.")
        if status == 403 and switch not in ACTS[side]:
            return False, (f"{SIDES[side]} does not count now: the switch in the lab says `{switch}`. Nothing is started, changed or merged; "
                           "the side that counts plans it all again.")
        if status == 403 and data.get("reason") == HANDOVER:       # this side counts, and the other one's tick may still be at work (broker/ticks.py HANDOVER)
            return False, "The switch in the lab has just changed sides: no tick acts until the other side's last one is done, 30 minutes at most. Nothing is started, changed or merged."
    return not asks, f"The account broker answered {status} and no clear word, {silent}."


def shadow(cfg, post=brokerclient.post) -> tuple[bool, str]:
    """(is a shadow wanted, one sentence). Without a clear no it plans: it only reads, and what it can't read its Plan says."""
    try:
        broker = lead_tick._broker(cfg)
        status, data = _ask(post, broker, SHADOW_ROUTE) if broker else (0, {})
    except (lead_tick.NotDone, brokerclient.NoToken, OSError, ValueError, http.client.HTTPException) as error:
        return True, f"The account broker could not be asked whether a shadow is wanted, so this one plans: {prompts.one_line(str(error) or type(error).__name__, 300)}"
    if status == 403 and data.get("reason") == SHADOW_OFF and data.get("switch") in ("github", "forge"):
        return False, f"No shadow is wanted: the switch in the lab says `{data['switch']}`. Nothing is planned here."
    return True, "This is the shadow: it plans and does nothing."


def main(argv=None) -> int:
    ask = shadow if (sys.argv[1:] if argv is None else argv) == ["--shadow"] else turn
    signal.signal(signal.SIGALRM, out_of_time)
    signal.alarm(DEADLINE_SECONDS)
    try:
        yes, words = ask(config.load())
    except (Exception, runtime.Stop) as error:  # noqa: BLE001  (never a failed tick)
        yes, words = False, f"Whether this tick counts could not be asked ({type(error).__name__}): it starts, changes and merges nothing."
    signal.alarm(0)
    runtime.set_output("turn", "yes" if yes else "no")
    print(words if ask is shadow or yes and "business.yml" not in words and "goes on without" not in words else f"::warning::{words}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
