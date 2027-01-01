"""Public wording a person reads before it goes live (docs/security.md, "A
promise, a price or a legal page"; business.yml `public_words`).

A website's repository goes live when a change merges, and the reviewer is a
model. On 2026-12-17 three pages merged that the coordinator was to read
first: what stays free, where labs are sold and what lenders are paid. Their
hold was a label someone had to remember, and it held nothing. So code
decides it here, from the change itself:

  * `waits`: a change that adds, changes or takes away a promise or a price
    on a page, or touches a legal or pricing page at all, is merged by a
    person. Asked by the planner and again just before every merge.
  * `ticket`: whether a ticket's title or text is such words, so that with
    `start: false` no ghost starts it.
  * `fixed`: the part of `waits` no reader may ever let through
    (agentlib/pagereview.py, which runs beside this and decides nothing yet).

Words and paths, matched, never understood, and only ever toward a person:
a false match costs one reading, a missed one is public. A changed file whose
text GitHub does not show counts as a match.

Standard library only."""

from __future__ import annotations

import re

from . import globs

__all__ = ["waits", "fixed", "kept", "pages", "said", "ticket", "PROMISE", "PRICE", "LEGAL"]

PRICE = re.compile(r"[$€£]\s?\d|\b\d[\d,.]*\s?(?:usd|dollars?|euros?|credits?|marks)\b|\b(?:per|a|each) (?:month|year|hour|day|seat|gb|tb)\b"
                   r"|/\s?(?:mo|month|yr|year|hr|hour)\b|\d\s?%\s?(?:off|discount|more|less)|\b(?:pric(?:e|es|ed|ing)|discounts?|refunds?|billed|paid|payouts?|fees?)\b", re.I)
PROMISE = re.compile(r"\b(?:never|always|forever|for life|lifetime|guarante\w+|(?-i:promis\w+|Promis(?:ed|ing|es)|Promise(?! ?[<.(;,)\]|]))|unlimited|free|at no cost|we will|we won['’]t|will (?:be|stay|keep|not|never)"
                     r"|no (?:licen[cs]e|cost|charge|catch|limit|ads|tracking|lock-?in)|only for now|cancel any ?time|your data (?:is|stays)|not even (?:we|us))\b", re.I)
# What no reading of a page may let through (`fixed`): a figure of money or a share, or a number beside a price's name.
FIGURE = re.compile(r"[$€£¥]\s?\{?\d|\b\d[\d,.]*\s?(?:usd|eur|dollars?|euros?|cents?|credits?|marks)\b|\b\d[\d,.]*\s?(?:%|percent\b)"
                    r"|\b(?:pric(?:e|es|ed|ing)|cost|monthly|yearly|annual|hourly|fee|discount|refund|payout)s?\w*[\"']?\s*[:=]\s*[\"']?-?\d", re.I)
# A size, no share: `style={{ width: "100%" }}`, `left: "4%"`.
_SIZE = re.compile(r"\bstyle=\{\{[^{}]*\}\}|\b(?:width|height|left|top|right|bottom|inset|gap|flex|offset|[xy])\b[\"']?\s*[:=]\s*[\"'{]*-?\d[\d.]*%", re.I)
LEGAL = re.compile(r"\b(?:terms of (?:service|use)|acceptable use|privacy polic(?:y|ies)|refund (?:policy|rule)|takedown|consent|licen[cs]e terms|legal)\b", re.I)
# A ticket's title or text, in any repository: surer words than a page's lines, since a ticket says "waited a day" and "never" of many plain things.
TICKET_PRICE = re.compile(r"[$€£]\s?\d+(?:[.,]\d+)*|\b\d[\d,.]*\s?(?:usd|dollars?|euros?)\b|\b(?:pric(?:e|es|ed|ing)|discounts?|refund (?:policy|rules?))\b", re.I)
TICKET_PROMISE = re.compile(r"\b(?:promis(?:e|es|ed|ing)|guarante\w+|stays? free|free (?:forever|for life)|for life|at no cost)\b", re.I)
# Not words a visitor reads: comments, imports, class names and styles.
_CODE = re.compile(r"^\s*(?://|/?\*|\{/\*|#|<!--|import\b|export \* |\} from )")
_ATTRIBUTES = re.compile(r"\b(?:className|class|id|href|src|key|style|data-[\w-]+)=(?:\"[^\"]*\"|'[^']*'|\{[^{}]*\})")
_TEST = re.compile(r"(?:^|/)(?:tests?|__tests__|e2e)/|[._-](?:test|spec|stories)\.[a-z]+$|(?:^|/)test[-_][^/]*$", re.I)
_TEXT = re.compile(r"\.(?:tsx?|jsx?|mjs|cjs|mdx?|html?|json|ya?ml|toml|txt|vue|svelte|astro|css|scss)$", re.I)


def _under(patterns, path: str) -> bool:
    return any(globs.match(pattern, path, True) for pattern in patterns or ())


def _line(text: str) -> str:
    """One changed line's words, with what is code for sure left out ('' for none)."""
    return "" if _CODE.match(text) else _ATTRIBUTES.sub(" ", text)


KINDS = (("a price", PRICE), ("a promise", PROMISE), ("legal words", LEGAL))


def waits(site: dict | None, files, kinds=None) -> str:
    """Why a person merges this change, in words, or ''. `site`: the
    repository's entry in `public_words.sites` ({paths, always}), None when
    it has none. `files`: the pull request's files as GitHub lists them, each
    with its `patch`; None when they could not be read."""
    kinds = kinds or KINDS
    if not site:
        return ""
    if files is None:
        return "its changed pages could not be read, and a promise or a price there would go unseen: a person merges it"
    for entry in files:
        path = str((entry or {}).get("filename") or "") if isinstance(entry, dict) else ""
        names = [path, str((entry or {}).get("previous_filename") or "")] if path else []
        if not path:
            return "a changed file is out of shape: a person merges it"
        if _TEST.search(path):
            continue
        if any(_under(site.get("always"), name) for name in names if name):
            return f"it changes a legal or pricing page (`{path}`), which the coordinator reads before it goes live: a person merges it"
        if not any(_under(site.get("paths"), name) for name in names if name) or not _TEXT.search(path) or path.endswith((".css", ".scss")):
            continue
        patch = entry.get("patch")
        if not isinstance(patch, str):
            if entry.get("status") == "renamed" and not entry.get("changes"):
                continue
            return f"GitHub does not show what changed in `{path}`, a public page's: a person merges it"
        found = _first(patch, kinds)
        if found:
            return (f"it adds or changes {found[0]} on a public page (`{path}`: \"{found[1]}\"), which the coordinator "
                    "reads before it goes live: a person merges it")
    return ""


def _first(patch: str, kinds) -> tuple[str, str, str] | None:
    """The first changed line with a word of one of these kinds: (which kind, the word, the line)."""
    for line in patch.splitlines():
        if line[:1] not in "+-" or line.startswith(("+++", "---")):
            continue
        words = _line(line[1:])
        for what, pattern in kinds:
            found = pattern.search(words)
            if found:
                return what, " ".join(found.group(0).split())[:40], line
    return None


def said(site: dict | None, files) -> list[dict]:
    """The pages of a change whose words the word rule holds, each once with
    its first such line: {page, what, word, line} (agentlib/letthrough.py)."""
    out = []
    for entry in pages(site, files):
        found = _first(entry["patch"], KINDS) if isinstance(entry.get("patch"), str) else None
        if found:
            out.append({"page": entry["filename"], "what": found[0], "word": found[1], "line": " ".join(found[2].split())})
    return out


def pages(site: dict | None, files) -> list[dict]:
    """The changed files (`files` as in `waits`) a visitor may read: under
    the site's paths, no test, no style, text."""
    return [entry for entry in files or [] if site and _under([*(site.get("paths") or []), *(site.get("always") or [])], entry["filename"])
            and not _TEST.search(entry["filename"]) and _TEXT.search(entry["filename"]) and not entry["filename"].endswith((".css", ".scss"))]


def fixed(site: dict | None, files) -> str:
    """What stays a person's to merge whatever a reader of the page says
    (agentlib/pagereview.py; decided 2026-12-25): a changed line with a price
    figure or a percentage, legal words, a page listed under `always`, or a
    page whose change is not shown. '' for none. Narrower than `waits`: of
    "free" and "a month" the reader says whether an offer altered."""
    for entry in pages(site, files):
        path, patch = entry["filename"], entry.get("patch")
        if _under(site.get("always"), path):
            return f"a legal or pricing page (`{path}`)"
        if not isinstance(patch, str):
            return f"what changed in `{path}` is not shown"
        for line in patch.splitlines():
            if line[:1] not in "+-":
                continue
            words = _SIZE.sub(" ", _line(line[1:]))
            for what, pattern in (("a price figure or a percentage", FIGURE), ("legal words", LEGAL)):
                found = pattern.search(words)
                if found:
                    return f"{what} (`{path}`: \"{' '.join(found.group(0).split())[:40]}\")"
    return ""


def kept(site: dict | None, files) -> str:
    """Why a person merges this change even where the page reader decides
    (`public_words.reader: decides`), or '': all of `waits` but its words for
    a price and a promise, and all of `fixed`."""
    held = waits(site, files, (("legal words", LEGAL),))
    if held or not site:
        return held
    fixed_ = fixed(site, files)
    return f"it changes {fixed_}, which a person reads whatever the page reader says: a person merges it" if fixed_ else ""


def ticket(title: str, *texts) -> str:
    """Why no ghost may start this ticket while `public_words.start` is
    false, or '': its title or text is a price, a promise, or legal or
    pricing wording. Asked only of a ticket of one of `public_words.sites`
    (the planner). Every other website ticket may start
    (the coordinator, 2026-12-17: the website is a product the ghosts work
    on); `waits` reads what it changes before it goes live."""
    whole = "\n".join(str(text or "") for text in (title, *texts))
    for what, pattern in (("a price", TICKET_PRICE), ("a promise", TICKET_PROMISE), ("legal words", LEGAL)):
        found = pattern.search(whole)
        if found:
            return f"it speaks of {what} (\"{' '.join(found.group(0).split())[:40]}\")"
    return ""
