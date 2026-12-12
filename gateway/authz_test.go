package main

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"sync"
	"testing"
)

// Synthetic keys for the authorization tests; they guard nothing real.
const (
	authzLLMKey   = "gw-authz-llm-not-for-production"
	authzAdminKey = "gw-authz-admin-not-for-production"
	authzMixedKey = "gw-authz-mixed-not-for-production"
	authzCaseKey  = "gw-authz-case-not-for-production"
	authzEmptyKey = "gw-authz-empty-not-for-production"
	authzBareKey  = "gw-authz-bare-not-for-production"
)

// authzStoreJSON builds the key store used by the authorization tests:
// one profile per scenario (llm, admin, mixed, wrong case, empty) plus
// one key without any profile.
func authzStoreJSON() string {
	return fmt.Sprintf(`{
		"version": 1,
		"profiles": {
			"llm":       {"privileges": ["service.llm"]},
			"admin":     {"privileges": ["service.admin"]},
			"mixed":     {"privileges": ["service.llm", "service.asr"]},
			"wrongcase": {"privileges": ["Service.llm"]},
			"empty":     {"privileges": []}
		},
		"keys": [
			{"label": "k-llm",   "sha256": %q, "profile": "llm"},
			{"label": "k-admin", "sha256": %q, "profile": "admin"},
			{"label": "k-mixed", "sha256": %q, "profile": "mixed"},
			{"label": "k-wrong", "sha256": %q, "profile": "wrongcase"},
			{"label": "k-empty", "sha256": %q, "profile": "empty"},
			{"label": "k-bare",  "sha256": %q}
		]
	}`,
		testDigest(authzLLMKey), testDigest(authzAdminKey), testDigest(authzMixedKey),
		testDigest(authzCaseKey), testDigest(authzEmptyKey), testDigest(authzBareKey))
}

// hitCounter records how many requests reach the backend per path.
type hitCounter struct {
	mu    sync.Mutex
	paths map[string]int
}

func (c *hitCounter) record(path string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.paths[path]++
}

func (c *hitCounter) count(path string) int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.paths[path]
}

// countingBackend returns a backend that records every request path, so
// tests can prove that denied requests never reach the upstream.
func countingBackend(t *testing.T) (*httptest.Server, *hitCounter) {
	t.Helper()
	counter := &hitCounter{paths: map[string]int{}}
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		counter.record(r.URL.Path)
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	return backend, counter
}

// writeAuthzKeys writes the authorization key store into a fresh
// temporary directory and returns that directory.
func writeAuthzKeys(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "keys.json"), []byte(authzStoreJSON()), 0o600); err != nil {
		t.Fatalf("write keys: %v", err)
	}
	return dir
}

const authzForbiddenBody = `{"error":{"message":"insufficient privileges","type":"permission_error","code":"insufficient_privileges"}}`

// upstreamRequest is what one request carried when it arrived at the
// backend: the internal authorization-context headers plus a note
// whether either credential header showed up.
type upstreamRequest struct {
	principal   string
	privileges  string
	requestID   string
	clientIP    string
	gatewayAuth string
	bearerSeen  bool
	apiKeySeen  bool
}

// contextLog captures the internal headers of every request that reaches
// the backend, under a mutex so concurrent tests stay race-free.
type contextLog struct {
	mu       sync.Mutex
	requests []upstreamRequest
}

func (l *contextLog) record(r *http.Request) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.requests = append(l.requests, upstreamRequest{
		principal:   r.Header.Get("X-AI-Buddy-Principal"),
		privileges:  r.Header.Get("X-AI-Buddy-Privileges"),
		requestID:   r.Header.Get("X-AI-Buddy-Request-ID"),
		clientIP:    r.Header.Get("X-AI-Buddy-Client-IP"),
		gatewayAuth: r.Header.Get("X-AI-Buddy-Gateway-Auth"),
		bearerSeen:  r.Header.Get("Authorization") != "",
		apiKeySeen:  r.Header.Get("X-API-Key") != "",
	})
}

func (l *contextLog) snapshot() []upstreamRequest {
	l.mu.Lock()
	defer l.mu.Unlock()
	out := make([]upstreamRequest, len(l.requests))
	copy(out, l.requests)
	return out
}

// contextBackend returns a backend that records the internal
// authorization-context headers of every arriving request.
func contextBackend(t *testing.T) (*httptest.Server, *contextLog) {
	t.Helper()
	log := &contextLog{}
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		log.record(r)
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	return backend, log
}

// requestIDPattern is the format of X-AI-Buddy-Request-ID: 32 lowercase
// hexadecimal characters (16 random bytes).
var requestIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)

// TestAuthorizationContextForwarding verifies the internal
// authorization-context headers: the upstream sees the authenticated
// key's label and its full privilege list, different keys get different
// contexts, client-forged X-AI-Buddy-* headers are never carried over,
// a manipulated Connection header cannot remove the generated headers,
// request IDs are valid and unique per request, and no credential
// header reaches the upstream.
func TestAuthorizationContextForwarding(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[
		{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}
	]`, backend.URL)
	srv := serveGateway(t, dir, routes)
	do := func(key string, headers map[string]string) {
		req, err := http.NewRequest(http.MethodGet, srv.URL+"/llm/v1/models", nil)
		if err != nil {
			t.Fatalf("build request: %v", err)
		}
		req.Header.Set("Authorization", "Bearer "+key)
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

	// A single key carries its label and its full privilege list.
	do(authzLLMKey, nil)
	// A different key gets a different context.
	do(authzMixedKey, nil)
	// Client-forged internal headers must not be carried over.
	do(authzLLMKey, map[string]string{
		"X-AI-Buddy-Principal":  "attacker",
		"X-AI-Buddy-Privileges": "service.admin",
		"X-AI-Buddy-Request-ID": "00000000000000000000000000000000",
	})
	// A manipulated Connection header lists the internal headers; the
	// gateway sets them inside Rewrite after hop-by-hop removal, so the
	// generated values survive.
	do(authzLLMKey, map[string]string{
		"Connection":            "X-AI-Buddy-Principal, X-AI-Buddy-Privileges, X-AI-Buddy-Request-ID",
		"X-AI-Buddy-Principal":  "attacker2",
		"X-AI-Buddy-Privileges": "service.admin",
	})

	got := log.snapshot()
	if len(got) != 4 {
		t.Fatalf("backend saw %d requests, want 4", len(got))
	}
	want := []upstreamRequest{
		{principal: "k-llm", privileges: "service.llm"},
		{principal: "k-mixed", privileges: "service.llm,service.asr"},
		{principal: "k-llm", privileges: "service.llm"},
		{principal: "k-llm", privileges: "service.llm"},
	}
	seenIDs := map[string]bool{}
	for i, e := range got {
		if e.principal != want[i].principal {
			t.Errorf("request %d: principal = %q, want %q (forged values must not arrive)", i, e.principal, want[i].principal)
		}
		if e.privileges != want[i].privileges {
			t.Errorf("request %d: privileges = %q, want %q", i, e.privileges, want[i].privileges)
		}
		if !requestIDPattern.MatchString(e.requestID) {
			t.Errorf("request %d: request id %q is not 32 lowercase hex characters", i, e.requestID)
		}
		if seenIDs[e.requestID] {
			t.Errorf("request %d: request id %q is not unique per request", i, e.requestID)
		}
		seenIDs[e.requestID] = true
		if e.bearerSeen || e.apiKeySeen {
			t.Errorf("request %d: a credential header reached the upstream (bearer=%v apiKey=%v)", i, e.bearerSeen, e.apiKeySeen)
		}
	}
	// The forged request ID must never show up.
	if seenIDs["00000000000000000000000000000000"] {
		t.Error("the forged X-AI-Buddy-Request-ID reached the upstream")
	}
}

// TestRouteAuthorization exercises the privilege check that runs after
// authentication and before the upstream call: a matching privilege
// forwards, a missing privilege is answered with 403 and the documented
// body, keys without a profile or with an empty one are denied, the
// comparison is case-sensitive, and denied requests never reach the
// backend.
func TestRouteAuthorization(t *testing.T) {
	backend, counter := countingBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[
		{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"},
		{"prefix":"/asr","upstream":%q,"strip_prefix":false,"required_privilege":"service.asr"}
	]`, backend.URL, backend.URL)
	srv := serveGateway(t, dir, routes)

	cases := []struct {
		name   string
		key    string // empty sends no credential at all
		header string // credential header name; empty means Bearer
		path   string
		want   int
	}{
		{"matching privilege forwards", authzLLMKey, "", "/llm/v1/models", 200},
		{"x-api-key mechanism works too", authzLLMKey, "X-API-Key", "/llm", 200},
		{"missing privilege denied", authzLLMKey, "", "/asr/transcribe", 403},
		{"admin privilege does not open llm", authzAdminKey, "", "/llm/v1/models", 403},
		{"mixed profile opens both routes", authzMixedKey, "", "/llm/v1/models", 200},
		{"case-sensitive comparison", authzCaseKey, "", "/llm/v1/models", 403},
		{"key without profile denied", authzBareKey, "", "/llm/v1/models", 403},
		{"empty privilege list denied", authzEmptyKey, "", "/llm/v1/models", 403},
		{"missing key still 401", "", "", "/llm/v1/models", 401},
		{"unknown key still 401", "gw-authz-unknown-not-for-production", "", "/llm/v1/models", 401},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			req, err := http.NewRequest(http.MethodGet, srv.URL+tc.path, nil)
			if err != nil {
				t.Fatalf("build request: %v", err)
			}
			if tc.key != "" {
				if tc.header == "" {
					req.Header.Set("Authorization", "Bearer "+tc.key)
				} else {
					req.Header.Set(tc.header, tc.key)
				}
			}
			resp, err := testHTTPClient.Do(req)
			if err != nil {
				t.Fatalf("GET: %v", err)
			}
			defer resp.Body.Close()
			body, _ := io.ReadAll(resp.Body)
			if resp.StatusCode != tc.want {
				t.Fatalf("status = %d, want %d (body %s)", resp.StatusCode, tc.want, body)
			}
			if tc.want == 403 {
				if string(body) != authzForbiddenBody {
					t.Errorf("403 body = %s, want %s", body, authzForbiddenBody)
				}
				if hdr := resp.Header.Get("WWW-Authenticate"); hdr != "" {
					t.Errorf("403 must not carry a challenge header, got %q", hdr)
				}
			}
		})
	}

	// Denied requests must never reach the backend. /llm/v1/models saw
	// two forwarded requests and four denied ones; only the forwarded
	// ones may have arrived. /asr/transcribe was denied once and never
	// forwarded.
	if got := counter.count("/llm/v1/models"); got != 2 {
		t.Errorf("backend hits for /llm/v1/models = %d, want 2 (denied requests must not arrive)", got)
	}
	if got := counter.count("/llm"); got != 1 {
		t.Errorf("backend hits for /llm = %d, want 1", got)
	}
	if got := counter.count("/asr/transcribe"); got != 0 {
		t.Errorf("backend hits for /asr/transcribe = %d, want 0 (the 403 must not arrive)", got)
	}
}

// TestRouteAuthorizationOverlappingRoutes checks that with overlapping
// prefixes the longest match decides which privilege is required: a key
// holding only the parent route's privilege cannot enter a sub-route
// that demands another one, and vice versa.
func TestRouteAuthorizationOverlappingRoutes(t *testing.T) {
	backend, counter := countingBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[
		{"prefix":"/llm/admin","upstream":%q,"strip_prefix":true,"required_privilege":"service.admin"},
		{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}
	]`, backend.URL, backend.URL)
	srv := serveGateway(t, dir, routes)

	cases := []struct {
		key  string
		path string
		want int
	}{
		{authzLLMKey, "/llm/v1/models", 200},      // parent route, matching privilege
		{authzLLMKey, "/llm/admin/models", 403},   // longest match demands service.admin
		{authzAdminKey, "/llm/v1/models", 403},    // parent route demands service.llm
		{authzAdminKey, "/llm/admin/models", 200}, // sub-route, matching privilege
	}
	for _, tc := range cases {
		req, err := http.NewRequest(http.MethodGet, srv.URL+tc.path, nil)
		if err != nil {
			t.Fatalf("build request: %v", err)
		}
		req.Header.Set("Authorization", "Bearer "+tc.key)
		resp, err := testHTTPClient.Do(req)
		if err != nil {
			t.Fatalf("GET %s: %v", tc.path, err)
		}
		body, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		if resp.StatusCode != tc.want {
			t.Errorf("GET %s with %s: status = %d, want %d (body %s)", tc.path, tc.key, resp.StatusCode, tc.want, body)
		}
		if tc.want == 403 && string(body) != authzForbiddenBody {
			t.Errorf("GET %s: 403 body = %s, want %s", tc.path, body, authzForbiddenBody)
		}
	}

	// The stripped sub-route arrives as /models, the parent route keeps
	// its full path; both denied requests must be absent.
	if got := counter.count("/llm/v1/models"); got != 1 {
		t.Errorf("backend hits for /llm/v1/models = %d, want 1", got)
	}
	if got := counter.count("/models"); got != 1 {
		t.Errorf("backend hits for /models = %d, want 1", got)
	}
}

// TestPrivilegeNameFormatKeystore checks the shared privilege-name
// format (R14) in the key store: only dot-separated segments of letters,
// digits, underscores and hyphens are accepted; spaces, control
// characters, commas, wildcards and empty segments are rejected.
func TestPrivilegeNameFormatKeystore(t *testing.T) {
	valid := []string{"a", "service.llm", "a_b-c.d", "LLM.service", "v1.0.1", "x-y_z.w-1"}
	for _, priv := range valid {
		content := fmt.Sprintf(`{"version":1,"keys":[],"profiles":{"p":{"privileges":[%q]}}}`, priv)
		if _, err := loadKeyStore(writeKeysFileText(t, content)); err != nil {
			t.Errorf("loadKeyStore rejected privilege %q: %v", priv, err)
		}
	}
	invalid := []string{
		"", "tool time", "tool*time", ".lead", "lead.", "a..b", "tool,time",
		"tool\ttime", "tool\ntime", "tool?x", "tool#x", "tool\\x", "tool%x",
	}
	for _, priv := range invalid {
		content := fmt.Sprintf(`{"version":1,"keys":[],"profiles":{"p":{"privileges":[%q]}}}`, priv)
		if _, err := loadKeyStore(writeKeysFileText(t, content)); err == nil {
			t.Errorf("loadKeyStore accepted invalid privilege %q", priv)
		}
	}
}

// TestPrivilegeNameFormatRoutes checks the same shared format for a
// route's required_privilege through the configuration loader.
func TestPrivilegeNameFormatRoutes(t *testing.T) {
	invalid := []string{"", "tool time", "service.*", ".service", "service.", "a..b", "tool,time"}
	for _, priv := range invalid {
		content := fmt.Sprintf(
			`{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":%q}]}`,
			priv)
		if _, err := loadConfig(writeConfigFile(t, content)); err == nil {
			t.Errorf("loadConfig accepted invalid required_privilege %q", priv)
		}
	}
}
