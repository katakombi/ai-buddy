package main

import (
	"context"
	"fmt"
	"net/netip"
	"testing"
	"time"
)

// TestIPGroupNormalization verifies the fair sharing group normalization:
// an IPv4 address stands for itself, an IPv6 address is aggregated to its
// /64 prefix, and an invalid address forms the empty group.
func TestIPGroupNormalization(t *testing.T) {
	cases := []struct {
		addr string
		want string
	}{
		{"", ""},
		{"192.0.2.5", "192.0.2.5"},
		{"203.0.113.1", "203.0.113.1"},
		{"2001:db8::1", "2001:db8::"},
		{"2001:db8::ffff:ffff:ffff:ffff", "2001:db8::"},
		{"2001:db8:0:1::5", "2001:db8:0:1::"},
		{"fe80::1", "fe80::"},
	}
	for _, tc := range cases {
		var addr netip.Addr
		if tc.addr != "" {
			addr = netip.MustParseAddr(tc.addr)
		}
		if got := ipGroupFor(addr); got != tc.want {
			t.Errorf("ipGroupFor(%q) = %q, want %q", tc.addr, got, tc.want)
		}
	}
}

// TestHierarchicalFairSharing verifies the two scheduling levels: the
// deficit round robin distributes between the keys by their profile
// weight (2:1), and within each key the round robin distributes between
// the waiting IP groups (FIFO inside each group). Additional IPs never
// raise the key's total weight — the 2:1 key ratio holds even though
// both keys carry two IP groups.
func TestHierarchicalFairSharing(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)
	// Key A (weight 2) with two IP groups, key B (weight 1) with two.
	enqueueIPForTest(t, s, "a", "10.0.0.1", 2, true, 4)
	enqueueIPForTest(t, s, "a", "10.0.0.2", 2, true, 4)
	enqueueIPForTest(t, s, "b", "10.0.1.1", 1, true, 2)
	enqueueIPForTest(t, s, "b", "10.0.1.2", 1, true, 2)

	keyCounts := map[string]int{}
	ipCounts := map[string]int{}
	for i := 0; i < 12; i++ {
		identity, ip, ok := admitOneEntryForTest(t, s)
		if !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
		keyCounts[identity]++
		ipCounts[identity+"/"+ip]++
	}
	if keyCounts["a"] != 8 || keyCounts["b"] != 4 {
		t.Errorf("key distribution = a:%d b:%d, want exactly 8:4 (weights 2:1)", keyCounts["a"], keyCounts["b"])
	}
	wantIPs := map[string]int{
		"a/10.0.0.1": 4, "a/10.0.0.2": 4,
		"b/10.0.1.1": 2, "b/10.0.1.2": 2,
	}
	for k, want := range wantIPs {
		if ipCounts[k] != want {
			t.Errorf("IP distribution %s = %d, want %d (round robin between IP groups)", k, ipCounts[k], want)
		}
	}
}

// TestIPFairShareAdditionalIPsDoNotBoostWeight verifies that a key with
// many client IPs keeps its relative weight: two weight-1 keys receive
// equally many admissions even though one of them spreads its requests
// over three IP groups.
func TestIPFairShareAdditionalIPsDoNotBoostWeight(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)
	enqueueIPForTest(t, s, "solo", "10.0.0.1", 1, true, 3)
	enqueueIPForTest(t, s, "multi", "10.0.1.1", 1, true, 1)
	enqueueIPForTest(t, s, "multi", "10.0.1.2", 1, true, 1)
	enqueueIPForTest(t, s, "multi", "10.0.1.3", 1, true, 1)

	keyCounts := map[string]int{}
	for i := 0; i < 6; i++ {
		identity, _, ok := admitOneEntryForTest(t, s)
		if !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
		keyCounts[identity]++
	}
	if keyCounts["solo"] != 3 || keyCounts["multi"] != 3 {
		t.Errorf("key distribution = solo:%d multi:%d, want 3:3 (extra IPs must not raise the weight)", keyCounts["solo"], keyCounts["multi"])
	}
}

// TestIPFairSharePreventsMonopoly verifies that a single IP cannot
// occupy all admission opportunities of its key: although the large IP
// group holds far more waiting requests, the small group is served in
// every second round.
func TestIPFairSharePreventsMonopoly(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)
	enqueueIPForTest(t, s, "k", "10.0.0.1", 1, true, 10) // large group
	enqueueIPForTest(t, s, "k", "10.0.0.2", 1, true, 2)  // small group

	var order []string
	for i := 0; i < 6; i++ {
		_, ip, ok := admitOneEntryForTest(t, s)
		if !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
		order = append(order, ip)
	}
	// The small group has only two entries: it is served in every second
	// admission until exhausted, then the large group continues alone.
	want := []string{"10.0.0.1", "10.0.0.2", "10.0.0.1", "10.0.0.2", "10.0.0.1", "10.0.0.1"}
	for i := range want {
		if order[i] != want[i] {
			t.Fatalf("admission order = %v, want the IP groups to alternate while both have entries: %v", order, want)
		}
	}
}

// TestIPFairShareIPv6Aggregation verifies that IPv6 addresses are
// aggregated to their /64 prefix: two addresses inside the same /64
// form one waiting group, while addresses inside different /64 prefixes
// form separate groups that alternate round robin.
func TestIPFairShareIPv6Aggregation(t *testing.T) {
	clock := newFakeClock()

	// Both addresses must normalize to the same /64 group.
	g1 := ipGroupFor(netip.MustParseAddr("2001:db8::1"))
	g2 := ipGroupFor(netip.MustParseAddr("2001:db8::2"))
	if g1 != g2 || g1 != "2001:db8::" {
		t.Fatalf("groups = %q and %q, want both %q (same /64)", g1, g2, "2001:db8::")
	}

	// Same /64: one group in the queue.
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)
	enqueueIPForTest(t, s, "k", g1, 1, true, 2)
	enqueueIPForTest(t, s, "k", g2, 1, true, 1)
	s.mu.Lock()
	k := s.keys["k"]
	if len(k.ipOrder) != 1 {
		got := append([]string(nil), k.ipOrder...)
		s.mu.Unlock()
		t.Fatalf("ip groups = %v, want 1 (both addresses share the /64)", got)
	}
	s.mu.Unlock()

	// Different /64 prefixes: separate groups, alternating order.
	ha := ipGroupFor(netip.MustParseAddr("2001:db8:0:1::5"))
	hb := ipGroupFor(netip.MustParseAddr("2001:db8:0:2::5"))
	if ha != "2001:db8:0:1::" || hb != "2001:db8:0:2::" || ha == hb {
		t.Fatalf("groups = %q and %q, want distinct /64 groups", ha, hb)
	}
	s2 := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s2, 100, 50)
	enqueueIPForTest(t, s2, "k", ha, 1, true, 2)
	enqueueIPForTest(t, s2, "k", hb, 1, true, 2)
	s2.mu.Lock()
	k2 := s2.keys["k"]
	if len(k2.ipOrder) != 2 {
		s2.mu.Unlock()
		t.Fatalf("ip groups = %d, want 2 (different /64 prefixes)", len(k2.ipOrder))
	}
	s2.mu.Unlock()
	var order []string
	for i := 0; i < 4; i++ {
		_, ip, ok := admitOneEntryForTest(t, s2)
		if !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
		order = append(order, ip)
	}
	if order[0] != order[2] || order[1] != order[3] || order[0] == order[1] {
		t.Errorf("admission order = %v, want the two /64 groups to alternate", order)
	}
}

// TestIPGroupRemovedOnDrain verifies R18 at the IP level: an IP group
// leaves the scheduler as soon as its waiting requests are gone, and the
// round-robin position stays consistent.
func TestIPGroupRemovedOnDrain(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)
	enqueueIPForTest(t, s, "k", "10.0.0.1", 1, true, 1)
	enqueueIPForTest(t, s, "k", "10.0.0.2", 1, true, 1)

	s.mu.Lock()
	k := s.keys["k"]
	if len(k.ipOrder) != 2 {
		s.mu.Unlock()
		t.Fatalf("ip groups = %d, want 2", len(k.ipOrder))
	}
	s.mu.Unlock()

	// Serve the first group; it must disappear from the ring immediately.
	if _, ip, ok := admitOneEntryForTest(t, s); !ok {
		t.Fatal("first admission denied, want allowed")
	} else if ip != "10.0.0.1" {
		t.Fatalf("first admission served %s, want 10.0.0.1", ip)
	}
	s.mu.Lock()
	if len(k.ipOrder) != 1 || k.ipOrder[0] != "10.0.0.2" {
		s.mu.Unlock()
		t.Fatalf("ip groups after drain = %v, want only 10.0.0.2", k.ipOrder)
	}
	s.mu.Unlock()

	// Serve the last group; the identity itself must disappear too.
	if _, _, ok := admitOneEntryForTest(t, s); !ok {
		t.Fatal("second admission denied, want allowed")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.keys) != 0 || len(s.order) != 0 {
		t.Errorf("identities after full drain = keys:%d order:%d, want both empty", len(s.keys), len(s.order))
	}
}

// TestHistoricalIdentitiesRemoved verifies R18: identities leave the
// scheduler maps and the round-robin ring as soon as their queues drain,
// so neither grows with historical identities, and subsequent
// admissions keep working with a consistent position.
func TestHistoricalIdentitiesRemoved(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)
	enqueueForTest(t, s, "a", 1, 1)
	enqueueForTest(t, s, "b", 1, 1)
	enqueueForTest(t, s, "c", 1, 1)

	// Drain all three identities.
	for i := 0; i < 3; i++ {
		if _, ok := admitOneForTest(t, s); !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
	}
	s.mu.Lock()
	if len(s.keys) != 0 || len(s.order) != 0 {
		s.mu.Unlock()
		t.Fatalf("after drain: keys:%d order:%d, want both empty (no historical state)", len(s.keys), len(s.order))
	}
	s.mu.Unlock()

	// Fresh identities work afterwards.
	enqueueForTest(t, s, "x", 1, 1)
	enqueueForTest(t, s, "y", 1, 1)
	for i := 0; i < 2; i++ {
		if _, ok := admitOneForTest(t, s); !ok {
			t.Fatalf("re-admission %d denied, want allowed", i)
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.keys) != 0 || s.queued != 0 {
		t.Errorf("final state: keys:%d queued:%d, want both empty", len(s.keys), s.queued)
	}
}

// TestDeficitResetOnDrain verifies R19: the deficit credit is discarded
// when a key's queue empties, so a reactivated key starts without
// historical credit.
func TestDeficitResetOnDrain(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)
	enqueueForTest(t, s, "heavy", 5, 3)

	// Drain the heavy key; it keeps deficit credit internally while
	// queued (5 credit per round, one cost per admission).
	for i := 0; i < 3; i++ {
		if _, ok := admitOneForTest(t, s); !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
	}
	s.mu.Lock()
	if _, exists := s.keys["heavy"]; exists {
		s.mu.Unlock()
		t.Fatal("heavy key still tracked after its queue drained, want removed (R19)")
	}
	s.mu.Unlock()

	// Reactivate: the fresh queue must start without deficit credit.
	enqueueForTest(t, s, "heavy", 5, 1)
	s.mu.Lock()
	deficit := s.keys["heavy"].deficit
	s.mu.Unlock()
	if deficit != 0 {
		t.Errorf("reactivated heavy deficit = %d, want 0 (no historical credit)", deficit)
	}
}

// TestNoQueueBypass verifies R20: immediate admission happens only
// while the queue is empty. Once a request waits, a new arrival may not
// jump the queue even when capacity just became available; the waiter is
// admitted first through the scheduler.
func TestNoQueueBypass(t *testing.T) {
	clock := newFakeClock()
	// 60 requests per minute, burst 1: after the first admission the
	// next token needs a full second.
	s := newTestScheduler(60, 1, 0, clock)

	// First request: admitted immediately while the queue is empty.
	first := s.acquire(context.Background(), "a", 1, false, netip.Addr{})
	if first.adm == nil {
		t.Fatal("first acquire: want immediate admission while the queue is empty")
	}

	// Second request: no token left, so it queues.
	secondCh := make(chan acquireResult, 1)
	go func() {
		secondCh <- s.acquire(context.Background(), "a", 1, false, netip.Addr{})
	}()
	spinUntilQueued(t, s, 1)

	// A full second passes; the token accrues lazily.
	clock.Advance(time.Second)

	// Third request arrives while the second still waits: it must not
	// bypass; the scheduler admits the waiter first (the third request's
	// own arrival triggers the re-evaluation, so the queue never holds
	// more than one entry here).
	thirdCtx, cancelThird := context.WithCancel(context.Background())
	defer cancelThird()
	thirdCh := make(chan acquireResult, 1)
	go func() {
		thirdCh <- s.acquire(thirdCtx, "a", 1, false, netip.Addr{})
	}()

	select {
	case res := <-secondCh:
		if res.adm == nil {
			t.Fatalf("second request result = %+v, want an admission (waiter admitted first)", res)
		}
		res.adm.release()
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the waiter's admission")
	}
	// The third request must still be waiting for the next token.
	select {
	case res := <-thirdCh:
		t.Fatalf("third request completed early (result %+v), want it to wait (no queue bypass)", res)
	case <-time.After(50 * time.Millisecond):
		// still waiting, as expected
	}
}

// TestTokenRefillWithBusySlots verifies R21: while all processing slots
// are busy, no token timer is armed; when the slot frees, the token
// state is refreshed and the waiters are re-evaluated, admitting as soon
// as an accrued token allows it.
func TestTokenRefillWithBusySlots(t *testing.T) {
	clock := newFakeClock()
	// 60 requests per minute (one token per second), burst 1, one slot.
	s := newTestScheduler(60, 1, 1, clock)

	// First request: immediate admission consumes the token and the slot.
	first := s.acquire(context.Background(), "a", 1, false, netip.Addr{})
	if first.adm == nil {
		t.Fatal("first acquire: want immediate admission")
	}

	// Second request queues (no token, no slot).
	secondCh := make(chan acquireResult, 1)
	go func() {
		secondCh <- s.acquire(context.Background(), "b", 1, false, netip.Addr{})
	}()
	spinUntilQueued(t, s, 1)

	// R21: all slots are busy, so no token timer may be armed.
	s.mu.Lock()
	timerArmed := s.timer != nil
	s.mu.Unlock()
	if timerArmed {
		t.Error("token timer armed while all slots are busy, want none (R21)")
	}

	// A second passes (the token accrues lazily), then the slot frees.
	clock.Advance(time.Second)
	first.adm.release()

	// The release refreshes the token state and admits the waiter.
	select {
	case res := <-secondCh:
		if res.adm == nil {
			t.Fatalf("waiter result = %+v, want an admission after the slot freed", res)
		}
		res.adm.release()
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for the waiter's admission after the slot freed")
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	if s.active != 0 || s.queued != 0 || s.timer != nil {
		t.Errorf("final state: active:%d queued:%d timer:%v, want clean state", s.active, s.queued, s.timer != nil)
	}
}

// TestSchedulingParametersFrozenPerQueue verifies R22: the scheduling
// parameters (weight, fair sharing) of a key's queue are snapshotted at
// queue creation and stay constant until the queue drains; the next
// freshly created queue uses the then-current parameters.
func TestSchedulingParametersFrozenPerQueue(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	raiseQueueBoundsForTest(t, s, 100, 50)

	// First enqueue creates the queue with weight 1, no fair sharing.
	enqueueForTest(t, s, "k", 1, 1)
	// A later request for the same key carries different parameters;
	// the existing queue must keep its snapshot.
	s.mu.Lock()
	e := &queueEntry{identity: "k", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if !s.tryEnqueueLocked(e, 100, true) {
		s.mu.Unlock()
		t.Fatal("second enqueue: rejected, want queued")
	}
	k := s.keys["k"]
	if k.weight != 1 || k.fairShare {
		s.mu.Unlock()
		t.Fatalf("queue snapshot = weight:%d fairShare:%v, want weight:1 fairShare:false (frozen until drain)", k.weight, k.fairShare)
	}
	s.mu.Unlock()

	// Drain the queue completely; the identity leaves the scheduler.
	for i := 0; i < 2; i++ {
		if _, ok := admitOneForTest(t, s); !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
	}

	// The next queue for the same key uses the current parameters.
	enqueueForTest(t, s, "k", 5, 1)
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.keys["k"].weight != 5 {
		t.Errorf("fresh queue weight = %d, want 5 (current parameters after the drain)", s.keys["k"].weight)
	}
}

// TestGlobalQueueLimitThreeKeys verifies that the global queue limit is
// shared across identities: three keys at their cap fill the queue, and
// a fourth key is rejected until capacity frees.
func TestGlobalQueueLimitThreeKeys(t *testing.T) {
	clock := newFakeClock()
	// Queue size 6 -> identity cap 3, one slot held so requests queue.
	s := newPoolScheduler(0, 0, 1, 6, defaultPoolMaxWaitSeconds, clock.Now)
	s.mu.Lock()
	s.admitImmediateLocked()
	s.mu.Unlock()

	enqueueForTest(t, s, "a", 1, 3)
	enqueueForTest(t, s, "b", 1, 3)
	// The queue is now full (6 of 6): a fourth key is rejected.
	res := s.acquire(context.Background(), "c", 1, false, netip.Addr{})
	if res.adm != nil {
		t.Fatal("fourth key: want rejection (global queue limit), got an admission")
	}
	if res.retryAfter < 1 {
		t.Errorf("retryAfter = %d, want a positive value", res.retryAfter)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.queued != 6 {
		t.Errorf("queued = %d, want 6 (limit reached, nothing added)", s.queued)
	}
}

// TestWaitTimeoutExpiry verifies that a request whose maximum queue wait
// elapsed is removed from the queue and answered with 429 carrying the
// configured wait as Retry-After, without any upstream call.
func TestWaitTimeoutExpiry(t *testing.T) {
	// One slot, one second maximum wait, real timers.
	s := newPoolScheduler(0, 0, 1, defaultPoolQueueSize, 1, time.Now)
	s.mu.Lock()
	s.admitImmediateLocked() // saturate the slot so the request queues
	s.mu.Unlock()

	done := make(chan acquireResult, 1)
	go func() {
		done <- s.acquire(context.Background(), "a", 1, false, netip.Addr{})
	}()
	spinUntilQueued(t, s, 1)

	select {
	case res := <-done:
		if res.adm != nil {
			t.Fatalf("expired request result = %+v, want a rate-limit rejection", res)
		}
		if res.cancelled {
			t.Fatal("expired request reported cancellation, want rejection")
		}
		if res.retryAfter != 1 {
			t.Errorf("retryAfter = %d, want the configured max wait 1", res.retryAfter)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("timed out waiting for the wait expiry")
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	if s.queued != 0 || len(s.keys) != 0 {
		t.Errorf("queue state after expiry = queued:%d identities:%d, want empty (entry removed)", s.queued, len(s.keys))
	}
}

// TestTimeoutAdmissionMutualExclusion verifies that the wait timeout and
// an admission are mutually exclusive: when the scheduler admitted the
// entry, the timeout callback is a no-op and the slot is handed back
// exactly once through the admission path; when the timeout won, the
// entry is gone and can no longer be admitted.
func TestTimeoutAdmissionMutualExclusion(t *testing.T) {
	s := newPoolScheduler(0, 0, 1, defaultPoolQueueSize, 1, time.Now)
	s.mu.Lock()
	hold := s.admitImmediateLocked() // hold the only slot
	s.mu.Unlock()

	// Queue one entry manually (no wait timer attached).
	e := &queueEntry{identity: "a", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	s.mu.Lock()
	if !s.tryEnqueueLocked(e, 1, false) {
		s.mu.Unlock()
		t.Fatal("enqueue rejected, want queued")
	}
	s.mu.Unlock()

	// Admission wins: freeing the slot admits the entry; a late timeout
	// callback must be a no-op.
	hold.release()
	s.mu.Lock()
	if !e.admitted {
		s.mu.Unlock()
		t.Fatal("entry not admitted after the slot freed, want admission")
	}
	s.mu.Unlock()
	s.onEntryTimeout(e) // must be a no-op
	adm := &admission{s: s, entry: e}
	adm.release()
	adm.release() // double release is a no-op
	s.mu.Lock()
	if s.active != 0 || s.queued != 0 {
		s.mu.Unlock()
		t.Fatalf("after admission release: active:%d queued:%d, want 0/0 (slot lost or double freed)", s.active, s.queued)
	}
	select {
	case <-e.expired:
		s.mu.Unlock()
		t.Fatal("expired signal closed although the admission won, want mutual exclusion")
	default:
	}
	s.mu.Unlock()

	// Timeout wins: a queued entry is removed and signals expiry; a
	// later admission attempt cannot revive it.
	s2 := newPoolScheduler(0, 0, 1, defaultPoolQueueSize, 1, time.Now)
	s2.mu.Lock()
	s2.admitImmediateLocked() // hold the slot
	e2 := &queueEntry{identity: "a", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if !s2.tryEnqueueLocked(e2, 1, false) {
		s2.mu.Unlock()
		t.Fatal("enqueue rejected, want queued")
	}
	s2.mu.Unlock()
	s2.onEntryTimeout(e2)
	s2.mu.Lock()
	queued := s2.queued
	s2.mu.Unlock()
	if queued != 0 {
		t.Errorf("queued after timeout = %d, want 0 (entry removed)", queued)
	}
	select {
	case <-e2.expired:
	default:
		t.Fatal("expired signal not closed after the timeout, want closed")
	}
	s2.mu.Lock()
	if _, ok := s2.admitOneLocked(); ok {
		s2.mu.Unlock()
		t.Fatal("timed-out entry admitted, want no admission")
	}
	s2.mu.Unlock()
}

// TestIPQueueCap verifies R23: with fair sharing enabled, one IP group
// may occupy at most half of its identity's queue capacity (rounded up,
// minimum 1); without fair sharing the IP cap does not apply.
func TestIPQueueCap(t *testing.T) {
	clock := newFakeClock()
	// Default bounds: queue 32, identity cap 16, IP cap 8.
	s := newTestScheduler(0, 0, 0, clock)
	if s.ipQueueCap != 8 {
		t.Fatalf("ipQueueCap = %d, want 8 for the default bounds", s.ipQueueCap)
	}
	enqueueIPForTest(t, s, "fair", "10.0.0.1", 1, true, 8)
	s.mu.Lock()
	e := &queueEntry{identity: "fair", ipGroup: "10.0.0.1", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	ninth := s.tryEnqueueLocked(e, 1, true)
	s.mu.Unlock()
	if ninth {
		t.Fatal("9th entry from one fair-share IP accepted, want rejected (R23)")
	}
	// The same identity still has room from a second IP.
	enqueueIPForTest(t, s, "fair", "10.0.0.2", 1, true, 8)

	// Without fair sharing the IP cap does not apply: one IP may fill
	// the whole identity cap.
	s2 := newTestScheduler(0, 0, 0, clock)
	enqueueIPForTest(t, s2, "plain", "10.0.0.9", 1, false, 16)
	s2.mu.Lock()
	e2 := &queueEntry{identity: "plain", ipGroup: "10.0.0.9", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	seventeenth := s2.tryEnqueueLocked(e2, 1, false)
	s2.mu.Unlock()
	if seventeenth {
		t.Fatal("17th entry accepted, want the identity cap to reject it")
	}

	// Small queues: the IP cap floors at 1. queue 4 gives identity cap 2
	// and IP cap 1, so the second entry from one IP is rejected even
	// though the identity still has room.
	s3 := newPoolScheduler(0, 0, 0, 4, defaultPoolMaxWaitSeconds, clock.Now)
	if s3.ipQueueCap != 1 {
		t.Fatalf("ipQueueCap = %d, want 1 for queue size 4", s3.ipQueueCap)
	}
	enqueueIPForTest(t, s3, "tiny", "10.0.0.1", 1, true, 1)
	s3.mu.Lock()
	e3 := &queueEntry{identity: "tiny", ipGroup: "10.0.0.1", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	second := s3.tryEnqueueLocked(e3, 1, true)
	s3.mu.Unlock()
	if second {
		t.Fatal("2nd entry from one IP accepted with IP cap 1, want rejected")
	}
}

// TestHistoricalIPGroupsRemovedR24 verifies that drained IP groups leave
// the scheduler immediately: a key queue that stays non-empty while many
// different client IPs rotate through it must not accumulate historical
// IP entries.
func TestHistoricalIPGroupsRemovedR24(t *testing.T) {
	clock := newFakeClock()
	s := newTestScheduler(0, 0, 0, clock)
	// Ten entries, one per IP group, fair sharing on (identity cap 16).
	for i := 0; i < 10; i++ {
		enqueueIPForTest(t, s, "k", fmt.Sprintf("10.0.0.%d", i+1), 1, true, 1)
	}
	k := s.keys["k"]
	if k == nil || len(k.ipCount) != 10 || len(k.ipOrder) != 10 {
		t.Fatalf("initial IP state = %v/%v, want 10/10", len(k.ipCount), len(k.ipOrder))
	}
	// Admit the waiters one by one; the key queue stays non-empty until
	// the last admission, and each drained group must disappear at once.
	for i := 0; i < 10; i++ {
		identity, ip, ok := admitOneEntryForTest(t, s)
		if !ok {
			t.Fatalf("admission %d denied, want allowed", i)
		}
		if identity != "k" {
			t.Fatalf("admission %d served identity %q, want k", i, identity)
		}
		s.mu.Lock()
		// After the last admission the drained identity leaves the
		// scheduler entirely (R18), so the queue may already be gone.
		var count, order int
		if kq := s.keys["k"]; kq != nil {
			count = len(kq.ipCount)
			order = len(kq.ipOrder)
		}
		s.mu.Unlock()
		want := 9 - i
		if count != want || order != want {
			t.Fatalf("after admission %d: ipCount/ipOrder = %d/%d, want %d/%d (no historical entries)", i, count, order, want, want)
		}
		_ = ip
	}
	s.mu.Lock()
	keysLeft := len(s.keys)
	s.mu.Unlock()
	if keysLeft != 0 {
		t.Fatalf("scheduler still holds %d key queues, want 0 (R18/R24)", keysLeft)
	}
}

// TestStaleTokenTimerIgnoredR25 verifies that a callback of a replaced
// token timer cannot overwrite the state of the newer timer. The test
// drives the scheduler with manual callbacks, so no real timer race is
// involved: it arms a timer, retires it through a state change (which
// bumps the generation), arms a newer one, and then fires the stale
// generations.
func TestStaleTokenTimerIgnoredR25(t *testing.T) {
	clock := newFakeClock()
	// 60 requests/minute: the token wait is 1 s, so the real wake-up
	// timers stay far away and the manual callbacks decide everything.
	s := newPoolScheduler(60, 1, 0, defaultPoolQueueSize, defaultPoolMaxWaitSeconds, clock.Now)
	s.mu.Lock()
	s.admitImmediateLocked() // consume the only token (tokens: 1 -> 0)
	s.mu.Unlock()

	s.mu.Lock()
	e := &queueEntry{identity: "k", ipGroup: "10.0.0.1", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if !s.tryEnqueueLocked(e, 1, false) {
		s.mu.Unlock()
		t.Fatal("enqueue rejected, want queued")
	}
	s.armTimerLocked()
	firstTimer := s.timer
	gen1 := s.timerGen
	s.mu.Unlock()
	if firstTimer == nil {
		t.Fatal("no token timer armed for the waiter")
	}

	// One second passes and the token refills: the wake-up is no longer
	// needed, armTimerLocked stops the timer and bumps the generation.
	clock.Advance(time.Second)
	s.mu.Lock()
	s.refillLocked()
	s.armTimerLocked()
	gen2 := s.timerGen
	stopped := s.timer == nil
	s.mu.Unlock()
	if !stopped || gen2 == gen1 {
		t.Fatalf("timer not retired: stopped=%v gen1=%d gen2=%d", stopped, gen1, gen2)
	}

	// A new token cycle arms a fresh timer with a new generation.
	s.mu.Lock()
	s.admitImmediateLocked() // tokens: 1 -> 0 again
	s.armTimerLocked()
	gen3 := s.timerGen
	secondTimer := s.timer
	s.mu.Unlock()
	if secondTimer == nil || gen3 == gen2 {
		t.Fatal("fresh timer not armed")
	}

	// Stale callbacks of the retired generations must be ignored (R25).
	for _, stale := range []uint64{gen1, gen2} {
		s.onTokenTimer(stale)
		s.mu.Lock()
		timerStillArmed := s.timer != nil
		s.mu.Unlock()
		if !timerStillArmed {
			t.Fatalf("stale callback (gen %d) cleared the newer timer", stale)
		}
		select {
		case <-e.ch:
			t.Fatalf("stale callback (gen %d) admitted the waiter", stale)
		default:
		}
	}

	// The current callback admits the waiter.
	clock.Advance(time.Second)
	s.onTokenTimer(gen3)
	select {
	case <-e.ch:
	default:
		t.Fatal("current timer callback did not admit the waiter")
	}
	s.mu.Lock()
	timerAfter := s.timer
	queuedAfter := s.queued
	s.mu.Unlock()
	if timerAfter != nil {
		t.Fatal("token timer still armed after the queue drained")
	}
	if queuedAfter != 0 {
		t.Fatalf("queued = %d, want 0 after the admission", queuedAfter)
	}
}

// TestTokenTimerStoppedOnLastTimeoutR25 verifies that removing the last
// waiting request through the queue timeout stops the token wake-up
// timer instead of waking up for nobody.
func TestTokenTimerStoppedOnLastTimeoutR25(t *testing.T) {
	clock := newFakeClock()
	s := newPoolScheduler(60, 1, 0, defaultPoolQueueSize, defaultPoolMaxWaitSeconds, clock.Now)
	s.mu.Lock()
	s.admitImmediateLocked() // consume the only token
	e := &queueEntry{identity: "k", ipGroup: "10.0.0.1", ch: make(chan struct{}, 1), expired: make(chan struct{}), shutdownCh: make(chan struct{})}
	if !s.tryEnqueueLocked(e, 1, false) {
		s.mu.Unlock()
		t.Fatal("enqueue rejected, want queued")
	}
	s.armTimerLocked()
	armed := s.timer != nil
	s.mu.Unlock()
	if !armed {
		t.Fatal("no token timer armed for the waiter")
	}

	// The wait timeout removes the last waiter; the token timer must be
	// re-evaluated and stopped.
	s.onEntryTimeout(e)
	select {
	case <-e.expired:
	default:
		t.Fatal("expired signal missing after the queue timeout")
	}
	s.mu.Lock()
	timer := s.timer
	queued := s.queued
	s.mu.Unlock()
	if timer != nil {
		t.Fatal("token timer still armed after the last waiter timed out")
	}
	if queued != 0 {
		t.Fatalf("queued = %d, want 0", queued)
	}
}
