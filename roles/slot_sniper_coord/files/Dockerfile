# slot-sniper coordinator image. Canonical copy; the ansible role
# (deepyeet/ansible roles/slot_sniper_coord/files/Dockerfile) mirrors
# this file — keep them identical. Design: docs/DEPLOY_DOCKER_ANSIBLE.md.
#
# Build (Pi, native arm64, via the ansible role):
#   docker compose build coord
# Manual equivalent:
#   docker build --build-arg VERSION=<git-short-hash> \
#     -t slot-sniper:<git-short-hash> .
#
# -tags=live_tsnet is load-bearing: prep builds (!live_tsnet) refuse
# enrollment at compile time. A live build still refuses implicit
# enrollment — first enrollment needs --enroll + TS_AUTHKEY, owner
# action only (see design doc).

FROM golang:1.24.4-bookworm AS build
WORKDIR /src
ENV GOTOOLCHAIN=local \
    CGO_ENABLED=0 \
    GOFLAGS=-mod=readonly
COPY go.mod go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod \
    go mod download
COPY . .
ARG VERSION=dev
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    go build -tags=live_tsnet -trimpath \
      -ldflags "-s -w -X slot-sniper/internal/cli.Version=${VERSION}" \
      -o /out/slot-sniper ./cmd/slot-sniper

# Distroless static runtime: the binary is static (CGO_ENABLED=0,
# modernc sqlite, tsnet userspace networking — no TUN, no caps).
# What the runtime image adds over scratch is the CA bundle (TLS to
# the Tailscale control plane / webhook) and tzdata. No shell, no
# package manager. Pinned by index digest 2026-12-20 (prep
# deploy; resolved via docker buildx imagetools inspect).
FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --from=build /out/slot-sniper /usr/local/bin/slot-sniper
# Numeric non-root UID; no /etc/passwd entry needed. The state bind
# mount must be owned by this UID (ansible role enforces 0700).
USER 10001:10001
ENV HOME=/tmp \
    TMPDIR=/tmp
ENTRYPOINT ["/usr/local/bin/slot-sniper"]
CMD ["coord", "--config", "/etc/slot-sniper/coord.toml"]
