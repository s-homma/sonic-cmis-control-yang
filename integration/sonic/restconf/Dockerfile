# Build only Management Framework and translib against the isolated ARM64 SONiC packages.
FROM cmis-level2-poc:pi

RUN apt-get update && apt-get install -y --no-install-recommends \
    default-jre-headless wget patch openssh-server redis-server rsync \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL --retry 3 https://dl.google.com/go/go1.25.9.linux-arm64.tar.gz -o /tmp/go.tar.gz \
    && tar -xzf /tmp/go.tar.gz -C /usr/local && rm /tmp/go.tar.gz
ENV PATH=/usr/local/go/bin:$PATH
ENV GOTOOLCHAIN=local
RUN pip install --no-cache-dir 'redis==5.2.1' 'PyYAML==6.0.2' 'mmh3==5.2.0' 'Jinja2==3.1.6'

ARG COMMON_SHA=0d663291805a3ce776ece27087ab0b9a7208aca4
ARG FRAMEWORK_SHA=e931a063c170e3e8beef3b9a310f53148d3e69db
RUN set -eu; for name in sonic-mgmt-common sonic-mgmt-framework; do \
    if [ "$name" = sonic-mgmt-common ]; then sha=$COMMON_SHA; else sha=$FRAMEWORK_SHA; fi; \
    mkdir -p "/build/$name"; \
    curl -fsSL --retry 3 "https://codeload.github.com/sonic-net/$name/tar.gz/$sha" -o /tmp/source.tar.gz; \
    tar -xzf /tmp/source.tar.gz --strip-components=1 -C "/build/$name"; \
    rm /tmp/source.tar.gz; \
    done

COPY yang/ /cmis/yang/
COPY integration/sonic/patches/ /cmis/patches/
COPY integration/sonic/restconf/cmis_poc.go /cmis/cmis_poc.go
RUN cd /build/sonic-mgmt-common && patch -p1 < /cmis/patches/0002-mgmt-common-cmis-action.patch \
    && install -m 644 /cmis/cmis_poc.go translib/cmis_poc.go \
    && install -m 644 /cmis/yang/*@2026-07-12.yang /cmis/yang/cmis-control-poc-deviations.yang models/yang/ \
    && ln -s common/ietf-interfaces.yang models/yang/ietf-interfaces.yang \
    && gofmt -w translib/cmis_poc.go translib/translib.go \
    && cd /build/sonic-mgmt-framework \
    && patch -p1 < /cmis/patches/0003-mgmt-framework-cmis-auth.patch \
    && gofmt -w rest/server/handler.go rest/server/context.go rest/server/pamAuth.go

WORKDIR /build/sonic-mgmt-framework
RUN git init -q /build/sonic-mgmt-common && git init -q /build/sonic-mgmt-framework
RUN set -eu; mkdir /tmp/libyang3; \
    curl -fsSL --retry 3 https://codeload.github.com/CESNET/libyang/tar.gz/refs/tags/v3.12.2 -o /tmp/yang3.tar.gz; \
    tar -xzf /tmp/yang3.tar.gz --strip-components=1 -C /tmp/libyang3; \
    curl -fsSL --retry 3 https://raw.githubusercontent.com/sonic-net/sonic-buildimage/b67580123d8af1b24b1ea4bf7fa5a464104316e2/src/libyang3/patch/0001-pr2362-lyd_validate_noextdeps.patch -o /tmp/yang3.patch; \
    patch -d /tmp/libyang3 -p1 < /tmp/yang3.patch; \
    cmake -S /tmp/libyang3 -B /tmp/libyang3/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX=/opt/sonic-libyang -DCMAKE_INSTALL_LIBDIR=lib; \
    cmake --build /tmp/libyang3/build --parallel 3; cmake --install /tmp/libyang3/build; \
    rm -rf /tmp/libyang3 /tmp/yang3.tar.gz /tmp/yang3.patch
ENV CGO_CFLAGS=-I/opt/sonic-libyang/include
ENV CGO_LDFLAGS="-L/opt/sonic-libyang/lib -Wl,-rpath,/opt/sonic-libyang/lib"
RUN --mount=type=cache,target=/root/.cache/go-build --mount=type=cache,target=/tmp/go/pkg/mod GOMAXPROCS=3 make rest-server
