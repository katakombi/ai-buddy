package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// RouteConfig is one routing entry of the JSON configuration.
// RequiredPrivilege is mandatory: a request must authenticate with a key
// whose profile carries exactly this privilege (exact, case-sensitive
// comparison; no wildcards, no implicit grants). Missing or malformed
// values are configuration errors before the listener starts.
// ResourcePool optionally names a resource_pools entry whose token bucket
// gates the route; several routes may share one pool and routes without
// a pool are unlimited. Unknown pool references are configuration errors.
type RouteConfig struct {
	Prefix            string `json:"prefix"`
	Upstream          string `json:"upstream"`
	StripPrefix       bool   `json:"strip_prefix"`
	RequiredPrivilege string `json:"required_privilege"`
	ResourcePool      string `json:"resource_pool"`
	// MaxBodyBytes optionally overrides the global http.max_body_bytes
	// for this route, e.g. for audio or image uploads. It must be
	// positive; a missing field means the global value.
	MaxBodyBytes *int `json:"max_body_bytes"`
	// ResponseHeaderTimeoutSeconds optionally overrides the default
	// upstream response header timeout for this route. It must be
	// positive; a missing field means the transport default.
	ResponseHeaderTimeoutSeconds *int `json:"response_header_timeout_seconds"`
	// UploadTimeoutSeconds optionally overrides the global
	// http.upload_timeout_seconds for this route. It must be positive;
	// a missing field means the global value.
	UploadTimeoutSeconds *int `json:"upload_timeout_seconds"`
	// UpstreamSecretFile optionally names a file holding the shared
	// secret this route presents to its upstream as the internal
	// X-AI-Buddy-Gateway-Auth header (task 15a R45). It resolves
	// against the configuration file's directory, like keys_file.
	// The secret is never logged. A missing or empty file aborts
	// configuration loading.
	UpstreamSecretFile string `json:"upstream_secret_file"`

	// upstreamSecret is the resolved secret content, set by loadConfig.
	upstreamSecret string
}

// resolvedMaxBodyBytes returns the effective upload limit of this route
// in bytes: the route override when present, otherwise the global value.
func (rc RouteConfig) resolvedMaxBodyBytes(cfg *Config) int64 {
	if rc.MaxBodyBytes != nil {
		return int64(*rc.MaxBodyBytes)
	}
	return cfg.HTTP.resolvedMaxBodyBytes()
}

// resolvedUploadTimeout returns the effective upload deadline of this
// route: the route override when present, otherwise the global value.
func (rc RouteConfig) resolvedUploadTimeout(cfg *Config) time.Duration {
	if rc.UploadTimeoutSeconds != nil {
		return secondsToDuration(*rc.UploadTimeoutSeconds)
	}
	return cfg.HTTP.resolvedUploadTimeout()
}

// ResourcePoolConfig is one entry of the resource_pools map: the capacity
// settings of a resource pool. RequestsPerMinute is the continuous refill
// rate of the pool's token economy (0 means unlimited), Burst is the
// token capacity and must be positive whenever rate limiting is enabled,
// MaxConcurrent is the maximum number of parallel requests (0 means
// unlimited). Negative values are configuration errors.
type ResourcePoolConfig struct {
	RequestsPerMinute int `json:"requests_per_minute"`
	Burst             int `json:"burst"`
	MaxConcurrent     int `json:"max_concurrent"`
	// MaxQueueSize is the hard upper bound of waiting requests per
	// pool; 0 disables queueing (saturated pools answer 429 immediately)
	// and a missing field means the default. The per-identity queue cap
	// is derived from it (half of the queue size, rounded up).
	MaxQueueSize *int `json:"max_queue_size"`
	// MaxWaitSeconds bounds how long a request may wait in the queue
	// before it is removed and answered with 429; it must be positive
	// and a missing field means the default. The bound covers the queue
	// only, never the upstream processing that follows.
	MaxWaitSeconds *int `json:"max_wait_seconds"`
}

// Config is the layout of the JSON configuration file.
type Config struct {
	Listen   string        `json:"listen"`
	KeysFile string        `json:"keys_file"`
	Routes   []RouteConfig `json:"routes"`

	// TrustedProxies lists CIDRs whose sender IP the gateway accepts as
	// a trusted proxy: for a request arriving from one of them, the
	// single X-Real-IP header value is the client IP. A missing or empty
	// list means no trusted proxy; such requests then use their
	// immediate sender IP and all forwarding headers are ignored.
	TrustedProxies []string `json:"trusted_proxies"`

	// ResourcePools maps pool names to their capacity settings. Routes
	// reference pools by name through routes[].resource_pool; several
	// routes may share one pool, and each pool keeps an independent
	// capacity state. A missing or empty map means no pools.
	ResourcePools map[string]ResourcePoolConfig `json:"resource_pools"`

	// HTTP holds the optional server hardening settings; a missing
	// section (or individual fields) uses the defaults.
	HTTP HTTPConfig `json:"http"`

	// Logging holds the optional logging settings; a missing section
	// (or individual fields) uses the defaults.
	Logging LoggingConfig `json:"logging"`

	// keysPath is the resolved location of the key store. Relative
	// keys_file paths resolve against the configuration file's directory;
	// loadConfig fills this field.
	keysPath string

	// trustedPrefixes holds the validated trusted_proxies CIDRs;
	// validate fills this field.
	trustedPrefixes []netip.Prefix
}

// loadConfig reads, decodes and validates the JSON configuration file.
// Unknown fields at any level and duplicate field names are rejected. All
// errors are returned before the listener starts, so an invalid
// configuration aborts the program.
func loadConfig(path string) (*Config, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("open config %s: %w", path, err)
	}

	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	var cfg Config
	if err := dec.Decode(&cfg); err != nil {
		if errors.Is(err, io.EOF) {
			return nil, fmt.Errorf("config %s is empty", path)
		}
		return nil, fmt.Errorf("parse config %s: %w", path, err)
	}
	var trailing json.RawMessage
	if err := dec.Decode(&trailing); !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("config %s: unexpected data after the JSON object", path)
	}
	if err := checkDuplicateJSONFields(data); err != nil {
		return nil, fmt.Errorf("config %s: %w", path, err)
	}
	if err := cfg.validate(); err != nil {
		return nil, fmt.Errorf("config %s: %w", path, err)
	}
	if filepath.IsAbs(cfg.KeysFile) {
		cfg.keysPath = cfg.KeysFile
	} else {
		cfg.keysPath = filepath.Join(filepath.Dir(path), cfg.KeysFile)
	}
	// Resolve and read every route's upstream secret (task 15a R45).
	// The secret never appears in an error message: only the configured
	// path and the route index are reported.
	for i := range cfg.Routes {
		rc := &cfg.Routes[i]
		if rc.UpstreamSecretFile == "" {
			continue
		}
		secretPath := rc.UpstreamSecretFile
		if !filepath.IsAbs(secretPath) {
			secretPath = filepath.Join(filepath.Dir(path), secretPath)
		}
		data, err := os.ReadFile(secretPath)
		if err != nil {
			return nil, fmt.Errorf("routes[%d]: upstream_secret_file: %w", i, err)
		}
		secret := strings.TrimSpace(string(data))
		if secret == "" {
			return nil, fmt.Errorf("routes[%d]: upstream_secret_file %q is empty", i, rc.UpstreamSecretFile)
		}
		rc.upstreamSecret = secret
	}
	return &cfg, nil
}

// validate checks the listen address, every route entry and the
// trusted_proxies CIDRs.
func (c *Config) validate() error {
	if err := c.HTTP.validate(); err != nil {
		return fmt.Errorf("http: %w", err)
	}
	if err := c.Logging.validate(); err != nil {
		return fmt.Errorf("logging: %w", err)
	}
	if c.Listen == "" {
		return errors.New("listen address is required")
	}
	_, port, err := net.SplitHostPort(c.Listen)
	if err != nil {
		return fmt.Errorf("invalid listen address %q: %w", c.Listen, err)
	}
	portNum, err := strconv.Atoi(port)
	if err != nil || portNum < 0 || portNum > 65535 {
		return fmt.Errorf("invalid listen port in %q", c.Listen)
	}
	if c.KeysFile == "" {
		return errors.New("keys_file is required")
	}
	if len(c.Routes) == 0 {
		return errors.New("routes must not be empty")
	}
	seen := make(map[string]int, len(c.Routes))
	for i, rc := range c.Routes {
		if err := validatePrefix(rc.Prefix); err != nil {
			return fmt.Errorf("routes[%d] (prefix %q): %w", i, rc.Prefix, err)
		}
		if first, dup := seen[rc.Prefix]; dup {
			return fmt.Errorf("routes[%d]: prefix %q is duplicated (also routes[%d])", i, rc.Prefix, first)
		}
		seen[rc.Prefix] = i
		if _, err := parseUpstreamOrigin(rc.Upstream); err != nil {
			return fmt.Errorf("routes[%d] (prefix %q): %w", i, rc.Prefix, err)
		}
		if err := validatePrivilegeName(rc.RequiredPrivilege); err != nil {
			return fmt.Errorf("routes[%d] (prefix %q): required_privilege %w", i, rc.Prefix, err)
		}
		if rc.ResourcePool != "" {
			if _, ok := c.ResourcePools[rc.ResourcePool]; !ok {
				return fmt.Errorf("routes[%d] (prefix %q): resource_pool %q is not defined in resource_pools", i, rc.Prefix, rc.ResourcePool)
			}
		}
		// Per-route overrides are validated last so existing failure
		// rows keep failing for their intended reason.
		if rc.MaxBodyBytes != nil && *rc.MaxBodyBytes <= 0 {
			return fmt.Errorf("routes[%d] (prefix %q): max_body_bytes must be positive", i, rc.Prefix)
		}
		if rc.ResponseHeaderTimeoutSeconds != nil {
			if *rc.ResponseHeaderTimeoutSeconds <= 0 {
				return fmt.Errorf("routes[%d] (prefix %q): response_header_timeout_seconds must be positive", i, rc.Prefix)
			}
			if int64(*rc.ResponseHeaderTimeoutSeconds) > maxSafeTimeoutSeconds {
				return fmt.Errorf("routes[%d] (prefix %q): response_header_timeout_seconds exceeds the supported range", i, rc.Prefix)
			}
		}
		if rc.UploadTimeoutSeconds != nil {
			if *rc.UploadTimeoutSeconds <= 0 {
				return fmt.Errorf("routes[%d] (prefix %q): upload_timeout_seconds must be positive", i, rc.Prefix)
			}
			if int64(*rc.UploadTimeoutSeconds) > maxSafeTimeoutSeconds {
				return fmt.Errorf("routes[%d] (prefix %q): upload_timeout_seconds exceeds the supported range", i, rc.Prefix)
			}
		}
	}
	// trusted_proxies is optional; every entry must be a valid CIDR
	// (net/netip). A missing or empty list means no trusted proxy.
	c.trustedPrefixes = nil
	if len(c.TrustedProxies) > 0 {
		c.trustedPrefixes = make([]netip.Prefix, 0, len(c.TrustedProxies))
		for i, entry := range c.TrustedProxies {
			prefix, err := netip.ParsePrefix(entry)
			if err != nil {
				return fmt.Errorf("trusted_proxies[%d]: %q is not a valid CIDR", i, entry)
			}
			// R17: IPv4-mapped IPv6 CIDRs are rejected; use a plain
			// IPv4 CIDR for IPv4 proxies instead.
			if prefix.Addr().Is4In6() {
				return fmt.Errorf("trusted_proxies[%d]: %q is an IPv4-mapped IPv6 CIDR; use a plain IPv4 CIDR", i, entry)
			}
			c.trustedPrefixes = append(c.trustedPrefixes, prefix)
		}
	}
	// resource_pools is optional; pool names are visited in sorted order
	// so error messages stay deterministic.
	poolNames := make([]string, 0, len(c.ResourcePools))
	for name := range c.ResourcePools {
		poolNames = append(poolNames, name)
	}
	sort.Strings(poolNames)
	for _, name := range poolNames {
		pool := c.ResourcePools[name]
		if pool.RequestsPerMinute < 0 {
			return fmt.Errorf("resource_pools.%s: requests_per_minute must not be negative", name)
		}
		if pool.Burst < 0 {
			return fmt.Errorf("resource_pools.%s: burst must not be negative", name)
		}
		if pool.RequestsPerMinute > 0 && pool.Burst == 0 {
			return fmt.Errorf("resource_pools.%s: burst must be positive when requests_per_minute enables rate limiting", name)
		}
		if pool.MaxConcurrent < 0 {
			return fmt.Errorf("resource_pools.%s: max_concurrent must not be negative", name)
		}
		if pool.MaxQueueSize != nil && *pool.MaxQueueSize < 0 {
			return fmt.Errorf("resource_pools.%s: max_queue_size must not be negative", name)
		}
		if pool.MaxWaitSeconds != nil && *pool.MaxWaitSeconds <= 0 {
			return fmt.Errorf("resource_pools.%s: max_wait_seconds must be positive", name)
		}
	}
	return nil
}

// Default pool queue settings applied when the matching config field is
// missing. defaultPoolQueueSize 0 would disable queueing, so the
// pointer-typed config fields distinguish "missing" from "explicit".
const (
	defaultPoolQueueSize      = 32
	defaultPoolMaxWaitSeconds = 30
)

// Default HTTP server settings, applied when the matching field of the
// optional "http" section is missing. There is deliberately no default
// WriteTimeout or blanket request timeout: a global deadline would abort
// long SSE streams and slow uploads.
const (
	defaultReadHeaderTimeoutSeconds = 10
	defaultIdleTimeoutSeconds       = 60
	defaultMaxHeaderBytes           = 32768
	defaultMaxBodyBytes             = 33554432
	defaultShutdownTimeoutSeconds   = 30
	defaultUploadTimeoutSeconds     = 120
)

// maxSafeTimeoutSeconds is the largest whole-second value that converts
// to a time.Duration without overflowing int64 nanoseconds; larger
// configured values are configuration errors.
const maxSafeTimeoutSeconds = int64(math.MaxInt64) / int64(time.Second)

// HTTPConfig is the optional "http" section of the configuration: the
// server hardening settings. Pointer-typed fields distinguish
// "missing" (use the default) from "explicit"; every explicit value must
// be positive.
type HTTPConfig struct {
	// ReadHeaderTimeoutSeconds bounds the time the server waits for the
	// complete request headers. There is no ReadTimeout or WriteTimeout:
	// slow uploads and long SSE streams must not hit a blanket deadline.
	ReadHeaderTimeoutSeconds *int `json:"read_header_timeout_seconds"`
	// IdleTimeoutSeconds bounds how long an idle keep-alive connection
	// stays open between requests.
	IdleTimeoutSeconds *int `json:"idle_timeout_seconds"`
	// MaxHeaderBytes bounds the size of the request headers; larger
	// requests are answered by the server itself with HTTP 431.
	MaxHeaderBytes *int `json:"max_header_bytes"`
	// MaxBodyBytes is the default upload limit per request; routes may
	// override it. Oversized requests are answered with HTTP 413.
	MaxBodyBytes *int `json:"max_body_bytes"`
	// ShutdownTimeoutSeconds bounds the graceful shutdown window: after
	// it elapsed, remaining connections are force-closed.
	ShutdownTimeoutSeconds *int `json:"shutdown_timeout_seconds"`
	// UploadTimeoutSeconds bounds the request body read phase only
	// (queue wait and response processing are not counted); routes may
	// override it. Exceeding it aborts the upstream call and answers
	// HTTP 408 while no response has begun.
	UploadTimeoutSeconds *int `json:"upload_timeout_seconds"`
}

// validate checks every explicit field: positive values only, and timeout
// values within the range that converts to a time.Duration safely.
func (h HTTPConfig) validate() error {
	timeouts := []struct {
		name string
		val  *int
	}{
		{"read_header_timeout_seconds", h.ReadHeaderTimeoutSeconds},
		{"idle_timeout_seconds", h.IdleTimeoutSeconds},
		{"shutdown_timeout_seconds", h.ShutdownTimeoutSeconds},
		{"upload_timeout_seconds", h.UploadTimeoutSeconds},
	}
	for _, f := range timeouts {
		if f.val == nil {
			continue
		}
		if *f.val <= 0 {
			return fmt.Errorf("%s must be positive", f.name)
		}
		if int64(*f.val) > maxSafeTimeoutSeconds {
			return fmt.Errorf("%s exceeds the supported range", f.name)
		}
	}
	for _, f := range []struct {
		name string
		val  *int
	}{
		{"max_header_bytes", h.MaxHeaderBytes},
		{"max_body_bytes", h.MaxBodyBytes},
	} {
		if f.val != nil && *f.val <= 0 {
			return fmt.Errorf("%s must be positive", f.name)
		}
	}
	return nil
}

func secondsToDuration(seconds int) time.Duration {
	return time.Duration(seconds) * time.Second
}

// resolvedReadHeaderTimeout returns the configured read header timeout
// with the default applied.
func (h HTTPConfig) resolvedReadHeaderTimeout() time.Duration {
	if h.ReadHeaderTimeoutSeconds != nil {
		return secondsToDuration(*h.ReadHeaderTimeoutSeconds)
	}
	return secondsToDuration(defaultReadHeaderTimeoutSeconds)
}

// resolvedIdleTimeout returns the configured idle timeout with the
// default applied.
func (h HTTPConfig) resolvedIdleTimeout() time.Duration {
	if h.IdleTimeoutSeconds != nil {
		return secondsToDuration(*h.IdleTimeoutSeconds)
	}
	return secondsToDuration(defaultIdleTimeoutSeconds)
}

// resolvedMaxHeaderBytes returns the configured header size limit with
// the default applied.
func (h HTTPConfig) resolvedMaxHeaderBytes() int {
	if h.MaxHeaderBytes != nil {
		return *h.MaxHeaderBytes
	}
	return defaultMaxHeaderBytes
}

// resolvedMaxBodyBytes returns the configured default upload limit with
// the default applied.
func (h HTTPConfig) resolvedMaxBodyBytes() int64 {
	if h.MaxBodyBytes != nil {
		return int64(*h.MaxBodyBytes)
	}
	return defaultMaxBodyBytes
}

// resolvedShutdownTimeout returns the configured shutdown window with
// the default applied.
func (h HTTPConfig) resolvedShutdownTimeout() time.Duration {
	if h.ShutdownTimeoutSeconds != nil {
		return secondsToDuration(*h.ShutdownTimeoutSeconds)
	}
	return secondsToDuration(defaultShutdownTimeoutSeconds)
}

// resolvedUploadTimeout returns the configured upload deadline with the
// default applied.
func (h HTTPConfig) resolvedUploadTimeout() time.Duration {
	if h.UploadTimeoutSeconds != nil {
		return secondsToDuration(*h.UploadTimeoutSeconds)
	}
	return secondsToDuration(defaultUploadTimeoutSeconds)
}

// LoggingConfig is the optional "logging" section: the level of the
// JSON logger on stderr plus the switches for request logging and
// client IP logging. Pointer-typed booleans distinguish "missing" (use
// the default) from "explicit".
type LoggingConfig struct {
	// Level is one of debug, info, warn, error; a missing value means
	// info.
	Level string `json:"level"`
	// Requests enables the per-request access log entry; a missing
	// value means true.
	Requests *bool `json:"requests"`
	// ClientIP enables the client IP field in access log entries; a
	// missing value means false (the IP is then omitted entirely).
	ClientIP *bool `json:"client_ip"`
}

// defaultLoggingLevel is applied when logging.level is missing.
const defaultLoggingLevel = "info"

// resolvedLevel returns the configured log level with the default applied.
func (l LoggingConfig) resolvedLevel() string {
	if l.Level == "" {
		return defaultLoggingLevel
	}
	return l.Level
}

// resolvedRequests reports whether access log entries are written.
func (l LoggingConfig) resolvedRequests() bool {
	if l.Requests != nil {
		return *l.Requests
	}
	return true
}

// resolvedClientIP reports whether access log entries may contain the
// client IP.
func (l LoggingConfig) resolvedClientIP() bool {
	if l.ClientIP != nil {
		return *l.ClientIP
	}
	return false
}

// validate checks the log level; unknown values abort configuration
// validation before the listener starts.
func (l LoggingConfig) validate() error {
	switch l.resolvedLevel() {
	case "debug", "info", "warn", "error":
		return nil
	}
	return fmt.Errorf("level %q is not one of debug, info, warn, error", l.resolvedLevel())
}

// resolvedQueueSize returns the configured max_queue_size with the
// default applied.
func (p ResourcePoolConfig) resolvedQueueSize() int {
	if p.MaxQueueSize != nil {
		return *p.MaxQueueSize
	}
	return defaultPoolQueueSize
}

// resolvedMaxWaitSeconds returns the configured max_wait_seconds with
// the default applied.
func (p ResourcePoolConfig) resolvedMaxWaitSeconds() int {
	if p.MaxWaitSeconds != nil {
		return *p.MaxWaitSeconds
	}
	return defaultPoolMaxWaitSeconds
}

// validatePrefix checks that a route prefix is a clean absolute path. It
// must start with '/', must not be the root, must not end with '/', must
// not contain empty or dot segments, and must not contain characters that
// would create routing ambiguity ('%', '?', '#', '\', whitespace or
// control characters).
func validatePrefix(p string) error {
	if p == "" {
		return errors.New("prefix must not be empty")
	}
	if p[0] != '/' {
		return errors.New("prefix must start with '/'")
	}
	if p == "/" {
		return errors.New("prefix must not be the root '/'")
	}
	if strings.HasSuffix(p, "/") {
		return errors.New("prefix must not end with '/'")
	}
	if strings.ContainsAny(p, "%?#\\") {
		return errors.New(`prefix must not contain '%', '?', '#' or '\'`)
	}
	for i := 0; i < len(p); i++ {
		if p[i] <= ' ' || p[i] == 0x7F {
			return errors.New("prefix must not contain whitespace or control characters")
		}
	}
	for _, seg := range strings.Split(strings.TrimPrefix(p, "/"), "/") {
		if seg == "" {
			return errors.New("prefix must not contain empty segments")
		}
		if seg == "." || seg == ".." {
			return errors.New("prefix must not contain dot segments")
		}
	}
	return nil
}

// privilegeNamePattern is the allowed format of a privilege name, shared
// between the key store's profile privileges and a route's
// required_privilege (R14): dot-separated segments of letters, digits,
// underscores and hyphens. Spaces, control characters, commas, wildcards
// and empty segments are all rejected.
var privilegeNamePattern = regexp.MustCompile(`^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$`)

// validatePrivilegeName checks that a privilege name follows the allowed
// format. The key store (profile privileges) and the route configuration
// (required_privilege) both use it so the two files enforce the same
// rules.
func validatePrivilegeName(name string) error {
	if !privilegeNamePattern.MatchString(name) {
		return errors.New(`must match [A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)* without empty segments`)
	}
	return nil
}

// parseUpstreamOrigin parses and validates an upstream URL. Only absolute
// HTTP(S) origins are accepted: no credentials, no query, no fragment and
// no additional base path (an empty path or '/' counts as no path).
//
// Error messages never echo the URL itself: url.Parse errors embed the
// offending URL, which may carry credentials, so they are replaced by a
// generic reason. Callers add the configuration entry context.
func parseUpstreamOrigin(raw string) (*url.URL, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, errors.New("invalid URL syntax")
	}
	if u.Scheme != "http" && u.Scheme != "https" {
		return nil, errors.New("scheme must be http or https")
	}
	if u.Host == "" {
		return nil, errors.New("missing host")
	}
	if u.User != nil {
		return nil, errors.New("must not contain credentials")
	}
	if u.Opaque != "" {
		return nil, errors.New("must be an absolute origin URL")
	}
	// A raw check covers empty query/fragment markers (e.g. "http://host?")
	// that the structured URL fields cannot distinguish from absent ones.
	if strings.ContainsAny(raw, "?#") {
		return nil, errors.New("must not contain a query or fragment")
	}
	if u.Path != "" && u.Path != "/" {
		return nil, errors.New("must not contain a base path")
	}
	return u, nil
}

// checkDuplicateJSONFields reports object field names that occur more than
// once within the same JSON object. encoding/json lets the last occurrence
// of a duplicated field win and matches struct fields case-insensitively
// as a fallback, so duplicates would silently overwrite each other; the
// gateway rejects them instead. Field names are folded with strings.ToLower,
// which matches encoding/json for ASCII names, so "label" and "Label" count
// as the same field. Non-ASCII field names are rejected outright: encoding/json
// folds with unicode.SimpleFold (e.g. U+017F LONG S folds to 's'), which can
// disagree with strings.ToLower, and the gateway refuses to guess which
// folding applies. Values (labels, digests) may still contain non-ASCII.
// hasNonASCII reports whether s contains any byte outside the ASCII range.
func hasNonASCII(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] >= 0x80 {
			return true
		}
	}
	return false
}

func checkDuplicateJSONFields(data []byte) error {
	dec := json.NewDecoder(bytes.NewReader(data))
	type level struct {
		isObject bool
		awaiting bool // in an object: the next string token is a field name
		seen     map[string]struct{}
	}
	var stack []level
	for {
		tok, err := dec.Token()
		if err != nil {
			// EOF or a syntax problem: the strict decode reports those.
			return nil
		}
		switch v := tok.(type) {
		case json.Delim:
			switch v {
			case '{':
				stack = append(stack, level{isObject: true, awaiting: true, seen: map[string]struct{}{}})
			case '[':
				stack = append(stack, level{})
			case '}', ']':
				if len(stack) > 0 {
					stack = stack[:len(stack)-1]
				}
				if len(stack) > 0 && stack[len(stack)-1].isObject {
					// The closed container was a value; the parent
					// object expects its next field name again.
					stack[len(stack)-1].awaiting = true
				}
			}
		case string:
			if len(stack) > 0 && stack[len(stack)-1].isObject {
				cur := &stack[len(stack)-1]
				if cur.awaiting {
					if hasNonASCII(v) {
						return errors.New("non-ASCII object field name")
					}
					key := strings.ToLower(v)
					if _, dup := cur.seen[key]; dup {
						return fmt.Errorf("duplicate field %q", v)
					}
					cur.seen[key] = struct{}{}
					cur.awaiting = false
				} else {
					// A value string; the object is ready for the
					// next field name.
					cur.awaiting = true
				}
			}
		default:
			// Numbers, booleans and null as values.
			if len(stack) > 0 && stack[len(stack)-1].isObject && !stack[len(stack)-1].awaiting {
				stack[len(stack)-1].awaiting = true
			}
		}
	}
}
