FROM ghcr.io/actions/actions-runner:2.339.1@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f
USER 0
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN rm -f /etc/apt/sources.list.d/git-core-ubuntu-ppa-noble.sources && \
    sed -i 's|http://|https://|g' /etc/apt/sources.list.d/ubuntu.sources && \
    apt-get -o Acquire::Retries=3 update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential=12.10ubuntu1 \
        pkg-config=1.8.1-2build1 \
        libssl-dev=3.0.13-0ubuntu3.18 \
        python3.12-venv=3.12.3-1ubuntu0.19 \
        python3-dev=3.12.3-0ubuntu2.1 \
        python-is-python3=3.11.4-1 \
        postgresql-16=16.16-0ubuntu0.24.04.1 \
        postgresql-client-16=16.16-0ubuntu0.24.04.1 \
        libpq-dev=16.16-0ubuntu0.24.04.1 \
        zstd=1.5.5+dfsg2-2ubuntu0.1 \
        xz-utils=5.6.1+really5.4.5-1ubuntu0.4 && \
    rm -rf /var/lib/apt/lists/* /var/lib/postgresql/16/main
USER 1001
ENV PATH=/home/runner/.cargo/bin:/usr/lib/postgresql/16/bin:${PATH}
RUN curl -fsSL --retry 3 https://static.rust-lang.org/rustup/archive/1.28.2/x86_64-unknown-linux-gnu/rustup-init -o /tmp/rustup-init && \
    echo '20a06e644b0d9bd2fbdbfd52d42540bdde820ea7df86e92e533c073da0cdd43c  /tmp/rustup-init' | sha256sum -c - && \
    chmod +x /tmp/rustup-init && \
    /tmp/rustup-init -y --no-modify-path --default-toolchain 1.100.0 --profile minimal --component rustfmt,clippy --target wasm32-unknown-unknown && \
    rm /tmp/rustup-init && rustup set auto-self-update disable && pg_config --version
USER 0
RUN apt-get -o Acquire::Retries=3 update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        libasound2t64=1.2.11-1ubuntu0.6 \
        libatk-bridge2.0-0t64=2.52.0-1build1 \
        libatk1.0-0t64=2.52.0-1build1 \
        libatspi2.0-0t64=2.52.0-1build1 \
        libcairo2=1.18.0-3build1 \
        libcups2t64=2.4.7-1.2ubuntu7.17 \
        libdrm2=2.4.125-1ubuntu0.1~24.04.2 \
        libgbm1=25.2.8-0ubuntu0.24.04.5 \
        libglib2.0-0t64=2.80.0-6ubuntu3.10 \
        libnspr4=2:4.35-1.1build1 \
        libnss3=2:3.98-1ubuntu0.3 \
        libpango-1.0-0=1.52.1+ds-1ubuntu0.24.04.1 \
        libx11-6=2:1.8.7-1ubuntu0.1 \
        libxcb1=1.15-1ubuntu2 \
        libxcomposite1=1:0.4.5-1build3 \
        libxdamage1=1:1.1.6-1build1 \
        libxext6=2:1.3.4-1build2 \
        libxfixes3=1:6.0.0-2build1 \
        libxkbcommon0=1.6.0-1build1 \
        libxrandr2=2:1.5.2-2build1 \
        fonts-liberation=1:2.1.5-3 && \
    rm -rf /var/lib/apt/lists/*
RUN curl -fsSL --retry 3 --max-time 120 \
        https://github.com/gitleaks/gitleaks/releases/download/v8.21.2/gitleaks_8.21.2_linux_x64.tar.gz \
        -o /tmp/gitleaks.tgz && \
    echo '5bc41815076e6ed6ef8fbecc9d9b75bcae31f39029ceb55da08086315316e3ba  /tmp/gitleaks.tgz' | sha256sum -c - && \
    tar -xzf /tmp/gitleaks.tgz -C /usr/local/bin gitleaks && \
    curl -fsSL --retry 3 --max-time 120 \
        https://github.com/lycheeverse/lychee/releases/download/lychee-v0.24.2/lychee-x86_64-unknown-linux-gnu.tar.gz \
        -o /tmp/lychee.tgz && \
    echo '1f4e0ef7f6554a6ed33dd7ac144fb2e1bbed98598e7af973042fc5cd43951c9a  /tmp/lychee.tgz' | sha256sum -c - && \
    tar -xzf /tmp/lychee.tgz -C /usr/local/bin --strip-components=1 lychee-x86_64-unknown-linux-gnu/lychee && \
    rm /tmp/gitleaks.tgz /tmp/lychee.tgz
USER 1001
RUN python3 -m venv /tmp/venv-check && /tmp/venv-check/bin/python -m pip --version && \
    rm -rf /tmp/venv-check && gitleaks version && lychee --version
