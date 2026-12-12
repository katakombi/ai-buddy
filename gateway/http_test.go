package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// startGatewayWithConfig loads a configuration, builds the gateway and
// serves it on a random loopback port with the hardened server settings
// of task 11. It returns the gateway, the server and the base URL.
func startGatewayWithConfig(t *testing.T, dir, cfgText string) (*gateway, *http.Server, string) {
	t.Helper()
	cfgPath := filepath.Join(dir, "gateway.json")
	if err := os.WriteFile(cfgPath, []byte(cfgText), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	cfg, err := loadConfig(cfgPath)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	store, err := loadKeyStore(cfg.keysPath)
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)
	gw, err := newGateway(cfg, active)
	if err != nil {
		t.Fatalf("newGateway: %v", err)
	}
	// Keep the test output clean: logging tests install their own
	// capturing logger; every other test runs without logging.
	gw.log = nil
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	srv := gw.newHTTPServer()
	go srv.Serve(ln)
	t.Cleanup(func() { srv.Close() })
	return gw, srv, "http://" + ln.Addr().String()
}

// getWithKeyURL performs an authenticated GET against a base URL (the
// lifecycle tests serve on their own listener instead of httptest).
func getWithKeyURL(t *testing.T, base, path, key string) (*http.Response, error) {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, base+path, nil)
	if err != nil {
		t.Fatalf("build request %s: %v", path, err)
	}
	req.Header.Set("Authorization", "Bearer "+key)
	return testHTTPClient.Do(req)
}

// TestHeaderSizeLimit verifies that requests exceeding the configured
// max_header_bytes are rejected by the server itself (HTTP 431) and
// never reach the upstream.
func TestHeaderSizeLimit(t *testing.T) {
	var hits atomic.Int64
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(backend.Close)
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"max_header_bytes":256},"routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]}`, backend.URL)
	_, _, base := startGatewayWithConfig(t, dir, cfgText)

	req, err := http.NewRequest(http.MethodGet, base+"/api/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	// The Go server rejects request lines plus headers above
	// MaxHeaderBytes plus a fixed 4096-byte bufio slop, so the header
	// has to exceed that sum to trigger the 431.
	req.Header.Set("X-Big", strings.Repeat("a", 8192))
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("request failed: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusRequestHeaderFieldsTooLarge {
		t.Fatalf("status = %d, want 431 (header limit exceeded)", resp.StatusCode)
	}
	if got := hits.Load(); got != 0 {
		t.Errorf("backend saw %d requests, want 0", got)
	}
}

// TestKnownOversizedBodyRejectedBeforeAdmission verifies that a known
// oversized Content-Length is answered with 413 before scheduler
// admission: while the only pool slot is occupied by a blocked request,
// the oversized request is rejected immediately instead of queueing.
func TestKnownOversizedBodyRejectedBeforeAdmission(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"max_body_bytes":100},"routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}],"resource_pools":{"p":{"requests_per_minute":0,"burst":0,"max_concurrent":1}}}`, backend.URL)
	_, _, base := startGatewayWithConfig(t, dir, cfgText)

	// Occupy the only slot with a blocked request.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyURL(t, base, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// The oversized request must be rejected at once, not queued.
	oversized := make(chan asyncResult, 1)
	go func() {
		req, err := http.NewRequest(http.MethodPost, base+"/api/x", strings.NewReader(strings.Repeat("a", 1000)))
		if err != nil {
			oversized <- asyncResult{nil, err}
			return
		}
		req.Header.Set("Authorization", "Bearer "+authzLLMKey)
		resp, err := testHTTPClient.Do(req)
		oversized <- asyncResult{resp, err}
	}()
	select {
	case res := <-oversized:
		if res.err != nil {
			t.Fatalf("oversized request failed: %v", res.err)
		}
		defer res.resp.Body.Close()
		if res.resp.StatusCode != http.StatusRequestEntityTooLarge {
			t.Fatalf("status = %d, want 413", res.resp.StatusCode)
		}
		body, _ := io.ReadAll(res.resp.Body)
		if string(body) != requestTooLargeErrorBody {
			t.Errorf("body = %q, want %q", body, requestTooLargeErrorBody)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("oversized request queued instead of being rejected before admission")
	}
	if got := st.hitCount(); got != 1 {
		t.Errorf("backend saw %d requests, want 1", got)
	}
	st.releaseAll()
	select {
	case res := <-inFlight:
		if res.err != nil {
			t.Fatalf("in-flight request failed: %v", res.err)
		}
		res.resp.Body.Close()
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the in-flight request")
	}
}

// TestChunkedBodyLimitStreaming verifies that an unknown-length
// (chunked) body exceeding the limit is bounded while streaming: the
// client is answered with 413 and the backend observes a truncated
// request. Parts of the body may already have reached the upstream in
// this case; the gateway does not promise full upstream isolation.
func TestChunkedBodyLimitStreaming(t *testing.T) {
	truncated := make(chan struct{}, 1)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, err := io.ReadAll(r.Body)
		if err != nil {
			select {
			case truncated <- struct{}{}:
			default:
			}
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(backend.Close)
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"max_body_bytes":100},"routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]}`, backend.URL)
	_, _, base := startGatewayWithConfig(t, dir, cfgText)

	req, err := http.NewRequest(http.MethodPost, base+"/api/x", strings.NewReader(strings.Repeat("a", 500)))
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.ContentLength = -1 // force chunked encoding (unknown length)
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("chunked request failed: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusRequestEntityTooLarge {
		t.Fatalf("status = %d, want 413 (chunked body exceeded the limit)", resp.StatusCode)
	}
	body, _ := io.ReadAll(resp.Body)
	if string(body) != requestTooLargeErrorBody {
		t.Errorf("body = %q, want %q", body, requestTooLargeErrorBody)
	}
	select {
	case <-truncated:
	case <-time.After(5 * time.Second):
		t.Fatal("backend did not observe the truncated request")
	}
}

// TestRouteBodyLimitOverride verifies the per-route upload override:
// the same oversized body is accepted on a route with a raised limit and
// rejected on the default-limit route.
func TestRouteBodyLimitOverride(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(backend.Close)
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"max_body_bytes":100},"routes":[{"prefix":"/small","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"},{"prefix":"/big","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","max_body_bytes":5000}]}`, backend.URL, backend.URL)
	_, _, base := startGatewayWithConfig(t, dir, cfgText)

	body := strings.Repeat("a", 1000)
	req, err := http.NewRequest(http.MethodPost, base+"/big/x", strings.NewReader(body))
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("big upload failed: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200 (route override accepts the body)", resp.StatusCode)
	}

	req, err = http.NewRequest(http.MethodPost, base+"/small/x", strings.NewReader(body))
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err = testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("small upload failed: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusRequestEntityTooLarge {
		t.Fatalf("status = %d, want 413 (default limit rejects the body)", resp.StatusCode)
	}
}

// TestUpstreamResponseHeaderTimeout504 verifies that an upstream which
// does not send response headers within the route's configured timeout
// is answered with HTTP 504 and the static JSON body.
func TestUpstreamResponseHeaderTimeout504(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(3 * time.Second)
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(backend.Close)
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","response_header_timeout_seconds":1}]}`, backend.URL)
	_, _, base := startGatewayWithConfig(t, dir, cfgText)

	resp := getWithKeyOrFail(t, base, "/api/x", authzLLMKey)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusGatewayTimeout {
		t.Fatalf("status = %d, want 504 (response header timeout)", resp.StatusCode)
	}
	body, _ := io.ReadAll(resp.Body)
	if string(body) != gatewayTimeoutErrorBody {
		t.Errorf("body = %q, want %q", body, gatewayTimeoutErrorBody)
	}
}

// TestUpstreamConnectTimeout504 verifies that an unreachable upstream
// whose TCP connection attempt times out is answered with HTTP 504.
// 10.255.255.1 (TEST-NET-2) is deliberately blackholed on the test
// machine, so the connection attempt hangs until the short connect
// timeout fires.
func TestUpstreamConnectTimeout504(t *testing.T) {
	// Shorten the connect timeout for this test only.
	old := defaultUpstreamTimeouts
	defaultUpstreamTimeouts.connectTimeout = 500 * time.Millisecond
	t.Cleanup(func() { defaultUpstreamTimeouts = old })

	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://10.255.255.1:80","strip_prefix":false,"required_privilege":"service.llm"}]}`)
	_, _, base := startGatewayWithConfig(t, dir, cfgText)

	resp := getWithKeyOrFail(t, base, "/api/x", authzLLMKey)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusGatewayTimeout {
		t.Fatalf("status = %d, want 504 (connect timeout)", resp.StatusCode)
	}
	body, _ := io.ReadAll(resp.Body)
	if string(body) != gatewayTimeoutErrorBody {
		t.Errorf("body = %q, want %q", body, gatewayTimeoutErrorBody)
	}
}

// getWithKeyOrFail is getWithKeyURL with a fatal on transport errors.
func getWithKeyOrFail(t *testing.T, base, path, key string) *http.Response {
	t.Helper()
	resp, err := getWithKeyURL(t, base, path, key)
	if err != nil {
		t.Fatalf("%s %s: %v", http.MethodGet, path, err)
	}
	return resp
}

// fakeTimeoutError is a net.Error whose Timeout method is true, used to
// exercise the timeout classification of the error handler.
type fakeTimeoutError struct{}

func (fakeTimeoutError) Error() string   { return "fake timeout" }
func (fakeTimeoutError) Timeout() bool   { return true }
func (fakeTimeoutError) Temporary() bool { return true }

// TestErrorHandlerMapping unit-tests the ReverseProxy error handler:
// cancellation ends processing without an answer, an exceeded body limit
// answers 413, timeouts answer 504 and everything else 502 — always with
// the static JSON bodies and no internal details.
func TestErrorHandlerMapping(t *testing.T) {
	cases := []struct {
		name       string
		err        error
		cancel     bool
		wantStatus int
		wantBody   string
	}{
		{"client cancellation", errors.New("upstream reset"), true, http.StatusOK, ""},
		{"body limit exceeded", &http.MaxBytesError{}, false, http.StatusRequestEntityTooLarge, requestTooLargeErrorBody},
		{"deadline exceeded", context.DeadlineExceeded, false, http.StatusGatewayTimeout, gatewayTimeoutErrorBody},
		{"network timeout", fakeTimeoutError{}, false, http.StatusGatewayTimeout, gatewayTimeoutErrorBody},
		{"connection refused", errors.New("dial tcp: connection refused"), false, http.StatusBadGateway, badGatewayErrorBody},
		{"wrapped timeout", fmt.Errorf("round trip: %w", context.DeadlineExceeded), false, http.StatusGatewayTimeout, gatewayTimeoutErrorBody},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			rec := httptest.NewRecorder()
			r := httptest.NewRequest(http.MethodGet, "http://example.invalid/api", nil)
			if tc.cancel {
				ctx, cancel := context.WithCancel(r.Context())
				cancel()
				r = r.WithContext(ctx)
			}
			handleProxyError(rec, r, tc.err)
			if tc.wantStatus == 0 {
				t.Fatal("invalid test case")
			}
			if rec.Code != tc.wantStatus {
				t.Fatalf("status = %d, want %d", rec.Code, tc.wantStatus)
			}
			if tc.name == "client cancellation" {
				// Nothing was written: the recorder kept its default 200
				// and the body is empty.
				if rec.Body.Len() != 0 {
					t.Errorf("body = %q, want empty (client is gone)", rec.Body.String())
				}
				return
			}
			if rec.Body.String() != tc.wantBody {
				t.Errorf("body = %q, want %q", rec.Body.String(), tc.wantBody)
			}
			if ct := rec.Header().Get("Content-Type"); ct != "application/json" {
				t.Errorf("Content-Type = %q, want application/json", ct)
			}
		})
	}
}

// TestLongSSEStreamSurvivesShortTimeouts verifies that a stream longer
// than the configured read header and idle timeouts survives: there is
// no global WriteTimeout or blanket request timeout cutting SSE streams.
func TestLongSSEStreamSurvivesShortTimeouts(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		w.WriteHeader(http.StatusOK)
		flusher := w.(http.Flusher)
		for i := 0; i < 6; i++ {
			fmt.Fprintf(w, "data: event-%d\n\n", i)
			flusher.Flush()
			time.Sleep(300 * time.Millisecond)
		}
	}))
	t.Cleanup(backend.Close)
	dir := writeAuthzKeys(t)
	// Both timeouts are shorter than the total stream duration (about
	// 1.8 s); a global deadline would cut the stream.
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"read_header_timeout_seconds":1,"idle_timeout_seconds":1},"routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]}`, backend.URL)
	_, _, base := startGatewayWithConfig(t, dir, cfgText)

	resp := getWithKeyOrFail(t, base, "/api/stream", authzLLMKey)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
	scanner := bufio.NewScanner(resp.Body)
	count := 0
	for scanner.Scan() {
		line := scanner.Text()
		if strings.HasPrefix(line, "data: event-") {
			count++
		}
	}
	if err := scanner.Err(); err != nil {
		t.Fatalf("stream aborted early: %v", err)
	}
	if count != 6 {
		t.Fatalf("received %d events, want 6 (stream must survive short timeouts)", count)
	}
}

// TestGracefulShutdownReleasesQueuedRequests verifies the shutdown
// sequence: queued scheduler requests are released with 503, running
// requests finish within the window, new requests are rejected and all
// scheduler timers are stopped.
func TestGracefulShutdownReleasesQueuedRequests(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","http":{"shutdown_timeout_seconds":5},"routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}],"resource_pools":{"p":{"requests_per_minute":0,"burst":0,"max_concurrent":1}}}`, backend.URL)
	gw, srv, base := startGatewayWithConfig(t, dir, cfgText)

	// One running request occupying the only slot, one queued request.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyURL(t, base, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)
	queued := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyURL(t, base, "/api/x", authzLLMKey)
		queued <- asyncResult{resp, err}
	}()
	assertStillPending(t, queued)

	// Start the shutdown; the queued request must be released with 503.
	shutdownErr := make(chan error, 1)
	go func() { shutdownErr <- gw.gracefulShutdown(srv, 5*time.Second) }()
	select {
	case res := <-queued:
		if res.err != nil {
			t.Fatalf("queued request failed: %v", res.err)
		}
		defer res.resp.Body.Close()
		if res.resp.StatusCode != http.StatusServiceUnavailable {
			t.Fatalf("queued status = %d, want 503 (shutdown released the waiter)", res.resp.StatusCode)
		}
		body, _ := io.ReadAll(res.resp.Body)
		if string(body) != shutdownErrorBody {
			t.Errorf("queued body = %q, want %q", body, shutdownErrorBody)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("queued request was not released by the shutdown")
	}

	// The running request finishes within the window.
	st.releaseAll()
	select {
	case res := <-inFlight:
		if res.err != nil {
			t.Fatalf("in-flight request failed: %v", res.err)
		}
		res.resp.Body.Close()
		if res.resp.StatusCode != http.StatusOK {
			t.Fatalf("in-flight status = %d, want 200", res.resp.StatusCode)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("running request did not finish within the shutdown window")
	}
	select {
	case err := <-shutdownErr:
		if err != nil {
			t.Fatalf("gracefulShutdown: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("gracefulShutdown did not return")
	}

	// Complete scheduler cleanup: no timers, no waiters.
	gw.drainSchedulers() // idempotent; also proves repeated drain is safe
	for _, rt := range gw.routes {
		if rt.sched == nil {
			continue
		}
		rt.sched.mu.Lock()
		timer := rt.sched.timer
		queuedCount := rt.sched.queued
		rt.sched.mu.Unlock()
		if timer != nil {
			t.Error("scheduler timer still armed after shutdown")
		}
		if queuedCount != 0 {
			t.Errorf("scheduler still has %d queued requests after shutdown", queuedCount)
		}
	}
}

// TestShutdownFlagRejectsNewRequests verifies the handler-side shutdown
// rejection: once the shutdown flag is set, new requests are answered
// with 503 and the static JSON body without reaching the upstream.
func TestShutdownFlagRejectsNewRequests(t *testing.T) {
	backend, st := blockingBackend(t, "/never")
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]}`, backend.URL)
	gw, _, base := startGatewayWithConfig(t, dir, cfgText)

	gw.shuttingDown.Store(true)
	resp := getWithKeyOrFail(t, base, "/api/x", authzLLMKey)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503 (shutdown in progress)", resp.StatusCode)
	}
	body, _ := io.ReadAll(resp.Body)
	if string(body) != shutdownErrorBody {
		t.Errorf("body = %q, want %q", body, shutdownErrorBody)
	}
	if got := st.hitCount(); got != 0 {
		t.Errorf("backend saw %d requests, want 0", got)
	}
}

// TestGracefulShutdownForcesAfterWindow verifies that requests still
// running when the shutdown window elapsed are force-closed: the client
// request is aborted and the upstream call is cancelled.
func TestGracefulShutdownForcesAfterWindow(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]}`, backend.URL)
	gw, srv, base := startGatewayWithConfig(t, dir, cfgText)

	// A request that never completes on its own.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyURL(t, base, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	start := time.Now()
	err := gw.gracefulShutdown(srv, 300*time.Millisecond)
	elapsed := time.Since(start)
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("gracefulShutdown err = %v, want context.DeadlineExceeded (forced end)", err)
	}
	if elapsed > 3*time.Second {
		t.Errorf("forced shutdown took %v, want about the 300 ms window", elapsed)
	}
	// The running client request must have been aborted.
	select {
	case res := <-inFlight:
		if res.err == nil {
			res.resp.Body.Close()
			t.Fatal("in-flight request completed, want aborted by the forced shutdown")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the aborted request")
	}
	gw.closeUpstreamConnections()
}
