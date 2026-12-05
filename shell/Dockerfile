# The shell image: GitHub's runner image with the shell media kit
# (docs/media.md). Built and tested by .github/workflows/shell.yml, which runs
# the kit's tests inside it, recording headless.
#
# It is the reference for what a ghost's shell has. A business lane runs
# GitHub's public runner image itself (the lab's lanes take no image of ours
# and hold no pull secret; infrastructure docs/business-lanes.md), and the agent job
# installs the same tools there at its start with the same script,
# shell/ensure-media.sh, so the two cannot drift.
#
# The base is pinned by digest. To bump it: `docker buildx imagetools inspect
# ghcr.io/actions/actions-runner:<version>` and change both lines.
ARG RUNNER_IMAGE=ghcr.io/actions/actions-runner:2.338.2@sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300
FROM ${RUNNER_IMAGE}

USER root
COPY ensure-media.sh requirements.txt /opt/shell/
COPY shellmedia /opt/shell/shellmedia
RUN bash /opt/shell/ensure-media.sh /opt/shell-media \
 && ln -s /opt/shell-media/bin/media /usr/local/bin/media \
 && rm -rf /var/lib/apt/lists/* /root/.cache
USER runner
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/shell-media/browsers
