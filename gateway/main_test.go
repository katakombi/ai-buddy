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
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Synthetic test keys for the gateway tests; they guard nothing real.
const (
	testKey       = "gw-test-key-not-for-production"
	secondTestKey = "gw-second-test-key-not-for-production"
)

// testDigest returns the hex SHA-256 digest of a synthetic test key.
func testDigest(key string) string {
	sum := sha256.Sum256([]byte(key))
	return hex.EncodeToString(sum[:])
}

// writeKeysFile writes an AI-Buddy-format key store holding SHA-256
// digests of the given plaintext test keys into dir and returns its path.
// With no keys it produces a valid empty store.
func writeKeysFile(t *testing.T, dir string, keys ...string) string {
	t.Helper()
	type entry struct {
		Label  string `json:"label"`
		SHA256 string `json:"sha256"`
	}
	store := struct {
		Version int     `json:"version"`
		Keys    []entry `json:"keys"`
	}{Version: 1, Keys: []entry{}}
	for i, key := range keys {
		store.Keys = append(store.Keys, entry{Label: fmt.Sprintf("test-%d", i), SHA256: testDigest(key)})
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
	cfgPath := filepath.Join(dir, "gateway.json")
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s}`, routesJSON)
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
	routes, err := buildRoutes(cfg)
	if err != nil {
		t.Fatalf("buildRoutes: %v", err)
	}
	srv := httptest.NewServer(newRouterHandler(routes, store))
	t.Cleanup(srv.Close)
	return srv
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
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("GET %s: %v", path, err)
	}
	return resp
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
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false}]`, backend.URL), []string{testKey})
	resp := getWithKey(t, gw, "/api/v1/items?search=go&page=2", testKey)
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)

	captured := <-got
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
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false}]`, backend.URL), []string{testKey})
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

	captured := <-got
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
				`[{"prefix":"/api","upstream":%q,"strip_prefix":false}]`, backend.URL), []string{testKey})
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
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false}]`, backend.URL), []string{testKey})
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
		<-release // hold the stream open until the test continues
		fmt.Fprint(w, "data: second\n\n")
		flusher.Flush()
		close(streamEnded)
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false}]`, backend.URL), []string{testKey})
	client := &http.Client{Timeout: 10 * time.Second}
	req, err := http.NewRequest(http.MethodGet, gw.URL+"/api/events", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+testKey)
	resp, err := client.Do(req)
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

	select {
	case <-firstWritten:
	case <-time.After(5 * time.Second):
		t.Fatal("backend never wrote the first event")
	}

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

	close(release)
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
	<-streamEnded
}

func TestClientCancellationPropagatesToUpstream(t *testing.T) {
	upstreamCancelled := make(chan struct{})
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		<-r.Context().Done() // block until the client (via the gateway) disconnects
		close(upstreamCancelled)
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false}]`, backend.URL), []string{testKey})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, gw.URL+"/api/slow", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+testKey)

	go func() {
		time.Sleep(200 * time.Millisecond)
		cancel()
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

	select {
	case <-upstreamCancelled:
	case <-time.After(5 * time.Second):
		t.Fatal("upstream did not observe the client cancellation")
	}
}

func TestUnreachableUpstreamReturns502(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("reserve port: %v", err)
	}
	addr := listener.Addr().String()
	listener.Close() // nothing listens on this port anymore

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":"http://%s","strip_prefix":false}]`, addr), []string{testKey})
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
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false},
		   {"prefix":"/asr","upstream":%q,"strip_prefix":false}]`,
		llm.URL, asr.URL), []string{testKey})

	resp := getWithKey(t, gw, "/llm/v1/models", testKey)
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK || string(body) != "llm" {
		t.Errorf("/llm/v1/models: status = %d, body = %q, want 200 / llm", resp.StatusCode, body)
	}
	if got := <-llmHits; got != "/llm/v1/models" {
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
	if got := <-asrHits; got != "/asr/v1/audio" {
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
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false}]`, backend.URL), []string{testKey})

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
		resp, err := http.Get(gw.URL + path)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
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
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false},
		   {"prefix":"/llm/v1","upstream":%q,"strip_prefix":false}]`,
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
		select {
		case got := <-tc.hits:
			if got != tc.path {
				t.Errorf("GET %s: backend saw %q", tc.path, got)
			}
		default:
			t.Errorf("GET %s: expected backend %s to be hit", tc.path, tc.want)
		}
		select {
		case got := <-tc.other:
			t.Errorf("GET %s: unexpected backend hit %q", tc.path, got)
		default:
		}
	}

	resp, err := http.Get(gw.URL + "/llmtest")
	if err != nil {
		t.Fatalf("GET /llmtest: %v", err)
	}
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
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false}]`, backend.URL), nil)

	for _, path := range []string{"/", "/other", "/ll", "/lm/v1", "/asr"} {
		resp, err := http.Get(gw.URL + path)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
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
		`[{"prefix":"/asr","upstream":%q,"strip_prefix":true},
		   {"prefix":"/llm","upstream":%q,"strip_prefix":false}]`,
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
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":true},
		   {"prefix":"/api","upstream":%q,"strip_prefix":false}]`,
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
		`[{"prefix":"/llm","upstream":%q,"strip_prefix":false},
		   {"prefix":"/asr","upstream":%q,"strip_prefix":true}]`,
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
	}
	for _, path := range rejected {
		resp, err := http.Get(gw.URL + path)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Errorf("GET %s: status = %d, want 400 (ambiguous path must not be routed)", path, resp.StatusCode)
		}
	}
	assertNoUpstreamCall(t, hits)

	// A double-encoded separator stays unrouted: it matches no prefix and
	// must never reach the backend either.
	resp, err := http.Get(gw.URL + "/llm%252Fv1/models")
	if err != nil {
		t.Fatalf("GET double-encoded path: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode == http.StatusOK {
		t.Errorf("GET /llm%%252Fv1/models: status = 200, backend must not be reachable via double encoding")
	}
	assertNoUpstreamCall(t, hits)
}

func TestRunAbortsOnInvalidConfiguration(t *testing.T) {
	dir := t.TempDir()
	invalidPath := filepath.Join(dir, "invalid.json")
	if err := os.WriteFile(invalidPath, []byte(`{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[]}`), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	noKeysField := filepath.Join(dir, "nokeysfield.json")
	if err := os.WriteFile(noKeysField, []byte(`{"listen":"127.0.0.1:8080","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:9","strip_prefix":false}]}`), 0o600); err != nil {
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
