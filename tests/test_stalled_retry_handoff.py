"""Connect the fleet's stale-run recovery to the retry's writer startup."""

import http.server
import json
import shutil
import threading
from datetime import timedelta
from pathlib import Path
from unittest import mock

import test_interrupted_restore as interrupted
import fake_github as fx
import act
import work
from agentlib import markers, planner
from agentlib.github import ACTIONS_BOT
from test_act_and_work import WorkBase, agent, sh


class StalledRetryHandoff(WorkBase):
    def test_counted_retry_starts_its_writer_with_the_stalled_workspace(self):
        self.remote()
        checkout, base, _ = self.clone()
        area = Path(checkout).parent
        agent(checkout, "src/committed.py", "done = 1\n")
        (Path(checkout) / "src/file0.py").write_bytes(b"print('staged')\n")
        sh(checkout, "add", "src/file0.py")
        (Path(checkout) / "src/file1.py").write_bytes(b"print('unstaged')\r\n")
        (Path(checkout) / "notes.md").write_bytes(b"untracked\n")

        # Reuse the route checked against broker/broker.py MediaPort.workspace
        # by test_interrupted_restore and broker/tests/test_media.py.
        route = interrupted.WorkspaceRoute
        with mock.patch.multiple(route, grant="w" * 43, kept={}, seen=[]):
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), route)
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            grant_file = Path(self.tmp.name) / "agent-media" / "grant.json"
            grant_file.parent.mkdir()
            grant_file.write_text(json.dumps({"grant": route.grant,
                                              "url": f"http://127.0.0.1:{server.server_port}",
                                              "expires_at": 1}), encoding="utf-8")

            self.env(BASE_SHA=base, GITHUB_RUN_ID=str(fx.work_run("app", 7)))
            self.assertEqual(work.keep_workspace(), 0)
            self.assertIn("workspace.bundle", route.kept, interrupted.said(self))
            shutil.rmtree(area)
            self.assertFalse(Path(checkout).exists())

            launched = fx.ago(minutes=55)
            tick = fx.NOW + timedelta(hours=5)
            self.gh.events[("app", 7)] = [
                fx.labeled("agent-ready", fx.OWNER),
                fx.labeled("agent-working", fx.BOT, launched),
            ]
            self.gh.run_ledger(fx.started("app", 7, at=launched))
            cfg = fx.cfg()
            with mock.patch.dict("os.environ", {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
                actor = act.Actor(cfg, self.gh, self.gh, "main")
                actor.run(planner.build_plan(cfg, self.gh, tick, 2, ()))
                self.assertEqual(actor.failed, 0)
                (removal,) = self.gh.did("remove_label")
                self.assertEqual(removal, ("remove_label", "app", 7, "agent-working"))
                self.assertEqual(self.gh.did("dispatch"), [])

                # FakeGitHub records writes. Expose their effects to the next
                # tick as GitHub's issue and comment reads would.
                item = self.gh.items["app"][0]
                item["labels"] = [label for label in item["labels"] if label["name"] != removal[3]]
                self.gh.events[("app", 7)].append({
                    "event": "unlabeled", "label": {"name": removal[3]},
                    "actor": {"login": fx.BOT}, "created_at": markers.iso(tick),
                })
                ledger = self.gh.comment_map[(fx.CONTROL, 3)]
                (stale,) = [body for _, _, number, body in self.gh.did("comment") if number == 3]
                ledger.append(fx.comment(stale, user=ACTIONS_BOT, at=markers.iso(tick)))
                self.gh.log.clear()
                retry_plan = planner.build_plan(cfg, self.gh, tick + timedelta(minutes=1), 2, ())
                actor.run(retry_plan)
                self.assertEqual(actor.failed, 0)
                self.assertEqual(len(self.gh.did("dispatch")), 1, retry_plan)

            (_, workflow, ref, dispatch), = self.gh.did("dispatch")
            self.assertEqual((workflow, ref), ("work.yml", "main"))
            self.assertEqual((dispatch["repo"], dispatch["issue"], dispatch["epoch"], dispatch["attempt"]),
                             ("app", "7", fx.EPOCH, "2"))
            (start,) = [body for _, _, number, body in self.gh.did("comment") if number == 3]
            ledger.append(fx.comment(start, user=ACTIONS_BOT, at=markers.iso(tick + timedelta(minutes=1))))
            entries = markers.run_entries(ledger, ACTIONS_BOT)
            counted = markers.work_item(entries, "app", 7, fx.EPOCH)
            self.assertEqual((len(counted.starts), counted.stale), (2, 1))

            # The work workflow exposes dispatch fields as IN_* to its jobs.
            self.env(CLAUDE_CODE_OAUTH_TOKEN="fixture",
                     **{f"IN_{name.upper()}": value for name, value in dispatch.items()})
            inputs = work.read_inputs(cfg, 2)
            retry, _, _ = self.clone(inputs)
            self.assertFalse((Path(retry) / "src/committed.py").exists())
            (area / "prompt.md").write_text("Carry on with the ticket.", encoding="utf-8")

            def inspect_checkout(_binary, _prompt, **_kwargs):
                root = Path(retry)
                self.assertTrue((root / "src/committed.py").is_file(), "writer started without the stalled run's commit")
                self.assertEqual((root / "src/committed.py").read_bytes(), b"done = 1\n")
                self.assertEqual((root / "src/file0.py").read_bytes(), b"print('staged')\n")
                self.assertEqual((root / "src/file1.py").read_bytes(), b"print('unstaged')\r\n")
                self.assertEqual((root / "notes.md").read_bytes(), b"untracked\n")
                return {"ok": True, "text": "done", "turns": 1, "subtype": "success", "limited": False, "error": ""}

            with mock.patch.object(work.claude_cli, "ensure_cli", return_value="/cli/claude"), \
                    mock.patch.object(work.claude_cli, "run_print", side_effect=inspect_checkout) as writer:
                self.assertEqual(work.run(), 0, interrupted.said(self))
            writer.assert_called_once()
