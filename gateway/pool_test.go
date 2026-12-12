package main

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// fakeClock is an injectable clock for deterministic scheduler tests:
// time advances only through explicit Advance calls, never by sleeping.
// The mutex keeps the clock race-free when concurrent scheduler users
// read it.
type fakeClock struct {
	mu sync.Mutex
	t  time.Time
}

func newFakeClock() *fakeClock {
	return &fakeClock{t: time.Unix(1700000000, 0)}
}

func (c *fakeClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.t
}

func (c *fakeClock) Advance(d time.Duration) {
	c.mu.Lock()
	c.t = c.t.Add(d)
	c.mu.Unlock()
}

// pooledRoute builds a route literal for the given backend URL and pool.
func pooledRoute(backendURL, prefix, pool string) string {
	return fmt.Sprintf(`{"prefix":%q,"upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":%q}`, prefix, backendURL, pool)
}

// unpooledRoute builds a route literal without a resource pool.
func unpooledRoute(backendURL, prefix string) string {
	return fmt.Sprintf(`{"prefix":%q,"upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}`, prefix, backendURL)
}

// poolConfig builds one resource_pools entry.
func poolConfig(name string, rpm, burst, maxConcurrent int) string {
	return fmt.Sprintf(`"%s":{"requests_per_minute":%d,"burst":%d,"max_concurrent":%d}`, name, rpm, burst, maxConcurrent)
}

// asyncResult carries the outcome of a request issued from a goroutine.
type asyncResult struct {
	resp *http.Response
	err  error
}

// blockingState coordinates a backend that keeps requests in flight so
// tests can occupy a pool slot deterministically.
type blockingState struct {
	received chan struct{}
	release  chan struct{}
	once     sync.Once
	hits     atomic.Int64
}

// releaseAll unblocks every in-flight backend request (idempotent).
func (st *blockingState) releaseAll() {
	st.once.Do(func() { close(st.release) })
}

// hitCount returns how many requests reached the backend so far.
func (st *blockingState) hitCount() int {
	return int(st.hits.Load())
}

// blockingBackend starts a backend that answers 200 but holds every
// request whose path starts with blockPrefix until releaseAll or until
// the gateway cancels the upstream request; other paths are answered
// immediately. That lets one test occupy a pool slot on one route while
// another route stays servable.
func blockingBackend(t *testing.T, blockPrefix string) (*httptest.Server, *blockingState) {
	t.Helper()
	st := &blockingState{received: make(chan struct{}, 64), release: make(chan struct{})}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		st.hits.Add(1)
		if !strings.HasPrefix(r.URL.Path, blockPrefix) {
			w.WriteHeader(http.StatusOK)
			return
		}
		select {
		case st.received <- struct{}{}:
		default:
		}
		select {
		case <-st.release:
		case <-r.Context().Done():
		}
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(srv.Close)
	t.Cleanup(st.releaseAll)
	return srv, st
}

// waitBackendHit waits (bounded) until the backend has seen n requests.
func waitBackendHit(t *testing.T, st *blockingState, n int) {
	t.Helper()
	for i := 0; i < 200; i++ {
		if st.hitCount() >= n {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("backend saw %d requests, want %d", st.hitCount(), n)
}

// assertStillPending asserts that a result channel has not produced a
// result yet. It is only safe when the test controls what could complete
// the request (the slot is held until releaseAll).
func assertStillPending[T any](t *testing.T, ch chan T) {
	t.Helper()
	select {
	case v := <-ch:
		t.Fatalf("request completed early (unexpected result %+v)", v)
	case <-time.After(50 * time.Millisecond):
		// still pending, as expected
	}
}

// TestResourcePoolQueuedRequestsAdmitted verifies the queue semantics of
// a rate-limited pool: when the burst capacity is exhausted, further
// requests wait for the next token instead of being rejected, and every
// request eventually reaches the upstream.
func TestResourcePoolQueuedRequestsAdmitted(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	// 6000 requests per minute means one token every 10 ms; burst 1.
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 6000, 1, 0))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	for i := 0; i < 3; i++ {
		resp := getWithKey(t, srv, "/api/x", authzLLMKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("request %d: status = %d, want 200 (queued until the next token)", i, resp.StatusCode)
		}
	}
	if got := log.snapshot(); len(got) != 3 {
		t.Errorf("backend saw %d requests, want 3", len(got))
	}
}

// TestResourcePoolSharedBetweenRoutes verifies that two routes of the
// same pool share one scheduler: capacity consumed on one route is not
// available on the other.
func TestResourcePoolSharedBetweenRoutes(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s,%s]`,
		pooledRoute(backend.URL, "/a", "dialog"),
		pooledRoute(backend.URL, "/b", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 6000, 2, 0))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	for _, path := range []string{"/a/x", "/b/x", "/a/x"} {
		resp := getWithKey(t, srv, path, authzLLMKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("%s: status = %d, want 200 (shared pool admits every request in turn)", path, resp.StatusCode)
		}
	}
	if got := log.snapshot(); len(got) != 3 {
		t.Errorf("backend saw %d requests, want 3", len(got))
	}
}

// TestResourcePoolIndependentPools verifies that different pools keep
// independent capacity states: a blocked slot in pool p1 does not stop
// requests routed to pool p2.
func TestResourcePoolIndependentPools(t *testing.T) {
	backend, st := blockingBackend(t, "/a")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s,%s]`,
		pooledRoute(backend.URL, "/a", "p1"),
		pooledRoute(backend.URL, "/b", "p2"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s,%s}}`, routes, poolConfig("p1", 0, 0, 1), poolConfig("p2", 0, 0, 1))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	// First /a request occupies p1's only slot and blocks at the backend.
	a1 := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/a/x", authzLLMKey)
		a1 <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// A second /a request must queue behind the blocked slot.
	a2 := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/a/x", authzLLMKey)
		a2 <- asyncResult{resp, err}
	}()
	assertStillPending(t, a2)

	// A /b request uses the independent pool p2 and is served at once.
	resp := getWithKey(t, srv, "/b/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("/b: status = %d, want 200 (independent pool state)", resp.StatusCode)
	}

	// Release the blocked backend: both /a requests complete.
	st.releaseAll()
	for _, ch := range []chan asyncResult{a1, a2} {
		select {
		case res := <-ch:
			if res.err != nil {
				t.Fatalf("request failed: %v", res.err)
			}
			res.resp.Body.Close()
			if res.resp.StatusCode != http.StatusOK {
				t.Fatalf("status = %d, want 200 after release", res.resp.StatusCode)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("timed out waiting for the queued request after release")
		}
	}
	if got := st.hitCount(); got != 3 {
		t.Errorf("backend saw %d requests, want 3", got)
	}
}

// TestResourcePoolUnpooledRoute verifies that a route without a resource
// pool is unlimited and never queued or rate limited.
func TestResourcePoolUnpooledRoute(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, unpooledRoute(backend.URL, "/api"))
	srv := serveGateway(t, dir, routes)

	for i := 0; i < 5; i++ {
		resp := getWithKey(t, srv, "/api/x", authzLLMKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("request %d: status = %d, want 200 (unpooled routes are unlimited)", i, resp.StatusCode)
		}
	}
	if got := log.snapshot(); len(got) != 5 {
		t.Errorf("backend saw %d requests, want 5", len(got))
	}
}

// TestResourcePoolNoTokenOnRejectedRequests verifies that rejected
// requests never touch the scheduler: unauthenticated (401) and
// unauthorized (403) requests are answered immediately even while the
// pool's only slot is occupied, and they leave the queued capacity
// untouched for the next valid requests.
func TestResourcePoolNoTokenOnRejectedRequests(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 0, 0, 1))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	// Occupy the only slot with a blocked request.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// Rejected requests are answered at once: they never reach the
	// scheduler and never queue behind the occupied slot.
	resp := doGet(t, srv.URL+"/api/x")
	resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("no key: status = %d, want 401", resp.StatusCode)
	}
	resp = getWithKey(t, srv, "/api/x", authzAdminKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("wrong privilege: status = %d, want 403", resp.StatusCode)
	}

	// The next valid request queues (the slot is still occupied) and is
	// admitted as soon as the in-flight request finishes.
	queued := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		queued <- asyncResult{resp, err}
	}()
	assertStillPending(t, queued)
	st.releaseAll()
	select {
	case res := <-inFlight:
		if res.err != nil {
			t.Fatalf("in-flight request failed: %v", res.err)
		}
		res.resp.Body.Close()
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the in-flight request")
	}
	select {
	case res := <-queued:
		if res.err != nil {
			t.Fatalf("queued request failed: %v", res.err)
		}
		res.resp.Body.Close()
		if res.resp.StatusCode != http.StatusOK {
			t.Fatalf("queued request: status = %d, want 200", res.resp.StatusCode)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the queued request")
	}
	if got := st.hitCount(); got != 2 {
		t.Errorf("backend saw %d requests, want 2 (rejected requests must not reach the upstream)", got)
	}
}

// TestResourcePoolNotResetByReload verifies that a key store hot reload
// never resets pool capacity: the scheduler lives with the routes, so a
// queued request stays queued across the reload and a brand-new key is
// subject to the same occupied slot.
func TestResourcePoolNotResetByReload(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 0, 0, 1))
	cfgPath := filepath.Join(dir, "gateway.json")
	if err := os.WriteFile(cfgPath, []byte(cfgText), 0o600); err != nil {
		t.Fatalf("write config: %v", err)
	}
	cfg, err := loadConfig(cfgPath)
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	store, err := loadKeyStore(cfg.keysPath)
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	routesCompiled, _, err := buildRoutes(cfg)
	if err != nil {
		t.Fatalf("buildRoutes: %v", err)
	}
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)
	srv := httptest.NewServer((&gateway{routes: routesCompiled, store: active, trustedProxies: cfg.trustedPrefixes}).handler())
	t.Cleanup(srv.Close)

	// Occupy the only slot with a blocked request.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// Swap in a different (still valid) store and reload it.
	newStore := fmt.Sprintf(`{"version":1,"profiles":{"llm":{"privileges":["service.llm"],"weight":3}},"keys":[{"label":"k-llm","sha256":%q,"profile":"llm"},{"label":"k-new","sha256":%q,"profile":"llm"}]}`,
		testDigest(authzLLMKey), testDigest(authzMixedKey))
	if err := os.WriteFile(cfg.keysPath, []byte(newStore), 0o600); err != nil {
		t.Fatalf("rewrite keys: %v", err)
	}
	if err := reloadKeyStore(cfg.keysPath, active); err != nil {
		t.Fatalf("reloadKeyStore: %v", err)
	}

	// Both the old key and the brand-new key queue behind the occupied
	// slot: the reload must not have reset the capacity state.
	old := make(chan asyncResult, 1)
	fresh := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		old <- asyncResult{resp, err}
	}()
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzMixedKey)
		fresh <- asyncResult{resp, err}
	}()
	assertStillPending(t, old)
	assertStillPending(t, fresh)
	if got := st.hitCount(); got != 1 {
		t.Fatalf("backend saw %d requests, want 1 (queued requests must not reach the upstream)", got)
	}

	st.releaseAll()
	for _, ch := range []chan asyncResult{inFlight, old, fresh} {
		select {
		case res := <-ch:
			if res.err != nil {
				t.Fatalf("request failed: %v", res.err)
			}
			res.resp.Body.Close()
			if res.resp.StatusCode != http.StatusOK {
				t.Fatalf("status = %d, want 200 after release", res.resp.StatusCode)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("timed out waiting for requests after release")
		}
	}
	if got := st.hitCount(); got != 3 {
		t.Errorf("backend saw %d requests, want 3", got)
	}
}

// TestWaitTimeoutHTTP verifies over HTTP that a request whose maximum
// queue wait elapsed is answered with 429 (Retry-After and the static
// JSON body) and never reaches the upstream.
func TestWaitTimeoutHTTP(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{"dialog":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":8,"max_wait_seconds":1}}}`, routes)
	srv := serveGatewayWithConfig(t, dir, cfgText)

	// Occupy the only slot with a blocked request.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// The next request queues and must expire after the configured
	// maximum wait.
	queued := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		queued <- asyncResult{resp, err}
	}()
	select {
	case res := <-queued:
		if res.err != nil {
			t.Fatalf("queued request failed: %v", res.err)
		}
		defer res.resp.Body.Close()
		if res.resp.StatusCode != http.StatusTooManyRequests {
			t.Fatalf("status = %d, want 429 (maximum queue wait elapsed)", res.resp.StatusCode)
		}
		if ra := res.resp.Header.Get("Retry-After"); ra != "1" {
			t.Errorf("Retry-After = %q, want 1", ra)
		}
		body, _ := io.ReadAll(res.resp.Body)
		if string(body) != rateLimitErrorBody {
			t.Errorf("body = %q, want %q", body, rateLimitErrorBody)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("timed out waiting for the queue wait expiry")
	}
	if got := st.hitCount(); got != 1 {
		t.Errorf("backend saw %d requests, want 1 (the expired request must not reach the upstream)", got)
	}
	st.releaseAll()
	select {
	case res := <-inFlight:
		if res.err != nil {
			t.Fatalf("in-flight request failed: %v", res.err)
		}
		res.resp.Body.Close()
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the in-flight request")
	}
}

// TestQueueDisabledHTTP verifies that max_queue_size 0 disables
// queueing: a request arriving at a saturated pool is answered 429
// immediately instead of waiting.
func TestQueueDisabledHTTP(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{"dialog":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":0}}}`, routes)
	srv := serveGatewayWithConfig(t, dir, cfgText)

	// Occupy the only slot with a blocked request.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// The next request must be rejected immediately (queueing disabled).
	resp := getWithKey(t, srv, "/api/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("status = %d, want 429 (queueing disabled)", resp.StatusCode)
	}
	if got := st.hitCount(); got != 1 {
		t.Errorf("backend saw %d requests, want 1", got)
	}
	st.releaseAll()
	select {
	case res := <-inFlight:
		if res.err != nil {
			t.Fatalf("in-flight request failed: %v", res.err)
		}
		res.resp.Body.Close()
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the in-flight request")
	}
}

// TestConfiguredQueueLimitHTTP verifies over HTTP that the configured
// queue size bounds the waiting requests: with max_queue_size 2 the
// identity cap is 1, so the first request queues and the second one from
// the same identity is rejected while the slot is busy.
func TestConfiguredQueueLimitHTTP(t *testing.T) {
	backend, st := blockingBackend(t, "/")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{"dialog":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":2}}}`, routes)
	srv := serveGatewayWithConfig(t, dir, cfgText)

	// Occupy the only slot with a blocked request.
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// One request queues (identity cap 1)...
	queued := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/api/x", authzLLMKey)
		queued <- asyncResult{resp, err}
	}()
	assertStillPending(t, queued)
	// ...and the next request from the same identity is rejected at once.
	resp := getWithKey(t, srv, "/api/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("status = %d, want 429 (identity queue cap reached)", resp.StatusCode)
	}
	st.releaseAll()
	for _, ch := range []chan asyncResult{inFlight, queued} {
		select {
		case res := <-ch:
			if res.err != nil {
				t.Fatalf("request failed: %v", res.err)
			}
			res.resp.Body.Close()
			if res.resp.StatusCode != http.StatusOK {
				t.Fatalf("status = %d, want 200 after release", res.resp.StatusCode)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("timed out waiting for requests after release")
		}
	}
	if got := st.hitCount(); got != 2 {
		t.Errorf("backend saw %d requests, want 2", got)
	}
}
