"""No call to GitHub about a repository that has moved to the lab forge
(`home: forge` in projects.yml; docs/projects.md, "Where a repository lives").

A moved repository's copy on GitHub is only a copy: an answer from it is
stale, and a comment, a label or a merge written there is lost. A job that
hasn't learnt to ask the forge would do both without noticing, so the one
place this repo talks to GitHub (agentlib/github.py `GitHub._open`) asks
`Moved.why` first and refuses, unsent. A client made with `leftovers=True`
is not asked about a GET, nor about the two queries that say who wrote a
ticket: it is for reading what stayed behind on purpose, and it gets the
control repository's old tickets too. It writes nothing there.

The control repository is two things. Its code, pull requests and tickets move
with its `home`. The engine's runs, and its records (the ledgers, the status,
the digests: issues with a label `is_record` knows), stay where the engine
itself runs. So a job on GitHub (`AGENT_RUN_PLACE` isn't `forge`) goes on
asking GitHub for those after the control repository's code has moved, what a
run's job said of itself (its annotations) included, and for nothing else of
it. An issue there that is no record is a ticket's old copy.
Anybody who may label could put a record's label on one, so a record is also
written by the workflows' own account (`OURS`), which nobody else can be.

Where nothing has moved, nothing is refused. When projects.yml can't be read,
or doesn't list a repository while others have moved, nobody knows where it
lives and the call is refused as well, except to the control repository when
the file can't be read: the run's own record of that goes there.

A search is held to the repositories it names (`repo:`); one of the whole
organisation passes, and finds the copies too. `repositories/<number>/...` is how GitHub writes the next page of a list; a
read of one passes, since its first page was asked for by name. A write to
one is refused once anything has moved.
"""

from __future__ import annotations

import os
import re
import urllib.parse

from . import brokerclient, miniyaml, repohome

_REPOSITORY = re.compile(r"\brepository\s*\(([^)]*)\)")
_ARGUMENT = re.compile(r'\b(owner|name)\s*:\s*(?:"([^"]*)"|\$(\w+))')
_NUMBERED = re.compile(r"\bissue(?:OrPullRequest)?\s*\(\s*number\s*:\s*(?:(\d+)|\$(\w+))")
_LABELLED = re.compile(r"\bissues\s*\((?:[^)]*?)\blabels\s*:\s*\[\s*\$(\w+)\s*\]")
_WHOLE_LISTS = re.compile(r"\b(?:issues|pullRequests?|ref|refs|object|defaultBranchRef)\s*[({]")
_BY_ID = re.compile(r"\bnodes?\s*\(\s*ids?\b|\bresource\s*\(")
_REMARK = re.compile(r"#[^\n]*")
_SEARCHED = re.compile(r"""\brepo:["']?([^\s/"']+)/([^\s"']+)""", re.I)


# The engine's records in the control repository, by the labels of their issues (business.yml may name the first two another way).
RECORDS = frozenset({"agent-state", "digest", "desk-call"})


OURS = "github-actions[bot]"         # github.py ACTIONS_BOT: who opens each of them


def is_record(labels, own=RECORDS) -> bool:
    """Are these the labels (names, or GitHub's own objects) of one of the engine's records? `own`: the business's names for them.
    For what is asked for or made; of an issue that is there, `is_ours` says it."""
    names = {str(label.get("name") if isinstance(label, dict) else label) for label in labels or ()}
    return bool(names & own) or any(name.startswith("schedule:") for name in names)


def is_ours(row: dict, own=RECORDS) -> bool:
    """Is this issue, as GitHub gives it, one of the engine's records?"""
    return "pull_request" not in row and (row.get("user") or {}).get("login") == OURS and is_record(row.get("labels"), own)


def root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class Unsure(Exception):
    """An issue of the control repository nobody has said yet is a record or not (`number`), or a comment nobody has said the issue of (`comment`)."""

    def __init__(self, number: int = 0, comment: int = 0):
        super().__init__(f"#{number}" if number else f"comment {comment}")
        self.number, self.comment = number, comment


class Moved:
    """What projects.yml and business.yml in `where` say, read once."""

    def __init__(self, where: str | None = None):
        where = where or root()
        self.org, self.control, self.homes = "", "", None
        self._own = RECORDS
        self.known: dict = {}           # an issue of the control repository's number -> is it a record
        self.of: dict = {}              # a comment there -> its issue's number
        try:
            with open(os.path.join(where, "business.yml"), encoding="utf-8") as handle:
                business = miniyaml.loads(handle.read())
            self.org, self.control = str(business.get("org") or "").lower(), str(business.get("control_repo") or "").lower()
            labels = business.get("labels") if isinstance(business.get("labels"), dict) else {}
            self._own |= {str(labels[key]) for key in ("state", "digest") if labels.get(key)}
        except (OSError, UnicodeDecodeError, miniyaml.YamlError, AttributeError):
            pass                        # no organisation known: every repository is held to `homes`
        try:
            self.homes = repohome.load_homes(os.path.join(where, "projects.yml"))
        except repohome.ProjectsError:
            pass
        self.none = self.homes is not None and all(p.home == repohome.DEFAULT_HOME for p in self.homes.projects)

    def _why(self, owner: str, name: str) -> str:
        if self.org and owner.lower() != self.org:
            return ""                   # another account's: a public action, a person's own
        name = name.lower().removesuffix(".git")
        if self.homes is None and name == self.control:
            return ""
        home = repohome.home(self.homes, name)
        if home == repohome.DEFAULT_HOME:
            return ""
        if home is None:
            return f"nobody knows where {name} lives: projects.yml " + ("can't be read" if self.homes is None else "does not list it, and others have moved")
        return f"{name} lives on the lab forge; GitHub has only a copy"

    # ------------------------------------------------------------ the control repository's records and runs

    def is_record(self, labels) -> bool:
        return is_record(labels, self._own)

    def split(self, owner: str, name: str) -> bool:
        """Is this the control repository, moved, while the engine still runs on GitHub?"""
        return bool(self.control and self.org and owner.lower() == self.org and name.lower().removesuffix(".git") == self.control
                    and not brokerclient.on_forge() and self.homes is not None and repohome.home(self.homes, self.control) not in (None, repohome.DEFAULT_HOME))

    def learn(self, found):
        """What GitHub's own answer says of the control repository's issues. The answer, a list without the tickets' old copies in it."""
        kept = []
        for row in found if isinstance(found, list) else [found]:
            if isinstance(row, dict) and type(row.get("number")) is int and isinstance(row.get("labels"), list):
                self.known[row["number"]] = is_ours(row, self._own)
                if self.known[row["number"]]:
                    kept.append(row)
        return kept if isinstance(found, list) and self.split(self.org, self.control) else found

    def _record(self, number: int) -> bool:
        if number not in self.known:
            raise Unsure(number)
        return self.known[number]

    def _why_split(self, method: str, rest: list, body, query: str) -> str:
        """The same of the control repository's own half on GitHub. `rest`: the address after its name."""
        old = f"its code, pull requests and tickets live on the lab forge; {self.control} on GitHub has only the engine's runs and records"
        kind = rest[0].lower() if rest else ""
        if kind in ("actions", "labels") or (not rest and method.upper() == "GET"):
            return ""
        if kind == "check-runs" and rest[2:] == ["annotations"] and method.upper() == "GET":
            return ""                   # what a run's job said of itself, by the job's own number: part of the run
        if kind != "issues":
            return old
        if len(rest) == 1:
            if method.upper() == "POST":
                return "" if self.is_record(body.get("labels") if isinstance(body, dict) else ()) else old
            asked = [name for text in urllib.parse.parse_qs(query).get("labels", ()) for name in text.split(",")]
            return "" if self.is_record(asked) else old
        if rest[1].lower() == "comments":
            if method.upper() in ("GET", "HEAD"):
                return ""               # a ledger's line by its own number, or what changed since: nothing is lost by a look
            if len(rest) != 3 or not rest[2].isdigit():
                return old
            if int(rest[2]) not in self.of:
                raise Unsure(comment=int(rest[2]))
            return "" if self._record(self.of[int(rest[2])]) else old
        return "" if rest[1].isdigit() and self._record(int(rest[1])) else old

    def _why_split_query(self, asked: str, variables: dict) -> str:
        """`asked`: what a query wants of the control repository."""
        old = "a query about more of it than the engine's records"
        labelled = _LABELLED.findall(asked)
        if len(_WHOLE_LISTS.findall(asked)) != len(labelled) or not all(self.is_record([variables.get(name)]) for name in labelled):
            return old
        numbers = [plain or variables.get(name) for plain, name in _NUMBERED.findall(asked)]
        if not all(str(number or "").isdigit() for number in numbers) or not (numbers or labelled):
            return old
        return "" if all(self._record(int(number)) for number in numbers) else old

    def why(self, method: str, path: str, body=None, query: str = "") -> str:
        """Why this request may not go to GitHub, or ''. `path`: the URL's, under the API's own; `query`: what follows its `?`."""
        if self.none:
            return ""
        parts = [p for p in urllib.parse.unquote(urllib.parse.unquote(path)).split("/") if p not in ("", ".")]
        if ".." in parts:
            return "an address with `..` in it"
        if parts[:1] == ["graphql"]:
            return self._why_query(body if isinstance(body, dict) else {})
        kind = parts[0].lower() if parts else ""
        if kind == "repos" and len(parts) >= 3 and self.split(parts[1], parts[2]):
            return self._why_split(method, parts[3:], body, query)
        if kind == "repos" and len(parts) >= 3:
            return self._why(parts[1], parts[2])
        if kind == "repositories" and method.upper() not in ("GET", "HEAD"):
            return "a write to a repository by its number, which may have moved"
        if kind == "search":
            return self._first(found for text in urllib.parse.parse_qs(query).get("q", ()) for found in _SEARCHED.findall(text))
        return ""

    def pushed(self, url: str) -> str:
        """Why nothing may be pushed to this git address, or '': git asks nothing of the client that refuses the rest."""
        named = re.search(r"[/:]([^/:]+)/([^/:]+?)(?:\.git)?/?\Z", url) if not self.none and re.match(r"https?://|ssh://|git@", url) else None
        return self._why(named.group(1), named.group(2)) if named else ""

    def _first(self, named) -> str:
        return next((why for why in (self._why(owner, name) for owner, name in named) if why), "")

    def _why_query(self, body: dict) -> str:
        text = _REMARK.sub("", str(body.get("query") or ""))
        if re.search(r"\bmutation\b", text) or _BY_ID.search(text):
            return "a write or a read by a node's id, which doesn't say its repository"
        variables = body.get("variables") if isinstance(body.get("variables"), dict) else {}
        named, calls = [], list(_REPOSITORY.finditer(text))
        for n, call in enumerate(calls):
            said = {key: str(variables.get(variable) or "") if variable else plain for key, plain, variable in _ARGUMENT.findall(call.group(1))}
            if not said.get("owner") or not said.get("name"):
                return "a query that doesn't say its repository"
            if self.split(said["owner"], said["name"]):
                why = self._why_split_query(text[call.end():calls[n + 1].start() if n + 1 < len(calls) else len(text)], variables)
                if why:
                    return why
                continue
            named.append((said["owner"], said["name"]))
        return self._first(named)
