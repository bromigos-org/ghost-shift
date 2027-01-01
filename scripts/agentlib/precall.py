"""Before a call: a revoked sign-in gets one reconnect card, and nothing else
does (docs/connections.md, "Before a call: a reconnect card").

The pre-call failure handler, on its own: it takes the connection rows the
account broker already builds (broker/connections.py `catalogue`, the list
every surface shows) and posts one reconnect card for each revoked
connection it can name a fix for. With every connection valid it posts
nothing. It refreshes nothing, calls no service and knows nothing of the
shift doctor: what it reads is the broker's own word on each row's state,
and what it does is call `post` with a card.

A row counts as revoked when the broker says `needs_signin`: the service
refused the credential since its last good use with a reason that means a
person must sign in again (connections.py `_state_of`, `SIGN_IN_AGAIN`). A
connection is supported when it has one command that fixes it, given in
the business's own command-line tool, whose name the caller passes as `cli`
(the engine is every business's, so it names none):

  * `google` (the business's default Google account):
    `<cli> connect google --company <business>`;
  * `google.<name>` (a further account, docs/google.md "A further
    account"): the same with `--connection <name>`;
  * `claude_<n>` (an account of the Claude pool, docs/accounts.md "A
    refused sign-in"): `<cli> connect claude --rotate <n>`.

Any other state (`connected`, `expiring`, `refused` for a reason no sign-in
fixes, `not_connected`) and any other row posts nothing here. A card holds
names, a reason code and the command; never a value.

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["handle", "card_for", "reconnect_command", "REVOKED"]

# The broker's state for a credential a person must sign in to again
# (broker/connections.py STATES, `_state_of`).
REVOKED = "needs_signin"

_BUSINESS_RE = re.compile(r"[a-z][a-z0-9-]{0,40}")
# Catalogue ids (broker/connections.py `catalogue`): `google`, `google.<name>`
# with <name> as docs/google.md "Several accounts" allows, and `claude_<n>`.
_GOOGLE_RE = re.compile(r"google(?:\.([a-z][a-z0-9-]{0,30}))?")
_CLAUDE_RE = re.compile(r"claude_([1-9][0-9]?)")
_REASON_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")
# The business's command-line tool: one plain word.
_CLI_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")


def reconnect_command(business: str, connection: str, *, cli: str) -> str | None:
    """The one command a founder runs to sign this connection in again, in
    the business's tool `cli`, or None when there is no single command for
    it (an unsupported row, or a `cli` that is not one plain word)."""
    if not isinstance(cli, str) or not _CLI_RE.fullmatch(cli):
        return None
    if not isinstance(business, str) or not _BUSINESS_RE.fullmatch(business):
        return None
    if not isinstance(connection, str):
        return None
    google = _GOOGLE_RE.fullmatch(connection)
    if google:
        account = google.group(1)
        return f"{cli} connect google --company {business}" + (f" --connection {account}" if account and account != "default" else "")
    claude = _CLAUDE_RE.fullmatch(connection)
    if claude:
        return f"{cli} connect claude --rotate {claude.group(1)}"
    return None


def card_for(business: str, row: dict, *, cli: str) -> dict | None:
    """The reconnect card for one catalogue row, or None when the row is not
    revoked or not supported."""
    if not isinstance(row, dict) or row.get("state") != REVOKED:
        return None
    connection = row.get("id")
    command = reconnect_command(business, connection, cli=cli)
    if command is None:
        return None
    name = row.get("name") if isinstance(row.get("name"), str) and row.get("name").strip() else connection
    reason = row.get("refused_reason") if isinstance(row.get("refused_reason"), str) and _REASON_RE.fullmatch(row.get("refused_reason")) else None
    opening = f"Before we start: {name} needs signing in again" + (f" ({reason})" if reason else "") + f". Run `{command}`."
    return {"kind": "reconnect", "business": business, "connection": connection, "name": name, "reason": reason,
            "command": command, "opening": opening}


def handle(rows, business: str, post, needed=None, *, cli: str) -> list:
    """Post one reconnect card per revoked supported connection, in the
    rows' order, and return the cards posted (empty when every connection
    is valid). `cli` is the business's command-line tool the commands are
    given in. `needed`, when given, is the connection ids the call needs:
    a revoked row outside it posts nothing. A row id seen twice posts once.
    An error from `post` is raised to the caller, never hidden."""
    wanted = None if needed is None else set(needed)
    posted, seen = [], set()
    for row in rows or []:
        card = card_for(business, row, cli=cli)
        if card is None or card["connection"] in seen:
            continue
        if wanted is not None and card["connection"] not in wanted:
            continue
        seen.add(card["connection"])
        post(card)
        posted.append(card)
    return posted
