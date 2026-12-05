"""Lock-bound OCI preparation and offline QA. Images are published/pinned by an operator.

Build: python3 -m agentlib.qa_prepare build PROFILE CHECKOUT OUTPUT_DIRECTORY
The build context contains only validated manifests and the fixed engine recipe.
The output activation.json binds the image's eventual registry digest to its key.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from . import miniyaml, sanitizer
from .qa_recipes import RECIPES

MAX_LOCK = 8 * 1024 * 1024
IMAGE = re.compile(r'ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}')

class Unavailable(RuntimeError):
    """A preparation prerequisite failed before any acceptance command ran."""

@dataclass(frozen=True, slots=True)
class Plan:
    profile: str
    key: str
    files: tuple[tuple[str, bytes], ...]


def matches(profile: str, command: str) -> bool:
    """Only the two declared command shapes opt into independent preparation."""
    patterns = {'board': r'^\s*cd[ \t]+(?:\./)?board/web[ \t]*&&[ \t]*\S',
                'flutter': r'^\s*flutter[ \t]+\S'}
    return bool(profile in patterns and re.match(patterns[profile], command))


def recipe_hash(profile: str) -> str:
    recipe = RECIPES[profile]
    return hashlib.sha256((recipe.dockerfile + recipe.setup).encode()).hexdigest()


def local_manifests(lock: bytes) -> tuple[str, ...]:
    names = []
    for package in miniyaml.loads(lock.decode())['packages'].values():
        if package['source'] != 'path':
            continue
        desc = package.get('description', {})
        folder = desc.get('path', '')
        if desc.get('relative') is not True or not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', folder):
            raise Unavailable('QA local Dart dependency must stay inside the repository')
        names.append(folder + '/pubspec.yaml')
    if len(names) > 14 or len(names) != len(set(names)):
        raise Unavailable('QA local Dart manifests exceed the bound or repeat')
    return tuple(names)


def plan(profile: str, checkout: Path) -> Plan:
    if profile not in RECIPES:
        raise Unavailable('unknown QA preparation profile')
    recipe = RECIPES[profile]
    files = []
    try:
        for name in recipe.files:
            path = checkout / recipe.folder / name
            if (path.is_symlink() or not path.resolve().is_relative_to(checkout.resolve())
                    or not path.is_file() or path.stat().st_size > MAX_LOCK):
                raise Unavailable('QA manifest missing, linked or oversized')
            files.append((name, path.read_bytes()))
        data = dict(files)
        if profile == 'board':
            lock = json.loads(data['package-lock.json'])
            if lock.get('lockfileVersion') != 3 or not isinstance(lock.get('packages'), dict):
                raise Unavailable('QA requires an npm v3 lockfile')
            for name, package in lock['packages'].items():
                if not name:
                    continue
                if (package.get('link') or not str(package.get('resolved', '')).startswith('https://registry.npmjs.org/')
                        or not str(package.get('integrity', '')).startswith('sha512-')):
                    raise Unavailable('QA dependencies must be integrity-pinned public npm packages')
        else:
            for name in local_manifests(data['pubspec.lock']):
                path = checkout / name
                if path.is_symlink() or not path.resolve().is_relative_to(checkout.resolve()) or path.stat().st_size > MAX_LOCK:
                    raise Unavailable('QA local Dart manifest is missing, linked or oversized')
                files.append((name, path.read_bytes()))
            lock = miniyaml.loads(data['pubspec.lock'].decode())
            for package in lock['packages'].values():
                if package['source'] in ('sdk', 'path'):
                    continue
                desc = package.get('description', {})
                if (package['source'] != 'hosted' or desc.get('url') != 'https://pub.dev'
                        or not re.fullmatch('[0-9a-f]{64}', str(desc.get('sha256', '')))):
                    raise Unavailable('QA dependencies must be checksum-pinned pub.dev packages')
            # Overrides/path/git dependencies could make pub get read or fetch outside the lock.
            if (checkout / 'pubspec_overrides.yaml').exists():
                raise Unavailable('QA Flutter recipe does not accept a pubspec override file')
            for name, content in files:
                if not name.endswith('.yaml'):
                    continue
                spec = content.decode()
                if re.search(r'(?m)^dependency_overrides:', spec):
                    raise Unavailable('QA Flutter recipe does not accept overrides')
                for section in re.findall(r'(?ms)^(?:dev_)?dependencies:.*?(?=^[a-zA-Z_]|\Z)', spec):
                    dependencies = next(iter(miniyaml.loads(section).values()))
                    for dependency in dependencies.values():
                        if isinstance(dependency, str):
                            continue
                        if set(dependency) == {'sdk'} and dependency['sdk'] == 'flutter':
                            continue
                        if (name == 'pubspec.yaml' and set(dependency) == {'path'}
                                and dependency['path'] + '/pubspec.yaml' in dict(files)):
                            continue
                        raise Unavailable('QA Flutter recipe requires public hosted versions, Flutter SDK or bound local manifests')
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Unavailable('QA lockfile cannot be validated') from error
    if len(files) > 16 or any(sanitizer.has_secret_shape(content.decode('utf-8', 'replace')) for _name, content in files):
        raise Unavailable('QA manifests exceed the bound or contain a credential-shaped value')
    identity = {'layout': 1, 'profile': profile, 'arch': 'linux/amd64',
                'recipe': recipe_hash(profile),
                'files': {name: hashlib.sha256(value).hexdigest() for name, value in files}}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return Plan(profile, key, tuple(files))


def docker(args: list[str], timeout: int = 120) -> str:
    try:
        with tempfile.TemporaryDirectory(prefix='qa-docker-') as config:
            env = {key: value for key, value in os.environ.items() if key in ('PATH', 'DOCKER_HOST')}
            env['DOCKER_CONFIG'] = config
            result = subprocess.run(['docker', *args], check=True, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as error:
        # Do not return daemon stderr: it may include registry auth or arbitrary image output.
        raise Unavailable('QA Docker operation unavailable: ' + args[0]) from error
    return result.stdout.strip()


def build(prepared: Plan, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=False)
    for name, value in prepared.files:
        (destination / name).parent.mkdir(parents=True, exist_ok=True)
        (destination / name).write_bytes(value)
    (destination / '.dockerignore').write_text('build.log\nactivation.json\n')
    recipe = RECIPES[prepared.profile]
    copies = ''.join(f'mkdir -p /build/{Path(name).parent} && cp /manifests/{name} /build/{name} && ' for name, _value in prepared.files if '/' in name)
    dockerfile = recipe.dockerfile.replace('__LOCAL_MANIFESTS__', copies)
    (destination / 'Dockerfile').write_text(dockerfile + f'LABEL org.agents.qa.key="{prepared.key}" org.agents.qa.profile="{prepared.profile}" org.agents.qa.recipe="{recipe_hash(prepared.profile)}"\n')
    tag = f'agents-qa-{prepared.profile}:{prepared.key}'
    # Logs stay local to the operator's preparation command, never in a QA verdict.
    with (destination / 'build.log').open('w') as log, tempfile.TemporaryDirectory(prefix='qa-docker-') as config:
        env = {key: value for key, value in os.environ.items() if key in ('PATH', 'DOCKER_HOST')}
        env['DOCKER_CONFIG'] = config
        env['DOCKER_BUILDKIT'] = '1'
        result = subprocess.run(['docker', 'build', '--platform=linux/amd64', '--tag', tag, str(destination)],
                                stdout=log, stderr=subprocess.STDOUT, timeout=3600, check=False, env=env)
    if result.returncode:
        raise Unavailable('QA image build failed; inspect local build.log')
    image = json.loads(docker(['image', 'inspect', tag]))[0]
    output = destination / 'activation.json'
    output.write_text(json.dumps({'profile': prepared.profile, 'key': prepared.key, 'image_id': image['Id'],
                                 'size_bytes': image['Size'], 'local_tag': tag,
                                 'activation': 'Dispatch qa-environment.yml for the trusted profile and source SHA; review its anonymous digest-pull receipt before setting qa_image.'}, indent=2))
    return output


@dataclass(frozen=True, slots=True)
class Environment:
    container: str
    host: str = ""

    def command(self, line: str) -> list[str]:
        return ['docker', *(['--host', self.host] if self.host else []), 'exec', self.container, 'bash', '-c', line]

    def close(self) -> None:
        docker(['rm', '--force', self.container])


def start(prepared: Plan, checkout: Path, image: str, *, pull: bool = True) -> Environment:
    if os.getuid() == 0:
        raise Unavailable('QA preparation requires a nonroot runner identity')
    if pull and not IMAGE.fullmatch(image):
        raise Unavailable('QA profile image is not published at an immutable registry digest')
    if pull:
        docker(['pull', '--platform=linux/amd64', image], timeout=900)
    info = json.loads(docker(['image', 'inspect', image]))[0]
    labels = info.get('Config', {}).get('Labels') or {}
    if (labels.get('org.agents.qa.key') != prepared.key or labels.get('org.agents.qa.profile') != prepared.profile
            or labels.get('org.agents.qa.recipe') != recipe_hash(prepared.profile)
            or info.get('Architecture') != 'amd64' or info.get('Os') != 'linux'):
        raise Unavailable('QA image does not match profile, architecture, recipe or lockfiles')
    # No socket, credentials, home or network inside the container. Resources come
    # from the existing Docker runner's cgroup; do not impose a smaller inner cap.
    container = docker(['run', '--detach', '--network=none', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                        '--user', f'{os.getuid()}:{os.getgid()}', '--mount', f'type=bind,src={checkout.resolve()},dst=/workspace',
                        '--workdir=/workspace', '--entrypoint=sleep', info['Id'], 'infinity'])
    environment = Environment(container, os.environ.get("DOCKER_HOST", ""))
    try:
        docker(['exec', container, 'bash', '-c', RECIPES[prepared.profile].setup], timeout=600)
    except Unavailable:
        environment.close()
        raise
    return environment


if __name__ == '__main__':
    if len(sys.argv) != 5 or sys.argv[1] != 'build':
        raise SystemExit('usage: python3 -m agentlib.qa_prepare build PROFILE CHECKOUT OUTPUT_DIRECTORY')
    print(build(plan(sys.argv[2], Path(sys.argv[3])), Path(sys.argv[4])))
