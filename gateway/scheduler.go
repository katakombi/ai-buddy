package main

import (
	"context"
	"io"
	"math"
	"net/http"
	"net/netip"
	"strconv"
	"sync"
	"time"
)

// rateLimitErrorBody is the static JSON error body answered when a
// resource pool cannot admit a request (queue full, the identity's queue
// cap reached, or the maximum queue wait exceeded). Like the auth
// bodies it is a fixed string, so writing it cannot fail (R16 pattern).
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

// poolIdentityQueueCap derives the per-identity queue cap from the
// configured pool queue size: one identity may queue at most half of
// the queue (rounded up), so at least half of the queue always stays
// available for other identities (queue protection).
func poolIdentityQueueCap(queueSize int) int {
	return (queueSize + 1) / 2
}

// poolIPQueueCap derives the per-IP-group queue cap from the identity
// cap (R23): when fair sharing is enabled, one IP group may
// queue at most half of its identity's queue capacity (rounded up,
// minimum 1), so a single client address cannot occupy all admission
// slots of its key. With very small queue sizes no full reservation for
// further identities or IP groups is possible (the cap floors at 1).
func poolIPQueueCap(identityCap int) int {
	c := (identityCap + 1) / 2
	if c < 1 {
		c = 1
	}
	return c
}

// queueEntry is one waiting request. ch carries the admission signal,
// expired is closed when the maximum queue wait elapsed and shutdownCh
// is closed when the graceful shutdown released the waiter; all are
// buffered/one-shot so the scheduler's signals never block. queued,
// admitted and released are guarded by the scheduler mutex and make the
// admission/timeout/cancellation/shutdown outcomes mutually exclusive,
// so a slot is never lost and never double-freed.
type queueEntry struct {
	identity   string
	ipGroup    string
	ch         chan struct{}
	expired    chan struct{}
	shutdownCh chan struct{}
	timer      *time.Timer // one-shot wait timer; nil while not queued
	queued     bool
	admitted   bool
	released   bool
	// effWeight is the scheduling weight actually governing this entry:
	// the weight snapshotted by its identity's queue (R22/R33), which may
	// differ from the key's current weight after a hot reload.
	effWeight int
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
// an admission (adm != nil), a rate-limit rejection (retryAfter > 0:
// queue bound reached or maximum wait exceeded; timedOut tells the two
// apart), a shutdown rejection (the graceful shutdown began; answered
// with 503) or a cancellation because the client disconnected while
// queued.
type acquireResult struct {
	adm        *admission
	retryAfter int
	timedOut   bool
	shutdown   bool
	cancelled  bool
	// weight is the scheduling weight the scheduler actually used for
	// this request (R33): the identity queue's snapshotted weight when the
	// request queued, otherwise the weight it arrived with. The access log
	// reports this value, never the live key-snapshot weight, so a hot
	// reload cannot make the log disagree with the scheduling decision.
	weight int
}

// keyQueue holds every waiting request of one identity plus the
// scheduling parameters snapshotted when the queue was created
// (R22: weight and fair sharing stay constant until the queue
// drains; the next freshly created queue uses the then-current
// parameters). The deficit credit is discarded together with the queue
// once it drains (R19), so a reactivated identity starts without
// historical credit.
type keyQueue struct {
	weight    int
	fairShare bool
	deficit   int
	entries   []*queueEntry // FIFO order across the whole identity
	ipOrder   []string      // IP groups in first-seen order (fair sharing)
	ipPos     int           // round-robin position within ipOrder
	ipCount   map[string]int
}

// ipGroupFor normalizes a trusted client address into its fair sharing
// group: an IPv4 address stands for itself, an IPv6 address is
// aggregated to its /64 prefix. An invalid address forms the empty
// group (unit tests only; the gateway always resolves a valid address
// before scheduling).
func ipGroupFor(addr netip.Addr) string {
	if !addr.IsValid() {
		return ""
	}
	if addr.Is4() {
		return addr.String()
	}
	return netip.PrefixFrom(addr, 64).Masked().Addr().String()
}

// poolScheduler is the per-pool capacity engine. It owns — under a
// single mutex — the token state (continuous refill at
// requests_per_minute, capacity burst), the concurrency slots
// (max_concurrent) and the waiting queue, so token consumption, queue
// selection and slot allocation happen atomically together; there are
// no nested locks and no capacity check outside this type.
//
// Admission is hierarchical and weighted:
//
//   - Level 1 (identity/key): deficit round robin over the waiting
//     identities using the profile weight snapshotted at queue creation.
//     The deficit credit and the round-robin position persist across
//     individual admission decisions; without that persistence the
//     scheduler would degenerate into unweighted round robin when
//     tokens or slots only become available one at a time.
//   - Level 2 (client IP, only for identities whose profile enables
//     fair_share_per_ip): round robin between the waiting IP groups
//     (IPv4 individually, IPv6 aggregated to /64) with FIFO inside each
//     group. Additional IPs never raise the identity's total weight.
//
// The exact time until the next token becomes available is kept as a
// time.Duration and used to arm the wake-up timer; rounding to whole
// seconds happens only for the Retry-After header. The token timer is
// avoided while all processing slots are busy (a freed slot refreshes
// the token state and re-evaluates the waiters), and redundant timer
// restarts are suppressed.
//
// Every waiting request carries a one-shot wait timer bounded by the
// pool's max_wait_seconds; on expiry the entry is removed and answered
// with 429. If an admission races the expiry, the admission wins and
// the slot is handed back exactly once through the admission path
// (admitted/queued flags under the mutex), so no slot is lost and none
// is double-freed. The wait bound covers the queue only, never the
// upstream processing that follows.
//
// Identities and IP groups leave the scheduler as soon as their queue
// drains (R18): maps and rings never grow with historical identities.
//
// Scheduler state lives with the routes, so key store reloads never
// reset token, slot or queue state. The clock is injectable for
// deterministic tests.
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
	queueLimit     int  // hard upper bound of waiting requests; 0 disables queueing
	identityCap    int  // per-identity queue cap derived from queueLimit
	ipQueueCap     int  // per-IP-group queue cap when fair sharing is on (R23)
	maxWaitSeconds int  // maximum queue wait; answered 429 on expiry
	shutdown       bool // graceful shutdown began; new requests are rejected
	queued         int  // total number of waiting entries
	keys           map[string]*keyQueue
	order          []string // identities with a waiting queue, round-robin ring
	pos            int      // current round-robin position
	timer          *time.Timer
	timerFire      time.Time
	timerGen       uint64 // timer generation; stale callbacks are ignored (R25)
}

// newPoolScheduler creates a scheduler for one pool. ratePerMinute 0
// means an unlimited rate, maxConcurrent 0 unlimited concurrency; burst
// is the token capacity and the initial fill; queueSize 0 disables
// queueing entirely (saturated pools answer 429 immediately). Callers
// only create schedulers for pools that actually limit something (a
// pool with requests_per_minute 0 and max_concurrent 0 is unlimited and
// gets no scheduler).
func newPoolScheduler(ratePerMinute, burst, maxConcurrent, queueSize, maxWaitSeconds int, now func() time.Time) *poolScheduler {
	return &poolScheduler{
		now:            now,
		rate:           float64(ratePerMinute) / 60.0,
		burst:          burst,
		tokens:         float64(burst),
		lastTime:       now(),
		maxConcurrent:  maxConcurrent,
		queueLimit:     queueSize,
		identityCap:    poolIdentityQueueCap(queueSize),
		ipQueueCap:     poolIPQueueCap(poolIdentityQueueCap(queueSize)),
		maxWaitSeconds: maxWaitSeconds,
		keys:           make(map[string]*keyQueue),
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
// consumed and, when concurrency limited, one slot activated. The
// caller must guarantee an empty queue (R20).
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
// round robin over the identities with a waiting queue. When no queued
// identity can pay, one round of credit (each identity's snapshotted
// weight) is added first. The deficit counters and the round-robin
// position persist across calls and decisions.
func (s *poolScheduler) selectIdentityLocked() (string, bool) {
	if len(s.order) == 0 {
		return "", false
	}
	eligible := false
	for _, id := range s.order {
		if k := s.keys[id]; k != nil && len(k.entries) > 0 && k.deficit >= 1 {
			eligible = true
			break
		}
	}
	if !eligible {
		for _, id := range s.order {
			if k := s.keys[id]; k != nil && len(k.entries) > 0 {
				k.deficit += k.weight
			}
		}
	}
	n := len(s.order)
	for i := 0; i < n; i++ {
		idx := (s.pos + i) % n
		k := s.keys[s.order[idx]]
		if k != nil && len(k.entries) > 0 && k.deficit >= 1 {
			k.deficit--
			s.pos = (idx + 1) % n
			return s.order[idx], true
		}
	}
	return "", false // unreachable while at least one identity is queued and eligible
}

// popNextLocked removes and returns the next entry to serve for this
// identity: FIFO across the whole key when fair sharing is off,
// otherwise round robin between the waiting IP groups with FIFO inside
// each group.
func (k *keyQueue) popNextLocked() *queueEntry {
	if len(k.entries) == 0 {
		return nil
	}
	if !k.fairShare {
		e := k.entries[0]
		k.detachEntryLocked(e)
		return e
	}
	n := len(k.ipOrder)
	for i := 0; i < n; i++ {
		idx := (k.ipPos + i) % n
		ip := k.ipOrder[idx]
		if k.ipCount[ip] == 0 {
			continue
		}
		for _, e := range k.entries {
			if e.ipGroup == ip {
				k.ipPos = (idx + 1) % n
				k.detachEntryLocked(e)
				return e
			}
		}
	}
	// Unreachable while entries exist and every entry belongs to a
	// tracked group; kept as a safety net.
	e := k.entries[0]
	k.detachEntryLocked(e)
	return e
}

// detachEntryLocked is the single queue-removal primitive (R26): it
// takes e out of the entry slice, clears the reference in the backing
// array so no detached entry stays reachable, and updates the IP-group
// bookkeeping. The caller owns the scheduler-level bookkeeping (queued
// counter, wait timer, identity removal).
func (k *keyQueue) detachEntryLocked(e *queueEntry) {
	for j, q := range k.entries {
		if q == e {
			k.entries[j] = nil
			k.entries = append(k.entries[:j], k.entries[j+1:]...)
			break
		}
	}
	e.queued = false
	if k.fairShare {
		k.ipCount[e.ipGroup]--
		if k.ipCount[e.ipGroup] == 0 {
			k.dropIPGroupLocked(e.ipGroup)
		}
	}
}

// dropIPGroupLocked removes a drained IP group completely from the
// round-robin ring and the counter map and keeps the position
// consistent (R18/R24): no historical IP entry survives in ipOrder or
// ipCount.
func (k *keyQueue) dropIPGroupLocked(ip string) {
	delete(k.ipCount, ip)
	for idx, cur := range k.ipOrder {
		if cur == ip {
			// Clear the reference in the backing array (R26 pattern).
			k.ipOrder[idx] = ""
			k.ipOrder = append(k.ipOrder[:idx], k.ipOrder[idx+1:]...)
			if k.ipPos > idx {
				k.ipPos--
			}
			if k.ipPos >= len(k.ipOrder) {
				k.ipPos = 0
			}
			return
		}
	}
}

// admitOneLocked admits exactly one waiting request when capacity allows
// it, and returns the entry that was served. It is the single admission
// primitive; admitLoopLocked applies it until no more requests fit.
func (s *poolScheduler) admitOneLocked() (*queueEntry, bool) {
	if s.queued == 0 {
		return nil, false
	}
	if !s.canAdmitLocked() {
		return nil, false
	}
	identity, ok := s.selectIdentityLocked()
	if !ok {
		return nil, false
	}
	k := s.keys[identity]
	e := k.popNextLocked()
	if e == nil {
		return nil, false
	}
	s.queued--
	if s.rate > 0 {
		s.tokens--
	}
	if s.maxConcurrent > 0 {
		s.active++
	}
	if e.timer != nil {
		e.timer.Stop()
		e.timer = nil
	}
	e.admitted = true
	e.ch <- struct{}{}
	// R18/R19: an emptied identity leaves no state behind, so its
	// deficit credit is discarded and a reactivated identity starts a
	// fresh queue.
	if len(k.entries) == 0 {
		s.removeIdentityLocked(identity)
	}
	return e, true
}

// admitLoopLocked admits waiting requests until no more fit, then
// refreshes the token wake-up timer.
func (s *poolScheduler) admitLoopLocked() {
	// R21: refresh the token state before re-evaluating waiters, so a
	// freed slot admits as soon as an accrued token allows it.
	s.refillLocked()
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

// removeIdentityLocked drops an identity whose queue just drained and
// keeps the round-robin position consistent (R18).
func (s *poolScheduler) removeIdentityLocked(identity string) {
	delete(s.keys, identity)
	for i, id := range s.order {
		if id == identity {
			s.order = append(s.order[:i], s.order[i+1:]...)
			if s.pos > i {
				s.pos--
			}
			if s.pos >= len(s.order) {
				s.pos = 0
			}
			return
		}
	}
}

// removeEntryLocked takes a still-waiting entry out of the queue and
// stops its wait timer. It is a no-op when the entry already left the
// queue (for example through the wait timeout), which keeps the
// timeout/cancellation/shutdown races harmless.
func (s *poolScheduler) removeEntryLocked(e *queueEntry) {
	if !e.queued {
		return
	}
	e.queued = false
	s.queued--
	if e.timer != nil {
		e.timer.Stop()
		e.timer = nil
	}
	k := s.keys[e.identity]
	if k == nil {
		return
	}
	k.detachEntryLocked(e)
	if len(k.entries) == 0 {
		s.removeIdentityLocked(e.identity)
	}
}

// armTimerLocked (re)arms the one-shot wake-up for the next token when
// waiters exist and the token state is the bottleneck. The timer is
// avoided while all processing slots are busy (R21): a freed slot
// refreshes the token state and re-evaluates the waiters instead.
// Redundant restarts are suppressed: an existing wake-up that fires no
// later than the newly computed moment is kept. Every (re)arm bumps the
// timer generation, so a callback of a replaced timer is ignored (R25).
func (s *poolScheduler) armTimerLocked() {
	need := s.queued > 0 && s.rate > 0 && s.tokens < 1 &&
		!(s.maxConcurrent > 0 && s.active >= s.maxConcurrent)
	if !need {
		if s.timer != nil {
			s.timer.Stop()
			s.timer = nil
			// Invalidate any in-flight callback of the stopped timer.
			s.timerGen++
		}
		s.timerFire = time.Time{}
		return
	}
	wait := s.tokenWaitLocked()
	fire := s.now().Add(wait)
	if s.timer != nil && !s.timerFire.After(fire) {
		return
	}
	if s.timer != nil {
		s.timer.Stop()
	}
	s.timerFire = fire
	s.timerGen++
	gen := s.timerGen
	s.timer = time.AfterFunc(wait, func() { s.onTokenTimer(gen) })
}

// onTokenTimer wakes the scheduler when the next token became available.
// A callback of a timer that has since been replaced or stopped is
// ignored via its generation (R25), so an old callback can never
// overwrite the state of a newer timer.
func (s *poolScheduler) onTokenTimer(gen uint64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if gen != s.timerGen {
		return
	}
	// This timer has fired; armTimerLocked inside the admission loop
	// decides whether a new wake-up is needed.
	s.timer = nil
	s.admitLoopLocked()
}

// onEntryTimeout removes a waiting request whose maximum queue wait
// elapsed and signals its acquire. When the scheduler admitted the entry
// at the same moment, the admission wins: the callback is a no-op and
// the slot is handed back through the admission path exactly once. After
// the removal the token wake-up is re-evaluated (R25): when the last
// waiter left, the timer is stopped instead of waking up for nobody.
func (s *poolScheduler) onEntryTimeout(e *queueEntry) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e.admitted || !e.queued {
		return
	}
	s.removeEntryLocked(e)
	s.armTimerLocked()
	close(e.expired)
}

// snapshot returns the current capacity state of the pool for
// observability logging: running requests holding a slot, waiting
// requests and waiting key identities. It takes the scheduler mutex
// only for the counter read; logging itself happens outside.
func (s *poolScheduler) snapshot() (running, waiting, identities int) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.active, s.queued, len(s.keys)
}

// drainForShutdown releases every waiting request with HTTP 503 and
// stops all timers. Admitted requests keep their slots and
// finish normally; their release path is unchanged, so no slot is lost
// or double-freed. It is idempotent and safe under concurrent use.
func (s *poolScheduler) drainForShutdown() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.shutdown = true
	if s.timer != nil {
		s.timer.Stop()
		s.timer = nil
		s.timerGen++
	}
	for _, k := range s.keys {
		for _, e := range k.entries {
			if e.timer != nil {
				e.timer.Stop()
				e.timer = nil
			}
			e.queued = false
			close(e.shutdownCh)
		}
	}
	s.keys = make(map[string]*keyQueue)
	s.order = nil
	s.pos = 0
	s.queued = 0
}

// tryEnqueueLocked adds a waiting entry when the queue limit and the
// identity cap allow it; the caller must hold the mutex. weight and
// fairShare are the request's current scheduling parameters: they are
// snapshotted when the identity's queue is created and stay constant
// until that queue drains (R22). It reports whether the entry was
// queued.
func (s *poolScheduler) tryEnqueueLocked(e *queueEntry, weight int, fairShare bool) bool {
	if s.queued >= s.queueLimit {
		return false
	}
	k := s.keys[e.identity]
	queuedFor := 0
	if k != nil {
		queuedFor = len(k.entries)
	}
	if queuedFor >= s.identityCap {
		return false
	}
	// R23: with fair sharing enabled, one IP group may occupy at most
	// half of its identity's queue capacity, so a single client address
	// cannot take all admission slots of its key.
	if k != nil && k.fairShare && k.ipCount[e.ipGroup] >= s.ipQueueCap {
		return false
	}
	if k == nil {
		k = &keyQueue{weight: weight, fairShare: fairShare, ipCount: make(map[string]int)}
		s.keys[e.identity] = k
		s.order = append(s.order, e.identity)
	}
	if k.fairShare {
		if k.ipCount[e.ipGroup] == 0 {
			k.ipOrder = append(k.ipOrder, e.ipGroup)
		}
		k.ipCount[e.ipGroup]++
	}
	k.entries = append(k.entries, e)
	s.queued++
	e.queued = true
	// The entry is governed by its identity queue's snapshotted weight
	// (R22), which tryEnqueueLocked fixed when the queue was created; a
	// later hot reload of the key does not change it until the queue
	// drains (R33).
	e.effWeight = k.weight
	return true
}

// acquire tries to admit the request. Immediate admission happens only
// while the queue is empty (R20: once requests are waiting, every
// admission goes through the scheduler, so a new request can never jump
// the queue); otherwise the request waits in the pool's bounded queue
// until admitted, its context is cancelled, the maximum wait elapsed or
// a queue bound is reached. The request context must be the inbound
// request context so a client disconnect is observed exactly here.
func (s *poolScheduler) acquire(ctx context.Context, identity string, weight int, fairShare bool, ip netip.Addr) acquireResult {
	s.mu.Lock()
	if s.shutdown {
		// The graceful shutdown began; no new request is admitted.
		s.mu.Unlock()
		return acquireResult{shutdown: true}
	}
	s.refillLocked()
	if s.queued == 0 && s.canAdmitLocked() {
		adm := s.admitImmediateLocked()
		s.mu.Unlock()
		// No queue was involved, so the request's own weight is the one
		// the scheduler used.
		return acquireResult{adm: adm, weight: weight}
	}
	// The queue bounds are checked exactly once, inside tryEnqueueLocked.
	e := &queueEntry{
		identity:   identity,
		ipGroup:    ipGroupFor(ip),
		ch:         make(chan struct{}, 1),
		expired:    make(chan struct{}),
		shutdownCh: make(chan struct{}),
	}
	if !s.tryEnqueueLocked(e, weight, fairShare) {
		retryAfter := s.retryAfterLocked()
		s.mu.Unlock()
		// Rejected before queueing, so the request's own weight applies.
		return acquireResult{retryAfter: retryAfter, weight: weight}
	}
	// Capture the effective (queue-snapshotted) weight while holding the
	// mutex; it is reported with every outcome of this admission attempt.
	effWeight := e.effWeight
	// One-shot wait timer per entry; there is no periodic cleanup
	// worker. The bound covers the queue only, never the upstream
	// processing that follows.
	if s.maxWaitSeconds > 0 {
		e.timer = time.AfterFunc(time.Duration(s.maxWaitSeconds)*time.Second, func() {
			s.onEntryTimeout(e)
		})
	}
	// Capacity may have become available since the last decision (for
	// example through a lazy token refill); re-run the scheduler so
	// waiters are admitted in queue order instead of stalling.
	s.admitLoopLocked()
	s.mu.Unlock()

	select {
	case <-e.ch:
		// Admitted: capacity (token and slot) is already allocated.
		return acquireResult{adm: &admission{s: s, entry: e}, weight: effWeight}
	case <-e.expired:
		// The maximum wait elapsed. The timer callback removed the
		// entry only when it was not admitted; if an admission won the
		// race the slot must still be used or released exactly once.
		s.mu.Lock()
		admitted := e.admitted
		s.mu.Unlock()
		if admitted {
			return acquireResult{adm: &admission{s: s, entry: e}, weight: effWeight}
		}
		return acquireResult{retryAfter: s.maxWaitSeconds, timedOut: true, weight: effWeight}
	case <-e.shutdownCh:
		// The graceful shutdown released this waiter; drainForShutdown
		// already removed it from the queue under the mutex.
		return acquireResult{shutdown: true, weight: effWeight}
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
		return acquireResult{cancelled: true, weight: effWeight}
	}
}
