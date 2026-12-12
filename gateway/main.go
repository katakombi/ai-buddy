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
// The authorization context also carries the trusted client IP of the
// request as X-AI-Buddy-Client-IP. The immediate sender (the host part
// of RemoteAddr) is the client IP unless it matches a configured
// trusted_proxies CIDR; for a request from a trusted proxy the single
// X-Real-IP header value is the client IP, and missing, multiple or
// invalid values are answered with HTTP 400 without reaching the
// upstream. X-Forwarded-For is never evaluated, IPv4-mapped IPv6
// addresses are unmapped and addresses with a zone identifier are
// invalid.
//
// Task 09 added resource pools: routes may reference a named pool with
// requests_per_minute, burst and max_concurrent. Key store profiles may
// carry a relative weight (1..100) and a fair_share_per_ip flag, resolved
// at load time and swapped atomically with the keys.
//
// Task 10 turns the pool into a weighted admission scheduler: token state,
// concurrency slots and the waiting queue of one pool are managed under a
// single mutex, so token consumption, deficit-round-robin queue selection
// and slot allocation happen atomically together. Requests to a saturated
// pool wait in a bounded queue (fairness cap per identity) instead of
// being rejected immediately; only requests beyond a queue bound are
// answered with HTTP 429 and a Retry-After header. Profile weights drive
// the round-robin deficit credit and persist across admission decisions.
// Slots are cancellation-safe: a slot allocated just before a client
// disconnect is released exactly once.
//
// Task 10a completes the scheduler: fair_share_per_ip is now evaluated
// as a second scheduling level (round robin between the waiting client
// IP groups of an identity, IPv6 aggregated to /64, FIFO inside each
// group); pool queues are configurable via max_queue_size (default 32,
// 0 disables queueing) and max_wait_seconds (default 30, expiry answers
// 429); immediate admission only happens while the queue is empty; the
// token timer is avoided while all slots are busy; drained identities
// and IP groups leave the scheduler immediately, discarding their
// deficit credit; and the scheduling parameters of a waiting identity
// stay constant until its queue drains.
//
// Task 11 hardens the HTTP surface for multiuser operation: an optional
// "http" section configures the read header timeout, the idle timeout,
// the header and body size limits and the graceful shutdown window (all
// positive, defaults applied when missing). Upstream calls go through an
// explicitly configured shared transport with connection timeouts; there
// is no global WriteTimeout or blanket request timeout, so long SSE
// streams survive. Request bodies are bounded by max_body_bytes (routes
// may override it): a known oversized Content-Length is answered with
// HTTP 413 before scheduler admission, and unknown-length (chunked)
// bodies are limited while streaming. A custom ReverseProxy error
// handler answers unreachable upstreams with 502, upstream timeouts
// before the response began with 504 and exceeded body limits with 413,
// as static JSON bodies without internal details. On SIGINT/SIGTERM the
// gateway stops accepting new requests (503), releases queued scheduler
// requests, lets running requests finish within the shutdown window,
// then force-closes the rest, stops the scheduler timers and the key
// store reload worker, and closes idle upstream connections.
//
// This stage is intended for local testing only. The key store
// (keys and profiles together) is re-read every few seconds and swapped
// atomically, so key, privilege and weight changes apply without a restart
// (see startKeyStoreReload).
package main

import (
	"context"
	crand "crypto/rand"
	"encoding/hex"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"net/url"
	"os"
	"os/signal"
	"sort"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
)

// Static JSON error bodies of the gateway itself (task 11 and the auth
// errors). Like the auth and rate-limit bodies they are fixed strings,
// so writing them cannot fail and they never leak internal addresses,
// credentials or detailed network errors (R16 pattern).
const (
	badGatewayErrorBody      = `{"error":{"message":"upstream request failed","type":"api_error","code":"bad_gateway"}}`
	gatewayTimeoutErrorBody  = `{"error":{"message":"upstream request timed out","type":"api_error","code":"gateway_timeout"}}`
	requestTooLargeErrorBody = `{"error":{"message":"request body too large","type":"invalid_request_error","code":"request_too_large"}}`
	shutdownErrorBody        = `{"error":{"message":"server is shutting down","type":"api_error","code":"server_shutting_down"}}`
)

// writeGatewayError answers an HTTP error with the given static JSON
// body.
func writeGatewayError(w http.ResponseWriter, status int, body string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	io.WriteString(w, body)
}

// isTimeoutError reports whether err represents a timeout: a deadline
// cancellation or any network error whose Timeout method is true (dial
// timeouts, TLS handshake timeouts and the transport's response header
// timeout all qualify).
func isTimeoutError(err error) bool {
	if errors.Is(err, context.DeadlineExceeded) {
		return true
	}
	var netErr net.Error
	if errors.As(err, &netErr) && netErr.Timeout() {
		return true
	}
	return false
}

// handleProxyError is the ReverseProxy ErrorHandler of every route
// (task 11). The standard library calls it only when the upstream round
// trip failed before any response header was written, so it can never
// produce a second error response after a stream began. Client
// cancellation ends processing without an answer; an exceeded request
// body limit is answered with 413; upstream timeouts before the response
// began with 504; everything else (unreachable upstream, refused
// connection, ...) with 502. All answers are static JSON bodies without
// internal addresses, credentials or detailed network errors. When the
// body limit was exceeded while streaming an unknown-length body, parts
// of it may already have reached the upstream; the gateway does not
// promise full upstream isolation in that case.
func handleProxyError(w http.ResponseWriter, r *http.Request, err error) {
	if r.Context().Err() != nil {
		// The client is gone; there is nothing to answer.
		return
	}
	var maxBytesErr *http.MaxBytesError
	if errors.As(err, &maxBytesErr) {
		writeGatewayError(w, http.StatusRequestEntityTooLarge, requestTooLargeErrorBody)
		return
	}
	if isTimeoutError(err) {
		writeGatewayError(w, http.StatusGatewayTimeout, gatewayTimeoutErrorBody)
		return
	}
	writeGatewayError(w, http.StatusBadGateway, badGatewayErrorBody)
}

// upstreamTimeouts holds the transport timeouts of the gateway's upstream
// connections (task 11).
type upstreamTimeouts struct {
	connectTimeout        time.Duration
	tlsHandshakeTimeout   time.Duration
	responseHeaderTimeout time.Duration
	idleConnTimeout       time.Duration
	expectContinueTimeout time.Duration
}

// defaultUpstreamTimeouts are the explicit transport defaults; a route
// may override the response header timeout, which builds one additional
// transport instance for that route only when needed.
var defaultUpstreamTimeouts = upstreamTimeouts{
	connectTimeout:        10 * time.Second,
	tlsHandshakeTimeout:   10 * time.Second,
	responseHeaderTimeout: 120 * time.Second,
	idleConnTimeout:       90 * time.Second,
	expectContinueTimeout: time.Second,
}

// newUpstreamTransport builds one shared upstream transport. Connection
// pooling and keep-alive stay enabled; the Proxy field is deliberately
// nil so the gateway never picks up HTTP_PROXY or HTTPS_PROXY from the
// environment. There is no blanket deadline here that could cut a
// running SSE stream: only the connect, TLS handshake, response header
// and expect-continue phases are bounded.
func newUpstreamTransport(t upstreamTimeouts) *http.Transport {
	return &http.Transport{
		DialContext:           (&net.Dialer{Timeout: t.connectTimeout, KeepAlive: 30 * time.Second}).DialContext,
		TLSHandshakeTimeout:   t.tlsHandshakeTimeout,
		ResponseHeaderTimeout: t.responseHeaderTimeout,
		IdleConnTimeout:       t.idleConnTimeout,
		ExpectContinueTimeout: t.expectContinueTimeout,
		MaxIdleConns:          128,
		MaxIdleConnsPerHost:   32,
	}
}

// route is one compiled routing entry: a validated prefix bound to a
// pre-created ReverseProxy for its upstream, plus the privilege a request
// must hold to use it.
type route struct {
	prefix            string
	stripPrefix       bool
	requiredPrivilege string
	// maxBodyBytes is the effective upload limit of the route (task 11):
	// the per-route override or the global http.max_body_bytes.
	maxBodyBytes int64
	// sched gates the route when it references a resource pool that
	// limits rate or concurrency; nil means the route is unlimited.
	// Routes sharing a pool share the same scheduler instance.
	sched *poolScheduler
	proxy *httputil.ReverseProxy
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
	headerClientIP   = "X-AI-Buddy-Client-IP"
)

// authContextKey is the private context key under which the handler
// stores the authorization context of a request. Its unexported type
// compares by identity only, so no other code can collide with it.
type authContextKey struct{}

// authContext is the trusted authorization context of one request: the
// label of the authenticated key, its privileges, the trusted client IP
// and a per-request ID. It travels request-locally through the request
// context to the Rewrite function; nothing global is mutated and no
// request data is shared between requests.
type authContext struct {
	principal  string
	privileges []string
	clientIP   netip.Addr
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

// parseClientAddr parses a bare IP address as found in X-Real-IP or in
// the host part of RemoteAddr. Addresses with a zone identifier are
// rejected: the zone is link-local scope information that is
// meaningless once the packet has arrived. IPv4-mapped IPv6 addresses
// are unmapped so an IPv4 client is reported consistently as IPv4.
func parseClientAddr(s string) (netip.Addr, bool) {
	addr, err := netip.ParseAddr(s)
	if err != nil || addr.Zone() != "" {
		return netip.Addr{}, false
	}
	return addr.Unmap(), true
}

// isTrustedProxy reports whether the immediate sender addr falls into
// any of the configured trusted-proxy CIDRs.
func isTrustedProxy(prefixes []netip.Prefix, addr netip.Addr) bool {
	for _, p := range prefixes {
		if p.Contains(addr) {
			return true
		}
	}
	return false
}

// resolveClientIP determines the trusted client IP of a request.
//
// The immediate sender (the host part of r.RemoteAddr) is the only
// source when it is not a configured trusted proxy: in that case every
// forwarding header is ignored. When the sender is a trusted proxy, the
// single X-Real-IP header value is the only source; it must contain
// exactly one valid IP address, otherwise resolution fails and the
// request is answered with HTTP 400 before any upstream call. X-Real-
// IP is read before the forwarding headers are stripped. X-Forwarded-
// For is never evaluated.
func resolveClientIP(r *http.Request, trustedPrefixes []netip.Prefix) (netip.Addr, bool) {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return netip.Addr{}, false
	}
	sender, ok := parseClientAddr(host)
	if !ok {
		return netip.Addr{}, false
	}
	if !isTrustedProxy(trustedPrefixes, sender) {
		return sender, true
	}
	values := r.Header.Values("X-Real-IP")
	if len(values) != 1 {
		return netip.Addr{}, false
	}
	client, ok := parseClientAddr(strings.TrimSpace(values[0]))
	if !ok {
		return netip.Addr{}, false
	}
	return client, true
}

// newReverseProxy builds the reverse proxy for the given upstream origin
// and transport. The Rewrite function routes every request to the target
// origin with SetURL, which joins the (empty) target base path and
// rewrites the outbound Host header to the target's host, and attaches
// the internal authorization-context headers from the request-local
// context. Setting them inside Rewrite happens after the standard library
// removed the hop-by-hop headers, so a manipulated Connection header
// cannot delete them again. FlushInterval -1 flushes after every write so
// that SSE events reach the client immediately instead of waiting for a
// full buffer. Client cancellation propagates automatically because
// ReverseProxy derives the upstream request from the inbound request
// context. The error handler answers unreachable upstreams with 502,
// upstream timeouts with 504 and exceeded body limits with 413.
func newReverseProxy(target *url.URL, transport http.RoundTripper) *httputil.ReverseProxy {
	return &httputil.ReverseProxy{
		Transport:     transport,
		FlushInterval: -1,
		ErrorHandler:  handleProxyError,
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			// A request without an authorization context (which cannot
			// happen for proxied requests) simply gets no internal
			// headers.
			if ac, ok := pr.Out.Context().Value(authContextKey{}).(*authContext); ok {
				pr.Out.Header.Set(headerPrincipal, ac.principal)
				pr.Out.Header.Set(headerPrivileges, strings.Join(ac.privileges, ","))
				pr.Out.Header.Set(headerClientIP, ac.clientIP.String())
				pr.Out.Header.Set(headerRequestID, ac.requestID)
			}
		},
	}
}

// buildRoutes compiles the configuration into routes, creating one
// ReverseProxy instance per entry exactly once at startup. It also
// returns every upstream transport that was created: one shared instance
// plus one extra per route that overrides the response header timeout.
// The result is sorted by prefix length so that the longest matching
// prefix wins.
func buildRoutes(cfg *Config) ([]route, []*http.Transport, error) {
	// One scheduler per limited pool; routes sharing a pool share the
	// same scheduler. Pools with requests_per_minute 0 and
	// max_concurrent 0 are unlimited and get no scheduler. Schedulers
	// live with the routes, so key store reloads never reset capacity.
	schedulers := make(map[string]*poolScheduler)
	sharedTransport := newUpstreamTransport(defaultUpstreamTimeouts)
	transports := []*http.Transport{sharedTransport}
	routes := make([]route, 0, len(cfg.Routes))
	for i, rc := range cfg.Routes {
		target, err := parseUpstreamOrigin(rc.Upstream)
		if err != nil {
			return nil, nil, fmt.Errorf("routes[%d]: %w", i, err)
		}
		transport := sharedTransport
		if rc.ResponseHeaderTimeoutSeconds != nil {
			// Only routes that need a different response header timeout
			// get an additional transport instance (task 11).
			t := defaultUpstreamTimeouts
			t.responseHeaderTimeout = secondsToDuration(*rc.ResponseHeaderTimeoutSeconds)
			transport = newUpstreamTransport(t)
			transports = append(transports, transport)
		}
		var sched *poolScheduler
		if rc.ResourcePool != "" {
			pool := cfg.ResourcePools[rc.ResourcePool]
			if pool.RequestsPerMinute > 0 || pool.MaxConcurrent > 0 {
				sched, _ = schedulers[rc.ResourcePool]
				if sched == nil {
					sched = newPoolScheduler(pool.RequestsPerMinute, pool.Burst, pool.MaxConcurrent,
						pool.resolvedQueueSize(), pool.resolvedMaxWaitSeconds(), time.Now)
					schedulers[rc.ResourcePool] = sched
				}
			}
		}
		routes = append(routes, route{
			prefix:            rc.Prefix,
			stripPrefix:       rc.StripPrefix,
			requiredPrivilege: rc.RequiredPrivilege,
			maxBodyBytes:      rc.resolvedMaxBodyBytes(cfg),
			sched:             sched,
			proxy:             newReverseProxy(target, transport),
		})
	}
	sort.Slice(routes, func(i, j int) bool {
		return len(routes[i].prefix) > len(routes[j].prefix)
	})
	return routes, transports, nil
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

// gateway bundles everything the request handler and the server
// lifecycle need: the compiled routes, the key store snapshot pointer,
// the trusted proxy CIDRs, the upstream transports and the shutdown flag.
type gateway struct {
	cfg            *Config
	routes         []route
	store          *atomic.Pointer[keyStore]
	trustedProxies []netip.Prefix
	transports     []*http.Transport
	shuttingDown   atomic.Bool
}

// newGateway compiles the configuration into routes and upstream
// transports. The caller owns the key store snapshot pointer; run()
// starts the reload worker on it.
func newGateway(cfg *Config, active *atomic.Pointer[keyStore]) (*gateway, error) {
	routes, transports, err := buildRoutes(cfg)
	if err != nil {
		return nil, err
	}
	return &gateway{
		cfg:            cfg,
		routes:         routes,
		store:          active,
		trustedProxies: cfg.trustedPrefixes,
		transports:     transports,
	}, nil
}

// newHTTPServer builds the hardened HTTP server (task 11). There is
// deliberately no WriteTimeout and no ReadTimeout: a blanket deadline
// would abort long SSE streams and slow uploads; body growth is bounded
// by max_body_bytes instead.
func (gw *gateway) newHTTPServer() *http.Server {
	return &http.Server{
		Addr:              gw.cfg.Listen,
		Handler:           gw.handler(),
		ReadHeaderTimeout: gw.cfg.HTTP.resolvedReadHeaderTimeout(),
		IdleTimeout:       gw.cfg.HTTP.resolvedIdleTimeout(),
		MaxHeaderBytes:    gw.cfg.HTTP.resolvedMaxHeaderBytes(),
	}
}

// drainSchedulers releases every queued request of every route scheduler
// with HTTP 503 and stops all scheduler timers. Admitted requests keep
// their slots and finish normally. Routes sharing a pool share one
// scheduler, so each scheduler is drained exactly once.
func (gw *gateway) drainSchedulers() {
	seen := make(map[*poolScheduler]bool)
	for _, rt := range gw.routes {
		if rt.sched != nil && !seen[rt.sched] {
			seen[rt.sched] = true
			rt.sched.drainForShutdown()
		}
	}
}

// gracefulShutdown runs the shutdown sequence of task 11: new requests
// are answered with 503, queued scheduler requests are released with 503
// and all scheduler timers stop, then running requests get the configured
// window to finish. When the window elapses, remaining connections are
// force-closed, which cancels their request contexts and aborts the
// upstream calls; admitted slots are handed back exactly once through
// the existing cancellation path. It returns the context.DeadlineExceeded
// error of the forced case.
func (gw *gateway) gracefulShutdown(srv *http.Server, timeout time.Duration) error {
	gw.shuttingDown.Store(true)
	gw.drainSchedulers()
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	if err := srv.Shutdown(ctx); err != nil {
		srv.Close()
		return err
	}
	return nil
}

// closeUpstreamConnections closes the idle connections of every upstream
// transport after the server stopped.
func (gw *gateway) closeUpstreamConnections() {
	for _, tr := range gw.transports {
		tr.CloseIdleConnections()
	}
}

// handler returns the gateway handler. The routes and their ReverseProxy
// instances are fixed at startup; the key store is read from the atomic
// pointer once per request, so every request authenticates against
// exactly one consistent snapshot even while a hot reload swaps the store
// underneath. trustedProxies holds the validated CIDRs whose senders may
// supply the client IP via X-Real-IP. With strip_prefix enabled the
// configured prefix is removed from the upstream path; an empty resulting
// path becomes '/'.
func (gw *gateway) handler() http.Handler {
	routes := gw.routes
	trustedProxies := gw.trustedProxies
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Graceful shutdown (task 11): once the shutdown began, no new
		// request is accepted; queued scheduler requests are released
		// with 503 by drainSchedulers.
		if gw.shuttingDown.Load() {
			writeGatewayError(w, http.StatusServiceUnavailable, shutdownErrorBody)
			return
		}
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
		store := gw.store.Load()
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
		// Trusted client IP (task 08): resolved from the immediate sender
		// or — for a trusted proxy — from its X-Real-IP header, before
		// the incoming forwarding headers are stripped. A request whose
		// client IP cannot be determined is rejected with 400 and never
		// reaches the upstream.
		clientIP, ok := resolveClientIP(r, trustedProxies)
		if !ok {
			http.Error(w, "Bad Request: invalid client IP", http.StatusBadRequest)
			return
		}
		// Upload limits (task 11): a known oversized Content-Length is
		// rejected with 413 before scheduler admission, so oversized
		// requests never queue. Unknown-length (chunked) bodies are
		// limited while streaming via MaxBytesReader below; parts of such
		// a body may already have reached the upstream when the limit is
		// hit, and the error handler then answers 413 without promising
		// full upstream isolation.
		if r.ContentLength > rt.maxBodyBytes {
			writeGatewayError(w, http.StatusRequestEntityTooLarge, requestTooLargeErrorBody)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, rt.maxBodyBytes)
		// Resource pool scheduling (task 10/10a): attempted after
		// authentication, authorization and client IP resolution, so
		// invalid or unauthenticated requests never consume capacity or
		// queue. When the pool is saturated the request waits in the
		// pool's bounded queue until admitted, its maximum wait elapses
		// or it is cancelled; requests beyond a queue bound and expired
		// waiters are answered with HTTP 429 and a Retry-After header
		// and never reach the upstream. The capacity slot is held until
		// the upstream call finished. The trusted client IP feeds the
		// identity's fair sharing groups; weight and fair sharing are
		// snapshotted per waiting queue (R22).
		if rt.sched != nil {
			res := rt.sched.acquire(r.Context(), ident.label, ident.weight, ident.fairSharePerIP, clientIP)
			if res.cancelled {
				// The client disconnected while queued; nothing to answer.
				return
			}
			if res.shutdown {
				// The shutdown began while this request was queued.
				writeGatewayError(w, http.StatusServiceUnavailable, shutdownErrorBody)
				return
			}
			if res.adm == nil {
				writeRateLimitError(w, res.retryAfter)
				return
			}
			defer res.adm.release()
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
			clientIP:   clientIP,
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
// startup. On SIGINT or SIGTERM the gateway shuts down gracefully within
// the configured window (task 11).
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

	// The key store is validated before the listener starts, then kept
	// current in the background; the worker stops when the server does.
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)
	stopReload := startKeyStoreReload(cfg.keysPath, active, keyStoreReloadInterval, log.Printf)
	defer stopReload()

	gw, err := newGateway(cfg, active)
	if err != nil {
		return err
	}
	srv := gw.newHTTPServer()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(sigCh)

	serveErr := make(chan error, 1)
	go func() { serveErr <- srv.ListenAndServe() }()
	log.Printf("gateway listening on %s with %d route(s) and %d api key(s)", cfg.Listen, len(gw.routes), len(store.entries))

	select {
	case err := <-serveErr:
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			return err
		}
		return nil
	case sig := <-sigCh:
		log.Printf("gateway: %s received, shutting down gracefully", sig)
		shutdownErr := gw.gracefulShutdown(srv, cfg.HTTP.resolvedShutdownTimeout())
		gw.closeUpstreamConnections()
		if shutdownErr != nil && !errors.Is(shutdownErr, context.DeadlineExceeded) {
			return shutdownErr
		}
		return nil
	}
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
