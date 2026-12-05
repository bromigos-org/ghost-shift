import unittest
from unittest import mock

import fake_github as fx
from test_ledger_lookup import LaggingList
from agentlib import runtime, ledgerread, ledgerstore
from agentlib.github import ACTIONS_BOT, GitHubError
import act


class CapacityGitHub(LaggingList):
    def __init__(self):
        super().__init__()
        self.counts = {}
        self.reject = set()

    def issues(self, *args, **kwargs):
        return [dict(i, comments=self.counts.get(i['number'], 0)) for i in super().issues(*args, **kwargs)]

    def issue(self, owner, name, number):
        return next(dict(i, comments=self.counts.get(number, 0)) for i in self.control_issues if i['number'] == number)

    def comment(self, owner, name, number, body):
        if self.counts.get(number, 0) >= 2500 or number in self.reject:
            raise GitHubError(403, 'POST', 'comments', 'Commenting is disabled on issues with more than 2500 comments')
        self.counts[number] = self.counts.get(number, 0) + 1
        entry = dict(fx.comment(body, user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW), id=sum(self.counts.values())), issue_url=f'/issues/{number}')
        self.comment_map.setdefault((name, number), []).append(entry)
        super().comment(owner, name, number, body)
        return entry


class Capacity(unittest.TestCase):
    def setUp(self):
        self.gh = CapacityGitHub()
        self.cfg = fx.cfg()
        self.gh.state_issue('Runs', 319)
        self.addCleanup(ledgerread.forget)
        patch = mock.patch.object(runtime, 'now', return_value=fx.NOW)
        patch.start()
        self.addCleanup(patch.stop)

    def actor(self):
        return act.Actor(self.cfg, self.gh, self.gh, 'main')

    def test_full_2500_comment_ledger_rotates_before_start(self):
        self.gh.counts[319] = 2500
        self.actor().ledger_start('marker', 'review', 'a' * 32, {}, 'start')
        self.assertEqual(self.gh.counts, {319: 2500, 500: 1})
        self.assertEqual(self.gh.comment_map[(fx.CONTROL, 500)][0]['body'].splitlines()[0], 'marker')

    def test_cached_actor_reselects_with_reserve(self):
        actor = self.actor()
        actor.ledger('first', 'note')
        self.gh.counts[319] = 2400
        actor.ledger('second', 'note')
        self.assertEqual(self.gh.counts, {319: 2400, 500: 1})

    def test_lagging_shard_is_reused_without_closing_history(self):
        self.gh.counts[319] = 2500
        self.gh.state_issue('Runs', 320)
        self.gh.lagging.add(320)
        self.actor().ledger('marker', 'note')
        self.assertEqual(self.gh.counts, {319: 2500, 320: 1})
        self.assertEqual([e for e in self.gh.log if e[0] in ('close_issue', 'create_issue')], [])

    def test_capacity_race_retries_once_without_duplicate_event(self):
        self.gh.reject.add(319)
        self.actor().ledger('marker', 'note')
        self.assertEqual(self.gh.counts, {500: 1})

    def test_unrelated_403_is_not_retried(self):
        with mock.patch.object(self.gh, 'comment', side_effect=GitHubError(403, 'POST', 'comments', 'Forbidden')):
            with self.assertRaises(GitHubError):
                self.actor().ledger('marker', 'note')
        self.assertEqual([e for e in self.gh.log if e[0] == 'create_issue'], [])

    def test_second_capacity_refusal_is_visible_and_never_dispatches(self):
        self.gh.reject.update((319, 500))
        with self.assertRaises(GitHubError):
            self.actor().review(self.review_action())
        self.assertEqual([e for e in self.gh.log if e[0] == 'dispatch'], [])
        self.assertEqual(len([e for e in self.gh.log if e[0] == 'create_issue']), 1)

    def review_action(self):
        return dict(repo='app', pr=7, sha=fx.SHA, runner='ubuntu-latest', account=1, why='review')

    def test_failed_dispatch_cancel_keeps_nonce_across_rollover(self):
        self.gh.counts[319] = 2399
        def fail_dispatch(*args, **kwargs):
            self.gh.counts[319] = 2500
            raise GitHubError(422, 'POST', 'dispatch', 'Unavailable')
        with mock.patch.object(self.gh, 'dispatch', side_effect=fail_dispatch):
            with self.assertRaises(GitHubError):
                self.actor().review(self.review_action())
        start = self.gh.comment_map[(fx.CONTROL, 319)][0]['body']
        cancel = self.gh.comment_map[(fx.CONTROL, 500)][0]['body']
        self.assertIn('kind=start', start)
        self.assertIn('kind=cancel', cancel)
        import re
        self.assertEqual(re.search(r'nonce=([a-f0-9]+)', start)[1], re.search(r'nonce=([a-f0-9]+)', cancel)[1])

    def test_all_shards_survive_whole_store_tail_and_fallback_reads(self):
        from test_ledger_read import document
        old = dict(fx.comment('old', user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW), id=1), issue_url='/issues/319')
        self.gh.comment_map[(fx.CONTROL, 319)] = [old]
        self.gh.control_issues[0]['state'] = 'closed'
        self.gh.counts[319] = 2500
        self.actor().ledger('new', 'note')
        expected = [1, 2501]
        self.assertEqual([c['id'] for c in runtime.ledger_comments(self.gh, self.cfg, 'Runs', fx.NOW)], expected)
        doc = document([old], 1)
        for fetched, source in (({'runs': doc}, 'store'), ({'runs': dict(doc, complete=None)}, 'github')):
            runtime.STORE_LEDGERS = fetched
            comments, info = ledgerread.comments(self.gh, self.cfg, 'Runs', fx.NOW, fetched)
            self.assertEqual(info['source'], source)
            self.assertEqual([c['id'] for c in comments], expected)
        lines = ledgerstore.mirror_lines(runtime.ledger_comments(self.gh, self.cfg, 'Runs', fx.NOW), {319: 'Runs 2026-11', 500: 'Runs 2026-11'})
        self.assertEqual([(l['mirror_issue'], l['month']) for l in lines], [(319, '2026-11'), (500, '2026-11')])

    def test_human_shard_is_never_selected(self):
        self.gh.counts[319] = 2500
        self.gh.state_issue('Runs', 320, user='mallory')
        self.actor().ledger('marker', 'note')
        self.assertEqual(self.gh.counts, {319: 2500, 500: 1})

    def test_fresh_reader_finds_shard_hidden_by_rest_behind_full_title(self):
        old = dict(fx.comment('old', user=ACTIONS_BOT, id=1), issue_url='/issues/319')
        new = dict(fx.comment('new', user=ACTIONS_BOT, id=2), issue_url='/issues/320')
        self.gh.comment_map[(fx.CONTROL, 319)] = [old]
        self.gh.counts[319] = 2500
        self.gh.state_issue('Runs', 320, [new])
        self.gh.lagging.add(320)
        self.assertEqual([c['id'] for c in runtime.ledger_comments(self.gh, self.cfg, 'Runs', fx.NOW)], [1, 2])

    def test_successful_writes_consume_headroom_even_when_rest_count_lags(self):
        self.gh.counts[319] = 2399
        original = self.gh.issues
        def stale(*args, **kwargs):
            return [dict(i, comments=2399) if i['number'] == 319 else i for i in original(*args, **kwargs)]
        with mock.patch.object(self.gh, 'issues', side_effect=stale):
            actor = self.actor()
            actor.ledger('first', 'note')
            actor.ledger('second', 'note')
        self.assertEqual(self.gh.counts, {319: 2400, 500: 1})

    def test_two_writable_shards_are_not_consolidated_or_recreated(self):
        self.gh.counts[319] = 2500
        self.gh.state_issue('Runs', 320)
        self.gh.state_issue('Runs', 321)
        self.actor().ledger('marker', 'note')
        self.assertEqual(self.gh.counts, {319: 2500, 320: 1})
        self.assertEqual([e for e in self.gh.log if e[0] in ('close_issue', 'create_issue')], [])
