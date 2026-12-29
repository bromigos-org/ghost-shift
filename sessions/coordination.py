from __future__ import annotations

import hashlib
import re
import threading
from typing import TYPE_CHECKING

import psycopg
from psycopg.types.json import Jsonb

from agentlib.coordination import parse

if TYPE_CHECKING:
    from sessions import Tenant, Writer, WriterPort

BATCH_SIZE = 25
EXCLUDED_LANES = ("done", "proposed", "not_yet", "cancelled", "canceled", "merged", "closed")
STALLED_LANES = ("blocked", "needs_you", "lead", "failed", "waiting", "paused")
DELIVERABLE = ("queued", "delivered", "read", "answered", "acknowledged")


def _receipt(conn, tenant: Tenant, key: str, kind: str) -> dict:
    counts = dict(active=0, next_run=0, ended=0, refused=0, inactive=0, pending=0)
    grouped = conn.execute("SELECT receipt->>'state', receipt #>> '{delivery,when}', receipt->>'http_status', count(*) "
                           "FROM owner_coordination_target WHERE tenant_id = %s AND command_key = %s GROUP BY 1, 2, 3", (tenant.id, key)).fetchall()
    for state, when, status, count in grouped:
        bucket = "pending" if status is None else "refused"
        if status == "200":
            if state in DELIVERABLE:
                bucket = {"now": "active", "next_run": "next_run", "ended": "ended"}.get(when, "inactive")
            elif state in ("expired", "stale_pane", "declined", "withdrawn"):
                bucket = "inactive"
        counts[bucket] += count
    rows = conn.execute("SELECT session_id, short_id, receipt FROM owner_coordination_target "
                        "WHERE tenant_id = %s AND command_key = %s AND receipt IS NOT NULL ORDER BY short_id, session_id LIMIT %s",
                        (tenant.id, key, BATCH_SIZE)).fetchall()
    return {"schema": 1, "command_id": key, "kind": kind, "recipients": sum(counts.values()), "counts": counts,
            "receipts": [{"session_id": row[0], "short_id": row[1], **row[2]} for row in rows],
            "receipts_truncated": sum(counts.values()) - counts["pending"] > len(rows)}


def handle(port: WriterPort, writer: Writer, tenant: Tenant, body: bytes) -> tuple:
    from sessions import BAD_REQUEST, FORBIDDEN, NOT_FOUND, UNAVAILABLE, Busy, as_tenant, error, json_object, redact

    if len(writer.subs) != 1 or port.store.member_role(tenant, writer.subs[0]) != "owner":
        return FORBIDDEN
    try:
        data = json_object(body)
    except ValueError:
        return BAD_REQUEST
    if (set(data) != {"text", "ref", "provenance", "channel"} or data.get("provenance") != "owner_verified"
            or data.get("channel") != "brodec-dm" or not isinstance(data.get("ref"), str)
            or not re.fullmatch(r"\$[!-~]{1,254}", data["ref"]) or not isinstance(data.get("text"), str)
            or len(data["text"]) > 4096):
        return BAD_REQUEST
    command = parse(data["text"])
    if command is None:
        return BAD_REQUEST
    owner = writer.subs[0]
    key = hashlib.sha256(f"{writer.name}\n{owner}\n{data['ref']}".encode()).hexdigest()
    digest = hashlib.sha256(data["text"].encode()).hexdigest()
    try:
        with port.store.pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (tenant.id + key,))
            prior = conn.execute("SELECT digest FROM owner_coordination WHERE tenant_id = %s AND command_key = %s", (tenant.id, key)).fetchone()
            if prior:
                if prior[0] != digest:
                    return 409, error("conflict", "this owner message already names another command")
            else:
                rows = conn.execute("SELECT id, short_id, snapshot FROM session WHERE tenant_id = %s AND kind = 'fleet_task' "
                                    "AND closed_at IS NULL ORDER BY short_id", (tenant.id,)).fetchall()
                if command.scope == "named":
                    rows = [row for row in rows if f"GS-{row[1]}" in command.targets]
                    if len(rows) != len(command.targets):
                        return NOT_FOUND
                elif command.scope == "stalled":
                    rows = [row for row in rows if (row[2] or {}).get("lane") in STALLED_LANES]
                else:
                    rows = [row for row in rows if (row[2] or {}).get("lane") not in EXCLUDED_LANES]
                targets = [{"session_id": row[0], "short_id": f"GS-{row[1]}"} for row in rows]
                conn.execute("INSERT INTO owner_coordination (tenant_id, command_key, owner_sub, writer_name, digest, source_ref, kind, message_text) "
                             "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", (tenant.id, key, owner, writer.name, digest, data["ref"], command.kind, redact(command.text)))
                conn.execute("INSERT INTO owner_coordination_target (tenant_id, command_key, session_id, short_id) "
                             "SELECT %s, %s, t.session_id, t.short_id FROM jsonb_to_recordset(%s) AS t(session_id text, short_id text)",
                             (tenant.id, key, Jsonb(targets)))
            answer = _receipt(conn, tenant, key, command.kind)
        port.log(event="coordination", decision="recorded", writer=writer.name, tenant=tenant.slug, command_id=key,
                 recipients=answer["recipients"], pending=answer["counts"]["pending"])
        return 200, answer
    except Busy:
        return UNAVAILABLE


class Worker:
    def __init__(self, port: WriterPort):
        self.port = port
        self.stop = threading.Event()

    def step(self) -> int:
        from sessions import FORBIDDEN, as_tenant

        sent = 0
        for tenant in self.port.config.tenants.values():
            with self.port.store.pool.connection() as conn, conn.transaction():
                as_tenant(conn, tenant.id)
                rows = conn.execute("SELECT t.command_key, t.session_id, c.owner_sub, c.writer_name, c.kind, c.message_text "
                                    "FROM owner_coordination_target t JOIN owner_coordination c USING (tenant_id, command_key) "
                                    "WHERE t.tenant_id = %s AND t.receipt IS NULL ORDER BY c.created_at, t.session_id LIMIT %s",
                                    (tenant.id, BATCH_SIZE - sent)).fetchall()
            for key, session_id, owner, writer_name, kind, text in rows:
                if self.stop.is_set():
                    return sent
                permitted = any(w.name == writer_name and w.profile == "lead" and w.tenants == (tenant.slug,) and w.subs == (owner,)
                                for w in self.port.config.writers) and self.port.store.member_role(tenant, owner) == "owner"
                status, receipt = FORBIDDEN
                if permitted:
                    sender = {"party": f"person:{owner}", "session_id": None, "actor": {"kind": "person", "id": owner, "role": "owner"}, "kind": "person"}
                    message = {"key": hashlib.sha256(f"{key}/{session_id}".encode()).hexdigest()[:32], "kind": kind,
                               "text": text, "reply_to": None, "refs": [], "expires_in": 604800}
                    status, receipt = self.port.store.send_message(tenant, sender, session_id, message)
                with self.port.store.pool.connection() as conn, conn.transaction():
                    as_tenant(conn, tenant.id)
                    conn.execute("UPDATE owner_coordination_target SET receipt = COALESCE(receipt, %s) "
                                 "WHERE tenant_id = %s AND command_key = %s AND session_id = %s",
                                 (Jsonb({"http_status": status, **receipt}), tenant.id, key, session_id))
                sent += 1
            if sent >= BATCH_SIZE:
                break
        return sent

    def run(self) -> None:
        from sessions import Busy

        while not self.stop.is_set():
            try:
                sent = self.step()
            except (Busy, psycopg.Error) as error:
                self.port.log(event="coordination", decision="retry", reason=type(error).__name__)
                self.stop.wait(2)
                continue
            except Exception as error:  # noqa: BLE001
                # Anything else is logged and tried again later, never the end
                # of this thread: /healthz counts it, and one bad step must not
                # get the whole store restarted (2026-12-14).
                self.port.log(event="coordination", decision="failed", reason=type(error).__name__)
                self.stop.wait(10)
                continue
            self.stop.wait(0.05 if sent else 0.5)
