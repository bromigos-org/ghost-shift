"""The shift doctor's `core_services` check (docs/shift-doctor.md): the services
the ghosts depend on (the session store, the brokers, the leads, the BRODEC
bridge, the LiteLLM gateway) restarting, near their memory limit or failing
their readiness probe, read from the lab's alarms (`lab_alarms`; lab-infra
helm/kube-prometheus-stack group `core-services`), never a query of its own. 2026-12-12: the session store
sat at its 256Mi limit for three days, restarted 129 times, then crash-looped
for two hours, and nothing said so (lab-infra#930, control#2807)."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (sets up the import path)
from agentlib import doctor, schedroute, schedules


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"control_repo": "example/agents", "lab_repo": "lab-infra", "taken_at": "2026-12-12T17:20:00Z"}


def alarms(*rows):
    """`lab_alarms` firing: (alertname, namespace) pairs."""
    return answer(lab_alarms=[({"alertname": name, "severity": "warning", "namespace": ns}, 1) for name, ns in rows])


class CoreServices(unittest.TestCase):
    def test_the_store_near_its_memory_limit_and_restarting_is_a_chart_change_for_a_ghost(self):
        """The incident as the lab's alarms would have read it on 12-09."""
        (found,) = doctor.check_core_services(GITHUB, alarms(("CoreServiceRestarting", "session-store"), ("CoreServiceMemoryNearLimit", "session-store")))
        self.assertEqual((found.check, found.key, found.action, found.repo, found.lane, found.kind, found.severity),
                         ("core_services", "core_services:session-store", "pr", "lab-infra", "lead", "ops", "block"))
        self.assertEqual(found.facts, {"namespace": "session-store", "signals": ["memory", "restarts"]})
        self.assertIn("the session store", found.ticket_title)
        self.assertIn("near its memory limit", found.ticket_title)
        self.assertIn("`CoreServiceMemoryNearLimit` is firing", found.ticket_body)
        self.assertIn("memory limit and request in its chart", found.ticket_body)
        self.assertIn("the account broker tells the founders' channel directly", found.ticket_body)
        for part in ("## Evidence", "## What to do", "## Done when", "--context default", "group `core-services`"):
            self.assertIn(part, found.ticket_body)

    def test_readiness_failing_is_slow_and_the_leads_ticket(self):
        (found,) = doctor.check_core_services(GITHUB, alarms(("CoreServiceReadinessFailing", "brodec-vector")))
        self.assertEqual((found.facts["signals"], found.severity, found.action, found.lane), (["probe"], "slow", "ticket", "lead"))
        self.assertIn("the BRODEC bridge", found.ticket_title)
        self.assertNotIn("founders' channel directly", found.ticket_body)
        (found,) = doctor.check_core_services(GITHUB, alarms(("CoreServiceRestarting", "lead-personal")))
        self.assertTrue(found.title.startswith("Personal's lead (VECTOR) is unhealthy"), found.title)

    def test_every_connection_in_use_says_to_bound_the_read_first(self):
        (found,) = doctor.check_core_services(GITHUB, alarms(("CoreServiceConnectionsFull", "session-store")))
        self.assertEqual((found.facts["signals"], found.severity, found.action), (["connections"], "slow", "ticket"))
        self.assertTrue(found.ticket_title.endswith("every connection in use"), found.ticket_title)
        self.assertIn("before raising its pool", found.ticket_body)

    def test_its_own_tickets_are_known_by_their_key_and_title(self):
        for name in doctor.CORE_ALARMS:
            for ns in ("session-store", "agent-broker", "agent-broker-personal", "lead-personal", "brodec-vector", "litellm"):
                (found,) = doctor.check_core_services(GITHUB, alarms((name, ns)))
                key = f"finding/{schedroute.finding_fp('shift-doctor', found.key)}/20261221"
                self.assertTrue(doctor.core_service_fix(key, found.ticket_title), found.ticket_title)
                other = f"finding/{schedroute.finding_fp('price-watch', found.key)}/20261221"
                for not_its in ("ghost/1/ticket/1", other, f"finding/{schedroute.fingerprint(found.ticket_title)}/20261221", "", None):
                    self.assertFalse(doctor.core_service_fix(not_its, found.ticket_title), "anybody else's words count for nothing")
        self.assertTrue(doctor.core_service_fix("finding/df3478b221c9b859/20261221", "Fix the session store (`session-store`): restarting"), "ticket 4463")
        for title in ("Fix the photo library (`arr-stack`): restarting", "Fix the session store", "", None):
            self.assertFalse(doctor.core_service_fix("finding/df3478b221c9b859/20261221", title))

    def test_only_its_alarms_on_core_services_and_never_an_ignored_one(self):
        self.assertEqual(doctor.check_core_services(GITHUB, alarms(("CoreServiceRestarting", "arr-stack"))), [])
        self.assertEqual(doctor.check_core_services(GITHUB, alarms(("KubePodCrashLooping", "session-store"), ("Watchdog", ""))), [],
                         "a crash loop is outages' and the running check's")
        ignored = {**GITHUB, "lab_ignore": ["session-store"]}
        self.assertEqual(doctor.check_core_services(ignored, alarms(("CoreServiceRestarting", "session-store"))), [])

    def test_the_same_alarms_keep_one_ticket_and_a_new_one_changes_it(self):
        a = doctor.check_core_services(GITHUB, alarms(("CoreServiceRestarting", "litellm")))[0]
        b = doctor.check_core_services(GITHUB, alarms(("CoreServiceRestarting", "litellm"), ("CoreServiceRestarting", "litellm")))[0]
        c = doctor.check_core_services(GITHUB, alarms(("CoreServiceRestarting", "litellm"), ("CoreServiceMemoryNearLimit", "litellm")))[0]
        self.assertEqual(a.fingerprint, b.fingerprint)
        self.assertNotEqual(a.fingerprint, c.fingerprint)
        self.assertEqual(c.key, "core_services:litellm")

    def test_what_outages_reports_is_left_to_it(self):
        lab = {"results": {**alarms(("CoreServiceRestarting", "session-store"))["results"],
                           **answer(pods_waiting_bad_minutes_15m=[({"namespace": "session-store", "pod": "session-store-68bbf9dc46-rx52r",
                                                                    "reason": "CrashLoopBackOff"}, 14)])["results"]}}
        self.assertEqual([f.check for f in doctor.check_outages(GITHUB, lab)], ["outage"])
        self.assertEqual(doctor.check_core_services(GITHUB, lab), [])

    def test_nothing_when_unanswered(self):
        self.assertEqual(doctor.check_core_services(GITHUB, None), [])
        self.assertEqual(doctor.check_core_services(GITHUB, {"results": {"lab_alarms": {"status": "error", "reason": "x"}}}), [])
        self.assertEqual(doctor.check_core_services(GITHUB, answer(lab_alarms=[])), [])

    def test_the_names_of_the_core_services(self):
        self.assertEqual([doctor.core_service(n) for n in ("session-store", "agent-broker", "agent-broker-sandbox", "lead-bromigos",
                                                           "brodec-vector", "litellm", "arr-stack")],
                         ["the session store", "the account broker", "sandbox's broker", "bromigos's lead (VECTOR)",
                          "the BRODEC bridge", "the LiteLLM gateway", ""])

    def test_registered_with_no_query_of_its_own(self):
        self.assertIn("core_services", dict(doctor.CHECKS))
        self.assertIn("core_services", schedules.DOCTOR_CHECKS)
        self.assertIn("core_services", doctor.LAB_CHECKS)
        self.assertIn("lab_alarms", doctor.OPTIONAL_LAB_QUERIES)
        self.assertFalse([n for n in {**doctor.LAB_QUERIES, **doctor.OPTIONAL_LAB_QUERIES} if n.startswith("core_")],
                         "the broker takes 40 queries; five more crash-looped it (lab-infra#935)")
        self.assertEqual(set(doctor.CORE_ALARMS), {"CoreServiceRestarting", "CoreServiceMemoryNearLimit", "CoreServiceReadinessFailing", "CoreServiceConnectionsFull"})


if __name__ == "__main__":
    unittest.main()
