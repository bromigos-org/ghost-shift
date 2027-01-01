# The lead's image (lead.py; docs/lead.md). Built and pushed by
# .github/workflows/lead.yml, from the repository's root:
#
#   docker build -f lead/Dockerfile .
#
# The root, because the image carries one file from outside lead/: the
# reader of streamed Responses API answers, scripts/agentlib/responses.py,
# which the gate reviewer uses too (it imports nothing else). Only the paths
# lead/Dockerfile.dockerignore lets through reach the build.
#
# One stage: the lead needs nothing but the standard library. Google's
# distroless Python image: an interpreter and its libraries, no shell, no
# package manager. It runs as a non-root user; the root filesystem can be
# read-only, and the one place it writes is its volume at /data: its log, the
# outbox for the session store and the cursor of its poll of answers.
#
# The base image is pinned by digest, the same one as the broker's: to bump
# it, take the new digest from `docker buildx imagetools inspect <image>:<tag>`
# and change both.

FROM gcr.io/distroless/python3-debian13:nonroot@sha256:72de1dda9d4c52c370e2ef2d93c28e3e1a8193c92058b7dfa42bace38a83d114
COPY lead/lead.py /app/lead.py
COPY lead/resolutions.py /app/resolutions.py
COPY lead/families.py /app/families.py
COPY lead/storewake.py /app/storewake.py
COPY lead/scheduling.py /app/scheduling.py
COPY lead/ghostcoord.py /app/ghostcoord.py
COPY lead/goaling.py /app/goaling.py
COPY lead/triaging.py /app/triaging.py
COPY lead/sizing.py /app/sizing.py
COPY lead/wording.py /app/wording.py
COPY lead/generalizing.py /app/generalizing.py
COPY lead/facting.py /app/facting.py
COPY lead/factasking.py /app/factasking.py
COPY lead/splitting.py /app/splitting.py
COPY lead/purposing.py /app/purposing.py
COPY lead/building.py /app/building.py
# VECTOR's rounds: a process of its own, in a container beside the Personal Lead (docs/lead.md, "VECTOR's rounds").
COPY lead/vectorrounds.py /app/vectorrounds.py
COPY lead/stewarding.py /app/stewarding.py
COPY lead/learner.py /app/learner.py
COPY lead/passtime.py /app/passtime.py
COPY lead/dayshare.py /app/dayshare.py
COPY lead/trialreading.py /app/trialreading.py
COPY lead/keeping.py /app/keeping.py
COPY lead/ordering.py /app/ordering.py
COPY lead/vectorasks.py /app/vectorasks.py
COPY lead/deciding.py /app/deciding.py
COPY lead/unsticking.py /app/unsticking.py
COPY lead/labreading.py /app/labreading.py
COPY lead/answering.py /app/answering.py
COPY lead/ghostasks.py /app/ghostasks.py
COPY lead/mailing.py /app/mailing.py
COPY lead/channelasks.py /app/channelasks.py
COPY lead/workrequest.py /app/workrequest.py
COPY lead/handoff.py /app/handoff.py
COPY lead/route.py /app/route.py
COPY lead/asking.py /app/asking.py
COPY lead/figures.py /app/figures.py
COPY lead/question_budget.py /app/question_budget.py
COPY lead/ledger.py /app/ledger.py
COPY lead/prompts/ /app/prompts/
COPY scripts/agentlib/responses.py /app/agentlib/responses.py
COPY scripts/agentlib/generalwords.py /app/agentlib/generalwords.py
COPY scripts/agentlib/decisions.py /app/agentlib/decisions.py
COPY scripts/agentlib/pipeline.py /app/agentlib/pipeline.py
COPY scripts/agentlib/coordination.py /app/agentlib/coordination.py
COPY scripts/agentlib/founderwords.py /app/agentlib/founderwords.py
COPY scripts/agentlib/founderq.py /app/agentlib/founderq.py
COPY scripts/agentlib/standing.py /app/agentlib/standing.py
COPY scripts/agentlib/companyrules.py /app/agentlib/companyrules.py
COPY scripts/agentlib/decisionnote.py /app/agentlib/decisionnote.py
COPY scripts/agentlib/sessionids.py /app/agentlib/sessionids.py
COPY scripts/agentlib/linkpasswords.py /app/agentlib/linkpasswords.py
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 65532:65532
# 8090: POST /v1/intake (the messenger bridge) and GET /healthz.
EXPOSE 8090
ENTRYPOINT ["/usr/bin/python3", "/app/lead.py"]
