// SPDX-License-Identifier: Apache-2.0
package translib

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

)

const cmisRPCPrefix = "/ietf-cmis-control-rpc:"

var cmisDataPath = regexp.MustCompile(`^/ietf-interfaces:interfaces/interface(?:\[name=(Ethernet[0-9]+)\]|=(Ethernet[0-9]+))/ietf-cmis-control:cmis-control(?:/([a-z-]+)(?:\[page-num=([0-9]+)\]|=([0-9]+))?)?$`)

type CmisBridgeError struct {
	Status int
	Reason string
}

func (err CmisBridgeError) Error() string { return "CMIS " + err.Reason }

func IsCmisPocAction(path string) bool {
	return path == cmisRPCPrefix+"cmis-read" || path == cmisRPCPrefix+"cmis-write"
}

func IsCmisPocData(path string) bool {
	return cmisDataPath.MatchString(path)
}

func cmisPocAction(req ActionRequest) (ActionResponse, error) {
	if !req.AuthEnabled {
		return ActionResponse{ErrSrc: ProtoErr}, CmisBridgeError{http.StatusUnauthorized, "requires authentication"}
	}
	if req.User.Name != "cmis-operator" {
		return ActionResponse{ErrSrc: ProtoErr}, CmisBridgeError{http.StatusForbidden, "requires an operation user"}
	}
	var envelope map[string]json.RawMessage
	if len(req.Payload) > 4096 || json.Unmarshal(req.Payload, &envelope) != nil || len(envelope) != 1 {
		return ActionResponse{ErrSrc: ProtoErr}, fmt.Errorf("CMIS invalid RPC input")
	}
	input := envelope["ietf-cmis-control-rpc:input"]
	if input == nil {
		input = envelope["input"]
	}
	if input == nil {
		return ActionResponse{ErrSrc: ProtoErr}, fmt.Errorf("CMIS missing RPC input")
	}
	result, _, err := callCmisBridge(req.User.Name, strings.TrimPrefix(req.Path, cmisRPCPrefix), input)
	if err != nil {
		return ActionResponse{ErrSrc: AppErr}, err
	}
	payload, err := json.Marshal(map[string]json.RawMessage{"ietf-cmis-control-rpc:output": result})
	return ActionResponse{Payload: payload}, err
}

// CmisPocData handles only the Revision 04 augment subtree in the PoC.
func CmisPocData(user, method, path, content string, payload []byte) (int, []byte, error) {
	if user == "" {
		return http.StatusUnauthorized, nil, fmt.Errorf("CMIS requires authentication")
	}
	match := cmisDataPath.FindStringSubmatch(path)
	if match == nil {
		return http.StatusBadRequest, nil, fmt.Errorf("invalid CMIS data path")
	}
	name, leaf := match[1]+match[2], match[3]
	var page interface{}
	if key := match[4] + match[5]; key != "" {
		value, err := strconv.ParseUint(key, 10, 8)
		if err != nil {
			return http.StatusBadRequest, nil, fmt.Errorf("invalid CMIS page")
		}
		page = value
	}
	if method == "HEAD" {
		method = "GET"
	}
	var body json.RawMessage
	if len(payload) != 0 {
		if len(payload) > 4096 || !json.Valid(payload) {
			return http.StatusBadRequest, nil, fmt.Errorf("invalid CMIS payload")
		}
		body = payload
	}
	input := map[string]interface{}{
		"interface-name": name, "method": method, "leaf": leaf,
		"page": page, "content": content, "payload": body,
	}
	result, status, err := callCmisBridge(user, "data", input)
	if err != nil {
		return status, nil, err
	}
	if method == "GET" {
		return http.StatusOK, result, nil
	}
	return status, nil, nil
}

func callCmisBridge(user, operation string, input interface{}) (json.RawMessage, int, error) {
	fail := func(status int, reason string) (json.RawMessage, int, error) {
		return nil, status, CmisBridgeError{status, reason}
	}
	path := os.Getenv("CMIS_POC_RPC_SOCKET")
	if path == "" {
		return fail(http.StatusServiceUnavailable, "bridge unavailable")
	}
	deadline := time.Now().Add(1500 * time.Millisecond)
	conn, err := net.DialTimeout("unix", path, time.Until(deadline))
	if err != nil {
		return fail(http.StatusServiceUnavailable, "bridge unavailable")
	}
	defer conn.Close()
	if conn.SetDeadline(deadline) != nil {
		return fail(http.StatusServiceUnavailable, "bridge deadline")
	}
	request := map[string]interface{}{
		"user": user, "operation": operation,
		"deadline_ms": deadline.UnixMilli(), "input": input,
	}
	if json.NewEncoder(conn).Encode(request) != nil {
		return fail(http.StatusBadGateway, "bridge request failed")
	}
	line, err := bufio.NewReader(io.LimitReader(conn, 8192)).ReadBytes('\n')
	if err != nil {
		return fail(http.StatusBadGateway, "bridge response failed")
	}
	var result struct {
		Output json.RawMessage `json:"output"`
		Error string `json:"error"`
		Status int `json:"status"`
	}
	if json.Unmarshal(line, &result) != nil {
		return fail(http.StatusBadGateway, "invalid bridge response")
	}
	switch result.Error {
	case "":
		if result.Output == nil || (result.Status != 0 && result.Status != http.StatusOK && result.Status != http.StatusCreated && result.Status != http.StatusNoContent) {
			return fail(http.StatusBadGateway, "invalid bridge success response")
		}
		return result.Output, result.Status, nil
	case "FORBIDDEN", "NOT_CMIS":
		return fail(http.StatusForbidden, result.Error)
	case "UNKNOWN_INTERFACE", "NOT_FOUND":
		return fail(http.StatusNotFound, result.Error)
	case "INVALID_RANGE", "UNSUPPORTED_ADDRESS":
		return fail(http.StatusBadRequest, result.Error)
	case "REVOKED", "STALE_MODULE":
		return fail(http.StatusConflict, result.Error)
	case "TIMEOUT", "RATE_LIMIT":
		return fail(http.StatusServiceUnavailable, result.Error)
	default:
		return fail(http.StatusBadGateway, result.Error)
	}
}
