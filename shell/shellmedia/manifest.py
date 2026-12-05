"""media.json: what a run stored, for its receipt.

Written beside the exports, and, inside an agent run (AGENT_OUT is set), as
AGENT_OUT/media.json too, merged with what earlier commands of the same run
stored. The agent job hands that file over with the receipt; the publishing
job checks every entry against this run's prefix and lists them in the
receipt (scripts/agentlib/receipt.py). Names, keys, sizes and checksums
only: never a grant, never a host name.
"""

from __future__ import annotations

import json
import os

SCHEMA = 1
FILE = "media.json"
MAX_ITEMS = 40


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and data.get("schema") == SCHEMA and isinstance(data.get("items"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"schema": SCHEMA, "store": "", "bucket": "", "items": []}


def merge(path: str, store: str, bucket: str, items: list[dict]) -> dict:
    data = _read(path)
    data["store"], data["bucket"] = store or data.get("store", ""), bucket or data.get("bucket", "")
    by_key = {item["key"]: item for item in data["items"] if isinstance(item, dict) and "key" in item}
    for item in items:
        by_key[item["key"]] = {k: item[k] for k in ("name", "kind", "key", "bytes", "sha256", "content_type", "state", "caption") if k in item}
    data["items"] = list(by_key.values())[-MAX_ITEMS:]
    with open(path + ".part", "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
    os.replace(path + ".part", path)
    return data


def record(out_dir: str, store: str, bucket: str, items: list[dict]) -> list[str]:
    """media.json in out_dir and, in an agent run, in AGENT_OUT. Returns the
    paths written."""
    written = []
    for directory in dict.fromkeys(filter(None, (out_dir, os.environ.get("AGENT_OUT", "")))):
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, FILE)
        merge(path, store, bucket, items)
        written.append(path)
    return written
