"""Offline checks for the six research Dossiers."""

import os
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import mock

from fake_github import own_business, taken_copy
from test_pagefile import PAGE, ROOT, schedule_script as schedule, store_pages, store_screen
from test_research_pages import ANSWER, NOT_HERE, RESEARCH, THIS_BUSINESS, load
from test_review_and_schedule import Base
from agentlib import pagefile, schedules
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)


# The engine copy omits this business's marker (tests/make_copy.py).
# Keep running here even if business.yml or the research files change.
@unittest.skipUnless(THIS_BUSINESS or (not taken_copy() and os.path.isfile(os.path.join(ROOT, "tests", "test_this_business.py"))), NOT_HERE)
class ResearchDossiers(Base):
    module = schedule

    def test_dossier_configuration(self):
        names = set()
        for job_id in RESEARCH:
            with self.subTest(job=job_id):
                job = load(job_id)
                self.assertTrue(job.page)
                self.assertEqual((job.audience, job.page_audience), ("members", "members"))
                self.assertNotIn(job.name, names, "each job needs a distinct anchor title")
                names.add(job.name)
                page = pagefile.load(ROOT, job_id)
                self.assertEqual([w["kind"] for w in page["widgets"] if w["id"] == pagefile.NOTE_ID], ["note"])

    def test_first_run_creates_anchor_without_a_page_version(self):
        self.env(IN_ACCOUNT="1")
        cfg = own_business()
        digest, _, _ = schedule.tickets.split_answer(ANSWER)
        for job_id in RESEARCH:
            with self.subTest(job=job_id), mock.patch.dict(os.environ, {"IN_SCHEDULE": job_id}):
                job = load(job_id)
                self.assertIsNone(schedule.runtime.titled_issue(self.control, cfg, job.name, "", create=False))
                grant = schedule.ghosts_grant()
                self.assertIsNone(grant)
                # No broker request is expected, so this spy serves no routes.
                with mock.patch("ghosts_mcp.with_retries", side_effect=AssertionError("unexpected broker call")) as send:
                    page = schedule.write_page(job, ANSWER, grant, root=ROOT)
                    self.assertEqual((page["written"], page["version"]), (False, None))
                    self.put("schedule-file", "tickets.json", {"digest": digest, "result": {"ok": True, "page": page}})
                    self.assertEqual(schedule.file(), 0)
                    send.assert_not_called()
                anchor = schedule.runtime.titled_issue(self.control, cfg, job.name, "", create=False)
                self.assertIsNotNone(anchor)
                created = [entry for entry in self.control.did("create_issue") if entry[2] == job.name]
                self.assertEqual(len(created), 1)
                self.assertEqual(created[0][1:5], (cfg.control_repo, job.name, schedule.ownissue.BODY, (cfg.label("state"),)))


class PrivateDossiers(unittest.TestCase):
    def test_private_dossiers_are_readable_only_by_owners(self):
        job = schedules.parse("owner-research", """---
name: Owner research
when: weekdays 10:00
tools: [github-read]
visibility: private
no_public: true
audience: owners
page: true
page_audience: owners
---
Summarize research for the owners.
""")
        pages = store_pages()
        declaration = pagefile.save_body(pagefile.check(PAGE, job.id), job.id, "Research note.",
                                         "owner-research-first-run", "Scheduled research", audience=job.page_audience)
        pages.check_declaration(declaration, store_screen().Screen(()))
        self.assertEqual(declaration["audience"], "owners")

        tenant = SimpleNamespace(id="test-company")
        pid = "pg_" + "c" * 26
        author = {"kind": "ghost"}
        row = (pid, job.id, declaration["title"], "session", None, None, author,
               declaration["audience"], False, 1, "final", None, None, "", [])
        page_query = f"SELECT {pages.PAGE_COLUMNS} FROM page WHERE tenant_id = %s AND id = %s AND deleted_at IS NULL"
        # Persisted rows for pages.one(). Only the database is replaced.
        # sessions/tests/test_pages.py::PagesTest.test_who_may_make_and_open
        # exercises the direct member read against PostgreSQL.
        results = {
            ("SET LOCAL ROLE sessions_app", ()): None,
            ("SELECT set_config('app.tenant', %s, true)", (tenant.id,)): None,
            (page_query, (tenant.id, pid)): SimpleNamespace(fetchone=lambda: row),
            ("SELECT number, sha256, by_who, why, created_at, checkpoint FROM page_version WHERE tenant_id = %s AND page_id = %s "
             "ORDER BY number DESC LIMIT 100", (tenant.id, pid)):
                SimpleNamespace(fetchall=lambda: [(1, "0" * 64, author, None, None, False)]),
            ("SELECT declaration FROM page_version WHERE tenant_id = %s AND page_id = %s AND number = %s",
             (tenant.id, pid, 1)): SimpleNamespace(fetchone=lambda: (declaration,)),
            ("SELECT set_aside FROM page WHERE tenant_id = %s AND id = %s AND deleted_at IS NULL", (tenant.id, pid)):
                SimpleNamespace(fetchone=lambda: ({},)),
        }
        execute = mock.Mock(side_effect=lambda sql, args=(): results[sql, args])
        connection = SimpleNamespace(execute=execute, transaction=nullcontext)
        store = SimpleNamespace(pool=SimpleNamespace(connection=lambda: nullcontext(connection)))

        status, opened = pages.one(store, tenant, "owner", pid)
        self.assertEqual(status, 200)
        self.assertEqual(opened["page"]["page_id"], pid)
        self.assertEqual(opened["declaration"], declaration)
        for role in ("member", "viewer", "service", "ghost", None):
            with self.subTest(role=role):
                execute.reset_mock()
                self.assertEqual(pages.one(store, tenant, role, pid), pages.NOT_FOUND)
                self.assertEqual(execute.call_args, mock.call(page_query, (tenant.id, pid)))
