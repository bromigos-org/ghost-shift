"""Does what a ticket was filed for still stand? And may VECTOR close a ticket with nothing in its place?
(docs/lead.md, "Moving stopped work on"; docs/shift-doctor.md, "Closed while it is still found")

2026-12-19: a lab helper crash-looped for 80 hours. Its alerts fired, the doctor filed two tickets and a ghost
wrote down the line and its fix. VECTOR then dropped one as "likely resolved itself" and the other's follow-up as
"held by those follow-ups"; nothing had checked either. Code checks both now:

  finding_stands  True while the doctor still finds it, or its check has not passed CLOSE_AFTER_PASSES times since,
                  or the event bus says its incident is open; False once that is over, and for a ticket neither filed;
                  None when this tick cannot say
  drop_problem    why a drop with nothing in its place is refused: what it was filed for still stands, or its reason is
                  that the work is done or held elsewhere and no ticket or pull request it names shows that
  never_dropped   why a stopped ticket is never dropped at all, whatever the reason: the owner asked for it or opened
                  it again, or its work is finished and approved

A mixin of the planner's `_Planner`: it reads what the tick loaded (the doctors' states, the bus's open incidents) and,
for a ticket VECTOR filed again or a reference in a reason, the issue it names, once a tick. Standard library only.
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import markers, schedroute, unstick, workorder
from .github import GitHubError

# A doctor's state older than this says nothing about now: one that runs every hour, and one that runs a few times a day.
STATE_FRESH, STATE_FRESH_DAILY = timedelta(hours=3), timedelta(hours=26)
ASKED = "the owner or another person asked for it"      # why a drop is refused (`never_dropped`)
SOURCES = 5                       # findings a ticket that says not which it was filed for hands on
REFS = 3                          # references of one reason that are read
CARD_READS = 8                    # originals of tickets filed again that a tick reads for the cards it offers
FINDING_RE = re.compile(r"\bfinding/[0-9a-f]{16}/20[0-9]{6}\b")
# The line that says what a ticket was filed for. A key elsewhere in the text is only talked of.
SOURCE_RE = re.compile(r"(?m)^(?:<sub>)?(?:For the system: key|Key:|What it was first filed for is still checked:) `?(finding/[0-9a-f]{16}/20[0-9]{6}|ghost/[0-9]{1,15}/event/[1-9])\b")
# The last line of a ticket a scheduled job filed on GitHub alone (scripts/schedule.py `file`): it has no key.
JOB_RE = re.compile(r'(?m)^Filed by the scheduled job "([^"\n]{1,200})" \(')
_FOUND_BY_RE = re.compile(r'\bThe scheduled job "([^"\n]{1,200})" found it\b')
_REST_RE = re.compile(r"\b(?:The rest of|A follow-up VECTOR filed from) ([A-Za-z0-9._-]{1,100})#([0-9]{1,9})\b")
_HOME_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})")
_AGAIN_KEY = re.compile(r"\Aunstick/([A-Za-z0-9._-]{1,100})/([1-9][0-9]{0,8})(?:/follow[0-9]{0,4})?\Z")
# A reason that is a claim about the world, not a decision: it is over, or another holds it.
CLAIM_RE = re.compile(r"\b(?:resolved|cleared|recovered|transient|stale|no longer|gone|went away|fixed|already|done|completed|landed|merged|duplicates?|"
                      r"superseded|(?:held|owned|covered|handled|tracked|taken|carried) (?:by|in|on)|follow-?ups?|no work (?:is left|remains|left)|"
                      r"another (?:ticket|item|pull request)|elsewhere)\b", re.I)
_REF_RE = re.compile(r"(?<![\w./#-])(?:([A-Za-z0-9][A-Za-z0-9-]{0,38})/)?([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})\b|\b([A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,8})\b")


def sources(text) -> list:
    """The findings and alerts this ticket was filed for: those its own lines name, the last line first. With no such
    line, every finding its text names, as one of them may be it; not when it says which ticket it was filed again from."""
    text = str(text or "")
    said = list(dict.fromkeys(reversed(SOURCE_RE.findall(text))))
    return said if said or unstick.REFILED_RE.search(text) or _REST_RE.search(text) else list(dict.fromkeys(FINDING_RE.findall(text)))


def source_line(text) -> str:
    """The lines a ticket filed from another carries on: the doctor's finding or the bus's alert the first was for, and
    the job that found it (only that one can say it is gone, `not_found`), or ''."""
    text = str(text or "")
    keys, by = sources(text)[:SOURCES], JOB_RE.search(text) or _FOUND_BY_RE.search(text)
    return "".join(f"\n\nWhat it was first filed for is still checked: {key}" for key in keys) + (
        f'\n\nThe scheduled job "{by.group(1)}" found it first.' if keys and by else "")


class StillFound:
    def doctor_reading(self) -> dict | None:
        """{fingerprint: {key, word: "found" | "passing", severity, check}} of the doctors' fresh states: still found, or gone
        with its check not yet passed often enough to close its ticket. A ticket on GitHub alone, with no key in its text,
        is under its own name (`repo#7`). None when no fresh state was read this tick."""
        if "_doctor_read" not in self.__dict__:
            from . import doctor as checks
            read, self._doctors_fresh = None, set()
            for schedule in self.schedule_list:
                if getattr(schedule, "kind", "digest") != "doctor":
                    continue
                for issue in (getattr(self, "state_titles", None) or {}).get(schedule.name, []):
                    state = checks.read_state(str(issue.get("body") or ""))
                    at = _time(state.get("updated_at"))
                    if not isinstance(state.get("findings"), dict) or at is None or self.now - at > (STATE_FRESH if getattr(schedule, "hourly", True) else STATE_FRESH_DAILY):
                        continue
                    self._doctors_fresh.add(schedule.name)
                    read = {} if read is None else read
                    clearing = state.get("clearing") if isinstance(state.get("clearing"), dict) else {}
                    for word, entries in (("passing", clearing), ("found", state["findings"])):
                        for entry in entries.values():
                            key = str((entry or {}).get("ticket") or "").removeprefix("tracker:") if isinstance(entry, dict) else ""
                            fp = schedroute.fp_of(key)
                            if not fp and (at_home := _HOME_RE.fullmatch(key)) and at_home.group(1).lower() == str(self.org).lower():
                                fp = f"{at_home.group(2)}#{at_home.group(3)}"
                            if fp and entry.get("check") not in checks.NOTICES and not (word == "passing" and _count(entry.get("passes")) >= checks.CLOSE_AFTER_PASSES):
                                read[fp] = {"key": key, "word": word, "severity": str(entry.get("severity") or ""), "check": str(entry.get("check") or "")}
            self._doctor_read = read
        return self._doctor_read

    def not_found(self, text: str) -> bool | None:
        """What it means that no fresh state holds a ticket's finding: False, it is gone, when the doctor that filed it
        has a fresh one (a ticket that names none: every doctor); None else. A job that is no doctor keeps no state."""
        doctors = {s.name for s in self.schedule_list if getattr(s, "kind", "digest") == "doctor"}
        by = JOB_RE.search(text) or _FOUND_BY_RE.search(text)
        if self.no_doctors(text):
            return False
        need = {by.group(1)} if by else doctors
        return False if self.doctor_reading() is not None and need and need <= self._doctors_fresh else None

    def no_doctors(self, text: str) -> bool:
        """Did a job that is no doctor file it? Then nothing checks again whether it is still there."""
        by = JOB_RE.search(text) or _FOUND_BY_RE.search(text)
        return bool(by) and any(s.name == by.group(1) and getattr(s, "kind", "digest") != "doctor" for s in self.schedule_list)

    def finding_stands(self, key, title="", text="", most: int = 0) -> bool | None:
        """Is what this ticket was filed for still there? See the module's text. Never raises. `most`: no original is
        read once the tick has read so many (None then, when only that would say)."""
        key, text = str(key or ""), str(text or "")
        for _ in range(3):                  # a ticket filed again from one filed again
            if key and key in (self.doctor_reading() or {}):
                return True                 # a doctor's ticket on GitHub alone, by its name
            named = [key] if workorder.from_bus(key) or schedroute.IDENTITY_RE.fullmatch(key) else sources(text)
            if named:
                said = [self._open_now(each, text) for each in named]
                return True if True in said else None if None in said else False
            if JOB_RE.search(text) and self.not_found(text) is None:
                return None                 # a job's ticket, and no fresh state says whether it still asks for it
            origin = _AGAIN_KEY.match(key) or unstick.REFILED_RE.search(text) or _REST_RE.search(text)
            if origin is None:
                return False
            if most and len(self.__dict__.get("_named_issues") or {}) >= most:
                return None
            issue = self.named_issue(origin.group(1), int(origin.group(2)))
            if issue is None:
                return None
            key, text = f"{origin.group(1)}#{origin.group(2)}", str(issue.get("body") or "")
        return None

    def _open_now(self, source: str, text: str) -> bool | None:
        """Is this one finding or alert still there? None when what would say so was not read."""
        if workorder.from_bus(source):
            listed = (getattr(self, "event_in", None) or {}).get("open")
            return source in listed if isinstance(listed, list) else None
        return True if schedroute.fp_of(source) in (self.doctor_reading() or {}) else self.not_found(text)

    def named_issue(self, repo: str, number: int) -> dict | None:
        """An issue or pull request another names, read once a tick; None when it cannot be read."""
        kept = self.__dict__.setdefault("_named_issues", {})
        if (repo, number) not in kept:
            try:
                kept[(repo, number)] = self.gh.issue(self.org, repo, number)
            except GitHubError as error:
                kept[(repo, number)] = {} if error.status in (404, 410) else None      # gone: it says nothing
        return kept[(repo, number)] if isinstance(kept[(repo, number)], dict) else None

    def card_stands(self, card: dict) -> bool | None:
        """`finding_stands` for a stopped ticket's card."""
        item = (self.open_issues.get(card["repo"]) or {}).get(card["issue"]) or {}
        return self.finding_stands(card["card"], item.get("title"), item.get("body"))

    def never_dropped(self, repo: str, number: int, item: dict, reads: int = 0) -> str:
        """Why no drop may close this ticket, or '' (docs/lead.md, "What a drop never closes"). 2026-12-23: of 24 drops in
        ten hours two threw approved work away, as the lab lane had taken its label off, and two an ask of the owner's: the
        rule of 17 December was asked only of items on the lead's own list. `reads`: so many tickets that others were left
        over from are read this tick for offers; past that an offer says nothing, and the move itself is asked in full."""
        said = [e for e in self.review_lines or [] if e.repo == repo and e.issue == number and e.verdict != "unavailable" and e.error not in markers.PRE_GATE_ERRORS]
        if said and said[-1].verdict == "approve" and said[-1].risk == "low" and not said[-1].error:
            return f"its work is finished and approved (commit {said[-1].sha[:12]})"

        opened = self.owner_opened(repo, number, item)
        if opened:
            return opened

        def may_read() -> bool:
            self._kept_reads = self.__dict__.get("_kept_reads", 0) + 1
            return not reads or self._kept_reads <= reads
        return ASKED if self.origin_asked(repo, number, item=item, may_read=may_read) else ""

    def drop_problem(self, card: dict, fields: dict) -> str:
        """Why this drop is refused, or ''. One that names the ticket to go on with is taken when that ticket can be
        made (`replacement`), also for one filed again once while what it was filed for is still found; else that drop
        closes it for good, and is held to the same questions as one with nothing in its place."""
        item = (self.open_issues.get(card["repo"]) or {}).get(card["issue"]) or {}
        body = str(item.get("body") or "")
        stands = self.card_stands(card)
        if fields.get("title") and (stands is not False or not card.get("refiled")):
            if self.replacement(card, fields):
                return ""
            if stands is not False:
                return "nothing can be filed in its place now, and what it was filed for may still be there"
        if stands:
            return "what it was filed for is still found: narrow it to the fix, or name the ticket that goes on with it"
        if stands is None:
            return "whether what it was filed for is still there is not known now: narrow it, or drop it once the doctor has run"
        why = str(fields.get("why") or "")
        if not CLAIM_RE.search(why) or sources(body) and not self.no_doctors(body):
            return ""                       # a decision, or a finding its own check says is gone
        named = [m for m in _REF_RE.finditer(why) if (str(m.group(2)).lower(), m.group(3)) != (card["repo"].lower(), str(card["issue"]))][:REFS]
        if not named:
            return "it says the work is done or held elsewhere and names no pull request or ticket that shows it"
        said = [self._shows(card, item, m) for m in named]
        return "" if "" in said else said[0]

    def _shows(self, card: dict, item: dict, named) -> str:
        """'' when the named ticket or pull request shows that this ticket's work is done or held, else why not."""
        owner, repo, number, ref = named.groups()
        own = set(re.findall(r"\b[A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,8}\b", " ".join(re.findall(r"(?m)^(?:Plane|Linear) item: .*$", str(item.get("body") or "")))))
        if ref:
            row = next((r for p in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(p, dict)
                        for r in (p.get("backlog") or []) + (p.get("items") or [])
                        if isinstance(r, dict) and f"{p.get('identifier')}-{r.get('sequence_id')}" == ref), None)
            if row is None or ref in own:
                return f"{ref} is not another open item"
            mark = unstick.refile_key(card["repo"], card["issue"])
            about = str(row.get("key") or "") == mark or str(row.get("key") or "").startswith(f"{mark}/")
            return "" if about or schedroute.similar(str(row.get("name") or ""), str(item.get("title") or "")) else f"{ref} is not about this ticket"
        if owner and owner.lower() != str(self.org).lower():
            return f"{named.group(0)} is outside this company"
        other = self.named_issue(repo, int(number))
        if other is None:
            return f"{named.group(0)} could not be read"
        words = f"{other.get('title') or ''}\n{other.get('body') or ''}"
        about = (re.search(rf"(?<![\w./-])(?:{re.escape(str(self.org))}/)?{re.escape(card['repo'])}#{card['issue']}\b", words, re.I) or (repo.lower() == card["repo"].lower() and re.search(rf"(?<![\w#/])#{card['issue']}\b", words))
                 or any(re.search(rf"\b{re.escape(o)}\b", words) for o in own) or schedroute.similar(str(other.get("title") or ""), str(item.get("title") or "")))
        if not about:
            return f"{named.group(0)} is not about this ticket"
        pull = other.get("pull_request")
        if pull and other.get("state") == "open" and repo.lower() == card["repo"].lower() and (other.get("user") or {}).get("login") == self.cfg.bot_login \
                and re.search(rf"\bcloses #{card['issue']}\b", str(other.get("body") or ""), re.I):
            return f"{named.group(0)} is this ticket's own pull request, which the drop would close"
        if other.get("state") == "open" or (pull or {}).get("merged_at") or (not pull and other.get("state_reason") == "completed"):
            return ""
        return f"{named.group(0)} is closed without the work done"


def _count(value) -> int:
    """A number a state keeps, 0 when it is none."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _time(value):
    try:
        return markers.parse_time(value) if value else None
    except (TypeError, ValueError, AttributeError):
        return None
