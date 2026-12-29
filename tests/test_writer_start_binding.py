"""A work dispatch binds the writer's model and effort to its start."""

import unittest
from unittest import mock

from test_starts import Scene, WORK
from agentlib import starts

WRITER_ACTION = {**WORK, "writer_model": "sonnet", "effort": "high"}
REPLACEMENTS = (("model", "haiku"), ("effort", "low"))


class WriterStartBinding(unittest.TestCase):
    def test_the_start_refuses_a_changed_writer_model_or_effort(self):
        # Scene records Act's actual dispatch and ledger comment, then runs
        # starts.check, the verifier used by scripts/start_check.py.
        scene = Scene(action=WRITER_ACTION)
        self.assertEqual(scene.inputs["model"], "sonnet")
        self.assertEqual(scene.inputs["effort"], "high")
        self.assertFalse(scene.check()["legacy"])

        # Both replacements are allowed Claude choices, so only the binding
        # should refuse them. Keep the nonce and all other inputs fixed.
        for name, replacement in REPLACEMENTS:
            with self.subTest(input=name):
                scene.refused(
                    self,
                    "this run's inputs are not the ones its start line was written for",
                    inputs={**scene.inputs, name: replacement},
                )

    def test_omitting_either_field_would_accept_its_replacement(self):
        digest = starts.inputs_digest
        for name, replacement in REPLACEMENTS:
            with self.subTest(omitted=name):
                def digest_without_field(inputs):
                    return digest({key: value for key, value in inputs.items() if key != name})

                # Apply the omission to both the ledger writer and verifier.
                with mock.patch.object(starts, "inputs_digest", digest_without_field):
                    scene = Scene(action=WRITER_ACTION)
                    self.assertNotEqual(scene.inputs[name], replacement)
                    self.assertFalse(scene.check()["legacy"])
                    changed = scene.check(inputs={**scene.inputs, name: replacement})
                    self.assertFalse(changed["legacy"])
