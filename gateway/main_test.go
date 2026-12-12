package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// Synthetic test keys for the gateway tests; they guard nothing real.
const (
	testKey       = "gw-test-key-not-for-production"
	secondTestKey = "gw-second-test-key-not-for-production"

	// testProfileName is the profile the default test helpers assign to
	// their keys; it carries testPrivilege, which every default test
	// route requires, so existing forwarding tests keep working.
	testProfileName = "test"
	testPrivilege   = "service.test"
)

// testDigest returns the hex SHA-256 digest of a synthetic test key.
func testDigest(key string) string {
	sum := sha256.Sum256([]byte(key))
	return hex.EncodeToString(sum[:])
}

// writeKeysFile writes an AI-Buddy-format key store holding SHA-256
// digests of the given plaintext test keys into dir and returns its path.
// Every key is assigned to the default profile, which carries
// testPrivilege. With no keys it produces a valid empty store.
func writeKeysFile(t *testing.T, dir string, keys ...string) string {
	t.Helper()
	type entry struct {
		Label   string `json:"label"`
		SHA256  string `json:"sha256"`
		Profile string `json:"profile"`
	}
	type profile struct {
		Privileges []string `json:"privileges"`
	}
	store := struct {
		Version  int                `json:"version"`
		Profiles map[string]profile `json:"profiles"`
		Keys     []entry            `json:"keys"`
	}{
		Version:  1,
		Profiles: map[string]profile{testProfileName: {Privileges: []string{testPrivilege}}},
		Keys:     []entry{},
	}
	for i, key := range keys {
		store.Keys = append(store.Keys, entry{Label: fmt.Sprintf("test-%d", i), SHA256: testDigest(key), Profile: testProfileName})
	}
	data, err := json.Marshal(store)
	if err != nil {
		t.Fatalf("marshal keys: %v", err)
	}
	path := filepath.Join(dir, "keys.json")
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatalf("write keys file: %v", err)
	}
	return path
}

// writeConfigFile writes content to a temporary config file and returns
// its path.
func writeConfigFile(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "gateway.json")
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatalf("write config file: %v", err)
	}
	return path
}

// startGateway writes a configuration whose relative keys_file resolves
// next to the config file, loads the key store with the given plaintext
// test keys, compiles the routes and serves them through an httptest
// server. routesJSON is the JSON array of route objects.
func startGateway(t *testing.T, routesJSON string, keys []string) *httptest.Server {
	t.Helper()
	dir := t.TempDir()
	writeKeysFile(t, dir, keys...)
	return serveGateway(t, dir, routesJSON)
}

// serveGateway loads the configuration and key store in dir (the relative
// keys_file resolves against the config file) and serves the compiled
// routes through an httptest server. The configuration trusts no proxy.
func serveGateway(t *testing.T, dir, routesJSON string) *httptest.Server {
	t.Helper()
	return serveGatewayWithConfig(t, dir, fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s}`, routesJSON))
}

// serveGatewayWithConfig serves a gateway from a complete configuration
// JSON text; the keys_file resolves against dir.
func serveGatewayWithConfig(t *testing.T, dir, cfgText string) *httptest.Server {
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
	routes, _, err := buildRoutes(cfg)
	if err != nil {
		t.Fatalf("buildRoutes: %v", err)
	}
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)
	srv := httptest.NewServer((&gateway{routes: routes, store: active, trustedProxies: cfg.trustedPrefixes}).handler())
	t.Cleanup(srv.Close)
	return srv
}

// testHTTPClient bounds every plain test request so a broken expectation
// cannot hang the suite indefinitely.
var testHTTPClient = &http.Client{Timeout: 10 * time.Second}

// waitFor reads one value from ch, failing the test if nothing arrives in
// time, so a missing expectation cannot block the whole suite.
func waitFor[T any](t *testing.T, ch <-chan T, timeout time.Duration, what string) T {
	t.Helper()
	select {
	case v := <-ch:
		return v
	case <-time.After(timeout):
		t.Fatalf("timed out after %v waiting for %s", timeout, what)
		var zero T
		return zero
	}
}

// doGet performs a bounded GET request and fails the test on transport errors.
func doGet(t *testing.T, url string) *http.Response {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, url, nil)
	if err != nil {
		t.Fatalf("build GET %s: %v", url, err)
	}
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("GET %s: %v", url, err)
	}
	return resp
}

// getWithKey performs an authenticated GET with an Authorization: Bearer
// header and fails the test on transport errors.
func getWithKey(t *testing.T, srv *httptest.Server, path, key string) *http.Response {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, srv.URL+path, nil)
	if err != nil {
		t.Fatalf("build request %s: %v", path, err)
	}
	req.Header.Set("Authorization", "Bearer "+key)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("GET %s: %v", path, err)
	}
	return resp
}

// getWithKeyAsync performs the same authenticated GET as getWithKey but
// reports transport errors to the caller instead of failing the test,
// so it can run in a goroutine whose request may block or be released
// later.
func getWithKeyAsync(t *testing.T, srv *httptest.Server, path, key string) (*http.Response, error) {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, srv.URL+path, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+key)
	return testHTTPClient.Do(req)
}

// assertNoUpstreamCall fails the test if the backend handler was invoked.
func assertNoUpstreamCall(t *testing.T, hits <-chan string) {
	t.Helper()
	select {
	case p := <-hits:
		t.Fatalf("upstream must not be called, saw request %q", p)
	default:
	}
}

// capturedRequest carries request details from the backend handler
// goroutine to the test goroutine without data races.
type capturedRequest struct {
	method      string
	path        string
	query       string
	body        []byte
	contentType string
}

func TestGetWithQueryParameters(t *testing.T) {
	got := make(chan capturedRequest, 1)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		got <- capturedRequest{
			method: r.Method, path: r.URL.Path, query: r.URL.RawQuery, body: body,
		}
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})
	resp := getWithKey(t, gw, "/api/v1/items?search=go&page=2", testKey)
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)

	captured := waitFor(t, got, 5*time.Second, "captured backend request")
	if captured.method != http.MethodGet {
		t.Errorf("method = %q, want GET", captured.method)
	}
	if captured.path != "/api/v1/items" {
		t.Errorf("path = %q, want /api/v1/items", captured.path)
	}
	if captured.query != "search=go&page=2" {
		t.Errorf("query = %q, want search=go&page=2", captured.query)
	}
	if resp.StatusCode != http.StatusOK || string(body) != "ok" {
		t.Errorf("status = %d, body = %q, want 200 / ok", resp.StatusCode, body)
	}
}

func TestPostJSONBody(t *testing.T) {
	got := make(chan capturedRequest, 1)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		got <- capturedRequest{
			method: r.Method, path: r.URL.Path, body: body,
			contentType: r.Header.Get("Content-Type"),
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"echo":true}`)
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})
	payload := []byte(`{"name":"gateway","count":7}`)
	req, err := http.NewRequest(http.MethodPost, gw.URL+"/api/submit", bytes.NewReader(payload))
	if err != nil {
		t.Fatalf("build POST: %v", err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+testKey)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("POST through gateway: %v", err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)

	captured := waitFor(t, got, 5*time.Second, "captured backend request")
	if captured.method != http.MethodPost {
		t.Errorf("method = %q, want POST", captured.method)
	}
	if !bytes.Equal(captured.body, payload) {
		t.Errorf("body = %q, want %q", captured.body, payload)
	}
	if captured.contentType != "application/json" {
		t.Errorf("content-type = %q, want application/json", captured.contentType)
	}
	var decoded struct {
		Name  string `json:"name"`
		Count int    `json:"count"`
	}
	if err := json.Unmarshal(captured.body, &decoded); err != nil {
		t.Fatalf("upstream body is not valid JSON: %v", err)
	}
	if decoded.Name != "gateway" || decoded.Count != 7 {
		t.Errorf("decoded = %+v, want {gateway 7}", decoded)
	}
	if string(body) != `{"echo":true}` {
		t.Errorf("response body = %q, want %q", body, `{"echo":true}`)
	}
}

func TestUpstreamStatusCodePassthrough(t *testing.T) {
	codes := []int{
		http.StatusBadRequest,
		http.StatusTeapot,
		http.StatusInternalServerError,
		http.StatusServiceUnavailable,
	}
	for _, code := range codes {
		t.Run(http.StatusText(code), func(t *testing.T) {
			backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.WriteHeader(code)
				fmt.Fprintf(w, "status %d", code)
			}))
			defer backend.Close()

			gw := startGateway(t, fmt.Sprintf(
				`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})
			resp := getWithKey(t, gw, "/api/probe", testKey)
			defer resp.Body.Close()
			body, _ := io.ReadAll(resp.Body)

			if resp.StatusCode != code {
				t.Errorf("status = %d, want %d", resp.StatusCode, code)
			}
			if want := fmt.Sprintf("status %d", code); string(body) != want {
				t.Errorf("body = %q, want %q", body, want)
			}
		})
	}
}

func TestBinaryResponseUnchanged(t *testing.T) {
	want := []byte{0x00, 0x01, 0x02, 0xFE, 0xFF, 0x7F, 0x80, 'g', 'o', 0x00, 0xAB, 0xCD, 0xEF}
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/octet-stream")
		w.Write(want)
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})
	resp := getWithKey(t, gw, "/api/blob", testKey)
	defer resp.Body.Close()
	got, _ := io.ReadAll(resp.Body)

	if !bytes.Equal(got, want) {
		t.Errorf("binary response changed:\n got %v\nwant %v", got, want)
	}
}

func TestSSEFirstEventArrivesBeforeStreamEnd(t *testing.T) {
	firstWritten := make(chan struct{})
	release := make(chan struct{})
	streamEnded := make(chan struct{})
	var releaseOnce sync.Once
	unblockBackend := func() { releaseOnce.Do(func() { close(release) }) }
	// Release the backend even if the test aborts early, so its response
	// can finish and the test server can close without hanging.
	t.Cleanup(unblockBackend)

	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		w.Header().Set("Cache-Control", "no-cache")
		w.WriteHeader(http.StatusOK)
		flusher, ok := w.(http.Flusher)
		if !ok {
			t.Error("backend response writer is not a flusher")
			return
		}
		fmt.Fprint(w, "data: first\n\n")
		flusher.Flush()
		close(firstWritten)
		// Hold the stream open until the test continues; also unblock
		// when the client (via the gateway) disconnects.
		select {
		case <-release:
		case <-r.Context().Done():
			return
		}
		fmt.Fprint(w, "data: second\n\n")
		flusher.Flush()
		close(streamEnded)
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})
	req, err := http.NewRequest(http.MethodGet, gw.URL+"/api/events", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+testKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("GET /api/events: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
	if ct := resp.Header.Get("Content-Type"); !strings.HasPrefix(ct, "text/event-stream") {
		t.Errorf("content-type = %q, want text/event-stream", ct)
	}

	waitFor(t, firstWritten, 5*time.Second, "the first event")

	// A buffering proxy would block here until the stream ends (or the
	// client timeout fires); an unbuffered one returns the first event now.
	reader := bufio.NewReader(resp.Body)
	line, err := reader.ReadString('\n')
	if err != nil {
		t.Fatalf("reading first SSE event: %v (proxy seems to buffer)", err)
	}
	if strings.TrimRight(line, "\n") != "data: first" {
		t.Errorf("first line = %q, want %q", line, "data: first")
	}
	// Consume the blank line that terminates the first event.
	if line, err = reader.ReadString('\n'); err != nil || line != "\n" {
		t.Fatalf("reading event separator: line = %q, err = %v", line, err)
	}

	// The backend is still blocked on release, so the upstream stream must
	// not have ended when the client already holds the first event.
	select {
	case <-streamEnded:
		t.Fatal("upstream stream ended before the client received the first event")
	default:
	}

	unblockBackend()
	line, err = reader.ReadString('\n')
	if err != nil {
		t.Fatalf("reading second SSE event: %v", err)
	}
	if strings.TrimRight(line, "\n") != "data: second" {
		t.Errorf("second line = %q, want %q", line, "data: second")
	}
	if line, err = reader.ReadString('\n'); err != nil || line != "\n" {
		t.Fatalf("reading second event separator: line = %q, err = %v", line, err)
	}
	waitFor(t, streamEnded, 5*time.Second, "the stream end")
}

func TestClientCancellationPropagatesToUpstream(t *testing.T) {
	started := make(chan struct{})
	upstreamCancelled := make(chan struct{}, 1) // buffered: never blocks the handler
	var startedOnce sync.Once
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		startedOnce.Do(func() { close(started) })
		<-r.Context().Done() // block until the client (via the gateway) disconnects
		upstreamCancelled <- struct{}{}
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, gw.URL+"/api/slow", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+testKey)

	// Cancel once the backend confirms it received the request, so the
	// cancellation travels through an established proxy path.
	go func() {
		select {
		case <-started:
			cancel()
		case <-time.After(5 * time.Second):
			// The request times out on its own; the assertions below
			// report the real problem.
		}
	}()
	// The timeout bounds the failure case: if cancellation never reached
	// the gateway, Do returns a timeout error instead of context.Canceled.
	client := &http.Client{Timeout: 5 * time.Second}
	resp, err := client.Do(req)
	if err == nil {
		resp.Body.Close()
		t.Fatal("expected request error after client cancellation")
	}
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("error = %v, want context.Canceled (cancellation did not propagate)", err)
	}

	waitFor(t, upstreamCancelled, 5*time.Second, "upstream cancellation")
}

func TestUnreachableUpstreamReturns502(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("reserve port: %v", err)
	}
	addr := listener.Addr().String()
	listener.Close() // nothing listens on this port anymore

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":"http://%s","strip_prefix":false,"required_privilege":"service.test"}]`, addr), []string{testKey})
	resp := getWithKey(t, gw, "/api/anything", testKey)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusBadGateway {
		t.Fatalf("status = %d, want 502", resp.StatusCode)
	}
}

// ---------------------------------------------------------------------------
// Routing tests (task 03)
// ---------------------------------------------------------------------------

func TestRoutingToTwoBackends(t *testing.T) {
	llmHits := make(chan string, 8)
	asrHits := make(chan string, 8)
	llm := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		llmHits <- r.URL.Path
		fmt.Fprint(w, "llm")
	}))
	defer llm.Close()
	asr := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		asrHits <- r.URL.Path
		fmt.Fprint(w, "asr")
	}))
	defer asr.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"},
		   {"prefix":"/asr","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`,
		llm.URL, asr.URL), []string{testKey})

	resp := getWithKey(t, gw, "/llm/v1/models", testKey)
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK || string(body) != "llm" {
		t.Errorf("/llm/v1/models: status = %d, body = %q, want 200 / llm", resp.StatusCode, body)
	}
	if got := waitFor(t, llmHits, 5*time.Second, "llm backend hit"); got != "/llm/v1/models" {
		t.Errorf("llm backend saw path %q, want /llm/v1/models", got)
	}
	select {
	case p := <-asrHits:
		t.Errorf("asr backend must not see the /llm request, got %q", p)
	default:
	}

	resp = getWithKey(t, gw, "/asr/v1/audio", testKey)
	body, _ = io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK || string(body) != "asr" {
		t.Errorf("/asr/v1/audio: status = %d, body = %q, want 200 / asr", resp.StatusCode, body)
	}
	if got := waitFor(t, asrHits, 5*time.Second, "asr backend hit"); got != "/asr/v1/audio" {
		t.Errorf("asr backend saw path %q, want /asr/v1/audio", got)
	}
}

func TestExactPrefixMatching(t *testing.T) {
	hits := make(chan string, 16)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits <- r.URL.Path
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})

	matching := []string{"/llm", "/llm/", "/llm/v1/models"}
	for _, path := range matching {
		resp := getWithKey(t, gw, path, testKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Errorf("GET %s: status = %d, want 200", path, resp.StatusCode)
		}
	}

	// Unknown routes stay 404 even without credentials (route matching
	// happens before authentication).
	nonMatching := []string{"/llmtest", "/llmx", "/lm", "/LLM", "/", "/api/llm"}
	for _, path := range nonMatching {
		resp := doGet(t, gw.URL+path)
		resp.Body.Close()
		if resp.StatusCode != http.StatusNotFound {
			t.Errorf("GET %s: status = %d, want 404 (segment boundary violated)", path, resp.StatusCode)
		}
	}

	if len(hits) != len(matching) {
		t.Errorf("backend saw %d requests, want %d", len(hits), len(matching))
	}
	close(hits)
	for p := range hits {
		t.Logf("backend hit: %s", p)
	}
}

func TestLongestPrefixWins(t *testing.T) {
	aHits := make(chan string, 8)
	bHits := make(chan string, 8)
	backendA := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		aHits <- r.URL.Path
		fmt.Fprint(w, "A")
	}))
	defer backendA.Close()
	backendB := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		bHits <- r.URL.Path
		fmt.Fprint(w, "B")
	}))
	defer backendB.Close()

	// Configured shortest-first on purpose: buildRoutes must sort by
	// prefix length so the longest match wins regardless of file order.
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"},
		   {"prefix":"/llm/v1","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`,
		backendA.URL, backendB.URL), []string{testKey})

	cases := []struct {
		path  string
		want  string
		hits  chan string
		other chan string
	}{
		{"/llm", "A", aHits, bHits},
		{"/llm/v1", "B", bHits, aHits},
		{"/llm/v1/models", "B", bHits, aHits},
		{"/llm/v2/models", "A", aHits, bHits},
	}
	for _, tc := range cases {
		resp := getWithKey(t, gw, tc.path, testKey)
		body, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK || string(body) != tc.want {
			t.Errorf("GET %s: status = %d, body = %q, want 200 / %s", tc.path, resp.StatusCode, body, tc.want)
		}
		got := waitFor(t, tc.hits, 5*time.Second, "backend hit for "+tc.path)
		if got != tc.path {
			t.Errorf("GET %s: backend saw %q", tc.path, got)
		}
		select {
		case got := <-tc.other:
			t.Errorf("GET %s: unexpected backend hit %q", tc.path, got)
		default:
		}
	}

	resp := doGet(t, gw.URL+"/llmtest")
	resp.Body.Close()
	if resp.StatusCode != http.StatusNotFound {
		t.Errorf("GET /llmtest: status = %d, want 404", resp.StatusCode)
	}
}

func TestUnknownRouteReturns404(t *testing.T) {
	hits := make(chan string, 8)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits <- r.URL.Path
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()

	// Empty key store on purpose: unknown routes must answer 404 without
	// ever consulting the key store.
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), nil)

	for _, path := range []string{"/", "/other", "/ll", "/lm/v1", "/asr"} {
		resp := doGet(t, gw.URL+path)
		resp.Body.Close()
		if resp.StatusCode != http.StatusNotFound {
			t.Errorf("GET %s: status = %d, want 404", path, resp.StatusCode)
		}
	}
	assertNoUpstreamCall(t, hits)
}

func TestStripPrefix(t *testing.T) {
	hits := make(chan string, 16)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits <- r.URL.Path
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/asr","upstream":%q,"strip_prefix":true,"required_privilege":"service.test"},
		   {"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`,
		backend.URL, backend.URL), []string{testKey})

	cases := []struct {
		request string
		want    string
	}{
		{"/asr/v1/audio/transcriptions", "/v1/audio/transcriptions"},
		{"/asr", "/"},
		{"/asr/", "/"},
		{"/llm/v1/models", "/llm/v1/models"},
	}
	for _, tc := range cases {
		resp := getWithKey(t, gw, tc.request, testKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Errorf("GET %s: status = %d, want 200", tc.request, resp.StatusCode)
		}
		select {
		case got := <-hits:
			if got != tc.want {
				t.Errorf("GET %s: upstream saw %q, want %q", tc.request, got, tc.want)
			}
		default:
			t.Errorf("GET %s: backend was not hit", tc.request)
		}
	}
}

func TestQueryParametersPreserved(t *testing.T) {
	type captured struct {
		path  string
		query string
	}
	hits := make(chan captured, 16)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits <- captured{path: r.URL.Path, query: r.URL.RawQuery}
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":true,"required_privilege":"service.test"},
		   {"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`,
		backend.URL, backend.URL), []string{testKey})

	cases := []struct {
		request   string
		wantPath  string
		wantQuery string
	}{
		{"/llm/v1/models?search=go&page=2", "/v1/models", "search=go&page=2"},
		{"/llm/v1/models", "/v1/models", ""},
		{"/api/items?a=1", "/api/items", "a=1"},
	}
	for _, tc := range cases {
		resp := getWithKey(t, gw, tc.request, testKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Errorf("GET %s: status = %d, want 200", tc.request, resp.StatusCode)
		}
		select {
		case got := <-hits:
			if got.path != tc.wantPath || got.query != tc.wantQuery {
				t.Errorf("GET %s: upstream saw path %q query %q, want %q / %q",
					tc.request, got.path, got.query, tc.wantPath, tc.wantQuery)
			}
		default:
			t.Errorf("GET %s: backend was not hit", tc.request)
		}
	}
}

func TestAmbiguousPathsRejected(t *testing.T) {
	hits := make(chan string, 16)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits <- r.URL.Path
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"},
		   {"prefix":"/asr","upstream":%q,"strip_prefix":true,"required_privilege":"service.test"}]`,
		backend.URL, backend.URL), nil)

	rejected := []string{
		"/llm%2Fv1/models",     // encoded separator, uppercase hex
		"/llm%2fv1/models",     // encoded separator, lowercase hex
		"/llm%5Ctest",          // encoded backslash
		"/asr/%2Fetc%2Fpasswd", // encoded separators in a strip route
		"/llm/../secret",       // literal dot segment
		"/llm/./models",        // literal dot segment
		"/asr/..%2Fllm/models", // dot segment plus encoded separator
		"/llm/%2E%2E/secret",   // encoded dot segment
		"/llm/%2e/secret",      // encoded single dot, lowercase
		"//llm/v1/models",      // leading double slash
		"/llm//v1/models",      // double slash inside the path
		"/llm%00x",             // encoded NUL byte
		"/llm%252Fv1/models",   // double-encoded separator
		"/llm%252e%252e/x",     // double-encoded dot segment
	}
	for _, path := range rejected {
		resp := doGet(t, gw.URL+path)
		resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Errorf("GET %s: status = %d, want 400 (ambiguous path must not be routed)", path, resp.StatusCode)
		}
	}
	assertNoUpstreamCall(t, hits)
}

// TestOverlappingRoutesAndAmbiguousPaths checks overlapping routes
// (/llm and /llm/admin) together with the hardened ambiguity rules: every
// ambiguous path must be answered with HTTP 400 and must never reach
// either backend.
func TestOverlappingRoutesAndAmbiguousPaths(t *testing.T) {
	llmHits := make(chan string, 16)
	adminHits := make(chan string, 16)
	llm := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		llmHits <- r.URL.Path
		fmt.Fprint(w, "llm")
	}))
	defer llm.Close()
	admin := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		adminHits <- r.URL.Path
		fmt.Fprint(w, "admin")
	}))
	defer admin.Close()

	// Configured shortest-first on purpose: buildRoutes must sort by
	// prefix length so /llm/admin wins inside its subtree.
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"},
		   {"prefix":"/llm/admin","upstream":%q,"strip_prefix":true,"required_privilege":"service.test"}]`,
		llm.URL, admin.URL), []string{testKey})

	cases := []struct {
		request  string
		wantBody string
		wantPath string
		hits     chan string
		other    chan string
	}{
		{"/llm/admin/users", "admin", "/users", adminHits, llmHits},
		{"/llm/admin", "admin", "/", adminHits, llmHits},
		{"/llm/admin/", "admin", "/", adminHits, llmHits},
		{"/llm/v1/models", "llm", "/llm/v1/models", llmHits, adminHits},
		{"/llm/adminter", "llm", "/llm/adminter", llmHits, adminHits},
	}
	for _, tc := range cases {
		resp := getWithKey(t, gw, tc.request, testKey)
		body, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK || string(body) != tc.wantBody {
			t.Errorf("GET %s: status = %d, body = %q, want 200 / %s", tc.request, resp.StatusCode, body, tc.wantBody)
		}
		got := waitFor(t, tc.hits, 5*time.Second, "backend hit for "+tc.request)
		if got != tc.wantPath {
			t.Errorf("GET %s: backend saw path %q, want %q", tc.request, got, tc.wantPath)
		}
		select {
		case p := <-tc.other:
			t.Errorf("GET %s: unexpected hit on the other backend: %q", tc.request, p)
		default:
		}
	}

	// Drain the positive-case hits before the ambiguous phase.
	drain := func(ch chan string) {
		for {
			select {
			case <-ch:
			default:
				return
			}
		}
	}
	drain(llmHits)
	drain(adminHits)

	ambiguous := []string{
		"//llm/admin",        // leading double slash
		"/llm//admin",        // double slash at the route boundary
		"/llm/admin//users",  // double slash inside the subtree
		"/llm%2Fadmin",       // encoded separator
		"/llm/admin%2Fusers", // encoded separator inside the subtree
		"/llm%252Fadmin",     // double-encoded separator
		"/llm/./admin",       // dot segment
		"/llm/admin/..",      // dot segment
		"/llm/%2E%2E/admin",  // encoded dot segment
		"/llm/admin%00x",     // encoded NUL byte
		"/llm%5Cadmin",       // encoded backslash
	}
	for _, path := range ambiguous {
		resp := doGet(t, gw.URL+path)
		resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Errorf("GET %s: status = %d, want 400", path, resp.StatusCode)
		}
	}
	assertNoUpstreamCall(t, llmHits)
	assertNoUpstreamCall(t, adminHits)
}

// TestAmbiguousPathUnit checks the ambiguity predicate directly, including
// constructs that cannot travel through a normal HTTP request line.
func TestAmbiguousPathUnit(t *testing.T) {
	plain := []struct {
		path string
		want bool
	}{
		{"/llm/v1/models", false},
		{"/llm/café", false}, // raw non-ASCII stays routable
		{"//llm/x", true},
		{"/llm//x", true},
		{"/llm/../x", true},
		{"/llm/./x", true},
		{`/llm\x`, true},
		{"/llm\x01x", true}, // control character
		{"/llm\x7fx", true}, // DEL
		{"/llm x", true},    // whitespace
	}
	for _, tc := range plain {
		u := &url.URL{Path: tc.path}
		if got := ambiguousPath(u); got != tc.want {
			t.Errorf("ambiguousPath(Path=%q) = %v, want %v", tc.path, got, tc.want)
		}
	}

	// Any wire encoding is rejected outright (conservative rule).
	encoded := []struct{ raw, path string }{
		{"/llm%2Fx", "/llm/x"},       // encoded separator
		{"/llm%252Fx", "/llm%2Fx"},   // double-encoded separator
		{"/llm%00x", "/llm\x00x"},    // encoded NUL (RawPath empty per Go parsing)
		{"/llm%2e%2e/x", "/llm../x"}, // encoded dot segment
	}
	for _, tc := range encoded {
		u := &url.URL{Path: tc.path, RawPath: tc.raw}
		if !ambiguousPath(u) {
			t.Errorf("ambiguousPath(raw=%q) = false, want true", tc.raw)
		}
	}

	// A literal percent sign in the decoded path is rejected too.
	if !ambiguousPath(&url.URL{Path: "/llm%2Fx"}) {
		t.Error("literal % in path must be rejected")
	}
	if !ambiguousPath(nil) {
		t.Error("nil URL must be ambiguous")
	}
}

// TestAmbiguousDecodedPath checks the decoded-path predicate that also
// guards the post-strip result.
func TestAmbiguousDecodedPath(t *testing.T) {
	cases := []struct {
		path string
		want bool
	}{
		{"/v1/models", false},
		{"/", false},
		{"/llm/café", false},
		{"//x", true},
		{"/x//y", true},
		{"/.", true},
		{"/..", true},
		{"/x/../y", true},
		{`\x`, true},
		{"/x\x00y", true},
		{"/x\x1By", true},
		{"/x\x7Fy", true},
		{"/x y", true},
	}
	for _, tc := range cases {
		if got := ambiguousDecodedPath(tc.path); got != tc.want {
			t.Errorf("ambiguousDecodedPath(%q) = %v, want %v", tc.path, got, tc.want)
		}
	}
}

// TestClientHeadersStrippedBeforeUpstream verifies that forwarding
// metadata and credentials never reach the upstream, that unrelated
// headers survive and that the upstream sees its own host.
func TestClientHeadersStrippedBeforeUpstream(t *testing.T) {
	type captured struct {
		host   string
		header http.Header
		path   string
	}
	got := make(chan captured, 4)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got <- captured{host: r.Host, header: r.Header.Clone(), path: r.URL.Path}
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()
	backendHost := strings.TrimPrefix(backend.URL, "http://")

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})
	req, err := http.NewRequest(http.MethodGet, gw.URL+"/api/v1/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+testKey)
	for name, value := range map[string]string{
		"Forwarded":          "for=203.0.113.9;proto=https",
		"X-Forwarded-For":    "203.0.113.9",
		"X-Forwarded-Host":   "evil.example",
		"X-Forwarded-Proto":  "https",
		"X-Forwarded-Port":   "443",
		"X-Forwarded-Prefix": "/injected",
		"X-Real-IP":          "203.0.113.9",
		"X-AI-Buddy-User":    "alice",
		"X-AI-Buddy-Roles":   "admin",
		"X-Trace":            "keepme",
	} {
		req.Header.Set(name, value)
	}
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("GET through gateway: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}

	c := waitFor(t, got, 5*time.Second, "captured backend request")
	if c.host != backendHost {
		t.Errorf("upstream Host = %q, want the target host %q", c.host, backendHost)
	}
	if c.path != "/api/v1/x" {
		t.Errorf("upstream path = %q, want /api/v1/x", c.path)
	}
	for _, name := range []string{
		"Authorization", "Forwarded",
		"X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
		"X-Forwarded-Port", "X-Forwarded-Prefix",
		"X-Real-Ip", "X-Ai-Buddy-User", "X-Ai-Buddy-Roles",
	} {
		if v := c.header.Get(name); v != "" {
			t.Errorf("upstream saw %s: %q, want it stripped", name, v)
		}
	}
	if v := c.header.Get("X-Trace"); v != "keepme" {
		t.Errorf("unrelated header X-Trace = %q, want keepme", v)
	}

	// A second request authenticated via X-API-Key proves that credential
	// header is stripped too. (It cannot travel together with the Bearer
	// header — both mechanisms at once are rejected at authentication.)
	req2, err := http.NewRequest(http.MethodGet, gw.URL+"/api/v1/y", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req2.Header.Set("X-API-Key", testKey)
	req2.Header.Set("X-Forwarded-For", "203.0.113.9")
	req2.Header.Set("X-Trace", "keepme2")
	resp2, err := testHTTPClient.Do(req2)
	if err != nil {
		t.Fatalf("GET through gateway: %v", err)
	}
	resp2.Body.Close()
	if resp2.StatusCode != http.StatusOK {
		t.Fatalf("second request: status = %d, want 200", resp2.StatusCode)
	}
	c2 := waitFor(t, got, 5*time.Second, "captured second backend request")
	if v := c2.header.Get("X-Api-Key"); v != "" {
		t.Errorf("upstream saw X-API-Key: %q, want it stripped", v)
	}
	if v := c2.header.Get("X-Forwarded-For"); v != "" {
		t.Errorf("upstream saw X-Forwarded-For: %q, want it stripped", v)
	}
	if v := c2.header.Get("X-Trace"); v != "keepme2" {
		t.Errorf("unrelated header X-Trace = %q, want keepme2", v)
	}
}

// TestStripClientHeadersCaseInsensitive checks the header categories
// independently of name casing.
func TestStripClientHeadersCaseInsensitive(t *testing.T) {
	h := http.Header{}
	h["x-forwarded-for"] = []string{"1.2.3.4"}
	h["FORWARDED"] = []string{"for=1"}
	h["X-Real-Ip"] = []string{"1.2.3.4"}
	h["x-ai-buddy-user"] = []string{"alice"}
	h["Authorization"] = []string{"Bearer x"}
	h["X-API-Key"] = []string{"y"}
	h["Content-Type"] = []string{"application/json"}
	h["X-Trace"] = []string{"keepme"}

	stripClientHeaders(h)

	for _, name := range []string{"x-forwarded-for", "FORWARDED", "X-Real-Ip", "x-ai-buddy-user", "Authorization", "X-API-Key"} {
		if len(h[name]) > 0 {
			t.Errorf("header %q survived stripping", name)
		}
	}
	if len(h["Content-Type"]) != 1 || len(h["X-Trace"]) != 1 {
		t.Error("unrelated headers must survive stripping")
	}
}

func TestRunAbortsOnInvalidConfiguration(t *testing.T) {
	dir := t.TempDir()
	invalidPath := filepath.Join(dir, "invalid.json")
	if err := os.WriteFile(invalidPath, []byte(`{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	noKeysField := filepath.Join(dir, "nokeysfield.json")
	if err := os.WriteFile(noKeysField, []byte(`{"listen":"127.0.0.1:8080","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:9","strip_prefix":false,"required_privilege":"service.test"}]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}

	cases := []struct {
		name string
		args []string
	}{
		{"missing config flag", nil},
		{"empty config flag", []string{"--config", ""}},
		{"unknown flag", []string{"--nope", "x"}},
		{"missing config file", []string{"--config", filepath.Join(dir, "nope.json")}},
		{"invalid config content", []string{"--config", invalidPath}},
		{"missing keys_file field", []string{"--config", noKeysField}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if err := run(tc.args); err == nil {
				t.Fatalf("run(%v) = nil, want configuration error", tc.args)
			}
		})
	}
}
