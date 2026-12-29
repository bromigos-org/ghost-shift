"""Compile normalized consolidation records and owner corrections into Markdown."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile


SECTIONS = {
    "owner_profile": "Owner profile",
    "standing_order": "Standing orders",
    "policy_summary": "Policy summary",
    "open_commitment": "Open commitments index",
}
MIN_LINES = 190
MAX_LINES = 210


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def read_rows(path, fields):
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            location = f"{path}:{number}"
            try:
                row = json.loads(line, object_pairs_hook=unique_fields)
            except ValueError as error:
                raise ValueError(f"{location}: {error}") from error
            if not isinstance(row, dict) or row.keys() != fields:
                raise ValueError(f"{location}: expected fields {', '.join(sorted(fields))}")
            if not isinstance(row["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]+", row["id"]):
                raise ValueError(f"{location}: invalid record id")
            yield location, row


def single_line(text, location):
    if (not isinstance(text, str) or not text.strip()
            or not text.isprintable() or len(text.splitlines()) != 1):
        raise ValueError(f"{location}: expected nonempty single-line text")
    return text.strip()


def compile_notebook(consolidation, corrections):
    records = {}
    for location, row in read_rows(consolidation, {"id", "section", "text"}):
        record_id, section = row["id"], row["section"]
        if not isinstance(section, str) or section not in SECTIONS:
            raise ValueError(f"{location}: unknown section")
        if record_id in records:
            raise ValueError(f"{location}: duplicate record")
        records[record_id] = (section, single_line(row["text"], location))

    for location, row in read_rows(corrections, {"id", "text"}):
        record_id, text = row["id"], row["text"]
        if record_id not in records:
            raise ValueError(f"{location}: correction targets an unknown record")
        section, _ = records[record_id]
        records[record_id] = (section, None if text is None else single_line(text, location))

    entries = {section: [] for section in SECTIONS}
    for section, text in records.values():
        if text is not None:
            escaped = re.sub(r"([\\`*_{}\[\]()<>!&|~#+-])", r"\\\1", text)
            escaped = re.sub(r"^(\d{1,9})\.(?=\s|$)", r"\1\\.", escaped)
            entries[section].append(f"- {escaped}")

    body = []
    for section, heading in SECTIONS.items():
        body.extend((f"## {heading}", "", *entries[section], ""))
    body = body[:-1]
    line_count = len(body) + 4
    if not MIN_LINES <= line_count <= MAX_LINES:
        raise ValueError(f"expected {MIN_LINES}-{MAX_LINES} lines, generated {line_count}")
    content = "\n".join(body) + "\n"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return f"# Lead notebook\n\nVersion: v1-{digest}\n\n{content}"


def write_notebook(output, notebook):
    # Publish only after the complete notebook has been written.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=output.parent, delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(notebook)
            stream.close()
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consolidation", type=Path, required=True)
    parser.add_argument("--corrections", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        inputs = (args.consolidation, args.corrections)
        for path in inputs:
            if args.output.resolve() == path.resolve() or (
                args.output.exists() and path.exists() and args.output.samefile(path)
            ):
                raise ValueError("output must differ from both input files")
        write_notebook(args.output, compile_notebook(*inputs))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
