package main

import (
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
)

// The client-IP tests use the documentation address ranges TEST-NET-3
// (203.0.113.0/24) and TEST-NET-2 (198.51.100.0/24) for forwarded
// client addresses; 127.0.0.1/32 stands in for the trusted proxy since
// httptest clients always connect from the loopback.

const clientIPGoodRoute = `{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test"}`

// clientIPRoutes returns a route literal for the given backend URL.
func clientIPRoutes(backendURL string) string {
	return fmt.Sprintf(`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}]`, backendURL)
}

// TestClientIPDirectIPv4 verifies that a direct client (no trusted
// proxy configured) is identified by its immediate sender IP, and that
// forwarding headers — including a spoofed X-Real-IP and X-Forwarded-For
// — are ignored for untrusted senders.
func TestClientIPDirectIPv4(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	srv := serveGateway(t, dir, clientIPRoutes(backend.URL))

	do := func(headers map[string]string) {
		req, err := http.NewRequest(http.MethodGet, srv.URL+"/api/x", nil)
		if err != nil {
			t.Fatalf("build request: %v", err)
		}
		req.Header.Set("Authorization", "Bearer "+authzLLMKey)
		for name, value := range headers {
			req.Header.Set(name, value)
		}
		resp, err := testHTTPClient.Do(req)
		if err != nil {
			t.Fatalf("GET: %v", err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("status = %d, want 200", resp.StatusCode)
		}
	}

	do(nil)
	do(map[string]string{
		"X-Real-IP":       "203.0.113.9",
		"X-Forwarded-For": "198.51.100.9",
	})

	got := log.snapshot()
	if len(got) != 2 {
		t.Fatalf("backend saw %d requests, want 2", len(got))
	}
	for i, e := range got {
		if e.clientIP != "127.0.0.1" {
			t.Errorf("request %d: client IP = %q, want the immediate sender 127.0.0.1 (forwarding headers must be ignored for untrusted senders)", i, e.clientIP)
		}
		if e.principal != "k-llm" {
			t.Errorf("request %d: principal = %q, want k-llm", i, e.principal)
		}
	}
}

// TestClientIPDirectIPv6 verifies the same for a direct client that
// connects over the IPv6 loopback: the client IP is the unmapped IPv6
// address "::1". The test skips when no IPv6 loopback is available.
func TestClientIPDirectIPv6(t *testing.T) {
	ln, err := net.Listen("tcp", "[::1]:0")
	if err != nil {
		t.Skipf("no IPv6 loopback available: %v", err)
	}
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"[::1]:0","keys_file":"keys.json","routes":%s}`, clientIPRoutes(backend.URL))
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
	srv := httptest.NewUnstartedServer((&gateway{routes: routes, store: active, trustedProxies: cfg.trustedPrefixes}).handler())
	srv.Listener = ln
	srv.Start()
	t.Cleanup(srv.Close)

	req, err := http.NewRequest(http.MethodGet, srv.URL+"/api/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+authzLLMKey)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("GET: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}

	got := log.snapshot()
	if len(got) != 1 {
		t.Fatalf("backend saw %d requests, want 1", len(got))
	}
	if got[0].clientIP != "::1" {
		t.Errorf("client IP = %q, want the IPv6 loopback ::1", got[0].clientIP)
	}
}

// TestClientIPTrustedProxy verifies that a request from a trusted proxy
// uses its single X-Real-IP value as the client IP: X-Forwarded-For is
// ignored, IPv4-mapped IPv6 values are unmapped, a manipulated
// Connection header cannot remove the generated X-AI-Buddy-Client-IP,
// and a client-supplied copy of that header is never carried over.
func TestClientIPTrustedProxy(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"trusted_proxies":["127.0.0.1/32"]}`, clientIPRoutes(backend.URL))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	do := func(headers map[string]string) {
		req, err := http.NewRequest(http.MethodGet, srv.URL+"/api/x", nil)
		if err != nil {
			t.Fatalf("build request: %v", err)
		}
		req.Header.Set("Authorization", "Bearer "+authzLLMKey)
		for name, value := range headers {
			req.Header.Set(name, value)
		}
		resp, err := testHTTPClient.Do(req)
		if err != nil {
			t.Fatalf("GET: %v", err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("status = %d, want 200", resp.StatusCode)
		}
	}

	// A trusted proxy supplies the client IP via X-Real-IP;
	// X-Forwarded-For is never evaluated.
	do(map[string]string{
		"X-Real-IP":       "203.0.113.9",
		"X-Forwarded-For": "198.51.100.9",
	})
	// IPv4-mapped IPv6 is unmapped to plain IPv4.
	do(map[string]string{"X-Real-IP": "::ffff:203.0.113.7"})
	// A manipulated Connection header lists the internal headers; the
	// gateway sets them inside Rewrite after hop-by-hop removal, so the
	// generated values survive and the forged copies are not carried over.
	do(map[string]string{
		"Connection":           "X-AI-Buddy-Client-IP, X-AI-Buddy-Principal",
		"X-AI-Buddy-Client-IP": "198.51.100.9",
		"X-AI-Buddy-Principal": "attacker",
		"X-Real-IP":            "203.0.113.9",
	})

	got := log.snapshot()
	if len(got) != 3 {
		t.Fatalf("backend saw %d requests, want 3", len(got))
	}
	wantIPs := []string{"203.0.113.9", "203.0.113.7", "203.0.113.9"}
	for i, e := range got {
		if e.clientIP != wantIPs[i] {
			t.Errorf("request %d: client IP = %q, want %q", i, e.clientIP, wantIPs[i])
		}
		if e.principal != "k-llm" {
			t.Errorf("request %d: principal = %q, want k-llm (forged values must not arrive)", i, e.principal)
		}
	}
}

// TestClientIPTrustedProxyInvalidRealIP verifies that a trusted proxy
// whose X-Real-IP header is missing, duplicated, comma-joined or invalid
// is rejected with HTTP 400 and never reaches the upstream.
// Authentication still takes precedence: a request without a valid
// credential is answered 401 before the client IP check.
func TestClientIPTrustedProxyInvalidRealIP(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"trusted_proxies":["127.0.0.1/32"]}`, clientIPRoutes(backend.URL))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	cases := []struct {
		name    string
		headers map[string][]string
	}{
		{"missing header", nil},
		{"empty value", map[string][]string{"X-Real-IP": {""}}},
		{"not an IP", map[string][]string{"X-Real-IP": {"not-an-ip"}}},
		{"octet out of range", map[string][]string{"X-Real-IP": {"1.2.3.999"}}},
		{"host with port", map[string][]string{"X-Real-IP": {"203.0.113.9:8080"}}},
		{"zone identifier", map[string][]string{"X-Real-IP": {"fe80::1%eth0"}}},
		{"comma-joined values", map[string][]string{"X-Real-IP": {"203.0.113.9, 198.51.100.9"}}},
		{"two headers", map[string][]string{"X-Real-IP": {"203.0.113.9", "198.51.100.9"}}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			req, err := http.NewRequest(http.MethodGet, srv.URL+"/api/x", nil)
			if err != nil {
				t.Fatalf("build request: %v", err)
			}
			req.Header.Set("Authorization", "Bearer "+authzLLMKey)
			for name, values := range tc.headers {
				for _, v := range values {
					req.Header.Add(name, v)
				}
			}
			resp, err := testHTTPClient.Do(req)
			if err != nil {
				t.Fatalf("GET: %v", err)
			}
			resp.Body.Close()
			if resp.StatusCode != http.StatusBadRequest {
				t.Errorf("status = %d, want 400", resp.StatusCode)
			}
		})
	}

	// Authentication precedes the client IP check: without a valid
	// credential the request is answered 401 even when X-Real-IP is
	// missing or invalid.
	for _, headers := range []map[string]string{
		nil,
		{"X-Real-IP": "not-an-ip"},
	} {
		req, err := http.NewRequest(http.MethodGet, srv.URL+"/api/x", nil)
		if err != nil {
			t.Fatalf("build request: %v", err)
		}
		for name, value := range headers {
			req.Header.Set(name, value)
		}
		resp, err := testHTTPClient.Do(req)
		if err != nil {
			t.Fatalf("GET: %v", err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusUnauthorized {
			t.Errorf("unauthenticated request with headers %v: status = %d, want 401", headers, resp.StatusCode)
		}
	}

	if got := log.snapshot(); len(got) != 0 {
		t.Errorf("backend saw %d rejected requests, want 0", len(got))
	}
}

// TestTrustedProxiesConfigParsing verifies that trusted_proxies CIDRs
// are parsed into trustedPrefixes and that a missing or empty list means
// no trusted proxy.
func TestTrustedProxiesConfigParsing(t *testing.T) {
	path := writeConfigFile(t, `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[`+clientIPGoodRoute+`],"trusted_proxies":["10.10.0.2/32","fe80::/10"]}`)
	cfg, err := loadConfig(path)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if len(cfg.trustedPrefixes) != 2 {
		t.Fatalf("trustedPrefixes = %v, want 2 entries", cfg.trustedPrefixes)
	}
	if !cfg.trustedPrefixes[0].Contains(netip.MustParseAddr("10.10.0.2")) {
		t.Error("10.10.0.2/32 must contain 10.10.0.2")
	}
	if cfg.trustedPrefixes[0].Contains(netip.MustParseAddr("10.10.0.3")) {
		t.Error("10.10.0.2/32 must not contain 10.10.0.3")
	}
	if !cfg.trustedPrefixes[1].Contains(netip.MustParseAddr("fe80::1")) {
		t.Error("fe80::/10 must contain fe80::1")
	}

	// An empty list and a missing field both mean no trusted proxy.
	path = writeConfigFile(t, `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[`+clientIPGoodRoute+`],"trusted_proxies":[]}`)
	cfg, err = loadConfig(path)
	if err != nil {
		t.Fatalf("loadConfig with empty list: %v", err)
	}
	if len(cfg.trustedPrefixes) != 0 {
		t.Errorf("empty list must yield no trusted prefixes, got %v", cfg.trustedPrefixes)
	}
	path = writeConfigFile(t, `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[`+clientIPGoodRoute+`]}`)
	cfg, err = loadConfig(path)
	if err != nil {
		t.Fatalf("loadConfig without the field: %v", err)
	}
	if len(cfg.trustedPrefixes) != 0 {
		t.Errorf("missing field must yield no trusted prefixes, got %v", cfg.trustedPrefixes)
	}
}
