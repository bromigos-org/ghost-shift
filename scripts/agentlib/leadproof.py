"""The proof in the lead's no (docs/lead.md, "Done already, or a copy"):
`copy_of` with the ticket it copies, or `done` with the pull request that did
it. The lead's code puts it in front of the reason in fixed words
(lead/triaging.py `proof_words`), and nothing closes on it until code has
checked it here. A no whose proof doesn't hold is a plain no.

Mixed into the planner. Standard library only."""

from __future__ import annotations

import re
from datetime import timedelta

from . import groom as groom_mod
from . import idleghost, trackerpile, trackers, triage, unstickplan
from .github import GitHubError

__all__ = ["proof", "plain", "asked_for", "LeadProof"]

_PROOF = re.compile(r"\A(?:A copy of (?P<ref>[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8})(?P<asked>, and a person asked for it)?"
                    r"|Done already in (?P<repo>[A-Za-z0-9._-]{1,45})#(?P<number>[1-9][0-9]{0,8})): (?P<why>.*)\Z")
# On a Triage line `coordinator`: two copies the lead closed each for the other. It holds nothing: the lead reads both again.
EACH_OTHER = "The lead called each of two tickets a copy of the other: "
_OPEN = ("backlog", "unstarted", "started")
TOLD = timedelta(hours=48)     # a decision is told to the tracker within this (planner `announce_triage`)
# A ticket's work handed on, to a builder or filed again narrower: the first one's title, but what that one doesn't hold.
_HANDED_ON = re.compile(r"(?:builder|stall)/\S+|unstick/[^/\s]+/[0-9]+")
ALIKE_AT_ONCE = 12             # look-alikes on the lead's list at a time; a group is never cut
MAX_SAID = 3000                # characters of a closed copy's own words on the ticket that stays


def proof(reason: str) -> dict | None:
    """{ref, asked} or {repo, number}, with `why`, from a reason that starts with a proof."""
    found = _PROOF.match(str(reason or ""))
    if found is None:
        return None
    if found.group("ref"):
        return {"ref": found.group("ref"), "asked": found.group("asked") is not None, "why": found.group("why")}
    return {"repo": found.group("repo"), "number": int(found.group("number")), "why": found.group("why")}


def plain(claim: dict) -> str:
    """The reason of a no whose proof didn't hold: no longer one that closes anything by its proof."""
    named = claim.get("ref") or f"{claim['repo']}#{claim['number']}"
    return triage.reason_line(f"{claim['why']} (The lead named {named} as {'the ticket this copies' if claim.get('ref') else 'the change that did it'}, "
                              "and the check did not confirm it.)")


def asked_for(claim: dict) -> str:
    """The reason written down for a copy a person asked for: the ticket that stays carries their ask."""
    return triage.reason_line(f"A copy of {claim['ref']}, and a person asked for it: {claim['why']}")


def ref_of(project: dict, row: dict) -> str:
    return f"{project.get('identifier')}-{row.get('sequence_id')}"


def oldest(refs) -> str:
    """The one of these tickets that was filed first."""
    return min(refs, key=lambda ref: (int(ref.rpartition("-")[2]), ref))


class LeadProof:
    """What the planner checks before a no with a proof closes anything."""

    def ticket_named(self, ref: str) -> tuple[dict, dict] | None:
        """(project, row) of this company's open ticket of that name, or None."""
        name, _dash, number = ref.rpartition("-")
        for project in (self.docs.get("plane") or {}).get("projects") or []:
            if isinstance(project, dict) and project.get("identifier") == name and isinstance(project.get("id"), str):
                for row in project.get("backlog") or []:
                    if (isinstance(row, dict) and isinstance(row.get("id"), str) and str(row.get("sequence_id")) == number and not row.get("intake")
                            and (row.get("state") or {}).get("group") in _OPEN):
                        return project, row
        return None

    def copy_lines(self) -> list:
        """The lead's standing lines that close a ticket as a copy: (its key, the proof)."""
        return [(line["key"], claim) for line in self.triage_lines if line["decision"] == "decline"
                for claim in [proof(line["reason"])] if claim is not None and claim.get("ref") and self.lead_line_ok(line)]

    def copies_of(self, ref: str) -> list:
        """The proofs that closed other tickets as copies of this one, this tick's too: it has to stay."""
        now = [claim for a in self.actions if a["type"] == "triage" and a["decision"] == "decline" for claim in [proof(a["reason"])] if claim]
        return [claim for claim in [claim for _key, claim in self.copy_lines()] + now if claim.get("ref") == ref]

    def declined_now(self, key: str) -> dict | None:
        """The lead's own request of this tick to decline this item, or None."""
        return next((request for request in (self.lead or {}).get("requests") or [] if isinstance(request, dict) and request.get("kind") == "triage"
                     and request.get("key") == key and request.get("decision") == "decline"), None)

    def proof_holds(self, project: dict, row: dict, claim: dict, fresh: bool = False) -> bool | None:
        """Is the lead's proof true now? A copy: the ticket it names is open,
        this company's, another one, and isn't closed or being closed itself.
        Done: the pull request it names, in a repository of this company, is
        merged and did this ticket's work (`did_this`). None when GitHub could
        not say. `fresh`: not written down yet, so a no to the named ticket in
        this same tick counts against it."""
        if claim.get("ref"):
            if claim["ref"] == ref_of(project, row):
                return False
            named = self.ticket_named(claim["ref"])
            if named is None:
                return False
            key = f"plane/{named[1]['id']}"
            return not (fresh and self.declined_now(key)
                        or any(line["key"] == key and line["decision"] == "decline" and self.now - line["at"] <= TOLD and self.lead_line_ok(line)
                               for line in self.triage_lines))
        if claim["repo"] not in {repo["name"] for repo in self.included}:
            return False
        try:
            return self.did_this(project, row, claim["repo"], self.gh.pull(self.org, claim["repo"], claim["number"]))
        except GitHubError as error:
            return False if error.status in (404, 410) else None

    def did_this(self, project: dict, row: dict, repo: str, pull: dict) -> bool:
        """Is this pull request tied to the ticket: merged after the ticket
        was filed, and its own title or text names the ticket, or the one it
        was left over from? What the ticket says of a pull request ties
        nothing. Only where the lead's plain no would close it too (a
        machine's finding nobody asked for) is the time enough: nobody's ask
        is closed on a guess."""
        merged, filed = idleghost._time(pull.get("merged_at")), idleghost._time(row.get("created_at"))
        if merged is None or filed is None or merged <= filed:
            return False
        if not self.asked_by_person(row) and not self.lead_lane_never_cancels(project, row):
            return True
        said = f"{pull.get('title') or ''}\n{pull.get('body') or ''}"
        refs, left = {ref_of(project, row)}, unstickplan.LEFT_KEY.fullmatch(str(row.get("key") or ""))
        if left is not None:
            origin, number = left.group(1), left.group(2)
            refs |= {line["ref"] for line in self.ticket_lines["plane"] if line["repo"] == origin and str(line["issue"]) == number and line.get("ref")}
            if re.search(rf"(?<![A-Za-z0-9._-]){re.escape(origin)}(?:#|/issues/){number}(?![0-9])", said) or (
                    repo == origin and re.search(rf"(?<![A-Za-z0-9._/#-])#{number}(?![0-9])", said)):
                return True
        return any(re.search(rf"(?<![A-Za-z0-9-]){re.escape(ref)}(?![0-9])", said) for ref in refs)

    def each_other(self, project: dict, row: dict, claim: dict) -> dict | None:
        """The row of the ticket this one is called a copy of, when the lead calls that one a copy of this in the same tick."""
        named = self.ticket_named(claim.get("ref") or "") if claim.get("ref") != ref_of(project, row) else None
        other = self.declined_now(f"plane/{named[1]['id']}") if named is not None else None
        back = proof(triage.reason_line(other["body"])) if other is not None else None
        return named[1] if back is not None and back.get("ref") == ref_of(project, row) else None

    def held_pair(self, key: str) -> dict | None:
        """The newest line that says the lead named this ticket and another as copies of each other, or None."""
        return next((line for line in reversed(self.triage_lines) if line["key"] == key and line["decision"] == triage.COORDINATOR
                     and line["reason"].startswith(EACH_OTHER) and self.lead_line_ok(line)), None)

    def proof_fell(self, line: dict) -> bool:
        """Does this Triage line hold no longer: two copies named each other,
        or what it named as proof isn't so any more while the item is still
        open on the lead's list? Then the lead decides it again."""
        if line["decision"] == triage.COORDINATOR and line["reason"].startswith(EACH_OTHER):
            return True
        claim = proof(line["reason"]) if line["decision"] == "decline" else None
        if claim is None:
            return False
        known = self.__dict__.setdefault("_proof_fell", {})
        at = (line["key"], line["at"])
        if at not in known:
            on_lane = self.lead_lane_item(line["key"])
            known[at] = on_lane is not None and self.proof_holds(*on_lane, claim) is False
        return known[at]

    def fallen_proof(self, key: str) -> dict | None:
        """The newest line on this key whose proof holds no longer, or None."""
        return next((line for line in reversed(self.triage_lines) if line["key"] == key and self.lead_line_ok(line) and self.proof_fell(line)), None)

    def pair_said(self, project: dict, row: dict) -> str:
        """In front of what the lead reads, for a ticket it named as a copy of one that it named as a copy of this."""
        line = self.held_pair(f"plane/{row['id']}")
        found = re.search(r"([A-Z][A-Z0-9]{0,11}-[0-9]+) and ([A-Z][A-Z0-9]{0,11}-[0-9]+)", line["reason"]) if line is not None else None
        if found is None:
            return ""
        named = [ref for ref in found.groups() if ref != ref_of(project, row)]
        other = self.ticket_named(named[0]) if len(named) == 1 else None
        if other is None:
            return ""
        first = oldest(found.groups())
        text = groom_mod.parse_text(str(other[1].get("name") or ""), other[1].get("description_html") or "", self.lab_repos())
        return (f"YOU CALLED THIS A COPY OF {named[0]}, AND {named[0]} A COPY OF THIS. Only one can go. {first} stays, as the older one. "
                + (f"So decide this one for itself, accept or decline, and don't name {named[0]} as what it copies. " if first != named[0]
                   else f"If this asks for nothing else, decline it with copy_of {named[0]}. ")
                + f"{named[0]} says: \"{str(other[1].get('name') or '')[:200]}. {(text.get('plain') or '')[:800]}\" This one says: ")

    def alike_groups(self) -> list:
        """The groups of look-alike open tickets the lead reads now (policy.yml
        `triage.lead.alike`), each [(project, row)], the one to keep first:
        one someone works on before one nobody does, then the oldest."""
        if "_alike" not in self.__dict__:
            policy = self.ghost_policy.get("policy")
            named = policy.triage.alike if policy is not None and policy.triage is not None and policy.triage.lead_enabled else ()
            self._alike = []
            if named and self.plane_listed_whole():
                rows = {ref_of(project, row): (project, row) for project in self.docs["plane"]["projects"] for row in project.get("backlog") or []
                        if isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("sequence_id"), int) and not row.get("intake")
                        and (row.get("state") or {}).get("group") in _OPEN}
                copied = {line["item"] for line in self.ticket_lines.get("plane") or []}
                works = lambda ref: (rows[ref][1].get("state") or {}).get("group") == "started" or rows[ref][1]["id"] in copied      # noqa: E731
                for group in trackerpile.alike([{"ref": ref, "title": str(row.get("name") or "")} for ref, (_project, row) in rows.items()]):
                    refs = [entry["ref"] for entry in group]
                    if "all" in named or set(refs) & set(named):
                        self._alike.append([rows[ref] for ref in sorted(refs, key=lambda ref: (not works(ref), int(ref.rpartition("-")[2]), ref))])
        return self._alike

    @staticmethod
    def one_repo(row: dict, other: dict) -> bool:
        """May these two be the same work: not for two different repositories?"""
        repos = [{str(label).casefold() for label in each.get("labels") or [] if str(label).casefold().startswith("repo:")} for each in (row, other)]
        return not repos[0] or not repos[1] or bool(repos[0] & repos[1])

    def offer_alike(self) -> None:
        """Look-alike tickets go on the lead's list, whole groups at a time and
        ALIKE_AT_ONCE tickets at most, all but the one of each to keep. Only
        what `untaken` allows. The lead reads each beside the ones it may
        repeat (`alike_said`), and code never closes one for its title."""
        lane = triage.label(triage.LEAD).casefold()
        busy = sum(1 for group in self.alike_groups() for _project, row in group if lane in {str(label).casefold() for label in row.get("labels") or []})
        for group in self.alike_groups():
            free = [(project, row) for n, (project, row) in enumerate(group) if self.untaken(project, row) and not _HANDED_ON.fullmatch(str(row.get("key") or ""))
                    and any(self.one_repo(row, other) for _in, other in group[:n])]
            if not free or busy >= ALIKE_AT_ONCE:
                continue
            busy += len(free)
            for project, row in free:
                self.ticket_updates["plane"].append(trackers.update(
                    row["id"], project["id"], f"lane/alike/{ref_of(*group[0])}", f"It looks like {ref_of(*group[0])}. On the lead's list: the lead reads "
                    "both and decides whether this is a copy, or work of its own.", lane=triage.label(triage.LEAD)))

    def alike_said(self, project: dict, row: dict) -> str:
        """In front of what the lead reads: the look-alikes this may repeat.
        Only the ones to keep before it, so no two are read each as the other's copy."""
        group = next((group for group in self.alike_groups() if any(each["id"] == row["id"] for _in, each in group)), [])
        before = []
        for other_in, other in group:
            if other["id"] == row["id"]:
                break
            if self.one_repo(row, other):
                text = other.get("description_html")
                said = groom_mod.parse_text(str(other.get("name") or ""), text, self.lab_repos()).get("plain") if isinstance(text, str) else ""
                works = (other.get("state") or {}).get("group") == "started"
                before.append(f"{ref_of(other_in, other)}{' (a ghost is on it)' if works else ''}: \"{str(other.get('name') or '')[:160]}\"" + (f", which says: {said[:500]}" if said else ""))
        return (f"THIS LOOKS LIKE {'; '.join(before[:4])}. When one of those covers all this asks for, decline this with its name in copy_of. The same words about "
                "another place, alert, package or time are not a copy. What this one says: " if before else "")

    def close_proven(self, project: dict, row: dict, line: dict, claim: dict, name: str, ghost: str) -> list:
        """The tracker updates that close an item on its proof: one line on
        it, and for a copy one on the ticket that stays, with what the copy
        said, first. [] while its text or GitHub could not be read."""
        own = ref_of(project, row)
        told, why = self.triage_told(line), claim["why"].rstrip(".")
        if not self.proof_holds(project, row, claim):
            return []
        if claim.get("repo"):
            return [trackers.update(row["id"], project["id"], told, f"Done already in {claim['repo']}#{claim['number']}, which is merged. {name}: {why}. "
                                    "Reopen this if something of it is still missing.", [], "group:completed", ghost=ghost, lane="none", if_unchanged=self.as_read(row))]
        if not isinstance(row.get("description_html"), str):
            return []
        stays_in, stays = self.ticket_named(claim["ref"])
        said = groom_mod.parse_text(str(row.get("name") or ""), row["description_html"], self.lab_repos()).get("plain") or ""
        more = f" The rest is on {own}." if len(said) > MAX_SAID else ""
        return [trackers.update(stays["id"], stays_in["id"], f"copy/{row['id']}",
                                f"{own} was a copy of this and is closed; the work goes on here."
                                + (" A person asked for it, so this carries their ask." if claim["asked"] else "")
                                + f" {name}: {why}.\n\nWhat {own} said, so nothing is lost: \"{row.get('name')}\"\n\n{said[:MAX_SAID]}{more}", ghost=ghost),
                trackers.update(row["id"], project["id"], told, f"A copy of {claim['ref']}, which stays open and now has what this one said. {name}: {why}.",
                                [], "group:cancelled", ghost=ghost, lane="none", if_unchanged=self.as_read(row))]
