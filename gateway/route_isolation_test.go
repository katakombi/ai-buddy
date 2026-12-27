package main

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// modelsRoute builds the R120 discovery route: its own lightweight pool.
// The prefix is NOT stripped: a request equal to the prefix would strip to
// an empty path, and the adapter accepts the prefixed /llm/v1/models path
// just like the main /llm route does today.
func modelsRoute(backendURL, pool string) string {
	return fmt.Sprintf(`{"prefix":"/llm/v1/models","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":%q}`, backendURL, pool)
}

func doGetKey(t *testing.T, srv *httptest.Server, path, key string) *http.Response {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, srv.URL+path, nil)
	if err != nil {
		t.Fatalf("build request %s: %v", path, err)
	}
	req.Header.Set("Authorization", "Bearer "+key)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("request %s failed: %v", path, err)
	}
	return resp
}

// TestModelsRouteStaysServableUnderSaturatedInferencePool verifies R120:
// GET /llm/v1/models runs on its own pool and is admitted while the
// inference pool's only slot is blocked and its single queue place is
// taken; a further chat request is answered 429 in the same moment, and
// the queued chat still completes after the block is released.
func TestModelsRouteStaysServableUnderSaturatedInferencePool(t *testing.T) {
	backend, st := blockingBackend(t, "/llm/v1/chat")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s,%s]`,
		pooledRoute(backend.URL, "/llm", "infer"),
		modelsRoute(backend.URL, "models"))
	cfgText := fmt.Sprintf(
		`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":`+
			`{"infer":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":1,"max_wait_seconds":5},`+
			`"models":{"requests_per_minute":60,"burst":4,"max_concurrent":2,"max_queue_size":8,"max_wait_seconds":2}}}`,
		routes)
	srv := serveGatewayWithConfig(t, dir, cfgText)

	// occupy the only inference slot, then its single queue place
	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/llm/v1/chat/completions", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)
	queued := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/llm/v1/chat/completions", authzLLMKey)
		queued <- asyncResult{resp, err}
	}()
	// give the queued request a bounded moment to be admitted before the
	// overflow request arrives, so the queue-full state is deterministic
	time.Sleep(300 * time.Millisecond)

	// the next chat request finds the inference queue full: 429 at once
	overflow := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/llm/v1/chat/completions", authzLLMKey)
		overflow <- asyncResult{resp, err}
	}()
	select {
	case res := <-overflow:
		if res.err != nil {
			t.Fatalf("overflow request failed: %v", res.err)
		}
		res.resp.Body.Close()
		if res.resp.StatusCode != http.StatusTooManyRequests {
			t.Fatalf("overflow status = %d, want 429 (inference queue full)", res.resp.StatusCode)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the overflow request")
	}

	// the discovery route stays servable while the pool is saturated
	resp := doGetKey(t, srv, "/llm/v1/models", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("models status = %d, want 200 under a saturated inference pool", resp.StatusCode)
	}

	// releasing the block lets the queued chat finish: the discovery
	// request never consumed an inference slot
	st.releaseAll()
	for _, ch := range []chan asyncResult{inFlight, queued} {
		select {
		case res := <-ch:
			if res.err != nil {
				t.Fatalf("chat request failed: %v", res.err)
			}
			res.resp.Body.Close()
			if res.resp.StatusCode != http.StatusOK {
				t.Fatalf("chat status = %d, want 200 after release", res.resp.StatusCode)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("timed out waiting for chat requests after release")
		}
	}
}

// TestModelsRouteAccessRulesAndSiblingPaths verifies R120 step 1: the
// discovery route captures only its own subtree, keeps the privilege gate
// and does not leak into the inference pool. Under a saturated inference
// pool (no queue places) a sibling path such as /llm/v1/models2 still
// queues on the inference pool and answers 429, while /llm/v1/models and
// its subpaths run on the discovery pool and answer 200; a key without
// service.llm is denied on the discovery route as well.
func TestModelsRouteAccessRulesAndSiblingPaths(t *testing.T) {
	backend, st := blockingBackend(t, "/llm/v1/chat")
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s,%s]`,
		pooledRoute(backend.URL, "/llm", "infer"),
		modelsRoute(backend.URL, "models"))
	cfgText := fmt.Sprintf(
		`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":`+
			`{"infer":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":0,"max_wait_seconds":5},`+
			`"models":{"requests_per_minute":60,"burst":4,"max_concurrent":2,"max_queue_size":8,"max_wait_seconds":2}}}`,
		routes)
	srv := serveGatewayWithConfig(t, dir, cfgText)

	inFlight := make(chan asyncResult, 1)
	go func() {
		resp, err := getWithKeyAsync(t, srv, "/llm/v1/chat/completions", authzLLMKey)
		inFlight <- asyncResult{resp, err}
	}()
	waitBackendHit(t, st, 1)

	// sibling path outside the discovery subtree: still the inference pool,
	// so with a full pool it is rejected at once
	resp := doGetKey(t, srv, "/llm/v1/models2", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("/llm/v1/models2 status = %d, want 429 (inference pool, queue disabled)", resp.StatusCode)
	}

	// the discovery subtree stays servable on its own pool
	for _, path := range []string{"/llm/v1/models", "/llm/v1/models/extra"} {
		resp := doGetKey(t, srv, path, authzLLMKey)
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("%s status = %d, want 200 on the discovery pool", path, resp.StatusCode)
		}
	}

	// the privilege gate applies to the discovery route as well
	resp = doGetKey(t, srv, "/llm/v1/models", authzAdminKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("models status for a key without service.llm = %d, want 403", resp.StatusCode)
	}

	st.releaseAll()
	select {
	case res := <-inFlight:
		if res.err != nil {
			t.Fatalf("chat request failed: %v", res.err)
		}
		res.resp.Body.Close()
		if res.resp.StatusCode != http.StatusOK {
			t.Fatalf("chat status = %d, want 200 after release", res.resp.StatusCode)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the chat request after release")
	}
}

// TestModelsRoutePropagatesUpstreamFailure verifies R120 acceptance rule 5:
// the discovery route forwards to the upstream and signals its failures
// instead of answering a static 200 that would mask an outage.
func TestModelsRoutePropagatesUpstreamFailure(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/v1/models") {
			w.WriteHeader(http.StatusInternalServerError)
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(backend.Close)
	dir := writeAuthzKeys(t)
	routes := fmt.Sprintf(`[%s,%s]`,
		pooledRoute(backend.URL, "/llm", "infer"),
		modelsRoute(backend.URL, "models"))
	cfgText := fmt.Sprintf(
		`{"listen":"127.0.0.1:0","keys_file":"keys.json","routes":%s,"resource_pools":`+
			`{"infer":{"requests_per_minute":0,"burst":0,"max_concurrent":1,"max_queue_size":1,"max_wait_seconds":5},`+
			`"models":{"requests_per_minute":60,"burst":4,"max_concurrent":2,"max_queue_size":8,"max_wait_seconds":2}}}`,
		routes)
	srv := serveGatewayWithConfig(t, dir, cfgText)

	resp := doGetKey(t, srv, "/llm/v1/models", authzLLMKey)
	resp.Body.Close()
	if resp.StatusCode != http.StatusInternalServerError {
		t.Fatalf("models status = %d, want 500 (upstream failure must not be masked)", resp.StatusCode)
	}
}
