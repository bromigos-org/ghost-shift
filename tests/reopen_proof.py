"""Opens tickets again on a real Forgejo (scripts/reopen.py), written by the
broker's own code (broker/forgewrites.py), and stops it half-way on purpose:

    python3 tests/reopen_proof.py [tickets] [comments]        # 200 and 1100

In Docker, on this machine alone. It holds the forge to tests/test_reopen.py
`meaning` first, then moves as many tickets as asked, cut short again and
again in the middle of a ticket, and counts what the forge has: every one
once, none twice. Then again with people changing tickets on GitHub all the
way through, and every ticket is compared on both sides. It prints how long
each took. Needs Docker and the
`cryptography` of broker/requirements.txt; not part of CI."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "broker"))
ASKED = [int(value) for value in sys.argv[1:] if value.isdigit()] or [200, 1100]
sys.argv = sys.argv[:1]

import forge_proof as proof  # noqa: E402
import forgewrites  # noqa: E402  (the broker's)
import reopen  # noqa: E402
import test_reopen as checks  # noqa: E402
from agentlib.forgetickets import ForgeTickets  # noqa: E402
from agentlib.forgewrite import ForgeWrite  # noqa: E402

NAME = "agents-reopen-proof"
FIRST = 100001


class Engine:
    """broker/forgetokens.py's part of it: the engine's account on this forge."""

    def on(self, _business, _repository):
        return True

    def _why(self, status):
        return f"forge_{status}"

    def _send(self, _business, method, path, data, _speaker, _seconds):
        status, _headers, raw = proof.http(method, path, data, "engine")
        return status, raw


def writer(writes: forgewrites.TicketWriter, stop: dict) -> ForgeWrite:
    """The client, with the broker's own check of each ask and its own writes behind it. `stop["after"]` writes on, no answer comes any more."""
    def answer(request, **_more):
        ask = forgewrites.read_issue(request.data)
        assert ask is not None and forgewrites.allowed("tick.yml", ask["action"], ask["as"]), request.data[:300]
        if stop["after"] == 0:
            return 401, {"error": "stopped on purpose"}
        found, why = writes.write("acme", f"acme/{ask['repo']}", ask, "tick.yml#1")
        if ask["action"] in ("create", "comment"):
            stop["after"] -= 1
            stop[why] = stop.get(why, 0) + 1
            if stop["after"] == 0 and stop.get("lose"):
                return 401, {"error": "written, and the answer lost"}
        return (200, {"answer": found}) if found is not None else (503 if why not in forgewrites.REFUSALS else 409, {"error": why})
    return ForgeWrite("http://broker.example:8090", lambda _broker: "token", answer=answer, sleep=lambda _s: None,
                      environ={"GITHUB_RUN_ID": "1", "GITHUB_REPOSITORY_OWNER": "acme"})


def ask(path, params):
    return proof.http("GET", path + ("?" + urllib.parse.urlencode(params) if params else ""), user="engine")


def counted_from(number: int) -> None:
    """The next ticket's number, as the cutover raises it."""
    proof.sh("docker", "stop", NAME)
    with tempfile.TemporaryDirectory() as folder:
        held, where = os.path.join(folder, "gitea.db"), f"{NAME}:/var/lib/gitea/data"
        for part in ("gitea.db", "gitea.db-wal", "gitea.db-shm"):
            proof.sh("docker", "cp", f"{where}/{part}", folder, check=part == "gitea.db")
        base = sqlite3.connect(held)
        repos = [repo for (repo,) in base.execute("SELECT id FROM repository").fetchall()]
        assert len(repos) == 3, repos
        for repo in repos:
            base.execute("INSERT INTO issue_index (group_id, max_index) VALUES (?, ?) ON CONFLICT (group_id) DO UPDATE SET max_index = excluded.max_index", (repo, number - 1))
        base.commit()
        base.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        base.execute("PRAGMA journal_mode=DELETE")
        base.close()
        os.chmod(held, 0o666)
        proof.sh("docker", "run", "--rm", "--volumes-from", NAME, "--entrypoint", "rm", proof.IMAGE, "-f", "/var/lib/gitea/data/gitea.db-wal", "/var/lib/gitea/data/gitea.db-shm")
        proof.sh("docker", "cp", held, f"{where}/gitea.db")
    proof.sh("docker", "start", NAME)
    up()


def up() -> None:
    proof.port = int(proof.sh("docker", "port", NAME, "3000").stdout.split(":")[-1])
    for _ in range(90):
        try:
            proof.http("GET", "version")
            return
        except OSError:
            time.sleep(1)
    raise SystemExit("the forge does not start")


def many(tickets: int, comments: int) -> checks.GitHub:
    gh = checks.GitHub()
    for n in range(1, tickets + 1):
        some = comments // tickets + (n <= comments % tickets)
        gh.add(n, ("owner", "acme-agent[bot]", "builder")[n % 3], f"Ticket {n}\r\n\r\n- [ ] one\n" + "word " * 200, *(("owner", f"comment {c} of {n}\n\n" + "said " * 60) for c in range(some)),
               labels=(checks.READY, "area/web")[:n % 3], events=(("labeled", "owner", n + 1, checks.READY),))
    return gh


def move(gh, repo: str, writes, stops: list) -> tuple:
    forge, store = ForgeTickets(ask, "acme"), checks.Store()
    turns = []
    for after, lose in [*stops, (-1, False)]:
        stop = {"after": after, "lose": lose}
        mover = reopen.Mover(checks.CFG, gh, forge, writer(writes, stop), store, repo)
        began, words = time.monotonic(), mover.run()
        turns.append((round(time.monotonic() - began, 1), mover.moved, len(mover.failed), {k: v for k, v in stop.items() if k in ("written", "there", "pending")}))
        assert (store.last is None) == (after != -1), (words, mover.failed)
    return forge, store, turns


def whole(tickets: int, comments: int, writes) -> None:
    """As many as it is asked for, each once, however the ticks are cut short."""
    gh, total = many(tickets, comments), tickets + comments
    forge, store, turns = move(gh, "many", writes, [(total // 7, False), (total // 3, True), (1, True), (total // 3 + 2, False)])
    for turn in turns:
        print("a tick's part: %s s, %s tickets done, %s not, broker: %s" % turn)
    rows = forge._list("repos/acme/many/issues", "number", None, state="all", type="issues")
    said = [row for item in rows for row in forge._all_at_once(f"repos/acme/many/issues/{item['number']}/comments")]
    assert len(rows) == tickets and len(said) == comments, (len(rows), len(said))
    assert len({row["body"] for row in said}) == comments and len({row["title"] for row in rows}) == tickets
    assert store.last["count"] == tickets and min(store.rows) == FIRST
    print(f"{tickets} tickets and {comments} comments, each once, in {sum(turn[0] for turn in turns):.0f} s over {len(turns)} parts; the rows are {len(json.dumps(list(store.rows.values()))) // 1024} KiB")


def main() -> int:
    proof.WORDS["engine"] = proof.secrets.token_hex(12)
    proof.sh("docker", "rm", "-f", "-v", NAME, check=False)
    try:
        proof.sh("docker", "run", "-d", "--name", NAME, "-p", "127.0.0.1::3000", "-e", "FORGEJO__security__INSTALL_LOCK=true", "-e", "FORGEJO__database__DB_TYPE=sqlite3", proof.IMAGE)
        up()
        for user in ("root1", "engine"):
            proof.sh("docker", "exec", NAME, "forgejo", "admin", "user", "create", "--admin", "--username", user, "--password", proof.WORDS[user], "--email", f"{user}@x.invalid",
                     "--must-change-password=false")
        proof.do("POST", "orgs", {"username": "acme"})
        for name in (checks.READY, "agent-hold", forgewrites.NOT_PLANNED):         # what the organisation has before a repository moves
            proof.do("POST", "orgs/acme/labels", {"name": name, "color": "#00aabb", "description": "d"})
        for repo in ("app", "many", "busy"):
            proof.do("POST", "orgs/acme/repos", {"name": repo, "default_branch": "main", "auto_init": True})
        counted_from(FIRST)
        engine = proof.do("GET", "user", user="engine")["id"]
        checks.CFG.sessions_forge_people = {engine: checks.CFG.bot_login}
        forgewrites.forgewake = types.SimpleNamespace(account=lambda *_: ("engine", ""))
        writes = forgewrites.TicketWriter(Engine(), "", persist=lambda: True)

        _, store, _ = move(checks.story(), "app", writes, [])
        people = {engine: "acme-agent[bot]"}
        checks.meaning(checks.unittest.TestCase(), ForgeTickets(ask, "acme", people=people, origins=store.origins, edits=lambda *_: []), ForgeTickets(ask, "acme", people=people), FIRST)
        print("the same meaning on a real forge")

        tickets, comments = ASKED
        total = tickets + comments
        if "busy" not in sys.argv[1:]:          # `busy`: people at work alone, half the time
            whole(tickets, comments, writes)
        # People at work on it on GitHub from the first read to the last, and each tick cut short.
        busy, store, forge = checks.Changing(tickets, comments, each=20), checks.Store(), ForgeTickets(ask, "acme")
        began, ticks = time.monotonic(), 0
        while store.last is None:
            ticks += 1
            assert ticks < 60, mover.failed
            stop = {"after": total // 3 if ticks < 4 else -1, "lose": ticks % 2 == 0}
            mover = reopen.Mover(checks.CFG, busy, forge, writer(writes, stop), store, "busy")
            words = mover.run()
        print(f"with people at work on it, {time.monotonic() - began:.0f} s in {ticks} ticks: {words}")
        print("  changed on GitHub meanwhile:", ", ".join(f"{n} {what}" for what, n in busy.did.most_common()))
        same = checks.compare(busy, ForgeTickets(ask, "acme", people=people, origins=store.origins, edits=lambda *_: []), "busy")
        print("  the same on both sides:", ", ".join(f"{n} {what}" for what, n in same.items()))
        print(f"  made anew and closed: {len(store.last['twice'])}")
        return 0
    finally:
        proof.sh("docker", "rm", "-f", "-v", NAME, check=False)


if __name__ == "__main__":
    sys.exit(main())
