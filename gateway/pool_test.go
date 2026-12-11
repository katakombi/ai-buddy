package main

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// fakeClock is an injectable clock for deterministic token bucket tests:
// time advances only through explicit Advance calls, never by sleeping.
// The mutex keeps the clock race-free when concurrent bucket users read
// it.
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

// TestTokenBucketRefillAndBurst exercises the bucket lifecycle with
// explicit time values: initially full, one token per admitted request,
// continuous refill at the configured rate and no accumulation above the
// burst capacity.
func TestTokenBucketRefillAndBurst(t *testing.T) {
	clock := newFakeClock()
	// 60 requests per minute = one token per second, burst 3.
	b := newTokenBucket(60, 3, clock.Now)

	for i := 0; i < 3; i++ {
		if ok, _ := b.allow(); !ok {
			t.Fatalf("request %d: allowed = false, want true (bucket starts full)", i)
		}
	}
	// Exhausted: the next token needs a full second.
	ok, retry := b.allow()
	if ok {
		t.Fatal("fourth request: allowed = true, want false")
	}
	if retry != 1 {
		t.Errorf("retry after = %d seconds, want 1", retry)
	}

	// Half a second passes: still not enough for a whole token.
	clock.Advance(500 * time.Millisecond)
	ok, retry = b.allow()
	if ok {
		t.Fatal("after 500ms: allowed = true, want false")
	}
	if retry != 1 {
		t.Errorf("retry after = %d seconds, want 1 (rounded up from 0.5)", retry)
	}

	// Another half second: exactly one token has accrued.
	clock.Advance(500 * time.Millisecond)
	if ok, _ := b.allow(); !ok {
		t.Fatal("after 1s: allowed = false, want true")
	}

	// Idle for two minutes: the bucket refills but never exceeds burst.
	clock.Advance(2 * time.Minute)
	for i := 0; i < 3; i++ {
		if ok, _ := b.allow(); !ok {
			t.Fatalf("request %d after idle: allowed = false, want true (burst cap 3)", i)
		}
	}
	if ok, _ := b.allow(); ok {
		t.Fatal("fourth request after idle: allowed = true, want false (no accumulation above burst)")
	}
}

// TestTokenBucketRetryAfterRounding checks the rounded-up Retry-After
// seconds for different refill rates.
func TestTokenBucketRetryAfterRounding(t *testing.T) {
	// 20 requests per minute = one token every three seconds.
	clock := newFakeClock()
	b := newTokenBucket(20, 1, clock.Now)
	if ok, _ := b.allow(); !ok {
		t.Fatal("first request: allowed = false, want true")
	}
	if ok, retry := b.allow(); ok || retry != 3 {
		t.Errorf("exhausted: allowed = %v, retry = %d; want false and 3", ok, retry)
	}

	// 90 requests per minute = one token every 0.667 seconds, rounded
	// up to one second.
	clock2 := newFakeClock()
	b2 := newTokenBucket(90, 1, clock2.Now)
	if ok, _ := b2.allow(); !ok {
		t.Fatal("first request: allowed = false, want true")
	}
	if ok, retry := b2.allow(); ok || retry != 1 {
		t.Errorf("exhausted: allowed = %v, retry = %d; want false and 1 (rounded up from 0.667)", ok, retry)
	}
}

// TestTokenBucketIndependentStates verifies that two buckets never share
// state.
func TestTokenBucketIndependentStates(t *testing.T) {
	clock := newFakeClock()
	a := newTokenBucket(60, 1, clock.Now)
	b := newTokenBucket(60, 1, clock.Now)
	if ok, _ := a.allow(); !ok {
		t.Fatal("a: first request denied, want allow")
	}
	if ok, _ := a.allow(); ok {
		t.Fatal("a: second request allowed, want denial")
	}
	if ok, _ := b.allow(); !ok {
		t.Error("b: first request denied, want allow (independent state)")
	}
}

// TestTokenBucketConcurrentAccess hammers one bucket from many goroutines
// with a frozen clock: exactly the burst capacity may be admitted, and
// the race detector verifies the locking.
func TestTokenBucketConcurrentAccess(t *testing.T) {
	frozen := func() time.Time { return time.Unix(1700000000, 0) }
	b := newTokenBucket(6000, 100, frozen)
	const goroutines = 200
	var mu sync.Mutex
	allowed := 0
	var wg sync.WaitGroup
	for i := 0; i < goroutines; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if ok, _ := b.allow(); ok {
				mu.Lock()
				allowed++
				mu.Unlock()
			}
		}()
	}
	wg.Wait()
	if allowed != 100 {
		t.Errorf("allowed = %d, want exactly the burst capacity 100", allowed)
	}
}

// pooledRoute builds a route literal for the given backend URL and pool.
func pooledRoute(backendURL, prefix, pool string) string {
	return fmt.Sprintf(`{"prefix":%q,"upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":%q}`, prefix, backendURL, pool)
}

// unpooledRoute builds a route literal without a resource pool.
func unpooledRoute(backendURL, prefix string) string {
	return fmt.Sprintf(`{"prefix":%q,"upstream":%q,"strip_prefix":false,"required_privilege":"service.llm"}`, prefix, backendURL)
}

// poolConfig builds the resource_pools JSON block.
func poolConfig(name string, rpm, burst, maxConcurrent int) string {
	return fmt.Sprintf(`"%s":{"requests_per_minute":%d,"burst":%d,"max_concurrent":%d}`, name, rpm, burst, maxConcurrent)
}

// TestResourcePoolRateLimitHTTP verifies the HTTP behavior of a pooled
// route: the burst capacity is admitted, the request after exhaustion is
// answered 429 with the static JSON body and a Retry-After header, and
// the rate-limited request never reaches the upstream.
func TestResourcePoolRateLimitHTTP(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 60, 2, 2))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	for i := 0; i < 2; i++ {
		resp := getWithKey(t, srv, "/api/x", authzLLMKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("request %d: status = %d, want 200", i, resp.StatusCode)
		}
	}

	resp := getWithKey(t, srv, "/api/x", authzLLMKey)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("third request: status = %d, want 429", resp.StatusCode)
	}
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		t.Fatalf("read body: %v", err)
	}
	if string(body) != rateLimitErrorBody {
		t.Errorf("body = %q, want %q", body, rateLimitErrorBody)
	}
	retry, err := strconv.Atoi(resp.Header.Get("Retry-After"))
	if err != nil || retry < 1 {
		t.Errorf("Retry-After = %q, want a positive integer number of seconds", resp.Header.Get("Retry-After"))
	}

	if got := log.snapshot(); len(got) != 2 {
		t.Errorf("backend saw %d requests, want 2 (the rate-limited request must not reach the upstream)", len(got))
	}
}

// TestResourcePoolSharedBetweenRoutes verifies that two routes of the
// same pool share one bucket: the burst capacity is consumed across both
// routes.
func TestResourcePoolSharedBetweenRoutes(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s,%s]`,
		pooledRoute(backend.URL, "/a", "dialog"),
		pooledRoute(backend.URL, "/b", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 60, 2, 2))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	resp := getWithKey(t, srv, "/a/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("/a: status = %d, want 200", resp.StatusCode)
	}
	resp = getWithKey(t, srv, "/b/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("/b: status = %d, want 200 (shared bucket still has capacity)", resp.StatusCode)
	}
	resp = getWithKey(t, srv, "/a/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("/a after the shared burst: status = %d, want 429", resp.StatusCode)
	}
	if got := log.snapshot(); len(got) != 2 {
		t.Errorf("backend saw %d requests, want 2", len(got))
	}
}

// TestResourcePoolIndependentPools verifies that different pools keep
// independent capacity states.
func TestResourcePoolIndependentPools(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s,%s]`,
		pooledRoute(backend.URL, "/a", "p1"),
		pooledRoute(backend.URL, "/b", "p2"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s,%s}}`, routes, poolConfig("p1", 60, 1, 1), poolConfig("p2", 60, 1, 1))
	srv := serveGatewayWithConfig(t, dir, cfgText)

	resp := getWithKey(t, srv, "/a/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("/a: status = %d, want 200", resp.StatusCode)
	}
	resp = getWithKey(t, srv, "/a/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("/a second time: status = %d, want 429", resp.StatusCode)
	}
	resp = getWithKey(t, srv, "/b/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("/b: status = %d, want 200 (independent pool state)", resp.StatusCode)
	}
	if got := log.snapshot(); len(got) != 2 {
		t.Errorf("backend saw %d requests, want 2", len(got))
	}
}

// TestResourcePoolUnpooledRoute verifies that a route without a resource
// pool is unlimited and never rate limited.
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
// requests never consume tokens: unauthenticated (401) and unauthorized
// (403) requests leave the bucket untouched, so the next valid requests
// still see the full burst capacity.
func TestResourcePoolNoTokenOnRejectedRequests(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 60, 2, 2))
	srv := serveGatewayWithConfig(t, dir, cfgText)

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
	for i := 0; i < 2; i++ {
		resp = getWithKey(t, srv, "/api/x", authzLLMKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("valid request %d: status = %d, want 200 (rejected requests must not consume tokens)", i, resp.StatusCode)
		}
	}
	resp = getWithKey(t, srv, "/api/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("third valid request: status = %d, want 429", resp.StatusCode)
	}
	if got := log.snapshot(); len(got) != 2 {
		t.Errorf("backend saw %d requests, want 2", len(got))
	}
}

// TestResourcePoolNotResetByReload verifies that a key store hot reload
// never resets pool capacity: the bucket lives with the routes, so an
// exhausted pool stays exhausted even after the store was swapped, and a
// brand-new key hits the same exhausted bucket.
func TestResourcePoolNotResetByReload(t *testing.T) {
	backend, log := contextBackend(t)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s]`, pooledRoute(backend.URL, "/api", "dialog"))
	cfgText := fmt.Sprintf(`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":{%s}}`, routes, poolConfig("dialog", 60, 1, 1))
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
	routesCompiled, err := buildRoutes(cfg)
	if err != nil {
		t.Fatalf("buildRoutes: %v", err)
	}
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)
	srv := httptest.NewServer(newRouterHandler(routesCompiled, cfg.trustedPrefixes, active))
	t.Cleanup(srv.Close)

	resp := getWithKey(t, srv, "/api/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("first request: status = %d, want 200", resp.StatusCode)
	}
	resp = getWithKey(t, srv, "/api/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("second request: status = %d, want 429", resp.StatusCode)
	}

	// Swap in a different (still valid) store and reload it.
	newStore := fmt.Sprintf(`{"version":1,"profiles":{"llm":{"privileges":["service.llm"],"weight":3}},"keys":[{"label":"k-llm","sha256":%q,"profile":"llm"},{"label":"k-mixed","sha256":%q,"profile":"llm"}]}`,
		testDigest(authzLLMKey), testDigest(authzMixedKey))
	if err := os.WriteFile(cfg.keysPath, []byte(newStore), 0o600); err != nil {
		t.Fatalf("rewrite keys: %v", err)
	}
	if err := reloadKeyStore(cfg.keysPath, active); err != nil {
		t.Fatalf("reloadKeyStore: %v", err)
	}

	// The exhausted bucket stays exhausted — for the old key and for a
	// key that never existed before.
	resp = getWithKey(t, srv, "/api/x", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("after reload: status = %d, want 429 (reload must not reset the bucket)", resp.StatusCode)
	}
	resp = getWithKey(t, srv, "/api/x", authzMixedKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("after reload with a new key: status = %d, want 429", resp.StatusCode)
	}
	if got := log.snapshot(); len(got) != 1 {
		t.Errorf("backend saw %d requests, want 1", len(got))
	}
}
