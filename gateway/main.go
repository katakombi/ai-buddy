// Command gateway is a minimal HTTP reverse proxy with configurable
// prefix-based service routing, API key authentication, route privilege
// authorization, weighted resource pools and privacy-preserving logging.
//
// It forwards method, path, query parameters and request body unchanged,
// passes through upstream status codes and response bodies, streams SSE
// without additional buffering, propagates client cancellation to the
// upstream, and answers unreachable upstreams with 502, upstream
// timeouts before the response began with 504, exceeded body limits
// with 413 and exceeded upload deadlines with 408 — always as static
// JSON bodies without internal addresses or credentials. Requests that
// match no configured route are answered with 404, and paths containing
// encoded separators or dot segments are rejected with 400 so that they
// cannot bypass routing boundaries.
//
// Requests to configured routes authenticate against a SHA-256 key
// store (Authorization: Bearer or X-API-Key) and are then authorized
// against the route's required_privilege: the authenticated identity
// must carry exactly that privilege from its profile (case-sensitive
// comparison, no wildcards, no implicit grants). Client forwarding
// headers and the credential headers are removed so the external key
// never reaches the upstream.
//
// Authenticated and authorized requests carry a trusted authorization
// context to the upstream as internal headers: X-AI-Buddy-Principal
// (the key label), X-AI-Buddy-Privileges (comma-separated), X-AI-Buddy-
// Request-ID (server-generated per request; also returned to the client
// in the response header and included in every log event of the
// request) and X-AI-Buddy-Client-IP (the trusted client IP). The
// headers are set inside the ReverseProxy Rewrite function after the
// standard library removed hop-by-hop headers; client-supplied copies
// are stripped and cannot alter them. Backends must accept these
// headers only from a trusted gateway (see README).
//
// Routes may reference resource pools whose token economy, concurrency
// slots and waiting queue are managed by one weighted admission
// scheduler per pool under a single mutex. Profile weights drive the
// round-robin deficit credit and fair_share_per_ip rotates admission
// between the waiting client IP groups of an identity. Saturated pools
// queue instead of rejecting immediately; queue bounds and the maximum
// wait are configurable per pool.
//
// Every completed request produces exactly one structured access log
// entry (JSON on stderr via log/slog) with its outcome, status, timing
// and capacity fields. Logging never contains API keys, credentials,
// request or response bodies, full paths, query parameters or arbitrary
// client headers; the client IP is logged only when explicitly enabled.
//
// On SIGINT/SIGTERM the gateway shuts down gracefully: new requests are
// answered with 503, queued scheduler requests are released, running
// requests finish within the configured window, then remaining
// connections are force-closed, scheduler timers stop, the key store
// reload worker stops and idle upstream connections are closed.
//
// This stage is intended for local testing only. The key store (keys
// and profiles together) is re-read every few seconds and swapped
// atomically, so key, privilege and weight changes apply without a
// restart (see startKeyStoreReload).
package main

import (
	"context"
	crand "crypto/rand"
	"encoding/hex"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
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

// Static JSON error bodies of the gateway itself. Like the auth and
// rate-limit bodies they are fixed strings, so writing them cannot fail
// and they never leak internal addresses, credentials or detailed
// network errors.
const (
	badGatewayErrorBody      = `{"error":{"message":"upstream request failed","type":"api_error","code":"bad_gateway"}}`
	gatewayTimeoutErrorBody  = `{"error":{"message":"upstream request timed out","type":"api_error","code":"gateway_timeout"}}`
	requestTooLargeErrorBody = `{"error":{"message":"request body too large","type":"invalid_request_error","code":"request_too_large"}}`
	shutdownErrorBody        = `{"error":{"message":"server is shutting down","type":"api_error","code":"server_shutting_down"}}`
	uploadTimeoutErrorBody   = `{"error":{"message":"upload timed out","type":"invalid_request_error","code":"upload_timeout"}}`
)

// Outcome taxonomy of the access log: one simple string per terminal
// state of a request. The outcome describes what happened, independent
// of the HTTP status actually sent (a cancelled request has no status).
const (
	outcomeSuccess         = "success"
	outcomeBadRequest      = "bad_request"
	outcomeNotFound        = "not_found"
	outcomeAuthError       = "auth_error"
	outcomeAuthzError      = "authz_error"
	outcomeQueueLimit      = "queue_limit"
	outcomeQueueTimeout    = "queue_timeout"
	outcomeUploadLimit     = "upload_limit"
	outcomeUploadTimeout   = "upload_timeout"
	outcomeUpstreamError   = "upstream_error"
	outcomeUpstreamTimeout = "upstream_timeout"
	outcomeClientCancel    = "client_cancellation"
	outcomeShutdown        = "shutdown"
)

// newLogger builds the gateway's logger: JSON records on stderr. There
// are no log files and no rotation; the standard library owns the
// output stream.
// msTimeAttr rewrites the slog time attribute to a full ISO-8601 UTC
// timestamp with millisecond precision (R110).
func msTimeAttr(groups []string, a slog.Attr) slog.Attr {
	if a.Key == slog.TimeKey {
		a.Value = slog.StringValue(
			a.Value.Time().UTC().Format("2006-01-02T15:04:05.000Z"))
	}
	return a
}

func newLogger(level string) *slog.Logger {
	var lvl slog.Level
	switch level {
	case "debug":
		lvl = slog.LevelDebug
	case "warn":
		lvl = slog.LevelWarn
	case "error":
		lvl = slog.LevelError
	default:
		lvl = slog.LevelInfo
	}
	return slog.New(slog.NewJSONHandler(os.Stderr, &slog.HandlerOptions{
		Level:       lvl,
		ReplaceAttr: msTimeAttr,
	}))
}

// requestStateKey is the private context key under which the handler
// stores the per-request outcome state shared with the ReverseProxy
// error handler. Its unexported type compares by identity only.
type requestStateKey struct{}

// requestState carries the outcome the error handler observed for the
// current request. It is request-local and never shared between
// requests: the error handler sets the upstream outcome while the
// upstream call runs, and the access log reads it after the call
// returned.
type requestState struct {
	outcome string
	// uploadExpired is set by the upload deadline callback before the
	// upstream request is cancelled. The transport error path reports the
	// resulting cancellation as context.Canceled instead of the body read
	// error, so this flag is the reliable signal for answering 408.
	uploadExpired atomic.Bool
}

// accessEntry collects the fields of the single access log entry written
// when a request completes. Fields of phases that did not run stay unset
// and are omitted from the log; no measurement is invented.
type accessEntry struct {
	requestID   string
	beavernetID string
	method      string
	route       string
	pool        string
	principal   string
	outcome     string
	clientIP    netip.Addr
	hasClientIP bool
	weight      int
	hasWeight   bool
	duration    time.Duration
	queueWait   time.Duration
	hasQueue    bool
	upstream    time.Duration
	hasUpstream bool
}

// accessRecorder wraps the ResponseWriter to capture the status and the
// number of response bytes for the access log. It adds no buffering:
// writes pass through immediately, and Unwrap keeps
// http.ResponseController working (flushing and hijacking included), so
// SSE streams keep their immediate-flush behavior and aborted streams
// are captured through the recorded write error.
type accessRecorder struct {
	http.ResponseWriter
	status   int
	written  bool
	bytes    int64
	writeErr error
}

func (rec *accessRecorder) WriteHeader(code int) {
	if code >= 100 && code < 200 {
		// Informational response (100 Continue, 101 Switching Protocols,
		// ...): pass it through but never record it as the final status.
		// The final status follows, or — for a 101 upgrade — the connection
		// is hijacked and nothing more is written through this recorder.
		rec.ResponseWriter.WriteHeader(code)
		return
	}
	if !rec.written {
		rec.status = code
		rec.written = true
	}
	rec.ResponseWriter.WriteHeader(code)
}

func (rec *accessRecorder) Write(p []byte) (int, error) {
	n, err := rec.ResponseWriter.Write(p)
	rec.bytes += int64(n)
	if !rec.written {
		rec.status = http.StatusOK
		rec.written = true
	}
	if err != nil && rec.writeErr == nil {
		rec.writeErr = err
	}
	return n, err
}

// Unwrap exposes the wrapped writer to http.ResponseController.
func (rec *accessRecorder) Unwrap() http.ResponseWriter { return rec.ResponseWriter }

// accessAttrs builds the structured fields of the access log entry.
// Omitted fields mark data that is not available; the client IP is
// added only when client IP logging is explicitly enabled.
func accessAttrs(e *accessEntry, rec *accessRecorder, logClientIP bool) []any {
	attrs := []any{
		"request_id", e.requestID,
		"method", e.method,
		"outcome", e.outcome,
		"duration_ms", e.duration.Milliseconds(),
	}
	if e.beavernetID != "" {
		attrs = append(attrs, "beavernet_request_id", e.beavernetID)
	}
	if e.route != "" {
		attrs = append(attrs, "route", e.route)
	}
	if e.pool != "" {
		attrs = append(attrs, "resource_pool", e.pool)
	}
	if e.principal != "" {
		attrs = append(attrs, "principal", e.principal)
	}
	if rec.written {
		attrs = append(attrs, "status", rec.status, "response_bytes", rec.bytes)
	}
	if e.hasQueue {
		attrs = append(attrs, "queue_wait_ms", e.queueWait.Milliseconds())
	}
	if e.hasWeight {
		attrs = append(attrs, "weight", e.weight)
	}
	if e.hasUpstream {
		attrs = append(attrs, "upstream_duration_ms", e.upstream.Milliseconds())
	}
	if logClientIP && e.hasClientIP {
		attrs = append(attrs, "client_ip", e.clientIP.String())
	}
	return attrs
}

// deadlineController is the slice of http.ResponseController the upload
// guard needs; the real *http.ResponseController satisfies it, and tests
// can substitute a fake.
type deadlineController interface {
	SetReadDeadline(time.Time) error
}

// uploadDeadlineGuard bounds the request body read phase by enforcing a
// read deadline that the handler arms on the connection with
// http.ResponseController.SetReadDeadline. It replaces the former
// goroutine-per-read design: no goroutine is spawned, the read buffer is
// never touched after a read returns, and a stalled client cannot hold
// the request past the deadline because the connection read itself fails
// when the deadline elapses.
//
// The deadline covers the body read phase only. Once the body is fully
// read (EOF) the deadline is cleared, so the upstream processing and any
// response streaming that follow are not limited. If a body read fails
// because the deadline elapsed, the upload timeout is recorded on the
// request state so the error handler can answer 408 while no response
// has begun.
type uploadDeadlineGuard struct {
	body  io.ReadCloser
	ctrl  deadlineController
	state *requestState
	done  bool // the body reached EOF or the deadline elapsed
}

func (g *uploadDeadlineGuard) Read(p []byte) (int, error) {
	n, err := g.body.Read(p)
	if g.done {
		return n, err
	}
	if err == io.EOF {
		// The body is fully read: clear the connection read deadline so
		// the upstream processing and response streaming are unlimited.
		g.done = true
		g.ctrl.SetReadDeadline(time.Time{})
		return n, err
	}
	var netErr net.Error
	if err != nil && errors.As(err, &netErr) && netErr.Timeout() {
		// The upload deadline elapsed during the body read; record it for
		// the error handler. The connection read deadline has already
		// fired, so there is nothing left to clear.
		g.done = true
		g.state.uploadExpired.Store(true)
	}
	return n, err
}

// Close closes the underlying request body. The handler arms and clears
// the deadline within its own lifetime, so no armed deadline is left
// behind once the handler returns.
func (g *uploadDeadlineGuard) Close() error {
	return g.body.Close()
}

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

// handleProxyError is the ReverseProxy ErrorHandler of every route. The
// standard library calls it only when the upstream round trip failed
// before any response header was written, so it can never produce a
// second error response after a stream began. An exceeded upload
// deadline (recorded by the body guard when the connection read deadline
// elapsed) is answered with 408; client cancellation ends processing
// without an answer; an exceeded request body limit is answered with
// 413; upstream timeouts before the response began with 504; everything
// else (unreachable upstream, refused connection, ...) with 502. All answers are static JSON bodies without internal
// addresses, credentials or detailed network errors. The observed
// outcome is recorded in the request-local state for the access log.
func handleProxyError(w http.ResponseWriter, r *http.Request, err error) {
	state, _ := r.Context().Value(requestStateKey{}).(*requestState)
	setOutcome := func(o string) {
		if state != nil && state.outcome == "" {
			state.outcome = o
		}
	}
	if state != nil && state.uploadExpired.Load() {
		// The upload deadline elapsed during the body read and the guard
		// recorded it. The error handler runs before any response was
		// written, so 408 is answerable here. This is checked first because
		// the deadline-triggered body read error can surface as a plain
		// timeout or cancellation rather than a distinguishable error.
		setOutcome(outcomeUploadTimeout)
		writeGatewayError(w, http.StatusRequestTimeout, uploadTimeoutErrorBody)
		return
	}
	if r.Context().Err() != nil {
		// The client is gone; there is nothing to answer.
		setOutcome(outcomeClientCancel)
		return
	}
	var maxBytesErr *http.MaxBytesError
	if errors.As(err, &maxBytesErr) {
		setOutcome(outcomeUploadLimit)
		writeGatewayError(w, http.StatusRequestEntityTooLarge, requestTooLargeErrorBody)
		return
	}
	if isTimeoutError(err) {
		setOutcome(outcomeUpstreamTimeout)
		writeGatewayError(w, http.StatusGatewayTimeout, gatewayTimeoutErrorBody)
		return
	}
	setOutcome(outcomeUpstreamError)
	writeGatewayError(w, http.StatusBadGateway, badGatewayErrorBody)
}

// upstreamTimeouts holds the transport timeouts of the gateway's
// upstream connections.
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
	// maxBodyBytes is the effective upload limit of the route: the
	// per-route override or the global http.max_body_bytes.
	maxBodyBytes int64
	// uploadTimeout bounds the request body read phase of the route.
	uploadTimeout time.Duration
	// pool is the configured resource pool name of the route (empty
	// when unlimited); it labels access log and debug entries.
	pool string
	// upstreamSecret is the shared secret presented to the upstream
	// as X-AI-Buddy-Gateway-Auth (empty when the route configures
	// no upstream_secret_file); task 15a R45.
	upstreamSecret string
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
	headerPrincipal   = "X-AI-Buddy-Principal"
	headerPrivileges  = "X-AI-Buddy-Privileges"
	headerRequestID   = "X-AI-Buddy-Request-ID"
	headerBeaverNetID = "X-BeaverNet-Request-Id"
	headerClientIP    = "X-AI-Buddy-Client-IP"
	// headerGatewayAuth carries the per-route shared secret to an
	// upstream that verifies internal gateway authorization (task
	// 15a R45). It is only set when the route configures an
	// upstream_secret_file; the secret itself is never logged.
	headerGatewayAuth = "X-AI-Buddy-Gateway-Auth"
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
	principal   string
	privileges  []string
	clientIP    netip.Addr
	requestID   string
	beavernetID string
}

// cleanInboundRequestID validates an internal request id arriving from a
// trusted hop: 1..64 lowercase hexadecimal characters, nothing else. An
// invalid or missing value yields "" so the caller generates a fresh id
// (R110).
func cleanInboundRequestID(raw string) string {
	value := strings.TrimSpace(raw)
	if len(value) == 0 || len(value) > 64 {
		return ""
	}
	for _, c := range value {
		if (c < '0' || c > '9') && (c < 'a' || c > 'f') {
			return ""
		}
	}
	return value
}

// cleanInboundBeaverNetID validates the external BeaverNet request id:
// 1..64 characters from a safe charset. An invalid or missing value yields
// ""; the external id is logged as beavernet_request_id and never becomes
// the internal identity (R110).
func cleanInboundBeaverNetID(raw string) string {
	value := strings.TrimSpace(raw)
	if len(value) == 0 || len(value) > 64 {
		return ""
	}
	for _, c := range value {
		switch {
		case c >= 'a' && c <= 'z', c >= 'A' && c <= 'Z',
			c >= '0' && c <= '9', c == '.', c == '-', c == '_':
		default:
			return ""
		}
	}
	return value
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

// newReverseProxy builds the reverse proxy for the given upstream origin,
// transport and optional shared upstream secret. The Rewrite function routes
// every request to the target origin with SetURL, which joins the (empty)
// target base path and rewrites the outbound Host header to the target's
// host, and attaches the internal authorization-context headers from the
// request-local context. When upstreamSecret is non-empty (task 15a R45) it
// is additionally presented as X-AI-Buddy-Gateway-Auth so the upstream can
// verify that the request really comes from a configured gateway; the secret
// is never logged. Setting them inside Rewrite happens after the standard
// library removed the hop-by-hop headers, so a manipulated Connection header
// cannot delete them again. FlushInterval -1 flushes after every write so
// that SSE events reach the client immediately instead of waiting for a
// full buffer. Client cancellation propagates automatically because
// ReverseProxy derives the upstream request from the inbound request
// context. The error handler answers unreachable upstreams with 502,
// upstream timeouts with 504 and exceeded body limits with 413.
func newReverseProxy(target *url.URL, transport http.RoundTripper, upstreamSecret string) *httputil.ReverseProxy {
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
				if ac.beavernetID != "" {
					pr.Out.Header.Set(headerBeaverNetID, ac.beavernetID)
				} else {
					// an invalid or missing external id never reaches the
					// upstream in its raw client form (R110)
					pr.Out.Header.Del(headerBeaverNetID)
				}
			}
			if upstreamSecret != "" {
				pr.Out.Header.Set(headerGatewayAuth, upstreamSecret)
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
			// get an additional transport instance.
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
			uploadTimeout:     rc.resolvedUploadTimeout(cfg),
			pool:              rc.ResourcePool,
			sched:             sched,
			proxy:             newReverseProxy(target, transport, rc.upstreamSecret),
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
// the trusted proxy CIDRs, the upstream transports, the logging setup
// and the shutdown flag.
type gateway struct {
	cfg            *Config
	routes         []route
	store          *atomic.Pointer[keyStore]
	trustedProxies []netip.Prefix
	transports     []*http.Transport
	shuttingDown   atomic.Bool
	// log is the JSON logger on stderr. A nil logger (gateways built
	// directly in tests) disables all logging.
	log         *slog.Logger
	logRequests bool
	logClientIP bool
}

// newGateway compiles the configuration into routes and upstream
// transports and sets up the logger from the logging configuration. The
// caller owns the key store snapshot pointer; run() starts the reload
// worker on it.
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
		log:            newLogger(cfg.Logging.resolvedLevel()),
		logRequests:    cfg.Logging.resolvedRequests(),
		logClientIP:    cfg.Logging.resolvedClientIP(),
	}, nil
}

// newHTTPServer builds the hardened HTTP server. There is deliberately
// no WriteTimeout and no ReadTimeout: a blanket deadline would abort
// long SSE streams and slow uploads; body growth is bounded by
// max_body_bytes and the body read phase by the upload deadline instead.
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

// gracefulShutdown runs the shutdown sequence: new requests are
// answered with 503, queued scheduler requests are released with 503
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
		start := time.Now()
		// The request context of the inbound request: it is cancelled
		// only when the client disconnects, never by the upload-phase
		// context derived from it.
		reqCtx := r.Context()
		// The request ID is settled before routing, authentication and
		// admission. R110: it is generated at the edge (proxy) and adopted
		// from trusted hops; an id from an untrusted sender is ignored and
		// replaced by a fresh one. It is returned to the client, carried to
		// the upstream and included in every log event of this request. The
		// external BeaverNet id is captured separately, validated, and never
		// becomes the internal identity.
		requestID := ""
		if host, _, splitErr := net.SplitHostPort(r.RemoteAddr); splitErr == nil {
			if sender, ok := parseClientAddr(host); ok &&
				isTrustedProxy(trustedProxies, sender) {
				requestID = cleanInboundRequestID(
					r.Header.Get(headerRequestID))
			}
		}
		if requestID == "" {
			generated, err := newRequestID()
			if err != nil {
				// crypto/rand failed; this is a fatal platform problem.
				if gw.log != nil {
					gw.log.Error("request id generation failed", "error", err)
				}
				http.Error(w, "Internal Server Error", http.StatusInternalServerError)
				return
			}
			requestID = generated
		}
		beavernetID := cleanInboundBeaverNetID(r.Header.Get(headerBeaverNetID))
		w.Header().Set(headerRequestID, requestID)
		rec := &accessRecorder{ResponseWriter: w}
		state := &requestState{}
		r = r.WithContext(context.WithValue(r.Context(), requestStateKey{}, state))
		access := accessEntry{requestID: requestID, beavernetID: beavernetID,
			method: r.Method}
		defer func() {
			if !gw.logRequests || gw.log == nil {
				return
			}
			if state.outcome != "" {
				access.outcome = state.outcome
			} else if access.outcome == "" {
				if rec.writeErr != nil || reqCtx.Err() != nil {
					// The response write failed or the client
					// disappeared; distinguish a client cancellation
					// from a request aborted by the shutdown.
					if gw.shuttingDown.Load() {
						access.outcome = outcomeShutdown
					} else {
						access.outcome = outcomeClientCancel
					}
				} else {
					access.outcome = outcomeSuccess
				}
			}
			access.duration = time.Since(start)
			gw.log.Info("request", accessAttrs(&access, rec, gw.logClientIP)...)
		}()
		// Graceful shutdown: once the shutdown began, no new request is
		// accepted; queued scheduler requests are released with 503 by
		// drainSchedulers.
		if gw.shuttingDown.Load() {
			access.outcome = outcomeShutdown
			writeGatewayError(rec, http.StatusServiceUnavailable, shutdownErrorBody)
			return
		}
		if ambiguousPath(r.URL) {
			access.outcome = outcomeBadRequest
			http.Error(rec, "Bad Request: ambiguous path", http.StatusBadRequest)
			return
		}
		rt, ok := matchRoute(routes, r.URL.Path)
		if !ok {
			access.outcome = outcomeNotFound
			http.NotFound(rec, r)
			return
		}
		access.route = rt.prefix
		access.pool = rt.pool
		// One store snapshot per request: a hot reload swap can never
		// change the store this request authenticates against midway.
		store := gw.store.Load()
		cred, hasCred := extractCredential(r)
		if !hasCred {
			access.outcome = outcomeAuthError
			writeAuthError(rec)
			return
		}
		// The identity comes from the same store snapshot the request
		// authenticated against; authorization never reloads the store.
		ident, ok := store.matchKey(cred)
		if !ok {
			access.outcome = outcomeAuthError
			writeAuthError(rec)
			return
		}
		access.principal = ident.label
		// Authorization: the identity must carry the route's required
		// privilege. Keys without a profile carry no privileges and are
		// denied here; rejected requests never reach the upstream.
		if !hasPrivilege(ident.privileges, rt.requiredPrivilege) {
			access.outcome = outcomeAuthzError
			writeAuthzError(rec)
			return
		}
		// Trusted client IP: resolved from the immediate sender or — for
		// a trusted proxy — from its X-Real-IP header, before the
		// incoming forwarding headers are stripped. A request whose
		// client IP cannot be determined is rejected with 400 and never
		// reaches the upstream.
		clientIP, ok := resolveClientIP(r, trustedProxies)
		if !ok {
			access.outcome = outcomeBadRequest
			http.Error(rec, "Bad Request: invalid client IP", http.StatusBadRequest)
			return
		}
		access.clientIP = clientIP
		access.hasClientIP = true
		// Upload limits: a known oversized Content-Length is rejected
		// with 413 before scheduler admission, so oversized requests
		// never queue. Unknown-length (chunked) bodies are limited while
		// streaming via MaxBytesReader below; parts of such a body may
		// already have reached the upstream when the limit is hit, and
		// the error handler then answers 413 without promising full
		// upstream isolation.
		if r.ContentLength > rt.maxBodyBytes {
			access.outcome = outcomeUploadLimit
			writeGatewayError(rec, http.StatusRequestEntityTooLarge, requestTooLargeErrorBody)
			return
		}
		r.Body = http.MaxBytesReader(rec, r.Body, rt.maxBodyBytes)
		// Resource pool scheduling: attempted after authentication,
		// authorization and client IP resolution, so invalid or
		// unauthenticated requests never consume capacity or queue. When
		// the pool is saturated the request waits in the pool's bounded
		// queue until admitted, its maximum wait elapses or it is
		// cancelled; requests beyond a queue bound and expired waiters
		// are answered with HTTP 429 and a Retry-After header and never
		// reach the upstream. The capacity slot is held until the
		// upstream call finished. The trusted client IP feeds the
		// identity's fair sharing groups; weight and fair sharing are
		// snapshotted per waiting queue.
		if rt.sched != nil {
			queueStart := time.Now()
			res := rt.sched.acquire(r.Context(), ident.label, ident.weight, ident.fairSharePerIP, clientIP)
			access.queueWait = time.Since(queueStart)
			access.hasQueue = true
			// Log the weight the scheduler actually used (the identity
			// queue's snapshotted weight), not the live key-snapshot weight,
			// so a hot reload cannot make the log disagree with the
			// scheduling decision (R33).
			access.weight = res.weight
			access.hasWeight = true
			if gw.log != nil && gw.log.Handler().Enabled(r.Context(), slog.LevelDebug) {
				// The snapshot is read under the scheduler mutex without
				// logging inside it; the log call happens outside.
				running, waiting, identities := rt.sched.snapshot()
				gw.log.Debug("scheduler state",
					"pool", rt.pool, "request_id", requestID,
					"running", running, "waiting", waiting, "waiting_identities", identities)
			}
			if res.cancelled {
				// The client disconnected while queued; nothing to answer.
				access.outcome = outcomeClientCancel
				return
			}
			if res.shutdown {
				// The shutdown began while this request was queued.
				access.outcome = outcomeShutdown
				writeGatewayError(rec, http.StatusServiceUnavailable, shutdownErrorBody)
				return
			}
			if res.adm == nil {
				if res.timedOut {
					access.outcome = outcomeQueueTimeout
				} else {
					access.outcome = outcomeQueueLimit
				}
				writeRateLimitError(rec, res.retryAfter)
				return
			}
			defer res.adm.release()
		}
		// Build the request-local authorization context from the same
		// identity the request authenticated against; the key store is
		// not loaded again here.
		r = r.WithContext(context.WithValue(r.Context(), authContextKey{}, &authContext{
			principal:   ident.label,
			privileges:  ident.privileges,
			clientIP:    clientIP,
			requestID:   requestID,
			beavernetID: beavernetID,
		}))
		// Upload deadline: bounded to the request body read phase only.
		// The read deadline is armed on the connection after scheduler
		// admission, so queue wait is never counted. A request without a
		// body (Content-Length 0) gets no deadline, so SSE and other
		// streaming requests are unaffected. Once the body is fully read
		// the deadline is cleared, so the upstream processing and any
		// response that follow are not limited. Exceeding it fails the
		// body read, aborts the upstream call and answers 408 while no
		// response has begun.
		if rt.uploadTimeout > 0 && r.ContentLength != 0 {
			ctrl := http.NewResponseController(rec)
			if err := ctrl.SetReadDeadline(time.Now().Add(rt.uploadTimeout)); err != nil {
				// The connection does not support read deadlines (not a plain
				// HTTP/1 connection); serve the request without the upload
				// deadline rather than failing it.
				if gw.log != nil {
					gw.log.Warn("upload deadline not supported on this connection",
						"error", err, "request_id", requestID)
				}
			} else {
				r.Body = &uploadDeadlineGuard{body: r.Body, ctrl: ctrl, state: state}
				// Safety net: clear the deadline if the handler returns before
				// the body guard does (for example an early error answer), so
				// an armed deadline can never leak into the connection's next
				// read. The guard clears it on EOF in the normal path, so this
				// defer is a no-op then.
				defer ctrl.SetReadDeadline(time.Time{})
			}
		}
		// Forwarding metadata and the external credential must never
		// reach the upstream.
		stripClientHeaders(r.Header)
		// The upstream interaction is timed for the access log; for long
		// streams this includes the stream duration.
		upstreamStart := time.Now()
		if !rt.stripPrefix {
			rt.proxy.ServeHTTP(rec, r)
		} else {
			upstreamPath := strings.TrimPrefix(r.URL.Path, rt.prefix)
			if upstreamPath == "" {
				upstreamPath = "/"
			}
			// Defense in depth: the stripped result must be unambiguous too.
			if ambiguousDecodedPath(upstreamPath) {
				access.outcome = outcomeBadRequest
				http.Error(rec, "Bad Request: ambiguous path", http.StatusBadRequest)
			} else {
				out := r.Clone(r.Context())
				out.URL.Path = upstreamPath
				out.URL.RawPath = ""
				rt.proxy.ServeHTTP(rec, out)
			}
		}
		access.upstream = time.Since(upstreamStart)
		access.hasUpstream = true
	})
}

// run parses the CLI arguments, loads and validates the configuration and
// serves until the process is terminated. Configuration errors are
// returned before the listener starts, so an invalid setup aborts at
// startup. On SIGINT or SIGTERM the gateway shuts down gracefully within
// the configured window.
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

	gw, err := newGateway(cfg, active)
	if err != nil {
		return err
	}
	stopReload := startKeyStoreReload(cfg.keysPath, active, keyStoreReloadInterval, gw.log)
	defer stopReload()
	srv := gw.newHTTPServer()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(sigCh)

	serveErr := make(chan error, 1)
	go func() { serveErr <- srv.ListenAndServe() }()
	gw.log.Info("gateway listening", "addr", cfg.Listen, "routes", len(gw.routes), "keys", len(store.entries))

	select {
	case err := <-serveErr:
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			return err
		}
		return nil
	case sig := <-sigCh:
		gw.log.Info("signal received, shutting down gracefully", "signal", sig.String())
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
