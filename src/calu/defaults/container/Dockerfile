# The image of a long-running container for calu, built by `calu container wizard` and by
# examples/dockerized/create-container.sh. The build uses no file besides this one.
#
# The image holds only a base system with uv and tmux. calu, bubblewrap and socat come later,
# from `calu container join` on the host, which installs calu at the host's version. Claude
# Code needs no installation of its own: calu starts the copy that comes with its Agent SDK.
#
# Build arguments:
#   CALU_USER   empty (default): root is the only user, and calu and Claude Code both run as
#               root. A name, e.g. dev: also an unprivileged user with that name, for
#               `calu serve --user dev`
#   CALU_UID    the uid of that user (default 1000); give it the owner of the bind-mounted
#               checkout on the host, so that the user can write it
#   CALU_GID    its gid (default 1000)
#   UV_VERSION  the uv release copied into /usr/local/bin

ARG UV_VERSION=0.12.23

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM ubuntu:24.04

ARG CALU_USER=""
ARG CALU_UID=1000
ARG CALU_GID=1000

# ca-certificates, curl and git: cloning, calu's installer and Claude's own git use.
# tmux: the session "calu" in which the wizard starts `calu serve`.
# tzdata: the time zone files Python's zoneinfo reads; without them calu's database
# connections warn about the time zone `Etc/UTC`.
# less and procps: a pager and ps for an interactive shell.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        bash ca-certificates curl git less procps tmux tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /uvx /usr/local/bin/

# The image's user `ubuntu` (uid 1000) is removed: root stays the only user, unless
# CALU_USER names one, which then gets CALU_UID and CALU_GID. That user gets no sudo, so
# the operating system keeps it away from calu's files in /etc/calu and /var/lib/calu.
RUN userdel --remove ubuntu 2>/dev/null || true; \
    groupdel ubuntu 2>/dev/null || true; \
    if [ -n "$CALU_USER" ]; then \
        getent group "$CALU_GID" >/dev/null || groupadd --gid "$CALU_GID" "$CALU_USER"; \
        useradd --create-home --shell /bin/bash --uid "$CALU_UID" --gid "$CALU_GID" "$CALU_USER"; \
    fi

RUN mkdir -p /projects
WORKDIR /projects

# Nothing runs in the container but this placeholder; everything else is started with
# `docker exec`. Use `docker run --init` so that the container stops at once on `docker stop`.
CMD ["sleep", "infinity"]
