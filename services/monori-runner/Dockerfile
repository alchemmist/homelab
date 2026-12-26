FROM ghcr.io/actions/actions-runner:2.339.1@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f
USER root
RUN rm -f /etc/apt/sources.list.d/git-core-ubuntu-ppa-noble.sources && \
    sed -i 's|http://|https://|g' /etc/apt/sources.list.d/ubuntu.sources && \
    apt-get -o Acquire::Retries=3 update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential pkg-config libssl-dev python3-dev python-is-python3 \
        postgresql-16 postgresql-client-16 libpq-dev zstd xz-utils && \
    rm -rf /var/lib/apt/lists/* /var/lib/postgresql/16/main
USER runner
ENV PATH=/home/runner/.cargo/bin:/usr/lib/postgresql/16/bin:${PATH}
RUN curl -fsSL --retry 3 https://static.rust-lang.org/rustup/archive/1.28.2/x86_64-unknown-linux-gnu/rustup-init -o /tmp/rustup-init && \
    echo '20a06e644b0d9bd2fbdbfd52d42540bdde820ea7df86e92e533c073da0cdd43c  /tmp/rustup-init' | sha256sum -c - && \
    chmod +x /tmp/rustup-init && \
    /tmp/rustup-init -y --no-modify-path --default-toolchain 1.100.0 --profile minimal --component rustfmt,clippy --target wasm32-unknown-unknown && \
    rm /tmp/rustup-init && rustup set auto-self-update disable && pg_config --version
USER root
RUN apt-get -o Acquire::Retries=3 update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 \
        libcairo2 libcups2t64 libdrm2 libgbm1 libglib2.0-0t64 libnspr4 libnss3 \
        libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 \
        libxfixes3 libxkbcommon0 libxrandr2 fonts-liberation && \
    rm -rf /var/lib/apt/lists/*
USER runner
