# Level 2 standalone NETCONF path

Netopeer2 provides NETCONF over SSH and NACM. The Sysrepo subscriber uses the same mock service to handle state, policies, and RPCs. This setup runs independently of a SONiC RESTCONF deployment.

## Schemas and dependencies

1. Extract the modules from the freely available IETF draft. `python3 scripts/extract_yang.py` retrieves Revision 04. For offline use, pass a local copy with `--draft /path/to/draft.txt`. Use `--sha256` to verify the file against a known digest. The script records the source URL and hash in `yang/cmis-source.json`.
2. Put `ietf-interfaces@2018-02-20.yang`, `iana-if-type@2021-06-21.yang`, and their imports in a dependency directory. Record their sources and revisions.
3. Prepare a new, isolated Sysrepo datastore with compatible versions of libyang, Sysrepo, Netopeer2, the Sysrepo Python bindings, and pyang. The bindings must provide `subscribe_module_change_unsafe`, `get_netconf_id`, `get_user`, and RPC `extra_info`. Set up SSH for Netopeer2 and configure the users `cmis-admin` and `cmis-operator` with their public keys.
4. Run `YANG_DEPS=/path/to/deps scripts/install_level2_models.sh` to validate the schemas with pyang, register the models, and initialize the test interfaces and NACM. Initialization replaces the demo running and startup datastores. Use a new datastore.
5. Start `PYTHONPATH=src python3 -m integration.yang_server.adapter` and wait for the log to confirm subscription readiness before starting Netopeer2. The subscriber refuses to start if the existing running datastore contains write-list entries.

[Sysrepo Python bindings](https://github.com/sysrepo/sysrepo-python) · [Netopeer2 setup](https://github.com/CESNET/netopeer2)

## Isolated execution

Run these commands from the repository root on ARM64 Linux, such as a Raspberry Pi 5. Prefix them with sudo if access to the Docker socket requires it. The container generates its own test SSH keys and the client connects over loopback.

```sh
docker build -t cmis-level2-poc:pi -f integration/yang_server/Dockerfile integration/yang_server
docker run --rm --network none -v "$PWD:/workspace:ro" cmis-level2-poc:pi \
  /workspace/integration/yang_server/container-demo.sh
```

To test configuration abort and restore failures, run the same container command with `container-demo.sh --failures` in a separate container. A test-only Sysrepo subscriber triggers one abort after configuration preparation and one failure while restoring bank 1. The client checks the running configuration, both banks, external write permissions, and successful restoration on retry over NETCONF.

`compose.level2.yaml` takes a server image with the dependencies and SSH authentication configured through `LEVEL2_SERVER_IMAGE`. Set `LEVEL2_CLIENT_IMAGE` to a client image that runs as root and has ncclient installed. Set both images by digest and configure `LEVEL2_YANG_DEPS` and `LEVEL2_CLIENT_SSH`. Put both private keys and a `known_hosts` entry for `[netconf]:830` in the client SSH directory. The Compose setup exposes no host ports.

```sh
docker compose -f compose.level2.yaml up -d netconf
docker compose -f compose.level2.yaml logs netconf
docker compose -f compose.level2.yaml run --rm client
docker compose -f compose.level2.yaml down
```

The external client runs five scenarios covering configuration and RPCs. An adapter test calls the same service to verify that normal host writes are suppressed and later resume. Record the server version, schema validation results, and the server and client exit results.

## Local tests

```sh
PYTHONPATH=src python3 -m unittest discover -s tests/unit -v
PYTHONPATH=src python3 -m unittest discover -s tests/integration -v
```

The integration suite uses simulated authenticated subscriber notifications to verify configuration commit and abort, restore failures, multiport aborts, module replacement, Base64, and RPC results.
