"""Replay owner-lane cards through the planner with no model readings."""

import unittest

import fake_github as fx
import test_plane as tp
from agentlib import planner
from test_owner_lane import pol


class KeeperOwnerReason(unittest.TestCase):
    def test_explicit_purchase_reason_survives_keeper_recheck(self):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        doc = tp.document()
        doc["keep"] = True
        cards = []
        for number, title, description in (
            (1, "Increase the storage limit", "<p>Who can start it: A purchase is required.</p>"),
            (2, "Try it on your phone and tell us", "<p>Who can start it: A purchase is required.</p>"),
            (3, "Improve the storage screen", "<p>Show the purchase options in Settings.</p>"),
        ):
            cards.append({
                "id": tp.uid(number),
                "ref": f"ACME-{number}",
                "name": title,
                "description_html": description,
                "group": "unstarted",
                "created_at": fx.ago(days=3),
                "updated_at": fx.ago(days=1),
                "intake": False,
                "labels": ["needs-owner"],
                "assignees": [],
            })
        doc["projects"][0]["keep"] = {"cards": cards, "closed": []}
        policy = pol()

        plan = planner.build_plan(
            fx.cfg(), gh, fx.NOW, 2, (), plane=doc,
            ghost_policy={"policy": policy, "autostart": True},
            lead={"requests": [], "policy": policy, "autostart": True},
        )

        moves = {action["card"]["card"]: action for action in plan["actions"] if action["type"] == "keep"}
        self.assertNotIn("ACME-1", moves, "the explicit purchase reason belongs to the owner")
        self.assertEqual({ref: (move["by"], move["lane"]) for ref, move in moves.items()}, {
            "ACME-2": ("rule", "coordinator"),
            "ACME-3": ("rule", "queue"),
        })
        self.assertEqual([entry["card"] for entry in plan["keeper_queue"]], ["ACME-1"])
