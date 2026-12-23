package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"
)

// startCapturingGateway starts a gateway from the given config text (the
// authorization key store is used) and replaces its logger with a
// capturing JSON logger, so tests can assert on log output. Level "debug"
// enables debug records; any other value captures at info level.
func startCapturingGateway(t *testing.T, cfgText, level string) (*gateway, string, *logCollector) {
	t.Helper()
	dir := writeAuthzKeys(t)
	gw, _, base := startGatewayWithConfig(t, dir, cfgText)
	var logs logCollector
	opts := &slog.HandlerOptions{Level: slog.LevelInfo}
	if level == "debug" {
		opts.Level = slog.LevelDebug
	}
	gw.log = slog.New(slog.NewJSONHandler(collectorWriter{&logs}, opts))
	return gw, base, &logs
}

// logRecords parses every captured log line as a JSON record; a test
// fails on the first invalid line, which proves the JSON structure.
func logRecords(t *testing.T, logs *logCollector) []map[string]any {
	t.Helper()
	logs.mu.Lock()
	lines := append([]string(nil), logs.lines...)
	logs.mu.Unlock()
	records := make([]map[string]any, 0, len(lines))
	for _, line := range lines {
		var rec map[string]any
		if err := json.Unmarshal([]byte(strings.TrimSuffix(line, "\n")), &rec); err != nil {
			t.Fatalf("invalid JSON log line %q: %v", line, err)
		}
		records = append(records, rec)
	}
	return records
}

// requestEntries returns the access log entries (msg "request") of the
// captured records.
func requestEntries(t *testing.T, logs *logCollector) []map[string]any {
	t.Helper()
	var out []map[string]any
	for _, rec := range logRecords(t, logs) {
		if rec["msg"] == "request" {
			out = append(out, rec)
		}
	}
	return out
}

// waitForRequestEntries waits until the captured log holds the expected
// number of access log entries. The server writes the entry when the
// request completes, which can be slightly after the client observed the
// response.
func waitForRequestEntries(t *testing.T, logs *logCollector, want int) []map[string]any {
	t.Helper()
	for i := 0; i < 400; i++ {
		entries := requestEntries(t, logs)
		if len(entries) >= want {
			return entries
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("access log entries = %d, want %d", len(requestEntries(t, logs)), want)
	return nil
}

// assertRequestIDField checks that the record carries a valid 32-character
// hexadecimal request ID.
func assertRequestIDField(t *testing.T, rec map[string]any) string {
	t.Helper()
	rid, ok := rec["request_id"].(string)
	if !ok || len(rid) != 32 {
		t.Fatalf("request_id = %v, want a 32-character hexadecimal ID", rec["request_id"])
	}
	return rid
}

// simpleRouteConfig builds a config text with one /llm route to the given
// upstream, the authorization key store and the given extra top-level
// fragments.
func simpleRouteConfig(upstream, extra string) string {
	return fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json",%s"routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]}`, extra, upstream)
}

// TestAccessLogSuccess verifies the single structured access log entry of
// a successful request: valid JSON, the required fields, the configured
// route prefix (not the full path), principal, outcome, status and
// timings, and the request ID in header and log.
func TestAccessLogSuccess(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	_, base, logs := startCapturingGateway(t, simpleRouteConfig(backend.URL, ""), "info")

	resp := getWithKeyOrFail(t, base, "/llm/v1/chat?token=q7secrettoken", authzLLMKey)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}

	entries := waitForRequestEntries(t, logs, 1)
	if len(entries) != 1 {
		t.Fatalf("access log entries = %d, want exactly one", len(entries))
	}
	e := entries[0]
	for _, field := range []string{"request_id", "method", "route", "outcome", "duration_ms", "status", "response_bytes", "upstream_duration_ms", "principal"} {
		if _, ok := e[field]; !ok {
			t.Errorf("access log entry missing field %q: %v", field, e)
		}
	}
	if e["method"] != http.MethodGet {
		t.Errorf("method = %v, want GET", e["method"])
	}
	if e["route"] != "/llm" {
		t.Errorf("route = %v, want the configured prefix /llm", e["route"])
	}
	if e["principal"] != "k-llm" {
		t.Errorf("principal = %v, want k-llm", e["principal"])
	}
	if e["outcome"] != outcomeSuccess {
		t.Errorf("outcome = %v, want %q", e["outcome"], outcomeSuccess)
	}
	if e["status"] != float64(http.StatusOK) {
		t.Errorf("status = %v, want 200", e["status"])
	}
	if rb, ok := e["response_bytes"].(float64); !ok || rb <= 0 {
		t.Errorf("response_bytes = %v, want a positive count", e["response_bytes"])
	}
	if _, ok := e["client_ip"]; ok {
		t.Error("client_ip must be omitted unless client IP logging is enabled")
	}
	if _, ok := e["queue_wait_ms"]; ok {
		t.Error("queue_wait_ms must be omitted for routes without a pool")
	}
	rid := assertRequestIDField(t, e)
	if got := resp.Header.Get(headerRequestID); got != rid {
		t.Errorf("response %s = %q, want the logged ID %q", headerRequestID, got, rid)
	}
}

// TestRequestIDConsistencyWithUpstream verifies that the request ID in
// the response header, the access log and the upstream header are the
// same value.
func TestRequestIDConsistencyWithUpstream(t *testing.T) {
	backend, ctxLog := contextBackend(t)
	_, base, logs := startCapturingGateway(t, simpleRouteConfig(backend.URL, ""), "info")

	resp := getWithKeyOrFail(t, base, "/llm/x", authzLLMKey)
	defer resp.Body.Close()

	headerID := resp.Header.Get(headerRequestID)
	if len(headerID) != 32 {
		t.Fatalf("response %s = %q, want a 32-character ID", headerRequestID, headerID)
	}
	snapshot := ctxLog.snapshot()
	if len(snapshot) != 1 {
		t.Fatalf("upstream requests = %d, want 1", len(snapshot))
	}
	if snapshot[0].requestID != headerID {
		t.Errorf("upstream %s = %q, want the response ID %q", headerRequestID, snapshot[0].requestID, headerID)
	}
	entries := waitForRequestEntries(t, logs, 1)
	if len(entries) != 1 {
		t.Fatalf("access log entries = %d, want 1", len(entries))
	}
	if rid := assertRequestIDField(t, entries[0]); rid != headerID {
		t.Errorf("log request_id = %q, want the response ID %q", rid, headerID)
	}
}

// TestRequestIDOnRejectedRequests verifies that every rejection path
// returns a server-generated request ID in the response header and logs
// it with the matching outcome.
func TestRequestIDOnRejectedRequests(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	cfg := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"max_body_bytes":100},"routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]}`, backend.URL)
	gw, base, logs := startCapturingGateway(t, cfg, "info")

	cases := []struct {
		name      string
		status    int
		outcome   string
		doRequest func() *http.Response
	}{
		{
			name:    "auth error",
			status:  http.StatusUnauthorized,
			outcome: outcomeAuthError,
			doRequest: func() *http.Response {
				return getWithKeyOrFail(t, base, "/llm/x", "gw-wrong-key-not-in-store")
			},
		},
		{
			name:    "authz error",
			status:  http.StatusForbidden,
			outcome: outcomeAuthzError,
			doRequest: func() *http.Response {
				return getWithKeyOrFail(t, base, "/llm/x", authzAdminKey)
			},
		},
		{
			name:    "not found",
			status:  http.StatusNotFound,
			outcome: outcomeNotFound,
			doRequest: func() *http.Response {
				resp, err := testHTTPClient.Get(base + "/unknown")
				if err != nil {
					t.Fatalf("GET /unknown: %v", err)
				}
				return resp
			},
		},
		{
			name:    "bad request",
			status:  http.StatusBadRequest,
			outcome: outcomeBadRequest,
			doRequest: func() *http.Response {
				resp, err := getWithKeyURL(t, base, "/llm/%41", authzLLMKey)
				if err != nil {
					t.Fatalf("GET /llm/%%41: %v", err)
				}
				return resp
			},
		},
		{
			name:    "upload limit",
			status:  http.StatusRequestEntityTooLarge,
			outcome: outcomeUploadLimit,
			doRequest: func() *http.Response {
				req, err := http.NewRequest(http.MethodPost, base+"/llm/x", strings.NewReader(strings.Repeat("a", 1000)))
				if err != nil {
					t.Fatalf("build POST: %v", err)
				}
				req.Header.Set("Authorization", "Bearer "+authzLLMKey)
				resp, err := testHTTPClient.Do(req)
				if err != nil {
					t.Fatalf("POST oversized: %v", err)
				}
				return resp
			},
		},
		{
			name:    "shutdown",
			status:  http.StatusServiceUnavailable,
			outcome: outcomeShutdown,
			doRequest: func() *http.Response {
				gw.shuttingDown.Store(true)
				defer gw.shuttingDown.Store(false)
				return getWithKeyOrFail(t, base, "/llm/x", authzLLMKey)
			},
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			before := len(requestEntries(t, logs))
			resp := tc.doRequest()
			defer resp.Body.Close()
			if resp.StatusCode != tc.status {
				t.Fatalf("status = %d, want %d", resp.StatusCode, tc.status)
			}
			rid := resp.Header.Get(headerRequestID)
			if len(rid) != 32 {
				t.Fatalf("response %s = %q, want a 32-character ID", headerRequestID, rid)
			}
			entries := waitForRequestEntries(t, logs, before+1)
			e := entries[len(entries)-1]
			if got := assertRequestIDField(t, e); got != rid {
				t.Errorf("log request_id = %q, want the response ID %q", got, rid)
			}
			if e["outcome"] != tc.outcome {
				t.Errorf("outcome = %v, want %q", e["outcome"], tc.outcome)
			}
			if e["status"] != float64(tc.status) {
				t.Errorf("status = %v, want %d", e["status"], tc.status)
			}
		})
	}
}

// TestAccessLogQueueOutcomes verifies the queue-related outcomes and
// fields: a queued request logs its wait and weight, and a request beyond
// the queue bound logs queue_limit.
func TestAccessLogQueueOutcomes(t *testing.T) {
	backend, st := blockingBackend(t, "/")

	cfg := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}],"resource_pools":{"p":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":2}}}`, backend.URL)
	_, base, logs := startCapturingGateway(t, cfg, "info")

	// Occupy the only slot.
	first := make(chan *http.Response, 1)
	go func() {
		resp, err := getWithKeyURL(t, base, "/llm/x", authzLLMKey)
		if err != nil {
			t.Errorf("first request: %v", err)
		}
		first <- resp
	}()
	waitBackendHit(t, st, 1)

	// A second request queues behind the blocked slot. max_queue_size 2
	// derives an identity cap of 1, so once this entry is queued the
	// next request from the same identity is rejected.
	second := make(chan *http.Response, 1)
	go func() {
		resp, err := getWithKeyURL(t, base, "/llm/x", authzLLMKey)
		if err != nil {
			t.Errorf("second request: %v", err)
		}
		second <- resp
	}()
	// Give the queue time to take the entry.
	time.Sleep(100 * time.Millisecond)

	third := getWithKeyOrFail(t, base, "/llm/x", authzLLMKey)
	if third.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("third request status = %d, want 429", third.StatusCode)
	}
	third.Body.Close()

	st.releaseAll()
	resp1 := <-first
	defer resp1.Body.Close()
	if resp1.StatusCode != http.StatusOK {
		t.Fatalf("first request status = %d, want 200", resp1.StatusCode)
	}
	resp2 := <-second
	defer resp2.Body.Close()
	if resp2.StatusCode != http.StatusOK {
		t.Fatalf("second request status = %d, want 200 (queued)", resp2.StatusCode)
	}

	entries := waitForRequestEntries(t, logs, 3)
	byRID := map[string]map[string]any{}
	for _, e := range entries {
		byRID[assertRequestIDField(t, e)] = e
	}
	// The 429 entry must log the queue-limit outcome.
	e3 := byRID[third.Header.Get(headerRequestID)]
	if e3 == nil {
		t.Fatal("no access log entry for the rejected request")
	}
	if e3["outcome"] != outcomeQueueLimit {
		t.Errorf("rejected outcome = %v, want %q", e3["outcome"], outcomeQueueLimit)
	}
	// A queued request must log a positive wait and its weight.
	e2 := byRID[resp2.Header.Get(headerRequestID)]
	if e2 == nil {
		t.Fatal("no access log entry for the queued request")
	}
	if wait, ok := e2["queue_wait_ms"].(float64); !ok || wait <= 0 {
		t.Errorf("queue_wait_ms = %v, want a positive wait", e2["queue_wait_ms"])
	}
	if w, ok := e2["weight"].(float64); !ok || w != 1 {
		t.Errorf("weight = %v, want 1 (default profile weight)", e2["weight"])
	}
	if e2["resource_pool"] != "p" {
		t.Errorf("resource_pool = %v, want p", e2["resource_pool"])
	}
}

// TestAccessLogQueueTimeout verifies that an expired waiter logs the
// queue_timeout outcome with a 429 answer.
func TestAccessLogQueueTimeout(t *testing.T) {
	backend, st := blockingBackend(t, "/")

	cfg := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}],"resource_pools":{"p":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_wait_seconds":1}}}`, backend.URL)
	_, base, logs := startCapturingGateway(t, cfg, "info")

	// Occupy the only slot.
	go func() {
		resp, err := getWithKeyURL(t, base, "/llm/x", authzLLMKey)
		if err == nil {
			resp.Body.Close()
		}
	}()
	waitBackendHit(t, st, 1)

	// This request queues and must expire after the one-second wait.
	resp, err := getWithKeyURL(t, base, "/llm/x", authzLLMKey)
	if err != nil {
		t.Fatalf("queued request: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("status = %d, want 429", resp.StatusCode)
	}
	if resp.Header.Get("Retry-After") != "1" {
		t.Errorf("Retry-After = %q, want 1", resp.Header.Get("Retry-After"))
	}
	// The server-side log entry of the still-blocked first request only
	// appears when that request completes, so wait for the expired
	// waiter's entry alone.
	entries := waitForRequestEntries(t, logs, 1)
	var found bool
	for _, e := range entries {
		if e["outcome"] == outcomeQueueTimeout && e["request_id"] == resp.Header.Get(headerRequestID) {
			found = true
		}
	}
	if !found {
		t.Errorf("no queue_timeout access log entry for the expired waiter: %v", entries)
	}
}

// TestAccessLogUpstreamErrorOutcomes verifies the upstream_error (502)
// and upstream_timeout (504) outcomes.
func TestAccessLogUpstreamErrorOutcomes(t *testing.T) {
	// A closed server provides a guaranteed connection-refused port.
	closed := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {}))
	closedURL := closed.URL
	closed.Close()

	slow := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Return early when the gateway aborts the connection after the
		// response-header timeout so the server cleanup does not wait.
		select {
		case <-r.Context().Done():
			return
		case <-time.After(1500 * time.Millisecond):
		}
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(slow.Close)

	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/dead","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"},{"prefix":"/slow","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","response_header_timeout_seconds":1}]}`, closedURL, slow.URL)
	gw, base, logs := startCapturingGateway(t, cfgText, "info")
	_ = gw

	resp := getWithKeyOrFail(t, base, "/dead/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusBadGateway {
		t.Fatalf("dead upstream status = %d, want 502", resp.StatusCode)
	}
	resp = getWithKeyOrFail(t, base, "/slow/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusGatewayTimeout {
		t.Fatalf("slow upstream status = %d, want 504", resp.StatusCode)
	}

	entries := waitForRequestEntries(t, logs, 2)
	var saw502, saw504 bool
	for _, e := range entries {
		switch e["outcome"] {
		case outcomeUpstreamError:
			saw502 = e["status"] == float64(http.StatusBadGateway)
		case outcomeUpstreamTimeout:
			saw504 = e["status"] == float64(http.StatusGatewayTimeout)
		}
	}
	if !saw502 {
		t.Error("no upstream_error entry with status 502")
	}
	if !saw504 {
		t.Error("no upstream_timeout entry with status 504")
	}
}

// TestAccessLogClientCancellation verifies that a request cancelled by
// the client logs the client_cancellation outcome without inventing a
// status for a response that was never sent.
func TestAccessLogClientCancellation(t *testing.T) {
	backend, st := blockingBackend(t, "/")

	_, base, logs := startCapturingGateway(t, simpleRouteConfig(backend.URL, ""), "info")

	ctx, cancel := context.WithCancel(context.Background())
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"/llm/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	done := make(chan error, 1)
	go func() {
		resp, err := testHTTPClient.Do(req)
		if resp != nil {
			resp.Body.Close()
		}
		done <- err
	}()

	// Wait until the upstream call started, then cancel the client.
	select {
	case <-st.received:
	case <-time.After(5 * time.Second):
		t.Fatal("backend never saw the request")
	}
	time.Sleep(50 * time.Millisecond)
	cancel()

	if err := <-done; err == nil {
		t.Fatal("cancelled request should fail")
	}
	entries := waitForRequestEntries(t, logs, 1)
	e := entries[0]
	if e["outcome"] != outcomeClientCancel {
		t.Errorf("outcome = %v, want %q", e["outcome"], outcomeClientCancel)
	}
	if _, ok := e["status"]; ok {
		t.Errorf("status = %v must be omitted: no response was sent", e["status"])
	}
	if _, ok := e["response_bytes"]; ok {
		t.Errorf("response_bytes = %v must be omitted: no response was sent", e["response_bytes"])
	}
}

// TestSSEFlushUnchangedWithRecorder verifies that the access log wrapper
// keeps the immediate-flush behavior of SSE streams: the first event
// reaches the client while the backend is still streaming.
func TestSSEFlushUnchangedWithRecorder(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		w.WriteHeader(http.StatusOK)
		fmt.Fprint(w, "data: first\n\n")
		if f, ok := w.(http.Flusher); ok {
			f.Flush()
		}
		time.Sleep(600 * time.Millisecond)
		fmt.Fprint(w, "data: second\n\n")
		if f, ok := w.(http.Flusher); ok {
			f.Flush()
		}
	}))
	t.Cleanup(backend.Close)
	_, base, logs := startCapturingGateway(t, simpleRouteConfig(backend.URL, ""), "info")

	resp := getWithKeyOrFail(t, base, "/llm/stream", authzLLMKey)
	defer resp.Body.Close()
	reader := bufio.NewReader(resp.Body)
	start := time.Now()
	// The SSE stream separates events with a blank line.
	line1, err := reader.ReadString('\n')
	if err != nil {
		t.Fatalf("read first event: %v", err)
	}
	firstElapsed := time.Since(start)
	if strings.TrimSpace(line1) != "data: first" {
		t.Fatalf("first line = %q, want the first event", line1)
	}
	// With immediate flushing the first event arrives long before the
	// backend finishes the stream.
	if firstElapsed > 300*time.Millisecond {
		t.Errorf("first event arrived after %v, want immediate flushing", firstElapsed)
	}
	sep, err := reader.ReadString('\n')
	if err != nil {
		t.Fatalf("read separator: %v", err)
	}
	if strings.TrimSpace(sep) != "" {
		t.Fatalf("separator line = %q, want the SSE blank line", sep)
	}
	line2, err := reader.ReadString('\n')
	if err != nil {
		t.Fatalf("read second event: %v", err)
	}
	if strings.TrimSpace(line2) != "data: second" {
		t.Fatalf("second line = %q, want the second event", line2)
	}
	entries := waitForRequestEntries(t, logs, 1)
	e := entries[0]
	if e["outcome"] != outcomeSuccess || e["status"] != float64(http.StatusOK) {
		t.Errorf("outcome/status = %v/%v, want success/200", e["outcome"], e["status"])
	}
	if rb, ok := e["response_bytes"].(float64); !ok || rb <= 0 {
		t.Errorf("response_bytes = %v, want a positive count", e["response_bytes"])
	}
}

// TestRequestLoggingDisabled verifies that requests:false produces no
// access log entries at all.
func TestRequestLoggingDisabled(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	cfg := simpleRouteConfig(backend.URL, `"logging":{"requests":false},`)
	_, base, logs := startCapturingGateway(t, cfg, "info")

	resp := getWithKeyOrFail(t, base, "/llm/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
	// Give a late access log entry the chance to appear; with requests
	// disabled there must never be one.
	time.Sleep(100 * time.Millisecond)
	if entries := requestEntries(t, logs); len(entries) != 0 {
		t.Errorf("access log entries = %d, want 0 with requests disabled", len(entries))
	}
}

// TestClientIPLoggingEnabled verifies that the client IP is omitted by
// default and present with the correct value when client IP logging is
// explicitly enabled.
func TestClientIPLoggingEnabled(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)

	_, base, logs := startCapturingGateway(t, simpleRouteConfig(backend.URL, `"logging":{"client_ip":true},`), "info")
	resp := getWithKeyOrFail(t, base, "/llm/x", authzLLMKey)
	resp.Body.Close()
	entries := waitForRequestEntries(t, logs, 1)
	if len(entries) != 1 {
		t.Fatalf("access log entries = %d, want 1", len(entries))
	}
	if ip, ok := entries[0]["client_ip"].(string); !ok || ip != "127.0.0.1" {
		t.Errorf("client_ip = %v, want 127.0.0.1", entries[0]["client_ip"])
	}
}

// TestNoSensitiveDataInLogs verifies that logs never contain credentials,
// query parameters, full request paths or header names, even for
// deliberately broken requests.
func TestNoSensitiveDataInLogs(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	_, base, logs := startCapturingGateway(t, simpleRouteConfig(backend.URL, `"http":{"max_body_bytes":100},`), "info")

	fakeKey := "gw-fake-secret-key-xyz"
	// Failed authentication with a fake credential and a secret query.
	resp, err := getWithKeyURL(t, base, "/llm/private-endpoint-x9?token=q7secrettoken", fakeKey)
	if err != nil {
		t.Fatalf("fake-key request: %v", err)
	}
	resp.Body.Close()
	// Ambiguous path.
	resp, err = getWithKeyURL(t, base, "/llm/%41", authzLLMKey)
	if err != nil {
		t.Fatalf("ambiguous request: %v", err)
	}
	resp.Body.Close()
	// Oversized body.
	req, err := http.NewRequest(http.MethodPost, base+"/llm/x", strings.NewReader(strings.Repeat("a", 1000)))
	if err != nil {
		t.Fatalf("build POST: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err = testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("oversized POST: %v", err)
	}
	resp.Body.Close()
	// A valid request with a secret query parameter.
	resp = getWithKeyOrFail(t, base, "/llm/private-endpoint-x9?token=q7secrettoken", authzLLMKey)
	resp.Body.Close()

	logs.mu.Lock()
	all := strings.Join(logs.lines, "\n")
	logs.mu.Unlock()
	for _, forbidden := range []string{
		fakeKey,
		authzLLMKey,
		"q7secrettoken",
		"private-endpoint-x9",
		"Bearer",
		"Authorization",
		"X-API-Key",
		"Cookie",
	} {
		if strings.Contains(all, forbidden) {
			t.Errorf("log output contains forbidden %q", forbidden)
		}
	}
	// The configured prefix may appear (it is routing configuration),
	// but the full request path must not.
	if strings.Contains(all, "/llm/v1") {
		t.Error("log output contains a full request path")
	}
}

// chunkedSlowReader delivers its chunks with a delay before the second
// chunk, simulating a stalled upload.
type chunkedSlowReader struct {
	chunks  [][]byte
	idx     int
	delay   time.Duration
	delayed bool
}

func (r *chunkedSlowReader) Read(p []byte) (int, error) {
	if r.idx >= len(r.chunks) {
		return 0, io.EOF
	}
	if !r.delayed && r.idx == 1 {
		r.delayed = true
		time.Sleep(r.delay)
	}
	c := r.chunks[r.idx]
	n := copy(p, c)
	if n < len(c) {
		r.chunks[r.idx] = c[n:]
		return n, nil
	}
	r.idx++
	return n, nil
}

// TestUploadDeadlineSlowBody verifies that a stalled request body is
// answered with 408 and the static upload timeout body near the deadline.
func TestUploadDeadlineSlowBody(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	cfg := simpleRouteConfig(backend.URL, `"http":{"upload_timeout_seconds":1},`)
	_, base, logs := startCapturingGateway(t, cfg, "info")

	req, err := http.NewRequest(http.MethodPost, base+"/llm/x", &chunkedSlowReader{
		chunks: [][]byte{[]byte(strings.Repeat("a", 32)), []byte(strings.Repeat("b", 32))},
		delay:  1500 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("build POST: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)

	// Go's http.Client surfaces the response only once the request body
	// write completes, and this body stalls for 3 s, so run Do in the
	// background. The gateway must answer 408 at the one-second deadline,
	// long before the body finishes.
	start := time.Now()
	type doResult struct {
		resp *http.Response
		err  error
	}
	respCh := make(chan doResult, 1)
	go func() {
		resp, err := testHTTPClient.Do(req)
		respCh <- doResult{resp, err}
	}()

	// The access log is written when the handler returns, i.e. right after
	// the gateway answered. It must appear near the deadline, not after the
	// 3 s body, which proves the gateway did not wait for the body.
	entries := waitForRequestEntries(t, logs, 1)
	if elapsed := time.Since(start); elapsed > 2500*time.Millisecond {
		t.Errorf("gateway answered after %v, want about the one-second deadline", elapsed)
	}
	if len(entries) != 1 {
		t.Fatalf("access log entries = %d, want 1", len(entries))
	}
	if entries[0]["outcome"] != outcomeUploadTimeout {
		t.Errorf("outcome = %v, want %q", entries[0]["outcome"], outcomeUploadTimeout)
	}

	// The client eventually receives the 408 once its body write ends.
	res := <-respCh
	if res.err != nil {
		t.Fatalf("slow-body POST: %v", res.err)
	}
	defer res.resp.Body.Close()
	if res.resp.StatusCode != http.StatusRequestTimeout {
		t.Fatalf("status = %d, want 408", res.resp.StatusCode)
	}
	body, _ := io.ReadAll(res.resp.Body)
	if string(body) != uploadTimeoutErrorBody {
		t.Errorf("body = %q, want %q", body, uploadTimeoutErrorBody)
	}
}

// TestNoUploadDeadlineAfterFullBody verifies that the upload deadline is
// reset once the body is fully read: a slow upstream response after a
// complete upload is not cut off.
func TestNoUploadDeadlineAfterFullBody(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		time.Sleep(1500 * time.Millisecond)
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	cfg := simpleRouteConfig(backend.URL, `"http":{"upload_timeout_seconds":1},`)
	_, base, logs := startCapturingGateway(t, cfg, "info")

	req, err := http.NewRequest(http.MethodPost, base+"/llm/x", strings.NewReader(strings.Repeat("a", 64)))
	if err != nil {
		t.Fatalf("build POST: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("POST: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200 (the deadline must not apply after the body)", resp.StatusCode)
	}
	entries := waitForRequestEntries(t, logs, 1)
	if len(entries) != 1 || entries[0]["outcome"] != outcomeSuccess {
		t.Errorf("access log = %v, want a single success entry", entries)
	}
}

// TestUploadDeadlineDoesNotCountQueueWait verifies that scheduler queue
// wait is not counted against the upload deadline: a request that waits
// longer than the deadline in the queue is still admitted and served.
func TestUploadDeadlineDoesNotCountQueueWait(t *testing.T) {
	firstHit := make(chan struct{})
	var once sync.Once
	release := make(chan struct{})
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/llm/hold" {
			// Only the hold path blocks the backend; the queued request's own
			// proxying must not add extra wait time.
			fmt.Fprint(w, "ok")
			return
		}
		once.Do(func() { close(firstHit) })
		select {
		case <-release:
		case <-time.After(1500 * time.Millisecond):
		}
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(func() { close(release); backend.Close() })

	cfg := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"upload_timeout_seconds":1},"routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}],"resource_pools":{"p":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_wait_seconds":30}}}`, backend.URL)
	_, base, logs := startCapturingGateway(t, cfg, "info")

	// Occupy the only slot with a request that holds the backend.
	go func() {
		resp, err := getWithKeyURL(t, base, "/llm/hold", authzLLMKey)
		if err == nil {
			resp.Body.Close()
		}
	}()
	<-firstHit

	// This request queues for about 1.5 seconds (longer than the
	// one-second upload deadline) and must still succeed: the deadline
	// only counts the body read after admission.
	req, err := http.NewRequest(http.MethodPost, base+"/llm/x", strings.NewReader(strings.Repeat("a", 64)))
	if err != nil {
		t.Fatalf("build POST: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("queued POST: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200 (queue wait must not count)", resp.StatusCode)
	}
	entries := waitForRequestEntries(t, logs, 2)
	var queuedLogged bool
	for _, e := range entries {
		if wait, ok := e["queue_wait_ms"].(float64); ok && wait > 0 {
			queuedLogged = true
		}
	}
	if !queuedLogged {
		t.Errorf("no access log entry with a positive queue_wait_ms: %v", entries)
	}
}

// TestRouteUploadTimeoutOverride verifies that the per-route upload
// deadline overrides the global value.
func TestRouteUploadTimeoutOverride(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"upload_timeout_seconds":100},"routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","upload_timeout_seconds":1}]}`, backend.URL)
	_, base, logs := startCapturingGateway(t, cfgText, "info")

	req, err := http.NewRequest(http.MethodPost, base+"/llm/x", &chunkedSlowReader{
		chunks: [][]byte{[]byte(strings.Repeat("a", 32)), []byte(strings.Repeat("b", 32))},
		delay:  1500 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("build POST: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("slow-body POST: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusRequestTimeout {
		t.Fatalf("status = %d, want 408 from the route override", resp.StatusCode)
	}
	entries := waitForRequestEntries(t, logs, 1)
	if len(entries) != 1 || entries[0]["outcome"] != outcomeUploadTimeout {
		t.Errorf("access log = %v, want a single upload_timeout entry", entries)
	}
}

// TestSlotReleasedAfterUploadTimeout verifies that an upload timeout
// releases the scheduler slot: the next request is admitted.
func TestSlotReleasedAfterUploadTimeout(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	cfg := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"upload_timeout_seconds":1},"routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}],"resource_pools":{"p":{"requests_per_minute":0,"burst":0,"max_concurrent":1}}}`, backend.URL)
	_, base, _ := startCapturingGateway(t, cfg, "info")

	// The slow upload holds the only slot until the deadline answers 408.
	req, err := http.NewRequest(http.MethodPost, base+"/llm/x", &chunkedSlowReader{
		chunks: [][]byte{[]byte(strings.Repeat("a", 32)), []byte(strings.Repeat("b", 32))},
		delay:  1500 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("build POST: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("slow-body POST: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusRequestTimeout {
		t.Fatalf("status = %d, want 408", resp.StatusCode)
	}

	// The slot must be free again: a normal request is admitted.
	resp = getWithKeyOrFail(t, base, "/llm/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("follow-up status = %d, want 200 (the slot must be released)", resp.StatusCode)
	}
}

// TestSchedulerDebugStateLogging verifies that debug level logs the
// relevant scheduler state (pool name, running, waiting and waiting
// identities) without queue dumps.
func TestSchedulerDebugStateLogging(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	cfg := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}],"resource_pools":{"p":{"requests_per_minute":0,"burst":0,"max_concurrent":1}}}`, backend.URL)
	_, base, logs := startCapturingGateway(t, cfg, "debug")

	resp := getWithKeyOrFail(t, base, "/llm/x", authzLLMKey)
	resp.Body.Close()

	var found bool
	for _, rec := range logRecords(t, logs) {
		if rec["msg"] != "scheduler state" {
			continue
		}
		found = true
		if rec["pool"] != "p" {
			t.Errorf("scheduler state pool = %v, want p", rec["pool"])
		}
		for _, field := range []string{"running", "waiting", "waiting_identities", "request_id"} {
			if _, ok := rec[field]; !ok {
				t.Errorf("scheduler state missing field %q: %v", field, rec)
			}
		}
	}
	if !found {
		t.Error("no scheduler state log entry at debug level")
	}
}

// TestLoggingConfigValidation verifies the logging section: defaults,
// explicit values and the rejection of invalid levels and unknown fields.
func TestLoggingConfigValidation(t *testing.T) {
	const goodRoute = `{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test"}`
	base := `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `]`

	// Missing section: defaults.
	cfg, err := loadConfig(writeConfigFile(t, base+`}`))
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if cfg.Logging.resolvedLevel() != "info" || !cfg.Logging.resolvedRequests() || cfg.Logging.resolvedClientIP() {
		t.Errorf("defaults = %q/%v/%v, want info/true/false", cfg.Logging.resolvedLevel(), cfg.Logging.resolvedRequests(), cfg.Logging.resolvedClientIP())
	}

	// Explicit values.
	cfg, err = loadConfig(writeConfigFile(t, base+`,"logging":{"level":"debug","requests":false,"client_ip":true}}`))
	if err != nil {
		t.Fatalf("loadConfig explicit: %v", err)
	}
	if cfg.Logging.resolvedLevel() != "debug" || cfg.Logging.resolvedRequests() || !cfg.Logging.resolvedClientIP() {
		t.Errorf("explicit = %q/%v/%v, want debug/false/true", cfg.Logging.resolvedLevel(), cfg.Logging.resolvedRequests(), cfg.Logging.resolvedClientIP())
	}

	invalid := []struct {
		name    string
		content string
	}{
		{"unknown level", base + `,"logging":{"level":"verbose"}}`},
		{"uppercase level", base + `,"logging":{"level":"INFO"}}`},
		{"unknown field", base + `,"logging":{"nope":true}}`},
		{"requests wrong type", base + `,"logging":{"requests":"yes"}}`},
		{"client_ip wrong type", base + `,"logging":{"client_ip":1}}`},
	}
	for _, tc := range invalid {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := loadConfig(writeConfigFile(t, tc.content)); err == nil {
				t.Fatalf("loadConfig accepted invalid logging config:\n%s", tc.content)
			}
		})
	}
}

// TestInboundIDCleaning covers the validation of the internal request id
// and the external BeaverNet id (R110).
func TestInboundIDCleaning(t *testing.T) {
	valid := "0123456789abcdef0123456789abcdef"
	if got := cleanInboundRequestID(valid); got != valid {
		t.Errorf("cleanInboundRequestID(valid) = %q, want %q", got, valid)
	}
	if got := cleanInboundRequestID("abcdef"); got != "abcdef" {
		t.Errorf("short id rejected: %q", got)
	}
	for _, bad := range []string{"", "  ", strings.Repeat("a", 65),
		"ab-c", "ABC", "ab c", "ab/c"} {
		if got := cleanInboundRequestID(bad); got != "" {
			t.Errorf("cleanInboundRequestID(%q) = %q, want empty", bad, got)
		}
	}
	if got := cleanInboundBeaverNetID("bev-42_X.Y"); got != "bev-42_X.Y" {
		t.Errorf("beavernet id rejected: %q", got)
	}
	sixty4 := strings.Repeat("b", 64)
	if got := cleanInboundBeaverNetID(sixty4); got != sixty4 {
		t.Errorf("64-char beavernet id rejected: %q", got)
	}
	for _, bad := range []string{"", "  ", strings.Repeat("b", 65),
		"ab c", "ab/c", "ab:c"} {
		if got := cleanInboundBeaverNetID(bad); got != "" {
			t.Errorf("cleanInboundBeaverNetID(%q) = %q, want empty", bad, got)
		}
	}
}

// TestMSLogLevelTimestamp verifies the ISO-8601 UTC millisecond timestamp
// of every log line (R110).
func TestMSLogLevelTimestamp(t *testing.T) {
	var buf bytes.Buffer
	logger := slog.New(slog.NewJSONHandler(&buf, &slog.HandlerOptions{
		Level:       slog.LevelInfo,
		ReplaceAttr: msTimeAttr,
	}))
	logger.Info("ts")
	var rec map[string]any
	if err := json.Unmarshal(buf.Bytes(), &rec); err != nil {
		t.Fatalf("parse log record: %v", err)
	}
	stamp, ok := rec["time"].(string)
	if !ok {
		t.Fatalf("time field missing: %v", rec)
	}
	pattern := regexp.MustCompile(`^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$`)
	if !pattern.MatchString(stamp) {
		t.Errorf("time = %q, want ISO-8601 UTC with milliseconds", stamp)
	}
}

// TestBeavernetIDLoggedAndForwarded verifies that the external BeaverNet
// id reaches the upstream and the access log as beavernet_request_id, and
// that an invalid id is dropped everywhere (R110).
func TestBeavernetIDLoggedAndForwarded(t *testing.T) {
	var got http.Header
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = r.Header.Clone()
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	_, base, logs := startCapturingGateway(t, simpleRouteConfig(backend.URL, ""), "info")

	req, err := http.NewRequest(http.MethodGet, base+"/llm/v1/chat", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	req.Header.Set("X-BeaverNet-Request-Id", "bev-42")
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
	if got.Get("X-BeaverNet-Request-Id") != "bev-42" {
		t.Errorf("upstream beavernet header = %q, want bev-42",
			got.Get("X-BeaverNet-Request-Id"))
	}
	entries := waitForRequestEntries(t, logs, 1)
	if entries[0]["beavernet_request_id"] != "bev-42" {
		t.Errorf("log beavernet_request_id = %v, want bev-42",
			entries[0]["beavernet_request_id"])
	}

	got = nil
	req2, err := http.NewRequest(http.MethodGet, base+"/llm/v1/chat", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req2.Header.Set("Authorization", "Bearer "+authzLLMKey)
	req2.Header.Set("X-BeaverNet-Request-Id", "bad id!")
	resp2, err := testHTTPClient.Do(req2)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	resp2.Body.Close()
	if resp2.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp2.StatusCode)
	}
	if got.Get("X-BeaverNet-Request-Id") != "" {
		t.Errorf("invalid beavernet id reached upstream: %q",
			got.Get("X-BeaverNet-Request-Id"))
	}
	entries = waitForRequestEntries(t, logs, 2)
	if _, ok := entries[1]["beavernet_request_id"]; ok {
		t.Errorf("invalid beavernet id logged: %v",
			entries[1]["beavernet_request_id"])
	}
}

// TestTrustedHopRequestIDAdoption verifies that a trusted hop's internal
// request id is adopted and forwarded, while an untrusted sender's id is
// replaced by a fresh one (R110).
func TestTrustedHopRequestIDAdoption(t *testing.T) {
	var got http.Header
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = r.Header.Clone()
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	sent := "0123456789abcdef0123456789abcdef"

	trusted := simpleRouteConfig(backend.URL, `"trusted_proxies":["127.0.0.0/8"],`)
	_, base, logs := startCapturingGateway(t, trusted, "info")
	req, err := http.NewRequest(http.MethodGet, base+"/llm/v1/chat", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	req.Header.Set(headerRequestID, sent)
	// a trusted sender must present a single X-Real-IP, otherwise the
	// client IP cannot be resolved and the gateway answers 400
	req.Header.Set("X-Real-IP", "203.0.113.9")
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
	if got.Get(headerRequestID) != sent {
		t.Errorf("upstream request id = %q, want the trusted-hop id %q",
			got.Get(headerRequestID), sent)
	}
	entries := waitForRequestEntries(t, logs, 1)
	if entries[0]["request_id"] != sent {
		t.Errorf("logged request_id = %v, want %q", entries[0]["request_id"], sent)
	}

	// an untrusted peer cannot impose its id
	got = nil
	_, base2, logs2 := startCapturingGateway(
		t, simpleRouteConfig(backend.URL, ""), "info")
	req2, err := http.NewRequest(http.MethodGet, base2+"/llm/v1/chat", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req2.Header.Set("Authorization", "Bearer "+authzLLMKey)
	req2.Header.Set(headerRequestID, sent)
	resp2, err := testHTTPClient.Do(req2)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	resp2.Body.Close()
	fresh := got.Get(headerRequestID)
	if fresh == sent || len(fresh) != 32 {
		t.Errorf("untrusted id = %q, want a fresh 32-char id", fresh)
	}
	entries2 := waitForRequestEntries(t, logs2, 1)
	if entries2[0]["request_id"] != fresh {
		t.Errorf("logged request_id = %v, want %q", entries2[0]["request_id"], fresh)
	}
}
