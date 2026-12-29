import unittest
from unittest import mock

import fake_github as fx
from test_ledger_lookup import LaggingList
from agentlib import runtime, ledgerread, ledgerstore, ledgerwrite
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
        with mock.patch.object(ledgerwrite, 'LIST_SECONDS', 0):
            actor.ledger('second', 'note')
        self.assertEqual(self.gh.counts, {319: 2400, 500: 1})

    def listings(self):
        """Counts the listings of the control repository's issues from here on."""
        count, original = [0], self.gh.issues
        def issues(*args, **kwargs):
            count[0] += 1
            return original(*args, **kwargs)
        patch = mock.patch.object(self.gh, 'issues', side_effect=issues)
        patch.start()
        self.addCleanup(patch.stop)
        return count

    def test_a_steps_writes_list_the_issues_once(self):
        titles = ('Runs', 'Reviews', 'Choices')
        self.gh.state_issue('Reviews', 320)
        self.gh.state_issue('Choices', 321)
        listed = self.listings()
        for title in titles * 3:
            ledgerwrite.append(self.gh, self.cfg, title, 'line')
        self.assertEqual((listed[0], self.gh.counts), (1, {319: 3, 320: 3, 321: 3}))
        self.assertEqual([e for e in self.gh.log if e[0] == 'create_issue'], [])

    def test_a_ledger_not_in_the_held_list_is_looked_for_before_it_is_made(self):
        listed = self.listings()
        ledgerwrite.append(self.gh, self.cfg, 'Runs', 'line')
        self.gh.state_issue('Reviews', 320)  # another run's, a second ago
        ledgerwrite.append(self.gh, self.cfg, 'Reviews', 'line')
        self.assertEqual((listed[0], self.gh.counts), (2, {319: 1, 320: 1}))

    def test_full_by_the_held_list_looks_for_the_next_one_before_it_makes_one(self):
        self.gh.counts[319] = 2399
        ledgerwrite.append(self.gh, self.cfg, 'Runs', 'line')
        self.gh.state_issue('Runs', 320)  # another run's, a second ago
        ledgerwrite.append(self.gh, self.cfg, 'Runs', 'line')
        self.assertEqual(self.gh.counts, {319: 2400, 320: 1})
        self.assertEqual([e for e in self.gh.log if e[0] == 'create_issue'], [])

    def test_a_refusal_for_a_held_issue_lists_again(self):
        ledgerwrite.append(self.gh, self.cfg, 'Runs', 'line')
        self.gh.counts[319] = 2500
        self.gh.state_issue('Runs', 320)
        ledgerwrite.append(self.gh, self.cfg, 'Runs', 'line')
        self.assertEqual(self.gh.counts, {319: 2500, 320: 1})

    def test_a_read_after_a_write_lists_for_itself(self):
        ledgerwrite.append(self.gh, self.cfg, 'Runs', 'line')
        listed = self.listings()
        self.assertEqual([c['body'] for c in runtime.ledger_comments(self.gh, self.cfg, 'Runs', fx.NOW)], ['line'])
        self.assertEqual(listed[0], 1)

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

    def test_on_the_forge_none_is_made_over_one_that_lost_its_label(self):
        """#5143's guard, in the one place a month's issue is made: a second one would hide the first one's lines."""
        self.gh.counts[319] = 2500
        asked = []
        self.gh.lives_on_forge, self.gh.lost_record = lambda _repo: True, lambda _org, _repo, title: asked.append(title) or lost
        for place, lost, made in (("forge", 320, False), ("", 320, True), ("forge", None, True)):
            gh_log = len(self.gh.log)
            with self.subTest(place=place, lost=lost), mock.patch.dict("os.environ", {"AGENT_RUN_PLACE": place}):
                if made:
                    self.assertIsNotNone(ledgerwrite.issue(self.gh, self.cfg, runtime.ledger_title("Runs", fx.NOW), "text"))
                else:
                    with self.assertRaisesRegex(GitHubError, "#320 .* is the engine's own, but its label"):
                        ledgerwrite.append(self.gh, self.cfg, "Runs", "marker")
                self.assertEqual([e[0] for e in self.gh.log[gh_log:] if e[0] in ("create_issue", "comment")], ["create_issue"] if made else [])
            self.gh.counts.update({i["number"]: 2500 for i in self.gh.control_issues})
        self.assertEqual(asked, [runtime.ledger_title("Runs", fx.NOW)] * 2, "asked in a job on the forge, and never else")
