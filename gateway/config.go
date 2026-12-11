package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// RouteConfig is one routing entry of the JSON configuration.
type RouteConfig struct {
	Prefix      string `json:"prefix"`
	Upstream    string `json:"upstream"`
	StripPrefix bool   `json:"strip_prefix"`
}

// Config is the layout of the JSON configuration file.
type Config struct {
	Listen   string        `json:"listen"`
	KeysFile string        `json:"keys_file"`
	Routes   []RouteConfig `json:"routes"`

	// keysPath is the resolved location of the key store. Relative
	// keys_file paths resolve against the configuration file's directory;
	// loadConfig fills this field.
	keysPath string
}

// loadConfig reads, decodes and validates the JSON configuration file.
// Unknown fields at any level are rejected. All errors are returned before
// the listener starts, so an invalid configuration aborts the program.
func loadConfig(path string) (*Config, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open config %s: %w", path, err)
	}
	defer f.Close()

	dec := json.NewDecoder(f)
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
	if err := cfg.validate(); err != nil {
		return nil, fmt.Errorf("config %s: %w", path, err)
	}
	if filepath.IsAbs(cfg.KeysFile) {
		cfg.keysPath = cfg.KeysFile
	} else {
		cfg.keysPath = filepath.Join(filepath.Dir(path), cfg.KeysFile)
	}
	return &cfg, nil
}

// validate checks the listen address and every route entry.
func (c *Config) validate() error {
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
	}
	return nil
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

// parseUpstreamOrigin parses and validates an upstream URL. Only absolute
// HTTP(S) origins are accepted: no credentials, no query, no fragment and
// no additional base path (an empty path or '/' counts as no path).
func parseUpstreamOrigin(raw string) (*url.URL, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, fmt.Errorf("invalid upstream URL %q: %w", raw, err)
	}
	if u.Scheme != "http" && u.Scheme != "https" {
		return nil, fmt.Errorf("upstream %q: scheme must be http or https", raw)
	}
	if u.Host == "" {
		return nil, fmt.Errorf("upstream %q: missing host", raw)
	}
	if u.User != nil {
		return nil, fmt.Errorf("upstream %q: must not contain credentials", raw)
	}
	if u.Opaque != "" {
		return nil, fmt.Errorf("upstream %q: must be an absolute origin URL", raw)
	}
	// A raw check covers empty query/fragment markers (e.g. "http://host?")
	// that the structured URL fields cannot distinguish from absent ones.
	if strings.ContainsAny(raw, "?#") {
		return nil, fmt.Errorf("upstream %q: must not contain a query or fragment", raw)
	}
	if u.Path != "" && u.Path != "/" {
		return nil, fmt.Errorf("upstream %q: must not contain a base path", raw)
	}
	return u, nil
}
