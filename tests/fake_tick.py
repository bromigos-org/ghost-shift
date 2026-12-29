"""A GitHub that holds one tick run and the file it kept (the artifact
`sessions-input`), for the readers of the whole status feed
(scripts/session_tick.py `newest_feed`)."""

import io
import json
import zipfile


def zipped(document: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("sessions-input.json", json.dumps(document))
    return out.getvalue()


def run(number: int, created_at: str = "2026-12-01T00:00:00Z", **other) -> dict:
    return {"id": number, "path": ".github/workflows/tick.yml", "head_branch": "main", "event": "workflow_dispatch", "status": "completed",
            "conclusion": "success", "created_at": created_at, "updated_at": created_at, **other}


def keeps(gh, *feeds):
    """`gh` (a Mock) with a tick run per feed, the newest last; None: a run
    that kept no file; False: one GitHub's allowance stopped before it planned
    (its file has no feed and says so). No feed at all: no tick yet."""
    runs = [run(700 + n, f"2026-12-01T{n:02d}:00:00Z") for n in range(len(feeds))]
    files = {700 + n: zipped({"schema": 1, "run_id": 700 + n, "by": "heartbeat", "plan": {}, "feed": feed or None, **({"planned": False} if feed is False else {})}) for n, feed in enumerate(feeds) if feed is not None}
    gh.repo.side_effect = lambda owner, name: {"default_branch": "main"}
    gh.workflow_runs.side_effect = lambda owner, name, workflow=None, created=None: list(reversed(runs)) if workflow == "tick.yml" else []
    gh.run_artifact.side_effect = lambda owner, name, number, artifact: {"id": number, "name": artifact} if number in files and artifact == "sessions-input" else None
    gh.artifact_zip.side_effect = lambda owner, name, artifact, max_bytes: files[artifact]
    return gh
