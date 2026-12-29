"""What a ticket needs of the machine it runs on, and what a stop says the
machine lacked (ticket 1114; docs/how-it-works.md, "What a ticket needs of
its lane").

A ghost's run happens in the lab's shell: a sandbox whose way out is the
lane's egress proxy, with no GPU of its own and no device. Some tickets cannot be done
there whatever the model does: a build whose downloads the proxy refuses
(brodec #558 to #579, 2 Dec 2026: 17 runs of 8 to 25 minutes, each stopped on
its 403 for a GitHub release; let through since 14 Dec), a program that runs
on CUDA, a check on a real phone. A render or a painting is not one of them:
the broker does it on the lab's GPUs (docs/media.md). Starting them spends a run and a review to learn what
the text could have said.

    NEEDS        what a ticket may need: `github_downloads`, `network` (any
                 other address outside the proxy's list), `gpu`, `device`,
                 `tool` (a program the shell does not have), `memory` (more
                 than the repository's sandbox size gives)
    text_needs   what the ticket says it needs, before a start: a machine
                 line `needs: <need>[, <need>]` (anyone's text: it only ever
                 holds work back, so whoever wrote it widens nothing), a
                 `needs:<need>` label, and the plain cases `_NEED_RULES`
                 names
    stop_need    what an agent's stop says the machine lacked ("The agent
                 stopped without a pull request. Its reason: ..."): (need,
                 the words that say it) or None. Only an environment's
                 reason: network refused, a missing tool, out of memory.
    route        where a ticket whose need the shell lacks goes instead, in
                 words for the wait and the card

The planner holds such a ticket off the shell (wait kind `needs-lane`) and
never starts it on the same lane again after such a stop, except `memory`,
which goes once to the next sandbox size up (planner `memory_size`). The
shift doctor's `lane_needs` check turns the stops into one ticket per need
for the lab's repository, the environment fix; business.yml's
`environment.lacks` says what the shell lacks today and
`environment.fixed_since` when the lab last changed it, so a stop before
that no longer holds a ticket.

Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["NEEDS", "DEFAULT_LACKS", "LABEL_PREFIX", "text_needs", "stop_need", "stop_tool", "route", "words", "STOP_HEADING"]

NEEDS = ("github_downloads", "network", "gpu", "device", "tool", "memory")
# What the lab's shell lacks unless business.yml says otherwise
# (`environment.lacks`): a new lane's egress proxy refuses github.com (release
# downloads included), and it has no GPU and no device. `network`, `tool`
# and `memory` are learned from a stop, never assumed.
DEFAULT_LACKS = ("github_downloads", "gpu", "device")
LABEL_PREFIX = "needs:"
# work.py's heading over an agent's reason for stopping without a pull request.
STOP_HEADING = "The agent stopped without a pull request. Its reason:"

_NEEDS_LINE = re.compile(r"(?im)^\s*needs:\s*([a-z_, ]{1,120})\s*$")
# Plain cases a ticket's text names (title and body, case-insensitive). Kept
# narrow on purpose: a ticket that only mentions a GPU in passing is not held,
# nor one that says it needs a GPU, which is most often a render or a painting,
# and those go through the broker. One that must have a GPU in the shell itself
# says CUDA or ROCm, or carries `needs: gpu`.
_NEED_RULES = (
    ("github_downloads", re.compile(r"github\.com/[^\s`'\")]+/releases/download/|\bLK_CUSTOM_WEBRTC\b", re.I)),
    ("gpu", re.compile(r"\b(?:needs?|requires?|on) (?:a |the )?(?:CUDA|ROCm)\b", re.I)),
    ("device", re.compile(r"\bon (?:a |the )?(?:real|physical) (?:device|phone|watch|tablet)\b|\badb (?:install|shell|push)\b", re.I)),
)
# What an environment's stop says, in the agent's own words, first match
# wins. The agent writes in plain words; these are the shapes its reasons
# take (brodec #579: "this lane's egress proxy refuses github.com (`failed to
# download webrtc: 403 Forbidden`, ...)").
_STOP_RULES = (
    ("memory", re.compile(r"\bout of memory\b|\bOOM(?:Killed)?\b|\bexit(?: code| status)? 137\b|\bkilled for memory\b|\bmemory limit\b", re.I)),
    ("network", re.compile(r"egress (?:proxy )?(?:refus|block|den)|proxy refuses|\b403 Forbidden\b|could not resolve host|temporary failure in name "
                           r"resolution|network is unreachable|connection refused|failed to download", re.I)),
    ("tool", re.compile(r"command not found|\bis not installed\b|no such (?:program|binary|executable)|not available (?:in|on) (?:this|the) "
                        r"(?:shell|sandbox|machine|lane)|missing (?:tool|binary|program)", re.I)),
)
_GITHUB = re.compile(r"github\.com|githubusercontent\.com|release downloads?", re.I)


def text_needs(title: str, body: str, labels=()) -> set:
    """What a ticket says it needs: its `needs:` lines, its `needs:<need>`
    labels and `_NEED_RULES`. Unknown words in a `needs:` line are ignored."""
    found = set()
    for line in _NEEDS_LINE.findall(str(body or "")):
        found |= {word.strip() for word in line.split(",") if word.strip() in NEEDS}
    for label in labels or ():
        name = str(label or "")
        if name.startswith(LABEL_PREFIX) and name[len(LABEL_PREFIX):] in NEEDS:
            found.add(name[len(LABEL_PREFIX):])
    text = f"{title or ''}\n{body or ''}"
    found |= {need for need, rule in _NEED_RULES if rule.search(text)}
    return found


def stop_need(text: str) -> tuple[str, str] | None:
    """(need, the sentence that says it) when an agent's reason for stopping
    is its machine's (network refused, a missing tool, out of memory), else
    None. A refused address that is GitHub's is `github_downloads`."""
    text = str(text or "")
    if STOP_HEADING in text:
        text = text.split(STOP_HEADING, 1)[1]
    for need, rule in _STOP_RULES:
        match = rule.search(text)
        if not match:
            continue
        start = max(text.rfind(".", 0, match.start()), text.rfind("\n", 0, match.start())) + 1
        end = min([i for i in (text.find(". ", match.end()), text.find("\n", match.end())) if i != -1] or [len(text)])
        sentence = " ".join(text[start:end].replace(">", " ").split())[:300]
        if need == "network" and _GITHUB.search(text):
            need = "github_downloads"
        return need, sentence
    return None


# The program a `tool` stop names, in the shapes its reasons take: a shell's
# own "helm: command not found" (also "bash: helm: ..."), "`promtool` is not
# installed" and "no `flutter` on the shell". A bare name only, never a path.
_TOOL_NAMES = (
    re.compile(r"(?<![\w./-])([A-Za-z][A-Za-z0-9_.+-]{0,40})`?:\s*command not found"),
    re.compile(r"`([A-Za-z][A-Za-z0-9_.+-]{0,40})`\s+(?:is not installed|is not available|is missing|was not found)"),
    re.compile(r"\bno `([A-Za-z][A-Za-z0-9_.+-]{0,40})`"),
)


def stop_tool(text: str) -> str:
    """The program a stop says the machine lacked, by its bare name, or ''
    (the shift doctor files one ticket per program)."""
    text = str(text or "")
    if STOP_HEADING in text:
        text = text.split(STOP_HEADING, 1)[1]
    for rule in _TOOL_NAMES:
        found = rule.search(text)
        if found:
            return found.group(1)
    return ""


WORDS = {
    "github_downloads": "a GitHub address the shell's egress refuses (a release download or a repository)",
    "network": "an address outside the shell's egress list",
    "gpu": "a GPU in the shell itself",
    "device": "a real device",
    "tool": "a program the shell does not have",
    "memory": "more memory than its sandbox size",
}


def words(need: str) -> str:
    return WORDS.get(need, need)


def route(need: str, reshoot_ci: bool = False) -> str:
    """Where a ticket goes when the shell lacks what it needs, in words for
    its wait: a picture re-shoot to the repository's own CI when it has the
    workflow (the media doctor dispatches it), else to the lab's fix (the
    shift doctor files it) and back to a ghost by itself once business.yml
    says the shell has it."""
    if reshoot_ci:
        return "the repository's media-reshoot workflow makes it in CI (the media doctor dispatches it and opens the pull request)"
    return ("no ghost lane has it: the shift doctor files the lab's fix, and the ticket starts by itself once business.yml's "
            "`environment` says the shell has it (or its text no longer needs it)")
