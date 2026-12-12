package main

import (
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestUpstreamSecretHeader verifies task 15a R45: a route configured with
// upstream_secret_file presents the shared secret to its upstream as
// X-AI-Buddy-Gateway-Auth, a client-forged secret header is stripped and
// replaced by the configured one, and a route without a secret presents
// nothing.
func TestUpstreamSecretHeader(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	secret := "gw-upstream-secret-not-for-production"
	if err := os.WriteFile(filepath.Join(dir, "upstream-auth.txt"), []byte(secret+"\n"), 0o600); err != nil {
		t.Fatalf("write secret file: %v", err)
	}
	routes := fmt.Sprintf(`[
		{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","upstream_secret_file":"upstream-auth.txt"},
		{"prefix":"/bare","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}
	]`, backend.URL, backend.URL)
	srv := serveGateway(t, dir, routes)

	do := func(path string, headers map[string]string) {
		req, err := http.NewRequest(http.MethodGet, srv.URL+path, nil)
		if err != nil {
			t.Fatalf("build request: %v", err)
		}
		req.Header.Set("Authorization", "Bearer "+authzLLMKey)
		for name, value := range headers {
			req.Header.Set(name, value)
		}
		resp, err := testHTTPClient.Do(req)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("GET %s: status %d, want 200", path, resp.StatusCode)
		}
	}

	// Configured route: the upstream sees the secret.
	do("/llm/v1/models", nil)
	// A client-forged secret header must not survive: the gateway strips
	// client X-AI-Buddy-* headers and sets its own configured value.
	do("/llm/v1/models", map[string]string{"X-AI-Buddy-Gateway-Auth": "forged-secret"})
	// A route without a secret file presents no gateway auth header.
	do("/bare/v1/models", nil)

	got := log.snapshot()
	if len(got) != 3 {
		t.Fatalf("backend saw %d requests, want 3", len(got))
	}
	for i, want := range []string{secret, secret, ""} {
		if got[i].gatewayAuth != want {
			t.Errorf("request %d: gateway auth %q, want %q", i, got[i].gatewayAuth, want)
		}
	}
	// The credential and principal context must still be intact alongside
	// the secret.
	if got[0].principal != "k-llm" || got[0].bearerSeen {
		t.Errorf("request 0: principal %q, bearer seen %v", got[0].principal, got[0].bearerSeen)
	}
}

// TestUpstreamSecretFileValidation verifies that a missing or empty secret
// file aborts configuration loading before the listener starts, and that a
// valid file resolves against the configuration directory with surrounding
// whitespace trimmed.
func TestUpstreamSecretFileValidation(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "keys.json"), []byte(authzStoreJSON()), 0o600); err != nil {
		t.Fatalf("write keys: %v", err)
	}
	writeCfg := func(routes string) string {
		cfgPath := filepath.Join(dir, "gateway.json")
		cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s}`, routes)
		if err := os.WriteFile(cfgPath, []byte(cfgText), 0o600); err != nil {
			t.Fatalf("write config: %v", err)
		}
		return cfgPath
	}

	// A missing secret file must abort loading.
	missing := `[{"prefix":"/llm","upstream":"http://127.0.0.1:1","strip_prefix":false,"required_privilege":"service.llm","upstream_secret_file":"no-such-file.txt"}]`
	if _, err := loadConfig(writeCfg(missing)); err == nil ||
		!strings.Contains(err.Error(), "upstream_secret_file") {
		t.Fatalf("missing secret file: error %v, want upstream_secret_file failure", err)
	}

	// An empty (whitespace-only) secret file must abort loading.
	if err := os.WriteFile(filepath.Join(dir, "empty.txt"), []byte("  \n\t "), 0o600); err != nil {
		t.Fatalf("write empty secret: %v", err)
	}
	empty := `[{"prefix":"/llm","upstream":"http://127.0.0.1:1","strip_prefix":false,"required_privilege":"service.llm","upstream_secret_file":"empty.txt"}]`
	if _, err := loadConfig(writeCfg(empty)); err == nil ||
		!strings.Contains(err.Error(), "is empty") {
		t.Fatalf("empty secret file: error %v, want empty-secret failure", err)
	}

	// A valid file resolves relative to the config directory and trims
	// surrounding whitespace.
	if err := os.WriteFile(filepath.Join(dir, "ok.txt"), []byte(" s3cret-value \n"), 0o600); err != nil {
		t.Fatalf("write secret: %v", err)
	}
	ok := `[{"prefix":"/llm","upstream":"http://127.0.0.1:1","strip_prefix":false,"required_privilege":"service.llm","upstream_secret_file":"ok.txt"}]`
	cfg, err := loadConfig(writeCfg(ok))
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if cfg.Routes[0].upstreamSecret != "s3cret-value" {
		t.Fatalf("resolved secret %q, want %q", cfg.Routes[0].upstreamSecret, "s3cret-value")
	}
}
