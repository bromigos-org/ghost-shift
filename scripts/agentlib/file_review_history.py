"""Select earlier review findings by their recorded file paths."""

from collections.abc import Iterable


def matching_findings(touched_paths: Iterable[str], findings: Iterable[dict]) -> list[dict]:
    """Return matching rows in input order.

    A row's optional `path` and the touched paths are repository-relative
    strings. Matching uses the full path, and a missing or empty path
    never matches.
    """
    touched = set(touched_paths)
    touched.discard("")
    return [finding for finding in findings if finding.get("path") in touched]
