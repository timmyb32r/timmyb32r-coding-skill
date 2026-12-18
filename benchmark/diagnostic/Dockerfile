# syntax=docker/dockerfile:1
FROM python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2 AS pilot
COPY requirements-pilot.txt /opt/requirements-pilot.txt
RUN pip install --no-cache-dir -r /opt/requirements-pilot.txt

FROM python:3.12.13-bookworm@sha256:3cd9086bdb30f7c9bc08a3fa621d9842e0d3f6f9291aeb4677e0547817c10b12 AS full
RUN apt-get update && \
    apt-get install -y --no-install-recommends nodejs redis-server && \
    rm -rf /var/lib/apt/lists/*
COPY requirements-full.txt /opt/requirements-full.txt
RUN pip install --no-cache-dir -r /opt/requirements-full.txt

FROM pilot AS dynamic
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    nodejs g++ cargo rustc librust-serde+serde-derive-dev librust-serde-json-dev \
    librust-once-cell-dev && \
    rm -rf /var/lib/apt/lists/*
COPY requirements-dynamic.txt /opt/requirements-dynamic.txt
RUN pip install --no-cache-dir -r /opt/requirements-dynamic.txt
# Debian does not package sha1_smol. Add the upstream release to the local
# Cargo registry so the generated Rust modules can build without network access.
RUN python3 - <<'PY'
import hashlib
import json
from pathlib import Path
import tarfile
from urllib.request import urlretrieve

registry = Path("/usr/share/cargo/registry")
release = "sha1_smol-1.0.1"
crate = Path("/tmp") / f"{release}.crate"
urlretrieve(f"https://static.crates.io/crates/sha1_smol/{release}.crate", crate)
with tarfile.open(crate) as archive:
    archive.extractall(registry, filter="data")
checksums = {"package": hashlib.sha256(crate.read_bytes()).hexdigest(), "files": {}}
(registry / release / ".cargo-checksum.json").write_text(json.dumps(checksums))
crate.unlink()
PY
RUN mkdir -p /opt/timmy-cargo && \
    printf '[source.crates-io]\nreplace-with = "debian"\n[source.debian]\ndirectory = "/usr/share/cargo/registry"\n[net]\noffline = true\n' > /opt/timmy-cargo/config.toml
ENV TMPDIR=/tmp
ENV CARGO_HOME=/opt/timmy-cargo UV_CACHE_DIR=${TMPDIR}/uv-cache UV_OFFLINE=1 UV_NO_PROJECT=1

FROM pilot AS typescript_tools
ARG TARGETARCH
RUN python3 - "$TARGETARCH" <<'PY'
import hashlib
from pathlib import Path
import shutil
import sys
import tarfile
from urllib.request import urlretrieve

release = "v22.22.0"
checksums = {
    "arm64": "1bf1eb9ee63ffc4e5d324c0b9b62cf4a289f44332dfef9607cea1a0d9596ba6f",
    "x64": "9aa8e9d2298ab68c600bd6fb86a6c13bce11a4eca1ba9b39d79fa021755d7c37",
}
arch = {"amd64": "x64", "arm64": "arm64"}[sys.argv[1]]
name = f"node-{release}-linux-{arch}"
archive_path = Path("/tmp") / f"{name}.tar.xz"
urlretrieve(f"https://nodejs.org/dist/{release}/{archive_path.name}", archive_path)
if hashlib.sha256(archive_path.read_bytes()).hexdigest() != checksums[arch]:
    raise SystemExit("Node binary archive checksum mismatch")
with tarfile.open(archive_path) as archive:
    archive.extractall("/tmp", filter="data")
shutil.copytree(Path("/tmp", name), "/usr/local", dirs_exist_ok=True, symlinks=True)
shutil.rmtree(Path("/tmp", name))
archive_path.unlink()
PY
ARG TSX_VERSION=4.20.6
ARG TS_NODE_VERSION=10.9.2
ARG TYPESCRIPT_VERSION=5.9.3
RUN npm install -g --no-audit --no-fund "tsx@$TSX_VERSION" "ts-node@$TS_NODE_VERSION" "typescript@$TYPESCRIPT_VERSION"

FROM python:3.12.13-bookworm@sha256:3cd9086bdb30f7c9bc08a3fa621d9842e0d3f6f9291aeb4677e0547817c10b12 AS translator
ARG TARGETARCH
RUN set -eu; \
    case "$TARGETARCH" in amd64) arch=x86_64 ;; arm64) arch=aarch64 ;; *) exit 2 ;; esac; \
    cd /tmp; \
    for component in rustc rust-std; do \
        release="$component-1.85.1-$arch-unknown-linux-gnu"; \
        curl -fsSLO "https://static.rust-lang.org/dist/$release.tar.xz"; \
        curl -fsSLO "https://static.rust-lang.org/dist/$release.tar.xz.sha256"; \
        sha256sum -c "$release.tar.xz.sha256"; \
        tar -xJf "$release.tar.xz"; \
        "$release/install.sh" --prefix=/usr/local --disable-ldconfig; \
        rm -r "$release" "$release.tar.xz" "$release.tar.xz.sha256"; \
    done; \
    rustc --version
COPY --from=typescript_tools /usr/local/bin/node /usr/local/bin/node
COPY --from=typescript_tools /usr/local/lib/node_modules/ /usr/local/lib/node_modules/
RUN ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
    ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx && \
    ln -sf ../lib/node_modules/ts-node/dist/bin.js /usr/local/bin/ts-node && \
    ln -sf ../lib/node_modules/typescript/bin/tsc /usr/local/bin/tsc && \
    ln -sf ../lib/node_modules/tsx/dist/cli.mjs /usr/local/bin/tsx
COPY requirements-translator.txt /opt/requirements-translator.txt
RUN pip install --no-cache-dir -r /opt/requirements-translator.txt
ENV npm_config_offline=true
