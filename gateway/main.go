// Command gateway is a minimal HTTP reverse proxy with configurable
// prefix-based service routing and API key authentication.
//
// It forwards method, path, query parameters and request body unchanged,
// passes through upstream status codes and response bodies, streams SSE
// without additional buffering, propagates client cancellation to the
// upstream, and answers HTTP 502 when the upstream is unreachable.
// Requests that match no configured route are answered with HTTP 404, and
// paths containing encoded separators or dot segments are rejected with
// HTTP 400 so that they cannot bypass routing boundaries.
//
// Requests to configured routes authenticate against a SHA-256 key store
// (Authorization: Bearer or X-API-Key) before being forwarded; the
// credential headers are removed so the external key never reaches the
// upstream. Missing or invalid keys are answered with HTTP 401.
//
// This stage is intended for local testing only: no rate limiting, no
// config hot reload, no key store hot reload, no extra privileges.
package main

import (
	"errors"
	"flag"
	"fmt"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"sort"
	"strings"
)

// route is one compiled routing entry: a validated prefix bound to a
// pre-created ReverseProxy for its upstream.
type route struct {
	prefix      string
	stripPrefix bool
	proxy       *httputil.ReverseProxy
}

// newReverseProxy builds the reverse proxy for the given upstream origin.
//
// FlushInterval -1 flushes after every write so that SSE events reach the
// client immediately instead of waiting for a full buffer. Client
// cancellation propagates automatically because ReverseProxy derives the
// upstream request from the inbound request context. The default error
// handler answers HTTP 502 when the upstream is unreachable.
func newReverseProxy(target *url.URL) *httputil.ReverseProxy {
	proxy := httputil.NewSingleHostReverseProxy(target)
	proxy.FlushInterval = -1
	return proxy
}

// buildRoutes compiles the configuration into routes, creating one
// ReverseProxy instance per entry exactly once at startup. The result is
// sorted by prefix length so that the longest matching prefix wins.
func buildRoutes(cfg *Config) ([]route, error) {
	routes := make([]route, 0, len(cfg.Routes))
	for _, rc := range cfg.Routes {
		target, err := parseUpstreamOrigin(rc.Upstream)
		if err != nil {
			return nil, err
		}
		routes = append(routes, route{
			prefix:      rc.Prefix,
			stripPrefix: rc.StripPrefix,
			proxy:       newReverseProxy(target),
		})
	}
	sort.Slice(routes, func(i, j int) bool {
		return len(routes[i].prefix) > len(routes[j].prefix)
	})
	return routes, nil
}

// matchRoute returns the route with the longest matching prefix. Matching
// happens at path segment boundaries: "/llm" matches "/llm" and
// "/llm/v1/models" but not "/llmtest". routes must be sorted by prefix
// length descending (see buildRoutes).
func matchRoute(routes []route, path string) (route, bool) {
	for _, rt := range routes {
		if path == rt.prefix || strings.HasPrefix(path, rt.prefix+"/") {
			return rt, true
		}
	}
	return route{}, false
}

// ambiguousPath reports whether the request path contains constructs that
// could bypass routing boundaries once the upstream normalizes it: literal
// or percent-encoded dot segments and percent-encoded separators. A
// literal backslash in the decoded path counts too, because Go clears
// RawPath when the default re-escaping reproduces the wire form (as for
// "%5C"), and some upstreams treat backslash as a separator.
func ambiguousPath(u *url.URL) bool {
	if u == nil {
		return true
	}
	if strings.Contains(u.Path, "\\") {
		return true
	}
	for _, seg := range strings.Split(u.Path, "/") {
		if seg == "." || seg == ".." {
			return true
		}
	}
	return hasEncodedAmbiguity(u.RawPath)
}

// hasEncodedAmbiguity scans a raw (escaped) path for percent-encoded
// separators ('/', '\') and dots ('.'), in upper or lower case hex digits.
// Malformed escape sequences are treated as ambiguous as well.
func hasEncodedAmbiguity(raw string) bool {
	for i := 0; i < len(raw); i++ {
		if raw[i] != '%' {
			continue
		}
		if i+2 >= len(raw) {
			return true
		}
		hi, ok1 := hexValue(raw[i+1])
		lo, ok2 := hexValue(raw[i+2])
		if !ok1 || !ok2 {
			return true
		}
		switch hi<<4 | lo {
		case '/', '\\', '.':
			return true
		}
		i += 2
	}
	return false
}

// hexValue decodes one hexadecimal digit, accepting upper and lower case.
func hexValue(c byte) (byte, bool) {
	switch {
	case '0' <= c && c <= '9':
		return c - '0', true
	case 'a' <= c && c <= 'f':
		return c - 'a' + 10, true
	case 'A' <= c && c <= 'F':
		return c - 'A' + 10, true
	}
	return 0, false
}

// newRouterHandler returns the gateway handler. The routes, their
// ReverseProxy instances and the key store are fixed at startup; every
// request is matched once, authenticated against the key store and
// forwarded. With strip_prefix enabled the configured prefix is removed
// from the upstream path; an empty resulting path becomes '/'.
func newRouterHandler(routes []route, store *keyStore) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if ambiguousPath(r.URL) {
			http.Error(w, "Bad Request: ambiguous path", http.StatusBadRequest)
			return
		}
		rt, ok := matchRoute(routes, r.URL.Path)
		if !ok {
			http.NotFound(w, r)
			return
		}
		cred, hasCred := extractCredential(r)
		if !hasCred || !store.matchKey(cred) {
			writeAuthError(w)
			return
		}
		// The external credential must never reach the upstream.
		r.Header.Del("Authorization")
		r.Header.Del("X-API-Key")
		if !rt.stripPrefix {
			rt.proxy.ServeHTTP(w, r)
			return
		}
		upstreamPath := strings.TrimPrefix(r.URL.Path, rt.prefix)
		if upstreamPath == "" {
			upstreamPath = "/"
		}
		out := r.Clone(r.Context())
		out.URL.Path = upstreamPath
		out.URL.RawPath = ""
		rt.proxy.ServeHTTP(w, out)
	})
}

// run parses the CLI arguments, loads and validates the configuration and
// serves until the process is terminated. Configuration errors are
// returned before the listener starts, so an invalid setup aborts at
// startup.
func run(args []string) error {
	fs := flag.NewFlagSet("gateway", flag.ContinueOnError)
	configPath := fs.String("config", "", "path to the JSON configuration file (required)")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *configPath == "" {
		return errors.New("--config is required")
	}
	cfg, err := loadConfig(*configPath)
	if err != nil {
		return err
	}
	store, err := loadKeyStore(cfg.keysPath)
	if err != nil {
		return err
	}
	routes, err := buildRoutes(cfg)
	if err != nil {
		return err
	}

	srv := &http.Server{Addr: cfg.Listen, Handler: newRouterHandler(routes, store)}
	log.Printf("gateway listening on %s with %d route(s) and %d api key(s)", cfg.Listen, len(routes), len(store.entries))
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	return nil
}

func main() {
	err := run(os.Args[1:])
	if errors.Is(err, flag.ErrHelp) {
		return
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "gateway: "+err.Error())
		os.Exit(1)
	}
}
