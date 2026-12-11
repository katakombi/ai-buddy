package main

import (
	"io"
	"math"
	"net/http"
	"strconv"
	"sync"
	"time"
)

// rateLimitErrorBody is the static JSON error body answered when a
// resource pool's token bucket is exhausted. Like the auth bodies it is a
// fixed string, so writing it cannot fail (R16 pattern).
const rateLimitErrorBody = `{"error":{"message":"rate limit exceeded","type":"rate_limit_error","code":"rate_limit_exceeded"}}`

// tokenBucket is a concurrency-safe token bucket with continuous refill.
// Tokens accrue fractionally with elapsed time at rate tokens per second,
// capped at the burst capacity; each admitted request costs one token.
// There is no background worker: the refill happens lazily inside allow,
// based on the time passed since the last call. The clock is injectable so
// tests can advance time explicitly instead of sleeping. A bucket's state
// lives with the routes it belongs to, so key store reloads never reset it.
type tokenBucket struct {
	mu    sync.Mutex
	now   func() time.Time
	rate  float64 // tokens per second (requests_per_minute / 60)
	burst int
	// tokens and lastTime are guarded by mu.
	tokens   float64
	lastTime time.Time
}

// newTokenBucket creates a bucket refilled at ratePerMinute tokens per
// minute, initially full to its burst capacity. ratePerMinute must be
// positive: callers only create buckets for pools with rate limiting
// enabled (requests_per_minute 0 means unlimited and gets no bucket).
func newTokenBucket(ratePerMinute int, burst int, now func() time.Time) *tokenBucket {
	return &tokenBucket{
		now:      now,
		rate:     float64(ratePerMinute) / 60.0,
		burst:    burst,
		tokens:   float64(burst),
		lastTime: now(),
	}
}

// allow consumes one token if one is available. When the bucket is
// exhausted it returns false together with the rounded-up number of
// seconds until the next token becomes available. Rejected requests do
// not consume tokens: only an admitted request decrements the bucket.
func (b *tokenBucket) allow() (bool, int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	now := b.now()
	if elapsed := now.Sub(b.lastTime); elapsed > 0 {
		b.tokens += elapsed.Seconds() * b.rate
		if b.tokens > float64(b.burst) {
			b.tokens = float64(b.burst)
		}
		b.lastTime = now
	}
	if b.tokens >= 1 {
		b.tokens--
		return true, 0
	}
	seconds := int(math.Ceil((1 - b.tokens) / b.rate))
	if seconds < 1 {
		seconds = 1
	}
	return false, seconds
}

// writeRateLimitError answers HTTP 429 with the static JSON error body
// and a Retry-After header holding the rounded-up seconds until the next
// token becomes available. Rate-limited requests never reach the
// upstream.
func writeRateLimitError(w http.ResponseWriter, retryAfter int) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Retry-After", strconv.Itoa(retryAfter))
	w.WriteHeader(http.StatusTooManyRequests)
	io.WriteString(w, rateLimitErrorBody)
}
