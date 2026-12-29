# The session store's image (sessions.py; docs/sessions.md). Built and pushed
# by .github/workflows/sessions.yml, from the repository's root:
#
#   docker build -f sessions/Dockerfile .
#
# The root, because the image carries one file from outside sessions/: the
# ids every writer computes too, scripts/agentlib/sessionids.py (it imports
# nothing else). Only the paths sessions/Dockerfile.dockerignore lets through
# reach the build.
#
# Three stages. The first installs the dependencies (psycopg with its own
# libpq, cryptography) from requirements.txt: exact versions, every file
# checked against its hash, wheels only. The second gathers the program. The
# third is Google's distroless Python image: an interpreter and its libraries,
# no shell, no package manager. It runs as a non-root user and writes nothing,
# so the root filesystem can be read-only.
#
# Both base images are pinned by digest, the same ones as the broker's: to
# bump one, take the new digest from `docker buildx imagetools inspect
# <image>:<tag>` and change it in both. The two must stay on the same Python
# minor version (3.13).

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY sessions/requirements.txt /src/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes --only-binary=:all: \
      --target /deps -r /src/requirements.txt
# The diagram engines (sessions/engines.py: d2 and mmdflux, each release checked against its SHA-256).
COPY sessions/engines.py /src/engines.py
ARG D2_FROM=https://github.com/d2lang/d2/releases/download/v0.10.1/d2-v0.10.1-linux-amd64.tar.gz
ARG MMDFLUX_FROM=https://github.com/kevinswiber/mmdflux/releases/download/mmdflux-v2.6.1/mmdflux-v2.6.1-linux-x86_64.tar.gz
RUN python3 -I /src/engines.py /engines && mkdir /engines/empty

# Everything the image adds, gathered here and copied into it as ONE layer. Each COPY is a layer, and Docker's overlay2
# (the lab's build machines) starts no container from an image with more than 127, 48 of them the base image's.
FROM scratch AS app
COPY --from=build /deps /app/deps
COPY sessions/sessions.py /app/sessions.py
# The ghost cast: how a ghost is named in the reads ("Builder · Max"; sessions.py `ghost_name`).
COPY ghosts/cast.json /app/ghosts-cast.json
COPY ghosts/legacy-callsigns.json /app/ghosts-legacy-callsigns.json
# This business's own name for its lead (ghosts.yml `names.vector`, for the tenant business.yml's
# `business` names; waitwords.py `lead_names`): Bromigos's lead reads "Lead · Sam". Any other tenant keeps "VECTOR".
COPY business.yml /app/this-business.yml
COPY ghosts.yml /app/this-ghosts.yml
# Slice 2b: object storage (edition items, the off-lab copy) and the edition
# publisher, a CronJob that runs this image with `/app/publisher.py`.
COPY sessions/objstore.py /app/objstore.py
# A person's own new computer: the model gateway and its hand-off key.
COPY sessions/owndevices.py /app/owndevices.py
COPY sessions/publisher.py /app/publisher.py
# The publisher's Cloudflare side: each run's temporary one-bucket key and
# the openings (`cfkeys.py mint`), and the lab's token check (`cfkeys.py check`).
COPY sessions/cfkeys.py /app/cfkeys.py
# The overview across companies: the job catalog, the calendar, the crew
# and the Command Center (imported by sessions.py).
COPY sessions/overview.py /app/overview.py
COPY sessions/tracker.py /app/tracker.py
# The dashboards' statistics (/v1/stats; imported by sessions.py).
COPY sessions/stats.py /app/stats.py
# The merge queue's line, read from the queue (docs/sessions.md, "The merge line").
COPY sessions/mergeline.py /app/mergeline.py
COPY sessions/improving.py /app/improving.py
COPY sessions/evaluation.py /app/evaluation.py
COPY sessions/labweeks.py /app/labweeks.py
COPY sessions/labpools.py /app/labpools.py
# The business's own calendar (imported by sessions.py and overview.py).
COPY sessions/calendar_feed.py /app/calendar_feed.py
# The accounts' usage and the projects' releases (imported by sessions.py).
COPY sessions/sources.py /app/sources.py
COPY sessions/transcripts.py /app/transcripts.py
COPY sessions/history.py /app/history.py
# A business's connections (imported by sessions.py).
COPY sessions/connection_feed.py /app/connection_feed.py
# Every company document in one index (docs/sessions.md, "Documents").
COPY sessions/documents.py /app/documents.py
# Company Files: smart groups, notes and marks over that index (docs/sessions.md, "Company Files").
COPY sessions/companyfiles.py /app/companyfiles.py
# The broker's list of names a credential file has (documents.py `is_credential`): one list for both.
COPY broker/secretpaths.py /app/secretpaths.py
# What the mail keeper did in each mailbox, and Undo (store.mail, /v1/mail/undo).
COPY sessions/mailstore.py /app/mailstore.py
COPY sessions/yeses.py /app/yeses.py
COPY sessions/runwords.py /app/runwords.py
COPY sessions/aside.py /app/aside.py
# One company's lead asks another's for a typed fact (docs/lead-questions.md).
COPY sessions/leadquestions.py /app/leadquestions.py
# A Claude Team export handed to the lab, until the broker writes it (/v1/t/{t}/imports/claude, /v1/claude/imports).
COPY sessions/claudeimports.py /app/claudeimports.py
COPY sessions/progress.py /app/progress.py
# The connections receiver: its own Deployment from this image (/usr/bin/python3 /app/connect.py).
COPY sessions/connect.py /app/connect.py
# When a session notifies, its card and its purpose line (docs/sessions.md, "Notices").
COPY sessions/attention.py /app/attention.py
# VECTOR learns the owner's answers (docs/sessions.md, "Learning").
COPY sessions/learning.py /app/learning.py
# The wheel: a ghost's terminal taken by an owner, in memory (docs/sessions.md, "The wheel").
COPY sessions/wheels.py /app/wheels.py
# Who edited what on the lab forge (imported by sessions.py).
COPY sessions/forgetexts.py /app/forgetexts.py
# Who wrote a ticket before its repository moved there (imported by sessions.py).
COPY sessions/ticketorigin.py /app/ticketorigin.py
COPY sessions/verdicts.py /app/verdicts.py
COPY sessions/ownerdraft.py /app/ownerdraft.py
# A ghost's run on the lab forge as a chain of runs (imported by sessions.py).
COPY sessions/chainrows.py /app/chainrows.py
# The Schedules screen's reads (imported by sessions.py), and the words a
# job's `when` is said in, shared with the tick (scripts/agentlib).
COPY sessions/schedboard.py /app/schedboard.py
COPY sessions/schedpreview.py /app/schedpreview.py
COPY sessions/schedact.py /app/schedact.py
# The jobs a company can add from a template (front matter only is served).
COPY sessions/schedtemplates.py /app/schedtemplates.py
COPY templates/schedules/ /app/templates/schedules/
# A founders' call as events (docs/sessions.md, "Where work came from").
COPY sessions/calls.py /app/calls.py
# The card keeper's verdicts: parked cards, the daily digest line, its statistics (docs/sessions.md, "The card keeper").
COPY sessions/keeping.py /app/keeping.py
# What a card waits for and who moves it next, in plain words (docs/sessions.md, "Command Center").
COPY sessions/waitwords.py /app/waitwords.py
COPY sessions/questions.py /app/questions.py
# The link graph.
COPY sessions/links.py /app/links.py
# Pages: living pages and dashboards (docs/pages.md).
COPY sessions/pages.py /app/pages.py
# Diagrams on pages: the painter, its text widths, VECTOR's hologram, and the engines that lay them out
# (docs/pages.md, "Diagrams"; run as subprocesses, read-only, nothing written but a temporary folder).
COPY sessions/diagram.py sessions/diagram_fonts.json sessions/diagram_vector.jpg /app/
COPY --from=build /engines/d2 /engines/mmdflux /app/bin/
COPY --from=build /engines/empty /app/diagram-empty
# A company's own emoji and packs (docs/sessions.md, "Custom emoji").
COPY sessions/emoji.py /app/emoji.py
COPY sessions/emoji_packs/ /app/emoji_packs/
COPY sessions/screen.py sessions/screen_names.txt sessions/sealed.py sessions/lines.py sessions/audience_review.py sessions/linestatus.py sessions/shipped.py sessions/channelwork.py sessions/asks.py sessions/founderitems.py /app/
# What wakes the system (/v1/wakes).
COPY sessions/wakes.py /app/wakes.py
# Every subscription (/v1/plans, store.plans).
COPY sessions/plans.py /app/plans.py
COPY sessions/outbound.py /app/outbound.py
# The log as OpenTelemetry spans in the lab's trace store.
COPY sessions/otelspans.py /app/otelspans.py
COPY sessions/deskrequests.py /app/deskrequests.py
# A founder's new meeting from the app (docs/google.md).
COPY sessions/meetingrequests.py /app/meetingrequests.py
COPY sessions/coordination.py /app/coordination.py
# VECTOR's rounds: what is stuck, its asks, its record and the owner's switch (docs/sessions.md, "VECTOR's rounds").
COPY sessions/rounds.py /app/rounds.py
# The coordinator's seat's reads of calls and documents, through the company's broker (docs/sessions.md, "The seat's reads").
COPY sessions/seatqueue.py /app/seatqueue.py
# VECTOR's seat's tracker writes through the broker (docs/sessions.md, "The seat's tracker writes").
COPY sessions/seattracker.py /app/seattracker.py
# VECTOR's builders (builders.py; docs/sessions.md, "VECTOR's builders").
COPY sessions/builders.py /app/builders.py
# The owner's own ghost asks for a builder (ghostowner.py; docs/sessions.md, "From the owner's ghost").
COPY sessions/ghostowner.py /app/ghostowner.py
COPY sessions/migrations/ /app/migrations/
COPY scripts/agentlib/sessionids.py /app/agentlib/sessionids.py
COPY scripts/agentlib/linkpasswords.py /app/agentlib/linkpasswords.py
COPY scripts/agentlib/scrub.py /app/agentlib/scrub.py
COPY scripts/agentlib/whenwords.py /app/agentlib/whenwords.py
COPY scripts/agentlib/coordination.py /app/agentlib/coordination.py
COPY scripts/agentlib/founderwords.py /app/agentlib/founderwords.py
COPY scripts/agentlib/founderq.py /app/agentlib/founderq.py
# The words that keep a ticket the system filed from starting, read when VECTOR's seat files one with its own yes (seattracker.py).
COPY scripts/agentlib/guardwords.py scripts/agentlib/ownerlane.py scripts/agentlib/triage.py scripts/agentlib/globs.py /app/agentlib/

FROM gcr.io/distroless/python3-debian13:nonroot@sha256:72de1dda9d4c52c370e2ef2d93c28e3e1a8193c92058b7dfa42bace38a83d114
COPY --from=app /app /app
ENV PYTHONPATH=/app/deps \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 65532:65532
# 8091: writers (the broker's relay and its ghost grant, the leads, the
# BRODEC bridge). 8092: people, through Traefik. 8093: the kubelet's probes.
# 8094: service readers (the Lab board, the BRODEC bridge), never through
# Traefik. Who reaches which is the lab's network policy's to say
# (docs/sessions.md).
EXPOSE 8091 8092 8093 8094
ENTRYPOINT ["/usr/bin/python3", "/app/sessions.py"]
