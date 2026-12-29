# The live view of VECTOR's desk (deskview.py; docs/desk.md, "The live view").
# Built and pushed by .github/workflows/deskview.yml, from the repository's
# root:
#
#   docker build -f deskview/Dockerfile .
#
# Two stages. The first fetches noVNC and the Geist fonts. noVNC (https://github.com/novnc/noVNC,
# release 1.6.0, checked against its SHA-256): its core library is MPL-2.0,
# its vendored pako MIT (THIRD_PARTY_NOTICES.md). Only `core/` and `vendor/`
# are kept, unchanged. The second is Google's distroless Python image, the
# same pin as the lead's and the broker's: an interpreter and its libraries,
# no shell, no package manager, a non-root user. The view writes only to
# its volume at /data (the sign-ins).

FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f AS novnc
ADD --checksum=sha256:5066103959ef4e9b10f37e5a148627360dd8414e4cf8a7db92bdbd022e728aaa \
    https://github.com/novnc/noVNC/archive/refs/tags/v1.6.0.tar.gz /tmp/novnc.tar.gz
RUN mkdir -p /out && tar -xzf /tmp/novnc.tar.gz -C /tmp && cp -r /tmp/noVNC-1.6.0/core /tmp/noVNC-1.6.0/vendor /out/ \
    && cp /tmp/noVNC-1.6.0/LICENSE.txt /out/LICENSE.txt
# Geist and Geist Mono, the Ghost UI's faces (https://github.com/vercel/geist-font release
# 1.9.1, SIL OFL 1.1, checked against its SHA-256): the two variable web fonts and the licence.
ADD --checksum=sha256:f1194047382839bb3ad76a82b43694083cbb56201b2791d420282376fd592506 \
    https://github.com/vercel/geist-font/releases/download/v1.9.1/geist-font-v1.9.1.zip /tmp/geist.zip
RUN mkdir -p /fonts /tmp/g && unzip -q /tmp/geist.zip -d /tmp/g \
    && cp '/tmp/g/geist-font/Geist/webfonts/Geist[wght].woff2' /fonts/Geist.woff2 \
    && cp '/tmp/g/geist-font/GeistMono/webfonts/GeistMono[wght].woff2' /fonts/GeistMono.woff2 \
    && cp /tmp/g/geist-font/OFL.txt /fonts/OFL.txt

# ECharts (https://github.com/apache/echarts, npm package 5.6.0, Apache-2.0, checked against
# its SHA-256): the one built file and its licence and notice, for living pages' charts.
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f AS echarts
ADD --checksum=sha256:e1b82487dd7f8d9f0438eec1f1433051148e0095ac7a15d4db890afda45cf610 \
    https://registry.npmjs.org/echarts/-/echarts-5.6.0.tgz /tmp/echarts.tgz
RUN mkdir -p /out /tmp/e && tar -xzf /tmp/echarts.tgz -C /tmp/e && cp /tmp/e/package/dist/echarts.min.js /out/echarts.min.js \
    && cp /tmp/e/package/LICENSE /out/ECHARTS-LICENSE.txt && cp /tmp/e/package/NOTICE /out/ECHARTS-NOTICE.txt

# `cryptography` for the desk grant's signature (deskview/requirements.txt, pinned by
# hash), built for the same Python as the distroless image below (3.13), as the store's is.
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS deps
COPY deskview/requirements.txt /src/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes --only-binary=:all: \
      --target /deps -r /src/requirements.txt

FROM gcr.io/distroless/python3-debian13:nonroot@sha256:72de1dda9d4c52c370e2ef2d93c28e3e1a8193c92058b7dfa42bace38a83d114
COPY --from=deps /deps /app/deps
COPY deskview/deskview.py /app/deskview.py
COPY deskview/static/ /app/static/
# The desk's end-to-end check (docs/desk-always-on.md): not run here. The lab's check Job copies it
# from this image (an init container), so the check always matches the page this view serves.
COPY deskview/check/deskcheck.py /app/check/deskcheck.py
COPY --from=novnc /out/ /app/static/novnc/
COPY --from=novnc /fonts/ /app/static/fonts/
COPY --from=echarts /out/ /app/static/
ENV PYTHONPATH=/app/deps \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 65532:65532
# 8095: the page, its API and the screen's WebSocket; GET /healthz.
EXPOSE 8095
ENTRYPOINT ["/usr/bin/python3", "/app/deskview.py"]
