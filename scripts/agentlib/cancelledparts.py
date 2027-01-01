"""An item whose filed parts are all closed, one of them cancelled
(docs/lead.md, "Parents and their parts"): who decides what becomes of it.

The lead does, on its list like any other item. Its yes opens the cancelled
part again (the item itself never starts: its parts do), its no closes the
item. Its decisions from before the part was cancelled answer another
question. What the owner asked for, or an item about a person's private
details, stays the owner's: one comment says so, and nothing moves it.

Until 2026-12-26 the item's comment said "A person decides what becomes of
it", put it on nobody's list, and never arrived: its key was longer than the
account broker takes, so it was refused every round."""

from __future__ import annotations

import re

from . import groom as groom_mod, prompts, splitparts, trackers, triage
from .github import GitHubError

__all__ = ["CancelledParts", "WORDS"]

PERSONS = "a person's details"            # the one private subject (groom.private_subject) that is not the lead's to decide on

# How each stands after `part_cancelled`, for the round's line.
WORDS = {"again": "opened again on the lead's word", "lead": "on the lead's list", "owner": "left open, the owner's to say", "unread": "whose text was not read this round"}


class CancelledParts:
    def parts_off(self, item) -> list:
        """The cancelled parts of this item as the broker lists them, newest first: [{id, ref, key, updated_at, at}]. One with no time is left out."""
        kept = self.__dict__.get("_parts_off")
        if kept is None:
            kept = self._parts_off = {}
            for project in (self.docs.get("plane") or {}).get("projects") or []:
                for part in (project.get("parts_closed") or []) if isinstance(project, dict) else []:
                    if not isinstance(part, dict) or part.get("group") != "cancelled" or not str(part.get("key") or "").startswith(splitparts.PREFIX):
                        continue
                    at = groom_mod.moment(part.get("updated_at"))
                    if at is not None and isinstance(part.get("id"), str):
                        kept.setdefault(part["key"].split("/")[1], []).append({**part, "at": at})
            for parts in kept.values():
                parts.sort(key=lambda part: part["at"], reverse=True)
        return kept.get(item) or []

    def part_off_at(self, item):
        """From when on a decision of the lead's on this item counts, for the parts of it that were cancelled; None when none was."""
        parts = self.parts_off(item)
        return parts[0]["at"] if parts else None

    def whose_is_it(self, item: str) -> str | None:
        """'' when the lead decides on this item, else why it stays the owner's; None while its text is not there to tell."""
        row = self.open_item(item)
        if row is None:
            return None
        text, filed = row.get("description_html"), bool(row.get("key")) or row.get("system") is True
        if not isinstance(text, str) and not filed:
            return None
        if triage.label(triage.OWNER) in {str(label).casefold() for label in row.get("labels") or []}:
            return "It is on the owner's list"
        fields = groom_mod.parse_text(str(row.get("name") or ""), text if isinstance(text, str) else "", self.lab_repos())
        if self.asked_by_owner(f"{row.get('name') or ''}\n{fields.get('plain') or ''}", row.get("key"), row.get("system") is True):
            return "The owner asked for it"
        if groom_mod.private_subject(fields) == PERSONS:
            return "It is about a person's private details"
        return ""

    def part_cancelled(self, source, project: dict, item: str, ref: str, dropped: list, ghost: str) -> str:
        """The updates for an item of which `dropped` (`parts_closed` rows) were cancelled and nothing is open. How it stands, for the round's line."""
        updates, names = self.ticket_updates[source.kind], ", ".join(part["ref"] for part in dropped)
        parts, were = ("parts", "were") if len(dropped) > 1 else ("part", "was")
        said = f"Not closed: its {parts} {names} {were} cancelled, not done, so this item is not finished."
        theirs = self.whose_is_it(item)
        if theirs is None:
            return "unread"
        if theirs:
            updates.append(trackers.update(item, project["id"], f"partsoff/{item}/owner", f"{said} {theirs}, so what becomes of it is the owner's to say. It stays "
                                           f"open until then: no one else closes it. Opening {names} again lets a ghost do {'them' if len(dropped) > 1 else 'it'}.", (), "", ghost=ghost))
            return "owner"
        accepts = self.lead_accepts(item)
        if accepts:
            # Off its ghost, where the tracker has the shared account: groomed like any item again. Not one that changed since it was read, where the broker can tell.
            back, seen = self.tracker_account(source, None), (self.docs.get("plane") or {}).get("if_unchanged") is True
            stamp = f"{accepts[-1]['at']:%Y%m%d%H%M%S}"
            for part in dropped:
                updates.append(trackers.update(part["id"], project["id"], f"partagain/{stamp}", f"Open again: the lead read that {ref} still needs this.",
                                               (), "group:backlog", back, ghost, if_unchanged=part["updated_at"] if seen else ""))
            return "again"
        # One comment for each time it is put to the lead: a part cancelled again after its yes is a new question.
        asked = sum(line["key"] == f"plane/{item}" and line["decision"] == "accept" for line in self.triage_lines)
        updates.append(trackers.update(item, project["id"], f"partsoff/{item}/{asked}", f"{said} On the lead's list: it opens {names} again when this is still "
                                       "wanted, or closes this item with why.", (), "group:backlog", "", ghost, triage.label(triage.LEAD)))
        return "lead"

    def part_opened(self, row: dict, copy: dict) -> bool:
        """Did the lead's yes on the whole open this part again, since `copy` (its newest) was made? Then no second yes is asked for the part itself."""
        key = str(row.get("key") or "")
        return key.startswith(splitparts.PREFIX) and any(line["at"] > copy["at"] for line in self.lead_accepts(key.split("/")[1]))

    def part_said(self, row: dict) -> str:
        """In front of the text the lead decides from, on an item with a cancelled part: which, what was last said there, and what each answer does."""
        dropped = self.parts_off(row.get("id"))
        if not dropped:
            return ""
        told = "; ".join(f"{part['ref']}{self.why_cancelled(part['id'])}" for part in dropped[:4])
        return (f"THIS WAS SPLIT, AND A PART OF IT WAS CANCELLED: {told}. Accept it when what was cancelled is still wanted: that part "
                "is opened again, and a ghost does it. Decline it when that is not wanted, and say why, or when something else did it, and name that: this whole "
                "item closes. What the whole asked: ")

    def why_cancelled(self, part: str) -> str:
        """` ("...")`: what somebody of ours last wrote on the part's copy, or the system when nobody did; '' when there is none, or it was not read."""
        copy = self.newest_copy(part)
        if copy is None:
            return ""
        try:
            said = self.gh.comments(self.org, copy["repo"], copy["issue"])
        except GitHubError:
            return ""
        words = [c for c in said if self.cfg.opened_by_ours(c)] or [c for c in said if (c.get("user") or {}).get("login") == self.cfg.bot_login]
        text = prompts.one_line(re.sub(r"<!--.*?-->", " ", str(words[-1].get("body") or ""), flags=re.S), 500) if words else ""
        return f' ("{text}")' if text else ""
