"""forgehooks.py: the lab forge's webhook into the event bus (docs/events.md,
"The lab forge's events"; control#2861, F2). The deliveries are real: what
Forgejo 15.0.13 sent to an org webhook on 2026-12-22 while two ghost
accounts pushed, opened a pull request, commented, asked for changes,
approved, and an admin merged (forgejo_webhooks.json, trimmed to the fields
read plus some that must never leak). A stand-in store's writers' port and
the real router; no network."""

import hashlib
import hmac
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgehooks  # noqa: E402
import relay  # noqa: E402
from test_relay import Broker  # noqa: E402
from webhook import WebhookPort  # noqa: E402
import hashlib as _h  # noqa: E402

NOW = 1_797_900_000.0
SECRET = "S3cretS3cretS3cretS3cretS3cretS3cretS3cretS3cret"
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "forgejo_webhooks.json"), encoding="utf-8") as _handle:
    REAL = json.load(_handle)
FORGE = {"name": "forge", "kind": "forge", "arrives": "lab",
         "rules": [{"when": {"type": ["pull_request.opened", "pull_request.closed", "review.approved", "review.rejected"]}, "then": ["tick"]}]}


def registry(*sources):
    return relay.parse_events_config(json.dumps({"businesses": {"acme": {"sources": list(sources)}}}), {"acme", "other"})


def real(event_type, action=None):
    return next(d for d in REAL if d["headers"]["x-forgejo-event-type"] == event_type and (action is None or d["body"].get("action") == action))


class Intake(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "acme"))
        with open(os.path.join(self.dir.name, "acme", forgehooks.SECRET_FILE), "w", encoding="ascii") as handle:
            handle.write(SECRET + "\n")
        self.broker = Broker()
        self.setup(registry(FORGE))

    def setup(self, cfg):
        self.router = relay.Router(self.broker, cfg, None, clock=lambda: NOW)
        self.hooks = forgehooks.ForgeHooks(self.broker, cfg, lambda: self.router, self.dir.name, log=self.broker.log, clock=lambda: NOW,
                                           orgs={"acme": "acme"})
        self.port = forgehooks.ForgePort(self.hooks)

    def post(self, delivery, business="acme", secret=SECRET, body=None, headers=None):
        raw = body if body is not None else json.dumps(delivery["body"]).encode()
        signed = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        sent = {**{k: v for k, v in delivery["headers"].items()}, "x-forgejo-signature": signed, **(headers or {})}
        return self.port.handle("POST", f"/v1/forge/webhook/{business}", sent, "forgejo-0", raw)

    def events(self):
        return [e for _tenant, batch in self.broker.sessions.batches for e in batch if e["type"] == "event.received"]

    def facts(self, event):
        return {f["name"]: f["value"] for f in event["payload"].get("facts", [])}

    def rang(self):
        return self.broker.wakes.take("acme", "heartbeat")

    def test_a_lab_pull_request_opened_by_a_ghost_is_one_event_that_rings_the_tick(self):
        delivery = real("pull_request", "opened")
        self.assertEqual(self.post(delivery), forgehooks.OK)
        (event,) = self.events()
        payload = event["payload"]
        self.assertEqual((payload["source"], payload["type"], payload["subject"]), ("forge", "pull_request.opened", "forge/acme-work/app/pull/1"))
        self.assertEqual(payload["delivery"], "forge-" + _h.sha256(json.dumps(delivery["body"]).encode()).hexdigest()[:32])
        self.assertEqual(event["source"]["key"], f"events/forge/{payload['delivery']}")
        sha = delivery["body"]["pull_request"]["head"]["sha"][:7]
        self.assertEqual(self.facts(event), {"repo": "acme/app", "sender": "ghost", "branch": "agent/issue-7", "sha": sha, "pr": "1",
                                             "state": "open", "item": "ticket 7"})
        self.assertTrue(self.rang())

    def stopped(self, ago):
        return datetime.fromtimestamp(self.hooks.clock() - ago, timezone.utc).isoformat()

    def test_a_run_s_end_sent_again_wakes_nobody(self):
        told = []
        self.broker.run_chain = types.SimpleNamespace(checks_done=lambda *a: told.append(a) or True)

        def ended(stopped, number=3):
            run = {"id": number, "repository": {"full_name": "acme-work/app"}, "workflow_id": "ci.yml", "commit_sha": "c" * 40, "stopped": stopped}
            return self.post({"headers": {"x-forgejo-event-type": "action_run_success"}, "body": {"action": "success", "run": run}})
        fresh = self.stopped(5)
        self.assertEqual([ended(fresh), ended(fresh), ended(fresh, 4)], [forgehooks.OK, forgehooks.IGNORED, forgehooks.OK], "the same body once, another run's its own")
        for stopped in (self.stopped(forgehooks.RUN_END_SECONDS + 5), self.stopped(-forgehooks.RUN_END_AHEAD_SECONDS - 5), None, "soon", 5):
            self.assertEqual(ended(stopped, 9), forgehooks.IGNORED, stopped)
        self.assertEqual(len(told), 2)

    def test_a_run_that_ended_wakes_who_waits_for_its_commit_and_is_no_event(self):
        run = {"id": 3, "repository": {"id": 1, "full_name": "acme-work/app"}, "workflow_id": "lab-checks.yml", "prettyref": "candidate/issue-1", "commit_sha": "c" * 40, "status": "success", "stopped": self.stopped(5)}
        told = []
        self.broker.run_chain = types.SimpleNamespace(checks_done=lambda *a: told.append(a) or True)

        def ended(kind="action_run_success", action="success", **more):
            return self.post({"headers": {"x-forgejo-event-type": kind}, "body": {"action": action, "run": {**run, **more}, "prior_status": "running"}})
        self.assertEqual(ended(), forgehooks.OK)
        self.assertEqual(ended("action_run_failure", "failure", repository={"full_name": "acme/app"}), forgehooks.OK)
        self.assertEqual(told, [("acme", ["acme-work/app", "acme/app"], "c" * 40, ("acme-work/app", "lab-checks.yml")), ("acme", ["acme/app"], "c" * 40, ("acme/app", "lab-checks.yml"))])
        for bad in (dict(action="failure"), dict(commit_sha="c" * 39), dict(commit_sha=None), dict(repository={"full_name": "else/app"}), dict(repository=None)):
            self.assertEqual(ended(**bad), forgehooks.IGNORED, bad)
        self.assertEqual(self.post({"headers": {"x-forgejo-event-type": "action_run_success"}, "body": {"action": "success", "run": None}}), forgehooks.IGNORED)
        self.broker.run_chain = None
        self.assertEqual(ended(), forgehooks.IGNORED, "no run chain here")
        self.assertEqual((len(told), self.events()), (2, []))

    def test_reviews_say_which_way_and_who(self):
        for event_type, kind in (("pull_request_review_rejected", "review.rejected"), ("pull_request_review_approved", "review.approved")):
            self.assertEqual(self.post(real(event_type)), forgehooks.OK)
            event = self.events()[-1]
            self.assertEqual(event["payload"]["type"], kind)
            self.assertEqual(self.facts(event)["sender"], "ghost")
            self.assertTrue(self.rang(), kind)

    def test_a_push_and_a_comment_are_kept_on_the_bus_without_a_ring(self):
        pushes = [d for d in REAL if d["headers"]["x-forgejo-event-type"] == "push"]
        for delivery in pushes:
            self.assertEqual(self.post(delivery), forgehooks.OK)
        self.assertEqual(self.post(real("pull_request_comment")), forgehooks.OK)
        kinds = [(e["payload"]["type"], e["payload"]["subject"], self.facts(e).get("branch")) for e in self.events()]
        self.assertEqual(kinds, [("push", "forge/acme-work/app/branch/agent/issue-7", "agent/issue-7"),
                                 ("push", "forge/acme-work/app/branch/agent/issue-7", "agent/issue-7"),
                                 ("push", "forge/acme-work/app/branch/main", "main"), ("comment.created", "forge/acme-work/app/pull/1", "agent/issue-7")])
        self.assertEqual(self.facts(self.events()[2])["sender"], "person", "an account that is no ghost's is never named")
        self.assertFalse(self.rang())

    def test_a_merge_says_merged(self):
        self.assertEqual(self.post(real("pull_request", "closed")), forgehooks.OK)
        (event,) = self.events()
        self.assertEqual((event["payload"]["type"], self.facts(event)["state"], self.facts(event)["sender"]), ("pull_request.closed", "merged", "person"))

    def test_no_words_or_addresses_reach_the_store_or_the_log(self):
        for delivery in REAL:
            self.post(delivery)
        kept = json.dumps(self.broker.sessions.batches) + json.dumps(self.broker.lines)
        for word in ("fix it", "a comment", "ticket 7: work", "@", "noreply", "x.invalid", "admin1", "more", SECRET):
            self.assertNotIn(word, kept, word)

    def test_the_same_signed_body_again_acts_once_whatever_its_headers_say(self):
        delivery = real("pull_request", "opened")
        self.post(delivery)
        self.assertTrue(self.rang())
        self.assertEqual(self.post(delivery, headers={"x-forgejo-delivery": "00000000-0000-4000-8000-000000000000"}), forgehooks.OK)
        self.assertFalse(self.rang())
        self.assertEqual(self.broker.lines[-1]["reason"], "duplicate")

    def test_the_type_comes_from_the_signed_body_and_the_header_must_agree(self):
        # Forgejo signs the body alone. A captured change request sent again as
        # an approval is no event; nor a comment sent as a push.
        rejected = real("pull_request_review_rejected")
        for claimed in ("pull_request_review_approved", "pull_request", "push"):
            self.assertEqual(self.post(rejected, headers={"x-forgejo-event-type": claimed}), forgehooks.IGNORED, claimed)
        self.assertEqual(self.post(real("pull_request_comment"), headers={"x-forgejo-event-type": "push"}), forgehooks.IGNORED)
        self.assertEqual(self.events(), [])
        self.assertFalse(self.rang())
        self.assertEqual(forgehooks.kind_of(real("pull_request_review_approved")["body"]), "pull_request_review_approved")
        self.assertEqual(forgehooks.kind_of(real("push")["body"]), "push")
        self.assertEqual(forgehooks.kind_of({}), "")

    def test_a_sync_header_needs_a_signed_sync_and_a_comment_must_be_new(self):
        opened = real("pull_request", "opened")
        self.assertEqual(self.post(opened, headers={"x-forgejo-event-type": "pull_request_sync"}), forgehooks.IGNORED)
        synced = {"headers": {**opened["headers"], "x-forgejo-event-type": "pull_request_sync"}, "body": {**opened["body"], "action": "synchronized"}}
        self.assertEqual(self.post(synced), forgehooks.OK)
        self.assertEqual(self.events()[-1]["payload"]["type"], "pull_request.synchronized")
        comment = real("pull_request_comment")
        for action in ("edited", "deleted"):
            self.assertEqual(self.post({"headers": comment["headers"], "body": {**comment["body"], "action": action}}), forgehooks.IGNORED, action)
        self.assertEqual(len(self.events()), 1)

    def test_nothing_is_written_before_the_router_is_there(self):
        self.hooks.router = lambda: None
        self.assertEqual(self.post(real("pull_request", "opened")), forgehooks.AWAY)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.broker.lines[-1]["reason"], "no_router")

    def test_a_receipt_other_than_appended_acts_on_nothing_and_says_which(self):
        for word in ("conflict", "refused", "odd"):
            self.hooks.append = lambda _b, _n, events, w=word: [{"status": w}]
            self.assertEqual(self.post(real("pull_request", "opened")), forgehooks.OK)
            self.assertFalse(self.rang(), word)
            self.assertEqual((self.broker.lines[-1]["decision"], self.broker.lines[-1]["reason"]),
                             ("not_acted", word if word != "odd" else "other_receipt"))

    def test_other_events_are_answered_and_ignored(self):
        self.assertEqual(self.post(real("create")), forgehooks.IGNORED)
        self.assertEqual(self.post(real("create"), headers={"x-forgejo-event-type": "ignore_all_rules"}), forgehooks.IGNORED)
        self.assertEqual(self.broker.lines[-1]["forge_event"], "other", "an event type nobody knows is never logged as sent")
        odd = {"headers": {**real("pull_request", "opened")["headers"], "x-forgejo-event-type": "pull_request"},
               "body": {**real("pull_request", "opened")["body"], "action": "label_updated"}}
        self.assertEqual(self.post(odd), forgehooks.IGNORED)
        self.assertEqual(self.events(), [])

    def test_a_bad_or_missing_signature_or_delivery_is_refused(self):
        delivery = real("pull_request", "opened")
        self.assertEqual(self.post(delivery, secret="another-secret-of-length"), forgehooks.FORBIDDEN)
        self.assertEqual(self.post(delivery, headers={"x-forgejo-signature": ""}), forgehooks.FORBIDDEN)
        # The signature is of the very body: one byte more is refused.
        raw = json.dumps(delivery["body"]).encode()
        signed = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        self.assertEqual(self.port.handle("POST", "/v1/forge/webhook/acme", {**delivery["headers"], "x-forgejo-signature": signed}, "f", raw + b" "),
                         forgehooks.FORBIDDEN)
        self.assertEqual(self.events(), [])
        self.assertFalse(self.rang())

    def test_no_source_or_no_secret_is_not_found(self):
        self.assertEqual(self.post(real("pull_request", "opened"), business="other"), forgehooks.NOT_FOUND)
        self.setup(registry({**FORGE, "enabled": False}))
        self.assertEqual(self.post(real("pull_request", "opened")), forgehooks.NOT_FOUND)
        self.setup(registry(FORGE))
        os.remove(os.path.join(self.dir.name, "acme", forgehooks.SECRET_FILE))
        self.assertEqual(self.post(real("pull_request", "opened")), forgehooks.NOT_FOUND)
        self.assertEqual(self.port.handle("GET", "/v1/forge/webhook/acme", {}, "f", b""), forgehooks.NOT_ALLOWED)

    def test_the_store_away_is_a_503(self):
        self.broker.sessions.away = True
        self.assertEqual(self.post(real("pull_request", "opened")), forgehooks.AWAY)
        self.assertFalse(self.rang())

    def test_its_port_serves_the_forge_route_and_nothing_else(self):
        # The shared webhook port also serves Alertmanager's route, which takes
        # an alert without a token: the forge has a port of its own.
        alert = json.dumps({"version": "4", "status": "firing", "alerts": []}).encode()
        for target in ("/v1/alertmanager/acme", "/v1/plane/webhook/acme", "/v1/wake", "/v1/forge/webhook/ACME", "/v1/forge/webhook/acme/x"):
            self.assertEqual(self.port.handle("POST", target, {}, "f", alert), forgehooks.NOT_FOUND, target)
        # And the shared port does not serve the forge's.
        shared = WebhookPort(sites={}, secret_dir="", wakes=self.broker.wakes, log=self.broker.log, clock=lambda: NOW)
        self.assertEqual(shared.handle("POST", "/v1/forge/webhook/acme", {}, "f", json.dumps(real("push")["body"]).encode())[0], 404)
        self.assertEqual(self.port.body_limit("POST", "/v1/forge/webhook/acme"), forgehooks.MAX_BODY_BYTES)

    def test_a_deleted_branch_and_odd_shapes(self):
        push = real("push")
        gone = {"headers": push["headers"], "body": {**push["body"], "after": "0" * 40}}
        self.assertEqual(self.post(gone), forgehooks.OK)
        self.assertEqual((self.events()[-1]["payload"]["type"], "sha" in self.facts(self.events()[-1])), ("push.deleted", False))
        for body in ({**push["body"], "ref": "refs/tags/v1"}, {**push["body"], "repository": {"full_name": "no-slash"}}, {**push["body"], "after": "x"}):
            self.assertEqual(self.post({"headers": push["headers"], "body": body}), forgehooks.IGNORED)
        self.assertEqual(self.post(push, body=b"not json"), forgehooks.BAD)
        # A branch the bus does not know by shape is `other`: never its name, a key in it or not
        # (2026-12-22 review: an AWS-style key holds a slash, so no filter of parts is proof).
        token, aws = "ghp_" + "A" * 36, "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        for name in (token, aws, "x" * 45, "feature/" + aws, "glpat-abcdefghijklmnopqrst", "other"):
            self.assertEqual(self.post({"headers": push["headers"], "body": {**push["body"], "ref": f"refs/heads/{name}"}}), forgehooks.OK)
            event = self.events()[-1]
            self.assertEqual((event["payload"]["subject"], "branch" in self.facts(event)), ("forge/acme-work/app/unnamed-branch", False), name)
        opened = real("pull_request", "opened")
        for name in ("x" * 45, aws):
            body = {**opened["body"], "pull_request": {**opened["body"]["pull_request"], "head": {"ref": name, "sha": "a" * 40}}}
            self.assertEqual(self.post({"headers": opened["headers"], "body": body}), forgehooks.OK)
            self.assertNotIn("branch", self.facts(self.events()[-1]))
        for secret in (token, aws, "bPxRfiCYEXAMPLEKEY", "glpat-"):
            self.assertNotIn(secret, json.dumps(self.broker.sessions.batches) + json.dumps(self.broker.lines))
        # Nor a repository's name, on a push or a pull request; and only the business's own org and its working copies' are taken.
        for delivery in (push, opened):
            for full in (f"acme-work/{token}", "someone/app", "acme-other/app", "other-work/app", "glpat-abcdefghijklmnopqrst/app"):
                odd = {**delivery["body"], "repository": {"full_name": full}}
                self.assertEqual(self.post({"headers": delivery["headers"], "body": odd}), forgehooks.IGNORED, full)
        # A sender is only its kind of account, never its name.
        named = {**push["body"], "sender": {"login": "ghost-glpat-abcdefghijklmnopqrst"}}
        self.assertEqual(self.post({"headers": push["headers"], "body": named}), forgehooks.OK)
        self.assertEqual(self.facts(self.events()[-1])["sender"], "ghost")
        self.assertNotIn("glpat-", json.dumps(self.broker.sessions.batches) + json.dumps(self.broker.lines))
        self.assertNotIn(token, json.dumps(self.broker.sessions.batches) + json.dumps(self.broker.lines))

    def test_long_names_are_not_taken_for_credentials(self):
        push = real("push")
        for branch in ("wip/issue-1234/run-50930891593.1", "candidate/issue-1234", "agent/ticket 4520", "main"):
            body = {**push["body"], "repository": {"full_name": "acme-work/customer-notifications-and-receipts"}, "ref": f"refs/heads/{branch}"}
            self.assertEqual(self.post({"headers": push["headers"], "body": body}), forgehooks.OK)
            event = self.events()[-1]
            self.assertEqual(event["payload"]["subject"], f"forge/acme-work/customer-notifications-and-receipts/branch/{branch}")
            self.assertEqual((self.facts(event)["repo"], self.facts(event)["branch"]), ("acme/customer-notifications-and-receipts", branch))

    def test_the_plane_item_comes_from_the_title_or_the_branch(self):
        self.assertEqual(forgehooks.forge_item("agent/issue-7", "ticket 7: work"), "ticket 7")
        self.assertEqual(forgehooks.forge_item("agent/ticket 42", "ticket 7: work"), "ticket 42", "the branch wins")
        self.assertEqual(forgehooks.forge_item("agent/ticket 12345678", "ticket 7: work"), "ticket 12345678", "the engine's whole REF grammar")
        self.assertEqual(forgehooks.forge_item("agent/issue-7", "ticket 7:\twork"), "", "a space after the colon, nothing else")
        self.assertEqual(forgehooks.forge_item("agent/issue-7", "Fix CVE-2026-12345"), "", "only where the engine names one")
        self.assertEqual(forgehooks.forge_item("agent/issue-7", "Mail ticket 123@example.com"), "")
        self.assertEqual(forgehooks.forge_item("agent/issue-7", "ticket 123@example.com: x"), "")
        self.assertEqual(forgehooks.forge_item("agent/issue-7", "fix things"), "")
        self.assertEqual(forgehooks.forge_item("main"), "")


class Facts(unittest.TestCase):
    """The relay holds a forge event's facts to their shapes itself, whatever its sender handed it."""

    def test_only_well_shaped_facts_reach_the_store(self):
        source = registry(FORGE).businesses["acme"]["forge"]
        item = {"type": "push", "subject": "forge/acme-work/app/branch/main", "delivery": "forge-" + "a" * 32, "at": "2026-12-22T04:00:00Z"}
        good = {"repo": "acme/app", "branch": "agent/ticket 12345678", "sha": "abcdef0", "pr": "12", "state": "merged", "sender": "ghost",
                "item": "ticket 12345678"}
        _event, facts = relay.store_event(source, {**item, "facts": good})
        self.assertEqual(facts, good)
        bad = {"repo": "acme/" + "A" * 41, "branch": "agent/ABC-01", "sha": "abcdef01", "pr": "0", "state": "draft", "sender": "ghost-builder",
               "item": "ticket 7@example.com"}
        _event, facts = relay.store_event(source, {**item, "facts": bad})
        self.assertEqual(facts, {})
        for branch in ("feature/x", "wip/issue-7/run-1", "main/x", "agent/issue-0"):
            self.assertNotIn("branch", relay.store_event(source, {**item, "facts": {"branch": branch}})[1], branch)


class Registry(unittest.TestCase):
    def test_a_forge_source_arrives_in_the_lab_and_files_no_tickets(self):
        with self.assertRaisesRegex(relay.EventsConfigError, "inside the lab"):
            registry({**FORGE, "arrives": "relay"})
        with self.assertRaisesRegex(relay.EventsConfigError, "a ticket needs a repository"):
            registry({**FORGE, "rules": [{"when": {"type": ["push"]}, "then": ["ticket"]}]})
        with self.assertRaisesRegex(relay.EventsConfigError, "rules"):
            registry({**FORGE, "rules": [{"when": {"type": ["push"]}, "then": 5}]})
        with self.assertRaisesRegex(relay.EventsConfigError, "only for a pubsub or gmail source"):
            registry({**FORGE, "skip_namespaces": ["*x*"]})
        for then in (["money"], ["money", "brief"]):
            with self.assertRaisesRegex(relay.EventsConfigError, "tick, schedule or brief only"):
                registry({**FORGE, "rules": [{"when": {"type": ["push"]}, "then": then}]})
        with self.assertRaisesRegex(relay.EventsConfigError, "tick, schedule or brief only"):
            registry({**FORGE, "class": "money", "rules": [{"when": {"type": ["push"]}, "then": ["brief"]}]})
        # One name always: it keys each delivery in the store, so a rename would take a delivery twice.
        with self.assertRaisesRegex(relay.EventsConfigError, "a forge source is named forge"):
            registry({**FORGE, "name": "forge-two"})
        with self.assertRaisesRegex(relay.EventsConfigError, "may not match on sender"):
            registry({**FORGE, "rules": [{"when": {"type": ["push"], "facts": {"sender": "ghost"}}, "then": ["tick"]}]})
        cfg = registry({**FORGE, "rules": [{"when": {"type": ["push"], "facts": {"branch": "main"}}, "then": ["tick"]}]})
        self.assertEqual(cfg.businesses["acme"]["forge"].kind, "forge")

    def test_the_alert_intake_never_takes_the_forge_source(self):
        import labalerts
        cfg = registry(FORGE)
        self.assertIsNone(labalerts.LabAlerts(Broker(), cfg, None, "", ("acme",), log=lambda **_: None).source("acme"))


if __name__ == "__main__":
    unittest.main()
