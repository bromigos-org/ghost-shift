"""Personal names out of free text before the store keeps it (docs/pages.md,
"Names are not kept").

A title written from speech is the easiest way for a customer's name to enter
the lab, so every free text Pages keeps passes through here before it is
stored: item titles, notes, checklist lines, decisions, widget titles and
hints, page titles, and what people type. It takes out what looks like a
person, and puts plain words in its place:

- a given name, with the capitalised word after it ("Sarah Lopez");
- a titled name ("Ms Rivera", "Dr. Okafor");
- an email address, a phone number (ten digits or more, or one starting
  with "+"), an @handle.

The company's own people (their names in its trackers), its ghosts, VECTOR
and the names an owner marked as the company's own stay. So do the
business's own names (`own_names`: its products, plans and features, as
business.yml lists them): each is kept whole wherever it stands ("Studio
Max" stays, though "Max" alone is a given name), and a capitalised word right
after the first words of one is never read as a person ("Studio Mid" when
"Studio Max" is listed). Words of an own name are kept as that name only:
"Max" elsewhere is screened as ever. A ghost is written by its job and its
character name with a middle dot between ("Builder · Max", "Writer ·
Paige"; agents ghosts/cast.json): the word right after one of the cast's
jobs and that dot is the ghost's name and stays, whatever name a company
gave its ghost; "Max" anywhere else is screened as ever. A given name that
is also a common word ("Will", "Mark", "Grant", "Hope") is taken only when it
is capitalised in the middle of a sentence, or a known surname follows it.

What it does not catch: a surname on its own, or a name written all in
lowercase. It is the store's line, not the only one: VECTOR is told to write
roles ("the customer"), never names.

Nothing is screened silently. Each call collects what it took out (`taken`)
for the writer's answer; that list is said back once and never kept.

The name lists are the U.S. Census Bureau's 1990 name files (public domain),
in screen_names.txt.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re

TAKEN = {
    "name": "[name taken out]",
    "email": "[email taken out]",
    "phone": "[phone number taken out]",
    "handle": "[handle taken out]",
}
WHY = "customers' names are not kept here"
# Each marker, as the pages renderer finds it in stored text.
MARKERS = tuple(TAKEN.values())

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(path: str) -> tuple:
    given, surname, part = set(), set(), None
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line in ("[given]", "[surname]"):
                part = given if line == "[given]" else surname
                continue
            if part is not None:
                part.add(line)
    return frozenset(given), frozenset(surname)


GIVEN, SURNAMES = _load(os.path.join(HERE, "screen_names.txt"))

# The cast (agents ghosts/cast.json; the store's image has it beside this file
# as ghosts-cast.json, as sessions.py reads it): each ghost is shown as
# "Job · Name". Only the jobs are read here, so a company that renames its
# Builder (ghosts.yml) keeps "Builder · Maxine" too.
CAST_FILES = (os.path.join(HERE, "ghosts-cast.json"), os.path.join(os.path.dirname(HERE), "ghosts", "cast.json"))
DOT = "·"


@functools.lru_cache(maxsize=4)
def _jobs(paths=CAST_FILES) -> frozenset:
    """The cast's jobs, read once. With no cast to read, none: every
    character name is screened as any other given name, and the log says so."""
    for path in paths:
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        jobs = set()
        for entry in (data.get("ghosts") or []) if isinstance(data, dict) else []:
            if not isinstance(entry, dict):
                continue
            job = entry.get("job")
            display = entry.get("display")
            if not isinstance(job, str) and isinstance(display, str) and DOT in display:
                job = display.split(DOT, 1)[0]
            if isinstance(job, str) and WORD_RE.fullmatch(job.replace(" ", "")):
                jobs.add(" ".join(job.split()))
        return frozenset(jobs)
    logging.getLogger(__name__).warning("name screen: no cast in %s, so ghosts' names (Builder · Max) are screened too", ", ".join(paths))
    return frozenset()

# Never a person here, even capitalised mid-sentence: months, days, seasons,
# places, companies and products whose names are also given names, and
# words of a product's name ("Oh My OpenAgent": "my" is a pronoun before a
# capitalised word, never a given name with its surname).
NEVER = frozenset("""
january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday
spring summer autumn fall winter easter christmas
china india asia africa america europe geneva florence paris georgia virginia carolina dallas houston phoenix
austin denver sierra savanna orlando lancaster
meta ruby claude alexa siri chase mercedes tesla vector ghost
my oh
""".split())

# Given names that are also common English words: a person only when
# capitalised mid-sentence, or when a known surname follows.
WORDS = frozenset("""
an in so see man many long young golden noble royal major junior king queen prince princess lady miss
art bill mark will grant hope faith joy grace glory love mercy charity patience honey candy rose page lane
angle brain chance crystal diamond dot echo era else genesis german glen guy jack jade jewel karma lean
liberty lore manual maple marine marry merry alpha omega delta nova sage sterling temple trinity velvet ward
walker sun son song star sparkle sunny tiny windy willow viva van victor ray rich sandy rusty stormy misty
dusty holly ivy ginger olive violet scarlet amber coral hazel heather fern flora forest iris jasmine lily
magnolia pansy daisy rosemary pearl penny sunshine golden destiny harmony precious royal noble major earnest
cliff clay buck bud brook bell bee angel
summer autumn winter spring august june april may
""".split())

HONORIFIC_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Mx|Dr|Miss|Mister|Madam|Sir|Dame)\.?\s+([A-Z][A-Za-z'’-]+)(?:\s+[A-Z][A-Za-z'’-]+)?")
EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")
PHONE_RE = re.compile(r"(?<![\w+])\+?\(?\d[\d\s().-]{6,20}\d(?![\w])")
HANDLE_RE = re.compile(r"(?<![\w@./])@([A-Za-z][A-Za-z0-9_.]{1,29})(?<!\.)")
# A whole word: a name is never the tail of a longer word, so a brand written
# in camel case ("LinkedIn", "SambaNova") is one word, never "In" or "Nova";
# a surname with an inner capital ("McDonald") is read whole too.
TOKEN_RE = re.compile(r"(?<![A-Za-z])[A-Z][a-z]+(?:[A-Z][a-z]+)*(?:['’-][A-Z]?[a-z]+)*(?:['’]s)?(?![A-Za-z])")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]*")
TAG_RE = re.compile(r"(<[^>]*>)")
# What may come before the first word of a sentence or a line, a Markdown
# list item ("- ", "+ ") and heading ("## ") included: each starts a sentence.
_START_RE = re.compile(r"(?:^|[.!?:;\n•*–—\"“(\[]|\d[.)]|(?:^|\n)[ \t]*(?:[-+]|#{1,6}))\s*$")


def _base(token: str) -> str:
    word = token.lower()
    for tail in ("'s", "’s"):
        if word.endswith(tail):
            word = word[:-2]
    return word


def _title_case(line: str) -> bool:
    words = [w for w in WORD_RE.findall(line) if len(w) > 3]
    return len(words) >= 3 and sum(w[0].isupper() for w in words) * 10 >= len(words) * 6


class Screen:
    """One writer's text, screened. Call it on each free text; `taken` is
    what it took out, in order, for the writer's answer."""

    def __init__(self, allowed=(), own=(), jobs=None):
        self.allowed = frozenset(w.lower() for name in allowed for w in WORD_RE.findall(name or "")) | {"vector"}
        self.taken: list = []
        # The business's own names (products, plans, features): each kept
        # whole, longest first; and the words that start one of several
        # words ("studio" of "Studio Max"), after which a capitalised word
        # is the name's, never a person's.
        names = sorted({" ".join(n.split()) for n in own if isinstance(n, str) and n.strip()}, key=len, reverse=True)
        self.own = re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(r"\s+".join(map(re.escape, n.split())) for n in names) + r")(?![A-Za-z0-9])",
                              re.I) if names else None
        # As the business spells them: "Studio" starts "Studio Max", "studio" does not.
        self.own_prefixes = frozenset(" ".join(WORD_RE.findall(n)[:k]) for n in names for k in range(1, len(WORD_RE.findall(n))))
        # The cast's jobs (None: as ghosts/cast.json lists them): a word right
        # after "<job> · " is that ghost's name ("Builder · Max").
        jobs = sorted(_jobs() if jobs is None else {" ".join(j.split()) for j in jobs if isinstance(j, str) and j.strip()}, key=len, reverse=True)
        self.ghost_job = re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(r"[ \t]+".join(map(re.escape, j.split())) for j in jobs) + r")[ \t]*"
                                    + DOT + r"[ \t]*$") if jobs else None
        self.ghost_job_ahead = re.compile(r"(?:" + "|".join(r"[ \t]+".join(map(re.escape, j.split())) for j in jobs) + r")[ \t]*" + DOT) if jobs else None

    def __call__(self, text: str) -> str:
        return self.text(text)

    def html(self, markup: str) -> str:
        """Only the text between tags; the tags themselves are left to the renderer's own rules."""
        return "".join(part if TAG_RE.fullmatch(part) else self.text(part) for part in TAG_RE.split(markup))

    def _take(self, what: str, word: str) -> str:
        self.taken.append({"what": what, "word": word[:80]})
        return TAKEN[what]

    def text(self, text: str) -> str:
        if not text:
            return text
        text = EMAIL_RE.sub(lambda m: m.group(0) if m.group(0).lower() in self.allowed else self._take("email", m.group(0)), text)
        text = PHONE_RE.sub(self._phone, text)
        text = HANDLE_RE.sub(lambda m: m.group(0) if m.group(1).lower() in self.allowed else self._take("handle", m.group(0)), text)
        text = HONORIFIC_RE.sub(lambda m: m.group(0) if _base(m.group(1)) in self.allowed else self._take("name", m.group(0)), text)
        return "\n".join(self._names(line) for line in text.split("\n"))

    def _phone(self, m) -> str:
        found = m.group(0)
        digits = sum(c.isdigit() for c in found)
        # A figure, a date or a range is not a phone number: ten digits or
        # more in groups, or a "+" and eight or more.
        if (digits >= 10 and re.search(r"[\s().-]", found) and not re.fullmatch(r"[\d,.\s]+", found)) or (found.startswith("+") and digits >= 8):
            return self._take("phone", found)
        return found

    def _kept(self, line: str) -> list:
        """The spans of the business's own names in a line."""
        return [m.span() for m in self.own.finditer(line)] if self.own is not None else []

    def _after_own(self, line: str, start: int) -> bool:
        """Does a word starting at `start` follow the first words of one of
        the business's own names ("Studio" of "Studio Max")?"""
        if not self.own_prefixes:
            return False
        before = WORD_RE.findall(line[max(0, start - 120):start])
        if not before or not re.search(r"[A-Za-z'’-][ \t]+$", line[:start]):
            return False
        return any(" ".join(before[-k:]) in self.own_prefixes for k in range(1, min(len(before), 6) + 1))

    def _ghost_name(self, line: str, start: int) -> bool:
        """Does a word starting at `start` follow one of the cast's jobs and
        a middle dot ("Builder · " of "Builder · Max")?"""
        # The look-behind still sees what is before `pos`: "DevOps · Max" is not "Ops · Max".
        return self.ghost_job is not None and self.ghost_job.search(line, max(0, start - 60), start) is not None

    def _ghost_job_at(self, line: str, start: int) -> bool:
        """Does one of the cast's jobs and a middle dot start at `start` ("Lead · ")?"""
        return self.ghost_job_ahead is not None and self.ghost_job_ahead.match(line, start) is not None

    def _names(self, line: str) -> str:
        titled = _title_case(line)
        out, last, tokens = [], 0, list(TOKEN_RE.finditer(line))
        kept = self._kept(line)
        skip = set()
        for i, m in enumerate(tokens):
            if i in skip:
                continue
            base = _base(m.group(0))
            if base in self.allowed or base in NEVER or base not in GIVEN:
                continue
            if any(a <= m.start() < b for a, b in kept) or self._after_own(line, m.start()):
                continue
            nxt = tokens[i + 1] if i + 1 < len(tokens) and line[m.end():tokens[i + 1].start()] == " " else None
            next_base = _base(nxt.group(0)) if nxt else None
            surname = (nxt is not None and next_base not in NEVER and next_base not in self.allowed and (next_base in SURNAMES or next_base not in WORDS)
                       and not any(a <= nxt.start() < b for a, b in kept))
            # A ghost's name is one word: with a surname after it, by the same reading as anywhere
            # else ("Builder · Jennifer Walsh", "Builder · Jennifer Zyzzkowski"), it is a person's full
            # name and is screened as any other; the next ghost ("Ops · Otto Lead · VECTOR") is never its surname.
            if self._ghost_name(line, m.start()) and not (surname and not self._ghost_job_at(line, nxt.start())):
                continue
            if base in WORDS:
                if titled and not (nxt is not None and next_base in SURNAMES and next_base not in WORDS):
                    continue
                at_start = bool(_START_RE.search(line[:m.start()]))
                if at_start and not (nxt is not None and next_base in SURNAMES and next_base not in WORDS):
                    continue
            end = m.end()
            if surname:
                end = nxt.end()
                skip.add(i + 1)
            out.append(line[last:m.start()])
            out.append(self._take("name", line[m.start():end]))
            last = end
        out.append(line[last:])
        return "".join(out)


def allowed_names(tenant, ghost_names=(), extra=()) -> tuple:
    """The names a company keeps: its people's names in its trackers, its
    own name, its ghosts, and what an owner allowed."""
    names = [tenant.name or "", tenant.slug or ""]
    for _sub, own in getattr(tenant, "tracker_names", ()) or ():
        names.extend(own)
    return tuple(names) + tuple(ghost_names) + tuple(extra)
