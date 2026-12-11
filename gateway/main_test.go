package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// startProxy launches the proxy handler (built exactly like main does) in
// front of the given upstream URL and returns the test server.
func startProxy(t *testing.T, upstream string) *httptest.Server {
	t.Helper()
	target, err := parseUpstream(upstream)
	if err != nil {
		t.Fatalf("parseUpstream(%q): %v", upstream, err)
	}
	srv := httptest.NewServer(newReverseProxy(target))
	t.Cleanup(srv.Close)
	return srv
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

	proxy := startProxy(t, backend.URL)
	resp, err := http.Get(proxy.URL + "/api/v1/items?search=go&page=2")
	if err != nil {
		t.Fatalf("GET through proxy: %v", err)
	}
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

	proxy := startProxy(t, backend.URL)
	payload := []byte(`{"name":"gateway","count":7}`)
	resp, err := http.Post(proxy.URL+"/submit", "application/json", bytes.NewReader(payload))
	if err != nil {
		t.Fatalf("POST through proxy: %v", err)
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

			proxy := startProxy(t, backend.URL)
			resp, err := http.Get(proxy.URL + "/probe")
			if err != nil {
				t.Fatalf("GET through proxy: %v", err)
			}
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

	proxy := startProxy(t, backend.URL)
	resp, err := http.Get(proxy.URL + "/blob")
	if err != nil {
		t.Fatalf("GET through proxy: %v", err)
	}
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

	proxy := startProxy(t, backend.URL)
	client := &http.Client{Timeout: 10 * time.Second}
	resp, err := client.Get(proxy.URL + "/events")
	if err != nil {
		t.Fatalf("GET /events: %v", err)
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
		<-r.Context().Done() // block until the client (via the proxy) disconnects
		close(upstreamCancelled)
	}))
	defer backend.Close()

	proxy := startProxy(t, backend.URL)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, proxy.URL+"/slow", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}

	go func() {
		time.Sleep(200 * time.Millisecond)
		cancel()
	}()
	// The timeout bounds the failure case: if cancellation never reached
	// the proxy, Do returns a timeout error instead of context.Canceled.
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

	proxy := startProxy(t, "http://"+addr)
	resp, err := http.Get(proxy.URL + "/anything")
	if err != nil {
		t.Fatalf("request to proxy: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusBadGateway {
		t.Fatalf("status = %d, want 502", resp.StatusCode)
	}
}

func TestParseUpstreamAcceptsValidURL(t *testing.T) {
	u, err := parseUpstream("http://127.0.0.1:8889")
	if err != nil {
		t.Fatalf("parseUpstream: %v", err)
	}
	if u.Scheme != "http" || u.Host != "127.0.0.1:8889" {
		t.Errorf("parsed = %v, want http://127.0.0.1:8889", u)
	}
}

func TestRunAbortsOnInvalidConfiguration(t *testing.T) {
	cases := []struct {
		name string
		args []string
	}{
		{"missing upstream flag", nil},
		{"empty upstream", []string{"--upstream", ""}},
		{"schemeless host", []string{"--upstream", "127.0.0.1:8889"}},
		{"wrong scheme", []string{"--upstream", "ftp://127.0.0.1:8889"}},
		{"missing host", []string{"--upstream", "http://"}},
		{"unparsable URL", []string{"--upstream", "http://[::1]:namedport"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if err := run(tc.args); err == nil {
				t.Fatalf("run(%v) = nil, want configuration error", tc.args)
			}
		})
	}
}
