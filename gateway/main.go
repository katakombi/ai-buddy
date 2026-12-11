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
// (Authorization: Bearer or X-API-Key) and are then authorized against
// the route's required_privilege: the authenticated identity must carry
// exactly that privilege from its profile (case-sensitive comparison, no
// wildcards, no implicit grants). A valid key without the required
// privilege is answered with HTTP 403 and never reaches the upstream.
// Client forwarding headers and the credential headers are removed so
// the external key never reaches the upstream. Missing or invalid keys
// are answered with HTTP 401.
//
// Authenticated and authorized requests additionally carry a trusted
// authorization context to the upstream as internal headers: X-AI-Buddy-
// Principal (the authenticated key's label), X-AI-Buddy-Privileges (the
// full privilege list, comma-separated without spaces) and X-AI-Buddy-
// Request-ID (32 lowercase hexadecimal characters from crypto/rand,
// unique per request). The context travels request-locally through the
// request context and the headers are set inside the ReverseProxy
// Rewrite function, after the standard library removed hop-by-hop
// headers; client-supplied X-AI-Buddy-* headers are stripped and cannot
// alter the generated ones. Backends must accept these headers only from
// a trusted gateway (see README).
//
// This stage is intended for local testing only: no rate limiting and no
// config hot reload. The key store (keys and profiles together) is
// re-read every few seconds and swapped atomically, so key and privilege
// changes apply without a restart (see startKeyStoreReload).
package main

import (
	"context"
	crand "crypto/rand"
	"encoding/hex"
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
	"sync/atomic"
)

// route is one compiled routing entry: a validated prefix bound to a
// pre-created ReverseProxy for its upstream, plus the privilege a request
// must hold to use it.
type route struct {
	prefix            string
	stripPrefix       bool
	requiredPrivilege string
	proxy             *httputil.ReverseProxy
}

// Internal authorization-context headers. They are set by the gateway
// for authenticated and authorized requests only, inside the
// ReverseProxy Rewrite function — after the standard library removed
// hop-by-hop headers — so neither client-supplied copies nor a
// manipulated Connection header can alter them.
const (
	headerPrincipal  = "X-AI-Buddy-Principal"
	headerPrivileges = "X-AI-Buddy-Privileges"
	headerRequestID  = "X-AI-Buddy-Request-ID"
)

// authContextKey is the private context key under which the handler
// stores the authorization context of a request. Its unexported type
// compares by identity only, so no other code can collide with it.
type authContextKey struct{}

// authContext is the trusted authorization context of one request: the
// label of the authenticated key, its privileges and a per-request ID.
// It travels request-locally through the request context to the
// Rewrite function; nothing global is mutated and no request data is
// shared between requests.
type authContext struct {
	principal  string
	privileges []string
	requestID  string
}

// newRequestID returns 16 cryptographically random bytes from
// crypto/rand as 32 lowercase hexadecimal characters, used as the
// X-AI-Buddy-Request-ID of one request.
func newRequestID() (string, error) {
	var b [16]byte
	if _, err := crand.Read(b[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(b[:]), nil
}

// newReverseProxy builds the reverse proxy for the given upstream origin.
//
// The Rewrite function routes every request to the target origin with
// SetURL, which joins the (empty) target base path and rewrites the
// outbound Host header to the target's host, and attaches the internal
// authorization-context headers from the request-local context. Setting
// them inside Rewrite happens after the standard library removed the
// hop-by-hop headers, so a manipulated Connection header cannot delete
// them again. FlushInterval -1 flushes after every write so that SSE
// events reach the client immediately instead of waiting for a full
// buffer. Client cancellation propagates automatically because
// ReverseProxy derives the upstream request from the inbound request
// context. The default error handler answers HTTP 502 when the upstream
// is unreachable.
func newReverseProxy(target *url.URL) *httputil.ReverseProxy {
	return &httputil.ReverseProxy{
		FlushInterval: -1,
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			// A request without an authorization context (which cannot
			// happen for proxied requests) simply gets no internal
			// headers.
			if ac, ok := pr.Out.Context().Value(authContextKey{}).(*authContext); ok {
				pr.Out.Header.Set(headerPrincipal, ac.principal)
				pr.Out.Header.Set(headerPrivileges, strings.Join(ac.privileges, ","))
				pr.Out.Header.Set(headerRequestID, ac.requestID)
			}
		},
	}
}

// buildRoutes compiles the configuration into routes, creating one
// ReverseProxy instance per entry exactly once at startup. The result is
// sorted by prefix length so that the longest matching prefix wins.
func buildRoutes(cfg *Config) ([]route, error) {
	routes := make([]route, 0, len(cfg.Routes))
	for i, rc := range cfg.Routes {
		target, err := parseUpstreamOrigin(rc.Upstream)
		if err != nil {
			return nil, fmt.Errorf("routes[%d]: %w", i, err)
		}
		routes = append(routes, route{
			prefix:            rc.Prefix,
			stripPrefix:       rc.StripPrefix,
			requiredPrivilege: rc.RequiredPrivilege,
			proxy:             newReverseProxy(target),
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

// ambiguousPath reports whether the request path must be rejected (HTTP
// 400) because it could bypass routing boundaries once the upstream
// normalizes it.
//
// The check is deliberately conservative: any percent-encoding on the
// wire (RawPath set) or a literal percent sign in the decoded path is
// rejected outright. That covers encoded separators, encoded dots,
// double-encoded separators and encoded control characters in one sweep;
// the trade-off is that paths which legitimately need percent-encoding
// are rejected too (raw, unescaped non-ASCII paths remain routable).
// On top of that the decoded path must not contain double slashes, dot
// segments, literal backslashes, whitespace or control characters.
func ambiguousPath(u *url.URL) bool {
	if u == nil {
		return true
	}
	if u.RawPath != "" || strings.Contains(u.Path, "%") {
		return true
	}
	return ambiguousDecodedPath(u.Path)
}

// ambiguousDecodedPath checks a path that is known to contain no
// percent-encoding. It is also applied to the path remaining after prefix
// stripping, so a stripped result can never smuggle in an ambiguous
// construct either.
func ambiguousDecodedPath(path string) bool {
	if strings.Contains(path, "\\") {
		return true
	}
	if strings.Contains(path, "//") {
		return true
	}
	for _, seg := range strings.Split(path, "/") {
		if seg == "." || seg == ".." {
			return true
		}
	}
	for i := 0; i < len(path); i++ {
		if path[i] <= ' ' || path[i] == 0x7F {
			return true
		}
	}
	return false
}

// isStrippedClientHeader reports whether a request header belongs to a
// category that must never reach the upstream: forwarding metadata
// (Forwarded, X-Forwarded-*, X-Real-IP), future AI-Buddy identity
// headers (X-AI-Buddy-*) and the client credentials themselves
// (Authorization, X-API-Key). Names are compared case-insensitively.
func isStrippedClientHeader(name string) bool {
	lower := strings.ToLower(name)
	switch {
	case lower == "forwarded",
		lower == "x-real-ip",
		lower == "authorization",
		lower == "x-api-key":
		return true
	case strings.HasPrefix(lower, "x-forwarded-"),
		strings.HasPrefix(lower, "x-ai-buddy-"):
		return true
	}
	return false
}

// stripClientHeaders removes all client-supplied headers of the categories
// listed in isStrippedClientHeader from h, so neither forwarding metadata
// nor the external API key reaches the upstream. No replacement headers
// are added at this stage.
func stripClientHeaders(h http.Header) {
	for name := range h {
		if isStrippedClientHeader(name) {
			delete(h, name)
		}
	}
}

// hasPrivilege reports whether privileges contains name. The comparison
// is exact and case-sensitive; there are no wildcards and no implicit
// grants. This is the whole authorization check of the gateway.
func hasPrivilege(privileges []string, name string) bool {
	for _, p := range privileges {
		if p == name {
			return true
		}
	}
	return false
}

// newRouterHandler returns the gateway handler. The routes and their
// ReverseProxy instances are fixed at startup; the key store is read from
// the atomic pointer once per request, so every request authenticates
// against exactly one consistent snapshot even while a hot reload swaps
// the store underneath. With strip_prefix enabled the configured prefix
// is removed from the upstream path; an empty resulting path becomes '/'.
func newRouterHandler(routes []route, active *atomic.Pointer[keyStore]) http.Handler {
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
		// One store snapshot per request: a hot reload swap can never
		// change the store this request authenticates against midway.
		store := active.Load()
		cred, hasCred := extractCredential(r)
		if !hasCred {
			writeAuthError(w)
			return
		}
		// The identity comes from the same store snapshot the request
		// authenticated against; authorization never reloads the store.
		ident, ok := store.matchKey(cred)
		if !ok {
			writeAuthError(w)
			return
		}
		// Authorization: the identity must carry the route's required
		// privilege. Keys without a profile carry no privileges and are
		// denied here; rejected requests never reach the upstream.
		if !hasPrivilege(ident.privileges, rt.requiredPrivilege) {
			writeAuthzError(w)
			return
		}
		// Build the request-local authorization context from the same
		// identity the request authenticated against; the key store is
		// not loaded again here.
		requestID, err := newRequestID()
		if err != nil {
			log.Printf("gateway: request id generation failed: %v", err)
			http.Error(w, "Internal Server Error", http.StatusInternalServerError)
			return
		}
		r = r.WithContext(context.WithValue(r.Context(), authContextKey{}, &authContext{
			principal:  ident.label,
			privileges: ident.privileges,
			requestID:  requestID,
		}))
		// Forwarding metadata and the external credential must never
		// reach the upstream.
		stripClientHeaders(r.Header)
		if !rt.stripPrefix {
			rt.proxy.ServeHTTP(w, r)
			return
		}
		upstreamPath := strings.TrimPrefix(r.URL.Path, rt.prefix)
		if upstreamPath == "" {
			upstreamPath = "/"
		}
		// Defense in depth: the stripped result must be unambiguous too.
		if ambiguousDecodedPath(upstreamPath) {
			http.Error(w, "Bad Request: ambiguous path", http.StatusBadRequest)
			return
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

	// The key store is validated before the listener starts, then kept
	// current in the background; the worker stops when the server does.
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)
	stopReload := startKeyStoreReload(cfg.keysPath, active, keyStoreReloadInterval, log.Printf)
	defer stopReload()

	srv := &http.Server{Addr: cfg.Listen, Handler: newRouterHandler(routes, active)}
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
