"""A cheap detector for false "done" claims (ticket 981; docs/how-it-works.md,
"The false-done detector").

The report behind it ("Lead agent memory and delegation", "Treat every
'done' as a claim") found that cheap TF-IDF classifiers told false successes
from real ones far better than any model acting as judge (AUROC 0.83 to 0.95
against at most 0.65). This is that class of detector: the words of a run,
weighted by TF-IDF (single words and pairs of words, the term counts
dampened by a logarithm, each run's vector scaled to length one), and a
logistic regression over them, trained on earlier runs whose "done" was
later disproved (label 1) or held (label 0).

What it scores is said by the model itself (`source`):

- `transcript`: the writer's own session, as the live transcript's lines
  (agentlib/transcript.py `Lines`): what the model said, the commands it ran
  and what they printed. A `Collector` takes the lines as a run goes and
  `Collector.score` rates them.
- `receipt`: the author's own words: the pull request's title and text, the
  note, the receipt.

`fact` words a score for a reviewer in the system's words: a triage signal
next to the claim check (agentlib/claims.py), never a verdict. This module is
standalone: nothing in the engine calls it yet. Feeding the session to a
`Collector` in the work job (scripts/work.py) and giving the gate reviewer the
fact (scripts/review.py) is the rest of ticket 981, a later ticket. With no
model on disk (`MODEL_PATH`), `load` returns None; a model file that does not
hold its shape raises ModelError, never half used.

Training (`python3 scripts/agentlib/falsedone.py train runs.jsonl -o
data/falsedone-model.json`): one run per line, `{"text": ..., "disproved":
true|false}`, or `{"lines": [transcript lines], "disproved": ...}` for a
transcript. The trainer measures the held-out AUROC by stratified k-fold
cross-validation, picks the flag threshold from the held-out scores (the
best Youden's J), then fits the model on every run and writes both into the
model file. Standard library only: the review job installs nothing, and a
model of a few thousand weights needs no more.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter

__all__ = ["MODEL_PATH", "SOURCES", "ModelError", "Collector", "auroc", "checked", "cross_validate", "fact", "load", "score",
           "text_of", "tokens", "train", "validate"]

MODEL_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "falsedone-model.json")
SOURCES = {"transcript": "the writer's own session transcript", "receipt": "the author's pull request text, note and receipt"}
VERSION = 1
MIN_EACH = 5               # runs of each label a model needs before it is trained at all
MAX_TERMS = 20000          # the vocabulary kept, by how many runs use a term
MIN_DF = 2                 # a term in fewer runs than this is dropped
MAX_TEXT = 400_000         # characters of one run scored: the newest
FOLDS = 5
# The transcript's lines that carry the run's words (agentlib/transcript.py `Lines.of`).
TRANSCRIPT_KINDS = ("say", "run", "output")

_WORD = re.compile(r"[a-z][a-z0-9_]*|[0-9]+")


class ModelError(ValueError):
    """A model file that does not hold its shape."""


def tokens(text: str) -> list[str]:
    """The terms of a text: lower-case words (a number is one term, `0`), and
    each pair of neighbouring words."""
    words = ["0" if word[0].isdigit() else word for word in _WORD.findall(str(text or "").lower())]
    return words + [f"{a} {b}" for a, b in zip(words, words[1:])]


def text_of(lines) -> str:
    """The words of a transcript, from its lines: each `say`, `run` and
    `output` line as `<kind>: <text>`, in order, the newest MAX_TEXT
    characters. Training and scoring read a transcript the same way."""
    parts = [f"{line['kind']}: {line.get('text') or ''}" for line in lines or ()
             if isinstance(line, dict) and line.get("kind") in TRANSCRIPT_KINDS]
    return "\n".join(parts)[-MAX_TEXT:]


class Collector:
    """The transcript's lines as a run goes (agentlib/claims.py `Tee` feeds
    it), kept to the newest MAX_TEXT characters; `score` rates them."""

    def __init__(self):
        self.parts: list[str] = []
        self.size = 0

    def add(self, line) -> None:
        if not isinstance(line, dict) or line.get("kind") not in TRANSCRIPT_KINDS:
            return
        part = f"{line['kind']}: {line.get('text') or ''}"
        self.parts.append(part)
        self.size += len(part) + 1
        while self.size > MAX_TEXT and len(self.parts) > 1:
            self.size -= len(self.parts.pop(0)) + 1

    def text(self) -> str:
        return "\n".join(self.parts)[-MAX_TEXT:]

    def score(self, model: dict | None) -> float | None:
        """The score of the session so far; None with no model, or one not
        trained on transcripts."""
        if not model or model.get("source") != "transcript":
            return None
        return score(model, self.text())


def _vector(terms: list[str], idf: dict[str, float]) -> dict[str, float]:
    counts = Counter(term for term in terms if term in idf)
    vec = {term: (1.0 + math.log(n)) * idf[term] for term, n in counts.items()}
    norm = math.sqrt(sum(v * v for v in vec.values()))
    return {term: v / norm for term, v in vec.items()} if norm else {}


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def _fit(texts: list[str], labels: list[int], epochs: int = 300, rate: float = 1.0, l2: float = 1e-3) -> dict:
    """TF-IDF and a class-balanced, L2-regularised logistic regression by
    full-batch gradient descent: {idf, weights, bias}."""
    docs = [tokens(text) for text in texts]
    df = Counter(term for doc in docs for term in set(doc))
    kept = [term for term, n in df.items() if n >= MIN_DF] or list(df)
    kept = sorted(kept, key=lambda term: (-df[term], term))[:MAX_TERMS]
    n = len(docs)
    idf = {term: math.log((1 + n) / (1 + df[term])) + 1.0 for term in kept}
    vectors = [_vector(doc, idf) for doc in docs]
    positives = sum(labels)
    # Balanced: each label weighs as much as the other, however few runs were disproved.
    weight = {1: n / (2.0 * positives), 0: n / (2.0 * (n - positives))}
    w: dict[str, float] = {}
    b = 0.0
    for _ in range(epochs):
        grad: dict[str, float] = {}
        grad_b = 0.0
        for vec, label in zip(vectors, labels):
            err = (_sigmoid(b + sum(w.get(t, 0.0) * v for t, v in vec.items())) - label) * weight[label]
            grad_b += err
            for t, v in vec.items():
                grad[t] = grad.get(t, 0.0) + err * v
        for t in set(w) | set(grad):
            w[t] = w.get(t, 0.0) - rate * (grad.get(t, 0.0) / n + l2 * w.get(t, 0.0))
        b -= rate * grad_b / n
    return {"idf": idf, "weights": {t: round(v, 6) for t, v in w.items() if abs(v) >= 1e-6}, "bias": round(b, 6)}


def score(model: dict, text: str) -> float:
    """The probability, by the model, that this run's "done" is false."""
    vec = _vector(tokens(str(text or "")[-MAX_TEXT:]), model["idf"])
    weights = model["weights"]
    return _sigmoid(model["bias"] + sum(weights.get(t, 0.0) * v for t, v in vec.items()))


def auroc(scores: list[float], labels: list[int]) -> float:
    """The area under the ROC curve: the chance that a disproved run scores
    above a borne-out one, ties counting half (the Mann-Whitney U)."""
    pairs = sorted(zip(scores, labels))
    positives = sum(labels)
    negatives = len(labels) - positives
    if not positives or not negatives:
        raise ValueError("AUROC needs runs of both labels")
    rank_sum, i = 0.0, 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            j += 1
        mid = (i + 1 + j) / 2.0          # the mean rank of a run of ties, ranks from 1
        rank_sum += mid * sum(label for _s, label in pairs[i:j])
        i = j
    return (rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives)


def _folds(labels: list[int], k: int) -> list[int]:
    """A stratified, deterministic fold for each run: the runs of each label dealt round."""
    fold, seen = [0] * len(labels), {0: 0, 1: 0}
    for i, label in enumerate(labels):
        fold[i] = seen[label] % k
        seen[label] += 1
    return fold


def cross_validate(texts: list[str], labels: list[int], k: int = FOLDS) -> list[float]:
    """Each run's score by a model trained without its fold."""
    k = max(2, min(k, sum(labels), len(labels) - sum(labels)))
    fold = _folds(labels, k)
    out = [0.0] * len(texts)
    for f in range(k):
        train_at = [i for i in range(len(texts)) if fold[i] != f]
        model = _fit([texts[i] for i in train_at], [labels[i] for i in train_at])
        for i in range(len(texts)):
            if fold[i] == f:
                out[i] = score(model, texts[i])
    return out


def _threshold(scores: list[float], labels: list[int]) -> float:
    """The score at which flagging tells the labels apart best (Youden's J)."""
    positives = sum(labels)
    negatives = len(labels) - positives
    best, best_j = 0.5, -1.0
    for cut in sorted(set(scores)):
        tp = sum(1 for s, label in zip(scores, labels) if label and s >= cut)
        fp = sum(1 for s, label in zip(scores, labels) if not label and s >= cut)
        j = tp / positives - fp / negatives
        if j > best_j:
            best, best_j = cut, j
    return best


def train(texts: list[str], labels: list[int], source: str) -> dict:
    """A model from labelled runs (1: its "done" was disproved), with its
    held-out AUROC and flag threshold; ValueError when there are too few
    runs of either label to say anything."""
    if source not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)}")
    if len(texts) != len(labels) or any(label not in (0, 1) for label in labels):
        raise ValueError("one label of 0 or 1 for each run")
    positives = sum(labels)
    if positives < MIN_EACH or len(labels) - positives < MIN_EACH:
        raise ValueError(f"needs at least {MIN_EACH} runs of each label; has {positives} disproved and {len(labels) - positives} borne out")
    held_out = cross_validate(texts, labels)
    model = _fit(texts, labels)
    return {"kind": "falsedone", "version": VERSION, "source": source, **model,
            "threshold": round(_threshold(held_out, labels), 6),
            "trained": {"runs": len(labels), "disproved": positives, "auroc": round(auroc(held_out, labels), 4)}}


def validate(model) -> dict:
    """The model, read strictly; ModelError when it does not hold its shape."""
    if not isinstance(model, dict) or model.get("kind") != "falsedone" or model.get("version") != VERSION:
        raise ModelError("not a false-done model of this version")
    if model.get("source") not in SOURCES:
        raise ModelError("unknown source")
    idf, weights, trained = model.get("idf"), model.get("weights"), model.get("trained")
    number = (int, float)
    if not isinstance(idf, dict) or not idf or not all(isinstance(k, str) and isinstance(v, number) and not isinstance(v, bool) and v > 0 for k, v in idf.items()):
        raise ModelError("idf must map terms to positive numbers")
    if not isinstance(weights, dict) or not all(isinstance(k, str) and k in idf and isinstance(v, number) and not isinstance(v, bool) and math.isfinite(v)
                                                for k, v in weights.items()):
        raise ModelError("weights must map known terms to numbers")
    for key in ("bias", "threshold"):
        if not isinstance(model.get(key), number) or isinstance(model.get(key), bool) or not math.isfinite(model[key]):
            raise ModelError(f"{key} must be a number")
    if not 0.0 <= model["threshold"] <= 1.0:
        raise ModelError("threshold must be between 0 and 1")
    if (not isinstance(trained, dict) or not all(isinstance(trained.get(k), int) and not isinstance(trained.get(k), bool) for k in ("runs", "disproved"))
            or not isinstance(trained.get("auroc"), number) or not 0.0 <= trained["auroc"] <= 1.0
            or not 0 < trained["disproved"] < trained["runs"]):
        raise ModelError("trained must say runs, disproved and auroc")
    return model


def load(path: str | None = None) -> dict | None:
    """The model on disk; None when there is none. ModelError when the file
    is there but does not hold its shape."""
    path = path or MODEL_PATH
    try:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise ModelError(f"not JSON: {error}") from error
    return validate(data)


def checked(value) -> float | None:
    """A score from a run's report, read strictly: a number from 0 to 1, else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0.0 <= value <= 1.0:
        return float(value)
    return None


def fact(model: dict, value: float) -> str:
    """The score, in the system's words, for the gate reviewer."""
    trained = model["trained"]
    flags = value >= model["threshold"]
    return (f"A cheap statistical detector of false 'done' claims (TF-IDF over {SOURCES[model['source']]}, trained on {trained['runs']} earlier runs "
            f"of which {trained['disproved']} were later disproved; held-out AUROC {trained['auroc']:.2f}) rates this run {value:.2f}, "
            f"and flags a run at {model['threshold']:.2f} or more: "
            + ("it FLAGS this run as a likely false success. Hold every claim of the author's to the diff and the checks with extra care. "
               if flags else "it does not flag this run. ")
            + "It is a triage signal, never a verdict: it holds and approves nothing, and the score alone is no reason to request changes.")


def _read_runs(path: str) -> tuple[list[str], list[int]]:
    texts, labels = [], []
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                run = json.loads(line)
            except ValueError as error:
                raise ValueError(f"line {number}: not JSON: {error}") from error
            if not isinstance(run, dict) or not isinstance(run.get("disproved"), bool):
                raise ValueError(f"line {number}: needs `disproved`, true or false")
            if isinstance(run.get("text"), str):
                texts.append(run["text"])
            elif isinstance(run.get("lines"), list):
                texts.append(text_of(run["lines"]))
            else:
                raise ValueError(f"line {number}: needs `text` or `lines`")
            labels.append(int(run["disproved"]))
    return texts, labels


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="falsedone", description="Train, measure and run the false-done detector.")
    sub = parser.add_subparsers(dest="command", required=True)
    tr = sub.add_parser("train", help="train a model from labelled runs (JSON lines)")
    tr.add_argument("runs")
    tr.add_argument("-o", "--out", default=MODEL_PATH)
    tr.add_argument("--source", choices=sorted(SOURCES), default="transcript")
    sc = sub.add_parser("score", help="rate one text (a file, or - for standard input)")
    sc.add_argument("text")
    sc.add_argument("--model", default=MODEL_PATH)
    args = parser.parse_args(argv)
    if args.command == "train":
        try:
            texts, labels = _read_runs(args.runs)
            model = train(texts, labels, args.source)
        except (OSError, ValueError) as error:
            print(f"falsedone: {error}", file=sys.stderr)
            return 2
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(model, handle, sort_keys=True, separators=(",", ":"))
        trained = model["trained"]
        print(f"trained on {trained['runs']} runs ({trained['disproved']} disproved): held-out AUROC {trained['auroc']:.3f}, "
              f"flags at {model['threshold']:.3f}; {len(model['weights'])} weights written to {args.out}")
        return 0
    try:
        model = load(args.model)
    except (OSError, ModelError) as error:
        print(f"falsedone: {error}", file=sys.stderr)
        return 2
    if model is None:
        print(f"falsedone: no model at {args.model}", file=sys.stderr)
        return 2
    if args.text == "-":
        text = sys.stdin.read()
    else:
        try:
            with open(args.text, encoding="utf-8") as handle:
                text = handle.read()
        except OSError as error:
            print(f"falsedone: {error}", file=sys.stderr)
            return 2
    value = score(model, text)
    print(f"{value:.4f} {'flags' if value >= model['threshold'] else 'clear'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
