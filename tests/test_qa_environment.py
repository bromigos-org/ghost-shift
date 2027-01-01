"""Source acquisition and publisher identity are independent of writer output."""
import base64
from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

import qa_environment as publisher
from agentlib import homes, projects, qa_prepare
from agentlib.github import GitHub, GitHubError

class Publication(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.area = Path(self.temp.name)
        self.origin = publisher.Source('acme', 'private-app', 'board', 'a' * 40, 'b' * 40, '77')
        self.manifests = {'package.json': b'{"name":"private-app","private":true}',
                          'package-lock.json': b'{"lockfileVersion":3,"packages":{}}'}
        self.requests = []
        test = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass
            def do_GET(self):
                test.requests.append((self.path, self.headers.get('Authorization')))
                if self.path == '/repos/acme/private-app/commits/' + 'a' * 40:
                    data = {'sha': 'a' * 40}
                elif self.path.startswith('/repos/acme/private-app/contents/board/web/') and self.path.endswith('?ref=' + 'a' * 40):
                    name = self.path.split('/')[-1].split('?')[0]
                    raw = test.manifests[name]
                    data = {'type': 'file', 'encoding': 'base64', 'size': len(raw), 'content': base64.b64encode(raw).decode()}
                else:
                    self.send_response(404); self.end_headers(); return
                body = json.dumps(data).encode()
                self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        self.github = GitHub('test-read-identity', api=f'http://127.0.0.1:{server.server_port}')
        self.bundle = self.area / 'qa-manifests.json'

    def test_real_http_reads_only_manifests_at_the_exact_existing_commit(self):
        digest = publisher.prepare(self.origin, self.github, self.bundle)
        self.assertEqual(digest, hashlib.sha256(self.bundle.read_bytes()).hexdigest())
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(all(token == 'Bearer test-read-identity' for _path, token in self.requests))
        data = json.loads(self.bundle.read_text())
        self.assertEqual(data['source']['sha'], 'a' * 40)
        self.assertEqual(set(data['files']), set(self.manifests))
        def build(plan, destination):
            self.assertEqual(dict(plan.files), self.manifests)
            destination.mkdir()
            result = destination / 'activation.json'
            result.write_text(json.dumps({'key': plan.key, 'image_id': 'sha256:' + 'c' * 64}))
            return result
        with mock.patch.object(qa_prepare, 'build', side_effect=build):
            activation = publisher.build(self.origin, self.bundle, digest)
        self.assertEqual(json.loads(activation.read_text())['bundle_sha256'], digest)

    def test_one_on_the_labs_forge_is_read_there_with_a_pass_or_not_at_all(self):
        """Never its copy on GitHub (agentlib/homes.py)."""
        forge = mock.Mock(commit=lambda _owner, _repo, sha: {'sha': sha},
                          file_bytes=lambda _owner, _repo, path, _ref, _most: self.manifests[path.split('/')[-1]])
        where = projects.parse('projects:\n  private-app:\n    status: paused\n    about: "A private app."\n    visibility: private\n    home: forge\n')
        github = homes.ByHome(self.github, forge, where, 'acme')
        with mock.patch.object(publisher.brokerclient, 'run_pass', return_value=''), self.assertRaisesRegex(qa_prepare.Unavailable, "no pass to read it there"):
            publisher.prepare(self.origin, github, self.bundle)
        self.assertFalse(self.bundle.exists())
        with mock.patch.object(publisher.brokerclient, 'run_pass', return_value='p' * 43):
            publisher.prepare(self.origin, github, self.bundle)
        self.assertEqual(set(json.loads(self.bundle.read_text())['files']), set(self.manifests))
        self.assertEqual(self.requests, [])

    def test_nonexistent_source_never_reads_manifests(self):
        with self.assertRaises(GitHubError):
            publisher.prepare(replace(self.origin, sha='f' * 40), self.github, self.bundle)
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.bundle.exists())

    def test_bundle_hash_provenance_recipe_and_paths_are_checked_before_build(self):
        digest = publisher.prepare(self.origin, self.github, self.bundle)
        original = json.loads(self.bundle.read_text())
        variants = [('hash', original, '0' * 64), ('source', {**original, 'source': {**original['source'], 'sha': 'c' * 40}}, None),
                    ('recipe', {**original, 'recipe': 'wrong'}, None), ('key', {**original, 'key': 'wrong'}, None),
                    ('paths', {**original, 'files': {**original['files'], '../../escape': 'bad'}}, None)]
        for name, data, supplied in variants:
            with self.subTest(name=name):
                self.bundle.write_text(json.dumps(data))
                expected = supplied or hashlib.sha256(self.bundle.read_bytes()).hexdigest()
                with mock.patch.object(qa_prepare, 'build') as build:
                    with self.assertRaises(qa_prepare.Unavailable):
                        publisher.build(self.origin, self.bundle, expected)
                build.assert_not_called()
        self.assertFalse((self.area.parent / 'escape').exists())

    def test_anonymous_pull_failure_never_produces_activation_receipt(self):
        key = 'c' * 64
        activation = self.area / 'qa-image/activation.json'
        activation.parent.mkdir()
        activation.write_text(json.dumps({'source': publisher.asdict(self.origin), 'recipe': qa_prepare.recipe_hash('board'),
                                          'key': key, 'image_id': 'sha256:' + 'd' * 64, 'bundle_sha256': 'e' * 64}))
        digest = 'ghcr.io/acme/agent-qa-board@sha256:' + 'f' * 64
        info = {'RepoDigests': [digest], 'Os': 'linux', 'Architecture': 'amd64', 'Config': {'Labels': {
            'org.agents.qa.profile': 'board', 'org.agents.qa.key': key, 'org.agents.qa.recipe': qa_prepare.recipe_hash('board')}}}
        def docker(args, timeout=120):
            if args[0] == 'pull':
                raise qa_prepare.Unavailable('QA Docker operation unavailable: pull')
            return json.dumps([info])
        with mock.patch.dict(publisher.os.environ, REGISTRY_TOKEN='test-push-identity', REGISTRY_USER='owner'), \
                mock.patch.object(qa_prepare, 'docker', side_effect=docker), mock.patch.object(publisher.subprocess, 'run') as process:
            with self.assertRaises(qa_prepare.Unavailable):
                publisher.publish(self.origin, activation)
        self.assertFalse((self.area / 'qa-publication.json').exists())
        for call in process.call_args_list:
            self.assertNotIn('REGISTRY_TOKEN', call.kwargs['env'])
            self.assertNotIn('GH_TOKEN', call.kwargs['env'])
        self.assertEqual(process.call_args_list[0].kwargs['input'], 'test-push-identity')
        self.assertIsNone(process.call_args_list[1].kwargs['input'])

    def test_matching_public_digest_produces_only_sanitized_activation(self):
        key = 'c' * 64
        activation = self.area / 'qa-image/activation.json'
        activation.parent.mkdir()
        activation.write_text(json.dumps({'source': publisher.asdict(self.origin), 'recipe': qa_prepare.recipe_hash('board'),
                                          'key': key, 'image_id': 'sha256:' + 'd' * 64, 'bundle_sha256': 'e' * 64}))
        digest = 'ghcr.io/acme/agent-qa-board@sha256:' + 'f' * 64
        info = {'RepoDigests': [digest], 'Os': 'linux', 'Architecture': 'amd64', 'Config': {'Labels': {
            'org.agents.qa.profile': 'board', 'org.agents.qa.key': key, 'org.agents.qa.recipe': qa_prepare.recipe_hash('board')}}}
        calls = []
        def docker(args, timeout=120):
            calls.append(args)
            return json.dumps([info])
        with mock.patch.dict(publisher.os.environ, REGISTRY_TOKEN='test-push-identity', REGISTRY_USER='owner'), \
                mock.patch.object(qa_prepare, 'docker', side_effect=docker), mock.patch.object(publisher.subprocess, 'run'), \
                mock.patch.object(publisher.runtime, 'summary'):
            receipt = publisher.publish(self.origin, activation)
        self.assertEqual(calls[-2:], [['pull', '--platform=linux/amd64', digest], ['image', 'inspect', digest]])
        result = json.loads(receipt.read_text())
        self.assertEqual(result['image'], digest)
        self.assertTrue(result['anonymous_pull_verified'])
        self.assertEqual(result['source']['sha'], self.origin.sha)
        self.assertNotIn('test-push-identity', receipt.read_text())
        info['Config']['Labels']['org.agents.qa.recipe'] = 'wrong'
        with mock.patch.object(qa_prepare, 'docker', return_value=json.dumps([info])):
            with self.assertRaisesRegex(qa_prepare.Unavailable, 'identity differs'):
                publisher.verify_image(digest, 'board', key)

    def test_profile_resolves_only_the_trusted_mapping(self):
        project = publisher.projects.Project('private-app', 'active', 'A private application', 'private', qa_profile='board')
        registry = publisher.projects.Registry((replace(project, name='another-app', qa_profile='flutter'), project))
        with mock.patch.dict(publisher.os.environ, QA_PROFILE='board', SOURCE_SHA='a' * 40,
                             GITHUB_REPOSITORY_OWNER='acme', GITHUB_SHA='b' * 40, GITHUB_RUN_ID='77'), \
                mock.patch.object(publisher.projects, 'load', return_value=registry):
            self.assertEqual(publisher.source(), self.origin)
            with mock.patch.dict(publisher.os.environ, QA_PROFILE='../../untrusted'):
                with self.assertRaises(qa_prepare.Unavailable):
                    publisher.source()

    def test_profile_without_one_trusted_mapping_is_unavailable(self):
        project = publisher.projects.Project('private-app', 'active', 'A private application', 'private', qa_profile='board')
        registries = (None, publisher.projects.Registry(()),
                      publisher.projects.Registry((project, replace(project, name='another-app'))))
        for registry in registries:
            with self.subTest(registry=registry), \
                    mock.patch.dict(publisher.os.environ, QA_PROFILE='board', SOURCE_SHA='a' * 40,
                                    GITHUB_REPOSITORY_OWNER='acme', GITHUB_SHA='b' * 40, GITHUB_RUN_ID='77'), \
                    mock.patch.object(publisher.projects, 'load', return_value=registry):
                with self.assertRaisesRegex(qa_prepare.Unavailable, 'exactly one trusted project'):
                    publisher.source()


class RegistryDiagnostics(unittest.TestCase):
    def cli(self, phase: str, stderr: bytes, mode: str = 'exit') -> tuple[subprocess.CompletedProcess, bool]:
        with tempfile.TemporaryDirectory() as folder:
            area = Path(folder)
            (area / 'projects.yml').write_text('projects:\n  app:\n    status: active\n    about: Example application\n    healthy: [ci-green]\n    visibility: private\n    qa_profile: board\n')
            origin = publisher.Source('acme', 'app', 'board', 'a' * 40, 'b' * 40, '77')
            activation = area / 'qa-image/activation.json'
            activation.parent.mkdir()
            activation.write_text(json.dumps({'source': publisher.asdict(origin), 'recipe': qa_prepare.recipe_hash('board'),
                                              'key': 'c' * 64, 'image_id': 'sha256:' + 'd' * 64, 'bundle_sha256': 'e' * 64}))
            info = {'RepoDigests': ['ghcr.io/acme/agent-qa-board@sha256:' + 'e' * 64], 'Os': 'linux', 'Architecture': 'amd64',
                    'Config': {'Labels': {'org.agents.qa.profile': 'board', 'org.agents.qa.key': 'c' * 64,
                                         'org.agents.qa.recipe': qa_prepare.recipe_hash('board')}}}
            executable = area / 'docker'
            executable.write_text(f'#!{sys.executable}\nimport os, signal, sys\n'
                f'if sys.argv[1:3] == ["image", "inspect"]: print({json.dumps([info])!r})\n'
                f'if sys.argv[1] == "tag" and {mode!r} == "launch": os.unlink(__file__)\n'
                f'if sys.argv[1] == {phase!r}:\n'
                f' os.write(2, {stderr!r})\n'
                f' if {mode!r} == "timeout": signal.pause()\n'
                ' sys.exit(17)\n')
            executable.chmod(0o700)
            script = ('import runpy, sys, subprocess\nfrom agentlib import projects\n'
                      f'projects.repo_root = lambda: {folder!r}\n'
                      f'sys.argv = [{publisher.__file__!r}, "publish"]\n')
            if mode == 'timeout':
                script += ('original = subprocess.run\n'
                           'def bounded(*args, **kwargs):\n'
                           ' if args[0][:2] == ["docker", "login"]: kwargs["timeout"] = 0.1\n'
                           ' return original(*args, **kwargs)\n'
                           'subprocess.run = bounded\n')
            script += f'runpy.run_path({publisher.__file__!r}, run_name="__main__")\n'
            env = {'PATH': folder, 'PYTHONPATH': str(Path(publisher.__file__).parent), 'RUNNER_TEMP': folder,
                   'QA_PROFILE': 'board', 'SOURCE_SHA': origin.sha, 'GITHUB_SHA': origin.engine, 'GITHUB_RUN_ID': origin.run,
                   'GITHUB_REPOSITORY_OWNER': origin.owner, 'REGISTRY_TOKEN': 'synthetic-secret', 'REGISTRY_USER': 'owner',
                   'PYTHONDONTWRITEBYTECODE': '1'}
            result = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, timeout=15)
            return result, (area / 'qa-publication.json').exists()

    def test_real_cli_failure_identifies_phase_and_allowlisted_category_without_stderr(self):
        cases = [('login', b'unauthorized: ', 'authentication'), ('push', b'denied: ', 'authorization'),
                 ('push', b'toomanyrequests: ', 'rate_limit'), ('push', b'dial tcp: i/o timeout ', 'network'),
                 ('push', b'arbitrary failure ', 'unknown'), ('login', b'\xffinvalid output ', 'unknown')]
        for phase, prefix, category in cases:
            with self.subTest(phase=phase, category=category):
                result, receipt = self.cli(phase, prefix + b'synthetic-secret https://example.invalid/?token=synthetic-secret\n::error::forged')
                self.assertEqual(result.returncode, 1)
                self.assertFalse(receipt)
                self.assertIn(f'phase={phase} class=exit exit=17 category={category}', result.stdout + result.stderr)
                self.assertNotIn('synthetic-secret', result.stdout + result.stderr)
                self.assertNotIn('example.invalid', result.stdout + result.stderr)
                self.assertNotIn('forged', result.stdout + result.stderr)

    def test_real_cli_timeout_and_launch_are_distinct_without_exception_text(self):
        for mode in ('timeout', 'launch'):
            with self.subTest(mode=mode):
                result, receipt = self.cli('login', b'synthetic-secret', mode)
                self.assertEqual(result.returncode, 1)
                self.assertFalse(receipt)
                self.assertIn(f'phase=login class={mode}', result.stdout + result.stderr)
                self.assertNotIn('synthetic-secret', result.stdout + result.stderr)
                self.assertNotIn('Traceback', result.stdout + result.stderr)

    def test_real_cli_success_writes_the_verified_activation_receipt(self):
        result, receipt = self.cli('no-failure', b'')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(receipt)

    def test_real_cli_anonymous_pull_failure_withholds_receipt(self):
        result, receipt = self.cli('pull', b'private package synthetic-secret')
        self.assertEqual(result.returncode, 1)
        self.assertFalse(receipt)
        self.assertNotIn('synthetic-secret', result.stdout + result.stderr)
