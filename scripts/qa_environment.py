#!/usr/bin/env python3
"""Trusted QA profile publisher. Private manifests stay local to one job."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from agentlib import brokerclient, config, homes, projects, qa_prepare, runtime
from agentlib.github import GitHub, GitHubError

MAX_BUNDLE = 32 * 1024 * 1024

@dataclass(frozen=True, slots=True)
class Source:
    owner: str
    repo: str
    profile: str
    sha: str
    engine: str
    run: str


def source() -> Source:
    profile, sha = runtime.env('QA_PROFILE'), runtime.env('SOURCE_SHA')
    owner, engine, run = (runtime.env(name) for name in ('GITHUB_REPOSITORY_OWNER', 'GITHUB_SHA', 'GITHUB_RUN_ID'))
    if profile not in qa_prepare.RECIPES or not re.fullmatch('[0-9a-f]{40}', sha):
        raise qa_prepare.Unavailable('profile and exact source SHA are required')
    if not re.fullmatch('[A-Za-z0-9-]+', owner) or not re.fullmatch('[0-9a-f]{40}', engine) or not run.isdigit():
        raise qa_prepare.Unavailable('publisher provenance is missing')
    registry = projects.load()
    matches = [project for project in registry.projects if project.qa_profile == profile] if registry else []
    if len(matches) != 1:
        raise qa_prepare.Unavailable('profile must map to exactly one trusted project')
    return Source(owner, matches[0].name, profile, sha, engine, run)


def prepare(origin: Source, github: GitHub, destination: Path) -> str:
    if homes.on_forge(github, origin.repo) and not brokerclient.run_pass('FORGE_READ_PASS_FILE'):
        raise qa_prepare.Unavailable("the profile's repository lives on the lab's forge, and this run has no pass to read it there")
    if github.commit(origin.owner, origin.repo, origin.sha).get('sha') != origin.sha:
        raise qa_prepare.Unavailable('source SHA is not a commit in the mapped repository')
    recipe = qa_prepare.RECIPES[origin.profile]
    with tempfile.TemporaryDirectory(prefix='qa-manifests-', dir=destination.parent) as folder:
        checkout = Path(folder)
        def fetch(name: str) -> None:
            relative = str(Path(recipe.folder) / name)
            content = github.file_bytes(origin.owner, origin.repo, relative, origin.sha, qa_prepare.MAX_LOCK)
            if content is None or len(content) > qa_prepare.MAX_LOCK:
                raise qa_prepare.Unavailable('a pinned source manifest is missing or oversized')
            target = checkout / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        for name in recipe.files:
            fetch(name)
        if origin.profile == 'flutter':
            if github.file_bytes(origin.owner, origin.repo, 'pubspec_overrides.yaml', origin.sha, qa_prepare.MAX_LOCK) is not None:
                raise qa_prepare.Unavailable('QA Flutter recipe does not accept a pubspec override file')
            for name in qa_prepare.local_manifests((checkout / 'pubspec.lock').read_bytes()):
                fetch(name)
        plan = qa_prepare.plan(origin.profile, checkout)
        bundle = json.dumps({'source': asdict(origin), 'key': plan.key, 'recipe': qa_prepare.recipe_hash(origin.profile),
                             'files': {name: value.decode() for name, value in plan.files}}, sort_keys=True).encode()
    if len(bundle) > MAX_BUNDLE:
        raise qa_prepare.Unavailable('manifest bundle exceeds 32 MiB')
    destination.write_bytes(bundle)
    return hashlib.sha256(bundle).hexdigest()


def build(origin: Source, bundle: Path, expected_hash: str) -> Path:
    if bundle.stat().st_size > MAX_BUNDLE:
        raise qa_prepare.Unavailable('manifest bundle exceeds 32 MiB')
    raw = bundle.read_bytes()
    if not re.fullmatch('[0-9a-f]{64}', expected_hash) or hashlib.sha256(raw).hexdigest() != expected_hash:
        raise qa_prepare.Unavailable('manifest bundle hash differs')
    data = json.loads(raw)
    if data.get('source') != asdict(origin) or data.get('recipe') != qa_prepare.recipe_hash(origin.profile):
        raise qa_prepare.Unavailable('manifest source, profile, run or recipe differs')
    files = data['files']
    names = set(qa_prepare.RECIPES[origin.profile].files)
    if origin.profile == 'flutter':
        names.update(qa_prepare.local_manifests(files['pubspec.lock'].encode()))
    if set(files) != names or any(not isinstance(value, str) or len(value.encode()) > qa_prepare.MAX_LOCK for value in files.values()):
        raise qa_prepare.Unavailable('manifest bundle contains unexpected files or sizes')
    with tempfile.TemporaryDirectory(prefix='qa-rebuild-', dir=bundle.parent) as folder:
        checkout = Path(folder)
        for name, value in files.items():
            target = checkout / qa_prepare.RECIPES[origin.profile].folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)
        plan = qa_prepare.plan(origin.profile, checkout)
        if plan.key != data.get('key'):
            raise qa_prepare.Unavailable('manifest preparation key differs')
        activation = qa_prepare.build(plan, bundle.parent / 'qa-image')
    result = json.loads(activation.read_text())
    result.update(source=asdict(origin), bundle_sha256=expected_hash, recipe=qa_prepare.recipe_hash(origin.profile))
    activation.write_text(json.dumps(result, indent=2))
    return activation


def verify_image(image: str, profile: str, key: str) -> dict:
    info = json.loads(qa_prepare.docker(['image', 'inspect', image]))[0]
    labels = info.get('Config', {}).get('Labels') or {}
    if (info.get('Os') != 'linux' or info.get('Architecture') != 'amd64'
            or labels.get('org.agents.qa.profile') != profile or labels.get('org.agents.qa.key') != key
            or labels.get('org.agents.qa.recipe') != qa_prepare.recipe_hash(profile)):
        raise qa_prepare.Unavailable('published image identity differs')
    return info


def publish(origin: Source, activation: Path) -> Path:
    data = json.loads(activation.read_text())
    if data.get('source') != asdict(origin) or data.get('recipe') != qa_prepare.recipe_hash(origin.profile):
        raise qa_prepare.Unavailable('publication provenance differs')
    if not re.fullmatch('[0-9a-f]{64}', data['key']) or not re.fullmatch('sha256:[0-9a-f]{64}', data['image_id']):
        raise qa_prepare.Unavailable('publication image or key is invalid')
    verify_image(data['image_id'], origin.profile, data['key'])
    image = f'ghcr.io/{origin.owner.lower()}/agent-qa-{origin.profile}'
    tagged = image + ':key-' + data['key']
    qa_prepare.docker(['tag', data['image_id'], tagged])
    token, user = runtime.env('REGISTRY_TOKEN'), runtime.env('REGISTRY_USER')
    if not token or not user:
        raise qa_prepare.Unavailable('registry publication identity is unavailable')
    with tempfile.TemporaryDirectory(prefix='qa-push-') as config:
        env = {key: value for key, value in os.environ.items() if key in ('PATH', 'DOCKER_HOST')}
        env['DOCKER_CONFIG'] = config
        for arguments, stdin in [(['login', 'ghcr.io', '--username', user, '--password-stdin'], token), (['push', tagged], None)]:
            phase = arguments[0]
            try:
                subprocess.run(['docker', *arguments], input=stdin, capture_output=True, text=True,
                               encoding='utf-8', errors='replace', check=True, timeout=1200, env=env)
            except subprocess.TimeoutExpired:
                raise qa_prepare.Unavailable(f'registry publication phase={phase} class=timeout') from None
            except OSError:
                raise qa_prepare.Unavailable(f'registry publication phase={phase} class=launch') from None
            except subprocess.CalledProcessError as error:
                # Only fixed categories leave this boundary; daemon output may contain credentials.
                stderr = (error.stderr or '')[:8192].lower()
                category = next((name for name, phrases in (
                    ('authentication', ('unauthorized:', 'authentication required')),
                    ('authorization', ('denied:', 'forbidden', 'insufficient_scope')),
                    ('rate_limit', ('toomanyrequests', 'too many requests')),
                    ('network', ('i/o timeout', 'tls handshake timeout', 'connection refused',
                                 'connection reset', 'no such host', 'x509:')),
                ) if any(phrase in stderr for phrase in phrases)), 'unknown')
                raise qa_prepare.Unavailable(
                    f'registry publication phase={phase} class=exit exit={error.returncode} category={category}') from None
    info = verify_image(tagged, origin.profile, data['key'])
    candidates = [digest for digest in info.get('RepoDigests', []) if digest.startswith(image + '@') and qa_prepare.IMAGE.fullmatch(digest)]
    if len(candidates) != 1:
        raise qa_prepare.Unavailable('push did not produce one registry manifest digest')
    pinned = candidates[0]
    # Empty Docker config: private visibility must fail, even after a successful push.
    qa_prepare.docker(['pull', '--platform=linux/amd64', pinned], timeout=900)
    verify_image(pinned, origin.profile, data['key'])
    receipt = activation.parent.parent / 'qa-publication.json'
    receipt.write_text(json.dumps({'source': asdict(origin), 'bundle_sha256': data['bundle_sha256'], 'key': data['key'],
                                   'recipe': data['recipe'], 'image': pinned, 'anonymous_pull_verified': True}, indent=2))
    runtime.summary(receipt.read_text())
    return receipt


def main() -> None:
    origin = source()
    area = Path(runtime.env('RUNNER_TEMP'))
    bundle = area / 'qa-manifests.json'
    match sys.argv[1:]:
        case ['resolve']:
            runtime.set_output('repo', origin.repo)
        case ['prepare']:
            digest = prepare(origin, homes.by_pass(GitHub(runtime.env('GH_TOKEN')), config.load()), bundle)
            runtime.set_output('bundle_sha256', digest)
        case ['build']:
            build(origin, bundle, runtime.env('EXPECTED_SHA256'))
        case ['publish']:
            publish(origin, area / 'qa-image/activation.json')
        case _:
            raise qa_prepare.Unavailable('use resolve, prepare, build or publish')


if __name__ == '__main__':
    try:
        main()
    except (qa_prepare.Unavailable, GitHubError, OSError, ValueError, KeyError, TypeError) as error:
        # Never print source content, registry output, URLs or credentials.
        message = str(error) if isinstance(error, qa_prepare.Unavailable) else type(error).__name__
        runtime.fail('QA environment publication unavailable: ' + message)
