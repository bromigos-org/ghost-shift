"""A public ticket in general words (docs/security.md, "What may reach a public repository"; 2026-12-23).

A ticket filed by a run that had read the lab or the company's records stays on our tracker: its text may hold a log's line
or a letter's sentence, and no list of private words finds those. Its work can be public all the same. So the lead writes a
new ticket for the public repository, in its own general words: what is wrong, and when it is done. A model of another
company compares the two texts (lead/generalizing.py), and only its clear "no, nothing comes from there" sends the new one on.

This is the part code can decide, asked by the lead before it sends the text and by the tick before it files it: no number,
no quote, path or code, no name the held text has, and no run of words the two share. It says what kind of thing it found,
never the word itself. Standard library only.
"""

from __future__ import annotations

import json
import re

__all__ = ["CLEAN", "DRAFTS", "KEYS", "PRIVATE", "SAME_RUN", "parse", "problem"]

KEYS = ("title", "what", "done_when")
LIMITS = {"title": (12, 120), "what": (40, 900), "done_when": (20, 400)}
# The first ones are drafts (policy.yml `groom.general_mode: propose`). Who reads one puts a label on its item, and this many
# read clean in a row are said on the coordinator's list (planner `general_drafts_read`).
CLEAN, PRIVATE, DRAFTS = "draft:clean", "draft:private", 10
FOUND, READY = "draftread/found/", "draftread/ready/"        # the keys of what goes on that list
READ_IT = (f" The run that filed this item had read private things, and the text is the lead's own general words for it. Compare the two: label this item "
           f"`{CLEAN}` when nothing below comes from that reading, `{PRIVATE}` when something does. Leave the item open either way.")
SAME_RUN = 5                    # this many words in a row, the same in both texts, are a quote
_WORD = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)?")
_CODE = re.compile(r"[\"`\u201c\u201d\u201e\u00ab\u00bb#@/\\_<>{}\[\]=|$~^*]|\w\.\w|\w:\w|--")
# Written with capitals wherever they stand, and nobody's private word.
COMMON = frozenset("api ci cli css github git html http https id ids ios json linux macos markdown ok pr readme sdk ui url utc windows yaml i".split())


def parse(text) -> dict | None:
    """{title, what, done_when} from the lead's JSON, each one line within its limits, or None."""
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != set(KEYS) or not all(isinstance(v, str) for v in data.values()):
        return None
    out = {key: " ".join(data[key].split()) for key in KEYS}
    return out if all(low <= len(out[key]) <= high for key, (low, high) in LIMITS.items()) and all(ch.isprintable() for v in out.values() for ch in v) else None


def _names(text: str) -> set:
    """The words of the text that read as names: a capital where no sentence begins, a capital inside, or a digit. A name that
    only ever begins a sentence looks like any other word here: that one is for the model that compares the two."""
    out = set()
    for found in _WORD.finditer(text):
        word, before = found.group(), text[:found.start()].rstrip(" \t*_\"'`([")
        begins = not before or before[-1] in ".!?:;\n-\u2022>" or "\n" in text[len(before):found.start()]
        if re.search(r"\d", word) or re.search(r"[A-Z]", word[1:]) or (word[0].isupper() and not begins):
            out.add(word.casefold())
    return out - COMMON


def problem(new: dict, held: str, repo: str = "", say: bool = False) -> str:
    """Why `new` may not go to the public repository `repo` in place of the `held` text, in words that quote neither; '' for
    nothing found. `say`: with the words themselves, for the model that writes it again and has the held text before it."""
    text = "\n".join(new[key] for key in KEYS)
    if re.search(r"\d", text):
        return "it has a number"
    if _CODE.search(text):
        return "it has a quote, a path, an address or code"
    words = [w.group().casefold() for w in _WORD.finditer(text)]
    own = {w.group().casefold() for w in _WORD.finditer(repo)}
    held_words = [w.group().casefold() for w in _WORD.finditer(held)]
    names = sorted((set(words) & _names(held) | _names(text) & set(held_words)) - own)
    if names:
        return "it has a name the held ticket has" + (f": {', '.join(names[:12])}" if say else "")
    runs = {tuple(held_words[i:i + SAME_RUN]) for i in range(len(held_words) - SAME_RUN + 1)}
    for key in KEYS:
        mine = [w.group().casefold() for w in _WORD.finditer(new[key])]
        same = next((mine[i:i + SAME_RUN] for i in range(len(mine) - SAME_RUN + 1) if tuple(mine[i:i + SAME_RUN]) in runs), None)
        if same:
            return f"it has {SAME_RUN} words in a row from the held ticket" + (f": {' '.join(same)}" if say else "")
    return ""
