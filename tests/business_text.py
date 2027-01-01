"""A business.yml's text, changed the way a test needs it, whatever business's file it starts from (an engine
test runs in any business's copy: tests/make_copy.py). Not a test itself."""
from __future__ import annotations

import re


def after_claude(text: str) -> str:
    """business.yml's text with `work_gpt.merge: after_claude` (the block's own line set, or added)."""
    start = re.search(r"^work_gpt:[^\n]*\n", text, re.M)
    if start is None:
        return text + "\nwork_gpt:\n  merge: after_claude\n"
    end = re.search(r"^\S", text[start.end():], re.M)
    block = text[start.end():start.end() + (end.start() if end else len(text))]
    edited = re.sub(r"^  merge: \S+", "  merge: after_claude", block, flags=re.M) if re.search(r"^  merge: ", block, re.M) else "  merge: after_claude\n" + block
    return text[:start.end()] + edited + text[start.end() + len(block):]


def lab_gate(text: str) -> str:
    """business.yml's text with the lab's `hive` as the first reader of a GPT-written change (`review.prefilter_model`):
    a business may name no gate model of another family than GPT, and its changes then have no gate."""
    text = re.sub(r"^  prefilter_model: .*\n", "", text, flags=re.M)
    text = re.sub(r"^review:[^\n]*\n", "review:\n  prefilter_model: hive\n", text, count=1, flags=re.M)
    if not re.search(r"^  model_families:", text, re.M):
        return text.replace("  prefilter_model: hive\n", "  prefilter_model: hive\n  model_families:\n    hive: lab\n", 1)
    text = re.sub(r"^    hive: .*\n", "", text, flags=re.M)
    return re.sub(r"^  model_families:[^\n]*\n", "  model_families:\n    hive: lab\n", text, count=1, flags=re.M)
