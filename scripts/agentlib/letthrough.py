"""The public pages the page reader let through, for the summary the owner
reads anyway (docs/security.md, "What a public page may say"; the day's and
the week's summary, docs/schedules.md, "The window").

Where the page reader decides (`public_words.reader: decides`), a ghost's page
with a word the word rule holds ("free", "never", "a month") can merge with no
person. Each such merge of the window is said here by code, never by a model:
the page, the line a person would have been asked about, the change, and how to
take it back. While the reader decides nothing, it lets nothing through and
nothing is read here. Standard library only.
"""

from __future__ import annotations

from . import pagereview, prompts, publicwords, verdict
from .github import GitHubError

__all__ = ["found", "render", "MAX_READ"]

# The changes whose files one summary reads (one call each).
MAX_READ = 40
MAX_LINE = 180          # characters of a page's line shown


def found(cfg, gh, week: dict, merged_lines) -> list[dict]:
    """`week`: the window's lists (agentlib/week.py `compute`). Its merged
    changes by ghosts in a repository with public pages that the system merged
    itself (`merged_lines()`: the Runs ledger's merged lines, read only when
    there is one) and the word rule would have held: {repo, number, title,
    url, pages: [{page, what, word, line}]}. One whose files could not be read is
    listed with `pages` None: never left out without a word."""
    if cfg.public_words_reader != pagereview.DECIDES:
        return []
    changes = [(r["repo"], i) for r in week.get("repos") or [] if cfg.public_words.get(r["repo"]) for i in r["merged"] if i["agent"]]
    if not changes:
        return []
    by_person = {(m["repo"], m["pr"]) for m in merged_lines() if m["by"] == "person"}
    out = []
    for at, (repo, item) in enumerate(c for c in changes if (c[0], c[1]["number"]) not in by_person):
        try:
            files = gh.pull_files(cfg.org, repo, item["number"]) if at < MAX_READ else None
        except GitHubError:
            files = None
        pages = publicwords.said(cfg.public_words[repo], files) if files is not None else None
        if pages or pages is None:
            out.append({"repo": repo, "number": item["number"], "title": item["title"], "url": item["url"], "pages": pages})
    return out


def _line(text: str, word: str) -> str:
    """A page's line as words in quotes: "now: ..." or, taken out, "was: ...".
    Of a long one the part around the word."""
    said = text[1:].strip()
    start = max(0, said.find(word) - MAX_LINE // 2) if len(said) > MAX_LINE else 0
    start = said.find(" ", start) + 1 if start else 0
    words = ("... " if start else "") + verdict.sanitize_for_comment(prompts.one_line(said[start:], MAX_LINE)).replace("](", "] (").replace('"', "'")
    return f"{'was' if text[:1] == '-' else 'now'}: \"{words}\"."


def render(changes: list[dict]) -> list[str]:
    """One line a page, under a heading, and how to take one back."""
    lines = ["### Public pages that went live without a person reading them"]
    for change in changes:
        link = f"[{change['title'].replace('[', '(').replace(']', ')')}]({change['url']})"
        lines += [f"- `{p['page']}`, {p['what']} (\"{p['word']}\"): {_line(p['line'], p['word'])} In {link}." for p in change["pages"] or []]
        if change["pages"] is None:
            lines.append(f"- {link}: which pages it changed could not be read")
    return [*lines, "To take one back: open its change, press Revert, and merge the pull request that makes."]
