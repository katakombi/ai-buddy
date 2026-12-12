package main

import (
	"fmt"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestLoadConfigValid(t *testing.T) {
	path := writeConfigFile(t, `{
		"listen": "127.0.0.1:8080",
		"keys_file": "keys.json",
		"routes": [
			{"prefix": "/llm", "upstream": "http://127.0.0.1:8888", "strip_prefix": false, "required_privilege": "service.llm", "resource_pool": "dialog"},
			{"prefix": "/asr", "upstream": "http://127.0.0.1:5092", "strip_prefix": true, "required_privilege": "service.asr"}
		],
		"resource_pools": {
			"dialog": {"requests_per_minute": 20, "burst": 2, "max_concurrent": 2, "max_queue_size": 8, "max_wait_seconds": 5},
			"batch": {"requests_per_minute": 0, "burst": 0, "max_concurrent": 0}
		}
	}`)
	cfg, err := loadConfig(path)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if cfg.Listen != "127.0.0.1:8080" {
		t.Errorf("listen = %q, want 127.0.0.1:8080", cfg.Listen)
	}
	if cfg.KeysFile != "keys.json" {
		t.Errorf("keys_file = %q, want keys.json", cfg.KeysFile)
	}
	if len(cfg.Routes) != 2 {
		t.Fatalf("routes = %d, want 2", len(cfg.Routes))
	}
	if cfg.Routes[0].Prefix != "/llm" || cfg.Routes[0].Upstream != "http://127.0.0.1:8888" || cfg.Routes[0].StripPrefix || cfg.Routes[0].RequiredPrivilege != "service.llm" {
		t.Errorf("routes[0] = %+v, want /llm -> http://127.0.0.1:8888 strip false service.llm", cfg.Routes[0])
	}
	if cfg.Routes[1].Prefix != "/asr" || cfg.Routes[1].Upstream != "http://127.0.0.1:5092" || !cfg.Routes[1].StripPrefix || cfg.Routes[1].RequiredPrivilege != "service.asr" {
		t.Errorf("routes[1] = %+v, want /asr -> http://127.0.0.1:5092 strip true service.asr", cfg.Routes[1])
	}
	if cfg.Routes[0].ResourcePool != "dialog" {
		t.Errorf("routes[0].ResourcePool = %q, want dialog", cfg.Routes[0].ResourcePool)
	}
	if cfg.Routes[1].ResourcePool != "" {
		t.Errorf("routes[1].ResourcePool = %q, want empty (unpooled route)", cfg.Routes[1].ResourcePool)
	}
	if len(cfg.ResourcePools) != 2 {
		t.Fatalf("resource_pools = %d, want 2", len(cfg.ResourcePools))
	}
	dialog := cfg.ResourcePools["dialog"]
	if dialog.RequestsPerMinute != 20 || dialog.Burst != 2 || dialog.MaxConcurrent != 2 {
		t.Errorf("resource_pools.dialog = %+v, want 20/2/2", dialog)
	}
	if dialog.MaxQueueSize == nil || *dialog.MaxQueueSize != 8 {
		t.Errorf("resource_pools.dialog.max_queue_size = %v, want 8", dialog.MaxQueueSize)
	}
	if dialog.MaxWaitSeconds == nil || *dialog.MaxWaitSeconds != 5 {
		t.Errorf("resource_pools.dialog.max_wait_seconds = %v, want 5", dialog.MaxWaitSeconds)
	}
	if dialog.resolvedQueueSize() != 8 || dialog.resolvedMaxWaitSeconds() != 5 {
		t.Errorf("dialog resolved queue settings = %d/%d, want 8/5", dialog.resolvedQueueSize(), dialog.resolvedMaxWaitSeconds())
	}
	if batch := cfg.ResourcePools["batch"]; batch.RequestsPerMinute != 0 || batch.Burst != 0 || batch.MaxConcurrent != 0 {
		t.Errorf("resource_pools.batch = %+v, want the unlimited 0/0/0", batch)
	}
}

func TestLoadConfigInvalid(t *testing.T) {
	const goodRoute = `{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test"}`
	cases := []struct {
		name    string
		content string
	}{
		{"malformed json", `{"listen": `},
		{"empty object only", `{}`},
		{"duplicate top-level field", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"listen":"127.0.0.1:8080"}`},
		{"duplicate route field case-insensitive", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","Prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false}]}`},
		{"trailing data", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `]} extra`},
		{"unknown top-level field", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"bogus":true}`},
		{"unknown route field", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip":true}]}`},
		{"empty routes list", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[]}`},
		{"missing routes", `{"listen":"127.0.0.1:8080","keys_file":"keys.json"}`},
		{"missing keys_file", `{"listen":"127.0.0.1:8080","routes":[` + goodRoute + `]}`},
		{"empty keys_file", `{"listen":"127.0.0.1:8080","keys_file":"","routes":[` + goodRoute + `]}`},
		{"missing listen", `{"routes":[` + goodRoute + `]}`},
		{"empty listen", `{"listen":"","routes":[` + goodRoute + `]}`},
		{"listen without port", `{"listen":"127.0.0.1","routes":[` + goodRoute + `]}`},
		{"listen with non-numeric port", `{"listen":"127.0.0.1:http","routes":[` + goodRoute + `]}`},
		{"duplicate prefixes", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `,{"prefix":"/api","upstream":"http://127.0.0.1:9999","strip_prefix":false}]}`},
		{"empty prefix", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix without leading slash", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"llm","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix is root", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix with trailing slash", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/llm/","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix with encoded character", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/ll%6D","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix with dot segment", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/llm/.","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix with empty segment", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/llm//v1","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix with query character", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/llm?x","upstream":"http://127.0.0.1:8888"}]}`},
		{"prefix with whitespace", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/llm v1","upstream":"http://127.0.0.1:8888"}]}`},
		{"upstream empty", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":""}]}`},
		{"upstream without scheme", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"127.0.0.1:8888"}]}`},
		{"upstream wrong scheme", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"ftp://127.0.0.1:8888"}]}`},
		{"upstream with credentials", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://user:pass@127.0.0.1:8888"}]}`},
		{"upstream with query", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888?debug=1"}]}`},
		{"upstream with fragment", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888#frag"}]}`},
		{"upstream with base path", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888/api"}]}`},
		{"upstream missing host", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://"}]}`},
		{"missing required_privilege", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false}]}`},
		{"empty required_privilege", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":""}]}`},
		{"required_privilege with space", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"tool time"}]}`},
		{"required_privilege wildcard", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.*"}]}`},
		{"required_privilege leading dot", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":".service"}]}`},
		{"required_privilege trailing dot", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service."}]}`},
		{"required_privilege empty segment", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service..llm"}]}`},
		{"required_privilege with comma", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service,llm"}]}`},
		{"trusted_proxies bare IP without prefix", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"trusted_proxies":["10.10.0.2"]}`},
		{"trusted_proxies not a CIDR", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"trusted_proxies":["not-a-cidr"]}`},
		{"trusted_proxies out of range bits", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"trusted_proxies":["10.0.0.0/99"]}`},
		{"trusted_proxies empty entry", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"trusted_proxies":[""]}`},
		{"trusted_proxies with trailing space", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"trusted_proxies":["10.0.0.0/8 "]}`},
		{"trusted_proxies not an array", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"trusted_proxies":"10.0.0.0/8"}`},
		{"trusted_proxies IPv4-mapped IPv6 (R17)", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"trusted_proxies":["::ffff:10.10.0.2/120"]}`},
		{"resource_pool unknown reference", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test","resource_pool":"ghost"}]}`},
		{"negative requests_per_minute", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":-1,"burst":2,"max_concurrent":2}}}`},
		{"negative burst", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":-1,"max_concurrent":2}}}`},
		{"burst zero with rate limiting", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":0,"max_concurrent":2}}}`},
		{"negative max_concurrent", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":-1}}}`},
		{"fractional requests_per_minute", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":1.5,"burst":2,"max_concurrent":2}}}`},
		{"pool entry not an object", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":5}}`},
		{"unknown field in pool", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":2,"extra":1}}}`},
		{"negative max_queue_size", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":2,"max_queue_size":-1}}}`},
		{"max_wait_seconds zero", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":2,"max_wait_seconds":0}}}`},
		{"max_wait_seconds negative", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":2,"max_wait_seconds":-5}}}`},
		{"fractional max_queue_size", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":2,"max_queue_size":1.5}}}`},
		{"max_wait_seconds not a number", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":2,"max_wait_seconds":"30"}}}`},
		{"max_queue_size not a number", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `],"resource_pools":{"dialog":{"requests_per_minute":60,"burst":2,"max_concurrent":2,"max_queue_size":true}}}`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := loadConfig(writeConfigFile(t, tc.content)); err == nil {
				t.Fatalf("loadConfig accepted invalid config:\n%s", tc.content)
			}
		})
	}
}

func TestLoadConfigMissingFile(t *testing.T) {
	if _, err := loadConfig(filepath.Join(t.TempDir(), "does-not-exist.json")); err == nil {
		t.Fatal("loadConfig accepted a missing file")
	}
}

func TestLoadConfigEmptyFile(t *testing.T) {
	if _, err := loadConfig(writeConfigFile(t, "")); err == nil {
		t.Fatal("loadConfig accepted an empty file")
	}
}

func TestParseUpstreamOrigin(t *testing.T) {
	valid := []string{
		"http://127.0.0.1:8889",
		"https://example.com",
		"http://127.0.0.1:8889/",
		"http://[::1]:8080",
	}
	for _, raw := range valid {
		u, err := parseUpstreamOrigin(raw)
		if err != nil {
			t.Errorf("parseUpstreamOrigin(%q): %v", raw, err)
			continue
		}
		if u.Scheme != "http" && u.Scheme != "https" {
			t.Errorf("parseUpstreamOrigin(%q): scheme = %q", raw, u.Scheme)
		}
	}

	invalid := []string{
		"",
		"127.0.0.1:8888",
		"ftp://127.0.0.1:8888",
		"/llm",
		"http://",
		"http://user@127.0.0.1:8888",
		"http://user:pass@127.0.0.1:8888",
		"http://127.0.0.1:8888?x=1",
		"http://127.0.0.1:8888#",
		"http://127.0.0.1:8888/base",
		"http://127.0.0.1:8888//",
	}
	for _, raw := range invalid {
		if _, err := parseUpstreamOrigin(raw); err == nil {
			t.Errorf("parseUpstreamOrigin(%q) accepted an invalid upstream", raw)
		}
	}
}

// TestUpstreamErrorsDoNotLeakURL verifies that error messages for invalid
// upstreams name only the configuration entry and the reason — never the
// URL itself, which may carry credentials. url.Parse errors embed the
// offending URL, so they must be replaced, not wrapped.
func TestUpstreamErrorsDoNotLeakURL(t *testing.T) {
	const goodRoute = `{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test"}`
	cases := []struct {
		name     string
		upstream string
	}{
		{"credentials in url", "http://synthetic-user:synthetic-secret@127.0.0.1:8888"},
		{"malformed url", "http://[synthetic-secret"},
		{"query with secret", "http://127.0.0.1:8888?token=synthetic-secret"},
		{"wrong scheme", "synthetic-secret://127.0.0.1:8888"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			content := fmt.Sprintf(
				`{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[%s,{"prefix":"/asr","upstream":%q,"strip_prefix":false}]}`,
				goodRoute, tc.upstream)
			_, err := loadConfig(writeConfigFile(t, content))
			if err == nil {
				t.Fatalf("loadConfig accepted %q", tc.upstream)
			}
			msg := err.Error()
			for _, secret := range []string{"synthetic-secret", "synthetic-user", "token="} {
				if strings.Contains(msg, secret) {
					t.Errorf("error leaks %q: %s", secret, msg)
				}
			}
			if !strings.Contains(msg, "routes[1]") {
				t.Errorf("error should name the failing entry, got: %s", msg)
			}
		})
	}
}

func TestValidatePrefix(t *testing.T) {
	valid := []string{"/llm", "/asr", "/llm/v1", "/a-b_c.d", "/v1.0/models"}
	for _, p := range valid {
		if err := validatePrefix(p); err != nil {
			t.Errorf("validatePrefix(%q): %v", p, err)
		}
	}

	invalid := []string{
		"",
		"llm",
		"/",
		"/llm/",
		"/llm//v1",
		"/llm/.",
		"/llm/..",
		"/ll%6D",
		"/llm?x",
		"/llm#x",
		"/llm\\x",
		"/llm v1",
		"/llm\tv1",
	}
	for _, p := range invalid {
		if err := validatePrefix(p); err == nil {
			t.Errorf("validatePrefix(%q) accepted an invalid prefix", p)
		}
	}
}

// TestCheckDuplicateJSONFields verifies the shared duplicate-field guard:
// the same field name twice within one object is an error (matched
// case-insensitively, like encoding/json does), while equal names in
// different objects or array elements are fine.
func TestCheckDuplicateJSONFields(t *testing.T) {
	valid := []string{
		`{"listen":"127.0.0.1:8080","routes":[{"prefix":"/api"}]}`,
		`{"tags":["a","b"],"listen":"x"}`, // array elements are not keys
		`{"x":1,"routes":[{"x":2}]}`,      // same name in different objects
		`{"nested":{"a":1,"b":{"c":2}}}`,
		`[{"a":1},{"a":2}]`, // separate array elements
		`{"empty":{},"also_empty":[]}`,
		`{"a":"1","b":"1"}`, // equal values, distinct keys

		`{"label":"user \u00e9","keys":[]}`, // non-ASCII inside a value is fine
	}
	for _, doc := range valid {
		if err := checkDuplicateJSONFields([]byte(doc)); err != nil {
			t.Errorf("checkDuplicateJSONFields(%s) = %v, want nil", doc, err)
		}
	}
	// Non-ASCII field names are rejected (their folding is ambiguous
	// between strings.ToLower and encoding/json); the JSON escapes keep
	// this test source ASCII.
	rejected := []string{
		`{"label":"x","l\u00e4bel":"y"}`,
		`{"keys":[{"l\u00e4bel":"x"}],"version":1}`,
		`{"\u212a":1}`,
	}
	for _, doc := range rejected {
		if err := checkDuplicateJSONFields([]byte(doc)); err == nil {
			t.Errorf("checkDuplicateJSONFields(%s) = nil, want non-ASCII field name error", doc)
		}
	}
	duplicates := []string{
		`{"listen":"a","listen":"b"}`,
		`{"listen":"a","LISTEN":"b"}`,                // case-insensitive fold
		`{"routes":[{"prefix":"/a","Prefix":"/b"}]}`, // inside a nested object
		`{"a":{"x":1,"x":2}}`,
		`{"a":[],"b":[],"a":[]}`,
		`{"tags":["a"],"tags":["b"]}`,
	}
	for _, doc := range duplicates {
		if err := checkDuplicateJSONFields([]byte(doc)); err == nil {
			t.Errorf("checkDuplicateJSONFields(%s) = nil, want duplicate error", doc)
		}
	}
}

// TestExampleConfigIsValid keeps the shipped example configuration and
// example key store in sync with the validation rules.
func TestExampleConfigIsValid(t *testing.T) {
	cfg, err := loadConfig("config.example.json")
	if err != nil {
		t.Fatalf("config.example.json must be a valid configuration: %v", err)
	}
	if len(cfg.Routes) < 2 {
		t.Errorf("config.example.json should contain at least two routes, got %d", len(cfg.Routes))
	}
	for _, rc := range cfg.Routes {
		if !strings.HasPrefix(rc.Prefix, "/") {
			t.Errorf("config.example.json: prefix %q must start with '/'", rc.Prefix)
		}
		if rc.RequiredPrivilege == "" {
			t.Errorf("config.example.json: route %q must declare a required_privilege", rc.Prefix)
		}
	}
	if _, err := loadKeyStore(cfg.keysPath); err != nil {
		t.Errorf("the referenced example key store must be valid: %v", err)
	}
}

// TestPoolQueueDefaults verifies the queue setting defaults: missing
// max_queue_size and max_wait_seconds resolve to 32 and 30, while
// explicit values (including max_queue_size 0, which disables queueing)
// are kept as configured.
func TestPoolQueueDefaults(t *testing.T) {
	const goodRoute = `{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test"}`
	path := writeConfigFile(t, `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[`+goodRoute+`],"resource_pools":{"plain":{"requests_per_minute":60,"burst":2,"max_concurrent":2},"disabled":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":0},"custom":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":4,"max_wait_seconds":7}}}`)
	cfg, err := loadConfig(path)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	plain := cfg.ResourcePools["plain"]
	if plain.resolvedQueueSize() != defaultPoolQueueSize || plain.resolvedMaxWaitSeconds() != defaultPoolMaxWaitSeconds {
		t.Errorf("plain pool resolved = %d/%d, want defaults %d/%d", plain.resolvedQueueSize(), plain.resolvedMaxWaitSeconds(), defaultPoolQueueSize, defaultPoolMaxWaitSeconds)
	}
	disabled := cfg.ResourcePools["disabled"]
	if disabled.resolvedQueueSize() != 0 {
		t.Errorf("disabled pool queue size = %d, want 0 (queueing disabled)", disabled.resolvedQueueSize())
	}
	custom := cfg.ResourcePools["custom"]
	if custom.resolvedQueueSize() != 4 || custom.resolvedMaxWaitSeconds() != 7 {
		t.Errorf("custom pool resolved = %d/%d, want 4/7", custom.resolvedQueueSize(), custom.resolvedMaxWaitSeconds())
	}
	if cap := poolIdentityQueueCap(custom.resolvedQueueSize()); cap != 2 {
		t.Errorf("derived identity cap = %d, want 2 (half of 4, rounded up)", cap)
	}
}

// TestHTTPConfigSection verifies the optional http section: explicit
// values are kept, missing fields resolve to the task 11 defaults, and
// the resolved timeout values are the seconds times time.Second.
func TestHTTPConfigSection(t *testing.T) {
	const goodRoute = `{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test"}`
	path := writeConfigFile(t, `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[`+goodRoute+`],"http":{"read_header_timeout_seconds":5,"idle_timeout_seconds":120,"max_header_bytes":16384,"max_body_bytes":1048576,"shutdown_timeout_seconds":10}}`)
	cfg, err := loadConfig(path)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	h := cfg.HTTP
	if h.resolvedReadHeaderTimeout() != 5*time.Second {
		t.Errorf("read header timeout = %v, want 5s", h.resolvedReadHeaderTimeout())
	}
	if h.resolvedIdleTimeout() != 120*time.Second {
		t.Errorf("idle timeout = %v, want 120s", h.resolvedIdleTimeout())
	}
	if h.resolvedMaxHeaderBytes() != 16384 {
		t.Errorf("max header bytes = %d, want 16384", h.resolvedMaxHeaderBytes())
	}
	if h.resolvedMaxBodyBytes() != 1048576 {
		t.Errorf("max body bytes = %d, want 1048576", h.resolvedMaxBodyBytes())
	}
	if h.resolvedShutdownTimeout() != 10*time.Second {
		t.Errorf("shutdown timeout = %v, want 10s", h.resolvedShutdownTimeout())
	}

	// A missing http section (or single missing fields) uses the
	// defaults.
	path2 := writeConfigFile(t, `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[`+goodRoute+`]}`)
	cfg2, err := loadConfig(path2)
	if err != nil {
		t.Fatalf("loadConfig without http section: %v", err)
	}
	d := cfg2.HTTP
	if d.resolvedReadHeaderTimeout() != time.Duration(defaultReadHeaderTimeoutSeconds)*time.Second ||
		d.resolvedIdleTimeout() != time.Duration(defaultIdleTimeoutSeconds)*time.Second ||
		d.resolvedMaxHeaderBytes() != defaultMaxHeaderBytes ||
		d.resolvedMaxBodyBytes() != defaultMaxBodyBytes ||
		d.resolvedShutdownTimeout() != time.Duration(defaultShutdownTimeoutSeconds)*time.Second {
		t.Errorf("defaults not applied: %+v", d)
	}
}

// TestHTTPConfigInvalid verifies that non-positive explicit values,
// duration-overflowing timeouts, unknown fields and invalid per-route
// overrides abort configuration validation.
func TestHTTPConfigInvalid(t *testing.T) {
	const goodRoute = `{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test"}`
	base := `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[` + goodRoute + `]`
	cases := []struct {
		name    string
		content string
	}{
		{"read header timeout zero", base + `,"http":{"read_header_timeout_seconds":0}}`},
		{"read header timeout negative", base + `,"http":{"read_header_timeout_seconds":-1}}`},
		{"idle timeout zero", base + `,"http":{"idle_timeout_seconds":0}}`},
		{"shutdown timeout zero", base + `,"http":{"shutdown_timeout_seconds":0}}`},
		{"max header bytes zero", base + `,"http":{"max_header_bytes":0}}`},
		{"max body bytes negative", base + `,"http":{"max_body_bytes":-1}}`},
		{"timeout exceeds duration range", base + `,"http":{"read_header_timeout_seconds":10000000000}}`},
		{"unknown field in http", base + `,"http":{"nope":1}}`},
		{"http not an object", base + `,"http":5}`},
		{"route max body bytes zero", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test","max_body_bytes":0}]}`},
		{"route response header timeout negative", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test","response_header_timeout_seconds":-1}]}`},
		{"route response header timeout fractional", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test","response_header_timeout_seconds":1.5}]}`},
		{"route response header timeout overflow", `{"listen":"127.0.0.1:8080","keys_file":"keys.json","routes":[{"prefix":"/api","upstream":"http://127.0.0.1:8888","strip_prefix":false,"required_privilege":"service.test","response_header_timeout_seconds":10000000000}]}`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := loadConfig(writeConfigFile(t, tc.content)); err == nil {
				t.Fatalf("loadConfig accepted invalid config:\n%s", tc.content)
			}
		})
	}
}
