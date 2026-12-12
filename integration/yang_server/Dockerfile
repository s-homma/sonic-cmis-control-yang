FROM debian:trixie-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates cmake curl git libcrypt-dev libcurl4-openssl-dev \
    libffi-dev libpam0g-dev libpcre2-dev libssh-dev libssl-dev ninja-build \
    openssh-client pkg-config python3-dev python3-venv && rm -rf /var/lib/apt/lists/*

RUN <<'BUILD_HELPER'
cat > /usr/local/bin/build-cmis-dependency <<'BUILD'
#!/bin/sh
set -eu
repo=$1
tag=$2
mkdir /tmp/build-src
curl -fsSL --retry 5 --retry-all-errors --connect-timeout 10 \
    "https://codeload.github.com/$repo/tar.gz/refs/tags/$tag" -o /tmp/dependency.tar.gz
tar -xzf /tmp/dependency.tar.gz --strip-components=1 -C /tmp/build-src
cmake -S /tmp/build-src -B /tmp/build-src/build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build /tmp/build-src/build --parallel 3
cmake --install /tmp/build-src/build
ldconfig
rm -rf /tmp/build-src /tmp/dependency.tar.gz
BUILD
chmod +x /usr/local/bin/build-cmis-dependency
BUILD_HELPER
RUN build-cmis-dependency CESNET/libyang v4.2.2
RUN build-cmis-dependency sysrepo/sysrepo v4.2.10
RUN build-cmis-dependency CESNET/libnetconf2 v4.1.2
RUN build-cmis-dependency CESNET/netopeer2 v2.7.0

ENV PATH=/opt/cmis-env/bin:$PATH
RUN python3 -m venv /opt/cmis-env && \
    pip install --no-cache-dir 'pyang==2.7.1' 'ncclient==0.7.0' 'libyang==4.0.0' && \
    pip install --no-cache-dir --no-deps \
      'sysrepo @ https://codeload.github.com/sysrepo/sysrepo-python/tar.gz/d5c775e3166540c4981b98057f96d01b8f8c6d47'

ARG YANG_MODELS=96d24d44daa1dc61760b5f352487c1bd5d90a6f1
ENV YANG_DEPS=/yang-deps
RUN mkdir /yang-deps && \
    curl -fsSL "https://raw.githubusercontent.com/YangModels/yang/$YANG_MODELS/standard/ietf/RFC/ietf-interfaces@2018-02-20.yang" \
      -o /yang-deps/ietf-interfaces@2018-02-20.yang && \
    curl -fsSL "https://raw.githubusercontent.com/YangModels/yang/$YANG_MODELS/standard/iana/iana-if-type@2021-06-21.yang" \
      -o /yang-deps/iana-if-type@2021-06-21.yang

WORKDIR /workspace
