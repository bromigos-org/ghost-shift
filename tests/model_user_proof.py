"""The proof behind tests/test_desk_model_user.py's AsAnotherUser, run as root
(or root of a user namespace): this process plays deskd, DESK_MODEL_USER is
the model's user. Prints one JSON line of what it found.

    model_user_proof.py <empty folder>
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))
sys.path.insert(0, HERE)

import deskd  # noqa: E402
import modeluser  # noqa: E402
from test_desk_model_user import FakeChrome, WebSocket  # noqa: E402

CALL = r"""
import json, sys, urllib.request
base, token = sys.stdin.read().split()
request = urllib.request.Request(base + "/v1/say", data=json.dumps({"text": "hello"}).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + token})
print(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10).read().decode())
"""


def main() -> int:
    work = sys.argv[1]
    # deskd's user's home is closed to the model too (deskd.close_secrets): here, the proof's own folder.
    os.environ["HOME"] = os.path.join(work, "deskd-user")
    os.makedirs(os.environ["HOME"], mode=0o755)
    os.chmod(work, 0o755)
    shared_tmp = os.path.join(work, "tmp")
    os.mkdir(shared_tmp)
    os.chmod(shared_tmp, 0o1777)
    # What deskd holds, made as deskd makes it.
    home = os.path.join(work, "desk-home")
    os.makedirs(home, mode=0o700)
    sessions = os.path.join(work, "agent-session")
    os.makedirs(sessions, mode=0o755)
    grant = os.path.join(sessions, "grant.json")
    with open(grant, "w") as handle:
        handle.write(json.dumps({"grant": "g" * 43, "url": "http://127.0.0.1:1"}))
    os.chmod(grant, 0o644)
    profile = os.path.join(work, "profile")
    os.makedirs(os.path.join(profile, "Default"))
    with open(os.path.join(profile, "Default", "Cookies"), "w") as handle:
        handle.write("the seat's cookies")
    os.chmod(profile, 0o755)
    public = os.path.join(work, "public.txt")
    with open(public, "w") as handle:
        handle.write("code the model runs")
    os.chmod(public, 0o644)
    with mock.patch.dict(os.environ, {"DESK_SESSION_GRANT_FILE": grant, "DESK_PROFILE": profile}):
        # deskd closes what is its own first (the grant was 0644 in a 0755 folder here, on purpose).
        deskd.close_secrets(home)
        os.chmod(profile, 0o700)
        desktop = mock.Mock(xauthority=os.path.join(home, "Xauthority"), width=10, height=10, env={})
        deskd.write_xauthority(desktop.xauthority, ":99", b"\x02" * 16)
        secrets_ = deskd.model_secrets(home, desktop) + [os.path.join(profile, "Default", "Cookies"), os.path.join(home, "api-audit.jsonl")]
        model = modeluser.ModelUser()
        found = {"how": model.how, "why": model.why, "model_uid": model.uid, "public": [public]}
        found["readable_secrets"] = model.readable(secrets_)
        found["readable_public"] = model.readable([public])

        # Chrome's DevTools, through deskd only.
        hub = FakeChrome().hub()
        url = hub.serve()
        found["reaches_devtools"] = model.reaches(url)
        found["deskd_reaches_devtools"] = WebSocket(url).status == "101"

        # deskd's API: the model's user alone.
        os.makedirs(os.path.join(work, "calls"))
        call = deskd.Call(os.path.join(work, "calls"))
        board = deskd.Board(os.path.join(home, "shown"), call)
        desk = deskd.Desk(home, call, board, deskd.Artifacts(os.path.join(work, "out"), None, board), None, desktop)
        token = "t" * 32
        server = deskd.serve_api(desk, token, (model.uid,), deskd.Audit(os.path.join(home, "api-audit.jsonl")), port=0)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        said = model.run([modeluser.PYTHON, "-I", "-c", CALL], stdin=f"{base} {token}".encode())
        found["api_say"] = json.loads(said.stdout.decode() or "{}")
        try:
            import urllib.request
            request = urllib.request.Request(base + "/v1/say", data=b"{}", method="POST", headers={"Authorization": "Bearer " + token})
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10)
            found["api_from_deskd"] = 200
        except urllib.error.HTTPError as error:
            found["api_from_deskd"] = error.code

        # The brain's launch: as the model's user, its token on stdin.
        folder = model.make_dir(shared_tmp, "desk-model.")
        proc = model.spawn([modeluser.PYTHON, "-I", "-c", "import os; print(os.getuid(), len(os.environ['CLAUDE_CODE_OAUTH_TOKEN']))"],
                           {"CLAUDE_CODE_OAUTH_TOKEN": "x" * 32, "PATH": modeluser.SAFE_PATH}, os.path.join(folder, "work"),
                           files={os.path.join(folder, "home", "mcp.json"): "{}"}, stdout=subprocess.PIPE)
        out, _ = proc.communicate(timeout=60)
        uid, length = out.decode().split()
        found["brain_uid"], found["brain_token"] = int(uid), int(length)

        # `save`: its own file, never a link to deskd's.
        desk.model_uid = model.uid
        own, link = os.path.join(folder, "work", "note.txt"), os.path.join(folder, "work", "grant.txt")
        model.run(["/bin/sh", "-c", f"echo hello > {own}; ln -s {grant} {link}"])
        found["save_own"] = desk.handle("save", {"path": own, "title": "Note"}).get("ok", False)
        found["save_link_to_grant"] = desk.handle("save", {"path": link, "title": "Grant"}).get("ok", False)
        model.stop_all()
        model.remove(folder)
        server.shutdown()
        hub.stop()
        deskd.close_all()
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
