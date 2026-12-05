import json
import os
import unittest
from unittest.mock import patch

from agentlib import effectivescope, ledgerread, runtime
import fake_github as fx
import test_effective_scope as scopes
import test_review_and_schedule as review_cases
import review
import work


class ScopeReadBoundaries(unittest.TestCase):
    def setUp(self):
        self.case = scopes.PublishedScope('test_exact_published_head_receives_saved_narrowing')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_old_narrowing_survives_neutral_restart_inside_unstick_horizon(self):
        case = self.case
        old = '2026-07-27T18:58:00Z'
        case.control.control_issues[0]['title'] = 'Unstick 2026-07'
        case.control.comment_map[(fx.CONTROL, 90)] = [scopes.decision(at=old, task_hash=case.inputs['task_hash'])]
        fx.register(123, 'tick.yml', created='2026-07-27T18:55:00Z', updated='2026-07-27T18:59:00Z')
        later = scopes.decision('open', '2026-11-27T18:58:00Z')
        later['body'] = later['body'].replace('run=123', 'run=124')
        fx.register(124, 'tick.yml', created='2026-11-27T18:55:00Z', updated='2026-11-27T18:59:00Z')
        case.control.state_issue('Unstick', 92, [later])
        resolved = effectivescope.resolve(case.control, fx.cfg(), case.inputs)
        self.assertEqual(resolved.done_when, 'Exact path matches pass')
        self.assertNotEqual(resolved.digest, 'none')

    def test_edited_publication_cannot_be_restored_by_metadata_losing_cache(self):
        case = self.case
        cached = dict(case.binding)
        cached.pop('updated_at', None)
        case.control.comment_map[(fx.CONTROL, 91)][0]['updated_at'] = '2026-11-27T20:00:01Z'
        with patch.object(runtime, 'STORE_LEDGERS', {}), patch.object(ledgerread, 'comments', return_value=([cached], {})):
            with self.assertRaises(effectivescope.ScopeError):
                effectivescope.check_published(case.control, fx.cfg(), case.inputs, fx.SHA, case.scope)

    def test_standalone_review_does_not_require_superseded_visual_acceptance(self):
        case = self.case
        original = 'Create a visual interface with before and after renders.'
        case.gh.items['app'][0]['body'] = original
        case.inputs['task_hash'] = scopes.rounds.markers.task_hash('Lookup', original)
        case.control.comment_map[(fx.CONTROL, 90)] = [scopes.decision(at='2026-11-27T18:58:00Z', task_hash=case.inputs['task_hash'])]
        scope = effectivescope.resolve(case.control, fx.cfg(), case.inputs)
        case.binding['body'] = effectivescope.publication_marker(case.inputs, scope, fx.SHA, 334)
        self.assertEqual(review.fetch(), 0)
        prompt = case.get('agent-review', 'prompt.md')
        self.assertIn(original, prompt)
        self.assertFalse(os.path.exists(os.path.join(review.workdir(), 'visual.json')))


class WorkAcceptanceBoundaries(unittest.TestCase):
    def setUp(self):
        self.case = scopes.ScopeRound('test_scope_survives_real_git_rounds_and_reaches_writer_gate_and_session')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.case = json.loads(json.dumps(self.case.case))
        self.case.case['rounds'][0]['gate'] = {'verdict': 'approve', 'risk': 'low', 'reasons': []}

    def test_work_narrowing_retains_visual_provenance_without_render_requirement(self):
        case = self.case
        original = case.case['issue']['body'] + '\nCreate a visual interface with before and after renders.'
        case.case['issue']['body'] = original
        case.gh.items['app'][0]['body'] = original
        case.task = scopes.rounds.markers.task_hash(case.case['issue']['title'], original)
        case.control.comment_map[(fx.CONTROL, 90)] = [scopes.decision(at='2026-11-27T18:58:00Z', task_hash=case.task)]
        case.one_run(601, case.first_inputs())
        self.assertIn(original, case.prompts['author'][0])
        self.assertNotIn('## Renders for a visual ticket', case.prompts['author'][0])
        self.assertNotIn('This is a visual ticket:', case.prompts['gate'][0])

    def approval_drift(self, route):
        case = self.case
        case.artifacts = {}
        original = case.job
        recording = work.reviewing.record
        approvals = []

        def record(control, cfg, result, repo, issue, head, base, engine, *args, **kwargs):
            if result.get('verdict') == 'approve':
                approvals.append(engine)
            return recording(control, cfg, result, repo, issue, head, base, engine, *args, **kwargs)

        def job(run, name, inputs, step, **env):
            if step == ('finish' if route == 'claude' else 'review'):
                case.control.comment_map[(fx.CONTROL, 90)].append(scopes.decision('open', '2026-11-27T19:01:00Z'))
            if step == 'review':
                env['SCOPE_DIGEST'] = case.scope_outputs[run]
                if route == 'gateway':
                    answer = work.gate_answer
                    def second_answer():
                        result = answer()
                        result['second'] = {'result': result['result'], 'model': 'isolated-reviewer', 'review_context': 'fresh'}
                        return result
                    with patch.object(work.config.Config, 'gateway_second', return_value=True), patch.object(work, 'gate_answer', side_effect=second_answer):
                        return original(run, name, inputs, step, **dict(env, SECOND='true'))
            if step == 'finish' and route == 'claude':
                env.update(REVIEW_STATE='second', CLAUDE_RESULT='success')
                with patch.object(work.reviewing, 'claude_answer', return_value=(fx.answer(reviewed=['e2e/cli-phone.spec.ts']), {'status': 'ok', 'note': '', 'engine': 'claude'})):
                    return original(run, name, inputs, step, **env)
            return original(run, name, inputs, step, **env)

        case.job = job
        with patch.object(work.reviewing, 'record', side_effect=record):
            _next, archive, _verified = case.one_run(601, case.first_inputs())
        self.assertEqual(approvals, ['gate'] if route == 'claude' else [])
        self.assertTrue(os.path.isfile(archive))
        self.assertEqual(case.outputs.get('keep'), 'true')
        self.assertEqual(case.published(), [])
        self.assertEqual(case.control.did('dispatch'), [])

    def test_gate_approval_is_held_before_ledger_append(self):
        self.approval_drift('gate')

    def test_gateway_approval_is_held_before_ledger_append(self):
        self.approval_drift('gateway')

    def test_claude_second_approval_is_held_before_ledger_append(self):
        self.approval_drift('claude')


class ReviewedTaskIdentity(unittest.TestCase):
    def setUp(self):
        self.case = review_cases.Review('test_fetch_builds_a_prompt_from_api_text_only')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def drift(self, dispatched):
        case = self.case
        task = scopes.rounds.markers.task_hash('Parser crashes on empty input', 'Steps: pass an empty string.')
        case.env(IN_REPO='app', IN_PR='12', IN_SHA=fx.SHA, IN_ACCOUNT='1', IN_TASK_HASH=task if dispatched else '')
        review.fetch()
        meta = json.loads(case.get('agent-review', 'meta.json'))
        case.put('agent-review', 'engine.json', {'status': 'ok', 'engine': 'gate'})
        case.put('agent-review', 'answer.txt', fx.answer(reviewed=meta['changed']))
        case.gh.items['app'][0]['body'] = 'A different task after the model reviewed the original.'
        with patch.object(review, 'write_ledger') as write, patch.object(review, 'keep_verdict') as keep:
            with self.assertRaises(effectivescope.ScopeError):
                review.report()
            write.assert_not_called()
            keep.assert_not_called()

    def test_issue_edit_after_review_cannot_be_bound_to_new_task(self):
        self.drift(True)

    def test_empty_dispatch_task_still_binds_exact_fetch_task(self):
        self.drift(False)

    def test_missing_changed_or_dispatch_mismatched_fetch_binding_holds(self):
        case = self.case
        for mutation in ('missing', 'changed', 'dispatch', 'output'):
            with self.subTest(mutation=mutation):
                review.fetch()
                meta = json.loads(case.get('agent-review', 'meta.json'))
                case.put('agent-review', 'engine.json', {'status': 'ok', 'engine': 'gate'})
                case.put('agent-review', 'answer.txt', fx.answer(reviewed=meta['changed']))
                env = {}
                if mutation == 'missing':
                    meta.pop('task_hash')
                elif mutation == 'changed':
                    meta['task_hash'] = 'b' * 32
                else:
                    env['IN_TASK_HASH' if mutation == 'dispatch' else 'REVIEW_TASK_HASH'] = 'b' * 32
                case.put('agent-review', 'meta.json', meta)
                with patch.dict(os.environ, env), patch.object(review, 'write_ledger') as write, patch.object(review, 'keep_verdict') as keep:
                    with self.assertRaises(effectivescope.ScopeError):
                        review.report()
                    write.assert_not_called()
                    keep.assert_not_called()
