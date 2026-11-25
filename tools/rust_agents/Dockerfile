# The container image a local coding agent works in when it converts a HiSim component to Rust
# (roadmap/rust_ideas/renovisor_rust_engine_spec.md). Built by tools/rust_agents/build_image.py,
# which first builds BASE_IMAGE from the repository's Dockerfile.test: the same Python environment
# and preinstalled LoadProfileGenerator the CI tests run on, so a golden run inside the agent's
# container gives what CI gives. On top of it this file adds the Rust toolchain, maturin, Node and
# the Pi agent harness.
#
# The HiSim sources are not in the image: run_agent.py mounts a worktree at /workspace, read-only
# except its rust/ directory, and the entrypoint puts it on the Python path.
#
# Every version is pinned and every pin was at least two weeks old when it was chosen; raise them
# deliberately, through build_image.py's options or the defaults below.

ARG BASE_IMAGE=hisim-test:local
ARG NODE_IMAGE=node:22.23.4-bookworm-slim

FROM ${NODE_IMAGE} AS node

FROM ${BASE_IMAGE}

ARG RUST_TOOLCHAIN=1.99.0
ARG MATURIN_VERSION=1.16.0
ARG NEXTEST_VERSION=0.9.151
ARG PI_VERSION=1.5.2
ARG HYPOTHESIS_VERSION=6.170.15
ARG AGENT_UID=1000
ARG AGENT_GID=1000

USER root

# Tools an agent reaches for in a shell. curl and xz fetch the toolchains below.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        jq \
        less \
        procps \
        ripgrep \
        xxd \
        xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Node, for Pi. Copied from the official image of the same Debian release instead of a third-party
# apt repository.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version && npm --version

# Rust, system-wide and read-only for the agent: the toolchain lives in /opt/rust. Each container's
# own CARGO_HOME (set by the entrypoint, in the agent's home) holds the crate registry and the build
# cache, so no agent can change the toolchain another one uses.
ENV RUSTUP_HOME=/opt/rust/rustup \
    PATH=/opt/rust/cargo/bin:${PATH}
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs -o /tmp/rustup-init.sh \
    && CARGO_HOME=/opt/rust/cargo sh /tmp/rustup-init.sh -y --no-modify-path --profile minimal \
        --default-toolchain "${RUST_TOOLCHAIN}" \
        --component clippy,rustfmt,rust-src,rust-analyzer \
    && rm /tmp/rustup-init.sh \
    && curl --proto '=https' --tlsv1.2 -sSfL "https://get.nexte.st/${NEXTEST_VERSION}/linux" \
        | tar -xzf - -C /opt/rust/cargo/bin \
    && chmod -R a+rX /opt/rust \
    && rustc --version && cargo --version && cargo clippy --version && cargo nextest --version

# Python additions beyond requirements.txt: maturin builds the PyO3 module, hypothesis drives the
# generated-input cases of the component harnesses.
RUN python -m pip install "maturin[patchelf]==${MATURIN_VERSION}" "hypothesis==${HYPOTHESIS_VERSION}" \
    && maturin --version

# Pi. No telemetry and no update checks: the entrypoint also sets PI_OFFLINE.
RUN npm install -g "@earendil-works/pi-coding-agent@${PI_VERSION}" \
    && npm cache clean --force \
    && PI_OFFLINE=1 pi --version

# The agent runs as an unprivileged user whose uid and gid match the host user's (build_image.py
# passes them), so the files it writes into the mounted worktree belong to that user.
# The directories run_agent.py mounts named volumes on exist here, owned by the agent, because a
# new named volume takes its ownership from the image's directory.
RUN groupadd --gid "${AGENT_GID}" agent 2>/dev/null || true \
    && useradd --create-home --uid "${AGENT_UID}" --gid "${AGENT_GID}" --shell /bin/bash agent \
    && install -d -o "${AGENT_UID}" -g "${AGENT_GID}" /home/agent/.cargo/registry /home/agent/hisim-cache

COPY entrypoint.py /usr/local/bin/hisim-agent-entrypoint
COPY check_environment.py /usr/local/bin/hisim-agent-check
RUN chmod 755 /usr/local/bin/hisim-agent-entrypoint /usr/local/bin/hisim-agent-check

ENV PI_OFFLINE=1 \
    PI_TELEMETRY=0 \
    PI_SKIP_VERSION_CHECK=1 \
    HISIM_DISABLE_SYSTEM_CHARTS=1 \
    PAGER=cat

USER agent
WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/hisim-agent-entrypoint"]
CMD ["bash"]
