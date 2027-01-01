"""Who may let a change to a workflow file in: two reviewers of two AI
companies, or the owner (docs/security.md, "A workflow file").

The owner decided on 2026-12-21 that two approvals may merge the system's own
protected files, and kept secrets, sign-ins and who may approve. A workflow is
such a file. `judge` reads it before and after the change and takes nobody's
word. It lists what two approvals may let in, and everything else is the
owner's. Two approvals:

  - in any job that does not merge or approve: its steps. A line there needs no
    more than a line in the script it calls. An action or an image from outside
    is pinned, and in a job that holds something it is a release of a week ago.
    What a step that makes an App's token is given stays as it is;
  - a job's other settings (`_SETTINGS`: its condition, needs, env, outputs,
    matrix), when it holds nothing and no job that holds something waits for it,
    or when only a schedule, a person's hand or a push to the default branch
    starts the file. Never when a job that merges or approves waits for it;
  - a move to a runner we know, by its plain label;
  - fewer rights, a right that only reads, and `_LENT`;
  - a new job that holds nothing, a job or a workflow that goes, and another
    name or path where nobody else starts a job that holds something;
  - a start that lets nobody new in (`_starts`).

None of these when a value they may feed names a secret, an environment, an
image or a runner (`_Job.fed`). `writer`: no one approves it as it is, and the
writer can put it right alone (an action that is not pinned, a job that names
no rights). Both reviewers are told what the jobs hold and answer ASKS in
words. `cannot_tell`: the owner's only because code cannot tell; the log
counts them.

What a job holds: a secret (any but its own token), an environment (its
secrets and sign-ins), a right to write, or its caller's rights when another
workflow calls it. The rule reads one file: what another workflow or a script
in the repository does is the reviewers' to read.

Closed: it decides who may approve. It stands alone (approvals.py `FILES`):
the standard library and PyYAML.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

try:
    import yaml
except ImportError:             # an engine runner has none; the merge queue's image does, and its answer is the one that merges
    yaml = None

__all__ = ["TWO", "OWNER", "WRITER", "UNREAD", "ASKS", "judge"]

TWO, OWNER, WRITER, UNREAD = "two", "owner", "writer", "unread"
RELEASE_AGE = timedelta(days=7)
MAX_BYTES = 400_000
MAX_NODES = 60_000             # aliases expand: a small file can stand for a huge one

# What both reviewers must answer in words, by key (the ledger names it). A doubt is a no.
ASKS = {
    "required_check_weaker": "This workflow makes a required check. Does the change make that check weaker (tests, files or cases it no longer covers), and how?",
    "secret_leaves": "Could this change send a secret or right a job here holds, or anything made from one, somewhere new: an output, artifact, log, host, or a step running unreviewed code?",
    "lent_right": "This gives a job a small right to write. Does that job run a model or a pull request's own code, by itself or by any script it calls?",
    "merge_decision": "A job here merges or approves changes, or can write into a repository. Could this change make it merge or approve something it would not have before, or feed it another answer?",
}
# The rights of a job's own token two reviewers may add. Every other right to write is the owner's.
_LENT = {"issues", "pull-requests", "checks", "statuses", "actions"}
# What starts a workflow and brings nothing from anyone new.
_KNOWN_STARTS = {"schedule", "workflow_dispatch"}          # not merge_group: it runs a queued change before it is on the default branch

_FILE = re.compile(r"\.(?:github|forgejo|gitea)/workflows/[A-Za-z0-9._-]+\.ya?ml", re.I)
_TOP = {"name", "run-name", "on", "permissions", "env", "defaults", "concurrency", "jobs"}
_JOB = {"name", "permissions", "needs", "if", "runs-on", "environment", "concurrency", "outputs", "env", "defaults", "steps", "timeout-minutes",
        "strategy", "continue-on-error", "container", "services", "uses", "with", "secrets"}
_STEP = {"id", "if", "name", "uses", "run", "working-directory", "shell", "with", "env", "continue-on-error", "timeout-minutes"}
_EXPRESSION = re.compile(r"\$\{\{((?:'[^']*'|[^'])*?)\}\}", re.S)      # a `}}` inside its quotes does not end it
_SHORTEST = re.compile(r"\$\{\{(.*?)\}\}", re.S)                                  # for a reader that thinks it does
_OWN_TOKEN = re.compile(r"\bsecrets\s*(?:\.\s*GITHUB_TOKEN\b|\[\s*'GITHUB_TOKEN'\s*\])", re.I)
_SECRET = re.compile(r"\bsecrets\b", re.I)
_NAMED = re.compile(r"\bsecrets\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_-]*)|\[\s*'([A-Za-z_][A-Za-z0-9_-]*)'\s*\])", re.I)
_ALONE = re.compile(r"\s*secrets\s*(?:\.\s*|\[\s*')([A-Za-z_][A-Za-z0-9_-]*)(?:'\s*\])?\s*", re.I)
_QUOTED = re.compile(r"'(?:[^']|'')*'")
# Values this file has no say in: a setting, the repository's own name.
_FIXED = re.compile(r"\b(?:vars|secrets)\.[\w-]+|\bgithub\.(?:token|repository|repository_owner|server_url|api_url)\b(?!\.)|\brunner\.temp\b", re.I)
# ... and what the start says.
_STARTED = re.compile(r"\binputs\.[\w-]+|\bgithub\.(?:run_id|run_number|run_attempt|sha|actor|triggering_actor|event_name|ref|ref_name|ref_type|head_ref|base_ref)\b(?!\.)|\bgithub\.event\.[\w.-]+", re.I)
# Any other word of an expression but these comes from a job of this file.
_CONTEXT = re.compile(r"(?<![\w.-])(?!(?:true|false|null|contains|startsWith|endsWith|format|join|toJSON|fromJSON)\b)[A-Za-z_][\w-]*", re.I)
# A job's settings two approvals may change where nothing hangs on them (`judge`). Not here: its environment, what it calls.
_SETTINGS = {"name", "timeout-minutes", "concurrency", "if", "needs", "env", "outputs", "strategy", "continue-on-error", "defaults"}
_LABELS = {"name", "timeout-minutes", "concurrency"}        # ... and of those, the ones that feed no value
_SHA = re.compile(r"[0-9a-f]{40}")
_ACTION = re.compile(r"(?P<name>[A-Za-z0-9_-][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)+)@(?P<ref>[^\s@]+)")
_DIGEST = re.compile(r"docker://[^\s@]+@sha256:[0-9a-f]{64}")
_LEVELS = {"none": 0, "read": 1, "write": 2}
_HOSTED = re.compile(r"ubuntu-(?:latest|2[0-9]\.04)(?:-arm)?|windows-(?:latest|20[0-9]{2})|macos-(?:latest|1[0-9]|2[0-9])(?:-intel)?")
_OUTSIDE = ("pull_request_target", "workflow_run")      # they run main's copy, with its rights and its cache, for what an outsider sent
_THEIRS = re.compile(r"\bpr\s+checkout\b|refs/pull|\bpull/|head[_.]ref|head[._]sha|pull_request\.head", re.I)      # a pull request's own code
_MODEL = re.compile(r"claude|codex|openai|anthropic|gemini|litellm|ollama|llama|vllm|qwen|mistral|deepseek|\bgpt|\bghost\b|\bagent\b|\bmodel\b", re.I)
# What merges or approves, in what a job that holds something runs (its scripts and its actions' inputs).
_MERGES = re.compile(r"\bpr\s+(?:merge|review)\b|pulls/[^\n]+?/(?:merge|reviews)\b|/merges\b|mergePullRequest|enablePullRequestAutoMerge|addPullRequestReview"
                     # Straight into a branch: its ref moved, a file put or removed, a commit made on it. Not every spelling: `_writes_contents`.
                     r"|\bgit/refs/heads/|\b(?:PUT|DELETE)\b[^\n]*/contents/|/contents/[^\n]*\b(?:PUT|DELETE)\b|createCommitOnBranch|\bupdateRefs?\b|\bmergeBranch\b"
                     r"|\b(?:merge_queue|act|review|lab_pr)\.py\b|\bwork\.py[\"']?\s+[\"']?(?:(?:review|finish)\b|\$)|forge/pull\b|git\s+push\b[^\n]*(?:\s|:|/)(?:main|master)\b", re.I)
# What asks a reviewing model and reads its answer: the job that does it approves, whatever it holds.
_REVIEWS = re.compile(r"\b(?:work|review)\.py[\"']?\s+[\"']?(?:(?:gate|claude)\b|\$)")
# Characters a reviewer does not see, or sees in another order than they are read.
_UNSEEN = re.compile("[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\ufff9-\ufffb]|[\U000e0000-\U000e007f]")
_TYPED = re.compile(r"(?:|~|null|true|false|[-+]?[0-9.][0-9_a-fxob.:e+-]*|[-+]?\.(?:inf|nan))", re.I)


class _Cannot(Exception):
    """The file, or this part of it, cannot be read in one way only."""

    def __init__(self, why: str, line: int = 0):
        super().__init__(why)
        self.line = line


class _Text(str):
    """A value as written. `typed`: it stood without quotes and reads as a
    number, a yes or no, or nothing, so `3.10` is not `"3.10"`."""
    line = 0
    typed = False


class _Map(dict):
    line = 0
    path = ""           # a whole file's: where it stands

    def __init__(self):
        super().__init__()
        self.lines = {}


class _List(list):
    line = 0


class _Loader(yaml.SafeLoader if yaml else object):
    def compose_node(self, parent, index):
        event = self.peek_event()
        if getattr(event, "tag", None):
            raise _Cannot("a tag", event.start_mark.line + 1)
        return super().compose_node(parent, index)


def _tree(text: str) -> _Map:
    """The file as maps, lists and texts, each with its line. Anchors stand for
    what they name; a merge key, a key given twice, a tag or a second document
    could be read in two ways."""
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise _Cannot("it is too large to read")
    unseen = _UNSEEN.search(text) or re.search(r"\r(?!\n)|(?m:^%)", text)
    if unseen:
        raise _Cannot("it holds a character a reviewer does not see", text.count("\n", 0, unseen.start()) + 1)
    try:
        root = yaml.compose(text, Loader=_Loader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        raise _Cannot("it is not YAML every reader takes the same way", mark.line + 1 if mark else 0) from None
    except RecursionError:
        raise _Cannot("it is nested too deep") from None
    count = 0

    def build(node, depth=0):
        nonlocal count
        count += 1
        line = node.start_mark.line + 1
        if count > MAX_NODES or depth > 60:
            raise _Cannot("it is too large to read", line)
        if isinstance(node, yaml.ScalarNode):
            made = _Text(node.value)
            made.typed = node.style is None and bool(_TYPED.fullmatch(node.value))
        elif isinstance(node, yaml.SequenceNode):
            made = _List(build(n, depth + 1) for n in node.value)
        else:
            made = _Map()
            for key, value in node.value:
                at = key.start_mark.line + 1
                if not isinstance(key, yaml.ScalarNode) or key.value == "<<":
                    raise _Cannot("a merge key, or a key that is not a word", at)
                if key.value in made:
                    raise _Cannot(f"the key {key.value[:40]} is given twice", at)
                made[key.value] = build(value, depth + 1)
                made.lines[key.value] = at
        made.line = line
        return made
    if root is None:
        raise _Cannot("it is empty")
    tree = build(root)
    if not isinstance(tree, _Map):
        raise _Cannot("it is not a workflow")
    return tree


def _same(a, b) -> bool:
    """The order counts too: a matrix's decides which job is the first."""
    if isinstance(a, _Map) and isinstance(b, _Map):
        return list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, _List) and isinstance(b, _List):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, _Text) and isinstance(b, _Text):
        return str(a) == str(b) and a.typed == b.typed
    return a is None and b is None


def _texts(node):
    """Every text below a node, a map's keys included."""
    if isinstance(node, _Text):
        yield node
    elif isinstance(node, _List):
        for inner in node:
            yield from _texts(inner)
    elif isinstance(node, _Map):
        for key, inner in node.items():
            made = _Text(key)
            made.line = node.lines[key]
            yield made
            yield from _texts(inner)


def _inside(text: str) -> str:
    """What stands in a text's expressions, by either way to find where one ends."""
    return " ".join(_parts(text))


def _parts(text: str) -> list:
    return [*_EXPRESSION.findall(text), *_SHORTEST.findall(text)]


def _expressions(node) -> list:
    """The texts in a node that hold an expression: marked as one, or a condition, which needs no marks."""
    return [str(t) for t in _texts(node) if "${{" in t] + ([str(node["if"])] if isinstance(node, _Map) and "if" in node and "${{" not in str(node["if"]) else [])


def _open_ended(text: str) -> bool:
    return "${{" in _EXPRESSION.sub("", text) or "${{" in _SHORTEST.sub("", text)


class _Job:
    """What one job is, and what it holds: {what, exactly: (in words, line)}."""

    def __init__(self, key: str, body: _Map, top: _Map, token: str):
        self.key, self.body, self.line, self.top = key, body, top["jobs"].lines[key], top
        on = top["on"]
        self.called = "workflow_call" in ({str(on)} if isinstance(on, _Text) else {str(t) for t in on})
        self.holds: dict = {}
        self.sure: set = set()              # the secrets it reads in the plain form, `secrets.NAME` and nothing beside it
        self.said: dict = {}                # {what: the texts that name it}: any other form was held only if the same text stood there
        self._indexed: list = []            # the texts that read a secret by a name made as it runs
        self.rights: dict | None = {}       # {right: 1 to read, 2 to write}; None: code cannot tell
        self.unnamed = False
        self._secrets(top)
        if "environment" in body:
            self._environment(body["environment"], body.lines["environment"], top)
        self._rights(top, token)
        self.fed = self._fed()

    def _fed(self) -> set:
        """What the names of its secrets and environment, its image and its runner are made of: `start`, `jobs` (this one
        or another), and `names` when a job makes the name of a secret or an environment."""
        out = set()
        env = self.body.get("environment")
        for text in [*([env.get("name")] if isinstance(env, _Map) else [env]), *self._indexed]:
            out |= _made_of(text, "names")
        for key in ("runs-on", "container", "services", "uses"):
            for text in _texts(self.body.get(key)):
                out |= _made_of(text, "jobs")
        for _action, given in _minted(self):            # what an App's token may do is a right: made as it runs, it is as a secret's name
            for name, value in given.items():
                out |= _made_of(_Text(value), "names") if name.lower().startswith("permission") else set()
        return out

    def _secrets(self, top: _Map) -> None:
        bare = [self.body[k] for k in ("if",) if k in self.body] + [s["if"] for s in self.body.get("steps") or [] if "if" in s]
        steps = self.body.get("steps") or []
        whole_job = [v for k, v in self.body.items() if k != "steps"]
        for node, whole in [*((n, False) for n in (*whole_job, *steps)), *((top[k], False) for k in ("env", "defaults") if k in top), *((b, True) for b in bare)]:
            for text in _texts(node):
                names, some, every = _secrets_in([str(text)] if whole else _parts(text))
                self.sure |= {f"secret:{m[1].upper()}" for inside in ([str(text)] if whole else _EXPRESSION.findall(text)) if (m := _ALONE.fullmatch(inside))}
                self.sure |= {"secret:*"} if any(_secrets_in([inside])[2] for inside in ([str(text)] if whole else _EXPRESSION.findall(text))) else set()
                for what in (*(f"secret:{name}" for name in names), *(["secret:*"] if every else []), *([f"secret:?{text}"] if some or _open_ended(text) else [])):
                    self.said.setdefault(what, set()).add(str(text))
                for name in sorted(names):
                    self.holds.setdefault(f"secret:{name}", (f"the secret {name[:60]}", text.line))
                if every:
                    self.holds.setdefault("secret:*", ("every secret it can reach", text.line))
                if some or _open_ended(text):
                    self.holds.setdefault(f"secret:?{text}", ("a secret whose name is made as it runs", text.line))
                    self._indexed.append(_Text("${{" + text + "}}") if whole else text)
        if "secrets" in self.body and isinstance(self.body["secrets"], _Text):
            self.holds.setdefault("secret:*", ("every secret it can reach", self.body.lines["secrets"]))
            self.sure.add("secret:*")

    def _environment(self, said, line: int, top: _Map) -> None:
        name = said.get("name") if isinstance(said, _Map) else said
        text = str(name) if isinstance(name, _Text) else ""
        made = not text or "${{" in text
        self.holds[f"environment:{'?' if made else ''}{text}"] = ("an environment whose name is made as it runs" if made else f"the environment {_plain(said)}", line)

    def _rights(self, top: _Map, token: str) -> None:
        where = self.body if "permissions" in self.body else top if "permissions" in top else None
        if where is None:
            if self.called or token != "read":
                self.rights, self.unnamed = None, not self.called
                self.holds["rights:caller" if self.called else "rights:unnamed"] = ("the rights its caller has" if self.called else "the rights a job gets when none are named", self.line)
            else:
                self.rights = {"contents": 1}
            return
        said, line = where["permissions"], where.lines["permissions"]
        if isinstance(said, _Map):
            for name, level in said.items():
                if not isinstance(level, _Text) or level not in _LEVELS:
                    self.rights = None
                    self.holds[f"rights:{_bare(said)}"] = ("rights code cannot read", said.lines[name])
                    return
                self.rights[name] = _LEVELS[level]
                if level == "write":
                    self.holds[f"right:{name}"] = (_right(name), said.lines[name])
        elif said in ("read-all", "write-all", "{}", ""):
            self.rights = {"*": 1} if said == "read-all" else {"*": 2} if said == "write-all" else {}
            if said == "write-all":
                self.holds["right:*"] = (_right("*"), line)
        else:
            self.rights = None
            self.holds[f"rights:{_bare(said)}"] = ("rights code cannot read", line)

    def gains(self, old: "_Job | None") -> list:
        """[(what it may do now and could not before, in words; the line; whether two reviewers may lend it)]. A right
        to read is no gain."""
        had = {k for k in old.holds if not k.startswith("secret:")} | old.sure if old is not None else set()
        there = {text for texts in old.said.values() for text in texts} if old is not None else set()
        if old is not None and not _same(old.body.get("strategy"), self.body.get("strategy")):
            there = {text for text in there if "matrix" not in text.lower()}       # the same words, and the matrix makes another thing of them
        had |= {what for what, texts in self.said.items() if texts <= there}
        out = []
        every = "secret:*" in had
        for what, (words, line) in self.holds.items():
            if what in had or what.startswith("secret:") and every:      # it had them all
                continue
            name = what.partition(":")[2]
            if what.startswith("right:"):
                before = (old.rights if old is not None else None) or {}
                if max(before.get(name, 0), before.get("*", 0)) == 2:
                    continue                # less than everything it had
                out.append((words, line, name in _LENT))
            else:
                out.append((words, line, False))
        return out


def _made_of(text, by_job: str) -> set:
    """What the expressions in a text take their words from: nothing (`_FIXED`), `start`, or `by_job` and `jobs`."""
    if not isinstance(text, _Text) or "${{" not in text:
        return set()
    if _open_ended(text):
        return {by_job, "jobs", "start"}
    said = re.sub(r"\s*\.\s*", ".", re.sub(r"\s*\[\s*'([\w-]+)'\s*\]", r".\1", _inside(text)))
    said = re.sub(r"\bsecrets\s*(?=\[)", "", _FIXED.sub("''", _QUOTED.sub("''", said)), flags=re.I)
    left = _STARTED.sub("''", said)
    return ({"start"} if left != said else set()) | ({by_job, "jobs", "start"} if _CONTEXT.search(left) else set())


def _needs(job: _Map) -> list:
    return [str(n) for n in _texts(job["needs"])] if "needs" in job else []


def _secrets_in(parts: list) -> tuple[set, bool, bool]:
    """(the secrets some expressions name, whether one reads any by a name made as it runs or in a way code does not know,
    whether one is all of them and nothing else). The word in a text of its own (`'secrets.X'`) is none."""
    names, some, every = set(), False, False
    for inside in parts:
        inside = re.sub(r"(?<!secrets)\.secrets\b", ".", re.sub(r"\s*\.\s*", ".", inside), flags=re.I)      # `vars.secrets` is a setting of that name
        inside = _OWN_TOKEN.sub("", inside)
        inside = _QUOTED.sub(lambda m: m[0] if re.search(r"\bsecrets\s*\[\s*\Z", m.string[:m.start()], re.I) and re.fullmatch(r"'[A-Za-z_][\w-]*'", m[0]) else "''", inside)
        names |= {(a or b).upper() for a, b in _NAMED.findall(inside)}
        left = _QUOTED.sub("''", _NAMED.sub("", inside))
        if re.fullmatch(r"\s*toJSON\s*\(\s*secrets\s*\)\s*", left, re.I):
            every = True
        elif _SECRET.search(left):
            some = True
    return names, some, every


def _right(name: str) -> str:
    return "every right to write" if name == "*" else "an identity to sign in elsewhere with (id-token)" if name == "id-token" else f"the right to write {_plain(_Text(name))}"


def _bare(node):
    """A node without its lines, to compare or to keep as a word."""
    if isinstance(node, _Map):
        return {str(k): _bare(v) for k, v in node.items()}
    if isinstance(node, _List):
        return [_bare(v) for v in node]
    return None if node is None else ("bare", str(node)) if node.typed else str(node)      # `false` is no text, 'false' is one


def _plain(node) -> str:
    name = node.get("name") if isinstance(node, _Map) else node
    return re.sub(r"[^A-Za-z0-9 ._/-]", "?", str(name if isinstance(name, _Text) else "a job"))[:40]


class _File:
    def __init__(self, text: str, token: str, main: str = "main", path: str = ""):
        self.main = main
        self.rows = text.split("\n")
        self.top = top = _tree(text)
        top.path = path
        jobs = top.get("jobs")
        for node in (top, jobs, *(jobs.values() if isinstance(jobs, _Map) else ())):
            for key in node if isinstance(node, _Map) else ():
                if any(key != other and key.lower() == other.lower() for other in node):
                    raise _Cannot(f"the key {key[:40]} is given twice", node.lines[key])      # a reader may take both for one
        if not isinstance(jobs, _Map) or not jobs or "on" not in top:
            raise _Cannot("it names no jobs, or nothing that starts it")
        for name in top:
            if name not in _TOP:
                raise _Cannot(f"a setting this rule does not know ({name[:40]})", top.lines[name])
        for key, body in jobs.items():
            if not isinstance(body, _Map):
                raise _Cannot("a job that is not one", jobs.lines[key])
            for name in body:
                if name not in _JOB:
                    raise _Cannot(f"a setting this rule does not know ({name[:40]})", body.lines[name])
            steps = body.get("steps", _List())
            if not isinstance(steps, _List) or not all(isinstance(s, _Map) for s in steps):
                raise _Cannot("steps that are not a list", body.lines["steps"])
            for step in steps:
                for name in step:
                    if name not in _STEP:
                        raise _Cannot(f"a setting this rule does not know ({name[:40]})", step.lines[name])
        self.jobs = {key: _Job(key, body, top, token) for key, body in jobs.items()}

    def shown(self, line: int) -> str:
        if not 1 <= line <= len(self.rows):
            return ""
        return f"line {line}: `{re.sub(r'[^ -~]|`', '?', self.rows[line - 1].strip())[:120]}`"

    def triggers(self) -> dict:
        on = self.top["on"]
        if isinstance(on, _Text):
            return {str(on): None}
        if isinstance(on, _List):
            return {str(t): None for t in on}
        return dict(on)


class _Held(Exception):
    """Not on two approvals: who instead, why, and the line."""

    def __init__(self, who: str, why: str, line: int = 0, before: bool = False, cannot_tell: bool = False):
        super().__init__(why)
        self.who, self.line, self.before, self.cannot_tell = who, line, before, cannot_tell


_PATHS = {"paths", "paths-ignore"}         # they keep nobody out: whoever may start it can touch a listed file
_NAME_THEM = ". Give it a `permissions:` with what it needs (`contents: read`)"


def _name(job: _Job) -> str:
    return _plain(_Text(job.key))


def _known_runner(word: str, runners) -> bool:
    """Only a plain label. What a setting says can change without a review, so no setting is known."""
    return "${{" not in word and (bool(_HOSTED.fullmatch(word)) or any(word == r or r.endswith("*") and word.startswith(r[:-1]) for r in runners))


def _actions(old: _Job | None, new: _Job, released, now, own) -> None:
    """The actions a job did not use before: pinned, and in a job that holds something a release of a week ago."""
    left = [str(u) for u in _uses(old)] if old is not None else []
    used = {u for u in left if (m := _ACTION.fullmatch(u)) and _SHA.fullmatch(m.group("ref")) or _DIGEST.fullmatch(u)}
    for use in _uses(new):
        if str(use) in left:
            left.remove(str(use))           # as often as before, and no more
            continue
        if str(use) in used or use.startswith("./") or use == new.body.get("uses"):
            continue
        match = _ACTION.fullmatch(use)
        if match and match.group("name").split("/")[0].lower() in own:
            continue
        if not (match and _SHA.fullmatch(match.group("ref")) or _DIGEST.fullmatch(use)):
            raise _Held(WRITER, "a new or changed action is not pinned to a commit. Pin it (`owner/action@<40 characters>`), in a job that holds something to a release at least 7 days old", use.line)
        if not new.holds:
            continue
        ask = (lambda one: released("/".join(one.group("name").split("/")[:2]), one.group("ref"))) if match and released is not None else lambda one: None
        when, said = ask(match), f"the job {_plain(_Text(new.key))} holds {_said(new.holds)}, and the action it now uses"
        _aged(when, now, said, use.line)
        for one in (m for m in map(_ACTION.fullmatch, used) if m and match and m.group("name").lower() == match.group("name").lower()):
            then = ask(one)             # an older release may not know what the step tells it (`permission-contents: read`), and does more
            if then is None and "token" in one.group("name").lower() or then is not None and when < then:
                raise _Held(OWNER, f"{said} is an older release than before, or that is not known", use.line, cannot_tell=then is None)


_IMAGE = re.compile(r"(?P<name>[a-z0-9][a-z0-9._:/-]*?)(?::[A-Za-z0-9_][A-Za-z0-9_.-]*)?@(?P<digest>sha256:[0-9a-f]{64})")


def _run_in(node) -> tuple:
    """(the image, what it is started with but its env) of a job's container or service."""
    if isinstance(node, _Map):
        return str(node.get("image") or ""), {k: _bare(v) for k, v in node.items() if k not in ("image", "env")}
    return str(node or ""), {}


_HARMLESS = re.compile(r"""(?:\s*--(?:memory|cpus|shm-size|health-[a-z-]+)(?:=|\s+)(?:"[^"\\$]*"|'[^'\\$]*'|[^\s"'\\$-][^\s"'\\$]*))*\s*""")


def _reaches(node) -> tuple:
    """What a container is started with that may open the machine under it: its folders, and options but memory, CPU and health."""
    if not isinstance(node, _Map):
        return None, None
    said = node.get("options")
    return _bare(node.get("volumes")), None if said is None or isinstance(said, _Text) and _HARMLESS.fullmatch(str(said)) else _bare(said)


def _beside(job: _Job | None) -> dict:
    """{where: the container or service} of a job."""
    if job is None:
        return {}
    beside = job.body.get("services")
    return {**({"in": job.body["container"]} if "container" in job.body else {}), **({f"beside {k}": v for k, v in beside.items()} if isinstance(beside, _Map) else {})}


def _images(job: _Job | None) -> dict:
    """{where: image} of what a job runs in or beside, as the file names it."""
    if job is None:
        return {}
    beside = job.body.get("services")
    beside = {f"beside {k}": v for k, v in beside.items()} if isinstance(beside, _Map) else {"beside": beside} if beside is not None else {}
    return {where: _run_in(node)[0] for where, node in {**({"in": job.body["container"]} if "container" in job.body else {}), **beside}.items()}


def _image(name: str, new: _Job, was, now_is, line: int, released, now, images) -> None:
    """The image a job that holds something runs in or beside: one of our own by its digest, or the same one at a digest
    released a week ago. What it is started with stays."""
    (one, with_one), (two, with_two) = _run_in(was), _run_in(now_is)
    if with_one != with_two:
        raise _Held(OWNER, f"the job {name} holds {_said(new.holds)}, and what the image it runs in or beside is started with changes", line, cannot_tell=True)
    if one == two:
        return
    match, had = _IMAGE.fullmatch(two), re.split(r"@|:(?=[^/]*$)", one)[0]
    if match and any(match.group("name").startswith(i) for i in images):
        return
    if not match or had != match.group("name"):
        raise _Held(OWNER, f"the job {name} holds {_said(new.holds)}, and it runs in or beside another image", line)
    _aged(released(match.group("name"), match.group("digest")) if released is not None else None, now, f"the job {name} holds {_said(new.holds)}, and the image it now uses", line)


def _aged(when, now, said: str, line: int) -> None:
    if not isinstance(when, datetime) or when.tzinfo is None:
        raise _Held(OWNER, f"{said} is not known to be a published release", line, cannot_tell=True)
    if when > now - RELEASE_AGE:
        raise _Held(OWNER, f"{said} is a release less than 7 days old", line)


def _said(holds: dict) -> str:
    names = [words for words, _line in holds.values()]
    return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")

def _merges(job: _Job | None) -> list:
    """[(line, the step)] of what this job runs that merges or approves. A workflow or an action it calls says it by its
    name. Only a job that holds something can, or one that asks a reviewer and hands its answer on."""
    out = []
    if job is None:
        return out
    says = re.compile(f"{_MERGES.pattern}|{_REVIEWS.pattern}", re.I) if job.holds else _REVIEWS
    if job.holds and "uses" in job.body and re.search(r"merge|approve", str(job.body["uses"]), re.I):
        out.append((job.body.lines["uses"], job.body))
    for step in job.body.get("steps") or []:
        line = step.lines["uses"] if job.holds and "uses" in step and re.search(r"merge|approve", str(step["uses"]), re.I) else None
        for part in ("run", "with"):
            for text in _texts(step[part]) if part in step and line is None else ():
                joined = re.sub(r"\\\n|[\"'\\]", "", str(text))            # as a shell reads it: `ga"te"`, or a line that goes on
                rows = joined.split("\n") if says.search(joined) and not says.search(str(text)) else str(text).split("\n")
                line = next((text.line + n for n, row in enumerate(rows, 1 if len(rows) > 1 else 0) if says.search(row)), line)
        if line is not None:
            out.append((line, step))
    return out


def _writes_contents(job: _Job) -> bool:
    """Can this job write into a repository, with its own token or an App's? Then it can merge in ways no pattern of `_MERGES`
    finds (`git push origin HEAD`), so both reviewers answer `merge_decision` whatever its steps say."""
    if job.rights is None or 2 in (job.rights.get("contents"), job.rights.get("*")):
        return True
    for _action, given in _minted(job):
        said = " ".join(f"{k}: {v}" for k, v in given.items() if k.lower().startswith("permission")).lower()
        contents = re.search(r"contents\W+(\w+)", said)
        if not said or "${{" in said or "\\" in said or contents and contents[1] != "read":          # none named: all the App has
            return True
    return False


def _minted(job: _Job | None) -> list:
    """[(action, what it is given)] of the steps that make a token for an App: what that token may do stands there, and nowhere
    in the job's own rights."""
    steps = (job.body.get("steps") or []) if job is not None else []
    return [(str(s["uses"]).split("@")[0].lower(), {str(k): str(_bare(v)) for k, v in s["with"].items()} if isinstance(s.get("with"), _Map) else {})
            for s in steps if "uses" in s and "token" in str(s["uses"]).split("@")[0].lower()]


def _behind(file: _File, key: str) -> set:
    """Every job this one waits for, also through another."""
    out, todo = set(), _needs(file.jobs[key].body)
    while todo:
        one = todo.pop()
        if one not in out:
            out.add(one)
            todo += _needs(file.jobs[one].body) if one in file.jobs else []
    return out


def _uses(job: _Job) -> list:
    found = [job.body["uses"]] if "uses" in job.body else []
    found += [s["uses"] for s in job.body.get("steps") or [] if "uses" in s]
    return [u if isinstance(u, _Text) else _Text("?") for u in found]


def _required(file: _File, keys, required) -> bool:
    """Does one of these jobs make a required check? Yes when that is not known."""
    if not required:
        return True
    names = {str(n).strip() for n in required}
    for key in keys:
        job = file.jobs[key]
        name = str(job.body.get("name") or key).strip()
        if "${{" in name or any(n == name or n.endswith(f"/ {name}") or n.startswith((f"{name} (", f"{name} / ")) or f"/ {name} (" in n for n in names):
            return True
    return False


def _names_in(node) -> list | None:
    """The patterns of a filter, or None when it is not one."""
    if isinstance(node, _Text):
        return [str(node)]
    return [str(n) for n in node] if isinstance(node, _List) and all(isinstance(n, _Text) for n in node) else None


def _trusted(file: _File) -> bool:
    """Do only a schedule, a person's own hand and the default branch start it?"""
    return all(event in _KNOWN_STARTS or event == "push" and _main_push(body, file.main) for event, body in file.triggers().items())


def _main_push(body, main: str) -> bool:
    """A push to the default branch alone, and no tag."""
    return bool(re.fullmatch(r"[\w./-]+", main)) and isinstance(body, _Map) and not {"tags", "tags-ignore", "branches-ignore"} & set(body) and _names_in(body.get("branches")) == [main]


def _starts(old: _File, new: _File) -> tuple | None:
    """(why, line) of the first way a changed `on` may let someone new start it, or None: a start that goes, a schedule, a
    person's hand, a push to the default branch, or fewer of the branches, tags or types there were."""
    was, on = old.triggers(), new.top["on"]
    for event, body in new.triggers().items():
        line = on.lines[event] if isinstance(on, _Map) else on.line
        if event in _KNOWN_STARTS or event == "push" and _main_push(body, new.main):
            continue
        if event not in was:
            return f"`{_plain(_Text(event))}` starts it", line
        before = was[event]
        if _same(before, body):
            continue
        if not isinstance(before, _Map) or not isinstance(body, _Map) or set(before) - _PATHS != set(body) - _PATHS:
            return f"what `{_plain(_Text(event))}` starts it for changes", line
        for key in set(body) - _PATHS:
            one, two = _names_in(before[key]), _names_in(body[key])
            if not _same(before[key], body[key]) and (key not in ("branches", "tags", "types") or not one or not two or not set(two) < set(one) or any(n.startswith("!") for n in one)):
                return f"other {_plain(_Text(key))} may start it", body.lines[key]
    return None


def _lent(new: _File, job: _Job) -> bool:
    """May two reviewers add a small right to write to this job: only the default branch's code runs in it, and no model?
    Never beside a job that approves: a verdict in the ledger counts for the workflow file that wrote it, not the job."""
    if not _trusted(new) or any(_merges(j) for j in new.jobs.values()):
        return False
    for step in job.body.get("steps") or []:
        given = {k.lower(): str(v) for k, v in step["with"].items()} if isinstance(step.get("with"), _Map) else {}
        if given.get("ref", new.main) != new.main or "repository" in given:
            return False                    # it fetches other code than the default branch's
    parts = [v for k, v in job.body.items() if k not in ("name", "steps")] + [v for s in job.body.get("steps") or [] for k, v in s.items() if k != "name"]
    return not any(_MODEL.search(t) or _THEIRS.search(t) for node in (*parts, new.top.get("env"), new.top.get("defaults")) for t in _texts(node))


def _guards(job: _Job) -> list:
    """[(what a step reads of the secrets, its condition)]: where not everyone who starts the job is ours, a step that reads
    one keeps its condition, and no other step begins to."""
    out = []
    for step in job.body.get("steps") or []:
        read = sorted({p for t in _expressions(step) for p in _parts(t) or [t] if _SECRET.search(p) or re.search(r"\bgithub\.token\b", p, re.I)})
        if read:
            out.append((read, _bare(step.get("if"))))
    return sorted(out, key=repr)


def _changed(old: _Job, new: _Job) -> set:
    """The settings of a job that differ."""
    return {k for k in {*old.body, *new.body} if not _same(old.body.get(k), new.body.get(k))}


def _allowed(old: _File | None, new: _File, runners, released, now, own, images) -> None:
    """Every difference is one of those two approvals may let in, or this says whose it is and why."""
    olds = old.jobs if old is not None else {}
    both = [job for file in (old, new) if file is not None for job in file.jobs.values()]
    made = next((job for job in both if "names" in job.fed), None)
    if made is not None and not (old is not None and _same(old.top, new.top)):
        raise _Held(OWNER, f"in the job {_name(made)} another job or step makes the name of a secret or an environment, so any change here may make another one", made.line, cannot_tell=True)
    if old is not None and old.top.path != new.top.path and (any(job.fed for job in both) or not _trusted(new) and any(job.holds for job in both)):
        raise _Held(OWNER, "it gets another path, and a condition or a name in it may ask for that", 1, cannot_tell=True)
    trusted = _trusted(new)             # as it is afterwards; that nobody new starts it is asked on its own
    # The jobs that something hangs on, before or after: one that merges or approves, and where others may start it, one that holds something.
    mergers = {job.key for job in both if _merges(job)}
    hold = {job.key for job in both if job.holds and not trusted}
    waited = {key: {k for file in (old, new) if file is not None for one in keys if one in file.jobs for k in _behind(file, one)} for key, keys in (("hold", hold), ("merge", mergers))}
    feeds = {k for file in (old, new) if file is not None for job in file.jobs.values() if "jobs" in job.fed for k in _behind(file, job.key)}
    fed = feeds | {job.key for job in both if "jobs" in job.fed}

    top = {k for k in {*old.top, *new.top} if k != "jobs" and not _same(old.top.get(k), new.top.get(k))} if old is not None else set()
    if top - {"run-name"} and mergers:
        key = sorted(mergers)[0]
        raise _Held(OWNER, f"the job {_plain(_Text(key))} merges or approves changes, and what the whole file says for it changes", new.top.lines.get(sorted(top)[0], 0))
    if "name" in top and any({"right:id-token", "right:*", "rights:caller", "rights:unnamed"} & set(job.holds) for job in both):
        raise _Held(OWNER, "a workflow that signs in elsewhere by its own name is renamed", new.top.lines.get("name", 0))
    wide = sorted({"env", "defaults", "name", "permissions"} & top)
    if wide and (hold or fed):
        key = sorted(hold or fed)[0]
        raise _Held(OWNER, f"what the whole file says for every job changes ({', '.join(wide)}), and the job {_plain(_Text(key))} hangs on it", next((new.top.lines[k] for k in wide if k in new.top.lines), 0), cannot_tell=True)
    if "on" in top:
        if any("start" in job.fed for job in both):
            raise _Held(OWNER, "what starts it changes, and that names a secret, an environment, an image or a runner here", new.top.lines["on"], cannot_tell=True)
        wider = _starts(old, new)
        holder = next((job for job in new.jobs.values() if job.holds), None)
        if wider and holder is not None:
            raise _Held(WRITER if set(holder.holds) == {"rights:unnamed"} else OWNER, f"{wider[0]}, and the job {_name(holder)} holds {_said(holder.holds)}" + _NAME_THEM * (set(holder.holds) == {"rights:unnamed"}), wider[1])
    outside = next((name for name in _OUTSIDE if name in new.triggers() and (old is None or not _same(old.triggers().get(name, _Text("none")), new.triggers()[name]))), "")
    if outside:
        raise _Held(OWNER, f"`{outside}` starts it for what an outsider sent, with main's rights and cache", new.top.lines["on"])

    for key in [*new.jobs, *(k for k in olds if k not in new.jobs)]:
        was, job = olds.get(key), new.jobs.get(key)
        if was is not None and job is not None and _same(was.body, job.body):
            continue
        name = _plain(_Text(key))
        if key in mergers:
            at = (_merges(job) or _merges(was))[0][0]
            raise _Held(OWNER, f"the job {name} merges or approves changes, and it changes", at, before=not _merges(job))
        settings = _changed(was, job) - {"steps"} if was is not None and job is not None else {"if"}
        line = next((job.body.lines[k] for k in sorted(settings) if k in job.body.lines), job.line) if job is not None else was.line
        if was is not None:
            for known, words in ((settings and key in feeds or settings - _LABELS - {"permissions", "runs-on"} and key in fed, "makes the name of a runner or an image here"),
                                 (settings and key in waited["merge"], "is one that a job that merges or approves waits for"),
                                 (settings and key in waited["hold"], "is one that a job that holds something waits for, and not everyone who starts this is ours"),
                                 (settings - _LABELS - {"runs-on", "permissions"} and key in hold and job is not None, "holds something, and not everyone who starts this is ours")):
                if known:
                    both_holds = {**was.holds, **(job.holds if job else {})}
                    alone = set(both_holds) == {"rights:unnamed"} and key in hold and key not in waited["hold"]
                    raise _Held(WRITER if alone else OWNER, f"when or with what the job {name} runs changes, and it {words}" + _NAME_THEM * alone, line, before=job is None, cannot_tell=not alone)
        if job is None:
            continue
        if was is None and job.holds:
            raise _Held(OWNER, f"the job {name} is new and holds {_said(job.holds)}", job.line)
        for setting in sorted(settings - _SETTINGS - {"runs-on", "permissions", "container", "services"}) if was is not None else ("environment", "uses"):
            if setting in job.body or was is not None:
                raise _Held(OWNER, f"the job {name} changes its {setting}, or starts with one", job.body.lines.get(setting, job.line), cannot_tell=setting == "uses")
        if "runs-on" in settings or was is None:
            on = job.body.get("runs-on")
            if not isinstance(on, (_Text, _List)) or not list(_texts(on)) or not all(_known_runner(str(t), runners) for t in _texts(on)):
                raise _Held(OWNER, f"the job {name} moves to a runner this rule does not know, or not by its plain label", job.body.lines.get("runs-on", job.line), cannot_tell=True)
        loose = [] if job.holds else [i for place, i in _images(job).items() if i != _images(was).get(place) and not _IMAGE.fullmatch(i)]
        if loose:
            raise _Held(WRITER, f"the job {name} runs in or beside {_plain(_Text(loose[0]))}, and that name can point to another image tomorrow. Pin it by its digest (`name@sha256:...`)", line)
        for place, node in _beside(job).items():
            if not job.holds and _reaches(node) not in ((None, None), _reaches(_beside(was).get(place))):
                raise _Held(OWNER, f"the job {name} starts an image with a folder or an option that may open the machine it runs on", line, cannot_tell=True)
        if job.holds and "container" in job.body and (was is None or "container" in settings):
            _image(name, job, was.body.get("container") if was else None, job.body["container"], job.body.lines["container"], released, now, images)
        if job.holds and "services" in job.body and (was is None or "services" in settings):
            all_new, had = job.body["services"], was.body.get("services") if was else None
            if not isinstance(all_new, _Map):
                raise _Held(OWNER, f"the job {name} has services this rule cannot read", job.body.lines["services"], cannot_tell=True)
            for one in all_new:
                _image(name, job, had.get(one) if isinstance(had, _Map) else None, all_new[one], all_new.lines[one], released, now, images)
        if job.holds and not trusted and was is not None and _guards(was) != _guards(job):
            raise _Held(OWNER, f"which steps of the job {name} read a secret, or when, changes, and not everyone who starts it is ours", job.line, cannot_tell=True)
        had = _minted(was)
        if any(one not in had for one in _minted(job)):
            raise _Held(OWNER, f"what an App's token in the job {name} may do, or where, changes", job.line)
        _actions(was, job, released, now, own)


def judge(path: str, before: str | None, after: str | None, *, required=None, released=None, now: datetime | None = None, token: str = "",
          runners=(), own=(), images=(), main: str = "main", renamed_from: str = "", reads=None) -> dict:
    """{who, line, why, holds, asks, gains, cannot_tell} for one workflow file.

    who          `two` (two approvals), `owner`, `writer` (put it right first: `why`
                 says how), or `unread` (no PyYAML here: ask where there is one, and
                 merge nothing on it; `asks` then has every question)
    line         the line that decided it, when it is not `two`
    why          one plain sentence
    holds        what the file's jobs hold, in one sentence for the reviewers
    asks         the keys of ASKS both reviewers answer in words
    gains        [{job, what}]: what each job would gain, for the owner's card
    cannot_tell  True when it is the owner's only because code cannot tell

    before, after  the file's text where the change began and as it leaves it;
                   None: there is none (a new file, a deleted one). For a
                   rename, `before` is the old file's and `renamed_from` its path
    required       the names of the repository's required checks. Not known
                   (None or empty): every job counts as making one
    released       (action, commit) or (image, digest) -> when that was
                   published as a release of it (a datetime with its zone), or None
    token          `read` when a job that names no rights gets a token that only
                   reads (our own forge). Else such a job counts as holding rights
    runners        runner labels that may run a job with a secret; `lab-*` is every
                   one that starts so. Never a setting (`vars.X`): what it says can
                   change without a review, so a move to one is the owner's
    own            the organisations whose own actions need no pin
    images         what the names of the images we build start with (`registry/ours/`)
    main           that branch's name: a push to it alone is reviewed code
    reads          (before, after): the one folder of workflows the forge reads, and
                   none of the others (the first there is of .forgejo, .gitea and
                   .github), from the whole tree before and after the pull request: a
                   first file in one folder switches off every workflow in the next, so
                   pass it for an edited file too. None: not known, and then a file
                   that comes, goes or moves is the owner's
    """
    now = now or datetime.now(timezone.utc)
    own = {str(o).lower() for o in own}
    asks: list = []
    gains: list = []
    old = new = None

    def answer(who: str, why: str, line: str = "", cannot_tell: bool = False) -> dict:
        lines = [f"the job {_plain(_Text(job.key))} holds {', '.join(words for words, _line in job.holds.values())}"      # all of it: a reviewer weighs each
                 for job in (new.jobs.values() if new else ()) if job.holds]
        for job in old.jobs.values() if old else ():
            now_held = new.jobs[job.key].holds if new and job.key in new.jobs else {}
            lost = [words for what, (words, _line) in job.holds.items() if what not in now_held]
            lines += [f"the job {_plain(_Text(job.key))} held {', '.join(lost)} before this change"] if lost else []
        said = "; ".join(lines)
        if new is None and after is not None and who != UNREAD:
            said = said or "What its jobs hold after this change is not known: code could not read it"
        return {"who": who, "line": line, "why": why, "holds": "" if who == UNREAD else said[:1].upper() + said[1:] + "." if said else "None of its jobs holds a secret or a right to write.",
                "asks": asks, "gains": gains, "cannot_tell": cannot_tell}

    if yaml is None:
        asks.extend(ASKS)
        return answer(UNREAD, "this machine cannot read a workflow file (no PyYAML), so what its jobs hold is not known here")
    if not _FILE.fullmatch(str(path or "")):
        return answer(OWNER, "it is in the workflows folder and is not a workflow this rule can read", cannot_tell=True)
    if reads is None and (before is None or after is None or renamed_from) or reads is not None and reads[0] and reads[0] != reads[1]:
        return answer(OWNER, "which folder of workflows the forge reads is not known here" if reads is None else
                      f"the forge would read {_plain(_Text(reads[1] or 'no workflows'))} and no longer {_plain(_Text(reads[0]))}: every workflow there is switched off", cannot_tell=reads is None)
    if before is None and after is None:
        return answer(OWNER, "it could not be read before and after the change", cannot_tell=True)
    if reads and renamed_from and not (_FILE.fullmatch(str(renamed_from)) and str(renamed_from).startswith(str(reads[0] or "?").split("/")[0] + "/")):
        before = None                           # it lay where the forge reads nothing, so all of it is new
    if reads and renamed_from and before is not None and not str(path).startswith(str(reads[1] or "?").split("/")[0] + "/"):
        after = None                            # it goes where the forge reads nothing, so it is gone
    side = before
    try:
        old = _File(before, token, main, str(renamed_from or path)) if before is not None else None
        side = after
        new = _File(after, token, main, str(path)) if after is not None else None
    except _Cannot as error:
        rows = side.split("\n") if isinstance(side, str) else []
        shown = re.sub(r"[^ -~]|`", "?", rows[error.line - 1].strip())[:120] if 0 < error.line <= len(rows) else ""
        where = f"line {error.line}: `{shown}`" if shown else ""
        if side is before:                  # what a job already held is not known
            return answer(OWNER, f"the file as it was cannot be judged: {error}", where + (" (as it was)" if where else ""), cannot_tell=True)
        return answer(OWNER, f"code cannot tell what it does: {error}", where, cannot_tell=True)
    try:
        if new is None:
            merger = next((job for job in old.jobs.values() if _merges(job)), None)
            if merger is not None:
                raise _Held(OWNER, f"the job {_name(merger)} merges or approves changes, and its workflow goes", _merges(merger)[0][0], before=True)
            if _required(old, old.jobs, required):
                asks.append("required_check_weaker")
            if any(_writes_contents(job) for job in old.jobs.values()):
                asks.append("merge_decision")
            return answer(TWO, "a workflow is deleted. If it made a required check, that check's line in the lab's merge-queue.required has to go first, "
                               "or this change waits for a check that never reports")
        olds = old.jobs if old is not None else {}
        changed = {key for key, job in new.jobs.items() if key not in olds or not _same(olds[key].body, job.body)}
        holders = [job for job in new.jobs.values() if job.holds]
        for key, job in new.jobs.items():
            for words, line, lend in job.gains(olds.get(key)):
                gains.append({"job": _plain(_Text(key)), "what": words, "line": new.shown(line), "at": line, "lend": lend and _lent(new, job)})
        wrong = next((g for g in gains if not g["lend"]), None)
        if wrong is not None:
            job = next(j for k, j in new.jobs.items() if _plain(_Text(k)) == wrong["job"])
            if job.unnamed and all(g["what"].startswith("the rights a job gets") for g in gains if not g["lend"]):
                raise _Held(WRITER, f"the job {wrong['job']} names no rights, and may get every one. Give it a `permissions:` with what it needs (`contents: read`)", wrong["at"])
            raise _Held(OWNER, f"the job {wrong['job']} gains {wrong['what']}", wrong["at"], cannot_tell="cannot read" in wrong["what"] or "made as it runs" in wrong["what"])
        if renamed_from and (any(_merges(job) for job in new.jobs.values()) or any({"right:id-token", "right:*", "rights:caller", "rights:unnamed"} & set(job.holds) for job in holders)):
            raise _Held(OWNER, "a workflow that merges, approves or signs in elsewhere gets another path", next(iter(new.jobs.values())).line)
        _allowed(old, new, tuple(runners), released, now, own, tuple(images))
        shared = old is not None and all(_same(old.top.get(k), new.top.get(k)) for k in ("name", "on", "env", "defaults", "concurrency", "permissions"))
        gone = [key for key in olds if key not in new.jobs]
        touched = [k for k in olds if not shared or renamed_from or k in changed or k in gone]
        behind = [k for k in olds if k in new.jobs and _behind(new, k) & {*changed, *gone}]
        fresh = [k for k in changed if (k not in olds or str(olds[k].body.get("name") or k) != str(new.jobs[k].body.get("name") or k))]
        if _required(old, [*touched, *behind], required) or _required(new, fresh, required) and fresh:
            asks.append("required_check_weaker")
        if holders:
            asks.append("secret_leaves")
        if gains:
            asks.append("lent_right")
        if any(_merges(job) or _writes_contents(job) for file in (old, new) if file is not None for job in file.jobs.values()):
            asks.append("merge_decision")
        renamed = [k for k in touched if k in gone or renamed_from or str(olds[k].body.get("name") or k) != str(new.jobs[k].body.get("name") or k)]
        why = "no job gains a secret, a sign-in or a right that is the owner's to give, and nobody new may start one that holds something"
        if gains:
            why += "; " + ", ".join(f"the job {g['job']} gains {g['what']}" for g in gains[:4]) + ", which two reviewers may give"
        if renamed and _required(old, renamed, required):
            why += ("; a job that may make a required check goes or gets another name, so the lab's merge-queue.required has to name what reports, "
                    "or this change waits for a check that never does")
        return answer(TWO, why)
    except (_Cannot, RecursionError) as error:
        return answer(OWNER, f"code cannot tell what it does: {error if isinstance(error, _Cannot) else 'it is nested too deep'}", cannot_tell=True)
    except _Held as found:
        file = old if found.before else new
        return answer(found.who, str(found), (file.shown(found.line) if file else "") + (" (as it was)" if found.before else ""), found.cannot_tell)
