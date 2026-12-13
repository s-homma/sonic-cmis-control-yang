// SPDX-License-Identifier: Apache-2.0
package translib

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"testing"
)

func TestCmisPaths(t *testing.T) {
	for _, path := range []string{
		"/ietf-interfaces:interfaces/interface[name=Ethernet0]/ietf-cmis-control:cmis-control",
		"/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control/remote-read-allowed-pages=176",
	} {
		if !IsCmisPocData(path) {
			t.Fatalf("expected CMIS path match: %s", path)
		}
	}
	if IsCmisPocData("/ietf-interfaces:interfaces/interface=Ethernet0") {
		t.Fatal("captured parent interface subtree")
	}
}

func TestCmisRegisterPaths(t *testing.T) {
	for _, path := range []string{
		"/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control/cmis-page=176,1/value=128/value-data",
		"/ietf-interfaces:interfaces/interface[name=Ethernet0]/ietf-cmis-control:cmis-control/cmis-page[page-num=176][bank=1]/value[offset=128]",
		"/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control/cmis-page=176,1",
	} {
		if !IsCmisPocData(path) || !IsCmisPocRegister(path) {
			t.Fatalf("expected a CMIS register path: %s", path)
		}
	}
	if IsCmisPocRegister("/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control/default-policy") {
		t.Fatal("classified a policy edit as an operator register edit")
	}
}

func TestCmisRPCInputRejectsDuplicateEnvelope(t *testing.T) {
	if _, ok := cmisRPCInput([]byte(`{"input":{}}`)); !ok {
		t.Fatal("valid input was rejected")
	}
	for _, body := range []string{
		`{"input":{},"input":{}}`, `{"input":{}, "ietf-cmis-control-rpc:input":{}}`,
		`{"input":{}}{}`, `[]`,
	} {
		if _, ok := cmisRPCInput([]byte(body)); ok {
			t.Fatalf("accepted invalid body %s", body)
		}
	}
}

func TestCmisManagementUsesReservedSocket(t *testing.T) {
	directory := t.TempDir()
	start := func(name string) string {
		t.Helper()
		path := filepath.Join(directory, name+".sock")
		server, err := net.Listen("unix", path)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { server.Close() })
		go func() {
			conn, err := server.Accept()
			if err != nil {
				return
			}
			defer conn.Close()
			var request json.RawMessage
			if json.NewDecoder(conn).Decode(&request) == nil {
				json.NewEncoder(conn).Encode(map[string]interface{}{
					"output": map[string]string{"listener": name}, "status": 200,
				})
			}
		}()
		return path
	}
	t.Setenv("CMIS_POC_RPC_SOCKET", start("ordinary"))
	t.Setenv("CMIS_POC_MANAGEMENT_SOCKET", start("management"))
	t.Setenv("CMIS_POC_BRIDGE_UID", strconv.Itoa(os.Geteuid()))
	path := "/ietf-interfaces:interfaces/interface=Ethernet0/ietf-cmis-control:cmis-control"
	status, _, err := CmisPocData(context.Background(), "cmis-admin", "DELETE", path+"/default-policy", "", nil)
	if status != http.StatusOK || err != nil {
		t.Fatalf("Configuration request: status %d, error %v", status, err)
	}
	status, output, err := CmisPocData(context.Background(), "cmis-admin", "GET", path, "", nil)
	if status != http.StatusOK || err != nil || string(output) != `{"listener":"ordinary"}` {
		t.Fatalf("Read request: status %d, output %s, error %v", status, output, err)
	}
}

func TestCmisConfigBridge(t *testing.T) {
	if os.Getenv("CMIS_POC_RPC_SOCKET") == "" {
		t.Skip("requires isolated CMIS bridge and CONFIG_DB")
	}
	uri := "/ietf-interfaces:interfaces/interface[name=Ethernet0]/ietf-cmis-control:cmis-control"
	page := uri + "/remote-read-allowed-pages[page-num=176]"
	t.Run("reject unexpected bridge uid", func(t *testing.T) {
		t.Setenv("CMIS_POC_BRIDGE_UID", strconv.Itoa(os.Geteuid()+1))
		status, _, err := CmisPocData(context.Background(), "cmis-admin", "GET", uri, "", nil)
		if status != http.StatusBadGateway || err == nil {
			t.Fatalf("unexpected bridge identity was not rejected: %d %v", status, err)
		}
	})
	data := func(user, method, path, payload string, expected int) []byte {
		t.Helper()
		status, body, err := CmisPocData(context.Background(), user, method, path, "", []byte(payload))
		if status != expected || (err != nil) != (expected >= 400) {
			t.Fatalf("%s %s: status %d, body %s, error %v", method, path, status, body, err)
		}
		return body
	}
	read := ActionRequest{
		Path: "/ietf-cmis-control-rpc:cmis-read", AuthEnabled: true,
		User: UserRoles{Name: "cmis-operator"},
		Payload: []byte(`{"ietf-cmis-control-rpc:input":{"interface-name":"Ethernet0","page":176,"bank":1,"offset":128,"size":4}}`),
	}
	data("", "GET", uri, "", http.StatusUnauthorized)
	data("cmis-admin", "PUT", uri+"/default-policy", `{"ietf-cmis-control:default-policy":"disabled"}`, http.StatusNoContent)
	if _, err := cmisPocAction(read); err == nil {
		t.Fatal("disabled policy allowed the RPC")
	}
	payload := `{"ietf-cmis-control:remote-read-allowed-pages":[{"page-num":176}]}`
	data("cmis-operator", "PUT", page, payload, http.StatusForbidden)
	data("cmis-admin", "PUT", page, payload, http.StatusCreated)
	data("cmis-admin", "PUT", page, payload, http.StatusNoContent)
	response, err := cmisPocAction(read)
	if err != nil || string(response.Payload) != `{"ietf-cmis-control-rpc:output":{"data":"AAEAKw=="}}` {
		t.Fatalf("unexpected bank 1 response: %s, %v", response.Payload, err)
	}
	status := data("cmis-operator", "GET", uri, "", http.StatusOK)
	var tree map[string]map[string]interface{}
	if json.Unmarshal(status, &tree) != nil || tree["ietf-cmis-control:cmis-control"]["cmis-enabled"] != true {
		t.Fatalf("unexpected operational subtree: %s", status)
	}
	data("cmis-admin", "DELETE", page, "", http.StatusNoContent)
	data("cmis-admin", "DELETE", page, "", http.StatusNotFound)
	if _, err := cmisPocAction(read); err == nil {
		t.Fatal("removed read allowlist still allowed the RPC")
	}
	data("cmis-admin", "DELETE", uri+"/default-policy", "", http.StatusNoContent)
}
