"""A prepared image is usable only for its exact trusted recipe and lockfiles."""
import json
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from agentlib import qa_prepare

class Preparation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.web = self.repo / 'board/web'
        self.web.mkdir(parents=True)
        (self.web / 'package.json').write_text('{"name":"example","private":true}')
        self.lock = {'lockfileVersion': 3, 'packages': {'': {}, 'node_modules/example': {
            'resolved': 'https://registry.npmjs.org/example/-/example-1.0.0.tgz', 'integrity': 'sha512-YWJj'}}}
        self.write_lock()

    def write_lock(self):
        (self.web / 'package-lock.json').write_text(json.dumps(self.lock))

    def test_an_unchanged_retry_reuses_the_key_and_changed_locks_require_preparation(self):
        before = qa_prepare.plan('board', self.repo)
        self.assertEqual(before.key, qa_prepare.plan('board', self.repo).key)
        self.lock['packages']['node_modules/example']['integrity'] = 'sha512-ZGVm'
        self.write_lock()
        self.assertNotEqual(before.key, qa_prepare.plan('board', self.repo).key)

    def test_foreign_registry_and_symlinked_manifests_are_refused(self):
        self.lock['packages']['node_modules/example']['resolved'] = 'https://private.example/pkg.tgz'
        self.write_lock()
        with self.assertRaises(qa_prepare.Unavailable):
            qa_prepare.plan('board', self.repo)
        path = self.web / 'package-lock.json'
        path.unlink()
        path.symlink_to('/etc/passwd')
        with self.assertRaises(qa_prepare.Unavailable):
            qa_prepare.plan('board', self.repo)

    def test_unpublished_profile_never_starts_docker(self):
        prepared = qa_prepare.plan('board', self.repo)
        with mock.patch.object(qa_prepare.os, 'getuid', return_value=1000), mock.patch.object(qa_prepare, 'docker') as daemon:
            with self.assertRaisesRegex(qa_prepare.Unavailable, 'immutable registry digest'):
                qa_prepare.start(prepared, self.repo, '')
        daemon.assert_not_called()

    def test_root_host_is_refused_before_docker_acquisition(self):
        prepared = qa_prepare.plan('board', self.repo)
        info = [{'Config': {'Labels': {'org.agents.qa.key': prepared.key, 'org.agents.qa.profile': 'board', 'org.agents.qa.recipe': qa_prepare.recipe_hash('board')}},
                 'Architecture': 'amd64', 'Os': 'linux', 'Id': 'image'}]
        with mock.patch.object(qa_prepare.os, 'getuid', return_value=0), mock.patch.object(qa_prepare, 'docker', return_value=json.dumps(info)) as daemon:
            with self.assertRaisesRegex(qa_prepare.Unavailable, 'nonroot'):
                qa_prepare.start(prepared, self.repo, 'ghcr.io/acme/qa@sha256:' + 'a' * 64)
        daemon.assert_not_called()

    def test_wrong_identity_image_never_mounts_or_executes_the_checkout(self):
        prepared = qa_prepare.plan('board', self.repo)
        for key, profile, arch in [('wrong', 'board', 'amd64'), (prepared.key, 'flutter', 'amd64'),
                                   (prepared.key, 'board', 'arm64')]:
            with self.subTest(key=key, profile=profile, arch=arch):
                response = [{'Config': {'Labels': {'org.agents.qa.key': key, 'org.agents.qa.profile': profile, 'org.agents.qa.recipe': qa_prepare.recipe_hash('board')}},
                             'Architecture': arch, 'Os': 'linux'}]
                with mock.patch.object(qa_prepare.os, 'getuid', return_value=1000), mock.patch.object(qa_prepare, 'docker', return_value=json.dumps(response)) as daemon:
                    with self.assertRaises(qa_prepare.Unavailable):
                        qa_prepare.start(prepared, self.repo, 'ghcr.io/acme/qa@sha256:' + 'a' * 64)
                self.assertEqual([call.args[0][0] for call in daemon.call_args_list], ['pull', 'image'])

    def test_toolchain_recipe_changes_invalidate_the_prepared_identity(self):
        original = qa_prepare.plan('board', self.repo)
        recipe = qa_prepare.RECIPES['board']
        with mock.patch.dict(qa_prepare.RECIPES, board=replace(recipe, dockerfile=recipe.dockerfile + '\nENV TOOLCHAIN_VERSION=changed\n')):
            self.assertNotEqual(original.key, qa_prepare.plan('board', self.repo).key)

    def test_flutter_override_is_not_accepted_as_locked_dependency_preparation(self):
        (self.repo / 'pubspec.yaml').write_text('name: example\ndependency_overrides:\n  evil:\n    path: /secrets\n')
        (self.repo / 'pubspec.lock').write_text('packages:\n  flutter:\n    source: sdk\n')
        with self.assertRaises(qa_prepare.Unavailable):
            qa_prepare.plan('flutter', self.repo)

    def test_only_declared_command_shapes_request_preparation(self):
        self.assertTrue(qa_prepare.matches('board', 'cd board/web && npm test'))
        self.assertTrue(qa_prepare.matches('flutter', 'flutter test --no-pub test/example.dart'))
        for profile, command in [('board', 'cargo test'), ('flutter', 'cargo test'),
                                 ('board', 'cd board/website && npm test'), ('flutter', 'printf flutter')]:
            self.assertFalse(qa_prepare.matches(profile, command), (profile, command))
