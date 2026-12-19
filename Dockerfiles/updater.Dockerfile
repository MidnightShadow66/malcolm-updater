# Supply a reviewed official Rust image pinned to a SHA-256 digest.
ARG RUST_BASE
FROM ${RUST_BASE} AS build
ARG RUST_BASE
RUN printf '%s\n' "$RUST_BASE" | grep -Eq '^(docker.io/library/)?rust:1\.93\.0-bookworm@sha256:[a-f0-9]{64}$'
WORKDIR /src
COPY updater/source/Cargo.toml updater/source/Cargo.lock ./
COPY updater/source/src ./src
RUN cargo fetch --locked
RUN --network=none cargo test --locked --offline
RUN --network=none export RUSTFLAGS="-C target-feature=+crt-static" \
    && target="$(rustc -vV | sed -n 's/^host: //p')" \
    && cargo build --locked --offline --release --target "$target" \
    && cp "target/$target/release/malcolm-updater" /malcolm-updater
FROM scratch AS artifact
COPY --from=build /malcolm-updater /malcolm-updater

# Default target is a directly runnable non-root service image.
FROM scratch AS runtime
COPY --from=build /malcolm-updater /usr/local/bin/malcolm-updater
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/malcolm-updater"]
