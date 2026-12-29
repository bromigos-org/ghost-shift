"""The existing tests of a ticket nobody of the company wrote (docs/security.md,
"The tests of a ticket the system filed").

business.yml `existing_tests: judged` lets a ticket's "Done when" open the
existing tests to its run. It counted only for a text whose writers are all
members (agentlib/trackers.py `vouched`): 2 of the 1,549 tickets filed from
15 to 24 December 2026. The others are written by the system's own jobs.

For those the "Done when" counts too, and these rules come with it:

  * The system filed the ticket: its line in the tracker's ledger counts, and
    nobody but the bot ever edited the issue (agentlib/task.py `read`).
  * Only the field the system's own templates write, or VECTOR's narrowed
    "Done when" from the Unstick ledger. A ticket's text can quote a mail, a
    page, a comment or a run's log; words in such a quote are never the
    field (`field`).
  * What VECTOR filed itself is no template: code put its fields one after
    the other (`_OWN`). That shape counts only with the ledger line's own word
    that VECTOR filed the item and no other account ever wrote its text
    (trackers.py `own_line`), since anyone can write the same words.
  * The owner's listed tests stay shut whatever the text says, and its
    `agent-may-edit:` lines never count (agentlib/ownertests.py).
  * An edit that leaves a file with fewer tests, assertions or cases, or with
    more skipped, needs the second reviewer too (`compare`), in the run and in
    each later review of its pull request. Without a reviewer it waits.
"""

from __future__ import annotations

import ast
import re
from collections import Counter

from . import groom, protected, ticketstyle, triage

PREFIX = "filed:"          # before `<kind>:<item>` in what one job of a run hands the next (scripts/work.py `vouched_for`)
MAX_REMOVED = 40           # removed assertions shown to the test reviewer for one file; the rest by their number
MAX_SHOWN = 300
FACT = ("{n} existing test file(s) have fewer tests, assertions or cases than before, or more skips, or can't be counted, in a ticket the system filed. "
        "So a second reviewer must also approve.")

# The system's templates, on one line: a ticket the lead gave more structure keeps the text it was filed with in one.
_ANY = re.compile(r"(?:#{1,4} done when\b|\bdone when:)(?:\*\*)? ?", re.I)
_LABEL = r"(?:- )?(?:\*\*)?"
_DETAILS = rf"{ticketstyle.DETAILS_HEADING} {_LABEL}"
_KEY = re.escape(ticketstyle.FOOTER) + r"\S"
_SHAPES = (
    # ticketstyle.py `document`
    re.compile(rf"{_DETAILS}(?:Files|Evidence):.*? {_LABEL}Done when:(?:\*\*)?(?P<done>.*?) {_LABEL}(?:Starting point|Not in scope|Kind):.*? {_KEY}"),
    # schedroute.py `text`
    re.compile(rf"#{{2,3}} Repository \S.*? #{{2,3}} Done when(?P<done> .*?) #{{2,3}} {ticketstyle.DETAILS_HEADING} .*? {_KEY}"),
    # splitparts.py `items`: the part's own text, before the ticket it is a part of
    re.compile(rf"\bA part of [A-Z][A-Z0-9]*-[0-9]+ \(\".*? {_DETAILS}Repository: \S+ {_LABEL}Done when:(?P<done>.*?)(?: {_KEY}.*)?$"),
)
# How a filed text begins: whose it is (triage.py `lane_section`), where it says that, then the template's first heading.
_BEGINS = re.compile(rf"(?:#{{2,3}} )?(?:For the lead (?:{re.escape(triage.lane_section(triage.LEAD, '')['text'])}|Not the owner's to decide: [^.]{{1,200}}\."
                     rf" The lead reads it, and says yes or no\.) (?:#{{2,3}} )?|Queued Nobody needs to decide anything\. [^.]{{1,150}}\. (?:#{{2,3}} )?)?"
                     rf"{ticketstyle.HEADINGS['what']}:? ")
_BY_CODE = re.compile(rf"#{{2,3}} {ticketstyle.HEADINGS['who']} The scheduled job \"Shift doctor\"\. #{{2,3}} Repository \S")
_NEXT = re.compile(r" #{1,4} ")
# The fields of what VECTOR files itself, in the order code writes them, and the code's own end.
_FROM = r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9} \("
_OWN = (
    # `file_ticket` (broker/seatwrites.py `_file`) and `propose_ticket` (lead/channelasks.py `body`, the planner's `lead_ticket`)
    re.compile(r"Why: .*? Done when: (?P<done>.*?)(?: Size: (?:small|medium|large))? (?:Filed directly by VECTOR \(the coordinator's seat\)\."
               r"|Proposed in a company channel; filed by the lead as a proposal: nothing starts on it until it is accepted \(request [0-9a-f]{8}\)\."
               r"(?: On the (?:lead|coordinator)'s lane: .*)?)(?: Key: \S+)?"),
    # unstickplan.py `replacement`, and the follow-up of a move
    re.compile(rf".*? Done when: (?P<done>.*?) (?:Re-filed by VECTOR from|A follow-up VECTOR filed from) {_FROM}.*"),
)
# groom.py `public_body`: code's last part, up to what code wrote after the field.
_PUBLIC = re.compile(r".* ### Done when (?P<done>.*?)(?: Size: (?:small|medium|large))?"
                     r"(?: (?:Filed directly by VECTOR|Proposed in a company channel;|Re-filed by VECTOR from|A follow-up VECTOR filed from) .*)?")
_WHOLE = re.compile(rf" (?:- )?(?:{re.escape(groom.WHOLE)}|{re.escape(groom.LEFT)}|Said about it since): ")


def own_field(filed: str) -> str:
    """The "Done when" of an item VECTOR filed itself, or ''. A text with a second one has none: the other may be a quote's,
    and nobody can say which is VECTOR's."""
    found = next((match for shape in _OWN if (match := shape.fullmatch(filed))), None)
    return found["done"].strip()[:protected.MAX_DONE_WHEN_CHARS] if found and len(_ANY.findall(filed)) == 1 else ""


def field(body: str, own: bool = False) -> str:
    """The "Done when" one of the system's templates wrote into this ticket, or ''. The filed text must be that template
    from its first heading to its key, so a template quoted in somebody's own words is none. `own`: the ledger line says VECTOR
    filed the item itself, so its shape is `_OWN`'s, or the public issue the lead wrote from it.
    And every other "Done when" field of the ticket must say the same (or be a cut copy of it): with two that differ nobody
    can say which is the system's, so none counts."""
    text = " ".join(str(body or "").split("\n---\nFiled for a ghost from ", 1)[0].split())
    head, lead, filed = text.partition("The item as it was filed: ")
    if not lead:
        filed = text
    elif not _BEGINS.match(head) or ticketstyle.DETAILS_HEADING not in head:
        return ""                # not the structure the lead puts around an item (groom.py `restructure`)
    filed = filed.split(" What its hand-off card adds: ", 1)[0]
    if own:
        public = None if lead else _PUBLIC.fullmatch(text) if _BEGINS.match(text) else None
        return public["done"].strip()[:protected.MAX_DONE_WHEN_CHARS] if public else own_field(filed)
    part = _SHAPES[2].search(_WHOLE.split(filed, maxsplit=1)[0])
    if part:                     # what follows is the whole ticket's words, with a "Done when" of its own
        text = filed = _WHOLE.split(filed, maxsplit=1)[0]
    if not _BEGINS.match(filed) or not part and (filed.count(ticketstyle.FOOTER) != 1 or not re.search(rf"{_KEY}*$", filed)):
        return ""
    found = part or _SHAPES[0].search(filed) or _SHAPES[1].search(filed)
    done = found["done"].strip().split(" --- ", 1)[0] if found else ""
    if not done:
        return ""
    details = filed.split(ticketstyle.DETAILS_HEADING, 1)[1].rsplit(f" {ticketstyle.FOOTER}", 1)[0]
    if _SHAPES[1].search(filed) and _ANY.search(details) and not (_BY_CODE.search(filed) and details.split(" --- ", 1)[0].endswith(f" {done}")):
        # The template takes it from the job's text. Code writes the doctor's, with its own "Done when" last: one with more
        # after it may stand in what the doctor quotes. A model writes the other jobs', where a quote can't be told from it.
        return ""
    for match in _ANY.finditer(text):
        said = text[match.end():]
        if not said.startswith(done):
            said = _NEXT.split(said, maxsplit=1)[0].rstrip(" .\u2026")
            if len(said) < 20 or not done.startswith(said):
                return ""
    return done[:protected.MAX_DONE_WHEN_CHARS]


# ------------------------------------------------- does an edit leave a test file with less?

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_CHECK = re.compile(r"assert\w*|fail(?:If|Unless)\w*|expect\w*", re.I)
_SKIP = re.compile(r"skip\w*|xfail|expectedFailure|SkipTest", re.I)


def _name(node) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _says_something(call: ast.Call) -> bool:
    """An assertion about constants alone holds whatever the code does."""
    return any(not isinstance(node, (ast.Constant, ast.expr_context, ast.UnaryOp, ast.unaryop, ast.Tuple, ast.List))
               for part in [*call.args, *(word.value for word in call.keywords)] for node in ast.walk(part))


def _cases(node) -> list:
    """The cases a loop with an assertion in it goes through, where they are written out: a list, or a dict's items."""
    if not isinstance(node, ast.For) or not any(isinstance(n, ast.Assert) or isinstance(n, ast.Call) and _CHECK.fullmatch(_name(n.func))
                                                for part in node.body for n in ast.walk(part)):
        return []
    over = node.iter
    if isinstance(over, ast.Call) and isinstance(over.func, ast.Attribute) and over.func.attr == "items" and not over.args:
        over = over.func.value
    if isinstance(over, ast.Dict):
        return [f"{ast.unparse(key) if key else '**'}: {ast.unparse(value)}" for key, value in zip(over.keys, over.values)]
    return [ast.unparse(one) for one in over.elts] if isinstance(over, (ast.Tuple, ast.List, ast.Set)) else []


def count(text: str) -> tuple[Counter, Counter, Counter, int]:
    """(its tests by name, its assertions and the cases they go through, each by where it stands and what it says, its
    skips) of a Python file, read from its syntax tree. Of two definitions with one name only the last runs, so only that one
    counts. Raises what `ast.parse` does."""
    tests, checks, cases, skips = Counter(), Counter(), Counter(), 0

    def last(body: list) -> list:
        names = {node.name: node for node in body if isinstance(node, (*_DEFS, ast.ClassDef))}
        return [node for node in body if not isinstance(node, (*_DEFS, ast.ClassDef)) or names[node.name] is node]

    def take(node, where: str) -> None:
        nonlocal skips
        if isinstance(node, (*_DEFS, ast.ClassDef)):
            where = f"{where}.{node.name}" if where else node.name
            if isinstance(node, _DEFS) and node.name.startswith("test"):
                tests[where] += 1
        if isinstance(node, ast.Assert) and not isinstance(node.test, ast.Constant):
            checks[(where, ast.unparse(node.test))] += 1
        elif isinstance(node, ast.Call) and _CHECK.fullmatch(_name(node.func)) and _says_something(node):
            checks[(where, ast.unparse(node))] += 1
        cases.update((where, f"the case {case}") for case in _cases(node))
        if isinstance(node, (ast.Attribute, ast.Name)) and _SKIP.fullmatch(_name(node)):
            skips += 1
        for name, value in ast.iter_fields(node):
            parts = value if isinstance(value, list) else [value]
            for part in last(parts) if name == "body" and parts and all(isinstance(p, ast.stmt) for p in parts) else parts:
                if isinstance(part, ast.AST):
                    take(part, where)
    take(ast.parse(text), "")
    return tests, checks, cases, skips


def compare(path: str, before: str | None, after: str | None) -> dict:
    """What an edit of an existing test file takes out of it: {path, removed: its assertions that are gone or say something
    else now, less: why it needs the second reviewer, or ''}. A file that is no Python, or can't be read, can't be counted:
    it needs one."""
    try:
        if not path.endswith(".py") or before is None or after is None:
            raise ValueError
        (old_tests, old_checks, old_cases, old_skips), (tests, checks, cases, skips) = count(before), count(after)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {"path": path, "removed": [], "less": "its tests can't be counted"}
    # Where an assertion stands is not asked: one that only moved, or whose test was renamed, is still there.
    said, now = Counter(), Counter(text for _, text in (checks + cases).elements())
    removed = []
    for (where, text), times in (old_checks + old_cases).items():
        for _ in range(times):
            said[text] += 1
            if said[text] > now[text]:
                removed.append(f"{where or 'the file'}: {text}"[:MAX_SHOWN])
    less = [f"{was} {what} before, {there} now" for what, was, there in (("tests", old_tests.total(), tests.total()), ("assertions", old_checks.total(), checks.total()),
                                                                   ("cases", old_cases.total(), cases.total()))
            if there < was] + ([f"{old_skips} skips before, {skips} now"] if skips > old_skips else [])
    return {"path": path, "removed": removed, "less": "; ".join(less)}


def words(compared: list) -> str:
    """The removed assertions, for the test reviewer (agentlib/testreview.py `build`), or ''."""
    out = []
    for one in compared:
        if one["removed"] or one["less"]:
            out.append(protected.show_path(one["path"]) + (f" ({one['less']})" if one["less"] else ""))
            out += [f"- {line}" for line in one["removed"][:MAX_REMOVED]]
            if len(one["removed"]) > MAX_REMOVED:
                out.append(f"- and {len(one['removed']) - MAX_REMOVED} more")
    return "\n".join(out)
