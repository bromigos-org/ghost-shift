"""Select earlier review findings by their recorded file paths."""

from collections.abc import Iterable


def normal_path(path) -> str:
    """`path` with every leading `./` dropped, or '' for a path that is not
    a string. Nothing else is removed: `.env`, `.github/...` and `../x` keep
    their dots."""
    if not isinstance(path, str):
        return ""
    while path.startswith("./"):
        path = path[2:]
    return path


def matching_findings(touched_paths: Iterable[str], findings: Iterable[dict]) -> list[dict]:
    """Return matching rows in input order.

    A row's optional `path` and the touched paths are repository-relative
    strings. Matching uses the full path once a leading `./` is dropped
    from each (`./Dockerfile` is `Dockerfile`), and a missing or empty path
    never matches.
    """
    touched = {normal_path(path) for path in touched_paths}
    touched.discard("")
    return [finding for finding in findings if normal_path(finding.get("path")) in touched]
