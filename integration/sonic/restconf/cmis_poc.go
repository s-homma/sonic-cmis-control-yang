// SPDX-License-Identifier: Apache-2.0
package translib

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const cmisRPCPrefix = "/ietf-cmis-control-rpc:"
const cmisControlPath = `^/ietf-interfaces:interfaces/interface(?:\[name=(Ethernet[0-9]+)\]|=(Ethernet[0-9]+))/ietf-cmis-control:cmis-control`

var cmisDataPath = regexp.MustCompile(cmisControlPath + `(?:/([a-z-]+)(?:\[page-num=([0-9]+)\]|=([0-9]+))?)?$`)
var cmisRegisterPath = regexp.MustCompile(cmisControlPath + `/cmis-page(?:\[page-num=([0-9]+)\]\[bank=([0-9]+)\]|=([0-9]+),([0-9]+))(/value(?:\[offset=([0-9]+)\]|=([0-9]+))(/value-data)?)?$`)

type CmisBridgeError struct {
	Status int
	Reason string
}

func (err CmisBridgeError) Error() string { return "CMIS " + err.Reason }

func IsCmisPocAction(path string) bool {
	return path == cmisRPCPrefix+"cmis-read" || path == cmisRPCPrefix+"cmis-write"
}

func IsCmisPocData(path string) bool {
	return cmisDataPath.MatchString(path) || IsCmisPocRegister(path)
}

func IsCmisPocRegister(path string) bool {
	return cmisRegisterPath.MatchString(path)
}

func cmisPocAction(req ActionRequest) (ActionResponse, error) {
	return CmisPocAction(context.Background(), req)
}

func CmisPocAction(ctx context.Context, req ActionRequest) (ActionResponse, error) {
	if !req.AuthEnabled {
		return ActionResponse{ErrSrc: ProtoErr}, CmisBridgeError{http.StatusUnauthorized, "requires authentication"}
	}
	if req.User.Name != "cmis-operator" {
		return ActionResponse{ErrSrc: ProtoErr}, CmisBridgeError{http.StatusForbidden, "requires an operation user"}
	}
	input, ok := cmisRPCInput(req.Payload)
	if !ok {
		return ActionResponse{ErrSrc: ProtoErr}, fmt.Errorf("CMIS invalid RPC input")
	}
	result, _, err := callCmisBridge(ctx, req.User.Name, strings.TrimPrefix(req.Path, cmisRPCPrefix), input, false)
	if err != nil {
		return ActionResponse{ErrSrc: AppErr}, err
	}
	payload, err := json.Marshal(map[string]json.RawMessage{"ietf-cmis-control-rpc:output": result})
	return ActionResponse{Payload: payload}, err
}

func cmisRPCInput(payload []byte) (json.RawMessage, bool) {
	if len(payload) > 4096 {
		return nil, false
	}
	decoder := json.NewDecoder(bytes.NewReader(payload))
	open, err := decoder.Token()
	if err != nil || open != json.Delim('{') {
		return nil, false
	}
	name, err := decoder.Token()
	if err != nil || (name != "ietf-cmis-control-rpc:input" && name != "input") {
		return nil, false
	}
	var input json.RawMessage
	if decoder.Decode(&input) != nil {
		return nil, false
	}
	closed, err := decoder.Token()
	if err != nil || closed != json.Delim('}') {
		return nil, false
	}
	_, err = decoder.Token()
	return input, err == io.EOF
}

// CmisPocData handles only the Revision 04 augment subtree in the PoC.
func CmisPocData(ctx context.Context, user, method, path, content string, payload []byte) (int, []byte, error) {
	if user == "" {
		return http.StatusUnauthorized, nil, fmt.Errorf("CMIS requires authentication")
	}
	register := cmisRegisterPath.FindStringSubmatch(path)
	if register != nil {
		return cmisPocRegister(ctx, user, method, content, payload, register)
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
	management := user == "cmis-admin" && (method == "PUT" || method == "PATCH" || method == "DELETE")
	result, status, err := callCmisBridge(ctx, user, "data", input, management)
	if err != nil {
		return status, nil, err
	}
	if method == "GET" {
		return http.StatusOK, result, nil
	}
	return status, nil, nil
}

func cmisPocRegister(ctx context.Context, user, method, content string, payload []byte, match []string) (int, []byte, error) {
	page, pageErr := strconv.ParseUint(match[3]+match[5], 10, 8)
	bank, bankErr := strconv.ParseUint(match[4]+match[6], 10, 8)
	if pageErr != nil || bankErr != nil || len(payload) > 4096 || (len(payload) > 0 && !json.Valid(payload)) {
		return http.StatusBadRequest, nil, fmt.Errorf("invalid CMIS register request")
	}
	part, offset := "cmis-page", uint64(128)
	if match[7] != "" {
		part = "value"
		parsed, err := strconv.ParseUint(match[8]+match[9], 10, 8)
		if err != nil {
			return http.StatusBadRequest, nil, fmt.Errorf("invalid CMIS register offset")
		}
		offset = parsed
		if match[10] != "" {
			part = "value-data"
		}
	}
	if method == "HEAD" {
		method = "GET"
	}
	management := user == "cmis-operator" && (method == "PUT" || method == "PATCH" || method == "DELETE")
	input := map[string]interface{}{
		"interface-name": match[1] + match[2], "method": method, "part": part,
		"page": page, "bank": bank, "offset": offset, "content": content, "payload": json.RawMessage(payload),
	}
	body, status, err := callCmisBridge(ctx, user, "register", input, management)
	return status, body, err
}

func callCmisBridge(ctx context.Context, user, operation string, input interface{}, management bool) (json.RawMessage, int, error) {
	fail := func(status int, reason string) (json.RawMessage, int, error) {
		return nil, status, CmisBridgeError{status, reason}
	}
	path := os.Getenv("CMIS_POC_RPC_SOCKET")
	if management {
		if reserved := os.Getenv("CMIS_POC_MANAGEMENT_SOCKET"); reserved != "" {
			path = reserved
		}
	}
	if path == "" {
		return fail(http.StatusServiceUnavailable, "bridge unavailable")
	}
	budget := 1500 * time.Millisecond
	if operation == "data" || operation == "register" {
		budget = 4 * time.Second
	}
	ctx, cancel := context.WithTimeout(ctx, budget)
	defer cancel()
	deadline, _ := ctx.Deadline()
	dialer := net.Dialer{}
	conn, err := dialer.DialContext(ctx, "unix", path)
	if err != nil {
		return fail(http.StatusServiceUnavailable, "bridge unavailable")
	}
	defer conn.Close()
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()
	if !verifyCmisBridgePeer(conn.(*net.UnixConn)) {
		return fail(http.StatusBadGateway, "bridge peer identity mismatch")
	}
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
	if err != nil || ctx.Err() != nil {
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

func verifyCmisBridgePeer(conn *net.UnixConn) bool {
	expected := uint32(os.Geteuid())
	if configured := os.Getenv("CMIS_POC_BRIDGE_UID"); configured != "" {
		uid, err := strconv.ParseUint(configured, 10, 32)
		if err != nil {
			return false
		}
		expected = uint32(uid)
	}
	raw, err := conn.SyscallConn()
	if err != nil {
		return false
	}
	matches := false
	err = raw.Control(func(fd uintptr) {
		peer, queryErr := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
		matches = queryErr == nil && peer.Uid == expected
	})
	return err == nil && matches
}
