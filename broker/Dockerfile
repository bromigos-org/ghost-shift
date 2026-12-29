# The account broker's image (broker.py; docs/security.md, "The account
# broker"). Built and pushed by .github/workflows/broker.yml.
#
# Two stages. The first installs the dependencies, `cryptography`, the
# official MCP SDK (`mcp`, admin.py's MCP client) and `signxml` with `lxml`
# (seat_sso.py's SAML signatures), from requirements.txt:
# exact versions, every file checked against its hash, wheels only (nothing
# is compiled or run from a source archive). The second
# is Google's distroless Python image: an interpreter and its libraries, no
# shell, no package manager. It runs as a non-root user and writes nothing,
# so the root filesystem can be read-only.
#
# Both base images are pinned by digest. To bump one: take the new digest
# from `docker buildx imagetools inspect <image>:<tag>` and change it here.
# The two must stay on the same Python minor version (3.13): the wheels are
# installed for the first stage's interpreter and run by the second's.

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY requirements.txt /src/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes --only-binary=:all: \
      --target /deps -r /src/requirements.txt

# The clip judge's frames (`via: judge`, actrules.sample_frames): a static
# ffmpeg 7.1.1, one file, pinned by digest. Only the judge runs it.
FROM mwader/static-ffmpeg:7.1.1@sha256:11a44711684c0b9f754c047dcd64235b8b52deab251bd0e0a86f22faa160749c AS ffmpeg

FROM gcr.io/distroless/python3-debian13:nonroot@sha256:72de1dda9d4c52c370e2ef2d93c28e3e1a8193c92058b7dfa42bace38a83d114
COPY --from=build /deps /app/deps
# Every module of the broker's folder (the build context is broker/;
# .dockerignore keeps tests/ and the examples out, and `*.py` takes no
# folder): a new module needs no line here.
COPY *.py /app/
COPY --from=ffmpeg /ffmpeg /usr/local/bin/ffmpeg
# MALLOC_MMAP_THRESHOLD_: a block of 128 KiB or more goes back to the machine
# when it is freed. Without the line glibc raises that size by itself, to the
# largest block it saw freed (up to 32 MiB), and from then on each of the
# broker's 60 to 90 threads' heaps keeps what it once needed for a large answer
# or a job's log: Bromigos's broker grew from 0.5 to 1.3 GiB in three hours
# with 40 MiB in use (2026-12-24; tests/test_memory_kept.py).
ENV PYTHONPATH=/app/deps \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MALLOC_MMAP_THRESHOLD_=131072
USER 65532:65532
# 8080: the jobs. 8081: the kubelet's probes. 8082: readers of the status
# feed's mirror, and nothing else (docs/status-feed.md). 8083: the lead's
# three routes, and nothing else (docs/lead.md). 8084: a run's media grant's
# four routes and its session grant's four, and nothing else (docs/media.md). The session store's relay
# (docs/sessions.md) is a route on 8080 and an outgoing call, no port.
EXPOSE 8080 8081 8082 8083 8084 8085 8086 8087
ENTRYPOINT ["/usr/bin/python3", "/app/broker.py"]
