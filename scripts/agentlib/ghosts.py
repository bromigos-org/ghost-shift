"""Which ghost wears a session: the resolver (docs/ghosts.md).

A ghost is one of the cast: a job and a short, normal character name,
shown "Builder · Max" and called by its job (`@builder`). Decided
2026-12-06; the old lore roster stays in the universe and is never a ghost.
This is display data. Nothing decides by it: the planner computes it only
to write it down (the start lines in the `Runs` ledger carry
`ghost=<id>`), so the assignment is in the ledger and survives any rebuild
of the session store. The planner reads nothing of the store to do it
(tests/test_sessions_boundary.py): this module imports nothing of it.

Two files, both in this repository:

  * `ghosts/cast.json`, the cast: {cast_version, decided, ghosts: [{id,
    job, name, display, handle, gender, line, roles, icon, portrait,
    voice}], kinds, kinds_note, legacy, legacy_from}. One ghost per job;
    `roles` are the role keys the engine uses for that job (`coder` is the
    Builder's, `review.gate` the Gatekeeper's). `legacy` maps each id of
    the old roster to the ghost of its old role, so an old record reads as
    the new ghost. Only ids of `ghosts` are ever assigned: it is one of the
    four allowlists that keep anyone else off every surface. Its
    `identity_version` is the SHA-1 of the file's bytes.
  * `ghosts.yml`, the business's mapping (agentlib/config.py
    `parse_ghosts`): roster, lead, pins, roles, kind_roles, pool, exclude,
    work_roles, names. Optional; without it the cast's defaults apply.
    `names` renames a ghost's character for this business only.

The order, for one session: a pin for the job; the role map (the ids
`ghosts.yml` lists for the role); the cast (the ghost whose `roles` hold
the role). There is no rotation over the rest: the same job is always the
same named ghost. Within a step the candidates are put in id order and the
first is taken from the position `SHA-256("ghost.assign.v1|" + business +
"|" + session id) mod n`, going round from there past any ghost that is
already on another in-flight item (`skip`). A step whose candidates are
all busy gives way to the next; when no step has a free one, the first
step's choice stands. So every surface and every rerun computes the same
ghost from the same facts.

The session id is the store's anchored `ses_...` id. It is computed here
with the documented derivation (docs/sessions.md, "Ids") and not by
importing agentlib/sessionids.py, which the planner may not reach; a test
holds the two to the same answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

from . import config

__all__ = ["INDEX_FILE", "SETTINGS_FILE", "ASSIGNED_BY", "Registry", "RegistryError", "parse_index", "load", "session_ref", "tenant_slug",
           "fleet_anchor", "display", "need_of", "kind_of", "JOB_BRIEFS", "job_words", "GENERIC_KINDS", "DEFAULT_ROLE", "REVIEW_ROLE", "GATE_ROLE", "SCHEDULE_ROLE"]

INDEX_FILE = os.path.join("ghosts", "cast.json")
SETTINGS_FILE = "ghosts.yml"
ASSIGNED_BY = ("pin", "role", "registry", "rotation",
               # A ladder hand-off to a writer of another model family: a new ghost takes the ticket (agentlib/ladder.py).
               "handoff")
# A fleet task's role when the lead's task kind maps to none (`kind_roles`).
DEFAULT_ROLE = "coder"
REVIEW_ROLE = "reviewer"
# The gate reviewer's seat: the Gatekeeper (ghosts/cast.json `review.gate`).
GATE_ROLE = "gatekeeper"
SCHEDULE_ROLE = "ci_doctor"
MAX_INDEX_BYTES = 256 * 1024
_NAME_RE = re.compile(r"^[A-Z][A-Za-z'-]{0,23}$")
_JOB_RE = re.compile(r"^[A-Z][A-Za-z ]{0,23}$")
_HANDLE_RE = re.compile(r"^@[a-z][a-z-]{0,23}$")
_ICON_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_ROLE_KEY_RE = re.compile(r"^[a-z][a-z_]{0,39}(?:\.[a-z]+)?$")
_CAST_KEYS = {"id", "job", "name", "display", "handle", "gender", "line", "roles", "icon", "portrait", "voice"}
_FILE_KEYS = {"cast_version", "decided", "ghosts", "kinds", "kinds_note", "legacy", "legacy_from"}
_WORD_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


# What a ticket needs, from its own words (docs/ghosts.md, "Who gets which ghost"): the
# first rule that matches names the kind, and config.GHOST_KIND_ROLES (or ghosts.yml
# `kind_roles`) its role. A ticket no rule matches is the Builder's. Display only: the
# kind picks which ghost of the cast the work wears, nothing else. Order matters: a
# test of a screen is the Tester's, a red build the CI Doctor's before anything else.
_NEEDS = (
    ("ci", re.compile(r"\b(ci (is |stays )?(red|failing|broken)|red (build|ci|checks?)|flaky|the checks? (fail|stay red)|"
                      r"(fix|unbreak) (the )?(ci|build|workflow)|workflows?/[a-z0-9_.-]+\.ya?ml)\b", re.I)),
    ("security", re.compile(r"\b(secrets?|credentials?|vault|cve-\d+|vulnerab\w*|security|leak(ed|s)?|sign-?in tokens?|"
                            r"permissions? (check|audit)|rotate (the )?(key|token)s?)\b", re.I)),
    ("test", re.compile(r"^(test|tests|cover|assert|add (a |the )?tests?|write (a |the )?tests?)\b|\b(unit|integration|end-to-end|e2e|"
                        r"regression|fixture|smoke|upload|protected) tests?\b|\btests? (that|for|in ci|runnable|skipped|pass)\b|\btest suite\b|"
                        r"\bacceptance (test|run|check)s?\b|^run (the )?live .{0,60}\bacceptance\b", re.I)),
    ("release", re.compile(r"\b(release notes?|changelog|cut (a |the )?release|ship (a |the )?release|version bump|publish (the )?"
                           r"(package|release|build)|aur package|tag v?\d)\b", re.I)),
    ("ops", re.compile(r"\b(helm|chart|argo ?cd|ansible|kubernetes|k8s|kubectl|cluster|lab-infra|playbook|daemonset|"
                       r"(the )?runner pool|egress (proxy|allow-?list)|dns|router|backups?)\b|^provision\b", re.I)),
    # Architecture on a large design, and 3D or technical art (the Artist, with Blender), before screens and pictures.
    ("architecture", re.compile(r"^(specify|decide between|choose between|architect)\b|\b(architecture|adr|design doc|"
                                r"technical spec|rfc)\b|^design (the|a|an) [^.]{0,80}\b(system|protocol|service|pipeline|engine|store|"
                                r"schema|api|format)\b", re.I)),
    ("art", re.compile(r"\b(3d|blender|\.blend|glb|gltf|meshe?s?|turntables?|technical art|tech art|shaders?|sculpt\w*|"
                       r"rig(ged|ging)?|low-?poly|voxels?|hologram (model|render)s?|(3d|holo(gram)?) (model|asset|scene)s?)\b", re.I)),
    # Pictures, video and store assets (the media kit's work): the Designer's, before a word like "page" sends it elsewhere.
    ("media", re.compile(r"\b(re-?shoot|re-?draw|screenshots?|store listing|listing assets?|media (job|kit)|showcase|"
                         r"thumbnails?|banners?|hero (image|shot)|before-and-after|gifs?|trailer)\b", re.I)),
    ("design", re.compile(r"\b(design|redesign|re-?styl(e|es|ed|ing)|mock[- ]?ups?|renders?|screens?|layout|ui|ux|icons?|portraits?|sprites?|"
                          r"themes?|holo(grams?)?|animation|motion|look|styling|css|driftglass|palette|colou?rs?|fonts?|"
                          r"buttons?|hover( hints?)?|keyboard focus|visibly|accessib\w*|a11y|text alternatives)\b", re.I)),
    ("docs", re.compile(r"\b(docs?|documentation|the manual|user manual|readme|guides?|write-?up|blog( post)?|"
                        r"how-?to|faq|site copy|help text)\b|^document\b|^(write|draft) the (post|announcement|article)\b|^site:", re.I)),
    ("research", re.compile(r"^(research|investigate|compare|evaluate|survey|find out|look into|study|check whether)\b|\bresearch\b", re.I)),
    # The other jobs of the cast, from what the ticket asks first (its title's opening words), so a
    # feature that merely mentions a number or a plan stays the Builder's.
    ("analysis", re.compile(r"^(measure|count|quantify|benchmark|analy[sz]e|tally|estimate)\b|\b(cost report|usage report|"
                            r"billed (runner )?minutes|record (the )?scores?|by ci job)\b", re.I)),
    ("planning", re.compile(r"^(plan|draft a plan|write a plan|break down)\b|\b(roadmap|objectives|approve the goals)\b", re.I)),
    # Filing what the company decided or learned where it is found again: the Archivist's.
    ("archive", re.compile(r"^(archive|file away)\b|^bring .{0,80}\binto the company's (rules|records|dossiers?)\b|"
                           r"\b(write-?ups?|handoffs?|decisions) (into|as) (company )?dossiers?\b", re.I)),
    ("verify", re.compile(r"^(verify|confirm|prove)\b", re.I)),
    ("scout", re.compile(r"^(scout|map out|inventory|find every|find all)\b", re.I)),
)
# The Designer takes design tickets only: what a person sees (screens, visuals, layout, words on
# screen, art). A ticket the `media` or `design` rule matched that also names plumbing (CI and
# workflows, polling, streams and events, a backend, an API, a parser, config, the lead's context)
# is the Builder's, whatever screen it touches, unless the plumbing word only names the screen
# (`_names_plumbing`: "Redesign the Workflow screen" stays the Designer's). Measured
# 2026-12-22: 8 of 53 Designer tickets were plumbing, among them "Update UI to use event stream
# instead of polling" (control#4682), a CI workflow and desk streaming. Those rules are skipped and
# the rest are read as before.
# Only technical terms count; a word a screen may show by itself (a poll, a queue, a Configure or
# Subscribe button, events) counts only in a plumbing phrase. Hyphens and spaces are read alike.
_PLUMBING = re.compile(r"\b(ci|workflows?|github actions|pipelines?|runners?|polling|polled|poll(ing)? (loops?|intervals?|timers?)|"
                       r"event[- ]?streams?|event[- ]?bus(es)?|event[- ]?sources?|event[- ]?loops?|events? (feeds?|listeners?)|"
                       r"(server|backend|push)[- ]?(sent )?events?|(live|real[- ]?time|push) updates|"
                       r"subscri\w+ .{0,40}\b(to|for) (the )?(live |real[- ]?time )?(updates|events|changes|streams?|feeds?)|"
                       r"stream(s|ed|ing)?|sse|websockets?|listeners?|back[- ]?ends?|server[- ]?side|apis?|endpoints?|schemas?|"
                       r"databases?|migrations?|parsers?|config|configuration|retention|traces?|webhooks?|"
                       r"cron|daemons?|(job|task|message|work) queues?|caches?|ledgers?|memory records?|lead (context|briefs?))\b", re.I)
# A plumbing word that only names a screen does not count: one followed, at most two name words
# later, by a screen noun ("the Workflow screen", "the API keys page", "the pipelines as icons", "the
# CI dashboard"). A little word in between ("polling when the screen closes", "the job queue before
# the Lab screen loads") means the screen is not what the plumbing word names. Nor does any plumbing
# word count in a ticket that asks first for a redesign, a restyle or a mock-up of a screen
# ("Redesign screen for API keys"); "on the redesigned screen" later in a title asks for none.
_LINK_WORDS = r"(?:when|whenever|while|after|before|until|once|if|on|in|at|to|into|from|with|without|for|of|by|and|or|the|a|an|its|is|are|it)"
# What a screen's look is made of, after its name ("Fix API keys page layout").
_LOOK_WORDS = r"(?:layouts?|spacing|padding|margins?|alignment|colou?rs?|icons?|look|design|styling|themes?|fonts?|copy|labels?)"
_SCREEN_NOUNS = r"(?:screens?|pages?|panels?|tabs?|views?|dashboards?|windows?|menus?|sections?|cards?|buttons?|widgets?|icons?)"
# The screen noun is the name's last word: what follows it is the end, a mark, a link word or what the
# screen's look is made of ("Cache dashboard data in the UI" caches data; "Workflow screen: fix button
# spacing" is the screen's).
# Only spaces join a name's words: a bracket or a mark ends it ("API calls (Settings screen)").
_SCREEN_NOUN = re.compile(r"^(?: +(?!" + _LINK_WORDS + r"\b)[\w'’]+){0,2}? +(?:as +)?" + _SCREEN_NOUNS + r"\b(?=\W*$|\W*[,;:.()]|\W+(?:" + _LINK_WORDS + "|" + _LOOK_WORDS + r")\b)", re.I)
# The request's object: "the", "a", "of" and up to two name words before the screen noun, never a
# link word ("Redesign the API for dashboard widgets" redesigns an API). It covers the first clause
# only: plumbing after "and", "to", "with", a comma, a colon or a dash is work of its own.
# A plumbing word that opens the title as a verb is the request itself ("Cache UI icons", "Stream the
# board"); one that opens it as a name is not ("Workflow screen: fix button spacing").
_PLUMBING_VERB = re.compile(r"cache|stream|configure|migrate|parse|trace|queue", re.I)
_SCREEN_HEAD = r"\b(?=\W*$|\W*[,;:.()]|\W+(?:" + _LINK_WORDS + "|" + _LOOK_WORDS + r")\b)"
_DESIGN_VERB_ON_SCREEN = re.compile(r"^\W*(?:redesign|restyle|re style|mock ?ups?)\b(?: +(?:the|a|an|of)\b)*(?: +(?!" + _LINK_WORDS + r"\b)[\w'’]+){0,2}?"
                                    r" +" + _SCREEN_NOUNS + _SCREEN_HEAD, re.I)
_CLAUSE_END = re.compile(r"\s+(?:and|then|to|so|by|while|with)\s+|[,;:]|\s[-\u2013\u2014]\s", re.I)


def _names_plumbing(title: str, labels: str = "") -> bool:
    """Whether a ticket's title (hyphens read as spaces) names plumbing as
    the work, not only as the name of a screen; a plumbing label always
    does."""
    if _PLUMBING.search(labels):
        return True
    title = title.strip()
    if _DESIGN_VERB_ON_SCREEN.search(title):
        end = _CLAUSE_END.search(title)
        title = title[end.end():] if end else ""
    return any((hit.start() == 0 and _PLUMBING_VERB.fullmatch(hit.group(0))) or not _SCREEN_NOUN.match(title[hit.end():])
               for hit in _PLUMBING.finditer(title))


_VISUAL_KINDS = ("media", "design")
# What each job does differently, said to the writer of a work run the ticket gave that ghost
# (work.py `ghost_job_words`), so a specialist works as one and not as the Builder under
# another name. Fixed words, one or two sentences; the Builder's is the default prompt itself.
JOB_BRIEFS = {
    "designer": "Build screens to the approved design and the repository's design rules, never a look of your own. Render "
                "every screen you change, before and after, with the media kit, and put the pictures in the pull request: a "
                "visual change without its render is not done.",
    "tester": "Your work is tests: a test that fails on the bug or the missing behaviour and passes with the change. Run "
              "them for real and quote the pass line; never weaken, skip or delete an existing assertion.",
    "writer": "Write plain, exact words checked against the code and the lab as they are today: cite the file or command "
              "each claim rests on, and keep public text free of private names, hosts and ids.",
    "researcher": "Read the sources (this code, outside docs and projects) and bring back linked answers: every claim "
                  "with its link or path, what you could not confirm said as such. Change code only where the ticket asks.",
    "ops": "Change the lab only through this repository (charts, values, playbooks), never by hand. Run the chart's own "
           "tests and the repository's validate step and quote their pass lines; say what the change does once applied.",
    "security": "Treat secrets, sign-in and outside traffic as the subject: never print or commit a secret, prefer the "
                "narrowest grant, and name the risk each change removes or leaves.",
    "ci_doctor": "Read the failing check's own log first, fix the cause one change at a time, and prove the check green; "
                 "never quiet a check, retry blindly or mark a test flaky to pass.",
    "release": "Ship the release: version, changelog and release notes from the merged changes as they are, and the "
               "package checks passing.",
    "analyst": "Answer with numbers you computed from the real records, the query or script beside them so anyone can "
               "run it again, and say plainly what the numbers do not cover.",
    "architect": "Settle the design call before code: the options, the one you choose and why, what it costs and what "
                 "it rules out, written where the ticket says; build only what the decision needs.",
    "planner": "Turn the goal into a plan with a clear done contract: ordered steps a ghost can pass one by one, each "
               "with what proves it done.",
    "artist": "Make the 3D and technical art in Blender with the `blender-render` skill (on PATH in the amd64 shells): "
              "`inspect` a model first, then `still`, `turntable` or `convert`, and put its renders and its one "
              "`blender-render: {json}` line per command in the pull request. If `blender-render` is not on this shell, stop "
              "and say so; never fake a render.",
    "archivist": "File what the company decided or learned where it is found again: a company Dossier or rule, linked "
                 "both ways from where it came from; never delete, never share outside, and say what you filed where.",
    "verifier": "Match every claim to what really ran: run it, read the record, and say per claim whether it holds, "
                "with the command or link that shows it. Fix only what the ticket asks.",
    "scout": "Look around this code and the outside world and report what you found, with paths and links; change "
             "nothing the ticket does not ask for.",
}


# The lead's task kinds that say nothing about who does it: the ticket's words decide.
GENERIC_KINDS = ("fix", "feature", "chore")
_OPS_REPOS = ("lab-infra",)


def need_of(title, labels=(), repo: str | None = None) -> str | None:
    """What a ticket needs (`ci`, `security`, `test`, `release`, `ops`,
    `architecture`, `art`, `media`, `design`, `docs`, `research`,
    `analysis`, `planning`, `archive`, `verify`, `scout`), from its title, its
    labels and its repository; None when nothing says (the Builder's).
    Never `media` or `design` for a ticket whose plumbing words
    (`_PLUMBING`) are the work and not only a screen's name
    (`_names_plumbing`): the Designer's work is what a person sees."""
    label_words = " ".join(str(label).replace("-", " ") for label in labels or () if not str(label).startswith("repo:"))
    words = " ".join(" ".join(str(w) for w in [title or "", label_words]).split())[:600]
    # Hyphens inside a word read as spaces ("poll-loop"); a dash between words stays a clause mark.
    plumbing = _names_plumbing(re.sub(r"(?<=\w)-(?=\w)", " ", " ".join(str(title or "").split()))[:600], label_words)
    for kind, rule in _NEEDS:
        if kind in _VISUAL_KINDS and plumbing:
            continue
        if rule.search(words):
            return kind
    if str(repo or "").rsplit("/", 1)[-1] in _OPS_REPOS:
        return "ops"
    return None


def kind_of(lead_kind: str | None, title, labels=(), repo: str | None = None) -> str | None:
    """A ticket's kind for its ghost: the lead's task kind when it says who does
    it (docs, test, research), else what the ticket's words need, else the
    lead's (fix, feature, chore: the Builder's)."""
    if lead_kind and lead_kind not in GENERIC_KINDS:
        return lead_kind
    return need_of(title, labels, repo) or lead_kind


def job_words(registry: "Registry | None", ghost_id: str | None) -> str:
    """The writer's own job for this run, as its prompt says it: "You are
    Designer · Diego on this shift: …" and the job's brief (JOB_BRIEFS).
    '' for the Builder (the prompt is the Builder's already), the lead, an
    unknown ghost or no registry."""
    if registry is None or not ghost_id:
        return ""
    found = registry.resolve(ghost_id)
    brief = JOB_BRIEFS.get(found or "")
    if not found or not brief:
        return ""
    entry = registry.ghosts[found]
    return (f"\n\n## Your job on this shift\n\nYou are {entry['callsign']}, the company's {entry['job'].lower()}: {entry['line']} "
            f"This ticket was given to you because it needs that job. {brief}\n")


def display(job: str, name: str) -> str:
    """A ghost as every surface names it: "Builder · Max"."""
    return f"{job} \u00b7 {name}"


class RegistryError(config.ConfigError):
    """The identity index or ghosts.yml is not usable."""


# ------------------------------------------------------------------ ids

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def _anchored(kind: str, tenant: str, anchor: str) -> str:
    """The store's anchored id (docs/sessions.md "Ids"): the first 130 bits
    of SHA-256("<type>.v1|" + tenant + "|" + anchor), in lowercase
    Crockford base32. The same answer as agentlib/sessionids.anchored."""
    number = int.from_bytes(hashlib.sha256(f"{kind}.v1|{tenant}|{anchor}".encode("utf-8")).digest(), "big") >> (256 - 130)
    out = []
    for _ in range(26):
        out.append(_ALPHABET[number & 31])
        number >>= 5
    return f"{kind}_" + "".join(reversed(out))


def session_ref(slug: str, anchor: str) -> str:
    """The session's `ses_...` id for a tenant slug and an anchor."""
    return _anchored("ses", _anchored("tnt", "", slug), anchor)


def tenant_slug(business: str) -> str:
    """business.yml's `business` as the account broker names it, which is
    the store's tenant: lower case, every other character a hyphen (the
    same as scripts/session_tick.py `broker_name`)."""
    out = "".join(c if c.isalnum() and c.isascii() else "-" for c in business.lower()).strip("-")
    return out or "business"


def fleet_anchor(repo_id, issue, lead_request: str | None = None, plane_item: str | None = None) -> str | None:
    """A fleet task's session anchor, the first known of: the lead's request
    id, the Plane item, the issue under its repository's number (as
    agentlib/sessions.Context.anchor). None when none is known."""
    if lead_request:
        return f"lead:{lead_request}"
    if plane_item:
        return f"plane:{plane_item}"
    if isinstance(repo_id, int) and not isinstance(repo_id, bool) and repo_id > 0 and isinstance(issue, int) and issue > 0:
        return f"github:{repo_id}#{issue}"
    return None


def _position(business: str, session: str) -> int:
    return int.from_bytes(hashlib.sha256(f"ghost.assign.v1|{business}|{session}".encode("utf-8")).digest(), "big")


# ---------------------------------------------------------------- the index

def parse_index(text: str) -> dict:
    """The cast (ghosts/cast.json): {identity_version, ghosts: {id: entry},
    kinds: {session kind: id}, legacy: {old id: id}}. Strict: anything out
    of shape refuses the whole file. Each entry carries `callsign`, its
    display ("Builder · Max"), which is what every older reader prints."""
    raw = text.encode("utf-8")
    if len(raw) > MAX_INDEX_BYTES:
        raise RegistryError(f"{INDEX_FILE} is larger than {MAX_INDEX_BYTES} bytes")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise RegistryError(f"{INDEX_FILE} is not JSON ({error})") from error
    if not isinstance(data, dict) or set(data) != _FILE_KEYS:
        raise RegistryError(f"{INDEX_FILE} must hold exactly {', '.join(sorted(_FILE_KEYS))}")
    ghosts = data["ghosts"]
    if not isinstance(ghosts, list) or not ghosts:
        raise RegistryError(f"{INDEX_FILE}: `ghosts` must be a list of ghosts")
    out: dict[str, dict] = {}
    names, roles_seen = set(), {}
    for entry in ghosts:
        if not isinstance(entry, dict) or set(entry) != _CAST_KEYS:
            raise RegistryError(f"{INDEX_FILE}: every ghost has exactly {', '.join(sorted(_CAST_KEYS))}")
        ghost_id = entry["id"]
        if not isinstance(ghost_id, str) or not config.GHOST_ID_RE.match(ghost_id):
            raise RegistryError(f"{INDEX_FILE}: {ghost_id!r} is not a ghost id")
        job, name = entry["job"], entry["name"]
        if not isinstance(job, str) or not _JOB_RE.match(job):
            raise RegistryError(f"{INDEX_FILE}: the job of {ghost_id} is out of shape")
        if not isinstance(name, str) or not (_NAME_RE.match(name) or (ghost_id == "vector" and name == "VECTOR")):
            raise RegistryError(f"{INDEX_FILE}: the name of {ghost_id} is out of shape")
        if entry["display"] != display(job, name):
            raise RegistryError(f"{INDEX_FILE}: the display of {ghost_id} must be \"{display(job, name)}\"")
        if not isinstance(entry["handle"], str) or not _HANDLE_RE.match(entry["handle"]):
            raise RegistryError(f"{INDEX_FILE}: the handle of {ghost_id} is out of shape")
        if not isinstance(entry["icon"], str) or not _ICON_RE.match(entry["icon"]):
            raise RegistryError(f"{INDEX_FILE}: the icon of {ghost_id} is out of shape")
        if not isinstance(entry["line"], str) or not 0 < len(entry["line"]) <= 120:
            raise RegistryError(f"{INDEX_FILE}: the line of {ghost_id} must be one short sentence")
        for key in ("portrait", "voice"):
            if entry[key] is not None and not (isinstance(entry[key], str) and 0 < len(entry[key]) <= 200):
                raise RegistryError(f"{INDEX_FILE}: `{key}` of {ghost_id} is a path or null")
        roles = entry["roles"]
        if not isinstance(roles, list) or not roles or not all(isinstance(r, str) and _ROLE_KEY_RE.match(r) for r in roles):
            raise RegistryError(f"{INDEX_FILE}: the roles of {ghost_id} must be a list of role keys")
        for role in roles:
            if role in roles_seen:
                raise RegistryError(f"{INDEX_FILE}: the role `{role}` is both {roles_seen[role]}'s and {ghost_id}'s")
            roles_seen[role] = ghost_id
        if ghost_id in out:
            raise RegistryError(f"{INDEX_FILE} names {ghost_id} twice")
        if name in names:
            raise RegistryError(f"{INDEX_FILE}: two ghosts are called {name}")
        names.add(name)
        out[ghost_id] = {"id": ghost_id, "job": job, "name": name, "callsign": display(job, name), "handle": entry["handle"],
                         "role": roles[0], "roles": tuple(roles), "icon": entry["icon"], "line": entry["line"],
                         "portrait": entry["portrait"], "voice": entry["voice"], "specialties": [entry["line"]], "voice_use": []}
    kinds, legacy = data["kinds"], data["legacy"]
    if not isinstance(kinds, dict) or not all(isinstance(k, str) and _WORD_RE.match(k) and v in out for k, v in kinds.items()):
        raise RegistryError(f"{INDEX_FILE}: `kinds` maps session kinds to ghosts of the cast")
    if not isinstance(legacy, dict) or not all(isinstance(k, str) and config.GHOST_ID_RE.match(k) and k not in out and v in out
                                               for k, v in legacy.items()):
        raise RegistryError(f"{INDEX_FILE}: `legacy` maps old roster ids (never a cast id) to ghosts of the cast")
    return {"identity_version": hashlib.sha1(raw).hexdigest(), "ghosts": out, "kinds": dict(kinds), "legacy": dict(legacy),
            "by_role": roles_seen}


class Registry:
    """The cast and the business's mapping, and the resolver over them."""

    def __init__(self, index: dict, settings: config.GhostSettings):
        self.identity_version = index["identity_version"]
        names = getattr(settings, "names", {}) or {}
        # A business may rename a ghost's character (ghosts.yml `names`); its job stays.
        self.ghosts: dict[str, dict] = {g: ({**e, "name": names[g], "callsign": display(e["job"], names[g])} if g in names else e)
                                        for g, e in index["ghosts"].items()}
        self.kinds: dict[str, str] = dict(index.get("kinds") or {})
        self.legacy: dict[str, str] = dict(index.get("legacy") or {})
        self.by_role: dict[str, str] = dict(index.get("by_role") or {g_role: g for g, e in self.ghosts.items() for g_role in e["roles"]})
        self.settings = settings

    @property
    def lead(self) -> str:
        return self.settings.lead

    def known(self, ghost_id) -> bool:
        return isinstance(ghost_id, str) and ghost_id in self.ghosts

    def resolve(self, ghost_id) -> str | None:
        """A cast id for an id of the cast or of the old roster (`legacy`), else None."""
        if self.known(ghost_id):
            return ghost_id
        return self.legacy.get(ghost_id) if isinstance(ghost_id, str) else None

    def callsign(self, ghost_id) -> str:
        """The ghost as every surface names it ("Builder · Max"); an old roster id reads as its new ghost; '' for none."""
        found = self.resolve(ghost_id)
        return self.ghosts[found]["callsign"] if found else ""

    def for_role(self, role: str | None) -> str | None:
        """The cast's ghost for a role key (`coder`, `review.gate`, `scribe`), or None."""
        return self.by_role.get(role or "")

    def for_kind(self, kind: str | None) -> str | None:
        """The ghost a session of this kind wears when nothing more specific names one (cast.json `kinds`)."""
        return self.kinds.get(kind or "")

    def role_words(self, role: str | None) -> str:
        """A role in words when no ghost can be named: the job of the role's ghost ("Reviewer"), else the role key in words."""
        found = self.for_role(role)
        if found:
            return self.ghosts[found]["job"]
        return (role or "ghost").replace("_", " ").replace(".", " ").capitalize()

    def record(self, ghost_id: str, assigned_by: str) -> dict:
        """The session's `ghost` as the store, the plan and the feed carry it."""
        if not self.known(ghost_id) or assigned_by not in ASSIGNED_BY:
            raise ValueError("not a ghost of the cast, or not a way of assigning one")
        return {"id": ghost_id, "roster": self.settings.roster, "assigned_by": assigned_by, "identity_version": self.identity_version}

    def _eligible(self, ghost_id: str, never) -> bool:
        return self.known(ghost_id) and ghost_id != self.lead and ghost_id not in self.settings.exclude and ghost_id not in never

    def assign(self, business: str, session: str, role: str, pin: str | None = None, skip=(), never=()) -> dict | None:
        """The ghost for one session or seat, or None when the mapping leaves
        nobody. `pin` is the pin's key (`review/gate`, `schedule/<id>`).
        `skip`: ghosts on other in-flight items (passed over when another is
        free). `never`: ghosts this seat may not have at all (the lead, the
        excluded, the gate's ghost for the second seat, the session's own
        author for a reviewer)."""
        never = set(never)
        pinned = self.settings.pins.get(pin) if pin else None
        if pinned and self._eligible(pinned, never):
            return self.record(pinned, "pin")
        steps = [("role", self.settings.roles.get(role, ()))]
        if self.settings.pool == "rotate":
            # The cast: the one ghost whose job holds the role. No rotation over the rest: the same job is always the
            # same named ghost (decided 2026-12-06).
            steps.append(("registry", [g for g, entry in self.ghosts.items() if role in entry["roles"]]))
        start = _position(business, session)
        fallback = None
        for assigned_by, candidates in steps:
            order = sorted({c for c in candidates if self._eligible(c, never)})
            if not order:
                continue
            first = start % len(order)
            ring = order[first:] + order[:first]
            if fallback is None:
                fallback = (ring[0], assigned_by)
            free = [c for c in ring if c not in skip]
            if free:
                return self.record(free[0], assigned_by)
        return self.record(*fallback) if fallback else None

    def works(self, ghost_id) -> bool:
        """Can this ghost be handed a ticket to write code for (an item
        assigned to it in the tracker, docs/plane.md)? A ghost of the index,
        not the lead, not excluded, whose role is one of ghosts.yml's
        `work_roles` (or one the lead's task kinds map to)."""
        return (self._eligible(ghost_id, ()) and bool(set(self.ghosts[ghost_id]["roles"]) & set(self.settings.work_roles)))

    def named(self, ghost_id: str) -> dict:
        """The session's `ghost` for one a person named in the tracker: kept
        as a pin (the store's word for a seat that always wears that
        ghost)."""
        return self.record(ghost_id, "pin")

    def role_for(self, kind: str | None) -> str:
        return self.settings.kind_roles.get(kind or "", DEFAULT_ROLE) if kind else DEFAULT_ROLE

    def fleet_task(self, business: str, anchor: str, kind: str | None = None, skip=()) -> dict | None:
        """A fleet task (new, fix, restart): the role for the lead's task
        kind, else `coder`. Kept for life: the planner reuses the ghost of
        the session's first start line, and calls this only for a session
        that has none."""
        return self.assign(business, session_ref(business, anchor), self.role_for(kind), skip=skip)

    def review(self, business: str, anchor: str, author: str | None = None) -> dict:
        """The two reviewer seats of a session: {gate, second}. The pin for
        the seat, else the Gatekeeper for the gate and the Reviewer for the
        second. The second seat never has the gate's ghost, and no seat has
        the session's own ghost. The system's own checks (`checks`) never
        wear a face."""
        session = session_ref(business, anchor)
        never = {author} if author else set()
        gate = self.assign(business, session, GATE_ROLE, "review/gate", never=never)
        second = self.assign(business, session, REVIEW_ROLE, "review/second", never=never | ({gate["id"]} if gate else set()))
        return {"gate": gate, "second": second}

    def schedule(self, business: str, schedule_id: str, role: str | None = None) -> dict | None:
        """A schedule: its pin, else the schedule's `ghost_role`, else
        `ci_doctor`. A schedule always wears the same face: no skip."""
        key = f"schedule/{schedule_id}"
        return self.assign(business, key, role or SCHEDULE_ROLE, key)

    def assistant(self) -> dict:
        """VECTOR's own standing session: always the lead, never rotated."""
        return self.record(self.lead, "pin")


def load(root: str | None = None) -> Registry:
    """The index and ghosts.yml of the checkout at `root` (this one by
    default). The index must be there; ghosts.yml may not be."""
    root = root or config.repo_root()
    try:
        with open(os.path.join(root, INDEX_FILE), encoding="utf-8") as handle:
            index = parse_index(handle.read(MAX_INDEX_BYTES + 1))
    except OSError as error:
        raise RegistryError(f"{INDEX_FILE} could not be read ({type(error).__name__})") from error
    text = None
    try:
        with open(os.path.join(root, SETTINGS_FILE), encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        pass
    except OSError as error:
        raise RegistryError(f"{SETTINGS_FILE} could not be read ({type(error).__name__})") from error
    return Registry(index, config.parse_ghosts(text, index["ghosts"]))


_FALLBACK: Registry | None = None


def _cached() -> Registry | None:
    global _FALLBACK
    if _FALLBACK is None:
        try:
            _FALLBACK = load()
        except (RegistryError, OSError):
            return None
    return _FALLBACK


def for_role(role: str | None) -> str:
    """The cast's ghost for a role, by name ("Gatekeeper · Grant" for
    `review.gate`), from this checkout's cast; the role's job when the cast
    can't be read or has no ghost for it (logged, `unnamed`)."""
    registry = _cached()
    found = registry.for_role(role) if registry else None
    return registry.callsign(found) if found else unnamed(role, "for_role")


def unnamed(role: str | None = None, where: str = "") -> str:
    """The words for a ghost whose identity is missing: never "a ghost". A
    missing identity is a bug (docs/ghosts.md, "Never a nameless ghost"):
    it is said on stderr, where the shift doctor reads the run's log, and
    the role's job stands in ("Reviewer"; "Builder" for a fleet task's
    writer, the default)."""
    import sys
    print(f"ghost_unnamed: no ghost for {role or DEFAULT_ROLE}{f' ({where})' if where else ''}", file=sys.stderr)
    registry = _cached()
    if registry is not None:
        return registry.role_words(role or DEFAULT_ROLE)
    return "Builder" if (role or DEFAULT_ROLE) in ("coder", "builder") else (role or DEFAULT_ROLE).replace("_", " ").capitalize()
