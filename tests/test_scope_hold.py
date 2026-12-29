import json
import os
import unittest
from unittest.mock import patch

from agentlib import effectivescope, planner
from agentlib.github import GitHubError
import fake_github as fx
import test_effective_scope as scopes


class HeldRun(Exception):
    pass


def run_held(case, phase, move='rule'):
    case.changed_at = ''
    case.artifacts = {}
    case.case = json.loads(json.dumps(case.case))
    case.case['rounds'][0]['gate'] = {'verdict': 'approve', 'risk': 'low', 'reasons': []}
    original = case.job

    def job(run, name, inputs, step, **env):
        if run == 601 and step == phase:
            case.control.comment_map[(fx.CONTROL, 90)].append(scopes.decision(move, '2026-11-27T19:01:00Z'))
        result = original(run, name, inputs, step, **env)
        if step == 'verify' and result[1].get('state') == 'scope_held':
            case.held_head = result[1]['head_sha']
            case.held_archive = env['HANDOFF_TAR']
            original(run, 'finish', inputs, 'finish', **dict(env,
                     AGENT_RESULT='success', AGENT_OUT_ID=str(run * 10 + 1),
                     VERIFY_RESULT='success', VERIFY_STATE='scope_held', VERIFY_REASON=result[1]['reason'],
                     HANDOFF_SHA256=result[1]['handoff_sha256'], VERIFIED_HEAD=result[1]['head_sha'],
                     VERIFIED_BASE=result[1]['base_tip'], REVIEW_RESULT='skipped', CLAUDE_RESULT='skipped'))
            raise HeldRun
        return result

    case.job = job
    try:
        _next, case.held_archive, verified = case.one_run(601, case.first_inputs())
        case.held_head = verified['head_sha']
    except HeldRun:
        if phase != 'verify':
            raise
    finally:
        case.job = original


class DurableHold(unittest.TestCase):
    def setUp(self):
        self.case = scopes.ScopeRound('test_new_authenticated_ruling_prevents_verify')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def retained(self):
        case = self.case
        self.assertEqual(case.outputs.get('keep'), 'true')
        self.assertTrue(os.path.isfile(case.held_archive))
        case.changed_at = ''
        case.job(601, 'finish', case.first_inputs(), 'kept', KEPT_ID='6011')
        lines = scopes.rounds.markers.kept_entries([c for rows in case.control.comment_map.values() for c in rows], scopes.ACTIONS_BOT)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['head'], case.held_head)
        base = scopes.rounds.sh(case.tmp.name, '--git-dir', case.bare, 'rev-parse', 'main').strip()
        self.assertEqual(lines[0]['base'], base)
        self.assertFalse(lines[0]['pending_review'])
        self.assertFalse(lines[0]['converging'])
        return lines[0]

    def test_label_failure_keeps_exact_work_and_refuses_subsequent_writer(self):
        case = self.case
        error = GitHubError(503, 'POST', 'labels', 'unavailable')
        with patch.object(case.gh, 'add_labels', side_effect=error), patch.object(case.gh, 'remove_label', side_effect=error):
            run_held(case, 'verify')
        line = self.retained()
        case.gh.control_issues = case.control.control_issues
        case.gh.comment_map.update(case.control.comment_map)
        case.gh.items['app'][0]['labels'] = [{'name': 'agent-ready'}]
        plan = planner.build_plan(fx.cfg(review_retry_minutes=0), case.gh, fx.NOW, 2, ())
        self.assertEqual([action for action in plan['actions'] if action['type'] == 'work'], [])
        self.assertEqual(case.published(), [])
        self.assertEqual(case.control.did('dispatch'), [])
        with self.assertRaises(SystemExit):
            case.job(602, 'prepare', dict(case.first_inputs(), attempt=2), 'prepare')
        self.assertEqual(len(case.prompts['author']), 1)
        self.assertEqual(line['sha256'], scopes.rounds.handoff.sha256(case.held_archive))
        with self.assertRaises(effectivescope.ScopeError):
            effectivescope.resolve(case.control, fx.cfg(), dict(case.first_inputs(), epoch='20261127T210000Z'))

    def test_new_authenticated_narrowing_reconciles_but_cannot_bless_old_archive(self):
        case = self.case
        run_held(case, 'finish')
        line = self.retained()
        new = scopes.decision(at='2026-11-27T20:01:00Z', task_hash=case.task)
        case.control.comment_map[(fx.CONTROL, 90)].append(new)
        fx.register(123, 'tick.yml', created='2026-11-27T18:55:00Z', updated='2026-11-27T20:02:00Z')
        inputs = dict(case.first_inputs(), epoch='20261127T200200Z')
        scope = effectivescope.resolve(case.control, fx.cfg(), inputs)
        self.assertNotEqual(scope.digest, case.scope_outputs[601])
        with self.assertRaises(effectivescope.ScopeError):
            effectivescope.check(scope, scope.digest, case.scope_outputs[601])
        self.assertEqual(line['head'], case.held_head)
        self.assertEqual(line['sha256'], scopes.rounds.handoff.sha256(case.held_archive))

    def test_total_ledger_failure_preserves_archive_but_reports_no_durable_recovery(self):
        case = self.case
        error = GitHubError(503, 'POST', 'comments', 'unavailable')
        # A ruling mid-run (one that changes acceptance): a file opened mid-run keeps acceptance and no longer
        # makes the attempt stale (effectivescope.KEEPS_ACCEPTANCE), so it would not stop the next writer here.
        with patch.object(case.control, 'comment', side_effect=error):
            run_held(case, 'verify', move='rule')
        self.assertEqual(case.outputs.get('keep'), 'true')
        self.assertTrue(os.path.isfile(case.held_archive))
        self.assertEqual(effectivescope.held(case.control, fx.cfg(), case.first_inputs()), [])
        with self.assertRaises(SystemExit):
            case.job(602, 'prepare', dict(case.first_inputs(), attempt=2), 'prepare')
        self.assertEqual(len(case.prompts['author']), 1)
        records = [row[3] for row in case.gh.did('comment')]
        self.assertTrue(any('durable recovery is not established' in text for text in records))

    def test_forged_edited_and_wrong_run_hold_markers_have_no_authority(self):
        case = self.case
        run_held(case, 'finish')
        row = next(c for rows in case.control.comment_map.values() for c in rows if c['body'].startswith('<!-- agent-scope-hold '))
        self.assertTrue(effectivescope.held(case.control, fx.cfg(), case.first_inputs()))
        for mutation in ('author', 'edited', 'repo', 'archive', 'workflow'):
            candidate = dict(row)
            if mutation == 'author':
                candidate['user'] = {'login': 'outsider'}
            elif mutation == 'edited':
                candidate['updated_at'] = '2026-11-27T20:01:00Z'
            elif mutation == 'repo':
                candidate['body'] = candidate['body'].replace('repo=app ', 'repo=other ')
            elif mutation == 'archive':
                candidate['body'] = candidate['body'].replace('archive=', 'archive=x')
            else:
                case.control.bad_runs[601] = {**fx.RUN_INFOS[601], 'path': '.github/workflows/review.yml'}
            with self.subTest(mutation=mutation), patch.object(effectivescope.runtime, 'ledger_comments', return_value=[candidate]):
                self.assertEqual(effectivescope.held(case.control, fx.cfg(), case.first_inputs()), [])
            case.control.bad_runs.pop(601, None)
