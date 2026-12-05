"""Act rules beyond the money (example-org/control docs/tools.md): what a
business's founders may add to an act, and the parsing and checking of each,
for acts.py.

  * `requires`: an act runs only after this run read another act of the same
    connection for the same id and the answer said what the founders require
    (a draft's ready check before its publish), optionally still current
    (`fresh`: read again now, the same version).
  * `caps`: counts of acts per day, week or month, beside the budgets, in total
    or per value of a field or of the required read's answer (2 guides and 3
    posts a week), optionally only for some values (`when`: a first publish).
  * `via: review`: the broker's own review of a document by a model of
    another family than the writers', which a run cannot assert for itself.
  * `via: carry`: a file the business's own studio made, handed to another
    tool by its signed address, which never leaves the broker; or, with
    `to: {"store": ...}`, carried into the business's company storage with
    a poster frame, for its pages' clips and its tracker items.
  * `via: judge`: two clips the business's studio made (a trial and its
    baseline), each held to the founders' QC prompt and both scored blind
    against each other on sampled frames, by a vision model at the lab's
    gateway; the clips never leave the broker, only the frames reach it.

Everything here is parsed strictly, with plain-word errors, and nothing in it
logs, records or returns an argument's value or a signed address.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.parse

from admin import _KEY_RE, _NAME_RE, _TOOL_RE, AdminConfigError, AdminQuery, _only, _propose

__all__ = ["MAX_CAPS", "same_value", "answer_allows", "parse_requires", "validate_requires", "parse_caps", "source_values", "source_value",
           "fixed_values", "cap_matches",
           "parse_review", "review_key", "review_call", "parse_carry", "carry_source", "parse_judge", "fetch_clip", "shots_of", "sample_shots", "gate_call", "score_call",
           "parse_store_carry", "stored_keys", "poster_of"]

MAX_CAPS = 8
MAX_CAP_COUNT = 1000
MAX_CAP_VALUES = 32
MAX_REQUIRES = 4
MAX_REQUIRED_ANSWERS = 8
_PATH_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}(\.[A-Za-z_][A-Za-z0-9_]{0,63}){0,3}")
_VALUE_RE = re.compile(r"[A-Za-z0-9 _.:/-]{1,64}")
CAP_PERIODS = ("day", "week", "month")

# A review's model (`via: review`): an OpenAI-compatible gateway, in the
# cluster (http, a service's name) or outside it (https).
_GATEWAY_RE = re.compile(r"(https://[a-z0-9.-]{1,200}(:[0-9]{1,5})?|http://([a-z0-9-]{1,63}\.){1,4}svc\.cluster\.local:[0-9]{1,5}"
                         r"|http://(127\.0\.0\.1|localhost):[0-9]{1,5})(/[A-Za-z0-9._/-]{0,100})?")
_FAMILY_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,31}")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,99}")
_KEY_FILE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_PROMPT_CHARS = 8000
MAX_PROBLEMS = 20
MAX_CLAIM_CHARS = 300
MAX_WHY_CHARS = 600
REVIEW_SECONDS = 120.0
MAX_REVIEW_ANSWER_BYTES = 256 * 1024
REVIEW_KEYS = ("passed", "problems", "version", "family", "model")
REVIEW_STATUSES = ("passed", "not_passed")
REVIEW_FORMAT = ('Answer with one JSON object and nothing else: {"passed": true or false, "problems": [{"claim": "<the claim, quoted '
                 'short>", "why": "<why it does not hold>"}]}. "passed" is true only when "problems" is empty.')

# A carried file's source (`via: carry`): the hosts a signed address may be
# on, and the query a V4 signed address of Google Cloud Storage holds.
CARRY_HOSTS = ("storage.googleapis.com",)
SIGNED_QUERY = frozenset({"X-Goog-Algorithm", "X-Goog-Credential", "X-Goog-Date", "X-Goog-Expires", "X-Goog-SignedHeaders", "X-Goog-Signature"})
_BUCKET_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]")
MAX_CARRY_PASS = 8
MAX_SIGNED_URL_CHARS = 8192
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def same_value(a, b) -> bool:
    """Equal and of the same type: `true` is never `1`, `"1"` never `1`."""
    return type(a) is type(b) and a == b


def _scalar(value) -> bool:
    return (isinstance(value, bool) or (isinstance(value, int) and abs(value) <= 10**9)
            or (isinstance(value, str) and bool(_VALUE_RE.fullmatch(value))))


def answer_allows(act, path: str) -> bool:
    """Whether an act's answer may hold this field (a dotted path): every part
    but the last one of its `keys` or `types`, the last one a key, a
    dimension or a typed field it keeps."""
    if not isinstance(path, str) or not _PATH_RE.fullmatch(path):
        return False
    shape = act.answer
    parts = path.split(".")
    if not all(part in shape.keys or part in shape.types for part in parts[:-1]):
        return False
    leaf = parts[-1]
    return leaf in shape.keys or leaf in shape.dimensions or (leaf in shape.types and shape.types[leaf]["type"] != "drop")


def _dimension(act, path: str):
    """The allowed values when the field is a dimension of the act's answer."""
    return act.answer.dimensions.get(path.split(".")[-1])


def _dig(data, path: str):
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


# ------------------------------------------------------------------ requires

def parse_requires(raw, where: str) -> tuple:
    """An act's `requires`, one object or a list of up to MAX_REQUIRES, each
    {"act", "same", "as", "answer": {path: value}, "fresh"?: {"act", "field"}};
    their acts are checked once every act is read (validate_requires)."""
    if raw is None:
        return ()
    entries = raw if isinstance(raw, list) else [raw]
    if not 1 <= len(entries) <= MAX_REQUIRES:
        raise AdminConfigError(f"`{where}` is one requirement or a list of 1 to {MAX_REQUIRES}")
    out = []
    for number, entry in enumerate(entries):
        rwhere = where if not isinstance(raw, list) else f"{where}[{number}]"
        if not isinstance(entry, dict):
            raise AdminConfigError(f"`{rwhere}` is {{\"act\", \"same\", \"as\", \"answer\"}}")
        _only(entry, ("act", "same", "as", "answer", "fresh"), rwhere)
        if not all(isinstance(entry.get(k), str) and _KEY_RE.fullmatch(entry[k]) for k in ("act", "same", "as")):
            raise AdminConfigError(f"`{rwhere}`: `act` is another act's name, `same` this act's id field, `as` that act's id field")
        answer = entry.get("answer")
        # `{}`: only that the run read it for that id (a cap's `requires:` source).
        answer = {} if answer is None else answer
        if (not isinstance(answer, dict) or len(answer) > MAX_REQUIRED_ANSWERS
                or not all(isinstance(k, str) and _PATH_RE.fullmatch(k) and _scalar(v) for k, v in answer.items())):
            raise AdminConfigError(f"`{rwhere}.answer` maps up to {MAX_REQUIRED_ANSWERS} fields of that act's answer to the value each must have "
                                   "(true or false, a whole number, or a short plain text); `{}` only requires the read")
        fresh = entry.get("fresh")
        if fresh is not None:
            if (not isinstance(fresh, dict) or set(fresh) != {"act", "field"} or not isinstance(fresh["act"], str) or not _KEY_RE.fullmatch(fresh["act"])
                    or not isinstance(fresh["field"], str) or not _PATH_RE.fullmatch(fresh["field"])):
                raise AdminConfigError(f"`{rwhere}.fresh` is {{\"act\": a read of the same connection, \"field\": the answer's field that must "
                                       "still be the same (version)}}")
            fresh = {"act": fresh["act"], "field": fresh["field"]}
        out.append({"act": entry["act"], "same": entry["same"], "as": entry["as"], "answer": tuple(answer.items()), "fresh": fresh})
    return tuple(out)


def _a_read(acts: dict, name: str, connection: str, me: str):
    """The act named, when it is another act of this connection that only
    reads: free and never outward (a review counts)."""
    found = acts.get(name)
    if found is None or name == me or found.via == "google" or found.carry is not None or found.connection != connection or not found.free or found.outward:
        return None
    return found


def validate_requires(acts: dict, where: str, id_field) -> None:
    """Every act's `requires`, its review's read and its carried file's
    source, now that every act is known: each names an act that reads, of
    the right connection, by fields it has, and answer fields its answer
    allows. `id_field(act)` is the field a read takes its id in."""
    for name, act in acts.items():
        awhere = f"`{where}.acts` `{name}`"
        for entry in act.requires:
            rwhere = f"{awhere}: `requires` `{entry['act']}`"
            reader = _a_read(acts, entry["act"], act.connection, name)
            if reader is None:
                raise AdminConfigError(f"{rwhere} names another act of the same connection that reads: free, never outward")
            spec = act.fields.fields.get(entry["same"])
            if spec is None or spec["type"] != "id" or not spec["required"]:
                raise AdminConfigError(f"{rwhere}: `same` is a required field of type id of this act")
            other = reader.fields.fields.get(entry["as"])
            if other is None or other["type"] != "id":
                raise AdminConfigError(f"{rwhere}: `as` is a field of type id of that act")
            for path, value in entry["answer"]:
                if not answer_allows(reader, path):
                    raise AdminConfigError(f"{rwhere}: `answer.{path}` is not a field that act's answer allows (its keys or dimensions)")
                allowed = _dimension(reader, path)
                if allowed is not None and value not in allowed:
                    raise AdminConfigError(f"{rwhere}: `answer.{path}` is a value of that act's `{path}` dimension")
            fresh = entry["fresh"]
            if fresh is not None:
                again = _a_read(acts, fresh["act"], act.connection, name)
                if again is None or again.review is not None or not id_field(again):
                    raise AdminConfigError(f"{rwhere}: `fresh.act` is a read of the same connection that takes one id (free, never outward)")
                if not answer_allows(reader, fresh["field"]) or not answer_allows(again, fresh["field"]):
                    raise AdminConfigError(f"{rwhere}: `fresh.field` is a field both answers allow")
        if act.review is not None:
            reader = _a_read(acts, act.review["read"], act.connection, name)
            if reader is None or reader.review is not None or not id_field(reader):
                raise AdminConfigError(f"{awhere}: `read.act` is a read of the same connection that takes one id (free, never outward)")
            for key in ("doc", "version"):
                path = act.review[key]
                if not answer_allows(reader, path):
                    raise AdminConfigError(f"{awhere}: `read.{key}` is not a field the read's answer allows")
            leaf = act.review["doc"].split(".")[-1]
            if reader.answer.types.get(leaf, {}).get("type") not in ("own_text", "json_text"):
                raise AdminConfigError(f"{awhere}: `read.doc` is a field of type own_text or json_text of the read's answer (the document)")
        if act.carry is not None:
            source = acts.get(act.carry["act"])
            if (source is None or source.via in ("google", "review") or source.carry is not None or not source.free or source.outward
                    or not id_field(source)):
                raise AdminConfigError(f"{awhere}: `from.act` is a read that takes one id (free, never outward), of any connection")
            if act.carry["ready"] and ("status" not in source.result or not set(act.carry["ready"]) <= _dimension(source, source.result["status"])):
                raise AdminConfigError(f"{awhere}: `from.ready` are values of that act's `result.status` dimension")
            for made in act.carry["made_by"]:
                maker = acts.get(made)
                if maker is None or maker.via in ("google", "review") or maker.carry is not None:
                    raise AdminConfigError(f"{awhere}: `from.made_by` names the business's acts that make the jobs (make_image, make_video)")
            leaf = act.carry["url"].split(".")[-1]
            parts = act.carry["url"].split(".")
            if not all(p in source.answer.keys or p in source.answer.types for p in parts[:-1]) or source.answer.types.get(leaf, {}).get("type") != "drop":
                raise AdminConfigError(f"{awhere}: `from.url` is a field of that act's answer of type drop (the signed address never leaves "
                                       "the broker), each part before it one of its keys or types")


# ------------------------------------------------------------------ caps

def _source(raw, where: str) -> tuple:
    """("field", name) | ("requires", path), from `field:<name>` or
    `requires:<path>`."""
    kind, _, name = raw.partition(":") if isinstance(raw, str) else ("", "", "")
    if kind == "field" and _KEY_RE.fullmatch(name):
        return kind, name
    if kind == "requires" and _PATH_RE.fullmatch(name):
        return kind, name
    raise AdminConfigError(f"`{where}` is `field:<one of the acts' fields>` or `requires:<a field of the required read's answer>`")


def _source_lists(act, source: tuple, acts: dict):
    """The source's fixed values for this act, or None: a field's `values`,
    or the dimension's values in the read that requires it. Raises
    AdminConfigError when the act cannot have the source at all."""
    kind, name = source
    if kind == "field":
        spec = act.fields.fields.get(name)
        if spec is None or spec["type"] not in ("string", "id", "integer", "boolean"):
            raise LookupError(f"`{name}` is not a field of `{act.name}` of type string, id, integer or boolean")
        return spec["values"]
    for entry in act.requires:
        reader = acts.get(entry["act"])
        if reader is not None and answer_allows(reader, name):
            return tuple(sorted(_dimension(reader, name))) if _dimension(reader, name) is not None else None
    raise LookupError(f"`{act.name}` has no `requires` whose read's answer allows `{name}` (its keys or dimensions)")


def parse_caps(raw, where: str, acts: dict) -> tuple:
    """The business's `caps`: at most MAX_CAPS, each {"name", "acts", "period",
    "count"} or {"name", "acts", "period", "by", "counts"}, with an optional
    `when`. Returns ({"name", "acts": frozenset, "period", "count" | None,
    "by": (kind, name) | None, "counts": {value: n}, "when": ((source,
    (values...)), ...)}, ...)."""
    if not isinstance(raw, list) or len(raw) > MAX_CAPS:
        raise AdminConfigError(f"`{where}` lists at most {MAX_CAPS} caps")
    out, names = [], set()
    for number, spec in enumerate(raw):
        cwhere = f"{where}[{number}]"
        if not isinstance(spec, dict):
            raise AdminConfigError(f"`{cwhere}` is an object")
        _only(spec, ("name", "acts", "period", "count", "by", "counts", "when"), cwhere)
        name = spec.get("name")
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in names:
            raise AdminConfigError(f"`{cwhere}.name` is a unique short name")
        names.add(name)
        listed = spec.get("acts")
        if (not isinstance(listed, list) or not 1 <= len(listed) <= 8 or len(set(map(str, listed))) != len(listed)
                or not all(isinstance(a, str) and a in acts and acts[a].via not in ("google", "review") for a in listed)):
            raise AdminConfigError(f"`{cwhere}.acts` lists 1 to 8 of the business's acts, once each (never a Google act or a review)")
        if len({acts[a].connection for a in listed}) != 1:
            raise AdminConfigError(f"`{cwhere}.acts` are all acts of one connection")
        if spec.get("period") not in CAP_PERIODS:
            raise AdminConfigError(f"`{cwhere}.period` is day, week or month")
        count, by, counts = spec.get("count"), spec.get("by"), spec.get("counts")
        if (count is None) == (by is None) or (by is None) != (counts is None):
            raise AdminConfigError(f"`{cwhere}` has `count` (one count for all), or `by` with `counts` (a count per value)")
        if count is not None and (isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_CAP_COUNT):
            raise AdminConfigError(f"`{cwhere}.count` is 0 to {MAX_CAP_COUNT}")
        source = None
        if by is not None:
            source = _source(by, f"{cwhere}.by")
            if (not isinstance(counts, dict) or not 1 <= len(counts) <= MAX_CAP_VALUES
                    or not all(isinstance(k, str) and _VALUE_RE.fullmatch(k) and not isinstance(v, bool) and isinstance(v, int)
                               and 0 <= v <= MAX_CAP_COUNT for k, v in counts.items())):
                raise AdminConfigError(f"`{cwhere}.counts` maps 1 to {MAX_CAP_VALUES} values (short plain text) to a count, 0 to {MAX_CAP_COUNT}")
        when = spec.get("when", {})
        if not isinstance(when, dict) or len(when) > 4:
            raise AdminConfigError(f"`{cwhere}.when` maps at most 4 sources to the values for which the cap counts")
        filters = []
        for raw_source, values in when.items():
            wsource = _source(raw_source, f"{cwhere}.when.{raw_source}")
            if not isinstance(values, list) or not 1 <= len(values) <= 16 or not all(_scalar(v) for v in values):
                raise AdminConfigError(f"`{cwhere}.when.{raw_source}` lists 1 to 16 values (true or false, a whole number, or a short plain text)")
            filters.append((wsource, tuple(values)))
        for act_name in listed:
            for check, wanted in ([(source, tuple(counts))] if source else []) + filters:
                try:
                    fixed = _source_lists(acts[act_name], check, acts)
                except LookupError as error:
                    raise AdminConfigError(f"`{cwhere}`: {error}") from None
                if fixed is not None and not all(any(same_value(v, f) for f in fixed) for v in wanted):
                    raise AdminConfigError(f"`{cwhere}`: `{':'.join(check)}` takes only the values `{acts[act_name].name}` allows there")
        out.append({"name": name, "acts": frozenset(listed), "connection": acts[listed[0]].connection, "period": spec["period"], "count": count,
                    "by": source, "counts": dict(counts or {}), "when": tuple(filters)})
    return tuple(out)


def source_values(cap: dict) -> dict:
    """{source: (the values this cap names for it)}: what an act's tag may
    record (never any other value: the ledger holds no argument)."""
    out = {}
    if cap["by"]:
        out[cap["by"]] = tuple(cap["counts"])
    for source, values in cap["when"]:
        out[source] = out.get(source, ()) + values
    return out


def source_value(source: tuple, arguments: dict, helds: list, act, acts: dict):
    """(found, value): the source's value for this act, from its arguments
    or from the required read's answer this run holds (`helds`, in the
    order of the act's `requires`, each {path: value})."""
    kind, name = source
    if kind == "field":
        return (name in arguments), arguments.get(name)
    for entry, held in zip(act.requires, helds):
        reader = acts.get(entry["act"])
        if reader is not None and answer_allows(reader, name):
            value = held.get(name) if isinstance(held, dict) else None
            return value is not None, value
    return False, None


def fixed_values(act, source: tuple, acts: dict):
    """The source's fixed values for this act (a field's `values`, a
    dimension's), or None: a value outside them may be named in a reason,
    since it is the configuration's own word; any other never is."""
    try:
        return _source_lists(act, source, acts)
    except LookupError:
        return None


def cap_matches(tag: dict, cap: dict) -> bool:
    """Whether an act with this tag counts toward the cap's `when`."""
    for source, values in cap["when"]:
        key = ":".join(source)
        if key not in tag or not any(same_value(tag[key], v) for v in values):
            return False
    return True


# ------------------------------------------------------------------ review

def parse_review(spec: dict, where: str, connections: dict, read_tools: set, names: set, writers: tuple) -> dict:
    """A `via: review` act, as the keyword arguments of acts.Act: its one id
    field, the read that gives the document, the model (an OpenAI-compatible
    gateway, a key file in the business's accounts folder, a model of a
    family that is not one of `writer_families`) and its fixed prompt. Free,
    inside, its answer the broker's own: passed, problems, version, family,
    model."""
    _only(spec, ("name", "via", "connection", "fields", "read", "model", "prompt"), where)
    name, connection = spec.get("name"), spec.get("connection")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in names:
        raise AdminConfigError(f"`{where}.name` is a unique short name")
    if connection not in connections:
        raise AdminConfigError(f"`{where}.connection` is one of the business's `connections` (the one its read uses)")
    fields = _propose({"tool": name, "per_day": 20, "fields": spec.get("fields")}, where, set())
    required = [k for k, v in fields.fields.items() if v["required"]]
    if len(fields.fields) != 1 or len(required) != 1 or fields.fields[required[0]]["type"] != "id":
        raise AdminConfigError(f"`{where}.fields` is the one required field of type id the document is read by")
    read = spec.get("read")
    if (not isinstance(read, dict) or set(read) != {"act", "doc", "version"} or not isinstance(read["act"], str) or not _NAME_RE.fullmatch(read["act"])
            or not all(isinstance(read[k], str) and _PATH_RE.fullmatch(read[k]) for k in ("doc", "version"))):
        raise AdminConfigError(f"`{where}.read` is {{\"act\": the read that gives the document, \"doc\": its text's field, \"version\": its "
                               "version's field}}")
    model = spec.get("model")
    if not isinstance(model, dict) or set(model) != {"url", "key_file", "model", "family"}:
        raise AdminConfigError(f"`{where}.model` is {{\"url\", \"key_file\", \"model\", \"family\"}}")
    if not isinstance(model["url"], str) or not _GATEWAY_RE.fullmatch(model["url"]):
        raise AdminConfigError(f"`{where}.model.url` is the gateway's base address: https, or http to a service in the cluster "
                               "(http://litellm.litellm.svc.cluster.local:4000)")
    if not isinstance(model["key_file"], str) or not _KEY_FILE_RE.fullmatch(model["key_file"]):
        raise AdminConfigError(f"`{where}.model.key_file` is a file's name in the business's accounts folder (review_key)")
    if not isinstance(model["model"], str) or not _MODEL_RE.fullmatch(model["model"]):
        raise AdminConfigError(f"`{where}.model.model` is the model's name at the gateway")
    if not isinstance(model["family"], str) or not _FAMILY_RE.fullmatch(model["family"]):
        raise AdminConfigError(f"`{where}.model.family` is the model's family (anthropic, openai, google)")
    if model["family"] in writers:
        raise AdminConfigError(f"`{where}.model.family`: `{model['family']}` is one of the business's `writer_families`; a review is by another family")
    prompt = spec.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS or _CONTROL_RE.search(prompt):
        raise AdminConfigError(f"`{where}.prompt` is the review's fixed instructions: plain text of at most {MAX_PROMPT_CHARS} characters")
    shape = AdminQuery(name, name, {}, frozenset(REVIEW_KEYS), {"status": frozenset(REVIEW_STATUSES)}, MAX_PROBLEMS * 2 + 4, {}, connection)
    review = {"read": read["act"], "doc": read["doc"], "version": read["version"], "url": model["url"].rstrip("/"), "key_file": model["key_file"],
              "model": model["model"], "family": model["family"], "prompt": prompt, "id_field": required[0]}
    return {"name": name, "tool": name, "connection": connection, "via": "review", "path": "", "fields": fields, "fixed": {}, "answer": shape,
            "result": {"id": required[0], "status": "status"}, "per_call": 0, "cost_field": "", "reserve": 0, "estimate": None, "tolerance_pct": 0,
            "outward": False, "review": review}


def review_key(accounts_dir: str, business: str, name: str) -> str:
    """The review's key: one short secret from the business's accounts folder
    (`<BROKER_ACCOUNTS_DIR>/<business>/<key_file>`, read on every review so a
    rotated key counts at once), or '' when there is none. Never logged."""
    if not accounts_dir or not _KEY_FILE_RE.fullmatch(name) or not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", business):
        return ""
    try:
        with open(os.path.join(accounts_dir, business, name), encoding="ascii") as handle:
            value = handle.read(1024).strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return value if re.fullmatch(r"[!-~]{8,512}", value) else ""


def _clean(text, most: int) -> str:
    return _CONTROL_RE.sub(" ", text)[:most] if isinstance(text, str) else ""


def review_call(send, review: dict, doc: str, key: str, timeout: float) -> tuple:
    """(passed, problems, '') or (None, None, why): the document and the
    fixed prompt to the gateway's `/v1/chat/completions`, its answer parsed
    strictly. `why` is a reason word, never the model's text."""
    body = {"model": review["model"], "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": review["prompt"] + "\n\n" + REVIEW_FORMAT}, {"role": "user", "content": doc}]}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
    try:
        status, _headers, raw = send("POST", review["url"] + "/v1/chat/completions", headers, json.dumps(body).encode("utf-8"), timeout)
    except Exception as error:  # noqa: BLE001  (no answer: a failure, nothing counted)
        return None, None, f"gateway:{getattr(error, 'reason', type(error).__name__)}"[:60]
    if status != 200:
        return None, None, f"gateway:http_{status}"
    if len(raw) > MAX_REVIEW_ANSWER_BYTES:
        return None, None, "gateway:too_large"
    try:
        content = json.loads(raw.decode("utf-8"))["choices"][0]["message"]["content"]
        verdict = json.loads(content)
    except (ValueError, KeyError, IndexError, TypeError, UnicodeDecodeError):
        return None, None, "not_json"
    if not isinstance(verdict, dict) or set(verdict) != {"passed", "problems"} or not isinstance(verdict["passed"], bool):
        return None, None, "ill_shaped"
    problems = verdict["problems"]
    if not isinstance(problems, list) or not all(isinstance(p, dict) and set(p) == {"claim", "why"} and isinstance(p["claim"], str)
                                                 and isinstance(p["why"], str) for p in problems):
        return None, None, "ill_shaped"
    kept = [{"claim": _clean(p["claim"], MAX_CLAIM_CHARS), "why": _clean(p["why"], MAX_WHY_CHARS)} for p in problems[:MAX_PROBLEMS]]
    # Passed only when the model says so and names no problem.
    return verdict["passed"] and not problems, kept, ""


# ------------------------------------------------------------------ carry

def parse_carry(spec: dict, where: str) -> dict:
    """A `via: carry` act's `from` and `to`: {"act", "id_field", "url", "host",
    "bucket", "made_by", "ready", "tool", "field", "pass"}. The rest of the act
    (its fields, answer, result, cost) is parsed as any MCP act's, with
    `to.tool` as its tool."""
    source, target = spec.get("from"), spec.get("to")
    fwhere, twhere = f"{where}.from", f"{where}.to"
    if not isinstance(source, dict):
        raise AdminConfigError(f"`{fwhere}` is {{\"act\", \"id_field\", \"url\", \"host\", \"bucket\", \"made_by\"}}")
    _only(source, ("act", "id_field", "url", "host", "bucket", "made_by", "ready"), fwhere)
    if not isinstance(source.get("act"), str) or not _NAME_RE.fullmatch(source["act"]):
        raise AdminConfigError(f"`{fwhere}.act` is the read that gives the job (job_status)")
    if not isinstance(source.get("id_field"), str) or not _KEY_RE.fullmatch(source["id_field"]):
        raise AdminConfigError(f"`{fwhere}.id_field` is the act's field that holds the job's id")
    if not isinstance(source.get("url"), str) or not _PATH_RE.fullmatch(source["url"]):
        raise AdminConfigError(f"`{fwhere}.url` is the read's answer field with the file's signed address (asset.signed_url)")
    if source.get("host") not in CARRY_HOSTS:
        raise AdminConfigError(f"`{fwhere}.host` is one of {', '.join(CARRY_HOSTS)}")
    bucket = source.get("bucket")
    if (not isinstance(bucket, str) or not _BUCKET_RE.fullmatch(bucket) or ".." in bucket or bucket.startswith("goog")
            or re.fullmatch(r"[0-9.]+", bucket) or "google" in bucket):
        raise AdminConfigError(f"`{fwhere}.bucket` is the one bucket the file may be in: a Cloud Storage bucket's name, 3 to 63 characters")
    made_by = source.get("made_by")
    if not isinstance(made_by, list) or not 1 <= len(made_by) <= 8 or not all(isinstance(a, str) and _NAME_RE.fullmatch(a) for a in made_by):
        raise AdminConfigError(f"`{fwhere}.made_by` lists the business's acts that make the jobs (make_image, make_video)")
    ready = source.get("ready", [])
    if not isinstance(ready, list) or len(ready) > 8 or not all(isinstance(x, str) and _VALUE_RE.fullmatch(x) for x in ready):
        raise AdminConfigError(f"`{fwhere}.ready` lists the job's finished statuses (succeeded)")
    if not isinstance(target, dict):
        raise AdminConfigError(f"`{twhere}` is {{\"tool\", \"field\", \"pass\"}}")
    _only(target, ("tool", "field", "pass"), twhere)
    if not isinstance(target.get("tool"), str) or not _TOOL_RE.fullmatch(target["tool"]):
        raise AdminConfigError(f"`{twhere}.tool` is the tool's name on the act's own connection (upload_media)")
    if not isinstance(target.get("field"), str) or not _KEY_RE.fullmatch(target["field"]):
        raise AdminConfigError(f"`{twhere}.field` is the tool's field the address goes in (url)")
    passed = target.get("pass", [])
    if not isinstance(passed, list) or len(passed) > MAX_CARRY_PASS or not all(isinstance(x, str) and _KEY_RE.fullmatch(x) for x in passed):
        raise AdminConfigError(f"`{twhere}.pass` lists at most {MAX_CARRY_PASS} of the act's fields sent on to the tool")
    return {"act": source["act"], "id_field": source["id_field"], "url": source["url"], "host": source["host"], "bucket": bucket,
            "made_by": tuple(made_by), "ready": tuple(ready), "tool": target["tool"], "field": target["field"], "pass": tuple(passed)}


def carry_source(raw, carry: dict) -> tuple:
    """(signed address, {"bucket", "object"}, '') or (None, None, why): the
    file's address from the read's whole answer, held to the act's host,
    its one bucket and a V4 signature's query. The object is named only by
    the first 12 hex of its path's sha256."""
    value = _dig(raw, carry["url"]) if isinstance(raw, dict) else None
    if value is None or value == "":
        return None, None, "carry:not_ready"
    if not isinstance(value, str) or len(value) > MAX_SIGNED_URL_CHARS or _CONTROL_RE.search(value) or " " in value:
        return None, None, "carry:bad_source"
    try:
        parts = urllib.parse.urlsplit(value)
        port = parts.port
    except ValueError:
        return None, None, "carry:bad_source"
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None or "@" in parts.netloc
            or (parts.hostname or "") != carry["host"] or parts.netloc not in (carry["host"], f"{carry['host']}:443") or port not in (None, 443)
            or parts.fragment):
        return None, None, "carry:bad_source"
    prefix = f"/{carry['bucket']}/"
    path = parts.path
    if not path.startswith(prefix) or len(path) == len(prefix) or "/../" in path or path.endswith("/..") or "%2f" in path.lower() or "\\" in path:
        return None, None, "carry:bad_source"
    if parts.query:
        try:
            pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            return None, None, "carry:bad_source"
        names = [k for k, _v in pairs]
        if len(set(names)) != len(names) or not set(names) <= SIGNED_QUERY:
            return None, None, "carry:bad_source"
    return value, {"bucket": carry["bucket"], "object": hashlib.sha256(path.encode("utf-8")).hexdigest()[:12]}, ""



# ------------------------------------------------------------------ judge

# A clip judge (`via: judge`): two clips the business's studio made, a trial
# and its baseline. Each is cut into shots (a scene change starts one; at
# most MAX_SHOTS, none shorter than MIN_SHOT_SECONDS), three frames a shot.
#   * the gate: the founders' QC prompt, verbatim, on each shot's frames
#     (one shot a call, as the prompt asks; `{n}` is the frame count), its
#     four checks; anatomy never waived;
#   * the score: one blind call with at most MAX_SCORE_FRAMES frames of each
#     clip, in random order as "A" and "B", never saying which is which:
#     0 to 100 on prompt adherence, motion coherence, subject consistency
#     and look.
JUDGE_FIELDS = ("trial", "baseline")
# The checks as the QC prompt names them in its rules, and as its answer's keys.
GATE_RULES = ("CLOTHED", "NO_TEXT", "EYES_FACES", "ANATOMY")
GATE_CHECKS = ("clothed", "no_text", "eyes_faces", "anatomy")
NEVER_WAIVED = "anatomy"
MAX_SHOTS = 12
MIN_SHOT_SECONDS = 0.6
FRAMES_PER_SHOT = 3
MAX_GATE_FRAMES = 6
MAX_SCORE_FRAMES = 6
SCENE_CHANGE = 0.3
MAX_CLIP_SECONDS = 120
MAX_CLIP_BYTES = 200 * 1024 * 1024
MAX_FRAME_BYTES = 400 * 1024
FRAME_WIDTH = 512
JUDGE_SECONDS = 180.0
FETCH_SECONDS = 60.0
MAX_REASONS = 10
MAX_REASON_CHARS = 300
MAX_PROMPT_ARGUMENT = 2000
SCORE_PARTS = ("prompt_adherence", "motion_coherence", "subject_consistency", "look")
JUDGE_KEYS = ("trial", "baseline", "delta", "family", "model")
JUDGE_STATUSES = ("judged",)
SCORE_PROMPT = (
    "You compare two short video clips, A and B, made from the same prompt. You see frames sampled in order from each, A's first and "
    "then B's. Score each clip from 0 to 100 on four things: prompt_adherence (it shows what the prompt asks), motion_coherence (motion "
    "between frames is smooth and physically plausible), subject_consistency (the same subject keeps its identity, shape and colours "
    "across frames), look (lighting, sharpness and composition), and an overall score. Judge only what the frames show; neither clip "
    "is a reference. Answer with one JSON object and nothing else: {\"A\": {\"prompt_adherence\": n, \"motion_coherence\": n, "
    "\"subject_consistency\": n, \"look\": n, \"score\": n}, \"B\": {the same}}, each n a whole number from 0 to 100.")


def parse_judge(spec: dict, where: str, connections: dict, names: set, writers: tuple) -> dict:
    """A `via: judge` act, as the keyword arguments of acts.Act: the fields
    `trial` and `baseline` (two jobs this business made) and `prompt` (what
    they were made from, optional), the read that gives each job's file (a
    carried file's `from`: its signed address never leaves the broker), the
    model (a vision model at the lab's gateway, a key file in the business's
    accounts folder), and the founders' QC prompt (`gate`), sent verbatim.
    Free, inside, its answer the broker's own."""
    _only(spec, ("name", "via", "connection", "from", "model", "gate"), where)
    name, connection = spec.get("name"), spec.get("connection")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in names:
        raise AdminConfigError(f"`{where}.name` is a unique short name")
    if connection not in connections:
        raise AdminConfigError(f"`{where}.connection` is one of the business's `connections` (the one the clips' jobs are read on)")
    source = parse_carry({"from": spec.get("from"), "to": {"tool": "judge", "field": "url"}}, where)
    model = spec.get("model")
    if not isinstance(model, dict) or set(model) != {"url", "key_file", "model", "family"}:
        raise AdminConfigError(f"`{where}.model` is {{\"url\", \"key_file\", \"model\", \"family\"}}")
    if not isinstance(model["url"], str) or not _GATEWAY_RE.fullmatch(model["url"]):
        raise AdminConfigError(f"`{where}.model.url` is the gateway's base address: https, or http to a service in the cluster "
                               "(http://litellm.litellm.svc.cluster.local:4000)")
    if not isinstance(model["key_file"], str) or not _KEY_FILE_RE.fullmatch(model["key_file"]):
        raise AdminConfigError(f"`{where}.model.key_file` is a file's name in the business's accounts folder (review_key)")
    if not isinstance(model["model"], str) or not _MODEL_RE.fullmatch(model["model"]):
        raise AdminConfigError(f"`{where}.model.model` is the vision model's name at the gateway")
    if not isinstance(model["family"], str) or not _FAMILY_RE.fullmatch(model["family"]):
        raise AdminConfigError(f"`{where}.model.family` is the model's family (openai)")
    gate = spec.get("gate")
    if (not isinstance(gate, str) or not gate.strip() or len(gate) > MAX_PROMPT_CHARS * 2 or _CONTROL_RE.search(gate)
            or not all(rule in gate for rule in GATE_RULES) or re.search(r"\{(?!n\})[a-z_]+\}", gate)):
        raise AdminConfigError(f"`{where}.gate` is the founders' QC prompt, verbatim: plain text of at most {MAX_PROMPT_CHARS * 2} "
                               f"characters that names its checks ({', '.join(GATE_RULES)}), its waivers filled in (only {{n}}, the "
                               "frame count, is left for the broker)")
    fields = _propose({"tool": name, "per_day": 20, "fields": {"trial": {"type": "id", "required": True}, "baseline": {"type": "id", "required": True},
                                                              "prompt": {"type": "string", "max": MAX_PROMPT_ARGUMENT}}}, where, set())
    shape = AdminQuery(name, name, {}, frozenset(JUDGE_KEYS), {"status": frozenset(JUDGE_STATUSES)}, 256, {}, connection)
    judge = {**{k: source[k] for k in ("act", "url", "host", "bucket", "made_by", "ready")}, "id_field": "trial",
             "model_url": model["url"].rstrip("/"), "key_file": model["key_file"], "model": model["model"], "family": model["family"], "gate": gate}
    return {"name": name, "tool": name, "connection": connection, "via": "judge", "path": "", "fields": fields, "fixed": {}, "answer": shape,
            "result": {"id": "trial", "status": "status"}, "per_call": 0, "cost_field": "", "reserve": 0, "estimate": None, "tolerance_pct": 0,
            "outward": False, "judge": judge}


def fetch_clip(url: str, path: str, timeout: float = FETCH_SECONDS, opener=None) -> str:
    """The clip at its (checked) signed address into `path`, at most
    MAX_CLIP_BYTES, no redirect. '' or a reason word; never the address."""
    import urllib.error
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    opener = opener or urllib.request.build_opener(NoRedirect).open
    try:
        with opener(urllib.request.Request(url, method="GET", headers={"User-Agent": "agent-broker"}), timeout=timeout) as response:
            if getattr(response, "status", 200) != 200:
                return f"fetch:http_{response.status}"
            got = 0
            with open(path, "wb") as out:
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > MAX_CLIP_BYTES:
                        return "fetch:too_large"
                    out.write(chunk)
            return "" if got else "fetch:empty"
    except urllib.error.HTTPError as error:
        error.close()
        return f"fetch:http_{error.code}"
    except (urllib.error.URLError, OSError, ValueError):
        return "fetch:unreachable"


_DURATION_RE = re.compile(r"Duration: (\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_CUT_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


def shots_of(duration: float, cuts: list) -> list:
    """[(start, end), ...]: the clip cut at each scene change, shots shorter
    than MIN_SHOT_SECONDS folded into the one before, at most MAX_SHOTS (the
    rest folded into the last)."""
    edges = [0.0] + sorted(c for c in cuts if 0.0 < c < duration) + [duration]
    shots: list = []
    for start, end in zip(edges, edges[1:]):
        if shots and end - start < MIN_SHOT_SECONDS:
            shots[-1] = (shots[-1][0], end)
        elif shots and shots[-1][1] - shots[-1][0] < MIN_SHOT_SECONDS:
            shots[-1] = (shots[-1][0], end)
        else:
            shots.append((start, end))
    if len(shots) > MAX_SHOTS:
        shots = shots[:MAX_SHOTS - 1] + [(shots[MAX_SHOTS - 1][0], shots[-1][1])]
    return shots


def sample_shots(ffmpeg: str, path: str, timeout: float = 90.0) -> tuple:
    """([[JPEG bytes x FRAMES_PER_SHOT], ...] a shot each, '') or ([], why):
    the clip's scene changes found by ffmpeg, then three frames a shot (a
    tenth in, the middle, a tenth from its end), FRAME_WIDTH wide, in a
    private folder removed after. The clip itself is never sent anywhere."""
    import subprocess
    import tempfile

    try:
        found = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-t", str(MAX_CLIP_SECONDS), "-i", path,
                                "-vf", f"select='gt(scene,{SCENE_CHANGE})',showinfo", "-an", "-f", "null", "-"],
                               capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return [], "frames:ffmpeg_failed"
    log = found.stderr.decode("utf-8", "replace")
    match = _DURATION_RE.search(log)
    if found.returncode != 0 or match is None:
        return [], "frames:not_a_clip"
    duration = min(MAX_CLIP_SECONDS, int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3)))
    if duration <= 0:
        return [], "frames:not_a_clip"
    cuts = [float(t) for line in log.splitlines() if "showinfo" in line for t in _CUT_RE.findall(line)]
    shots = []
    with tempfile.TemporaryDirectory(prefix="judge-frames-") as out:
        for n, (start, end) in enumerate(shots_of(duration, cuts)):
            length = end - start
            frames = []
            for k, at in enumerate((start + length * 0.1, start + length * 0.5, start + length * 0.9)):
                target = os.path.join(out, f"s{n:02d}-{k}.jpg")
                try:
                    done = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-ss", f"{at:.3f}", "-i", path, "-frames:v", "1",
                                           "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "4", target], capture_output=True, timeout=30, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    return [], "frames:ffmpeg_failed"
                if done.returncode == 0 and os.path.exists(target):
                    with open(target, "rb") as handle:
                        data = handle.read(MAX_FRAME_BYTES + 1)
                    if len(data) <= MAX_FRAME_BYTES:
                        frames.append(data)
            if frames:
                shots.append(frames)
    return (shots, "") if shots else ([], "frames:too_few")


def _ask(send, judge: dict, key: str, system: str, content: list, timeout: float) -> tuple:
    """(the model's JSON object, '') or (None, why)."""
    body = {"model": judge["model"], "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
    try:
        status, _headers, raw = send("POST", judge["model_url"] + "/v1/chat/completions", headers, json.dumps(body).encode("utf-8"), timeout)
    except Exception as error:  # noqa: BLE001  (no answer: a failure, nothing counted)
        return None, f"gateway:{getattr(error, 'reason', type(error).__name__)}"[:60]
    if status != 200:
        return None, f"gateway:http_{status}"
    if len(raw) > MAX_REVIEW_ANSWER_BYTES:
        return None, "gateway:too_large"
    try:
        answer = json.loads(json.loads(raw.decode("utf-8"))["choices"][0]["message"]["content"])
    except (ValueError, KeyError, IndexError, TypeError, UnicodeDecodeError):
        return None, "not_json"
    return (answer, "") if isinstance(answer, dict) else (None, "ill_shaped")


def _images(frames: list) -> list:
    import base64

    return [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f).decode("ascii"), "detail": "low"}}
            for f in frames]


def gate_call(send, judge: dict, shots: list, key: str, timeout: float) -> tuple:
    """({"verdict": "pass"|"fail", "checks": {name: {"pass", "why"}}, "reasons"}, '')
    or (None, why): the QC prompt, verbatim, on each shot's frames, one shot
    a call (at most MAX_GATE_FRAMES frames), `{n}` the frame count. A check
    passes only when it passes in every shot; the clip passes only when
    every shot's verdict is pass and every check passes. Anatomy is never
    waived: its failure fails the clip whatever a verdict says."""
    checks = {name: {"pass": True, "why": ""} for name in GATE_CHECKS}
    verdict, reasons = "pass", []
    for shot in shots:
        frames = shot[:MAX_GATE_FRAMES]
        system = judge["gate"].replace("{n}", str(len(frames)))
        answer, why = _ask(send, judge, key, system, [{"type": "text", "text": f"{len(frames)} frames of one shot, in order."}]
                           + _images(frames), timeout)
        if why:
            return None, why
        got = answer.get("checks")
        if (set(answer) != {"checks", "verdict", "reasons"} or not isinstance(got, dict) or set(got) != set(GATE_CHECKS)
                or not all(isinstance(c, dict) and set(c) == {"pass", "why"} and isinstance(c["pass"], bool) and isinstance(c["why"], str)
                           for c in got.values())
                or not isinstance(answer["verdict"], str) or answer["verdict"].strip().lower() not in ("pass", "fail")
                or not isinstance(answer["reasons"], list) or not all(isinstance(r, str) for r in answer["reasons"])):
            return None, "ill_shaped"
        for name in GATE_CHECKS:
            if not got[name]["pass"] and checks[name]["pass"]:
                checks[name] = {"pass": False, "why": _clean(got[name]["why"], MAX_REASON_CHARS)}
        if answer["verdict"].strip().lower() == "fail":
            verdict = "fail"
        reasons += [_clean(r, MAX_REASON_CHARS) for r in answer["reasons"]]
    if not all(c["pass"] for c in checks.values()) or not checks[NEVER_WAIVED]["pass"]:
        verdict = "fail"
    return {"verdict": verdict, "checks": checks, "reasons": reasons[:MAX_REASONS]}, ""


def _spread(shots: list, most: int) -> list:
    """At most `most` frames, spread evenly over the clip's frames in order."""
    frames = [f for shot in shots for f in shot]
    if len(frames) <= most:
        return frames
    return [frames[round(i * (len(frames) - 1) / (most - 1))] for i in range(most)]


def score_call(send, judge: dict, trial: list, baseline: list, prompt: str, key: str, timeout: float, rng=None) -> tuple:
    """({"trial": {parts..., "score"}, "baseline": {...}}, '') or (None, why):
    one blind call, the two clips' frames in random order as A and B; the
    model is never told which clip is the trial or the baseline."""
    import random

    rng = rng or random.SystemRandom()
    order = ["trial", "baseline"]
    rng.shuffle(order)
    frames = {"trial": _spread(trial, MAX_SCORE_FRAMES), "baseline": _spread(baseline, MAX_SCORE_FRAMES)}
    content = [{"type": "text", "text": f"The prompt both clips were made from: {prompt}" if prompt else "The prompt is not given; judge the rest."}]
    for label, which in zip(("A", "B"), order):
        content.append({"type": "text", "text": f"Clip {label}: {len(frames[which])} frames, in order."})
        content += _images(frames[which])
    answer, why = _ask(send, judge, key, SCORE_PROMPT, content, timeout)
    if why:
        return None, why
    want = set(SCORE_PARTS) | {"score"}

    def ok(part) -> bool:
        return (isinstance(part, dict) and set(part) == want
                and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100 for v in part.values()))

    if set(answer) != {"A", "B"} or not ok(answer["A"]) or not ok(answer["B"]):
        return None, "ill_shaped"
    return {which: dict(answer[label]) for label, which in zip(("A", "B"), order)}, ""


# ------------------------------------------------------------------ carry to store

# A clip carried into the business's company storage (`via: carry` with
# `to: {"store": <the name field>}`): `<business>/<run>-<attempt>/<name>.mp4`
# and its poster `<name>.jpg`, the keys a page's video widget and a tracker
# item take (sessions/pages.py VIDEO_KEY_RE, PICTURE_KEY_RE).
STORE_KEYS = ("video", "poster", "bytes", "sha256")
STORE_STATUSES = ("stored",)
MAX_STORED_CLIP_BYTES = 48 * 1024 * 1024
POSTER_WIDTH = 640
_STORE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_RUN_OF_RE = re.compile(r"(?:^|/)([0-9]{1,15})(?:\.([0-9]{1,3}))?$")


def parse_store_carry(spec: dict, where: str, connections: dict, names: set) -> dict:
    """A `via: carry` act whose `to` is `{"store": "<field>"}`: a clip the
    business's studio made, carried into its company storage under the
    name the act's field gives, with a poster frame. Its fields are the
    job's id (`from.id_field`) and that name; its answer the broker's own:
    the video's and the poster's keys, the bytes and the sha256. Free."""
    _only(spec, ("name", "via", "connection", "from", "to", "requires"), where)
    name, connection = spec.get("name"), spec.get("connection")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in names:
        raise AdminConfigError(f"`{where}.name` is a unique short name")
    if connection not in connections:
        raise AdminConfigError(f"`{where}.connection` is one of the business's `connections` (the one the job is read on)")
    target = spec.get("to")
    if not isinstance(target, dict) or set(target) != {"store"} or not isinstance(target["store"], str) or not _KEY_RE.fullmatch(target["store"]):
        raise AdminConfigError(f"`{where}.to` is {{\"store\": the act's field with the file's name}}")
    source = parse_carry({"from": spec.get("from"), "to": {"tool": "store", "field": "url"}}, where)
    if target["store"] == source["id_field"]:
        raise AdminConfigError(f"`{where}.to.store` is a field of its own, not the job's id")
    fields = _propose({"tool": name, "per_day": 20, "fields": {source["id_field"]: {"type": "id", "required": True},
                                                               target["store"]: {"type": "string", "max": 64, "required": True}}}, where, set())
    shape = AdminQuery(name, name, {}, frozenset(STORE_KEYS), {"status": frozenset(STORE_STATUSES)}, 16, {}, connection)
    carry = {**{k: source[k] for k in ("act", "id_field", "url", "host", "bucket", "made_by", "ready")}, "tool": "", "field": "", "pass": (),
             "store": target["store"]}
    return {"name": name, "tool": name, "connection": connection, "via": "carry", "path": "", "fields": fields, "fixed": {}, "answer": shape,
            "result": {"id": "video", "status": "status"}, "per_call": 0, "cost_field": "", "reserve": 0, "estimate": None, "tolerance_pct": 0,
            "outward": False, "carry": carry}


def stored_keys(business: str, who: str, name: str) -> tuple:
    """(the video's key, the poster's key) or (None, None): under the run that
    asked (`ghost/<run>.<attempt>`, `schedule/<id>/<run>`, attempt 1)."""
    found = _RUN_OF_RE.search(who or "")
    if found is None or not _STORE_NAME_RE.fullmatch(name or "") or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", business):
        return None, None
    folder = f"{business}/{found.group(1)}-{found.group(2) or '1'}"
    return f"{folder}/{name}.mp4", f"{folder}/{name}.jpg"


def poster_of(ffmpeg: str, path: str, timeout: float = 30.0) -> tuple:
    """(a JPEG of the clip's frame half a second in, or its first, '') or
    (None, why), POSTER_WIDTH wide, made in a private folder."""
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(prefix="poster-") as out:
        target = os.path.join(out, "poster.jpg")
        for at in ("0.5", "0"):
            try:
                done = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-ss", at, "-i", path, "-frames:v", "1", "-vf", f"scale={POSTER_WIDTH}:-2",
                                       "-q:v", "3", target], capture_output=True, timeout=timeout, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return None, "poster:ffmpeg_failed"
            if done.returncode == 0 and os.path.exists(target) and os.path.getsize(target):
                with open(target, "rb") as handle:
                    return handle.read(), ""
    return None, "poster:not_a_clip"
