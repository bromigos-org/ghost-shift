#!/usr/bin/env python3
"""Score a saved set of ranked memory replies without querying a service.

Run from the checkout with: python3 scripts/memory_recall.py [fixture.json]
The default dataset contains invented questions, messages, and rankings.
The JSON maps message IDs to text in "messages". Each entry in "cases"
has a question, its reference answer ID, and a reply of message IDs in
rank order. An empty reply counts as a miss with zero bytes.
found8 measures answer ID matches in the first eight results. Reply size
sums UTF-8 message text bytes across the full reply, excluding metadata.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/memory_recall.json"


def score(dataset: object) -> tuple[int, int, int | float]:
    """Return question count, top-eight hit count, and median reply bytes."""
    if not isinstance(dataset, dict) or set(dataset) != {"messages", "cases"}:
        raise ValueError("expected a dataset with messages and cases")
    messages = dataset["messages"]
    if not isinstance(messages, dict) or not messages or any(
        not isinstance(key, str) or not key.strip()
        or not isinstance(body, str) or not body.strip()
        for key, body in messages.items()
    ):
        raise ValueError("messages must map nonempty IDs to nonempty text")
    cases = dataset["cases"]
    if not isinstance(cases, list) or not cases:
        raise ValueError("cases must be a nonempty list")

    found = 0
    sizes = []
    questions = set()
    byte_lengths = {key: len(body.encode("utf-8")) for key, body in messages.items()}
    for index, case in enumerate(cases, start=1):
        if not isinstance(case, dict) or set(case) != {"question", "answer", "reply"}:
            raise ValueError(f"case {index}: expected question, answer, and reply")
        question, answer, reply = case["question"], case["answer"], case["reply"]
        if not isinstance(question, str) or not question.strip() or question in questions:
            raise ValueError(f"case {index}: expected a unique nonempty question")
        if not isinstance(answer, str) or answer not in messages:
            raise ValueError(f"case {index}: answer must reference a known message ID")
        if not isinstance(reply, list) or any(
            not isinstance(key, str) or key not in messages for key in reply
        ):
            raise ValueError(f"case {index}: reply must be a ranked list of known message IDs")
        questions.add(question)
        found += answer in reply[:8]
        sizes.append(sum(byte_lengths[key] for key in reply))

    return len(cases), found, median(sizes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dataset", type=Path, nargs="?", default=FIXTURE)
    args = parser.parse_args()
    try:
        dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
        questions, found, median_bytes = score(dataset)
    except (OSError, ValueError) as error:
        parser.exit(2, f"memory recall: {error}\n")
    print(f"questions: {questions}")
    print(f"found8: {found / questions} ({found}/{questions})")
    print(f"median_reply_bytes: {median_bytes}")


if __name__ == "__main__":
    main()
