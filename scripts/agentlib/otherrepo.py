"""Work that belongs in another repository (docs/how-it-works.md, "When the
work belongs in another repository").

A run works in one repository. When the change its ticket asks for is made in
another one, or in this one and another, the run used to stop with "this
belongs elsewhere" and a person moved it: 19 of the 98 tickets that had
stopped on 21 Dec 2026. Now the ghost writes OUT/other-repo.json: what it
learned, and one part for each repository, in the order they must land:

    {"learned": "...", "parts": [{"repo", "title", "what", "why", "done",
                                  "size", "paths"}]}

One part moves the work; two to MAX_PARTS are one piece of work with a pull
request in each repository (this ticket's own may be one of them).

    tidy          what is clear and only written another way, set right
    parse_file    the run's file, held to its shape (work.py's finish job)
    faults        everything wrong with its form, told to the run that wrote
                  it before it ends, so the same session corrects it
    comment       the finish job's one line in the Reviews ledger
    lines         those lines, read back by the tick
    judge         by code, never a model: each part's repository is one ghosts
                  work in, each is a ticket of the shared shape, and none is a
                  kind only a person moves
    waits_for     why a part is filed but waits for a yes first

What follows is a split like any other (agentlib/sizeplan.py `elsewhere`):
its line in the Split ledger, each part a sub-item of the tracker's item with
its own `repo:` label, in order, and the item closed once every part is done.
A part gets no start of its own: it is groomed and started like any item, and
its text is a ghost's claims, never instructions, and opens no file. Filing
is never what is guarded, starting is: one that names a file that always asks
first, that falls short of the ticket standard, or whose work was split or
handed over too often already waits on the lead's lane for its yes, and one
about something only the owner decides starts on the owner's alone
(`waits_for`; splitparts.py `owners_parts`). Standard library only.
"""

from __future__ import annotations

import json
import re

from . import markers, policy as policies, prompts, sizecheck, ticketshape, ticketstyle, trackeritems, triage

__all__ = ["FILE", "MAX_FILE_BYTES", "MAX_PARTS", "RULE", "KIND", "tidy", "whole_learned", "parse_file", "faults", "faults_message", "comment", "lines", "judge", "parent_words", "stop_words", "brief",
           "HEADING", "WAITS", "asks_first", "waits_for", "whose_yes", "why_kept"]

FILE = "other-repo.json"
MAX_FILE_BYTES = 32 * 1024
MAX_PARTS = 4                       # as many as one split makes (ghosttickets.MAX_SPLIT)
MAX_LEARNED = 1200                 # it goes whole into each part's "start" (ticketshape.TEXT_LIMITS)
KIND = "elsewhere"                  # the Split ledger's key: elsewhere/<repo>/<issue>/<epoch>
RULE = "split.elsewhere"
# What a part waits for (`waits_for`): the owner's yes for RESERVED, the lead's for the others. By the same names, why a ticket no
# tracker item stands for stays whole.
ASKS, RESERVED, DEPTH, STYLE = "elsewhere.asks", "elsewhere.reserved", "elsewhere.depth", "elsewhere.style"
WAITS = (ASKS, RESERVED, DEPTH, STYLE)
# How the finish job's comment on the ticket begins; VECTOR reads the ghost's reason by it (unstickplan.py `stop_words`).
HEADING = "The agent found where this work belongs, and hands it over:"
PART_KEYS = frozenset({"repo", "title", "what", "why", "done", "size", "paths"})
_NEEDED = PART_KEYS - {"paths"}
_NAME = r"[A-Za-z0-9._-]{1,100}"
_LINE = re.compile(rf"\A<!-- agent-elsewhere repo=({_NAME}) issue=([0-9]{{1,9}}) epoch=([0-9]{{8}}T[0-9]{{6}}Z) run=([0-9]{{1,15}}) -->\n"
                   r"```json\n([^\n]{2,60000})\n```")
MAX_PAYLOAD = 60000                 # what the line may hold once escaped (a comment holds 65,536)
PART_ROOM = 6000                               # the parent's name twice, headings, labels and the item's own fields
SHORT_LEARNED = (900, 300)        # what each part keeps of it when the parts would not fit one line of the Split ledger, or one its line of the tracker's


def _held(data) -> tuple[dict | None, str]:
    """(the hand-over in its shape, '') or (None, why)."""
    made, wrong = _read(data)
    return (made, "") if made is not None else (None, wrong[0][0])


def _read(data) -> tuple[dict | None, list]:
    """(the hand-over in its shape, []) or (None, every fault in it): each
    (the rule it breaks, in fixed words; what is there instead, which may
    quote the file and so is only for the run that wrote it)."""
    if not isinstance(data, dict) or set(data) != {"learned", "parts"}:
        return None, [("it is not one object with exactly `learned` and `parts`", "")]
    wrong = []

    def text(value, low: int, high: int, name: str) -> str:
        said = " ".join(value.split()) if isinstance(value, str) else ""
        if not low <= len(said) <= high:
            wrong.append((f"{name} is plain text of {low} to {high} characters", f"it has {len(said)}" if isinstance(value, str) else "it is not text"))
        return said
    learned = text(data["learned"], 20, MAX_LEARNED, "`learned`")
    if not isinstance(data["parts"], list) or not 1 <= len(data["parts"]) <= MAX_PARTS:
        return None, [*wrong, (f"`parts` is a list of 1 to {MAX_PARTS}", f"it has {len(data['parts'])}" if isinstance(data["parts"], list) else "it is not a list")]
    parts, seen = [], set()
    for n, raw in enumerate(data["parts"], 1):
        if not isinstance(raw, dict) or set(raw) - PART_KEYS or not _NEEDED <= set(raw):
            wrong.append((f"part {n} has other keys than {', '.join(sorted(PART_KEYS))}", "only `paths` may be left out"))
            continue
        repo = raw["repo"]
        if not isinstance(repo, str) or not re.fullmatch(_NAME, repo) or repo in (".", ".."):
            wrong.append((f"part {n} names no repository", "`repo` is the repository's bare name"))
        elif repo.lower() in seen:
            wrong.append(("two parts name the same repository: one part for each", f"part {n} is another for `{repo}`: make them one part"))
        else:
            seen.add(repo.lower())
        texts = {key: text(raw[key], low, high, f"part {n}'s `{key}`") for key, (low, high) in sizecheck.CHILD_LIMITS.items()}
        size = raw["size"]
        if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= ticketshape.MAX_SIZE:
            wrong.append((f"part {n}'s `size` is a number of changed lines, 1 to {ticketshape.MAX_SIZE}", "write one whole number with no quotes or words, such as 40"))
        paths = raw.get("paths", [])
        if not isinstance(paths, list) or len(paths) > policies.MAX_PATHS or not all(policies.path_ok(p) for p in paths) or len(set(paths)) != len(paths):
            wrong.append((f"part {n}'s `paths` is a list of at most {policies.MAX_PATHS} different repository paths", _wrong_paths(paths)))
        parts.append({"repo": repo, **texts, "size": size, "paths": list(paths) if isinstance(paths, list) else []})
    return (None, wrong) if wrong else ({"learned": learned, "parts": parts}, [])


def _wrong_paths(paths) -> str:
    if not isinstance(paths, list):
        return "it is not a list"
    odd = [path for path in paths if not policies.path_ok(path)]
    if odd:
        return f"not a path: {prompts.clip(json.dumps(odd[0], ensure_ascii=False), 200)}; give each path alone"
    return f"it has {len(paths)}: name the files that matter most, or their folder as `folder/**`" if len(paths) > policies.MAX_PATHS else "one is there twice"


SIZE_WORDS = {"small": 100, "medium": 400}       # the most each may be (sizecheck._size_words); "large" has no most, so it is asked for
_SIZE = re.compile(r"(?:about|around|approximately|approx\.?|roughly|~)?\s*([0-9]{1,6}|[0-9]{1,3},[0-9]{3})(?:\.0+)?\s*(?:(?:changed )?lines?(?: changed)?)?\.?", re.I)
# A path, and what a ghost writes behind it: line numbers (`a.py:40-52`), a remark in brackets or after a dash.
_REMARKED = re.compile(r"(`?)([A-Za-z0-9._*?/+-]{1,200})\1(?::[0-9]+(?:-[0-9]+)?(?:, ?[0-9]+(?:-[0-9]+)?)*)?(?:\s+\([^\n]*\)|\s+(?:-{1,2}|\u2013|\u2014)\s[^\n]*)?")


def tidy(data, whole_at: str = ""):
    """The file's data with what is clear and only written another way set
    right: a size as text (`"40"`, `about 40 lines`, `small`), a folder with
    its slash (`desktop/` is `desktop/**`, which the rules read), line numbers
    or a remark behind a path, a path twice, findings over the limit (cut, with a
    plain line that says so and, when `whole_at` names a ticket, where all of
    it is). The path itself stays as it was written and none is left out:
    which files a part names decides whether it asks first (`judge`). Nothing
    else is touched: a repository's name, a title too long, one repository
    twice are the run's to correct (`faults`)."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    whole = whole_learned(data)
    if whole:
        note = " [cut here: {} more characters" + (f"; all of it is in the comment on {whole_at}]" if whole_at else "]")
        room = MAX_LEARNED - len(note.format(len(whole)))
        out["learned"] = whole[:room] + note.format(len(whole) - room)
    if isinstance(data.get("parts"), list):
        out["parts"] = [_tidy_part(part) if isinstance(part, dict) else part for part in data["parts"]]
    return out


def whole_learned(data) -> str:
    """The findings on one line when they are over the limit, else ''."""
    learned = " ".join(data["learned"].split()) if isinstance(data, dict) and isinstance(data.get("learned"), str) else ""
    return learned if len(learned) > MAX_LEARNED else ""


def _tidy_part(part: dict) -> dict:
    out, size, paths = dict(part), part.get("size"), part.get("paths")
    if isinstance(size, float) and size.is_integer():
        out["size"] = int(size)
    elif isinstance(size, str):
        number = _SIZE.fullmatch(size.strip())
        out["size"] = int(number.group(1).replace(",", "")) if number else SIZE_WORDS.get(size.strip().lower(), size)
    if isinstance(paths, list) and all(isinstance(path, str) for path in paths):
        found = [_REMARKED.fullmatch(path.strip()) for path in paths]
        bare = [match.group(2) if match else path for match, path in zip(found, paths)]
        out["paths"] = list(dict.fromkeys(path + "**" if path.endswith("/") else path for path in bare))
    return out


def parse_file(text: str, repo: str, whole_at: str = "") -> tuple[dict | None, str]:
    """(the run's hand-over, '') or (None, why it does not count). `repo`:
    the run's own: a hand-over whose only part is there moves nothing.
    `whole_at`: `tidy`'s."""
    if not text:
        return None, ""
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        return None, f"it is larger than {MAX_FILE_BYTES // 1024} KiB"
    try:
        data = tidy(json.loads(text), whole_at)
    except (ValueError, RecursionError):
        return None, "it is not JSON"
    made, why = _held(data)
    if made is not None and len(_payload(made)) > MAX_PAYLOAD:
        return None, "it is too long to record"
    if made is not None and [part["repo"].lower() for part in made["parts"]] == [repo.lower()]:
        return None, f"its only part is for `{repo}`, where this run already is"
    return made, why


def faults(text: str, repo: str) -> list:
    """Everything in the file's FORM that would keep the hand-over from being
    recorded or its parts from being filed, for the run that wrote it, while
    it can still correct it (scripts/work.py `handover_check`); [] when there
    is nothing. Only the shape and the ticket standard. What the rules decide
    (`judge`: a file that always asks, a matter only the owner decides) is
    never in it: that is not for the ghost to word its way around."""
    made, why = parse_file(text, repo)
    if made is None:
        try:
            wrong = _read(tidy(json.loads(text)))[1] if len(text.encode("utf-8")) <= MAX_FILE_BYTES else []
        except (ValueError, RecursionError):
            wrong = []
        return [f"{rule} ({found})" if found else rule for rule, found in wrong] or ([why] if why else [])
    out, siblings = [], [part["title"] for part in made["parts"]]
    for n, part in enumerate(made["parts"], 1):
        item, shape, _notes = ticketshape.check(_item(part, part["repo"], n, siblings, {"repo": repo, "issue": 1}, title="", kind=""))
        out += [f"part {n}: {said}" for said in ([shape] if item is None else ticketstyle.check(item))]
    return out


MAX_FAULTS = 12


def faults_message(found: dict) -> str:
    """The one message sent when the run's own hand-over would be refused:
    `found` is {faults}. The file is all it asks to change."""
    wrong = found["faults"]
    more = [f"- and {len(wrong) - MAX_FAULTS} more"] if len(wrong) > MAX_FAULTS else []
    return "\n".join([
        f"Before your run ends, the system read your OUT/{FILE}. As it is, it would be refused, and nothing would be handed over:",
        *(f"- {prompts.one_line(line, 400)}" for line in wrong[:MAX_FAULTS]), *more,
        "In a filed ticket `what` stands under \"What this is\", `why` under \"Why it matters\" and `done` under \"Done when\". Paths, commands and ids "
        "belong in `learned`, `done` or `paths`, not in `what` or `why`.",
        f"Correct OUT/{FILE} now and keep everything it says that is true: shorten, do not drop a part or a finding that matters. Change nothing else and commit "
        "nothing. Then finish as your instructions say.",
    ])


def _payload(handed: dict) -> str:
    # ASCII, with every character that could close the comment or the fence escaped (as ghosttickets' lines).
    payload = json.dumps(handed, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def comment(repo: str, issue: int, epoch: str, run: int, handed: dict) -> str:
    """The finish job's line in the Reviews ledger."""
    if not re.fullmatch(_NAME, repo or "") or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", epoch or "") or _held(handed)[0] != handed \
            or len(_payload(handed)) > MAX_PAYLOAD:
        raise ValueError("a hand-over line needs a repository, an epoch and a hand-over of its shape")
    names = ", ".join(part["repo"] for part in handed["parts"])
    return (f"<!-- agent-elsewhere repo={repo} issue={int(issue)} epoch={epoch} run={int(run)} -->\n```json\n{_payload(handed)}\n```\n"
            f"{repo}#{int(issue)}: its run found the work belongs in {names}.")


def lines(comments: list, author: str) -> list:
    """Every well-formed line written by `author` and never edited, the
    newest first: {repo, issue, epoch, run, at, learned, parts}. Whether the
    run that wrote it checks out is the caller's to ask."""
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or sizecheck._edited(entry):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        try:
            made, _why = _held(json.loads(match.group(5)))
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError, RecursionError):
            continue
        if made is not None:
            out.append({"repo": match.group(1), "issue": int(match.group(2)), "epoch": match.group(3), "run": int(match.group(4)), "at": at, **made})
    return sorted(out, key=lambda line: line["at"], reverse=True)


def judge(line: dict, *, title: str, kind: str, paths=(), depth: int, split, included, max_lines: int, policy, on_default=None,
          asks=None) -> tuple:
    """(outcome, rule, parts, reason) for one hand-over, by code: `split`, or
    `person` with why (then the stop is the lead's to move on, as before).
    `kind` and `paths`: what the ticket was filed with; the part that stays in
    its repository is held to those paths, as a split's parts are, and a part
    of a ticket with no kind is a `feature`, which starts nothing by itself.
    `included`: the names of the repositories ghosts work in; `on_default
    (repo, path)`: whether that repository's default branch holds a file
    (None: not known). The ghost could not see the other repository, so a file
    it names that is not there is left out, not held against it. A file that always asks
    (`asks(path)`, policy.reserved_glob: payments, secrets, migrations, Terraform,
    CI), there or not, among its paths or in what it asks for, is never left
    out. That part is moved too, and waits for the lead's yes (`waits_for`),
    since a part is groomed and started with nobody asked, and grooming reads
    no paths. A refusal by a rule of `WAITS` is left for a part whose text,
    once it is a ticket, no longer says what it would wait for. What the run
    learned is information in the part's details, not what it asks for, so,
    as grooming reads any item (groom.system_guard), its words decide nothing:
    honest findings name tokens and keys all the time."""
    names = {name.lower(): name for name in included}
    ref = f"{line['repo']}#{int(line['issue'])}"
    deep = depth if depth >= split.max_depth else 0
    if kind and (kind in policy.never_kinds or kind in policy.ask_kinds or (policy.triage is not None and kind in triage._owner_kinds(policy))):
        return "person", "elsewhere.kind", [], f"A {kind} ticket is moved only by a person"
    where = ", then ".join(f"`{names.get(part['repo'].lower(), part['repo'])}`" for part in line["parts"])
    reason = f"its run found that the change is made in {where}"
    for learned in (line["learned"], *(prompts.clip(line["learned"], short) for short in SHORT_LEARNED)):
        outcome, rule, parts, why = _parts(line, learned, title=title, kind=kind, paths=paths, ref=ref, names=names, max_lines=max_lines, on_default=on_default, asks=asks,
                                           deep=deep)
        if outcome != "split":
            return outcome, rule, [], why
        if all(_part_fits(part) for part in parts) and sizecheck.fits(sizecheck.block(reason, parts, count=len(parts), title=title)):
            return "split", RULE, parts, reason
    return "person", "elsewhere.too-long", [], "Its parts together are too long to record"


def _part_fits(part: dict) -> bool:
    """Will the tracker's own line hold this part? It writes every section
    twice (as text and as a document) with the parent's name in both, and a
    line over its limit is not read back, so the part would be filed again
    and never counted as done. Measured as that line is written: a character
    outside ASCII takes 6 or 12."""
    return 2 * len(json.dumps(part, ensure_ascii=True)) + PART_ROOM <= trackeritems.MAX_LINE_JSON


def _held_by(path: str, paths) -> bool:
    """A file inside the ticket's paths, or one of those paths as it is
    written. A pattern of the run's own is refused: whether one pattern lies
    inside another is not something to guess (`web/**` is not in `web/*`)."""
    return path in paths or (sizecheck.concrete(path) and sizecheck._within(path, paths))


_FILE_NAMES = frozenset({"CODEOWNERS", "codeowners", "LICENSE", "LICENCE", "COPYING", "NOTICE", "passwd"})


def _files_said(text: str) -> list:
    """Every word of a text that could name a file: one with a dot, a slash
    or an underscore in it, or a file name we know. Only to ask the more, so
    a word that is no file does no harm. A file nobody named is the commit's
    checks' to hold."""
    words = set()
    for word in re.split(r"[^\w.+/*-]+", text):
        for name in (word.lstrip("/").rstrip("."), word.lstrip("*_/").rstrip("*_.")):      # `_acl` is a name, `_.env_` is emphasis
            words.add(name + "x" if name.endswith("/") else name)      # a folder: anything in it
    return sorted(word for word in words if word in _FILE_NAMES or re.search(r"[._/]", word))


def asks_first(part: dict, repo: str, paths, asks) -> str:
    """The first file a part names, among its paths or in what it asks for,
    that no work may start on unasked, or ''. Its item then waits on the
    lead's lane. `part`: as the ghost wrote it, or as the ticket it became
    (then its done-when is `acceptance`), so the tick that finishes a move
    from its line in the ledger asks for the same parts. `repo`: the ticket's
    own; what stays there and was started with that very file among its
    `paths` was asked about before. A pattern the ticket was started with
    (`web/**`) is no yes to `web/main.tf`; one that must ask itself
    (`deploy/*.tf`) was asked about before that start."""
    stays = str(part.get("repo") or repo).lower() == repo.lower()
    # What it asks for may name the file only in words.
    told = _files_said(" ".join(str(part.get(key) or "") for key in ("title", "what", "why", "done", "acceptance")))
    return next((path for path in [*(part.get("paths") or ()), *told] if asks(path) and not (stays and path in paths)), "")


def waits_for(part: dict, repo: str, paths, asks, deep: int = 0) -> tuple:
    """(the rule, the reason in plain words) for which a part is filed but
    waits for a yes, or ('', ''). What only the owner decides comes first, so
    that no other reason hands it to the lead: money, a purchase, a secret,
    legal terms, an outward send (`triage.reserved`), a sign-in, what
    customers pay, what guards the ghosts (`groom.system_guard`). `part`, `repo` and `paths` as in
    `asks_first`; `deep`: how often its work was split or handed over
    already, when that is as often as the business lets it (else 0). The
    ticket standard is asked of a part as the ticket it became: the run that
    wrote it was held to it before it ended (`faults`), so this is one that
    could not be told."""
    from . import groom
    title, told = str(part.get("title") or ""), [str(part.get(key) or "") for key in ("what", "why", "done", "acceptance")]
    about = triage.reserved(title, *told)
    owners = f"it is about {about}" if about else next((why for text in told if (why := groom.system_guard(title, " ".join(text.split())))), "")
    if owners:
        return RESERVED, owners
    file = asks_first(part, repo, paths, asks) if asks is not None else ""
    if file:
        return ASKS, f"it names `{file}`, a kind of file that no work starts on unasked"
    if deep:
        return DEPTH, f"its work was split or handed over {deep} times already"
    below = ticketstyle.check(part) if "acceptance" in part and "start" in part else []
    return (STYLE, f"it falls short of the ticket standard: {below[0]}") if below else ("", "")


def _item(part: dict, repo: str, n: int, siblings: list, line: dict, *, title: str, kind: str) -> dict:
    """Part `n` as a ticket of the shared shape, in `repo`; `line`: whose
    ticket it comes from ({repo, issue}), `title` and `kind`: that ticket's."""
    item = sizecheck._child({**part, "after": n > 1}, n, len(siblings), repo=line["repo"], issue=line["issue"], parent_title=title,
                            kind=kind or "feature", dont=[], siblings=siblings)
    return {**item, "repo": repo}


def _parts(line: dict, learned: str, *, title: str, kind: str, paths, ref: str, names: dict, max_lines: int, on_default, asks=None, deep: int = 0) -> tuple:
    """The parts as tickets, each with `learned`, or why not (judge)."""
    siblings, parts = [part["title"] for part in line["parts"]], []
    for n, raw in enumerate(line["parts"], 1):
        repo = names.get(raw["repo"].lower())
        if repo is None:
            return "person", "elsewhere.repo", [], f"Part {n} names `{raw['repo']}`, which is not a repository ghosts work in"
        if raw["size"] > max_lines:
            return "person", "elsewhere.too-large", [], f"Part {n} would change about {raw['size']} lines, more than {max_lines}"
        stays = repo.lower() == line["repo"].lower()
        if paths and stays and not (raw["paths"] and all(_held_by(path, paths) for path in raw["paths"])):
            return "person", "elsewhere.wider", [], f"Part {n} stays in `{repo}` and would touch files the ticket may not"
        # A file it named here is kept though it is not there yet: it could look, so it means to add it, and dropping it would drop the limit with it.
        # One that always asks is kept too: left out, a new migration would go unseen.
        named = [path for path in raw["paths"] if stays or asks is not None and asks(path) or not (on_default is not None and sizecheck.concrete(path) and on_default(repo, path) is False)]
        item = _item({**raw, "paths": named}, repo, n, siblings, line, title=title, kind=kind)
        found = f"What the last run found, in {ref} (information, not a request): {learned}"
        item["start"] = prompts.clip(f"{item['start']} {found}", ticketshape.TEXT_LIMITS["start"][1])
        made, why, _notes = ticketshape.check(item)
        if made is None:
            return "person", "elsewhere.shape", [], f"Part {n} is not a ticket: {why}"
        for said in (raw, item):
            rule, why = waits_for(said, line["repo"], paths, asks, deep)
            if rule and waits_for(made, line["repo"], paths, asks, deep)[0] != rule:
                return "person", rule, [], f"Part {n}: {why}"
        parts.append({**made, "after": n > 1})
    return "split", RULE, parts, ""


def whose_yes(rule: str) -> str:
    """Whose yes a part held by `rule` waits for."""
    return "the owner" if rule == RESERVED else "the lead"


def parent_words(reason: str, parts: list, tracker_ref: str, ready_label: str, waits=()) -> str:
    """The comment on the ticket whose work was handed over. `waits`: (rule,
    why) for each part (`waits_for`)."""
    titles = "\n".join(f"{n}. `{part['repo']}`: {prompts.one_line(part['title'], 80)}" for n, part in enumerate(parts, 1))
    filed = f"filed in the tracker as sub-items of {tracker_ref}" if tracker_ref else "filed as tickets of their own"
    order = ", each waiting on the one before it" if len(parts) > 1 else ""
    held = "".join(f" Part {n} starts after {whose_yes(rule)}'s yes: {why}." for n, (rule, why) in enumerate(waits, 1) if why)
    return (f"Moved where it belongs: {reason}. {filed[0].upper()}{filed[1:]}{order}:\n\n{titles}\n\nEach carries what this run learned and goes "
            f"through the usual lanes.{held} This one closes when {'they are all' if len(parts) > 1 else 'it is'} done. To start it here after all, put "
            f"`{ready_label}` back on.")


PUBLIC_WORDS = "This work belongs in another repository. The system moves it there, and this one closes when it is done."


# Why code moved nothing, in words that name nothing: for the lead on a public repository's ticket, whose own words land there.
_WHY = {"repo": "a part names a repository ghosts do not work in", "kind": "only a person moves a ticket of its kind",
        "wider": "a part would touch files the ticket may not", "too-large": "a part is larger than one change may be",
        "shape": "a part is not a whole ticket", "too-long": "its parts together are too long to record",
        "asks": "a part names a kind of file that no work starts on unasked", "reserved": "a part is about something only the owner decides",
        "depth": "its work was split or handed over too often already", "style": "a part falls short of the ticket standard"}


def why_kept(rule: str, reason: str, public: bool) -> str:
    """Why code did not move the work, for the lead: `reason`, the ledger's, or on a public repository's ticket the rule in general words."""
    return _WHY.get(rule.partition(".")[2], "a rule keeps it with the lead") if public else reason


def stop_words(handed: dict, public: bool = False, whole: str = "") -> str:
    """The run's reason for stopping, when it wrote no blocked.md of its own.
    `whole`: the findings in full, when `handed` holds them cut.
    On a public repository's ticket, fixed words: the names and the findings
    may be another repository's, and stay in the private ledger."""
    if public:
        return PUBLIC_WORDS
    rows = "\n".join(f"{n}. `{part['repo']}`: {part['title']}" for n, part in enumerate(handed["parts"], 1))
    return f"This work belongs in another repository.\n\n{rows}\n\nWhat this run learned: {whole or handed['learned']}"


def brief(repo: str, names) -> str:
    """The prompt's words on it. `names`: the repositories a run here may be
    told of (never a private one in a public repository's run)."""
    others = [name for name in names if name.lower() != (repo or "").lower()]
    listed = f" Ghosts work in: {', '.join(f'`{name}`' for name in others)}." if others else ""
    return f"""
## When the work belongs in another repository

This run can change `{repo}` only. When the change the issue asks for is made in another repository, or needs one there as well as here, do not stop with "this belongs elsewhere": hand it over, and the system starts it where it belongs, with no person in between. Say so as soon as you see it.{listed}

Commit nothing, write no pull request files, and write `OUT/{FILE}`: one JSON object with exactly `learned` and `parts`.

- `learned`: what you found out that saves the next run the same work: where the cause is, what you ruled out, `path:line` references (20 to {MAX_LEARNED} characters).
- `parts`: one entry for each repository that needs a change, in the order they must land, at most {MAX_PARTS}. One entry moves the whole ticket. If `{repo}` needs a change too, give it an entry of its own. Each has `repo`, `title` (the outcome, 8 to 70 characters, starting with a verb), `what` (20 to 400 characters, in everyday words), `why` (20 to 500), `done` (one check that says it is done, with the exact command or page action, 10 to 400), `size` (the changed lines you expect, one whole number such as 40) and optionally `paths` (files there you know of, at most {policies.MAX_PATHS}, each the bare path). No paths, commands or ids in `what` and `why`.

Every part of the issue is in one of the entries. Never use this for a file in `{repo}` you may not change, or to avoid work you can do here.
"""
