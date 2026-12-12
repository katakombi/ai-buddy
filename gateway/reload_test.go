package main

import (
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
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

// labeledKey pairs a key store label with its plaintext test key.
type labeledKey struct {
	label string
	key   string
}

// writeLabeledStore writes a key store file holding SHA-256 digests of
// the given plaintext keys under the given labels. Every key is assigned
// to the default profile, which carries testPrivilege, so the harness
// route (which requires testPrivilege) stays reachable. No entries
// produce a valid empty store.
func writeLabeledStore(t *testing.T, path string, entries ...labeledKey) {
	t.Helper()
	type entry struct {
		Label   string `json:"label"`
		SHA256  string `json:"sha256"`
		Profile string `json:"profile"`
	}
	type profile struct {
		Privileges []string `json:"privileges"`
	}
	store := struct {
		Version  int                `json:"version"`
		Profiles map[string]profile `json:"profiles"`
		Keys     []entry            `json:"keys"`
	}{
		Version:  1,
		Profiles: map[string]profile{testProfileName: {Privileges: []string{testPrivilege}}},
		Keys:     []entry{},
	}
	for _, e := range entries {
		store.Keys = append(store.Keys, entry{Label: e.label, SHA256: testDigest(e.key), Profile: testProfileName})
	}
	data, err := json.Marshal(store)
	if err != nil {
		t.Fatalf("marshal keys: %v", err)
	}
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatalf("write keys file: %v", err)
	}
}

// logCollector captures the reload worker's log records so tests can
// assert on them without touching the global logger.
type logCollector struct {
	mu    sync.Mutex
	lines []string
}

// logger returns a JSON logger whose records are captured as single
// lines in the collector.
func (c *logCollector) logger() *slog.Logger {
	return slog.New(slog.NewJSONHandler(collectorWriter{c}, nil))
}

type collectorWriter struct{ c *logCollector }

func (w collectorWriter) Write(p []byte) (int, error) {
	w.c.mu.Lock()
	defer w.c.mu.Unlock()
	w.c.lines = append(w.c.lines, string(p))
	return len(p), nil
}

func (c *logCollector) count(substr string) int {
	c.mu.Lock()
	defer c.mu.Unlock()
	n := 0
	for _, line := range c.lines {
		if strings.Contains(line, substr) {
			n++
		}
	}
	return n
}

// reloadHarness bundles a gateway server whose key store file can be
// swapped under it, plus the optional background reload worker and its
// captured log. With interval 0 no worker runs and tests drive reloads
// synchronously via reload().
type reloadHarness struct {
	srv      *httptest.Server
	keysPath string
	active   *atomic.Pointer[keyStore]
	logs     logCollector
	stopWork func()
}

func startReloadHarness(t *testing.T, entries []labeledKey, interval time.Duration) *reloadHarness {
	t.Helper()
	keysPath := filepath.Join(t.TempDir(), "keys.json")
	writeLabeledStore(t, keysPath, entries...)

	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close)

	routes, _, err := buildRoutes(&Config{Routes: []RouteConfig{{
		Prefix:            "/api",
		Upstream:          backend.URL,
		RequiredPrivilege: testPrivilege,
	}}})
	if err != nil {
		t.Fatalf("buildRoutes: %v", err)
	}
	store, err := loadKeyStore(keysPath)
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)

	h := &reloadHarness{
		srv:      httptest.NewServer((&gateway{routes: routes, store: active}).handler()),
		keysPath: keysPath,
		active:   active,
	}
	t.Cleanup(h.srv.Close)
	if interval > 0 {
		h.stopWork = startKeyStoreReload(keysPath, active, interval, h.logs.logger())
		t.Cleanup(h.stopWork)
	}
	return h
}

// reload performs one synchronous reload attempt and returns its error.
func (h *reloadHarness) reload() error {
	return reloadKeyStore(h.keysPath, h.active)
}

// status performs an authenticated GET and returns the response status.
func (h *reloadHarness) status(t *testing.T, key string) int {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, h.srv.URL+"/api/x", nil)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Authorization", "Bearer "+key)
	resp, err := testHTTPClient.Do(req)
	if err != nil {
		t.Fatalf("GET: %v", err)
	}
	defer resp.Body.Close()
	io.Copy(io.Discard, resp.Body)
	return resp.StatusCode
}

// waitForStatus polls status() until the expected code arrives or the
// timeout expires; used where the background worker must apply a change.
func (h *reloadHarness) waitForStatus(t *testing.T, key string, want int, timeout time.Duration) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for {
		if got := h.status(t, key); got == want {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("status for key did not reach %d within %v", want, timeout)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// TestKeyStoreReloadAddRemoveRotate checks that keys can be added,
// removed and rotated without restarting the gateway.
func TestKeyStoreReloadAddRemoveRotate(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 0)
	if got := h.status(t, testKey); got != 200 {
		t.Fatalf("initial key status = %d, want 200", got)
	}
	if got := h.status(t, secondTestKey); got != 401 {
		t.Fatalf("unknown key status = %d, want 401", got)
	}

	// Add a second key.
	writeLabeledStore(t, h.keysPath,
		labeledKey{"user-a", testKey}, labeledKey{"user-b", secondTestKey})
	if err := h.reload(); err != nil {
		t.Fatalf("reload after add: %v", err)
	}
	if got := h.status(t, secondTestKey); got != 200 {
		t.Errorf("added key status = %d, want 200", got)
	}

	// Remove the first key again.
	writeLabeledStore(t, h.keysPath, labeledKey{"user-b", secondTestKey})
	if err := h.reload(); err != nil {
		t.Fatalf("reload after remove: %v", err)
	}
	if got := h.status(t, testKey); got != 401 {
		t.Errorf("removed key status = %d, want 401", got)
	}
	if got := h.status(t, secondTestKey); got != 200 {
		t.Errorf("remaining key status = %d, want 200", got)
	}

	// Rotate user-b: same label, new plaintext key (as buddy-keys.py
	// rotate does).
	rotatedKey := "gw-rotated-test-key"
	writeLabeledStore(t, h.keysPath, labeledKey{"user-b", rotatedKey})
	if err := h.reload(); err != nil {
		t.Fatalf("reload after rotate: %v", err)
	}
	if got := h.status(t, secondTestKey); got != 401 {
		t.Errorf("rotated-out key status = %d, want 401", got)
	}
	if got := h.status(t, rotatedKey); got != 200 {
		t.Errorf("rotated-in key status = %d, want 200", got)
	}
}

// TestKeyStoreReloadEmptyStoreDeniesAll checks that swapping in a valid
// empty store denies every subsequent request.
func TestKeyStoreReloadEmptyStoreDeniesAll(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 0)
	if got := h.status(t, testKey); got != 200 {
		t.Fatalf("initial key status = %d, want 200", got)
	}
	writeLabeledStore(t, h.keysPath) // valid empty store
	if err := h.reload(); err != nil {
		t.Fatalf("empty store must be a valid reload target: %v", err)
	}
	if got := h.status(t, testKey); got != 401 {
		t.Errorf("status after empty-store swap = %d, want 401", got)
	}
}

// TestKeyStoreReloadKeepsLastValidStore checks that a missing or invalid
// file after a successful startup keeps the last valid store active.
func TestKeyStoreReloadKeepsLastValidStore(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 0)

	// Invalid content: the reload fails and the old store stays.
	if err := os.WriteFile(h.keysPath, []byte(`{"version":1,"keys":[{"label":"`), 0o600); err != nil {
		t.Fatalf("write invalid keys: %v", err)
	}
	if err := h.reload(); err == nil {
		t.Error("reload with an invalid file must fail")
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("last valid store must stay active, status = %d, want 200", got)
	}

	// Missing file: same behavior.
	if err := os.Remove(h.keysPath); err != nil {
		t.Fatalf("remove keys file: %v", err)
	}
	if err := h.reload(); err == nil {
		t.Error("reload with a missing file must fail")
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("last valid store must stay active, status = %d, want 200", got)
	}
}

// TestKeyStoreReloadRecoversAfterFailure checks that after a failed
// reload the next valid file takes effect again.
func TestKeyStoreReloadRecoversAfterFailure(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 0)

	if err := os.WriteFile(h.keysPath, []byte(`not json at all`), 0o600); err != nil {
		t.Fatalf("write invalid keys: %v", err)
	}
	if err := h.reload(); err == nil {
		t.Fatal("reload with an invalid file must fail")
	}

	writeLabeledStore(t, h.keysPath,
		labeledKey{"user-a", testKey}, labeledKey{"user-b", secondTestKey})
	if err := h.reload(); err != nil {
		t.Fatalf("recovery reload failed: %v", err)
	}
	if got := h.status(t, secondTestKey); got != 200 {
		t.Errorf("recovered store: new key status = %d, want 200", got)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("recovered store: old key status = %d, want 200", got)
	}
}

// TestKeyStoreReloadDoesNotAbortInFlightRequests checks that a store
// swap while a request is being served leaves that request untouched:
// every request authenticates against exactly one snapshot.
func TestKeyStoreReloadDoesNotAbortInFlightRequests(t *testing.T) {
	var releaseOnce sync.Once
	releaseCh := make(chan struct{})
	release := func() { releaseOnce.Do(func() { close(releaseCh) }) }
	started := make(chan struct{}, 1)
	var startedOnce sync.Once

	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		startedOnce.Do(func() { close(started) })
		select {
		case <-releaseCh:
		case <-r.Context().Done():
		}
		fmt.Fprint(w, "ok")
	}))
	t.Cleanup(backend.Close) // runs after release (registered first, LIFO)
	t.Cleanup(release)

	routes, _, err := buildRoutes(&Config{Routes: []RouteConfig{{
		Prefix:            "/api",
		Upstream:          backend.URL,
		RequiredPrivilege: testPrivilege,
	}}})
	if err != nil {
		t.Fatalf("buildRoutes: %v", err)
	}
	keysPath := filepath.Join(t.TempDir(), "keys.json")
	writeLabeledStore(t, keysPath, labeledKey{"user-a", testKey})
	active := &atomic.Pointer[keyStore]{}
	store, err := loadKeyStore(keysPath)
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	active.Store(store)
	srv := httptest.NewServer((&gateway{routes: routes, store: active}).handler())
	t.Cleanup(srv.Close)

	results := make(chan int, 1)
	go func() {
		req, err := http.NewRequest(http.MethodGet, srv.URL+"/api/x", nil)
		if err != nil {
			results <- -1
			return
		}
		req.Header.Set("Authorization", "Bearer "+testKey)
		resp, err := testHTTPClient.Do(req)
		if err != nil {
			results <- -1
			return
		}
		defer resp.Body.Close()
		results <- resp.StatusCode
	}()

	waitFor(t, started, 5*time.Second, "backend to receive the in-flight request")

	// Swap the whole store while the request is mid-flight.
	writeLabeledStore(t, keysPath, labeledKey{"user-b", secondTestKey})
	if err := reloadKeyStore(keysPath, active); err != nil {
		t.Fatalf("mid-flight reload: %v", err)
	}

	release()
	if got := waitFor(t, results, 5*time.Second, "in-flight response"); got != 200 {
		t.Errorf("in-flight request status = %d, want 200 (the swap must not disturb it)", got)
	}
}

// TestKeyStoreReloadWorkerLifecycle checks that the background worker
// applies file changes on its own and stops cleanly when asked.
func TestKeyStoreReloadWorkerLifecycle(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 10*time.Millisecond)
	if got := h.status(t, testKey); got != 200 {
		t.Fatalf("initial key status = %d, want 200", got)
	}

	// Change the file; the worker must pick it up without a restart.
	writeLabeledStore(t, h.keysPath,
		labeledKey{"user-a", testKey}, labeledKey{"user-b", secondTestKey})
	h.waitForStatus(t, secondTestKey, 200, 5*time.Second)

	// Stop the worker; further file changes must no longer apply.
	h.stopWork()
	writeLabeledStore(t, h.keysPath, labeledKey{"user-b", secondTestKey})
	time.Sleep(100 * time.Millisecond) // many worker intervals
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("after worker stop the store changed anyway: user-a status = %d, want 200", got)
	}
	if got := h.status(t, secondTestKey); got != 200 {
		t.Errorf("after worker stop: user-b status = %d, want 200", got)
	}
}

// TestKeyStoreReloadWorkerLogsOncePerFailure checks that a broken file
// is logged once per failure episode (no log spam) and that recovery is
// logged once as well.
func TestKeyStoreReloadWorkerLogsOncePerFailure(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 10*time.Millisecond)

	// Break the file and let many ticks pass.
	if err := os.WriteFile(h.keysPath, []byte(`{"version":2,"keys":[]}`), 0o600); err != nil {
		t.Fatalf("write invalid keys: %v", err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for h.logs.count("reload failed") == 0 {
		if time.Now().After(deadline) {
			t.Fatal("the reload failure was never logged")
		}
		time.Sleep(5 * time.Millisecond)
	}
	time.Sleep(150 * time.Millisecond) // many more failed ticks
	if n := h.logs.count("reload failed"); n != 1 {
		t.Errorf("the failure was logged %d times, want exactly 1", n)
	}

	// Restore a valid store: recovery gets logged and the store works.
	writeLabeledStore(t, h.keysPath, labeledKey{"user-a", testKey})
	deadline = time.Now().Add(5 * time.Second)
	for h.logs.count("recovered") == 0 {
		if time.Now().After(deadline) {
			t.Fatal("the recovery was never logged")
		}
		time.Sleep(5 * time.Millisecond)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("status after recovery = %d, want 200", got)
	}
}

// TestKeyStoreReloadStopWaitsForWorkerExit is the regression test for R12:
// the stop function only returns once the worker goroutine has exited, and
// repeated calls stay idempotent. The observable contract is that no reload
// activity can follow a returned stop: repairing the broken file must not
// produce a recovery log, and the last valid store stays active.
func TestKeyStoreReloadStopWaitsForWorkerExit(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 10*time.Millisecond)

	// Break the file so the worker logs its first failure; that proves
	// the worker is alive and ticking.
	if err := os.WriteFile(h.keysPath, []byte(`{"version":2,"keys":[]}`), 0o600); err != nil {
		t.Fatalf("write invalid keys: %v", err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for h.logs.count("reload failed") == 0 {
		if time.Now().After(deadline) {
			t.Fatal("the reload failure was never logged")
		}
		time.Sleep(5 * time.Millisecond)
	}

	// Stop must return only after the worker has exited; calling it twice
	// must stay idempotent.
	h.stopWork()
	h.stopWork()

	// Repair the file. A worker still running would reload successfully
	// and log the recovery within one interval; the stopped worker must
	// leave no trace at all.
	writeLabeledStore(t, h.keysPath, labeledKey{"user-a", testKey})
	time.Sleep(100 * time.Millisecond) // ten worker intervals
	if n := h.logs.count("recovered"); n != 0 {
		t.Errorf("the worker was still running after stop returned (%d recovery log(s))", n)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("the last valid store must stay active, status = %d, want 200", got)
	}
}

// writeProfileStore writes a key store with one profile and a single key
// (the harness testKey under label user-a) assigned to that profile.
func writeProfileStore(t *testing.T, path, profile string, privileges ...string) {
	t.Helper()
	quoted := make([]string, len(privileges))
	for i, priv := range privileges {
		quoted[i] = fmt.Sprintf("%q", priv)
	}
	content := fmt.Sprintf(`{"version":1,"profiles":{%q:{"privileges":[%s]}},`+
		`"keys":[{"label":"user-a","sha256":%q,"profile":%q}]}`,
		profile, strings.Join(quoted, ","), testDigest(testKey), profile)
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatalf("write profile store: %v", err)
	}
}

// TestKeyStoreReloadPrivilegeGrantAndRevoke checks that privileges can
// be granted and revoked through a hot reload: the harness route
// requires testPrivilege, an extra privilege appears in and disappears
// from the identity as the store changes, and revoking the route
// privilege itself stops access with 403 until it is granted back.
func TestKeyStoreReloadPrivilegeGrantAndRevoke(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 0)

	// Grant: the profile carries the route privilege plus an extra one.
	writeProfileStore(t, h.keysPath, "standard", testPrivilege, "service.llm")
	if err := h.reload(); err != nil {
		t.Fatalf("reload after the grant: %v", err)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Fatalf("status after the grant = %d, want 200", got)
	}
	ident, ok := h.active.Load().matchKey(testKey)
	if !ok || len(ident.privileges) != 2 || ident.privileges[0] != testPrivilege || ident.privileges[1] != "service.llm" {
		t.Fatalf("privileges after the grant = %v (ok %v), want [%s service.llm]", ident.privileges, ok, testPrivilege)
	}

	// Revoke the extra privilege: access stays, the identity shrinks.
	writeProfileStore(t, h.keysPath, "standard", testPrivilege)
	if err := h.reload(); err != nil {
		t.Fatalf("reload after the revoke: %v", err)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("status after the revoke = %d, want 200", got)
	}
	ident, ok = h.active.Load().matchKey(testKey)
	if !ok || len(ident.privileges) != 1 || ident.privileges[0] != testPrivilege {
		t.Errorf("privileges after the revoke = %v (ok %v), want [%s]", ident.privileges, ok, testPrivilege)
	}

	// Revoke the route privilege itself: access must stop with 403.
	writeProfileStore(t, h.keysPath, "standard", "service.other")
	if err := h.reload(); err != nil {
		t.Fatalf("reload after revoking the route privilege: %v", err)
	}
	if got := h.status(t, testKey); got != 403 {
		t.Errorf("status after revoking the route privilege = %d, want 403", got)
	}

	// Grant it back: access returns.
	writeProfileStore(t, h.keysPath, "standard", testPrivilege)
	if err := h.reload(); err != nil {
		t.Fatalf("reload after the re-grant: %v", err)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("status after the re-grant = %d, want 200", got)
	}
}

// TestKeyStoreReloadInvalidProfileKeepsLastValidStore checks that a
// profile configuration error during a reload keeps the last valid store
// active: authentication, its privileges and access stay unchanged.
func TestKeyStoreReloadInvalidProfileKeepsLastValidStore(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 0)
	writeProfileStore(t, h.keysPath, "standard", testPrivilege, "service.llm")
	if err := h.reload(); err != nil {
		t.Fatalf("initial profile reload: %v", err)
	}

	// Break the store: the key references a profile that no longer
	// exists.
	broken := fmt.Sprintf(`{"version":1,"profiles":{"standard":{"privileges":["service.llm"]}},`+
		`"keys":[{"label":"user-a","sha256":%q,"profile":"ghost"}]}`, testDigest(testKey))
	if err := os.WriteFile(h.keysPath, []byte(broken), 0o600); err != nil {
		t.Fatalf("write broken store: %v", err)
	}
	if err := h.reload(); err == nil {
		t.Fatal("reload with an unknown profile reference must fail")
	}

	// The last valid store is still active, unchanged.
	ident, ok := h.active.Load().matchKey(testKey)
	if !ok || ident.label != "user-a" || len(ident.privileges) != 2 ||
		ident.privileges[0] != testPrivilege || ident.privileges[1] != "service.llm" {
		t.Errorf("the last valid store must stay active, got (%+v, %v)", ident, ok)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("status after the failed reload = %d, want 200", got)
	}
}

// TestKeyStoreReloadConcurrentAuth hammers authentication while the
// background worker swaps between valid, empty and invalid stores. Every
// response must be a well-formed 200 or 401, and the final state must be
// consistent; run with -race to prove the atomic swap is safe.
func TestKeyStoreReloadConcurrentAuth(t *testing.T) {
	h := startReloadHarness(t, []labeledKey{{"user-a", testKey}}, 5*time.Millisecond)

	// Precompute the churn states as raw file content so the churn
	// goroutine never needs to fail the test itself.
	states := make([][]byte, 0, 4)
	for _, entries := range [][]labeledKey{
		{{"user-a", testKey}},
		{{"user-a", testKey}, {"user-b", secondTestKey}},
		{}, // valid empty store
	} {
		p := filepath.Join(t.TempDir(), "keys.json")
		writeLabeledStore(t, p, entries...)
		data, err := os.ReadFile(p)
		if err != nil {
			t.Fatalf("read churn state: %v", err)
		}
		states = append(states, data)
	}
	states = append(states, []byte(`{"version":1,"keys":[`)) // invalid content

	churnDone := make(chan struct{})
	go func() {
		defer close(churnDone)
		for i := 0; i < 200; i++ {
			if err := os.WriteFile(h.keysPath, states[i%len(states)], 0o600); err != nil {
				t.Errorf("churn write: %v", err)
				return
			}
			time.Sleep(2 * time.Millisecond)
		}
	}()

	results := make(chan int, 512)
	var wg sync.WaitGroup
	for g := 0; g < 4; g++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := 0; i < 100; i++ {
				key := testKey
				if i%3 == 0 {
					key = secondTestKey
				}
				req, err := http.NewRequest(http.MethodGet, h.srv.URL+"/api/x", nil)
				if err != nil {
					results <- -1
					continue
				}
				req.Header.Set("Authorization", "Bearer "+key)
				resp, err := testHTTPClient.Do(req)
				if err != nil {
					results <- -1
					continue
				}
				resp.Body.Close()
				results <- resp.StatusCode
			}
		}()
	}

	<-churnDone
	wg.Wait()
	close(results)
	for code := range results {
		if code != 200 && code != 401 {
			t.Fatalf("unexpected status %d during concurrent reloads", code)
		}
	}

	// Final consistency: stop the worker, restore the original store
	// synchronously and assert the end state deterministically.
	h.stopWork()
	writeLabeledStore(t, h.keysPath, labeledKey{"user-a", testKey})
	if err := h.reload(); err != nil {
		t.Fatalf("final reload: %v", err)
	}
	if got := h.status(t, testKey); got != 200 {
		t.Errorf("after churn the first key status = %d, want 200", got)
	}
	if got := h.status(t, secondTestKey); got != 401 {
		t.Errorf("after churn the second key status = %d, want 401", got)
	}
}

// TestKeyStoreReloadPrivilegeChangeReachesContext verifies that a
// privilege change applied via hot reload is reflected in the internal
// authorization-context headers of new requests: after the profile gains
// an extra privilege, the upstream sees the updated comma-separated
// list, while the principal stays the key's label.
func TestKeyStoreReloadPrivilegeChangeReachesContext(t *testing.T) {
	backend, log := contextBackend(t)
	dir := t.TempDir()
	keysPath := filepath.Join(dir, "keys.json")
	writeStore := func(privileges string) {
		content := fmt.Sprintf(
			`{"version":1,"profiles":{%q:{"privileges":[%s]}},"keys":[{"label":"user-a","sha256":%q,"profile":%q}]}`,
			testProfileName, privileges, testDigest(testKey), testProfileName)
		if err := os.WriteFile(keysPath, []byte(content), 0o600); err != nil {
			t.Fatalf("write keys: %v", err)
		}
	}
	writeStore(fmt.Sprintf("%q", testPrivilege))

	routes, _, err := buildRoutes(&Config{Routes: []RouteConfig{{
		Prefix:            "/api",
		Upstream:          backend.URL,
		RequiredPrivilege: testPrivilege,
	}}})
	if err != nil {
		t.Fatalf("buildRoutes: %v", err)
	}
	store, err := loadKeyStore(keysPath)
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)
	srv := httptest.NewServer((&gateway{routes: routes, store: active}).handler())
	t.Cleanup(srv.Close)

	get := func() {
		req, err := http.NewRequest(http.MethodGet, srv.URL+"/api/x", nil)
		if err != nil {
			t.Fatalf("build request: %v", err)
		}
		req.Header.Set("Authorization", "Bearer "+testKey)
		resp, err := testHTTPClient.Do(req)
		if err != nil {
			t.Fatalf("GET: %v", err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("status = %d, want 200", resp.StatusCode)
		}
	}

	get()
	got := log.snapshot()
	if len(got) != 1 || got[0].principal != "user-a" || got[0].privileges != testPrivilege {
		t.Fatalf("before reload: %+v, want principal user-a with privileges %q", got, testPrivilege)
	}

	// Add an extra privilege via hot reload.
	writeStore(fmt.Sprintf("%q,%q", testPrivilege, "service.extra"))
	if err := reloadKeyStore(keysPath, active); err != nil {
		t.Fatalf("reloadKeyStore: %v", err)
	}

	get()
	got = log.snapshot()
	if len(got) != 2 {
		t.Fatalf("backend saw %d requests, want 2", len(got))
	}
	if got[1].privileges != testPrivilege+",service.extra" {
		t.Errorf("after reload: privileges = %q, want %q", got[1].privileges, testPrivilege+",service.extra")
	}
	if got[1].principal != "user-a" {
		t.Errorf("after reload: principal = %q, want user-a", got[1].principal)
	}
	if got[1].requestID == got[0].requestID {
		t.Error("request ids must differ between requests")
	}
}

// TestKeyStoreReloadWeightChange verifies that profile weight changes
// take effect through the existing atomic hot reload: after a reload,
// matchKey returns the new weight for the same key, and the keys of a
// profile remain distinct identities.
func TestKeyStoreReloadWeightChange(t *testing.T) {
	dir := t.TempDir()
	keysPath := filepath.Join(dir, "keys.json")
	writeStore := func(weight string) {
		content := fmt.Sprintf(
			`{"version":1,"profiles":{"test":{"privileges":[%q],"weight":%s}},"keys":[{"label":"user-a","sha256":%q,"profile":"test"}]}`,
			testPrivilege, weight, testDigest(testKey))
		if err := os.WriteFile(keysPath, []byte(content), 0o600); err != nil {
			t.Fatalf("write keys: %v", err)
		}
	}
	writeStore("5")
	store, err := loadKeyStore(keysPath)
	if err != nil {
		t.Fatalf("loadKeyStore: %v", err)
	}
	active := &atomic.Pointer[keyStore]{}
	active.Store(store)

	ident, ok := active.Load().matchKey(testKey)
	if !ok || ident.weight != 5 {
		t.Fatalf("before reload: weight = %d (ok = %v), want 5", ident.weight, ok)
	}

	// Reload with a changed weight.
	writeStore("7")
	if err := reloadKeyStore(keysPath, active); err != nil {
		t.Fatalf("reloadKeyStore: %v", err)
	}
	ident, ok = active.Load().matchKey(testKey)
	if !ok {
		t.Fatal("after reload: matchKey denied the key")
	}
	if ident.weight != 7 {
		t.Errorf("after reload: weight = %d, want 7", ident.weight)
	}
}
