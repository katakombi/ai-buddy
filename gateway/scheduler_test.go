package main

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"runtime"
	"sync"
	"testing"
	"time"
)

// newTestScheduler builds a pool scheduler around the shared fake clock
// with the default queue settings.
func newTestScheduler(rpm, burst, maxConcurrent int, clock *fakeClock) *poolScheduler {
	return newPoolScheduler(rpm, burst, maxConcurrent, defaultPoolQueueSize, defaultPoolMaxWaitSeconds, clock.Now)
}

// tryAdmitImmediateForTest attempts an unqueued admission and reports
// whether capacity was available.
func tryAdmitImmediateForTest(t *testing.T, s *poolScheduler) bool {
	t.Helper()
	s.mu.Lock()
	defer s.mu.Unlock()
	s.refillLocked()
	if !s.canAdmitLocked() {
		return false
	}
	s.admitImmediateLocked()
	return true
}

// raiseQueueBoundsForTest lifts the queue bounds above the production
// values so tests can exercise larger queues and ratios.
func raiseQueueBoundsForTest(t *testing.T, s *poolScheduler, queueLimit, identityCap int) {
	t.Helper()
	s.mu.Lock()
	s.queueLimit = queueLimit
	s.identityCap = identityCap
	// Keep the per-IP cap consistent with the production derivation.
	s.ipQueueCap = poolIPQueueCap(identityCap)
	s.mu.Unlock()
}

// enqueueForTest queues n waiting entries for an identity.
func enqueueForTest(t *testing.T, s *poolScheduler, identity string, weight, n int) {
	t.Helper()
	s.mu.Lock()
	defer s.mu.Unlock()
	for i := 0; i < n; i++ {
		e := &queueEntry{identity: identity, ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
		if !s.tryEnqueueLocked(e, weight, false) {
			t.Fatalf("enqueue %d for %s: rejected, want queued", i, identity)
		}
	}
}

// enqueueIPForTest queues n waiting entries for one IP group of an
// identity; the identity's fair sharing flag is set at its first entry.
func enqueueIPForTest(t *testing.T, s *poolScheduler, identity, ip string, weight int, fairShare bool, n int) {
	t.Helper()
	s.mu.Lock()
	defer s.mu.Unlock()
	for i := 0; i < n; i++ {
		e := &queueEntry{identity: identity, ipGroup: ip, ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
		if !s.tryEnqueueLocked(e, weight, fairShare) {
			t.Fatalf("enqueue %d for %s/%s: rejected, want queued", i, identity, ip)
		}
	}
}

// admitOneForTest applies one admission decision and returns the served
// identity.
func admitOneForTest(t *testing.T, s *poolScheduler) (string, bool) {
	t.Helper()
	s.mu.Lock()
	defer s.mu.Unlock()
	s.refillLocked()
	e, ok := s.admitOneLocked()
	if !ok {
		return "", false
	}
	return e.identity, true
}

// admitOneEntryForTest applies one admission decision and returns the
// served identity and IP group.
func admitOneEntryForTest(t *testing.T, s *poolScheduler) (string, string, bool) {
	t.Helper()
	s.mu.Lock()
	defer s.mu.Unlock()
	s.refillLocked()
	e, ok := s.admitOneLocked()
	if !ok {
		return "", "", false
	}
	return e.identity, e.ipGroup, true
}

// queueLenForTest reads the queue length for bounded spin waits.
func queueLenForTest(t *testing.T, s *poolScheduler) int {
	t.Helper()
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.queued
}

// spinUntilQueued waits (bounded, no sleeping) until at least one entry
// is queued.
func spinUntilQueued(t *testing.T, s *poolScheduler, min int) {
	t.Helper()
	for i := 0; i < 200000; i++ {
		if queueLenForTest(t, s) >= min {
			return
		}
		runtime.Gosched()
	}
	t.Fatal("timed out waiting for the queue to fill")
}

// TestSchedulerTokenRefillAndBurst covers the integrated token state with
// explicit time values: initially full to burst, one token per admitted
// request, continuous refill at the configured rate and no accumulation
// above burst.
func TestSchedulerTokenRefillAndBurst(t *testing.T) {
	clock := newFakeClock()
	// 60 requests per minute = one token per second, burst 3.
	s := newTestScheduler(60, 3, 0, clock)

	for i := 0; i < 3; i++ {
		if !tryAdmitImmediateForTest(t, s) {
			t.Fatalf("admission %d denied, want allowed (scheduler starts full)", i)
		}
	}
	if tryAdmitImmediateForTest(t, s) {
		t.Fatal("fourth admission allowed, want denial (burst exhausted)")
	}

	// Half a second: not enough for a whole token.
	clock.Advance(500 * time.Millisecond)
	if tryAdmitImmediateForTest(t, s) {
		t.Fatal("after 500ms: allowed, want denial")
	}
	// Another half second: exactly one token accrued.
	clock.Advance(500 * time.Millisecond)
	if !tryAdmitImmediateForTest(t, s) {
		t.Fatal("after 1s: denied, want allowed")
	}

	// Idle for two minutes: refill but never above burst.
	clock.Advance(2 * time.Minute)
	for i := 0; i < 3; i++ {
		if !tryAdmitImmediateForTest(t, s) {
			t.Fatalf("admission %d after idle: denied, want allowed (burst cap 3)", i)
		}
	}
	if tryAdmitImmediateForTest(t, s) {
		t.Fatal("fourth admission after idle: allowed, want denial (no accumulation above burst)")
	}
}

// TestSchedulerExactTokenWaitAndRetryAfter verifies review point 1: the
// internal wait until the next token is a precise time.Duration, while
// only the Retry-After value rounds up to whole seconds.
func TestSchedulerExactTokenWaitAndRetryAfter(t *testing.T) {
	clock := newFakeClock()

	// 90 requests per minute = one token every 0.667 seconds.
	s := newTestScheduler(90, 1, 0, clock)
	if !tryAdmitImmediateForTest(t, s) {
		t.Fatal("first admission denied, want allowed")
	}
	s.mu.Lock()
	wait := s.tokenWaitLocked()
	retry := s.retryAfterLocked()
	s.mu.Unlock()
	if wait <= 0 || wait >= time.Second {
		t.Errorf("tokenWaitLocked = %v, want an exact value strictly between 0 and 1s", wait)
	}
	// 60/90 seconds = 666.667 milliseconds, truncated to whole
	// nanoseconds — deliberately not rounded to a full second.
	if wait < 666*time.Millisecond || wait > 667*time.Millisecond {
		t.Errorf("tokenWaitLocked = %v, want about 666.667ms (exact, unrounded)", wait)
	}
	if retry != 1 {
		t.Errorf("retryAfterLocked = %d, want 1 (rounded up from 0.667s)", retry)
	}

	// 20 requests per minute = one token every three seconds.
	s2 := newTestScheduler(20, 1, 0, clock)
	if !tryAdmitImmediateForTest(t, s2) {
		t.Fatal("first admission denied, want allowed")
	}
	s2.mu.Lock()
	wait2 := s2.tokenWaitLocked()
	retry2 := s2.retryAfterLocked()
	s2.mu.Unlock()
	if wait2 != 3*time.Second {
		t.Errorf("tokenWaitLocked = %v, want exactly 3s", wait2)
	}
	if retry2 != 3 {
		t.Errorf("retryAfterLocked = %d, want 3", retry2)
	}

	// A pool without rate limiting has no token bottleneck; the
	// fallback Retry-After is one second.
	s3 := newTestScheduler(0, 0, 1, clock)
	s3.mu.Lock()
	retry3 := s3.retryAfterLocked()
	s3.mu.Unlock()
	if retry3 != 1 {
		t.Errorf("retryAfterLocked (no rate limit) = %d, want 1", retry3)
	}
}

// TestSchedulerIndependentStates verifies that two schedulers never
// share capacity state.
func TestSchedulerIndependentStates(t *testing.T) {
	clock := newFakeClock()
	a := newTestScheduler(60, 1, 0, clock)
	b := newTestScheduler(60, 1, 0, clock)
	if !tryAdmitImmediateForTest(t, a) {
		t.Fatal("a: first admission denied, want allowed")
	}
	if tryAdmitImmediateForTest(t, a) {
		t.Fatal("a: second admission allowed, want denial")
	}
	if !tryAdmitImmediateForTest(t, b) {
		t.Error("b: first admission denied, want allowed (independent state)")
	}
}

// TestSchedulerConcurrentAdmissions hammers one scheduler from many
// goroutines with a frozen clock: exactly the burst capacity may be
// admitted, and the race detector verifies the single-mutex locking.
func TestSchedulerConcurrentAdmissions(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(6000, 100, 0, clock)
	const goroutines = 200
	// Queue the requests across several identities so no identity cap
	// interferes; the frozen clock means only the burst capacity counts.
	raiseQueueBoundsForTest(t, s, goroutines+10, goroutines)
	for i := 0; i < goroutines; i++ {
		enqueueForTest(t, s, fmt.Sprintf("k%d", i%7), 1, 1)
	}
	var mu sync.Mutex
	allowed := 0
	var wg sync.WaitGroup
	for i := 0; i < goroutines; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, ok := admitOneForTest(t, s); ok {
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

// TestSchedulerDRRWeightedDistribution verifies review point 3: the
// deficit credit and the round-robin position persist across individual
// admission decisions, so a weight-5 identity and a weight-1 identity
// are served in exactly a 5:1 ratio over a full round cycle. If the
// state were reset per decision, the ratio would degenerate to 1:1.
func TestSchedulerDRRWeightedDistribution(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 200, 100)
	enqueueForTest(t, s, "heavy", 5, 50)
	enqueueForTest(t, s, "light", 1, 50)

	counts := map[string]int{}
	for i := 0; i < 60; i++ {
		identity, ok := admitOneForTest(t, s)
		if !ok {
			t.Fatalf("admission %d denied, want allowed (queue not empty)", i)
		}
		counts[identity]++
	}
	if counts["heavy"] != 50 || counts["light"] != 10 {
		t.Errorf("distribution = heavy:%d light:%d, want exactly 50:10 (weights 5:1 preserved across decisions)", counts["heavy"], counts["light"])
	}
}

// TestSchedulerDRRMaxConcurrent1 explicitly verifies review point 3 for
// max_concurrent: 1: even though slots only become available one at a
// time (each admission must be released before the next), the weighted
// distribution stays exact.
func TestSchedulerDRRMaxConcurrent1(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 1, clock)
	raiseQueueBoundsForTest(t, s, 200, 100)
	enqueueForTest(t, s, "heavy", 5, 50)
	enqueueForTest(t, s, "light", 1, 50)

	counts := map[string]int{}
	for i := 0; i < 60; i++ {
		s.mu.Lock()
		s.refillLocked()
		e, ok := s.admitOneLocked()
		if !ok {
			s.mu.Unlock()
			t.Fatalf("admission %d denied, want allowed", i)
		}
		identity := e.identity
		// The single slot is busy now: a second admission must be
		// blocked until it is released.
		if _, blocked := s.admitOneLocked(); blocked {
			s.mu.Unlock()
			t.Fatalf("admission %d: a second admission slipped through while the only slot was busy", i)
		}
		s.active-- // hand the slot back, as a finished upstream call would
		s.mu.Unlock()
		counts[identity]++
	}
	if counts["heavy"] != 50 || counts["light"] != 10 {
		t.Errorf("distribution with max_concurrent=1 = heavy:%d light:%d, want exactly 50:10", counts["heavy"], counts["light"])
	}
}

// TestSchedulerQueueProtection verifies review point 4 with custom
// bounds: one identity may occupy at most its share of the queue
// (identity cap), and the queue itself has a hard limit.
func TestSchedulerQueueProtection(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 1, clock)
	s.mu.Lock()
	s.queueLimit = 4
	s.identityCap = 3
	// Saturate the single slot so further requests must queue.
	if !s.canAdmitLocked() {
		s.mu.Unlock()
		t.Fatal("fresh scheduler must admit immediately")
	}
	s.admitImmediateLocked()

	// Identity A fills its cap of three queue places.
	for i := 0; i < 3; i++ {
		e := &queueEntry{identity: "a", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
		if !s.tryEnqueueLocked(e, 1, false) {
			s.mu.Unlock()
			t.Fatalf("A entry %d: rejected, want queued (under cap 3)", i)
		}
	}
	// A fourth A entry exceeds the identity cap.
	eA4 := &queueEntry{identity: "a", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if s.tryEnqueueLocked(eA4, 1, false) {
		s.mu.Unlock()
		t.Fatal("A entry 4: queued, want rejection (identity cap 3)")
	}
	// B gets one place (queue now full at 4 of 4).
	eB1 := &queueEntry{identity: "b", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if !s.tryEnqueueLocked(eB1, 1, false) {
		s.mu.Unlock()
		t.Fatal("B entry 1: rejected, want queued (queue has room)")
	}
	// B's second entry hits the hard queue limit even though B is under
	// its identity cap.
	eB2 := &queueEntry{identity: "b", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if s.tryEnqueueLocked(eB2, 1, false) {
		s.mu.Unlock()
		t.Fatal("B entry 2: queued, want rejection (queue limit 4)")
	}
	if s.queued != 4 || len(s.keys["a"].entries) != 3 || len(s.keys["b"].entries) != 1 {
		s.mu.Unlock()
		t.Errorf("queue state = queued:%d a:%d b:%d, want 4/3/1", s.queued, len(s.keys["a"].entries), len(s.keys["b"].entries))
	}
	s.mu.Unlock()
}

// TestSchedulerQueueProtectionDefaultBounds verifies the default queue
// bounds derived from the configuration: with the default queue size 32
// a single identity may occupy at most 16 places, so at least half of
// the queue always stays available for other identities.
func TestSchedulerQueueProtectionDefaultBounds(t *testing.T) {
	if defaultPoolQueueSize != 32 {
		t.Fatalf("defaultPoolQueueSize = %d, want 32", defaultPoolQueueSize)
	}
	if cap := poolIdentityQueueCap(defaultPoolQueueSize); cap != 16 {
		t.Fatalf("identity cap = %d, want 16", cap)
	}
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 1, clock)
	s.mu.Lock()
	s.admitImmediateLocked() // saturate the slot so requests queue
	s.mu.Unlock()

	// Identity A fills its cap of 16; the 17th is rejected.
	enqueueForTest(t, s, "a", 1, 16)
	eA := &queueEntry{identity: "a", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	s.mu.Lock()
	rejected := s.tryEnqueueLocked(eA, 1, false)
	s.mu.Unlock()
	if rejected {
		t.Fatal("A entry 17: queued, want rejection (identity cap 16)")
	}
	// Another identity still gets queue places while A occupies its cap.
	enqueueForTest(t, s, "b", 1, 16)
	s.mu.Lock()
	queued := s.queued
	s.mu.Unlock()
	if queued != 32 {
		t.Errorf("queue length = %d, want 32 (16 from A plus 16 from B)", queued)
	}
}

// TestSchedulerAcquireQueueBoundRejection verifies that acquire answers
// a rate-limit rejection (with a Retry-After value) once the identity
// cap is reached, without queueing the request.
func TestSchedulerAcquireQueueBoundRejection(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 1, clock)
	s.mu.Lock()
	s.queueLimit = 2
	s.identityCap = 1
	s.admitImmediateLocked() // saturate the slot
	s.mu.Unlock()

	// One request queues (identity cap 1), the second request from the
	// same identity is rejected synchronously.
	ctxA, cancelA := context.WithCancel(context.Background())
	defer cancelA()
	done := make(chan acquireResult, 1)
	go func() {
		done <- s.acquire(ctxA, "a", 1, false, netip.Addr{})
	}()
	spinUntilQueued(t, s, 1)

	res := s.acquire(context.Background(), "a", 1, false, netip.Addr{})
	if res.adm != nil {
		t.Fatal("second acquire returned an admission, want rejection (identity cap)")
	}
	if res.cancelled {
		t.Fatal("second acquire reported cancellation, want rejection")
	}
	if res.retryAfter < 1 {
		t.Errorf("retryAfter = %d, want a positive value", res.retryAfter)
	}

	cancelA()
	first := <-done
	if !first.cancelled {
		t.Errorf("queued acquire result = %+v, want cancelled", first)
	}
}

// TestSchedulerCancellationWhileQueued verifies that a request whose
// client disconnected before admission is removed from the queue without
// consuming capacity.
func TestSchedulerCancellationWhileQueued(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 1, clock)
	s.mu.Lock()
	s.admitImmediateLocked() // saturate the slot so acquire queues
	s.mu.Unlock()

	ctx, cancel := context.WithCancel(context.Background())
	cancel() // disconnected before the request even queues
	res := s.acquire(ctx, "a", 1, false, netip.Addr{})
	if !res.cancelled {
		t.Fatalf("acquire result = %+v, want cancelled", res)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.queued != 0 || len(s.keys) != 0 {
		t.Errorf("queue state = queued:%d identities:%d, want empty (cancelled entry removed)", s.queued, len(s.keys))
	}
	if s.active != 1 {
		t.Errorf("active = %d, want 1 (the cancelled request must not touch the slot)", s.active)
	}
}

// TestSchedulerCancellationAdmissionRace verifies review point 2 under
// the race detector: when the scheduler admits an entry at the same
// moment its client disconnects, the allocated slot is handed back
// exactly once — no slot is lost and none is double-freed.
func TestSchedulerCancellationAdmissionRace(t *testing.T) {
	for iter := 0; iter < 100; iter++ {
		s := newPoolScheduler(0, 0, 1, defaultPoolQueueSize, defaultPoolMaxWaitSeconds, time.Now)
		ctx, cancel := context.WithCancel(context.Background())

		// Hold the only slot so the request must queue.
		s.mu.Lock()
		hold := s.admitImmediateLocked()
		s.mu.Unlock()

		resultCh := make(chan acquireResult, 1)
		go func() {
			resultCh <- s.acquire(ctx, "a", 1, false, netip.Addr{})
		}()
		spinUntilQueued(t, s, 1)

		// Cancel and free the slot back to back: the select in acquire
		// races between the admission signal (the freed slot admits the
		// queued entry) and the cancellation.
		cancel()
		hold.release()

		res := <-resultCh
		if res.cancelled {
			// The cancellation branch released the admitted slot.
			hold.release()
		} else {
			if res.adm == nil {
				hold.release()
				t.Fatalf("iteration %d: result = %+v, want an admission", iter, res)
			}
			res.adm.release()
			res.adm.release() // releasing twice must be a no-op
			hold.release()
		}
		s.mu.Lock()
		active, queued := s.active, s.queued
		s.mu.Unlock()
		if active != 0 {
			t.Fatalf("iteration %d: active = %d, want 0 (lost slot or double free)", iter, active)
		}
		if queued != 0 {
			t.Fatalf("iteration %d: queue length = %d, want 0", iter, queued)
		}
		cancel()
	}
}

// TestSchedulerCancellationHammer verifies that a flood of concurrent
// acquisitions with cancellations always settles into a clean state: no
// leaked slots, no stuck queue entries, and the wake-up timer stopped.
func TestSchedulerCancellationHammer(t *testing.T) {
	s := newPoolScheduler(6000, 10, 2, defaultPoolQueueSize, defaultPoolMaxWaitSeconds, time.Now)
	const requests = 50
	results := make(chan acquireResult, requests)
	var cancels []context.CancelFunc
	var wg sync.WaitGroup
	for i := 0; i < requests; i++ {
		ctx, cancel := context.WithCancel(context.Background())
		cancels = append(cancels, cancel)
		wg.Add(1)
		go func() {
			defer wg.Done()
			results <- s.acquire(ctx, fmt.Sprintf("k%d", i%5), 1+i%10, false, netip.Addr{})
		}()
	}
	// Cancel everything while acquisitions are in flight; this mixes
	// pre-cancellation, queued cancellation and immediate admission.
	for _, cancel := range cancels {
		cancel()
	}
	wg.Wait()
	close(results)

	// Release every admission that was granted before the cancellation.
	for res := range results {
		if res.adm != nil {
			res.adm.release()
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.active != 0 {
		t.Errorf("active = %d after full cancellation, want 0 (leaked slot)", s.active)
	}
	if s.queued != 0 {
		t.Errorf("queue length = %d after full cancellation, want 0 (stuck entry)", s.queued)
	}
	if len(s.keys) != 0 {
		t.Errorf("identities still tracked = %d, want 0 (historical state)", len(s.keys))
	}
	if s.timer != nil {
		t.Error("wake-up timer still armed after the queue drained, want stopped")
	}
}

// TestWriteRateLimitError verifies the 429 response format: static JSON
// body, Content-Type and a whole-seconds Retry-After header.
func TestWriteRateLimitError(t *testing.T) {
	rec := httptest.NewRecorder()
	writeRateLimitError(rec, 3)
	resp := rec.Result()
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Errorf("status = %d, want 429", resp.StatusCode)
	}
	if ct := resp.Header.Get("Content-Type"); ct != "application/json" {
		t.Errorf("Content-Type = %q, want application/json", ct)
	}
	if ra := resp.Header.Get("Retry-After"); ra != "3" {
		t.Errorf("Retry-After = %q, want 3", ra)
	}
	body, _ := io.ReadAll(resp.Body)
	if string(body) != rateLimitErrorBody {
		t.Errorf("body = %q, want %q", body, rateLimitErrorBody)
	}
}
