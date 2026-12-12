package main

import (
	"context"
	"io"
	"math"
	"net/http"
	"strconv"
	"sync"
	"time"
)

// rateLimitErrorBody is the static JSON error body answered when a
// resource pool cannot admit a request (queue full or the identity's
// queue cap reached). Like the auth bodies it is a fixed string, so
// writing it cannot fail (R16 pattern).
const rateLimitErrorBody = `{"error":{"message":"rate limit exceeded","type":"rate_limit_error","code":"rate_limit_exceeded"}}`

// writeRateLimitError answers HTTP 429 with the static JSON error body
// and a Retry-After header holding whole seconds. Rate-limited requests
// never reach the upstream.
func writeRateLimitError(w http.ResponseWriter, retryAfter int) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Retry-After", strconv.Itoa(retryAfter))
	w.WriteHeader(http.StatusTooManyRequests)
	io.WriteString(w, rateLimitErrorBody)
}

// Queue bounds for every pool scheduler. The queue limit is the hard
// upper bound of waiting requests per pool; the identity cap keeps a
// single key from occupying the whole queue: one identity may queue at
// most ceil(queueLimit/2) requests, so at least half of the queue always
// stays available for other identities. Requests beyond either bound are
// rejected immediately with HTTP 429. The bounds are fixed constants to
// keep the protection simple and bounded (no quota engine).
const (
	poolQueueLimit = 64
)

func poolIdentityQueueCap(limit int) int {
	return (limit + 1) / 2
}

// queueEntry is one waiting request. admitted and released are guarded
// by the scheduler mutex; ch is buffered with capacity one so the
// scheduler's admission signal never blocks.
type queueEntry struct {
	identity string
	weight   int // profile weight of the identity at enqueue time
	ch       chan struct{}
	admitted bool
	released bool
}

// admission is a granted capacity slot. It must be released exactly
// once, after the upstream call finished or the request was abandoned.
type admission struct {
	s        *poolScheduler
	entry    *queueEntry // nil for an immediately admitted request
	released bool
}

// release hands the capacity back and lets the scheduler admit the next
// waiting request. Releasing twice is a no-op.
func (a *admission) release() {
	s := a.s
	s.mu.Lock()
	defer s.mu.Unlock()
	if a.released {
		return
	}
	a.released = true
	if a.entry != nil {
		s.releaseEntryLocked(a.entry)
	} else if s.maxConcurrent > 0 {
		s.active--
	}
	s.admitLoopLocked()
}

// acquireResult is the outcome of a scheduler admission attempt: either
// an admission (adm != nil), a rate-limit rejection (retryAfter > 0) or
// a cancellation because the client disconnected while queued.
type acquireResult struct {
	adm        *admission
	retryAfter int
	cancelled  bool
}

// poolScheduler is the per-pool capacity engine. It owns — under a
// single mutex — the token state (continuous refill at
// requests_per_minute, capacity burst), the concurrency slots
// (max_concurrent) and the waiting queue, so token consumption, queue
// selection and slot allocation happen atomically together; there are
// no nested locks and no capacity check outside this type.
//
// Admission uses deficit round robin over the waiting identities: every
// identity accumulates deficit credit equal to its profile weight per
// round, an admission costs one credit, and the round-robin position and
// the remaining deficit persist across individual admission decisions.
// Without that persistence the scheduler would degenerate into unweighted
// round robin when tokens or slots only become available one at a time.
//
// The exact time until the next token becomes available is kept as a
// time.Duration and used to arm the wake-up timer; rounding up to whole
// seconds happens only for the Retry-After header. When waiters exist
// and tokens are the bottleneck, a one-shot timer wakes the scheduler at
// that exact moment; slot-driven capacity needs no timer because every
// release admits the next waiter.
//
// Cancellation is race-free: an entry that is admitted at the same moment
// its client disconnects is released exactly once (admitted/released
// flags under the mutex), so no slot is lost and none is double-freed.
//
// Scheduler state lives with the routes, so key store reloads never reset
// token, slot or queue state. The clock is injectable for deterministic
// tests.
type poolScheduler struct {
	mu    sync.Mutex
	now   func() time.Time
	rate  float64 // tokens per second (requests_per_minute / 60); 0 = unlimited
	burst int
	// Token state (guarded by mu).
	tokens   float64
	lastTime time.Time
	// Slot state (guarded by mu).
	maxConcurrent int // 0 = unlimited
	active        int
	// Queue state (guarded by mu).
	queueLimit  int
	identityCap int
	queue       []*queueEntry
	count       map[string]int // queued requests per identity
	order       []string       // identities ever queued, round-robin ring
	pos         int            // current round-robin position
	deficits    map[string]int // DRR deficit credit per identity
	weights     map[string]int // latest profile weight per identity
	timer       *time.Timer    // wake-up when the next token arrives
}

// newPoolScheduler creates a scheduler for one pool. ratePerMinute 0
// means an unlimited rate, maxConcurrent 0 unlimited concurrency; burst
// is the token capacity and the initial fill. Callers only create
// schedulers for pools that actually limit something (a pool with
// requests_per_minute 0 and max_concurrent 0 is unlimited and gets no
// scheduler).
func newPoolScheduler(ratePerMinute, burst, maxConcurrent int, now func() time.Time) *poolScheduler {
	return &poolScheduler{
		now:           now,
		rate:          float64(ratePerMinute) / 60.0,
		burst:         burst,
		tokens:        float64(burst),
		lastTime:      now(),
		maxConcurrent: maxConcurrent,
		queueLimit:    poolQueueLimit,
		identityCap:   poolIdentityQueueCap(poolQueueLimit),
		count:         make(map[string]int),
		deficits:      make(map[string]int),
		weights:       make(map[string]int),
	}
}

// refillLocked accrues tokens for the elapsed time, capped at burst.
func (s *poolScheduler) refillLocked() {
	if s.rate <= 0 {
		return
	}
	now := s.now()
	if elapsed := now.Sub(s.lastTime); elapsed > 0 {
		s.tokens += elapsed.Seconds() * s.rate
		if s.tokens > float64(s.burst) {
			s.tokens = float64(s.burst)
		}
		s.lastTime = now
	}
}

// canAdmitLocked reports whether capacity is available right now: a
// token (when rate limited) and a slot (when concurrency limited).
func (s *poolScheduler) canAdmitLocked() bool {
	if s.rate > 0 && s.tokens < 1 {
		return false
	}
	if s.maxConcurrent > 0 && s.active >= s.maxConcurrent {
		return false
	}
	return true
}

// admitImmediateLocked grants capacity without queueing: one token is
// consumed and, when concurrency limited, one slot activated.
func (s *poolScheduler) admitImmediateLocked() *admission {
	if s.rate > 0 {
		s.tokens--
	}
	if s.maxConcurrent > 0 {
		s.active++
	}
	return &admission{s: s}
}

// tokenWaitLocked returns the exact duration until one whole token is
// available. It is deliberately not rounded: only the Retry-After header
// rounds up to whole seconds.
func (s *poolScheduler) tokenWaitLocked() time.Duration {
	if s.rate <= 0 {
		return 0
	}
	need := 1 - s.tokens
	if need <= 0 {
		return 0
	}
	return time.Duration(need / s.rate * float64(time.Second))
}

// retryAfterLocked returns whole seconds for the Retry-After header:
// the rounded-up exact token wait when the rate limit is the bottleneck,
// otherwise one second (slot-driven capacity frees unpredictably).
func (s *poolScheduler) retryAfterLocked() int {
	if s.rate > 0 && s.tokens < 1 {
		seconds := int(math.Ceil(s.tokenWaitLocked().Seconds()))
		if seconds < 1 {
			seconds = 1
		}
		return seconds
	}
	return 1
}

// selectIdentityLocked picks the identity to admit next via deficit
// round robin. When no queued identity can pay, one round of credit
// (each identity's profile weight) is added first. The deficit counters
// and the round-robin position persist across calls and decisions.
func (s *poolScheduler) selectIdentityLocked() (string, bool) {
	queued := 0
	eligible := false
	for _, id := range s.order {
		if s.count[id] > 0 {
			queued++
			if s.deficits[id] >= 1 {
				eligible = true
			}
		}
	}
	if queued == 0 {
		return "", false
	}
	if !eligible {
		for _, id := range s.order {
			if s.count[id] > 0 {
				s.deficits[id] += s.weights[id]
			}
		}
	}
	n := len(s.order)
	for i := 0; i < n; i++ {
		idx := (s.pos + i) % n
		id := s.order[idx]
		if s.count[id] > 0 && s.deficits[id] >= 1 {
			s.deficits[id]--
			s.pos = (idx + 1) % n
			return id, true
		}
	}
	return "", false // unreachable while at least one identity is queued and eligible
}

// popOldestLocked removes and returns the oldest entry of an identity.
func (s *poolScheduler) popOldestLocked(identity string) *queueEntry {
	for i, e := range s.queue {
		if e.identity == identity {
			s.queue = append(s.queue[:i], s.queue[i+1:]...)
			s.count[identity]--
			return e
		}
	}
	return nil
}

// admitOneLocked admits exactly one waiting request when capacity allows
// it, and returns the identity that was served. It is the single
// admission primitive; admitLoopLocked applies it until no more
// requests fit.
func (s *poolScheduler) admitOneLocked() (string, bool) {
	if len(s.queue) == 0 {
		return "", false
	}
	if !s.canAdmitLocked() {
		return "", false
	}
	identity, ok := s.selectIdentityLocked()
	if !ok {
		return "", false
	}
	e := s.popOldestLocked(identity)
	if e == nil {
		return "", false
	}
	if s.rate > 0 {
		s.tokens--
	}
	if s.maxConcurrent > 0 {
		s.active++
	}
	e.admitted = true
	e.ch <- struct{}{}
	return identity, true
}

// admitLoopLocked admits waiting requests until no more fit, then
// refreshes the token wake-up timer.
func (s *poolScheduler) admitLoopLocked() {
	for {
		if _, ok := s.admitOneLocked(); !ok {
			break
		}
	}
	s.armTimerLocked()
}

// releaseEntryLocked hands one admitted entry's slot back exactly once.
func (s *poolScheduler) releaseEntryLocked(e *queueEntry) {
	if e.released {
		return
	}
	e.released = true
	if s.maxConcurrent > 0 {
		s.active--
	}
}

// removeEntryLocked takes a still-waiting entry out of the queue.
func (s *poolScheduler) removeEntryLocked(e *queueEntry) {
	for i, q := range s.queue {
		if q == e {
			s.queue = append(s.queue[:i], s.queue[i+1:]...)
			s.count[e.identity]--
			return
		}
	}
}

// armTimerLocked (re)arms the one-shot wake-up for the next token when
// waiters exist and the token state is the bottleneck. Slot-driven
// bottlenecks need no timer: every release admits the next waiter.
func (s *poolScheduler) armTimerLocked() {
	if s.timer != nil {
		s.timer.Stop()
		s.timer = nil
	}
	if len(s.queue) == 0 || s.rate <= 0 || s.tokens >= 1 {
		return
	}
	wait := s.tokenWaitLocked()
	s.timer = time.AfterFunc(wait, s.onTokenTimer)
}

// onTokenTimer wakes the scheduler when the next token became available.
func (s *poolScheduler) onTokenTimer() {
	s.mu.Lock()
	s.refillLocked()
	s.admitLoopLocked()
	s.mu.Unlock()
}

// tryEnqueueLocked adds a waiting entry when both queue bounds allow it;
// the caller must hold the mutex. It reports whether the entry was
// queued.
func (s *poolScheduler) tryEnqueueLocked(e *queueEntry) bool {
	if s.count[e.identity] >= s.identityCap {
		return false
	}
	if len(s.queue) >= s.queueLimit {
		return false
	}
	s.queue = append(s.queue, e)
	s.count[e.identity]++
	s.weights[e.identity] = e.weight
	if !s.inOrder(e.identity) {
		s.order = append(s.order, e.identity)
	}
	return true
}

// inOrder reports whether an identity is already in the round-robin ring.
func (s *poolScheduler) inOrder(identity string) bool {
	for _, id := range s.order {
		if id == identity {
			return true
		}
	}
	return false
}

// acquire tries to admit the request. When capacity is available the
// request is admitted immediately; otherwise it waits in the pool's
// queue until admitted, its context is cancelled, or a queue bound is
// reached. The request context must be the inbound request context so a
// client disconnect is observed exactly here.
func (s *poolScheduler) acquire(ctx context.Context, identity string, weight int) acquireResult {
	s.mu.Lock()
	s.refillLocked()
	if s.canAdmitLocked() {
		adm := s.admitImmediateLocked()
		s.mu.Unlock()
		return acquireResult{adm: adm}
	}
	// The queue bounds are checked exactly once, inside tryEnqueueLocked.
	e := &queueEntry{identity: identity, ch: make(chan struct{}, 1), weight: weight}
	if !s.tryEnqueueLocked(e) {
		retryAfter := s.retryAfterLocked()
		s.mu.Unlock()
		return acquireResult{retryAfter: retryAfter}
	}
	s.armTimerLocked()
	s.mu.Unlock()

	select {
	case <-e.ch:
		// Admitted: capacity (token and slot) is already allocated.
		return acquireResult{adm: &admission{s: s, entry: e}}
	case <-ctx.Done():
		// The client disconnected. If the scheduler admitted this entry
		// at the same moment, its slot must be handed back exactly once;
		// otherwise the entry is simply removed from the queue.
		s.mu.Lock()
		if e.admitted {
			s.releaseEntryLocked(e)
			s.admitLoopLocked()
		} else {
			s.removeEntryLocked(e)
		}
		s.armTimerLocked()
		s.mu.Unlock()
		return acquireResult{cancelled: true}
	}
}
