package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// ---------------------------------------------------------------------------
// Key store loading and validation
// ---------------------------------------------------------------------------

func TestLoadKeyStoreValid(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "keys.json")
	// Metadata fields (default, created, rotated) must be tolerated;
	// buddy-keys.py stores timestamps in created and rotated.
	content := fmt.Sprintf(`{
		"version": 1,
		"default": "user-a",
		"keys": [
			{"label": "user-a", "sha256": %q, "created": "2026-12-11T00:00:00Z", "rotated": "2026-12-11T12:00:00Z"},
			{"label": "user-b", "sha256": %q}
		]
	}`, testDigest("key-a"), testDigest("key-b"))
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatalf("write keys: %v", err)
	}

	store, err := loadKeyStore(path)
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	if len(store.entries) != 2 {
		t.Fatalf("entries = %d, want 2", len(store.entries))
	}
	if store.entries[0].label != "user-a" || store.entries[1].label != "user-b" {
		t.Errorf("labels = %q/%q, want user-a/user-b", store.entries[0].label, store.entries[1].label)
	}
	wantA := sha256.Sum256([]byte("key-a"))
	if !strings.EqualFold(hex.EncodeToString(store.entries[0].digest), hex.EncodeToString(wantA[:])) {
		t.Error("digest of user-a does not match sha256(key-a)")
	}
	if _, ok := store.matchKey("key-a"); !ok {
		t.Error("stored keys must match")
	}
	if _, ok := store.matchKey("key-b"); !ok {
		t.Error("stored keys must match")
	}
	if _, ok := store.matchKey("key-c"); ok {
		t.Error("unknown key must not match")
	}
}

func TestLoadKeyStoreEmptyIsValid(t *testing.T) {
	path := writeKeysFileText(t, `{"version":1,"keys":[]}`)
	store, err := loadKeyStore(path)
	if err != nil {
		t.Fatalf("empty key store must be valid: %v", err)
	}
	if len(store.entries) != 0 {
		t.Errorf("entries = %d, want 0", len(store.entries))
	}
	if _, ok := store.matchKey(testKey); ok {
		t.Error("an empty key store must deny every key")
	}
}

// writeKeysFileText writes raw key store content to a temp file and
// returns its path.
func writeKeysFileText(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "keys.json")
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatalf("write keys file: %v", err)
	}
	return path
}

func TestLoadKeyStoreInvalid(t *testing.T) {
	badDigest := strings.Repeat("z", 64) // 64 chars, not hexadecimal
	shortDigest := testDigest("key-a")[:62]
	digestA := testDigest("key-a")
	dupLabelDigest := testDigest("key-b")

	cases := []struct {
		name    string
		content string
	}{
		{"malformed json", `{"version":`},
		{"top-level array", `[1,2]`},
		{"missing version", `{"keys":[]}`},
		{"version zero", `{"version":0,"keys":[]}`},
		{"version two", `{"version":2,"keys":[]}`},
		{"missing keys", `{"version":1}`},
		{"null keys", `{"version":1,"keys":null}`},
		{"entry not an object", `{"version":1,"keys":["user-a"]}`},
		{"empty label", fmt.Sprintf(`{"version":1,"keys":[{"label":"","sha256":%q}]}`, digestA)},
		{"whitespace-only label", fmt.Sprintf(`{"version":1,"keys":[{"label":"   ","sha256":%q}]}`, digestA)},
		{"label with space (R15)", fmt.Sprintf(`{"version":1,"keys":[{"label":"user label","sha256":%q}]}`, digestA)},
		{"label with dot (R15)", fmt.Sprintf(`{"version":1,"keys":[{"label":"user.label","sha256":%q}]}`, digestA)},
		{"label with comma (R15)", fmt.Sprintf(`{"version":1,"keys":[{"label":"user,label","sha256":%q}]}`, digestA)},
		{"label with newline (R15)", fmt.Sprintf(`{"version":1,"keys":[{"label":"user\nlabel","sha256":%q}]}`, digestA)},
		{"non-ASCII label (R15)", fmt.Sprintf(`{"version":1,"keys":[{"label":"b\u00fchr","sha256":%q}]}`, digestA)},
		{"missing label", fmt.Sprintf(`{"version":1,"keys":[{"sha256":%q}]}`, digestA)},
		{"missing sha256", `{"version":1,"keys":[{"label":"user-a"}]}`},
		{"plaintext key without digest", `{"version":1,"keys":[{"label":"user-a","value":"gw-plaintext-secret"}]}`},
		{"plaintext key with digest", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","value":"gw-plaintext-secret","sha256":%q}]}`, digestA)},
		{"rotated boolean (format stores timestamps)", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q,"rotated":true}]}`, digestA)},
		{"non-ASCII field name", fmt.Sprintf(`{"version":1,"keys":[{"l\u00e4bel":"user-a","sha256":%q}]}`, digestA)},
		{"value null", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q,"value":null}]}`, digestA)},
		{"value empty string", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q,"value":""}]}`, digestA)},
		{"unknown top-level field", `{"version":1,"keys":[],"bogus":true}`},
		{"unknown entry field", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q,"bogus":1}]}`, digestA)},
		{"duplicate field case-insensitive", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","Label":"user-b","sha256":%q}]}`, digestA)},
		{"trailing data", `{"version":1,"keys":[]} extra`},
		{"empty file", ``},
		{"digest too short", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q}]}`, shortDigest)},
		{"digest too long", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q}]}`, digestA+digestA)},
		{"digest not hexadecimal", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q}]}`, badDigest)},
		{"duplicate labels", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q},{"label":"user-a","sha256":%q}]}`, digestA, dupLabelDigest)},
		{"duplicate digests", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q},{"label":"user-b","sha256":%q}]}`, digestA, digestA)},
		{"duplicate digests differing in case", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q},{"label":"user-b","sha256":%q}]}`, digestA, strings.ToUpper(digestA))},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			path := writeKeysFileText(t, tc.content)
			if _, err := loadKeyStore(path); err == nil {
				t.Fatalf("loadKeyStore accepted an invalid key store:\n%s", tc.content)
			}
		})
	}
}

func TestLoadKeyStoreMissingFile(t *testing.T) {
	if _, err := loadKeyStore(filepath.Join(t.TempDir(), "does-not-exist.json")); err == nil {
		t.Fatal("loadKeyStore accepted a missing file")
	}
}

// TestLoadKeyStoreProfiles checks that profiles load together with the
// keys and that an authenticated key resolves its label and the
// privileges of its profile. Keys without a profile (or with an empty or
// missing privilege list) stay valid and carry no privileges; privilege
// names are case-sensitive and order is preserved.
func TestLoadKeyStoreProfiles(t *testing.T) {
	digestA := testDigest("key-a")
	digestB := testDigest("key-b")
	digestC := testDigest("key-c")
	digestD := testDigest("key-d")
	content := fmt.Sprintf(`{
		"version": 1,
		"profiles": {
			"standard": {"privileges": ["service.llm", "service.asr"]},
			"empty": {"privileges": []},
			"no-list": {},
			"casey": {"privileges": ["tool.time", "Tool.time"]}
		},
		"keys": [
			{"label": "user-a", "sha256": %q, "profile": "standard"},
			{"label": "user-b", "sha256": %q, "profile": "empty"},
			{"label": "user-c", "sha256": %q},
			{"label": "user-d", "sha256": %q, "profile": "casey"}
		]
	}`, digestA, digestB, digestC, digestD)
	store, err := loadKeyStore(writeKeysFileText(t, content))
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	cases := []struct {
		key       string
		wantLabel string
		wantPrivs []string
	}{
		{"key-a", "user-a", []string{"service.llm", "service.asr"}},
		{"key-b", "user-b", nil}, // empty privilege list grants nothing
		{"key-c", "user-c", nil}, // no profile at all
		{"key-d", "user-d", []string{"tool.time", "Tool.time"}},
	}
	for _, tc := range cases {
		ident, ok := store.matchKey(tc.key)
		if !ok {
			t.Errorf("matchKey(%q): the key must match", tc.key)
			continue
		}
		if ident.label != tc.wantLabel {
			t.Errorf("matchKey(%q): label = %q, want %q", tc.key, ident.label, tc.wantLabel)
		}
		if len(ident.privileges) != len(tc.wantPrivs) {
			t.Errorf("matchKey(%q): privileges = %v, want %v", tc.key, ident.privileges, tc.wantPrivs)
			continue
		}
		for i, priv := range tc.wantPrivs {
			if ident.privileges[i] != priv {
				t.Errorf("matchKey(%q): privilege[%d] = %q, want %q", tc.key, i, ident.privileges[i], priv)
			}
		}
	}
}

// TestLoadKeyStoreProfilesInvalid covers the profile validation rules:
// empty profile names, empty or duplicated privilege names, references to
// unknown profiles and malformed profile structures are all rejected.
func TestLoadKeyStoreProfilesInvalid(t *testing.T) {
	digestA := testDigest("key-a")
	cases := []struct {
		name    string
		content string
	}{
		{"empty profile name", `{"version":1,"keys":[],"profiles":{"":{"privileges":["tool.time"]}}}`},
		{"empty privilege name", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":["tool.time",""]}}}`},
		{"duplicate privilege", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":["tool.time","tool.time"]}}}`},
		{"unknown profile reference", fmt.Sprintf(`{"version":1,"keys":[{"label":"user-a","sha256":%q,"profile":"ghost"}]}`, digestA)},
		{"privilege not a string", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[1]}}}`},
		{"privileges not an array", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":"tool.time"}}}`},
		{"unknown field in profile", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[],"wildcards":true}}}`},
		{"profiles not an object", `{"version":1,"keys":[],"profiles":[]}`},
		{"profile entry not an object", `{"version":1,"keys":[],"profiles":{"standard":[]}}`},
		{"duplicate profile names", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[]},"standard":{"privileges":["tool.time"]}}}`},
		{"weight zero", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[],"weight":0}}}`},
		{"weight above 100", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[],"weight":101}}}`},
		{"weight negative", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[],"weight":-1}}}`},
		{"weight fractional", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[],"weight":2.5}}}`},
		{"weight not a number", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[],"weight":"five"}}}`},
		{"fair_share_per_ip not a boolean", `{"version":1,"keys":[],"profiles":{"standard":{"privileges":[],"fair_share_per_ip":"yes"}}}`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := loadKeyStore(writeKeysFileText(t, tc.content)); err == nil {
				t.Fatalf("loadKeyStore accepted an invalid key store:\n%s", tc.content)
			}
		})
	}
}

// TestLoadKeyStoreProfileWeights verifies the profile weight resolution:
// weight is a relative value in 1..100, a missing weight (or an explicit
// null) resolves to 1, fair_share_per_ip defaults to false, and keys
// without a profile use the default weight 1. The weights are resolved at
// load time and travel with the immutable store; the boundary values 1 and
// 100 are valid.
func TestLoadKeyStoreProfileWeights(t *testing.T) {
	content := fmt.Sprintf(`{"version":1,"profiles":{
			"heavy":{"privileges":["service.llm"],"weight":5,"fair_share_per_ip":true},
			"plain":{"privileges":["service.llm"]},
			"nullweight":{"privileges":["service.llm"],"weight":null},
			"minw":{"privileges":["service.llm"],"weight":1},
			"maxw":{"privileges":["service.llm"],"weight":100}
		},"keys":[
			{"label":"k-heavy","sha256":%q,"profile":"heavy"},
			{"label":"k-plain","sha256":%q,"profile":"plain"},
			{"label":"k-null","sha256":%q,"profile":"nullweight"},
			{"label":"k-min","sha256":%q,"profile":"minw"},
			{"label":"k-max","sha256":%q,"profile":"maxw"},
			{"label":"k-bare","sha256":%q}
		]}`,
		testDigest("key-heavy"), testDigest("key-plain"), testDigest("key-null"),
		testDigest("key-min"), testDigest("key-max"), testDigest("key-bare"))
	store, err := loadKeyStore(writeKeysFileText(t, content))
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	cases := []struct {
		key           string
		wantWeight    int
		wantFairShare bool
	}{
		{"key-heavy", 5, true},
		{"key-plain", 1, false},
		{"key-null", 1, false},
		{"key-min", 1, false},
		{"key-max", 100, false},
		{"key-bare", 1, false},
	}
	for _, tc := range cases {
		ident, ok := store.matchKey(tc.key)
		if !ok {
			t.Fatalf("%s: matchKey denied a valid key", tc.key)
		}
		if ident.weight != tc.wantWeight {
			t.Errorf("%s: weight = %d, want %d", tc.key, ident.weight, tc.wantWeight)
		}
		if ident.fairSharePerIP != tc.wantFairShare {
			t.Errorf("%s: fairSharePerIP = %v, want %v", tc.key, ident.fairSharePerIP, tc.wantFairShare)
		}
	}
}

func TestParseDigest(t *testing.T) {
	valid := testDigest("key-a")
	digest, err := parseDigest(valid)
	if err != nil {
		t.Fatalf("parseDigest: %v", err)
	}
	if len(digest) != 32 {
		t.Errorf("digest length = %d, want 32", len(digest))
	}
	upper, err := parseDigest(strings.ToUpper(valid))
	if err != nil {
		t.Fatalf("parseDigest(uppercase): %v", err)
	}
	if hex.EncodeToString(upper) != hex.EncodeToString(digest) {
		t.Error("uppercase digest decodes differently")
	}

	invalid := []string{"", "abc", strings.Repeat("z", 64), valid[:63], valid[:62] + "gg" + valid[64:]}
	for _, s := range invalid {
		if _, err := parseDigest(s); err == nil {
			t.Errorf("parseDigest accepted %q", s)
		}
	}
}

func TestKeysFilePathResolution(t *testing.T) {
	dir := t.TempDir()
	writeKeysFile(t, dir, testKey)
	routes := `[{"prefix":"/api","upstream":"http://127.0.0.1:9","strip_prefix":false,"required_privilege":"service.test"}]`

	relCfg := filepath.Join(dir, "gateway.json")
	if err := os.WriteFile(relCfg, []byte(fmt.Sprintf(
		`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s}`, routes)), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	cfg, err := loadConfig(relCfg)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if want := filepath.Join(dir, "keys.json"); cfg.keysPath != want {
		t.Errorf("relative keys_file resolved to %q, want %q", cfg.keysPath, want)
	}

	absKeys := filepath.Join(dir, "abs-keys.json")
	if err := os.WriteFile(absKeys, []byte(`{"version":1,"keys":[]}`), 0o600); err != nil {
		t.Fatalf("write absolute keys file: %v", err)
	}
	absCfg := filepath.Join(dir, "abs.json")
	if err := os.WriteFile(absCfg, []byte(fmt.Sprintf(
		`{"listen":"127.0.0.1:0","keys_file":%q,"routes":%s}`, absKeys, routes)), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	cfg2, err := loadConfig(absCfg)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if cfg2.keysPath != absKeys {
		t.Errorf("absolute keys_file resolved to %q, want %q", cfg2.keysPath, absKeys)
	}
}

// ---------------------------------------------------------------------------
// Credential extraction
// ---------------------------------------------------------------------------

func TestExtractCredential(t *testing.T) {
	cases := []struct {
		name    string
		setup   func(r *http.Request)
		wantKey string
		wantOK  bool
	}{
		{"bearer key", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer gw-key-1")
		}, "gw-key-1", true},
		{"bearer scheme case-insensitive", func(r *http.Request) {
			r.Header.Set("Authorization", "bearer gw-key-1")
		}, "gw-key-1", true},
		{"bearer with extra spaces", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer  gw-key-1 ")
		}, "gw-key-1", true},
		{"bearer empty token", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer ")
		}, "", false},
		{"bearer without token", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer")
		}, "", false},
		{"wrong scheme", func(r *http.Request) {
			r.Header.Set("Authorization", "Basic Z2cta2V5LTE=")
		}, "", false},
		{"api key header", func(r *http.Request) {
			r.Header.Set("X-API-Key", "gw-key-1")
		}, "gw-key-1", true},
		{"api key header with spaces", func(r *http.Request) {
			r.Header.Set("X-API-Key", "  gw-key-1  ")
		}, "gw-key-1", true},
		{"api key header empty", func(r *http.Request) {
			r.Header.Set("X-API-Key", "")
		}, "", false},
		{"both mechanisms", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer gw-key-1")
			r.Header.Set("X-API-Key", "gw-key-2")
		}, "", false},
		{"both mechanisms same key", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer gw-key-1")
			r.Header.Set("X-API-Key", "gw-key-1")
		}, "", false},
		{"valid bearer plus empty api key", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer gw-key-1")
			r.Header.Set("X-API-Key", "")
		}, "", false},
		{"empty authorization plus valid api key", func(r *http.Request) {
			r.Header.Set("Authorization", "")
			r.Header.Set("X-API-Key", "gw-key-1")
		}, "", false},
		{"unusable authorization next to api key", func(r *http.Request) {
			r.Header.Set("Authorization", "Basic Z2cta2V5LTE=")
			r.Header.Set("X-API-Key", "gw-key-1")
		}, "", false},
		{"comma-joined bearer credentials", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer gw-key-1, gw-key-2")
		}, "", false},
		{"comma-joined api key", func(r *http.Request) {
			r.Header.Set("X-API-Key", "gw-key-1, gw-key-2")
		}, "", false},
		{"bearer token with internal space", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer gw key 1")
		}, "", false},
		{"duplicate authorization headers", func(r *http.Request) {
			r.Header["Authorization"] = []string{"Bearer gw-key-1", "Bearer gw-key-2"}
		}, "", false},
		{"duplicate api key headers", func(r *http.Request) {
			r.Header["X-Api-Key"] = []string{"gw-key-1", "gw-key-2"}
		}, "", false},
		{"no credential", func(r *http.Request) {}, "", false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			r := httptest.NewRequest(http.MethodGet, "/api/x", nil)
			tc.setup(r)
			key, ok := extractCredential(r)
			if ok != tc.wantOK || key != tc.wantKey {
				t.Errorf("extractCredential = (%q, %v), want (%q, %v)", key, ok, tc.wantKey, tc.wantOK)
			}
		})
	}
}

func TestWriteAuthError(t *testing.T) {
	rec := httptest.NewRecorder()
	writeAuthError(rec)

	if rec.Code != http.StatusUnauthorized {
		t.Errorf("status = %d, want 401", rec.Code)
	}
	if ct := rec.Header().Get("Content-Type"); ct != "application/json" {
		t.Errorf("content-type = %q, want application/json", ct)
	}
	if wa := rec.Header().Get("WWW-Authenticate"); wa != `Bearer realm="ai-buddy"` {
		t.Errorf("www-authenticate = %q, want %q", wa, `Bearer realm="ai-buddy"`)
	}
	wantBody := `{"error":{"message":"missing or unknown api key","type":"invalid_request_error","code":"invalid_api_key"}}`
	if got := rec.Body.String(); got != wantBody {
		t.Errorf("body = %q, want %q", got, wantBody)
	}
	var parsed struct {
		Error struct {
			Message string `json:"message"`
			Type    string `json:"type"`
			Code    string `json:"code"`
		} `json:"error"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &parsed); err != nil {
		t.Fatalf("body is not valid JSON: %v", err)
	}
	if parsed.Error.Code != "invalid_api_key" || parsed.Error.Type != "invalid_request_error" ||
		parsed.Error.Message != "missing or unknown api key" {
		t.Errorf("parsed = %+v, want the usual AI-Buddy auth error", parsed.Error)
	}
}

// ---------------------------------------------------------------------------
// Integration: authentication in front of the reverse proxy
// ---------------------------------------------------------------------------

// authBackend returns a mock backend that records every request path on
// hits and answers 200 ok.
func authBackend(t *testing.T, hits chan string) *httptest.Server {
	t.Helper()
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits <- r.URL.Path
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)
	return backend
}

func TestValidBearerKeyAuthenticates(t *testing.T) {
	hits := make(chan string, 4)
	backend := authBackend(t, hits)
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})

	resp := getWithKey(t, gw, "/api/x", testKey)
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)
	if resp.StatusCode != http.StatusOK || string(body) != "ok" {
		t.Errorf("status = %d, body = %q, want 200 / ok", resp.StatusCode, body)
	}
	if got := <-hits; got != "/api/x" {
		t.Errorf("backend saw %q, want /api/x", got)
	}
}

func TestValidAPIKeyHeaderAuthenticates(t *testing.T) {
	hits := make(chan string, 4)
	backend := authBackend(t, hits)
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})

	req, err := http.NewRequest(http.MethodGet, gw.URL+"/api/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("X-API-Key", testKey)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("GET: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Errorf("status = %d, want 200", resp.StatusCode)
	}
	if got := <-hits; got != "/api/x" {
		t.Errorf("backend saw %q, want /api/x", got)
	}
}

func TestAnyStoreKeyAuthenticates(t *testing.T) {
	hits := make(chan string, 4)
	backend := authBackend(t, hits)
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL),
		[]string{testKey, secondTestKey})

	for _, key := range []string{testKey, secondTestKey} {
		resp := getWithKey(t, gw, "/api/x", key)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Errorf("status = %d, want 200", resp.StatusCode)
		}
		<-hits
	}
}

func TestMissingKeyRejected(t *testing.T) {
	hits := make(chan string, 4)
	backend := authBackend(t, hits)
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})

	resp, err := http.Get(gw.URL + "/api/x")
	if err != nil {
		t.Fatalf("GET: %v", err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)

	if resp.StatusCode != http.StatusUnauthorized {
		t.Errorf("status = %d, want 401", resp.StatusCode)
	}
	wantBody := `{"error":{"message":"missing or unknown api key","type":"invalid_request_error","code":"invalid_api_key"}}`
	if string(body) != wantBody {
		t.Errorf("body = %q, want %q", body, wantBody)
	}
	if wa := resp.Header.Get("WWW-Authenticate"); wa != `Bearer realm="ai-buddy"` {
		t.Errorf("www-authenticate = %q, want %q", wa, `Bearer realm="ai-buddy"`)
	}
	assertNoUpstreamCall(t, hits)
}

func TestWrongKeyRejected(t *testing.T) {
	hits := make(chan string, 4)
	backend := authBackend(t, hits)
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), []string{testKey})

	resp := getWithKey(t, gw, "/api/x", "gw-definitely-wrong-key")
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)

	if resp.StatusCode != http.StatusUnauthorized {
		t.Errorf("status = %d, want 401", resp.StatusCode)
	}
	if !strings.Contains(string(body), "invalid_api_key") {
		t.Errorf("body = %q, want the usual auth error", body)
	}
	assertNoUpstreamCall(t, hits)
}

func TestAmbiguousCredentialHeadersRejected(t *testing.T) {
	cases := []struct {
		name  string
		setup func(r *http.Request)
	}{
		{"bearer plus api key", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer "+testKey)
			r.Header.Set("X-API-Key", secondTestKey)
		}},
		{"valid bearer plus empty api key", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer "+testKey)
			r.Header.Set("X-API-Key", "")
		}},
		{"empty authorization plus valid api key", func(r *http.Request) {
			r.Header.Set("Authorization", "")
			r.Header.Set("X-API-Key", secondTestKey)
		}},
		{"comma-joined bearer credentials", func(r *http.Request) {
			r.Header.Set("Authorization", "Bearer "+testKey+", "+secondTestKey)
		}},
		{"comma-joined api key", func(r *http.Request) {
			r.Header.Set("X-API-Key", testKey+", "+secondTestKey)
		}},
		{"duplicate authorization headers", func(r *http.Request) {
			r.Header["Authorization"] = []string{"Bearer " + testKey, "Bearer " + secondTestKey}
		}},
		{"duplicate api key headers", func(r *http.Request) {
			r.Header["X-Api-Key"] = []string{testKey, secondTestKey}
		}},
		{"basic auth plus api key", func(r *http.Request) {
			r.Header.Set("Authorization", "Basic "+testKey)
			r.Header.Set("X-API-Key", testKey)
		}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			hits := make(chan string, 4)
			backend := authBackend(t, hits)
			gw := startGateway(t, fmt.Sprintf(
				`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL),
				[]string{testKey, secondTestKey})

			req, err := http.NewRequest(http.MethodGet, gw.URL+"/api/x", nil)
			if err != nil {
				t.Fatalf("build request: %v", err)
			}
			tc.setup(req)
			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				t.Fatalf("GET: %v", err)
			}
			resp.Body.Close()
			if resp.StatusCode != http.StatusUnauthorized {
				t.Errorf("status = %d, want 401", resp.StatusCode)
			}
			assertNoUpstreamCall(t, hits)
		})
	}
}

func TestEmptyKeyStoreRejectsAll(t *testing.T) {
	hits := make(chan string, 4)
	backend := authBackend(t, hits)
	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"}]`, backend.URL), nil)

	resp := getWithKey(t, gw, "/api/x", testKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized {
		t.Errorf("bearer: status = %d, want 401", resp.StatusCode)
	}

	req, err := http.NewRequest(http.MethodGet, gw.URL+"/api/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("X-API-Key", testKey)
	resp2, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("GET: %v", err)
	}
	resp2.Body.Close()
	if resp2.StatusCode != http.StatusUnauthorized {
		t.Errorf("api key: status = %d, want 401", resp2.StatusCode)
	}
	assertNoUpstreamCall(t, hits)
}

func TestCredentialHeadersStrippedBeforeUpstream(t *testing.T) {
	type captured struct {
		auth  string
		api   string
		trace string
		path  string
	}
	got := make(chan captured, 8)
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got <- captured{
			auth:  r.Header.Get("Authorization"),
			api:   r.Header.Get("X-API-Key"),
			trace: r.Header.Get("X-Trace"),
			path:  r.URL.Path,
		}
		fmt.Fprint(w, "ok")
	}))
	defer backend.Close()

	gw := startGateway(t, fmt.Sprintf(
		`[{"prefix":"/api","upstream":%q,"strip_prefix":false,"required_privilege":"service.test"},
		   {"prefix":"/asr","upstream":%q,"strip_prefix":true,"required_privilege":"service.test"}]`,
		backend.URL, backend.URL), []string{testKey})

	// Bearer credential on a plain route.
	req, err := http.NewRequest(http.MethodGet, gw.URL+"/api/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+testKey)
	req.Header.Set("X-Trace", "keepme")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("GET: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
	c1 := <-got
	if c1.auth != "" {
		t.Errorf("upstream saw Authorization %q, want it stripped", c1.auth)
	}
	if c1.api != "" {
		t.Errorf("upstream saw X-API-Key %q, want it stripped", c1.api)
	}
	if c1.trace != "keepme" {
		t.Errorf("unrelated header X-Trace = %q, want keepme", c1.trace)
	}

	// X-API-Key credential on a strip_prefix route.
	req2, err := http.NewRequest(http.MethodGet, gw.URL+"/asr/v1/audio", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req2.Header.Set("X-API-Key", testKey)
	resp2, err := http.DefaultClient.Do(req2)
	if err != nil {
		t.Fatalf("GET: %v", err)
	}
	resp2.Body.Close()
	if resp2.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp2.StatusCode)
	}
	c2 := <-got
	if c2.auth != "" || c2.api != "" {
		t.Errorf("upstream saw credential headers %q/%q, want both stripped", c2.auth, c2.api)
	}
	if c2.path != "/v1/audio" {
		t.Errorf("upstream path = %q, want /v1/audio", c2.path)
	}
}

// TestRunAbortsOnMissingOrInvalidKeyStore verifies that an unreadable or
// invalid key store stops the program before the listener starts.
func TestRunAbortsOnMissingOrInvalidKeyStore(t *testing.T) {
	dir := t.TempDir()
	routes := `[{"prefix":"/api","upstream":"http://127.0.0.1:9","strip_prefix":false,"required_privilege":"service.test"}]`
	writeCfg := func(name, keysFile string) string {
		path := filepath.Join(dir, name)
		cfg := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":%q,"routes":%s}`, keysFile, routes)
		if err := os.WriteFile(path, []byte(cfg), 0o600); err != nil {
			t.Fatalf("write config: %v", err)
		}
		return path
	}
	writeKeys := func(name, content string) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatalf("write keys: %v", err)
		}
		return name
	}
	digestA := testDigest("key-a")
	writeKeys("badigest.json", fmt.Sprintf(
		`{"version":1,"keys":[{"label":"a","sha256":%q}]}`, strings.Repeat("z", 64)))
	writeKeys("plaintext.json", `{"version":1,"keys":[{"label":"a","value":"gw-plaintext-secret"}]}`)
	writeKeys("duplabel.json", fmt.Sprintf(
		`{"version":1,"keys":[{"label":"a","sha256":%q},{"label":"a","sha256":%q}]}`,
		digestA, testDigest("key-b")))
	writeKeys("dupdigest.json", fmt.Sprintf(
		`{"version":1,"keys":[{"label":"a","sha256":%q},{"label":"b","sha256":%q}]}`,
		digestA, digestA))

	cases := []struct {
		name     string
		keysFile string
	}{
		{"missing key file", "nope.json"},
		{"invalid json key file", "badjson.json"},
		{"plaintext key file", "plaintext.json"},
		{"duplicate label key file", "duplabel.json"},
		{"duplicate digest key file", "dupdigest.json"},
		{"invalid digest key file", "badigest.json"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if tc.name == "invalid json key file" {
				writeKeys(tc.keysFile, `{"version":`)
			}
			cfgPath := writeCfg("cfg-"+strings.ReplaceAll(tc.name, " ", "-")+".json", tc.keysFile)
			if err := run([]string{"--config", cfgPath}); err == nil {
				t.Fatalf("run() with %s must abort before the listener starts", tc.name)
			}
		})
	}
}
