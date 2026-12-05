"""Closed, independently built QA environments. No target repository code is built here."""
from dataclasses import dataclass

BASE = 'ghcr.io/actions/actions-runner@sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300'
NODE = '22.23.5'
NODE_SHA = 'cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8'
FLUTTER = '3.44.7'
FLUTTER_SHA = 'a0edd646c159c0e816788c0e46a4f071199c1320495898f5a679599b583a05a4'

@dataclass(frozen=True, slots=True)
class Recipe:
    folder: str
    files: tuple[str, ...]
    dockerfile: str
    setup: str

COMMON = f'''FROM {BASE}
USER root
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git xz-utils unzip python3 && rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp/qa-home CI=true TERM=dumb
RUN mkdir -p /tmp/qa-home && chmod 1777 /tmp/qa-home
'''
BOARD = COMMON + f'''RUN curl -fsSL https://nodejs.org/dist/v{NODE}/node-v{NODE}-linux-x64.tar.xz -o /tmp/node.tar.xz && echo '{NODE_SHA}  /tmp/node.tar.xz' | sha256sum -c - && mkdir /opt/node && tar -xJf /tmp/node.tar.xz -C /opt/node --strip-components=1 && rm /tmp/node.tar.xz
ENV PATH=/opt/node/bin:$PATH PLAYWRIGHT_BROWSERS_PATH=/opt/qa/browsers NEXT_TELEMETRY_DISABLED=1 npm_config_cache=/opt/qa/npm-cache npm_config_userconfig=/dev/null npm_config_globalconfig=/opt/qa/npm-global.conf
RUN mkdir -p /opt/qa && touch /opt/qa/npm-global.conf
WORKDIR /build
RUN --mount=type=bind,source=.,target=/manifests cp /manifests/package.json /manifests/package-lock.json /build/ && npm ci --ignore-scripts --no-audit --no-fund && node node_modules/playwright/cli.js install --with-deps --only-shell chromium && rm -rf /build /var/lib/apt/lists/* /tmp/qa-home/* /opt/qa/npm-cache/_logs && chmod -R a+rwX /opt/qa
WORKDIR /workspace
'''
PHONE = COMMON + f'''RUN curl -fsSL https://storage.googleapis.com/flutter_infra_release/releases/stable/linux/flutter_linux_{FLUTTER}-stable.tar.xz -o /tmp/flutter.tar.xz && echo '{FLUTTER_SHA}  /tmp/flutter.tar.xz' | sha256sum -c - && tar -xJf /tmp/flutter.tar.xz -C /opt && rm /tmp/flutter.tar.xz
ENV PATH=/opt/flutter/bin:$PATH PUB_CACHE=/opt/qa/pub-cache FLUTTER_SUPPRESS_ANALYTICS=true DART_SUPPRESS_ANALYTICS=true
RUN git config --system --add safe.directory /opt/flutter && flutter config --no-analytics && flutter precache --linux
WORKDIR /build
RUN --mount=type=bind,source=.,target=/manifests cp /manifests/pubspec.yaml /manifests/pubspec.lock /build/ && __LOCAL_MANIFESTS__flutter pub get --enforce-lockfile && rm -rf /build /tmp/qa-home/* && chmod -R a+rwX /opt/flutter /opt/qa
WORKDIR /workspace
'''
RECIPES = {
    'board': Recipe('board/web', ('package.json', 'package-lock.json'), BOARD,
                    'cd board/web && npm ci --offline --ignore-scripts --no-audit --no-fund'),
    'flutter': Recipe('.', ('pubspec.yaml', 'pubspec.lock'), PHONE,
                      'flutter pub get --offline --enforce-lockfile'),
}
