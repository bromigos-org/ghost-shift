"""The lead's standing job on the backlog (docs/lead.md, "Grooming the
backlog"): open tracker items that wait for nobody's decision feed the
ghosts without a person marking each one, done items close with their
evidence, and work that stopped without a word goes back to the queue.

Every decision here is code, from what the tracker and GitHub say; nothing
a model writes decides one. The planner (`Planner.groom`) reads the backlog
the broker lists with the ready items (`backlog` in each project of its
items document: every open item's state, labels, assignees and priority,
the text of a few candidates, and the asks on items in progress) and asks
this module about each item:

  * `waiting(row)` / `reasons(...)`: why it is not decision-ready, in fixed
    words (REASON_WORDS), or nothing. A decision-ready item is promoted: the
    tick files its GitHub issue and starts it through the same path a
    member's `ghost-ready` takes (repository checks, caps, the size check at
    its first start, every check, the reviewer and the merge rules);
  * `guess_repo(...)`: its repository from its own text, when it says
    exactly one that ghosts work in; the lead labels it `repo:<name>`, or
    asks once when the text names none or several;
  * `done_by(...)`: a merged pull request that says it finishes the item
    ("Closes ACME-12"); the item is closed with that evidence;
  * `stale_step(...)`: an item In Progress with no session, no pull request
    and no change for `stale_days`: asked about once, then returned to the
    queue.

Decision-ready means, all of: it waits for nobody (open, not started, no
lane but `queued`, no one assigned but the shared ghosts account, not the
system's own proposal, which has its own path); its repository is known,
private, one ghosts work in and not one policy.yml always asks about; it
passes the ticket standard (docs/ticket-style.md) and says when it is done;
it is not the owner's or the coordinator's (no kind of theirs, nothing about
money, secrets, legal terms, purchases or outward sends, not marked "not a
ghost ticket"); everyone who wrote its text is a workspace member; it waits
on no open item ("depends on ACME-3"); a ghost can finish it in its
repository: its text does not say it is a builder's (`builder_why`), and its
"Done when" runs no command another repository owns (`other_repo_commands`;
one whose script is here is filed with the script, `rewrite_commands`).

Best first: what other open items wait on (most first), then the owner's
priority (urgent, high, ...), then the oldest.

Standard library only.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import clitools, controlpaths, task as tasks, ticketstyle, trackeritems, triage

__all__ = ["CYCLE_RANK", "blockers", "words_entry", "done_shape", "fleet_work", "draft_comment", "draft_lines", "BUILDERS_KINDS", "builders", "builders_kind", "private_subject", "done_line", "paths_named", "REASON_WORDS", "SYSTEM_LANES", "parse_text", "waiting", "reasons", "guess_repo", "claims", "parts", "done_by", "in_review_by", "part_by", "stale_step", "order_key", "waited_on",
           "summary", "waits_on", "acceptance", "other_repo_commands", "other_repo_words", "rewrite_commands", "wiring_item", "wiring_key", "builder_why", "WAITS_KINDS", "report_line", "owner_asked", "restructure", "plane_line", "WHO", "SHORT", "words_line", "WORDS_RULES", "decision_why", "public_body", "private_marks", "sized", "card_words"]

_HEADINGS = {
    "what this is": "what", "why it matters": "why", "if you accept": "if_accepted", "if we do it": "if_accepted",
    "if you decline": "if_declined", "if we skip it": "if_declined", "size and risk": "risk",
    "details for whoever does the work": "details", "who raised it": "who", "where this came from": "origin",
}
_REF = re.compile(r"\b[A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,8}\b")
_DEPENDS = re.compile(r"\b(?:depends on|blocked by|waits? (?:on|for)|needs? .{0,20}?first)\b[^.\n]{0,120}", re.I)
_REPOSITORY = re.compile(r"\bRepository:\s*`?([A-Za-z0-9._-]{0,99}[A-Za-z0-9_-])`?", re.I)
_KIND = re.compile(r"\bKind:\s*([a-z][a-z0-9-]{0,30})\b")
_DONE = re.compile(r"\bdone when\b", re.I)
_NOT_GHOST = re.compile(r"\bnot a ghost ticket\b", re.I)
# Its own text says it cannot start yet ("Who can start it: Not yet: it
# follows ..."): never promoted (decided 2026-12-01, after a world's scene was
# promoted before its concept board was chosen). The tracker's stock "Who can
# start it: No. ... it waits to be planned" is grooming's own job, not this.
_NOT_YET = re.compile(r"\bwho can start it\s*[:.\u2014-]\s*not yet\b", re.I)
# Art made on the lab's own models (a world's lab-only assets): no ghost run
# reaches the lab's GPUs, so it waits on the lab, never a ghost.
_LAB_ART = re.compile(r"\blab_only\s*=\s*true\b|\bmade on the lab only\b|\bpainted on the lab(?:'s own)?(?: image)? models\b"
                      r"|\b(?:on|through) the lab's comfyui\b", re.I)
# ... and only when art is the item's subject (its title says so):
# a feature that says in passing "emoji and art are made on the lab only" is
# code a ghost writes (1 Dec 2026).
_ART_SUBJECT = re.compile(r"\b(?:paint(?:s|ed|ing)?|concept boards?|scenes?|creatures?|art|stills?|loops?|holograms?|portraits?|emblems?)\b", re.I)
_SIGN_IN = re.compile(r"\b(?:sign[- ]?ins?|log[- ]?ins?|passwords?|2fa|two-factor|oauth (?:app|client)|kill switch)\b", re.I)
PRIORITY = {"urgent": 0, "high": 1, "medium": 2, "low": 3, "none": 4}
# Lanes the system's triage gives (docs/lead.md, "Triage"): each waits on
# someone; `queued` waits for nobody, and is what grooming gives an item it
# would promote but its caps are full ("next").
SYSTEM_LANES = ("for:lead", "for:coordinator", "needs-owner", "moved")
# Merged pull requests that say they finish an item.
_CLOSES = r"(?:(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|finish(?:e[sd])?|done)\b:?|plane:)\s+(?:plane\s+|linear\s+)?"
_IDENT = r"[A-Z][A-Z0-9]{0,11}"
STALE_SLACK = timedelta(hours=1)

# What each reason says, for the tick's count and every screen (plain words).
REASON_WORDS = {
    "system": "is the system's own proposal (it follows its own path)",
    "system-guard": "is the system's own proposal about a founder's matter or the engine's own guards (a builder's or a person's)",
    "system-cap": "is an accepted proposal of the system's own, and the day's allowance for those is used",
    "lane": "waits on the lead, the coordinator or the owner",
    "assigned": "someone has it (a person, the lead or a named ghost)",
    "started": "is in progress already",
    "no-text": "its text was not read this tick",
    "no-repo": "does not say which repository",
    "repo-ambiguous": "names more than one repository",
    "repo-not-ghosts": "its repository is not one ghosts work in",
    "repo-public": "its repository is public, and an item's text is the company's own words",
    "repo-always-ask": "its repository is one the lead always asks about",
    "style": "falls short of the ticket standard",
    "no-done": "does not say when it is done",
    "owner": "is the owner's to decide",
    "coordinator": "is the coordinator's to decide",
    "not-ghost": "says it is not a ghost ticket",
    "waits-on": "waits on something its waits-on lines name that does not hold yet",
    "control-repo": "is engine work in the repository that runs the ghosts: a builder's",
    "open-parts": "has open sub-items (its parts are done first)",
    "parts-wait": "names more than one repository and waits for the lead's parts, one per repository",
    "split": "was split into parts, one per repository (its parts are filed)",
    "writers": "was written or edited by someone who is not a workspace member",
    "depends": "waits on another open item",
    "too-long": "its text is longer than a ghost's ticket may be",
    "done": "a merged pull request already finishes it",
    "done-unlisted": "was not in the listed backlog, and a merged pull request finishes it (closed by its reference)",
    "review": "has an open pull request that says it finishes it (In Review)",
    "part": "has a pull request that does a part of it (In Progress)",
    "public-private-term": "its repository is public, and its text holds something private",
    "waits-for-room": "is decision-ready and waits for a free place (next)",
    "private-subject": "its subject is itself private, so it never goes to a public repository",
    "not-yet": "its own text says it cannot start yet (\"Who can start it: Not yet\")",
    "lab-art": "it is art made on the lab's own models, which no ghost run can reach: it waits on the lab",
    "public-proposed": "its public issue is drafted and waits for the coordinator's read (public_mode: propose)",
    "other-repo": "its \"Done when\" runs another repository's command, which no ghost here can change or run (sent back to its filer)",
    "builder": "needs a builder: its own text says no ghost can take it, or it names a closed path",
}


def _plain(text: str) -> str:
    text = re.sub(r"<(?:br|/p|/h[1-6]|/li|/div)\s*/?>", "\n", str(text or ""), flags=re.I)
    text = re.sub(r"<h[1-6][^>]*>", "\n## ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return "\n".join(" ".join(line.split()) for line in html.unescape(text).split("\n"))


def parse_text(title: str, text: str, lab_repos: tuple[str, ...] = ()) -> dict:
    """An item's ticket, read back from its text (HTML, or plain with `## `
    or `**Heading.**` headings): the person-facing sections by their
    headings (docs/ticket-style.md), the worker's details, and what they
    say: the repository (`Repository:`), the kind (`Kind:`), whether it says
    when it is done, the items it waits on, whether it says it is not a
    ghost ticket. A field it lacks is ''."""
    plain = _plain(text).replace("**", "")
    fields: dict = {"title": " ".join(str(title or "").split())}
    current = None
    for line in plain.split("\n"):
        stripped = line.strip()
        heading = stripped.lstrip("#").strip().rstrip(".:").lower() if stripped.startswith("#") else ""
        inline = re.match(r"^([A-Za-z' ]{4,40})[.:]\s+(.*)$", stripped)
        if heading in _HEADINGS:
            current = _HEADINGS[heading]
            continue
        if inline and inline.group(1).lower() in _HEADINGS:
            current, stripped = _HEADINGS[inline.group(1).lower()], inline.group(2)
        elif stripped.rstrip(".:").lower() in _HEADINGS:
            current, stripped = _HEADINGS[stripped.rstrip(".:").lower()], ""
        if current and stripped:
            fields[current] = (fields.get(current, "") + " " + stripped).strip()
    details = fields.get("details", "") or plain
    repository, kind = _REPOSITORY.search(details), _KIND.search(details)
    depends = [ref for match in _DEPENDS.finditer(plain) for ref in _REF.findall(match.group(0))]
    fields.update(repository=repository.group(1) if repository else "", kind=kind.group(1) if kind else "", done=bool(_DONE.search(plain)),
                  depends=sorted(set(depends)), not_ghost=bool(_NOT_GHOST.search(plain)),
                  not_yet=bool(_NOT_YET.search(plain)),
                  lab_art=bool(_LAB_ART.search(plain) or any(re.search(rf"\bcomfyui:{re.escape(name)}(?![\w.-])", plain, re.I)
                               for name in lab_repos)) and bool(_ART_SUBJECT.search(fields.get("title") or "")),
                  plain=plain)
    return fields


# What the system's own accepted proposal may never start by itself:
# the engine's own guards stay a builder's or a person's.
_GUARDS = re.compile(r"(?i)\b(the reviewer|gate reviewer|second review(?:er)?|review cap|max_reviews|start caps?|daily caps?|rate caps?|per_day|per_tick|"
                     r"open_at_once|gated[- ]paths?|controlpaths|high[- ]risk paths?|the broker|account broker|policy\.yml|business\.yml|kill switch|"
                     r"LEAD_AUTOSTART|AGENTS_ENABLED|allowed_actors|egress|sandbox limits?)\b")
# What customers pay or see: a founder's, however it is worded.
_CUSTOMERS = re.compile(r"(?i)\b(what customers (?:pay|see)|customers? (?:pay|see|are charged)|pricing page|checkout|sign[- ]?ins?|log[- ]?ins?|passwords?)\b")


def system_guard(title: str, text: str) -> str:
    """Why the system's own accepted proposal is never promoted by itself,
    or '': a founder's matter (money, a secret, legal terms, an
    outward send, a purchase: triage.reserved; a sign-in or what customers
    pay or see) or a change to the engine's own guards."""
    from . import triage
    found = triage.reserved(title, text)
    if found:
        return f"it is about {found}"
    if _CUSTOMERS.search(f"{title}\n{text}"):
        return "it touches a sign-in or what customers pay or see"
    if _GUARDS.search(f"{title}\n{text}"):
        return "it would change the engine's own guards"
    return ""


def origin_words(key: str | None, names: dict) -> str:
    """Who proposed a system item, from its key: "the retro" for a scheduled
    job's (by the job's name), "a ghost" for a ghost's."""
    parts = str(key or "").split("/")
    if parts[0] == "schedule" and len(parts) > 1:
        return f"the {names.get(parts[1]) or parts[1]}" if not str(names.get(parts[1]) or "").lower().startswith("the ") else names[parts[1]]
    return "a ghost" if parts[0] == "ghost" else "the system"


def builders(row: dict, works=lambda ghost: True) -> bool:
    """Is the item marked as builders' work: assigned to a ghost whose role
    writes no code (the one that runs the shift), and to no person?"""
    assignees = row.get("assignees") or []
    return any(a.get("ghost") and a.get("ghost") != "ghosts" and not works(a["ghost"]) for a in assignees) and all(a.get("bot") for a in assignees)


def waiting(row: dict, works=lambda ghost: True) -> str:
    """Why an item waits for someone, from its row alone ('' when it waits
    for nobody): the system's own proposal, a lane, someone assigned (a
    person, or a ghost that writes code), in progress. One assigned to a
    ghost whose role writes no code (`works` false) waits for nobody here:
    it is builders' work, which `builders_kind` sorts."""
    if row.get("system"):
        return "system"
    if {label.casefold() for label in row.get("labels") or []} & {lane.casefold() for lane in SYSTEM_LANES}:
        return "lane"
    if any(not a.get("bot") or (a.get("ghost") and a.get("ghost") != "ghosts" and works(a["ghost"])) for a in row.get("assignees") or []):
        return "assigned"
    if (row.get("state") or {}).get("group") not in ("backlog", "unstarted"):
        return "started"
    return ""


def _named(pattern: str, name: str) -> bool:
    return re.fullmatch(re.escape(pattern).replace(r"\*", ".*"), name, re.I) is not None


_PATH = re.compile(r"(?<![A-Za-z0-9_./-])((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8})(?![A-Za-z0-9_/-])")
_REPO_REF = re.compile(r"(?<![A-Za-z0-9_./-])([A-Za-z0-9._-]{1,100})#[1-9][0-9]{0,6}\b")


def paths_named(text: str) -> list:
    """The file paths a text names (`dir/file.ext`), never one under a
    workstation or server directory."""
    return sorted({p for p in _PATH.findall(str(text or "")) if not p.startswith(("/", "mnt/", "home/", "tmp/", "var/", "srv/"))})


def guess_repo(fields: dict, workable, has_path=None, repo_words=None) -> tuple[str, str]:
    """(the repository, '') when the item's own words, or the code, settle
    which one ghosts work in it is; else ('', `no-repo` or `repo-ambiguous`).
    In order, the first that names exactly one:

      1. its `Repository:` line;
      2. the repositories that hold every file path it names
         (`has_path(repo, path)`, the code itself);
      3. the repositories its title and "What this is" name as words;
      4. the repositories its pull request and issue references name
         (`brodec#421`);
      5. the words each project is known by (`repo_words`: {repo: [word]},
         projects.yml `words`), when one project's words clearly win."""
    names = {name.casefold(): name for name in workable}
    if fields.get("repository"):
        found = names.get(fields["repository"].casefold())
        return (found, "") if found else (fields["repository"], "")
    ambiguous = False
    paths = paths_named(fields.get("plain") or "")
    if paths and has_path is not None:
        holding = sorted(name for name in workable if all(has_path(name, path) for path in paths[:6]))
        if len(holding) == 1:
            return holding[0], ""
        ambiguous = ambiguous or len(holding) > 1
    words = " ".join((fields.get("title") or "", fields.get("what") or ""))
    found = sorted({names[key] for key in names if re.search(rf"(?<![A-Za-z0-9._-]){re.escape(key)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])", words, re.I)})
    if len(found) == 1:
        return found[0], ""
    ambiguous = ambiguous or len(found) > 1
    refs = sorted({names[r.casefold()] for r in _REPO_REF.findall(fields.get("plain") or "") if r.casefold() in names})
    if len(refs) == 1 and not found:
        return refs[0], ""
    if not (ambiguous or found or refs) and repo_words:
        # 5. the words each project is known by (projects.yml `words`: its
        # products and screens): the one whose words its text uses most, by
        # at least two and twice the next (the coordinator, 2026-12-02: the
        # lead settles the repository itself rather than leave 26 items).
        text = " ".join((fields.get("title") or "", fields.get("plain") or "")).casefold()
        hits = {}
        for name, words in repo_words.items():
            if name.casefold() not in names:
                continue
            hits[names[name.casefold()]] = sum(len(re.findall(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", text)) for w in words)
        ranked = sorted(hits.items(), key=lambda kv: -kv[1])
        if ranked and ranked[0][1] >= 2 and (len(ranked) == 1 or ranked[0][1] >= 2 * ranked[1][1]):
            return ranked[0][0], ""
        if ranked and ranked[0][1] >= 2:
            ambiguous = True
    return "", "repo-ambiguous" if ambiguous or found or refs else "no-repo"


# What builders' work is (docs/lead.md, "Grooming the backlog"): the one
# line the coordinator's list shows for each, by kind.
_OWNER_ACT = re.compile(r"\b(?:yours|your own (?:account|phone|watch|hands)|you (?:upload|sign|approve|publish|try|pay|buy)|only you)\b", re.I)
_LAB = re.compile(r"\b(?:the lab(?:'s)?|cluster|nodes?|NAS|GPUs?|vLLM|LiteLLM|Argo|Helm|kubernetes|k8s|DNS|snapshots?|backups?)\b", re.I)
_ENGINE = re.compile(r"\b(?:the engine|the tick|the broker|the (?:session )?store|the planner|ghost engine|fleet engine|the lead service)\b", re.I)
_DESIGN = re.compile(r"^(?:decide|choose|pick|design|paint|write .{0,40} design)\b|\b(?:concept boards?|design language|world design)\b", re.I)
# An item that names no repository but is about the fleet itself (its ghosts,
# sessions, the shift, the lead, the tracker's plumbing): engine or
# cross-repository work, the coordinator's to hand out, never a question.
_FLEET = re.compile(r"\b(?:ghosts?|sessions?|the shift|SHIFT|the lead|sandbox(?:es)?|gateway|the tracker|founders? calls?|meeting briefs?|proof pages?)\b")
BUILDERS_KINDS = {"owner-act": "the owner's own act", "lab": "lab work", "engine": "engine work in a repository ghosts may not touch",
                  "design": "a design decision", "builders": "builders' work", "fleet": "engine or cross-repository work on the fleet itself"}


def fleet_work(fields: dict) -> bool:
    """Does an item that names no repository describe the fleet's own
    workings (`_FLEET`)? Then it is the coordinator's to hand out."""
    return bool(_FLEET.search(" ".join(fields.get(k) or "" for k in ("title", "what"))))


@dataclass(frozen=True, slots=True)
class RepositoryRoles:
    excluded: tuple[str, ...] = ()
    lab: tuple[str, ...] = ()


def builders_kind(fields: dict, repo_name: str, repositories: RepositoryRoles = RepositoryRoles()) -> str:
    """What a builders' item (or one that says it is not a ghost ticket)
    is, by kind: the owner's own act, lab work, engine work, a design
    decision, or builders' work."""
    whole = " ".join(fields.get(k) or "" for k in ("title", "what", "why", "if_accepted"))
    if _OWNER_ACT.search(whole) or triage.reserved(whole):
        return "owner-act"
    if repo_name in repositories.excluded or _ENGINE.search(whole):
        return "engine"
    if repo_name.casefold() in {name.casefold() for name in repositories.lab} or _LAB.search(whole):
        return "lab"
    if _DESIGN.search(fields.get("title") or "") or _DESIGN.search(fields.get("what") or ""):
        return "design"
    return "builders"


_PRIVATE_SUBJECT = (
    # "family" only of a person: "the Catppuccin family" or "a model from a
    # different family" is not a person's details (eight colour themes and two
    # concept boards waited on the coordinator for it, 1 Dec 2026).
    (re.compile(r"\b(?:home ?town|home address|where (?:he|she|you|the owner) lives?|(?:his|her|their|my|your|our|the owner's|a person's|someone's) "
                r"famil(?:y|ies)|family (?:members?|names?|details|photos?)|phone number|birthday|personal details?)\b", re.I),
     "a person's details"),
    (re.compile(r"\b(?:vulnerabilit(?:y|ies)|exploit|CVE-[0-9]|security (?:finding|hole|issue|bug)|leak(?:s|ed)?|exposed (?:token|key|secret))\b", re.I),
     "a security finding"),
    (re.compile(r"\b(?:the lab(?:'s)? (?:internals?|machines?|nodes?|network|cluster|hosts?|addresses)|NAS|Vault|Headscale|cluster)\b", re.I),
     "the lab's internals"),
)


def private_subject(fields: dict, other_companies=(), lab_repos: tuple[str, ...] = ()) -> str:
    """What makes the item's subject itself private ('' when nothing): a
    person's details, a security finding, the lab's internals, another
    company. Such an item is never filed in a public repository."""
    whole = " ".join(fields.get(k) or "" for k in ("title", "what", "why", "if_accepted", "details"))
    for pattern, what in _PRIVATE_SUBJECT:
        if pattern.search(whole):
            return what
    if any(re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", whole, re.I) for name in lab_repos):
        return "the lab's internals"
    if any(re.search(rf"\b{re.escape(name)}\b", whole, re.I) for name in other_companies if name):
        return "another company"
    return ""


def done_line(fields: dict) -> str:
    """The item's "Done when" as written: from those words to the end of
    their sentence or list (at most 600 characters), or ''."""
    plain = fields.get("plain") or ""
    match = re.search(r"\bdone when\b:?\s*(.+?)(?:\n\s*\n|(?<=[.!?])\s+(?=[A-Z][a-z]+ [a-z]+:)|$)", plain, re.I | re.S)
    return " ".join(match.group(1).split())[:600] if match else ""


def reasons(fields: dict, row: dict, repo_name: str, repo: dict | None, policy, open_refs: set, max_text: int) -> list[str]:
    """Every reason, in code, an item that waits for nobody is not
    decision-ready ([] when it is). `repo_name`: the repository it goes to
    (its label, the project's default, or `guess_repo`'s), '' for none;
    `repo`: that repository as GitHub lists it among those ghosts work in,
    or None; `open_refs`: the refs of every open item."""
    from . import policy as policies
    out = []
    if not repo_name:
        out.append("no-repo")
    elif repo is None:
        out.append("repo-not-ghosts")
    elif policies.repo_public(repo):
        out.append("repo-public")
    elif policy is not None and any(_named(p, repo_name) for p in policy.exclude_repos):
        out.append("repo-always-ask")
    if fields.get("not_ghost"):
        out.append("not-ghost")
    if fields.get("not_yet"):
        out.append("not-yet")
    if fields.get("lab_art"):
        out.append("lab-art")
    if not fields.get("done"):
        out.append("no-done")
    item = {"kind": fields.get("kind") or "", "repo": repo_name, "paths": [], "title": fields.get("title", ""), "what": fields.get("what", ""),
            "why": fields.get("why", ""), "if_accepted": fields.get("if_accepted", "")}
    # A founders' call's words ("Where this came from") count too: money or a
    # sign-in said on the call keeps the ask the owner's, whatever its title says.
    whole = (fields.get("title", ""), fields.get("what", ""), fields.get("why", ""), fields.get("if_accepted", ""), fields.get("details", ""),
             fields.get("origin", ""))
    if owner_words(fields, policy, whole):
        out.append("owner")
    elif policy is not None and policy.triage is not None:
        if triage._reserved_only(policy, item, triage._owner_why(policy, item)):
            out.append("owner")
        elif triage._coordinator_why(policy, item):
            out.append("coordinator")
    if ticketstyle.check({k: fields.get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}):
        out.append("style")
    writers = row.get("written_by")
    if not isinstance(writers, list) or not writers or any(not isinstance(w, dict) or not isinstance(w.get("role"), int) or w["role"] < 15
                                                             for w in writers):
        out.append("writers")
    if any(dep != row.get("ref") and dep in open_refs for dep in fields.get("depends") or []):
        out.append("depends")
    if row.get("truncated") or len(fields.get("plain") or "") > max_text:
        out.append("too-long")
    return out


def owner_words(fields: dict, policy, whole=None) -> bool:
    """Do an item's words make it the owner's? Without policy.yml
    `owner_lane`, any mention of money, a purchase, a secret, legal terms, an
    outward send, a sign-in, a password or the kill switch, as before. With
    it (docs/lead.md, "The owner's lane"), only a "why you" line that names a
    reserved reason (`ownerlane.owners_by_words`): a feature that describes
    its own "Only you" section, a "pages contract", or a reply "through the
    person's own sign-in" is code a ghost writes (three tickets on
    1 Dec 2026), so it goes to the queue, never to the owner."""
    if whole is None:
        whole = tuple(fields.get(k, "") for k in ("title", "what", "why", "if_accepted", "details", "origin"))
    rules = getattr(policy, "owner_lane", None) if policy is not None else None
    if rules is None:
        return bool(triage.reserved(*whole) or _SIGN_IN.search(" ".join(whole)))
    from . import ownerlane
    return bool(ownerlane.owners_by_words(fields.get("plain") or "\n".join(whole), rules.logins, fields.get("kind") or ""))


def claims(title: str, body: str) -> list:
    """The items a pull request says it finishes, in order, each once
    (docs/lead.md, "Grooming the backlog"). A claim is one of:

      * the title's reference in brackets: "... (ACME-12)", several
        "(ACME-12, ACME-14)" or "(ACME-735/742)" (a bare number takes the
        reference before it's identifier);
      * a title that starts with it: "ACME-12: ...";
      * a line of the body (or the title) that says it finishes it: "Closes
        ACME-12", "Fixes", "Resolves", "Finishes", "Done: ACME-12", "Plane:
        ACME-12".

    A mention proves nothing: "see ACME-12", "(ACME-12 follow-up)" and
    "part of ACME-12" claim nothing."""
    found: list = []
    title, body = str(title or ""), str(body or "")
    for group in re.findall(rf"\(\s*({_IDENT}-[1-9][0-9]{{0,8}}(?:\s*[,/&]\s*(?:{_IDENT}-)?[1-9][0-9]{{0,8}})*)\s*\)", title):
        prefix = group.split("-", 1)[0]
        for part in re.split(r"\s*[,/&]\s*", group):
            if "-" in part:
                prefix = part.split("-", 1)[0]
                found.append(part)
            else:
                found.append(f"{prefix}-{part}")
    start = re.match(rf"\s*({_IDENT}-[1-9][0-9]{{0,8}})\s*:", title)
    if start:
        found.append(start.group(1))
    for line in f"{title}\n{body}".splitlines():
        # At the start of a line only (a list's bullet allowed): a sentence
        # or a table that quotes the form claims nothing.
        match = re.match(r"\s*(?:[-*]\s+)?" + _CLOSES + rf"({_IDENT}-[1-9][0-9]{{0,8}})(?![0-9])", line, re.I)
        if match:
            found.append(match.group(1).upper())
    return list(dict.fromkeys(found))


def parts(title: str, body: str) -> list:
    """The items a pull request says it does a part of, and does not
    finish: "(ACME-12, part)", "(ACME-12 part 2)", "(part of ACME-12)" in
    its title, or a line "Part of ACME-12" / "Part of: ACME-12". Such an
    item goes In Progress with the link, never Done."""
    found: list = []
    title, body = str(title or ""), str(body or "")
    ref = rf"{_IDENT}-[1-9][0-9]{{0,8}}"
    for match in re.finditer(rf"\(\s*(?:({ref})\s*,?\s*part\b[^)]*|part\s+of:?\s+({ref})(?![0-9])[^)]*)\)", title, re.I):
        found.append((match.group(1) or match.group(2)).upper())
    for line in f"{title}\n{body}".splitlines():
        for match in re.finditer(rf"^\s*part\s+of:?\s+({ref})(?![0-9])", line, re.I):
            found.append(match.group(1).upper())
    claimed = set(claims(title, body))
    return [r for r in dict.fromkeys(found) if r not in claimed]


def done_by(ref: str, created_at: str, pulls: list) -> dict | None:
    """The first merged pull request (oldest merge first) that claims `ref`
    (`claims`: "(ACME-12)" in its title, "Closes ACME-12", ...), merged after
    the item was made; else None. A pull request that only mentions the item
    proves nothing."""
    made = _time(created_at)
    for pull in sorted(pulls, key=lambda p: str(p.get("merged_at") or "")):
        merged = _time(pull.get("merged_at"))
        if merged is None or (made is not None and merged < made):
            continue
        if ref in claims(pull.get("title") or "", pull.get("body") or ""):
            return pull
    return None


def in_review_by(ref: str, pulls: list) -> dict | None:
    """The oldest open pull request that claims `ref`, else None."""
    for pull in sorted(pulls, key=lambda p: (str(p.get("created_at") or ""), p.get("number") or 0)):
        if ref in claims(pull.get("title") or "", pull.get("body") or ""):
            return pull
    return None


def part_by(ref: str, pulls: list) -> dict | None:
    """The newest pull request (open, or merged) that does a part of `ref`
    (`parts`), else None."""
    for pull in sorted(pulls, key=lambda p: (str(p.get("merged_at") or p.get("created_at") or ""), p.get("number") or 0), reverse=True):
        if ref in parts(pull.get("title") or "", pull.get("body") or ""):
            return pull
    return None


def _time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def stale_step(row: dict, now: datetime, days: int) -> str:
    """For an item In Progress that no ghost's issue follows: `ask` when it
    has had no change for `days` and was not asked about since; `return`
    when it was asked about at least `days` ago and neither changed nor was
    answered since (a person's comment after the ask is an answer); '' for
    nothing to do. Plane counts the ask itself as a change, so a change
    within STALE_SLACK of the ask is the ask."""
    if (row.get("state") or {}).get("group") != "started" or row.get("system"):
        return ""
    updated, asked = _time(row.get("updated_at")), _time(row.get("asked_at"))
    if updated is None:
        return ""
    quiet = timedelta(days=days)
    if asked is None or updated > asked + STALE_SLACK or row.get("answered"):
        return "ask" if now - updated >= quiet and not (asked is not None and row.get("answered") and now - asked < quiet) else ""
    return "return" if now - asked >= quiet else ""


def waited_on(texts: dict) -> dict:
    """{ref: how many other items with text say they wait on it}."""
    out: dict = {}
    for ref, fields in texts.items():
        for dep in fields.get("depends") or []:
            if dep != ref:
                out[dep] = out.get(dep, 0) + 1
    return out


CYCLE_RANK = {"current": 0, "next": 1}


def order_key(row: dict, waits: dict) -> tuple:
    """Best first: what the owner asked for (`owner_asked`, the coordinator,
    2026-12-02: his asks before the system's proposals), then what other
    open items wait on (most first), then this week's cycle, then next
    week's (the weekly plan, `cycle` as the broker reads it), then the
    owner's flag (Plane's priority), then the oldest."""
    return (0 if row.get("owner_asked") else 1, -waits.get(row.get("ref"), 0), CYCLE_RANK.get(str(row.get("cycle") or ""), 2),
            PRIORITY.get(str(row.get("priority") or "none"), 4), str(row.get("created_at") or ""), str(row.get("ref") or ""))


# What the owner asked for, by the item's own words: a quote dated as his
# ("the owner, 2026-12-02"), "the owner's words", or a "Who raised it" that
# names him. The coordinator files his asks this way (docs/ticket-style.md);
# the lead's "file a ticket for X" writes "Asked by the owner: ..." (docs/lead.md, "Tickets").
_OWNER_ASKED = re.compile(r"\bthe owner,?\s+(?:on\s+)?20[0-9]{2}-[0-9]{2}-[0-9]{2}\b|\bthe owner's (?:own )?words\b"
                          r"|\bwho raised it\b.{0,120}?\bthe owner\b|\bthe owner (?:asked|said|wants|wrote)\b|\basked by the owner\b", re.I)


def owner_asked(text: str) -> bool:
    """Did the owner ask for this (the item's or issue's own words)?"""
    return bool(_OWNER_ASKED.search(str(text or "")))


# The sections the ticket standard asks for, in the order an item shows them.
_SECTION_HEADINGS = (("what", "What this is"), ("why", "Why it matters"), ("if_accepted", "If we do it"), ("if_declined", "If we skip it"),
                     ("risk", "Size and risk"))


_TRAILING = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "is", "it", "of", "on", "or", "so", "the", "to", "while",
             "when", "with", "its", "their", "that", "which", "who", "what"}


def short_title(title: str) -> str:
    """An item's own title, within the ticket standard's length, in its own
    words: as it is when it fits; else, the first that fits of: its first
    clause (before a comma); its head and the first clause after its colon or
    dash; its head alone: the longest of these, when it has 40 characters or
    more; else its words up to the limit, less words that cannot end a title.
    The title it was filed under stays in its text ("The item as it was
    filed"). On 2 Dec 2026, 9 of 10 owner's asks the watchdog named had
    titles of 71 to 107 characters, so the lead's structure could never fit
    them and they waited 27 to 50 hours "for the lead"."""
    words = " ".join(str(title or "").split())
    most, least = ticketstyle.MAX_TITLE, ticketstyle.MIN_TITLE
    if len(words) <= most:
        return words
    clauses = [words.split(", ", 1)[0]]
    for mark in (": ", " — ", " - "):
        if mark in words:
            head, tail = words.split(mark, 1)
            clauses += [f"{head}{mark}{tail.split(', ', 1)[0]}", head]
    fits = sorted((c.strip() for c in clauses if least <= len(c.strip()) <= most), key=len, reverse=True)
    if fits and len(fits[0]) >= 40:
        return fits[0]
    cut = words[:most + 1].rsplit(" ", 1)[0].rstrip(" ,;:-—").split(" ")
    while len(cut) > 1 and cut[-1].lower().strip(",;:") in _TRAILING:
        cut.pop()
    cut = " ".join(cut).rstrip(" ,;:-—")
    return cut if len(cut) >= least else (fits[0] if fits else words[:most])


def restructure(fields: dict, repo: str = "") -> dict | None:
    """An item short of the ticket standard, with the structure added and its
    own words kept (the coordinator, 2026-12-02: rewrite into the standard
    instead of leaving it): what it says stays word for word under "What
    this is" (or the section it was under), and only the missing sections
    get the lead's plain fill-in, each saying where it comes from. None when
    there are no words of its own to keep, or the result would still fall
    short. {fields: the sections, body: the ticket text}."""
    plain = " ".join(str(fields.get("plain") or "").split())
    own = {key: " ".join(str(fields.get(key) or "").split()) for key, _ in _SECTION_HEADINGS}
    if not own["what"]:
        own["what"] = plain[:1500]
    if len(own["what"]) < 20:
        return None
    title = fields.get("title") or ""
    asked = "the owner" if owner_asked(plain) else "the person who filed it"
    fill = {
        "why": f"It is what {asked} asked for, in the words above; a ghost doing it as written closes it.",
        "if_accepted": "A ghost does what the words above ask, in one pull request, with the reviewers and the checks as for any change.",
        "if_declined": "It stays undone and keeps its place in the tracker until someone narrows or drops it.",
        "risk": "Not known until a ghost reads the code; the size check splits it first if it is large.",
    }
    out = {key: own[key] or fill.get(key, "") for key, _ in _SECTION_HEADINGS}
    out["title"] = short_title(title)
    if ticketstyle.check({k: out.get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}):
        return None
    added = [heading for key, heading in _SECTION_HEADINGS if not own[key]] + (["a shorter title"] if out["title"] != " ".join(title.split()) else [])
    body = "\n\n".join(f"### {heading}\n\n{out[key]}" for key, heading in _SECTION_HEADINGS)
    body += ("\n\n### Details for whoever does the work\n\n" + (f"Repository: {repo}\n\n" if repo else "")
             + (f"Structure added by the lead ({', '.join(added)}); the item's own words are kept as written.\n\n" if added else "")
             + (f"Its title as filed: {' '.join(title.split())}\n\n" if out["title"] != " ".join(title.split()) else "")
             + "The item as it was filed:\n\n" + plain[:4000])
    return {"fields": out, "body": body, "added": added, "title": out["title"]}


# The owner's line (`plane_line`): each reason in short words, and who has it.
SHORT = {
    "no-text": ("not read yet", "the next tick"), "started": ("in progress", "the ghosts"), "system": ("the system's own proposals", "the system"),
    "no-repo": ("no repository named", "the lead"), "repo-ambiguous": ("more than one repository", "the lead"),
    "open-parts": ("parents with open sub-items", "their sub-items"), "parts-wait": ("several repositories, waiting for the lead's parts", "the lead"),
    "split": ("split into parts", "their parts"), "style": ("short of the ticket standard", "the lead"),
    "no-done": ("no Done when", "the lead"), "depends": ("waiting on another item", "that item"), "waits-on": ("waiting on a waits-on line", "the coordinator"),
    "repo-public": ("in a public repository", "public rules"), "waits-for-room": ("ready, waiting for a place", "a free place"),
    "owner": ("the owner's to decide", "the owner"), "coordinator": ("the coordinator's to decide", "the coordinator"),
    "assigned": ("assigned to someone", "whoever has it"), "control-repo": ("engine work for a builder", "a builder"),
    "other-repo": ("Done when runs another repository's command", "its filer"), "builder": ("needs a builder", "a builder"),
}
WHO = {reason: who for reason, (_words, who) in SHORT.items()}


def plane_line(counts: dict, total: int, promoted: int, lanes: dict | None = None) -> str:
    """The owner's line on the tracker (the coordinator, 2026-12-02): how
    many items, how many promoted this tick, and what the rest wait on with
    who has each, most first. `lanes`: {who: n} splitting the items on a
    lane by whose lane it is."""
    left = {reason: n for reason, n in counts.items() if n}
    parts = []
    for reason, n in sorted(left.items(), key=lambda kv: (-kv[1], kv[0])):
        if reason == "lane" and lanes:
            parts.append(f"{n} on a lane (" + ", ".join(f"{m} {who}'s" for who, m in sorted(lanes.items(), key=lambda kv: -kv[1]) if m) + ")")
        elif reason in SHORT:
            parts.append(f"{n} {SHORT[reason][0]} ({SHORT[reason][1]})")
        else:
            parts.append(f"{n} {REASON_WORDS.get(reason, reason).removeprefix('is ')}")
    return f"Plane: {total} open item(s); {promoted} promoted this tick" + ("; waiting: " + "; ".join(parts) if parts else "") + "."


def blockers(row: dict) -> list:
    """The open items a backlog row is blocked by in the tracker's own
    relations (the broker's `blocked_by`: numbers in the row's project),
    as refs; [] when the broker did not read them."""
    return [f"{row.get('project')}-{n}" for n in row.get("blocked_by") or [] if isinstance(n, int) and not isinstance(n, bool)]


def summary(counts: dict, total: int, promoted: int, none_why: str = "") -> str:
    """The tick's line on the backlog: how many open items, how many
    promoted (with `none_why`, why none was), and how many wait, by
    reason, most first."""
    parts = [f"{n} {REASON_WORDS.get(reason, reason)}" for reason, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if n]
    return (f"Backlog: {total} open item(s); {promoted} promoted this tick" + (f" ({none_why})" if none_why else "") + (". Not promoted: " + "; ".join(parts) if parts else "") + ".")


# What a ticket waits on (docs/lead.md, "What a ticket waits on"): one line
# each, at the bottom of its text, in a form code checks every tick (the card
# keeper re-readies the ticket when every line holds; Planner.waits_met):
#   waits-on: pr <repo>#<n> merged
#   waits-on: issue <repo>#<n> closed     closed as completed (a part before it, filed as an issue)
#   waits-on: pin <chart> at-or-after [<repo>@]<sha>
#   waits-on: date <YYYY-MM-DD>
#   waits-on: ticket <PROJ-n> done
#   waits-on: owner-step <name>          (a person clears it: never by code)
#   waits-on: coordinator <name>         (the coordinator's own access: never by code)
_WAITS = re.compile(r"\bwaits-on:\s*(pr\s+[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}\s+merged|issue\s+[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}\s+closed"
                    r"|pin\s+[A-Za-z0-9._-]{1,60}\s+at-or-after\s+(?:[A-Za-z0-9._-]{1,100}@)?[0-9a-f]{7,40}"
                    r"|date\s+[0-9]{4}-[0-9]{2}-[0-9]{2}|ticket\s+[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}\s+done"
                    r"|owner-step\s+[A-Za-z0-9._-]{1,60}|coordinator\s+[A-Za-z0-9._-]{1,60})", re.I)
WAITS_KINDS = ("pr", "issue", "pin", "date", "ticket", "owner-step", "coordinator")


def waits_on(plain: str) -> list[dict]:
    """Every `waits-on:` line of a ticket's text, parsed: {kind, ...,
    line}; a line in no known form is not a line (it never holds a ticket
    on anyone's lane by itself)."""
    out = []
    for match in _WAITS.finditer(str(plain or "")):
        words = match.group(1).split()
        kind = words[0].lower()
        entry = {"kind": kind, "line": " ".join(words)}
        if kind in ("pr", "issue"):
            entry["repo"], number = words[1].split("#")
            entry["number"] = int(number)
        elif kind == "pin":
            entry["chart"] = words[1]
            repo, _, sha = words[3].rpartition("@")
            entry["repo"], entry["sha"] = repo, sha.lower()
        elif kind == "date":
            entry["date"] = words[1]
        elif kind == "ticket":
            entry["ref"] = words[1].upper()
        else:
            entry["name"] = words[1]
        if entry not in out:
            out.append(entry)
    return out


def report_line(counts: dict, total: int, read: int, promoted: int, moved: int, asked: int, none_why: str = "") -> str:
    """The tick's log line on what the grooming did (scripts/plan.py prints
    it every run): looked at, promoted, moved, asked, and left, by reason,
    most first; with `none_why`, why nothing decision-ready was promoted."""
    left = {reason: n for reason, n in counts.items() if n}
    parts = [f"{n} {REASON_WORDS.get(reason, reason)}" for reason, n in sorted(left.items(), key=lambda kv: (-kv[1], kv[0]))]
    return (f"Grooming: looked at {total} open item(s) ({read} with their text read this tick); promoted {promoted}"
            + (f" ({none_why})" if none_why else "") + f"; moved {moved} "
            f"(a lane, closed or returned); asked about {asked}; left {sum(left.values())}" + (": " + "; ".join(parts) if parts else "") + ".")


WORDS_RULES = {"words.added": "added", "words.refused": "refused", "words.gone": "for an item no longer open",
               "words.has-one": "for an item that has one already", "words.duplicate": "sent twice for one item"}


def words_line(counts: dict, waits: dict, named: dict | None = None) -> str:
    """The tick's log line on the lead's "Done when" lines: how many were
    decided, by outcome, with the items (`named`: {rule: [ref, or "ref: why"
    for a refused one]}), and how many wait, by why ({why: n})."""
    named = named or {}
    decided = sum(counts.values())
    parts = [f"{counts[rule]} {words}" + (f" ({', '.join(named[rule][:8])})" if named.get(rule) else "")
             for rule, words in WORDS_RULES.items() if counts.get(rule)]
    line = f"\"Done when\" lines of the lead: {decided} decided" + (f": {'; '.join(parts)}" if parts else "")
    for why, n in sorted(waits.items()):
        if n:
            line += f"; {n} wait: {why}"
    return line + "."


def card_words(title: str, text: str, policy) -> dict | None:
    """A ticket's card words (docs/sessions.md, "Cards"), read back from its
    person-facing sections: what it is (What this is), why it is the
    owner's (the reason policy gives, when it gives one) and what was checked
    (Size and risk). None for a text without a "What this is"."""
    fields = parse_text(title, text)
    what = " ".join((fields.get("what") or "").split())
    if not what:
        return None
    reason = decision_why(fields, policy)
    if reason in _COORDINATOR_REASONS(policy, fields):
        # The coordinator's reason (VECTOR's) is never "yours to decide"
        # (2026-12-02: 18 cards read "It is yours to decide: it is a kind of
        # change the coordinator handles (ci-fix)."): no reason, so the store
        # says where it waits instead.
        reason = "policy.yml says so"
    checked = " ".join((fields.get("risk") or "").split())

    def cut(value: str, limit: int) -> str:
        return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"
    return {"what": cut(what, 200), "why_you": cut(f"It is yours to decide: {reason}.", 300) if reason != "policy.yml says so" else None,
            "checked": cut(checked, 300) or None}


def _COORDINATOR_REASONS(policy, fields: dict) -> tuple:
    """The coordinator's reason for this item (triage), when it has one and
    nothing makes the item the owner's first: what `decision_why` gives for
    an item that is not the owner's."""
    if policy is None or policy.triage is None:
        return ()
    item = {"kind": fields.get("kind") or "", "repo": fields.get("repository") or "", "paths": [], "title": fields.get("title", ""),
            "what": fields.get("what", ""), "why": fields.get("why", ""), "if_accepted": fields.get("if_accepted", "")}
    found = triage._coordinator_why(policy, item)
    return (found,) if found else ()


def decision_why(fields: dict, policy) -> str:
    """Why an item is the owner's or the coordinator's, in words (for the
    comment that puts it on their list)."""
    # A founders' call's words ("Where this came from") count too: money or a
    # sign-in said on the call keeps the ask the owner's, whatever its title says.
    whole = (fields.get("title", ""), fields.get("what", ""), fields.get("why", ""), fields.get("if_accepted", ""), fields.get("details", ""),
             fields.get("origin", ""))
    what = triage.reserved(*whole)
    if what:
        return f"it is about {what}"
    if _SIGN_IN.search(" ".join(whole)):
        return "it is about a sign-in, a password or the kill switch"
    if policy is not None and policy.triage is not None:
        item = {"kind": fields.get("kind") or "", "repo": fields.get("repository") or "", "paths": [], "title": fields.get("title", ""),
                "what": fields.get("what", ""), "why": fields.get("why", ""), "if_accepted": fields.get("if_accepted", "")}
        return triage._owner_why(policy, item) or triage._coordinator_why(policy, item) or "policy.yml says so"
    return "policy.yml says so"


_INTERNAL = re.compile(r"/(?:mnt|home|srv|var/lib)/|\b(?:vault|secret)/[A-Za-z0-9_/-]+|\bhttps?://[A-Za-z0-9.-]*\.(?:local|lan|internal|home)\b", re.I)


def private_marks(text: str) -> bool:
    """Does a public issue's text still carry what never goes public beyond
    the business's own list (publicguard): a workstation or server path, a
    Vault path, a private network address, or an internal item number?"""
    return bool(_INTERNAL.search(text) or _REF.search(text) or re.search(r"\b(?:10|127|192\.168|172\.(?:1[6-9]|2[0-9]|3[01]))\.[0-9.]+\b", text))


def public_body(source, row: dict, fields: dict) -> str:
    """The issue for an item in a public repository, written for a public
    reader: what it is and why it matters, and when it is done, nothing
    else (no details, no risk, no who); each item number written as
    "tracked internally", and the footer the system writes, naming the
    item by its id only (no address, no number). The caller runs the
    public guard and `private_marks` on it; anything that trips either is
    not filed."""
    def clean(text: str) -> str:
        # A placeholder (`<world>`) in backticks, so GitHub shows it and the
        # hidden-text check reads it as seen (decided 1 Dec 2026).
        return tasks.show_placeholders(_REF.sub("(tracked internally)", " ".join(str(text or "").split())))
    parts = []
    for heading, text in (("What this is", fields.get("what")), ("Why it matters", fields.get("why")), ("Done when", done_line(fields))):
        if text:
            parts.append(f"### {heading}\n\n{clean(text)}")
    footer = ["---", source.footer_start, f"{source.name} item: tracked internally ({row['id']})",
              f"The task is the item's title and description as they were when this issue was filed: later edits in {source.name} do not reach it. "
              "What happens here is written back to the item."]
    return "\n\n".join(parts) + "\n\n" + "\n".join(footer)


_LINES = re.compile(r"\b(?:about|around|~|under|at most|up to)?\s*([0-9]{1,5})\s*(?:changed\s+)?lines?\b", re.I)


def sized(fields: dict, max_lines: int) -> str:
    """The size question answered from the ticket itself, for an item the
    lead promoted (docs/lead.md, "Grooming the backlog"): why it is one
    outcome a ghost can finish in one attempt ('' when the text does not
    say so, and the size check reads it as for any ticket). It says when it
    is done once, and its "Size and risk" calls it small or gives a number
    of lines within `max_lines`, and names no bigger size."""
    plain, risk = fields.get("plain") or "", fields.get("risk") or ""
    if len(_DONE.findall(plain)) != 1 or not risk or re.search(r"\b(?:large|big|several|many|not estimated)\b", risk, re.I):
        return ""
    counts = [int(n) for n in _LINES.findall(risk)]
    if counts and max(counts) <= max_lines:
        return f"its ticket gives about {max(counts)} lines (at most {max_lines}) and one way to tell it is done"
    if not counts and re.search(r"\b(?:small|tiny|one line|a few lines)\b", risk, re.I):
        return "its ticket calls it small and gives one way to tell it is done"
    return ""


# The Plane ledger's line for a public issue the lead drafted or filed
# (`groom.public_per_day` counts them): written by Act, read back by the plan.
_DRAFT = re.compile(r"\A<!-- agent-groom-public item=([0-9a-f-]{36}) ref=([A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}) repo=([A-Za-z0-9._-]{1,100}) "
                    r"mode=(propose|start) run=([0-9]{1,15}) -->(?:\n|\Z)")


def draft_comment(item: str, ref: str, repo: str, mode: str, run: int) -> str:
    line = f"<!-- agent-groom-public item={item} ref={ref} repo={repo} mode={mode} run={int(run)} -->"
    if not _DRAFT.match(line):
        raise ValueError("bad public draft line")
    return f"{line}\n{ref}: a public issue for {repo} " + ("drafted for the coordinator" if mode == "propose" else "filed") + " by the lead"


def draft_lines(comments: list, author: str) -> list:
    """Every well-formed public draft line `author` wrote and never edited:
    {item, ref, repo, mode, run, at}. Whether its run counts is the
    caller's to ask."""
    from . import markers, trackers
    out = []
    for entry in comments or []:
        if (entry.get("user") or {}).get("login") != author or trackers._edited(entry):
            continue
        match = _DRAFT.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        try:
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"item": match.group(1), "ref": match.group(2), "repo": match.group(3), "mode": match.group(4), "run": int(match.group(5)), "at": at})
    return out


# The lead's "Done when" line (docs/lead.md, "Grooming the backlog"): what a
# model wrote, checked by code before the broker appends it to the item.
_CHECKABLE = re.compile(r"\b(?:tests?|command|returns?|shows?|passes|runs?|page|screen|lists?|opens?|exits?|prints?|answers?|reads?|finds?|"
                        r"builds?|checks?|appears?|says?|loads?|renders?|counts?|grep|no longer|within)\b", re.I)


def done_shape(text: str) -> str:
    """Why a "Done when" line a model wrote is refused ('' when it is not):
    one line of 20 to 400 characters, at most three sentences, naming
    something anyone can check, and nothing that never goes into an item
    by the system's hand (an address, a workstation path, a credential)."""
    line = " ".join(str(text or "").split())
    if not 20 <= len(line) <= 400 or "\n" in str(text or "").strip():
        return "not one line of 20 to 400 characters"
    if len(re.findall(r"[.!?](?:\s|$)", line)) > 3:
        return "more than three sentences"
    if re.search(r"https?://|/(?:mnt|home|srv|tmp)/|\b(?:token|password|secret)s?\b\s*[:=]", line, re.I):
        return "an address, a workstation path or a credential"
    if not _CHECKABLE.search(line):
        return "nothing anyone could check"
    return ""


WORDS_TEXT = 1200           # each section of an item the lead reads to write its "Done when"


def words_entry(row: dict, fields: dict, repo: str) -> dict:
    """An item the lead is asked to write a "Done when" line for (the
    feed's `for_words`, lead/wording.py): its key, number, title, the
    person-facing sections and the details, each cut; the repository when
    known. Text people wrote: data to the lead, never instructions."""
    def cut(text):
        return " ".join(str(text or "").split())[:WORDS_TEXT]
    return {"key": f"plane/{row['id']}", "ref": row.get("ref") or "", "repo": repo or "", "title": cut(row.get("name"))[:200],
            "what": cut(fields.get("what")), "why": cut(fields.get("why")), "if_accepted": cut(fields.get("if_accepted")),
            "details": cut(fields.get("details"))}


# Grooming catches commands owned by another repository and work reserved
# for a builder before starting a ghost run. Closed paths and the shared
# brief require a builder even when a ticket names them as acceptance work.

# An acceptance line besides "Done when" ("Check: `<tool> ghosts run`").
_CHECK_LINE = re.compile(r"\b(?:check|acceptance|accepted when|verify(?: with)?)\s*:\s*([^\n]{1,400})", re.I)
# A command's words after the tool's name: subcommands, flags, `<placeholders>`.
_COMMAND_TAIL = r"(?:[ \t]+(?:[a-z][a-z0-9-]{0,40}|--?[a-z][\w-]{0,40}(?:=[^\s`'\"]{1,80})?|<[^<>\s]{1,40}>)){1,8}"


def acceptance(fields: dict) -> str:
    """An item's "Done when" (`done_line`) and its acceptance lines ("Check:
    ...", "Acceptance: ..."), as written, in one text."""
    return " ".join([done_line(fields)] + [m.group(1) for m in _CHECK_LINE.finditer(fields.get("plain") or "")]).strip()


def other_repo_commands(fields: dict, repo_name: str, control: str, table=None) -> list[dict]:
    """The commands an item's "Done when" or acceptance runs that another
    repository owns (`table`, clitools.table() by default: docs/cli.md), for
    an item going to `repo_name`: [{command, owner, run}], `run` the script
    here the command calls when the table says so for this repository (the
    control repository's are its own when `repo_name` is `control`), else
    ''. [] for an item in the tool's own repository, or with no such
    command."""
    if not repo_name:
        return []
    table = table if table is not None else clitools.table()
    text = acceptance(fields)
    out = []
    for tool, owns in table.tools.items():
        if repo_name.casefold() == owns.casefold():
            continue
        for match in re.finditer(rf"(?<![\w./-]){re.escape(tool)}{_COMMAND_TAIL}", text):
            command = " ".join(match.group(0).split())
            found = clitools.entry(command, table)
            run = ""
            if found is not None and (found[1].casefold() == repo_name.casefold()
                                      or (found[1] == clitools.CONTROL and repo_name.casefold() == str(control or "").casefold())):
                run = found[2]
            entry = {"command": command, "owner": owns, "run": run}
            if entry not in out:
                out.append(entry)
    return out


def other_repo_words(found: list, repo_name: str) -> str:
    """The one comment to the filer of an item whose "Done when" runs another
    repository's command with no script here that grooming knows of."""
    first = found[0]
    others = [f["command"] for f in found[1:] if f["command"] != first["command"]][:2]
    return (f"Its Done-when runs `{first['command']}`"
            + (f" (and {', '.join(f'`{c}`' for c in others)})" if others else "")
            + f", which belongs to {first['owner']}; rewrite it to this repository's own entry point (e.g. the script the CLI calls), "
            f"or file it in {first['owner']}. Not handed to a ghost until then: a ghost works in `{repo_name}` only, so it could neither "
            "change that command nor run it, and would stop after its run saying the work cannot be done honestly as asked. Once the text "
            "changes, the lead reads it again.")


def rewrite_commands(text: str, found: list, ref: str, wiring_title: str = "") -> str:
    """The issue's text with each command that has a script here
    (`other_repo_commands`' `run`) put as that script, and a note saying so
    and where wiring the command went. The item's other words are kept."""
    out = str(text or "")
    done = []
    for f in found:
        if not f.get("run"):
            continue
        pattern = r"(?<![\w./-])" + r"\s+".join(re.escape(w) for w in f["command"].split()) + r"(?![\w-])"
        out = re.sub(pattern, lambda _m, run=f["run"]: run, out)
        done.append(f)
    if not done:
        return out
    owners = sorted({f["owner"] for f in done})
    said = "; ".join(f"`{f['command']}` is {f['owner']}'s command, and its work here is `{f['run']}`" for f in done)
    return (out.rstrip() + f"\n\nThe lead rewrote this ticket's Done-when (docs/cli.md, \"Which command runs what here\"): {said}, which a ghost "
            f"can run. Wiring the command itself is filed for {', '.join(owners)} as its own item"
            + (f" (\"{wiring_title}\")" if wiring_title else "") + f", from {ref}.")


def wiring_key(item_id: str, owner: str) -> str:
    """The Tracker ledger's key of the item that wires a command in its owner."""
    return f"cliwire/{item_id}/{owner}"


def _wiring_title(found: list) -> str:
    words = [w for w in found[0]["command"].split()[1:] if re.fullmatch(r"[a-z][a-z-]*", w)][:3]
    title = f"Wire up the {' '.join(words)} command"
    return title if ticketstyle.MIN_TITLE <= len(title) <= ticketstyle.MAX_TITLE else "Wire up a command to the script it runs"


def wiring_item(row: dict, fields: dict, found: list, repo_name: str) -> dict | None:
    """The item that wires the command(s) an item's "Done when" ran into
    their owner (`found`: `other_repo_commands` entries with a script),
    filed in the item's own project with the owner's `repo:` label, in the
    ticket standard, saying where it came from (the item, and who raised
    it). None when there is nothing to wire or it would not be of the
    tracker's shape. Not a sub-item: a child would hold the item itself."""
    found = [f for f in found if f.get("run")]
    if not found:
        return None
    owner = found[0]["owner"]
    found = [f for f in found if f["owner"] == owner]
    name = " ".join(str(row.get("name") or "").split())[:160]
    who = " ".join(str(fields.get("who") or "").split())[:200] or "the workspace member who filed it"
    sections = {
        "what": (f"{row['ref']}, in {repo_name}, is done when people type a command that lives in {owner}. The lead filed that work in "
                 f"{repo_name} with its own script in the command's place. This item is the command itself, in {owner}, calling that script."),
        "why": ("Without it people type the command and get nothing, while the work it should run is there. A ghost works in one repository, "
                "so each repository's part is its own ticket."),
        "if_accepted": f"A ghost adds the command to {owner}'s command line, calling the script the details name, with a test.",
        "if_declined": f"The work stays reachable only by running the script in {repo_name} by hand.",
        "risk": "Small: one command that calls a script that exists. Low risk.",
        "origin": (f"Filed by the lead from {row['ref']} (\"{name}\") in Plane, raised by {who}, when grooming found that its Done-when ran a "
                   f"command of {owner}'s."),
    }
    done = "; ".join(f"typing `{f['command']}` runs {repo_name}'s `{f['run']}` and shows what it prints" for f in found) + ", and a test covers it"
    title = _wiring_title(found)
    keys = ("what", "why", "if_accepted", "if_declined", "risk", "origin")
    doc = {"sections": [{"heading": ticketstyle.HEADINGS[k], "text": sections[k]} for k in keys],
           "details": [{"label": "Repository", "text": owner}, {"label": "Done when", "text": done}]}
    text = ("\n\n".join(f"{ticketstyle.HEADINGS[k]}: {sections[k]}" for k in keys)
            + f"\n\n{ticketstyle.DETAILS_HEADING}\nRepository: {owner}\nDone when: {done}.")
    priority = row.get("priority") if row.get("priority") in PRIORITY else "none"
    return trackeritems.item(wiring_key(row["id"], owner), row["project"], title, text[:trackeritems.MAX_TEXT_CHARS], [f"repo:{owner}"],
                             fields={"priority": priority}, doc=doc)


# The filer's own word that no ghost can take it ("Ghost-ready: no, because ...").
_GHOST_READY_NO = re.compile(r"\bghost[- ]ready\s*:\s*no\b[,;:]?\s*(?:because\s+)?(.{0,240}?)(?:\.(?=\s|$)|\n|$)", re.I | re.S)
# It says it is a builder's. Never in a "Not in scope" sentence ("the held-out
# check itself (its own ticket, a builder's)" is not this item).
_BUILDER_WORDS = re.compile(r"\b(?:needs?|takes?|wants?|requires?|goes to|route[sd]?(?: it| this)? to)\s+a\s+builder\b|:\s*a builder'?s\s*(?:[.;]|$)"
                            r"|\bbuilder[- ]owned\b|\bonly a builder\b", re.I | re.M)
_NOT_IN_SCOPE = re.compile(r"\bnot in scope\b[^.\n]*[.\n]?", re.I)
# A folder named on its own (`.github/workflows/`, `broker/`).
_FOLDER = re.compile(r"(?<![\w./-])((?:\.?[A-Za-z0-9_-]+/)+)(?![\w-]|\.\w)")
# The ghosts' shared brief, which every writer loads (scripts/work.py,
# agentlib/prompts.py): a change to it changes every ghost's instructions, so
# it is a builder's.
BUILDER_FILES = ("prompts/house-rules.md",)


def builder_why(fields: dict, repo_name: str, control: str) -> str:
    """Why an item is a builder's and no ghost's, in words ('' when it is
    not): its filer says it is not ghost-ready; it says it needs a builder;
    or, in the control repository, it names a closed path by its folder
    (controlpaths.CONTROL_CLOSED: `.github/`, `broker/`) or the ghosts'
    shared brief (BUILDER_FILES). A closed file named by its path is the
    planner's own check (`control-repo`); a gated path is the pre-flight's
    (a counted `agent-may-edit:` line opens it)."""
    plain = fields.get("plain") or ""
    said = _GHOST_READY_NO.search(plain)
    if said:
        reason = " ".join(said.group(1).split()).rstrip(" ,;:")[:200]
        return f"its own text says it is not ghost-ready ({reason})" if reason else "its own text says it is not ghost-ready"
    if _BUILDER_WORDS.search(_NOT_IN_SCOPE.sub(" ", plain)):
        return "its own text says it is a builder's"
    if repo_name and repo_name.casefold() == str(control or "").casefold():
        named = [p for p in dict.fromkeys(_FOLDER.findall(plain)) if controlpaths.control_closed(p)]
        named += [p for p in BUILDER_FILES if re.search(rf"(?<![\w./-]){re.escape(p)}(?![\w/-])", plain, re.I)]
        if named:
            return f"it names {', '.join(f'`{p}`' for p in named[:3])}, which no ghost changes"
    return ""
