PYTHON ?= python3
DOCKER ?= docker
SONIC_DEPS ?= $(CURDIR)/build/sonic-deps
PLATFORM_COMMON ?= $(SONIC_DEPS)/platform-common
SONIC_PY_COMMON ?= $(SONIC_DEPS)/buildimage/src/sonic-py-common
SONIC_XCVRD ?= $(SONIC_DEPS)/platform-daemons/sonic-xcvrd
NETCONF_IMAGE ?= cmis-sonic-coexistence:pi
RESTCONF_IMAGE ?= cmis-sonic-restconf:pi
RESTCONF_COEX_IMAGE ?= cmis-sonic-compat-restconf:pi
BENCHMARK_ARGS ?= --slots 8 --clients 4 --rate 10 --output benchmark.jsonl

.DEFAULT_GOAL := test

.PHONY: test dependencies build demo-handover demo-netconf demo-restconf test-failures benchmark
test:
	PYTHONPATH="src:.:$(PLATFORM_COMMON):$(SONIC_PY_COMMON):$$PYTHONPATH" $(PYTHON) -m unittest discover -s tests/unit -v
	PYTHONPATH="src:.:$(PLATFORM_COMMON):$(SONIC_PY_COMMON):$$PYTHONPATH" $(PYTHON) -m unittest discover -s tests/integration -v

dependencies:
	mkdir -p "$(dir $(SONIC_DEPS))"
	scripts/fetch_sonic_platform.sh "$(SONIC_DEPS)" --with-xcvrd

build:
	$(DOCKER) build -t cmis-level2-poc:pi integration/yang_server
	$(DOCKER) build -t "$(NETCONF_IMAGE)" integration/sonic/coexistence
	$(DOCKER) build -t "$(RESTCONF_IMAGE)" -f integration/sonic/restconf/Dockerfile .
	$(DOCKER) build -t "$(RESTCONF_COEX_IMAGE)" --build-arg "CMIS_BASE_IMAGE=$(RESTCONF_IMAGE)" integration/sonic/coexistence

define run_demo
$(DOCKER) run --rm --network none \
	--mount "type=bind,source=$(CURDIR),target=/workspace,readonly" \
	--mount "type=bind,source=$(PLATFORM_COMMON),target=/sonic/platform-common,readonly" \
	--mount "type=bind,source=$(SONIC_PY_COMMON),target=/sonic/py-common,readonly" \
	--mount "type=bind,source=$(SONIC_XCVRD),target=/sonic/xcvrd,readonly" \
	-e CMIS_PLATFORM_COMMON=/sonic/platform-common -e CMIS_PY_COMMON=/sonic/py-common \
	-e CMIS_XCVRD=/sonic/xcvrd "$(1)" /workspace/integration/sonic/coexistence/run.sh "$(2)"
endef

demo-handover:
	$(call run_demo,$(NETCONF_IMAGE),--handover)

demo-netconf:
	$(call run_demo,$(NETCONF_IMAGE),--netconf-emulator)

demo-restconf:
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-emulator)

test-failures:
	$(call run_demo,$(NETCONF_IMAGE),--handover)
	$(call run_demo,$(NETCONF_IMAGE),--netconf-restart)
	$(call run_demo,$(NETCONF_IMAGE),--netconf-receive-limit)
	$(call run_demo,$(NETCONF_IMAGE),--netconf-frontend-restart)
	$(call run_demo,$(NETCONF_IMAGE),--netconf-tcp-disconnect)
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-restart)
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-frontend-restart)
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-https-disconnect)
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-host-restart)
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-host-loss)
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-topology-change)
	$(call run_demo,$(RESTCONF_COEX_IMAGE),--restconf-breakout-change)

benchmark:
	PYTHONPATH="src:.:$(PLATFORM_COMMON):$(SONIC_PY_COMMON):$$PYTHONPATH" $(PYTHON) -m integration.sonic.emulator_benchmark $(BENCHMARK_ARGS)
