ARG CMIS_BASE_IMAGE=cmis-level2-poc:pi
FROM ${CMIS_BASE_IMAGE}

RUN apt-get update && apt-get install -y --no-install-recommends \
    autoconf automake libtool swig libboost-dev libhiredis-dev libzmq3-dev uuid-dev libboost-serialization-dev \
    libnl-3-dev libnl-genl-3-dev libnl-route-3-dev libnl-nf-3-dev \
    nlohmann-json3-dev libgtest-dev libgmock-dev redis-server \
    python3-yaml python3-natsort python3-click python3-redis iproute2 \
    && rm -rf /var/lib/apt/lists/*

ARG SWSS_SHA=8a2e71b6523faeae6b0107fe54c22793b0509067
RUN set -eu; mkdir /tmp/swss; \
    curl -fsSL --retry 4 "https://codeload.github.com/sonic-net/sonic-swss-common/tar.gz/$SWSS_SHA" -o /tmp/swss.tar.gz; \
    tar -xzf /tmp/swss.tar.gz --strip-components=1 -C /tmp/swss; \
    cd /tmp/swss; ./autogen.sh; \
    PATH=/usr/bin:/bin ./configure --disable-python2 --disable-yangmodules; \
    make common/cfg_schema.h; \
    make -j3 CXXFLAGS=-O0 common/libswsscommon.la pyext/py3/_swsscommon.la; \
    ./libtool --mode=install install -c common/libswsscommon.la /usr/local/lib/libswsscommon.la; \
    pkg="$(python3 -c 'import sysconfig; print(sysconfig.get_path("platlib"))')/swsscommon"; \
    install -d "$pkg"; \
    install -m 644 pyext/py3/swsscommon.py pyext/py3/__init__.py "$pkg"; \
    install -m 755 pyext/py3/.libs/_swsscommon.so "$pkg"; ldconfig; \
    install -D common/database_config.json /usr/share/cmis-sonic/database_config.json; \
    rm -rf /tmp/swss /tmp/swss.tar.gz

RUN pip install --no-cache-dir 'natsort==8.4.0' 'PyYAML==6.0.2' 'redis==5.2.1'

RUN set -eu; mkdir -p /usr/share/swss; \
    curl -fsSL --retry 4 "https://codeload.github.com/sonic-net/sonic-swss-common/tar.gz/$SWSS_SHA" -o /tmp/swss-data.tar.gz; \
    tar -xzf /tmp/swss-data.tar.gz -C /usr/share/swss --strip-components=2 --wildcards '*/common/*.lua'; \
    rm /tmp/swss-data.tar.gz

RUN curl -fsSL --retry 3 https://raw.githubusercontent.com/sonic-net/sonic-buildimage/b67580123d8af1b24b1ea4bf7fa5a464104316e2/src/sonic-yang-models/yang-models/sonic-port.yang \
    -o /usr/share/cmis-sonic/sonic-port.yang
