"""Work items from Plane (docs/plane.md): Plane as a ticket source, the
`Plane` ledger, the issue the system files for an item, and what the tick
tells Plane about it. Plane is one `trackers.Source`; this module names its
parts the way the code before Linear did (agentlib/trackers.py has them all,
written once for every source)."""

from __future__ import annotations

from .trackers import (MAX_NAME_CHARS, MAX_TEXT_CHARS, MEMBER_ROLE, MONTHS, PLANE, REPO_PREFIX, fingerprint, html_text,  # noqa: F401
                       receipt_summary, repo_choice, ticket_title, update, web_of)

__all__ = ["TITLE", "BODY", "MONTHS", "FOOTER_START", "marker", "comment", "lines", "html_text", "ticket_title", "ticket_body", "same_ticket",
           "parse_items", "fingerprint", "repo_choice", "receipt_summary", "update", "MEMBER_ROLE"]

SOURCE = PLANE
TITLE = PLANE.title
BODY = PLANE.body
FOOTER_START = PLANE.footer_start
marker = PLANE.marker
comment = PLANE.comment
lines = PLANE.lines
ticket_body = PLANE.ticket_body
same_ticket = PLANE.same_ticket
mirrors = PLANE.mirrors
parse_items = PLANE.parse_items
