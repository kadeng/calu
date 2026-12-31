# The `dev` system of docker-compose.yml: Linux with Python 3.14, uv, Node, the Claude Code CLI,
# bubblewrap, socat, git and the Rust toolchain for lib/codalu. The repository is mounted at
# /work; the virtual environment lives in the `dev-venv` volume (/venv).
#
# Claude Code's sandbox needs bubblewrap **and** socat, and it needs the container to allow
# unprivileged user namespaces, which Docker's default seccomp profile blocks — hence
# `security_opt` on the service (agent/records/PLAN.md Q1, measured in 45923e43:agent/records/notes/spike-results.md).
FROM ghcr.io/astral-sh/uv:python3.14-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap socat git nodejs npm \
       postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @anthropic-ai/claude-code \
    && npm cache clean --force

# Rust for lib/codalu. The version is the one in lib/codalu/rust-toolchain.toml and in the UI
# test containers; change them together. Cargo builds outside the mounted repository, so that
# the container leaves no files of its user in the checkout.
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo \
    CARGO_TARGET_DIR=/var/cache/codalu-target PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
    | sh -s -- -y --no-modify-path --profile minimal --default-toolchain 1.98.1 \
       -c rustfmt -c clippy

ENV UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
