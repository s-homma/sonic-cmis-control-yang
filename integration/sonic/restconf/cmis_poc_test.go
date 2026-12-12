// SPDX-License-Identifier: Apache-2.0
package translib

import (
	"encoding/json"
	"net/http"
	"os"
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

func TestCmisConfigBridge(t *testing.T) {
	if os.Getenv("CMIS_POC_RPC_SOCKET") == "" {
		t.Skip("requires isolated CMIS bridge and CONFIG_DB")
	}
	uri := "/ietf-interfaces:interfaces/interface[name=Ethernet0]/ietf-cmis-control:cmis-control"
	page := uri + "/remote-read-allowed-pages[page-num=176]"
	data := func(user, method, path, payload string, expected int) []byte {
		t.Helper()
		status, body, err := CmisPocData(user, method, path, "", []byte(payload))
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
