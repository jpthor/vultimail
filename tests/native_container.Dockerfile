# Build with docker build -t vm-tini - < tests/native_container.Dockerfile
# Run the fixture with --init --network=none and read-only /suite and /tests.
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    bash coreutils gpg jq passwd procps socat tzdata util-linux && rm -rf /var/lib/apt/lists/*
