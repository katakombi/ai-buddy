package main

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// This file holds the regression tests for the review findings R30-R33
// of the deployment task: the connection-deadline upload guard, the
// informational-status handling of the access recorder and the effective
// scheduling weight reported by the pool scheduler.

// ---------------------------------------------------------------------------
// R30 / R31: upload deadline guard (connection read deadline, no goroutines)
// ---------------------------------------------------------------------------

// fakeDeadlineCtrl records the deadlines passed to it so tests can assert
// when the guard clears the connection read deadline.
type fakeDeadlineCtrl struct {
	calls []time.Time
}

func (f *fakeDeadlineCtrl) SetReadDeadline(t time.Time) error {
	f.calls = append(f.calls, t)
	return nil
}

func (f *fakeDeadlineCtrl) lastDeadline() (time.Time, bool) {
	if len(f.calls) == 0 {
		return time.Time{}, false
	}
	return f.calls[len(f.calls)-1], true
}

// timeoutNetError implements net.Error with Timeout() true, the error a
// connection read returns once its read deadline elapsed.
type timeoutNetError struct{}

func (timeoutNetError) Error() string   { return "i/o timeout" }
func (timeoutNetError) Timeout() bool   { return true }
func (timeoutNetError) Temporary() bool { return true }

// errTimeoutBody is a request body whose every read fails with the
// network timeout error the connection read deadline produces.
type errTimeoutBody struct{}

func (errTimeoutBody) Read(p []byte) (int, error) { return 0, timeoutNetError{} }
func (errTimeoutBody) Close() error               { return nil }

// TestUploadDeadlineGuardClearsOnEOF checks R30/R31: once the body is
// fully read the connection read deadline is cleared, so the upstream
// processing and any response streaming are not limited, and no upload
// timeout is recorded. The guard spawns no goroutine and never touches
// the buffer after a read returns.
func TestUploadDeadlineGuardClearsOnEOF(t *testing.T) {
	ctrl := &fakeDeadlineCtrl{}
	state := &requestState{}
	g := &uploadDeadlineGuard{body: io.NopCloser(strings.NewReader("hello")), ctrl: ctrl, state: state}
	buf := make([]byte, 64)
	readAll := false
	for i := 0; i < 10 && !readAll; i++ {
		_, err := g.Read(buf)
		switch {
		case err == io.EOF:
			readAll = true
		case err != nil:
			t.Fatalf("unexpected read error: %v", err)
		}
	}
	if !readAll {
		t.Fatal("body was not fully read")
	}
	d, ok := ctrl.lastDeadline()
	if !ok || !d.IsZero() {
		t.Errorf("deadline after EOF = %v (ok=%v), want a zero (cleared) deadline", d, ok)
	}
	if state.uploadExpired.Load() {
		t.Error("uploadExpired set after a successful body read")
	}
}

// TestUploadDeadlineGuardMarksTimeout checks R30/R31: a body read that
// fails with the network timeout error (the connection read deadline
// elapsed) records the upload timeout so the error handler answers 408.
// The guard leaves the already-elapsed deadline alone instead of clearing
// it.
func TestUploadDeadlineGuardMarksTimeout(t *testing.T) {
	ctrl := &fakeDeadlineCtrl{}
	state := &requestState{}
	g := &uploadDeadlineGuard{body: errTimeoutBody{}, ctrl: ctrl, state: state}
	if _, err := g.Read(make([]byte, 64)); err == nil {
		t.Fatal("read should fail with the timeout error")
	}
	if !state.uploadExpired.Load() {
		t.Error("uploadExpired not set after a timeout read error")
	}
	if d, ok := ctrl.lastDeadline(); ok && !d.IsZero() {
		t.Errorf("deadline cleared after timeout = %v, want the elapsed deadline left as is", d)
	}
	// A second read after the deadline elapsed must not flip the state or
	// re-clear the deadline; the guard is idempotent once done.
	callsBefore := len(ctrl.calls)
	if _, err := g.Read(make([]byte, 64)); err == nil {
		t.Fatal("second read should also fail")
	}
	if len(ctrl.calls) != callsBefore {
		t.Errorf("deadline controller called again after done (calls %d -> %d)", callsBefore, len(ctrl.calls))
	}
}

// ---------------------------------------------------------------------------
// R32: access recorder ignores informational (1xx) statuses
// ---------------------------------------------------------------------------

// fakeRW is a minimal http.ResponseWriter for accessRecorder unit tests.
type fakeRW struct {
	hdr    http.Header
	status int
	codes  []int
}

func (f *fakeRW) Header() http.Header {
	if f.hdr == nil {
		f.hdr = http.Header{}
	}
	return f.hdr
}
func (f *fakeRW) Write(b []byte) (int, error) { return len(b), nil }
func (f *fakeRW) WriteHeader(code int) {
	f.status = code
	f.codes = append(f.codes, code)
}

// TestAccessRecorderIgnoresInformationalStatuses checks R32: 1xx
// informational responses are passed through to the underlying writer but
// never recorded as the final status; the final status that follows wins.
func TestAccessRecorderIgnoresInformationalStatuses(t *testing.T) {
	fw := &fakeRW{}
	rec := &accessRecorder{ResponseWriter: fw}
	rec.WriteHeader(http.StatusContinue) // 100
	if rec.written || rec.status != 0 {
		t.Errorf("100 Continue recorded as final (written=%v status=%d)", rec.written, rec.status)
	}
	rec.WriteHeader(http.StatusOK) // 200
	if rec.status != http.StatusOK || !rec.written {
		t.Errorf("final status = %d (written=%v), want 200 written", rec.status, rec.written)
	}
	if len(fw.codes) != 2 || fw.codes[0] != http.StatusContinue || fw.codes[1] != http.StatusOK {
		t.Errorf("underlying codes = %v, want [100 200]", fw.codes)
	}
}

// TestAccessRecorderSwitchingProtocols checks R32: 101 Switching
// Protocols is informational for the recorder and must not be recorded as
// the final status (the connection is hijacked afterwards, so nothing more
// is written through the recorder).
func TestAccessRecorderSwitchingProtocols(t *testing.T) {
	fw := &fakeRW{}
	rec := &accessRecorder{ResponseWriter: fw}
	rec.WriteHeader(http.StatusSwitchingProtocols) // 101
	if rec.written || rec.status != 0 {
		t.Errorf("101 recorded as final (written=%v status=%d)", rec.written, rec.status)
	}
	if fw.status != http.StatusSwitchingProtocols {
		t.Errorf("underlying status = %d, want 101 passed through", fw.status)
	}
}

// ---------------------------------------------------------------------------
// R33: the scheduler reports the effective (queue-snapshotted) weight
// ---------------------------------------------------------------------------

// TestTryEnqueueSnapshotsEffectiveWeight checks R33 at the enqueue level:
// an identity queue snapshots the weight of its first entry; later entries
// joining the queue carry the queue's weight, not their own.
func TestTryEnqueueSnapshotsEffectiveWeight(t *testing.T) {
	s := newTestScheduler(0, 1, 1, newFakeClock())
	s.mu.Lock()
	defer s.mu.Unlock()
	e1 := &queueEntry{identity: "k", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if !s.tryEnqueueLocked(e1, 5, false) {
		t.Fatal("first enqueue rejected, want queued")
	}
	e2 := &queueEntry{identity: "k", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if !s.tryEnqueueLocked(e2, 9, false) {
		t.Fatal("second enqueue rejected, want queued")
	}
	if e1.effWeight != 5 {
		t.Errorf("first entry effWeight = %d, want 5", e1.effWeight)
	}
	if e2.effWeight != 5 {
		t.Errorf("second entry effWeight = %d, want 5 (queue snapshot, not its own 9)", e2.effWeight)
	}
}

// TestAcquireReportsEffectiveWeight checks R33 through the scheduler API:
// an immediately admitted request is reported with its own weight, while a
// queued request that joins an existing identity queue is reported with
// the queue's snapshotted weight even though it arrived with a different
// one (the hot-reload case).
func TestAcquireReportsEffectiveWeight(t *testing.T) {
	s := newTestScheduler(0, 1, 1, newFakeClock())
	// Occupy the only slot so later requests queue.
	holder := s.acquire(context.Background(), "holder", 1, false, netip.Addr{})
	if holder.adm == nil {
		t.Fatal("holder should be admitted immediately")
	}
	if holder.weight != 1 {
		t.Errorf("immediate admission weight = %d, want 1", holder.weight)
	}
	// The first queued request creates the identity queue with weight 5.
	ctxB, cancelB := context.WithCancel(context.Background())
	resB := make(chan acquireResult, 1)
	go func() { resB <- s.acquire(ctxB, "k", 5, false, netip.Addr{}) }()
	spinUntilQueued(t, s, 1)
	// A second request joins the queue with weight 9 but must be reported
	// with the queue's snapshotted weight 5.
	ctxC, cancelC := context.WithCancel(context.Background())
	resC := make(chan acquireResult, 1)
	go func() { resC <- s.acquire(ctxC, "k", 9, false, netip.Addr{}) }()
	spinUntilQueued(t, s, 2)
	cancelB()
	cancelC()
	rb := <-resB
	rc := <-resC
	if !rb.cancelled || rb.weight != 5 {
		t.Errorf("B result = %+v, want cancelled with weight 5", rb)
	}
	if !rc.cancelled || rc.weight != 5 {
		t.Errorf("C result = %+v, want cancelled with weight 5 (queue snapshot, not 9)", rc)
	}
	holder.adm.release()
}

// TestAccessLogReportsSchedulerWeightAfterHotReload checks R33 end to
// end: while a request waits in the pool queue, a hot reload changes the
// key's profile weight. A request that authenticates against the reloaded
// store (new weight) but joins the existing queue (old snapshotted weight)
// is logged with the weight the scheduler actually uses, never the fresh
// snapshot weight.
func TestAccessLogReportsSchedulerWeightAfterHotReload(t *testing.T) {
	dir := t.TempDir()
	keysPath := filepath.Join(dir, "keys.json")
	writeStore := func(weight string) {
		content := fmt.Sprintf(
			`{"version":1,"profiles":{"llm":{"privileges":["service.llm"],"weight":%s}},"keys":[{"label":"k-llm","sha256":%q,"profile":"llm"}]}`,
			weight, testDigest(authzLLMKey))
		if err := os.WriteFile(keysPath, []byte(content), 0o600); err != nil {
			t.Fatalf("write keys: %v", err)
		}
	}
	writeStore("5")
	backend, st := blockingBackend(t, "/llm/hold")
	cfg := fmt.Sprintf(
		`{"listen":"127.0.0.1:0","keys_file":"keys.json",`+
			`"resource_pools":{"p":{"requests_per_minute":0,"burst":1,"max_concurrent":1,"max_queue_size":8}},`+
			`"routes":[{"prefix":"/llm","upstream":%q,"strip_prefix":false,"required_privilege":"service.llm","resource_pool":"p"}]}`,
		backend.URL)
	gw, _, base := startGatewayWithConfig(t, dir, cfg)
	var logs logCollector
	gw.log = slog.New(slog.NewJSONHandler(collectorWriter{&logs}, &slog.HandlerOptions{Level: slog.LevelInfo}))
	sched := gw.routes[0].sched
	if sched == nil {
		t.Fatal("route has no scheduler")
	}

	// getAsync starts an authenticated GET in a goroutine and reports the
	// response (or nil on transport error) on a buffered channel.
	getAsync := func() <-chan *http.Response {
		ch := make(chan *http.Response, 1)
		go func() {
			resp, err := getWithKeyURL(t, base, "/llm/hold", authzLLMKey)
			if err != nil {
				resp = nil
			}
			ch <- resp
		}()
		return ch
	}

	// A occupies the only slot and blocks in the backend.
	chA := getAsync()
	waitBackendHit(t, st, 1)

	// B queues and creates the identity queue with weight 5.
	chB := getAsync()
	spinUntilQueued(t, sched, 1)

	// Hot reload changes the profile weight to 50.
	writeStore("50")
	if err := reloadKeyStore(keysPath, gw.store); err != nil {
		t.Fatalf("reload keys: %v", err)
	}

	// C authenticates with weight 50 but joins the queue (weight 5).
	chC := getAsync()
	spinUntilQueued(t, sched, 2)

	// Release everything; A, B and C complete in queue order.
	st.releaseAll()
	for name, ch := range map[string]<-chan *http.Response{"A": chA, "B": chB, "C": chC} {
		resp := waitFor(t, ch, 10*time.Second, "response "+name)
		if resp == nil {
			t.Fatalf("request %s: transport error", name)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Errorf("request %s: status = %d, want 200", name, resp.StatusCode)
		}
	}

	// All three requests report the scheduler's effective weight 5; in
	// particular C reports the queue's snapshotted weight, not its fresh
	// snapshot weight 50.
	entries := waitForRequestEntries(t, &logs, 3)
	for i, e := range entries {
		w, ok := e["weight"].(float64)
		if !ok || int(w) != 5 {
			t.Errorf("access entry %d: weight = %v, want 5 (scheduler effective weight)", i, e["weight"])
		}
	}
}
