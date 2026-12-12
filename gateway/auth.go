package main

import (
	"bytes"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"regexp"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// keyStore holds the SHA-256 digests of the accepted API keys. Loaded
// stores are immutable; the gateway swaps them atomically on hot reload
// (see reloadKeyStore and startKeyStoreReload).
type keyStore struct {
	entries []storedKey
}

// storedKey is one accepted API key in memory: its label (metadata only,
// never sent to clients), the decoded SHA-256 digest of the plaintext,
// the privileges and the resource weights resolved from its profile. Keys
// without a profile carry no privileges and use the default weight 1. The
// privilege slice and the weights are built once at load time and never
// mutated afterwards, so a loaded store stays immutable even when several
// keys share one profile; keys of the same profile remain distinct
// identities.
type storedKey struct {
	label          string
	digest         []byte
	privileges     []string
	weight         int
	fairSharePerIP bool
}

// keysFile mirrors the AI-Buddy key store format, limited to SHA-256
// digests. The metadata fields of the original format (default, created,
// rotated) are accepted; Keys is a pointer so that a missing "keys"
// array can be told apart from an explicit empty one. Decoding is strict:
// unknown fields at any level are rejected (see loadKeyStore).
type keysFile struct {
	Version  int                   `json:"version"`
	Default  string                `json:"default"`
	Profiles map[string]profileDef `json:"profiles"`
	Keys     *[]keyEntry           `json:"keys"`
}

// profileDef is the file representation of one privilege profile: a flat
// list of plain, case-sensitive privilege names plus the optional resource
// settings. There are no wildcards and no inheritance between profiles. An
// empty or missing privilege list is a valid profile that grants nothing.
// Weight is a relative weight (1..100, not a percentage and not a fixed
// rate limit); a missing weight means 1 and an explicit 0 is invalid. The
// pool scheduler uses it for the weighted admission between waiting
// identities (task 10). FairSharePerIP is optional and defaults to false;
// the scheduler enforces it as a second scheduling level, distributing
// admissions round robin between the waiting client IP groups of a key
// (task 10a).
type profileDef struct {
	Privileges     []string `json:"privileges"`
	Weight         *int     `json:"weight"`
	FairSharePerIP bool     `json:"fair_share_per_ip"`
}

// resolvedProfile is the in-memory form of one profile: the validated
// privilege list plus the resolved resource settings. A missing weight
// resolves to 1; fair_share_per_ip defaults to false.
type resolvedProfile struct {
	privileges     []string
	weight         int
	fairSharePerIP bool
}

// keyEntry is one entry of the key store. Value is kept as raw JSON only
// to detect and reject plaintext keys — any "value" field, including an
// empty string or null, is an error; the gateway store accepts SHA-256
// digests only. Created and Rotated carry the per-entry metadata of the
// original AI-Buddy format; buddy-keys.py stores timestamps there, so
// Rotated is a string, not a boolean. Both fields are accepted and
// ignored. Profile is the optional name of a privilege profile from the
// top-level profiles map; an absent field or an empty value means the key
// carries no privileges.
type keyEntry struct {
	Label   string          `json:"label"`
	SHA256  string          `json:"sha256"`
	Profile string          `json:"profile"`
	Created string          `json:"created"`
	Rotated string          `json:"rotated"`
	Value   json.RawMessage `json:"value"`
}

// loadKeyStore reads and validates the key store file. JSON decoding is
// strict: unknown fields are rejected and duplicate field names (matched
// case-insensitively, like encoding/json does) are an error. Only SHA-256
// digests are accepted: any "value" field (including an empty string or
// null), malformed digests, labels outside the accepted format (R15) and
// duplicated labels or digests are errors. Key labels must match
// [A-Za-z0-9_-]+ because they travel verbatim in the
// X-AI-Buddy-Principal header. Profiles are validated before the keys that
// reference them: empty profile names, privilege names outside the shared
// format, duplicated privilege names within one profile, profile weights
// outside 1..100, and references to unknown profiles are errors; privilege
// lists may be empty and privilege names are compared case-sensitively.
// Profiles and keys are loaded, validated and swapped together as one
// immutable store. An empty
// but valid store ("keys": []) is allowed and denies every request; a
// missing or invalid store fails closed. Errors are returned before the
// listener starts, so an invalid store aborts the program.
func loadKeyStore(path string) (*keyStore, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("keys file %s: %w", path, err)
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	var kf keysFile
	if err := dec.Decode(&kf); err != nil {
		if errors.Is(err, io.EOF) {
			return nil, fmt.Errorf("keys file %s is empty", path)
		}
		return nil, fmt.Errorf("parse keys file %s: %w", path, err)
	}
	var trailing json.RawMessage
	if err := dec.Decode(&trailing); !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("keys file %s: unexpected data after the JSON object", path)
	}
	if err := checkDuplicateJSONFields(data); err != nil {
		return nil, fmt.Errorf("keys file %s: %w", path, err)
	}
	if kf.Version != 1 {
		return nil, fmt.Errorf("keys file %s: unsupported version %d (want 1)", path, kf.Version)
	}
	if kf.Keys == nil {
		return nil, fmt.Errorf("keys file %s: missing keys array", path)
	}
	// Profiles are validated before the keys that reference them. Names
	// are visited in sorted order so error messages stay deterministic.
	profiles := make(map[string]resolvedProfile, len(kf.Profiles))
	names := make([]string, 0, len(kf.Profiles))
	for name := range kf.Profiles {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		if name == "" {
			return nil, fmt.Errorf("keys file %s: profiles contains an empty profile name", path)
		}
		def := kf.Profiles[name]
		// Weight is a relative weight in 1..100; a missing weight
		// resolves to 1, an explicit 0 (or any other out-of-range
		// value) is invalid.
		weight := 1
		if def.Weight != nil {
			if *def.Weight < 1 || *def.Weight > 100 {
				return nil, fmt.Errorf("keys file %s: profiles.%s.weight %d is outside the allowed range 1..100", path, name, *def.Weight)
			}
			weight = *def.Weight
		}
		seen := make(map[string]bool, len(def.Privileges))
		privileges := make([]string, 0, len(def.Privileges))
		for j, priv := range def.Privileges {
			// Privilege names follow the shared format (R14): the same
			// rules a route's required_privilege must satisfy.
			if err := validatePrivilegeName(priv); err != nil {
				return nil, fmt.Errorf("keys file %s: profiles.%s.privileges[%d] is invalid: %w", path, name, j, err)
			}
			// Privileges are case-sensitive, so duplicates are exact
			// repeats only; the same name in another profile is fine.
			if seen[priv] {
				return nil, fmt.Errorf("keys file %s: profiles.%s lists privilege %q twice", path, name, priv)
			}
			seen[priv] = true
			privileges = append(privileges, priv)
		}
		profiles[name] = resolvedProfile{privileges: privileges, weight: weight, fairSharePerIP: def.FairSharePerIP}
	}
	store := &keyStore{entries: make([]storedKey, 0, len(*kf.Keys))}
	labels := make(map[string]int, len(*kf.Keys))
	digests := make(map[string]int, len(*kf.Keys))
	for i, entry := range *kf.Keys {
		// R15: labels must match the header-safe format, since the label
		// is forwarded verbatim as X-AI-Buddy-Principal.
		if !keyLabelPattern.MatchString(entry.Label) {
			return nil, fmt.Errorf("keys file %s: keys[%d] has an invalid label %q (want [A-Za-z0-9_-]+)", path, i, entry.Label)
		}
		if first, dup := labels[entry.Label]; dup {
			return nil, fmt.Errorf("keys file %s: label %q is duplicated (keys[%d] and keys[%d])", path, entry.Label, first, i)
		}
		labels[entry.Label] = i
		if len(entry.Value) > 0 {
			return nil, fmt.Errorf("keys file %s: keys[%d] (label %q) holds a 'value' field; only sha256 digests are accepted", path, i, entry.Label)
		}
		digest, err := parseDigest(entry.SHA256)
		if err != nil {
			return nil, fmt.Errorf("keys file %s: keys[%d] (label %q): %w", path, i, entry.Label, err)
		}
		hexDigest := hex.EncodeToString(digest)
		if first, dup := digests[hexDigest]; dup {
			return nil, fmt.Errorf("keys file %s: the digest of keys[%d] (label %q) is duplicated (keys[%d])", path, i, entry.Label, first)
		}
		digests[hexDigest] = i
		// Resolve the optional profile reference. Keys without a profile
		// stay valid, carry no privileges and use the default weight 1.
		var privileges []string
		weight := 1
		var fairSharePerIP bool
		if entry.Profile != "" {
			prof, known := profiles[entry.Profile]
			if !known {
				return nil, fmt.Errorf("keys file %s: keys[%d] (label %q) references unknown profile %q", path, i, entry.Label, entry.Profile)
			}
			privileges = prof.privileges
			weight = prof.weight
			fairSharePerIP = prof.fairSharePerIP
		}
		store.entries = append(store.entries, storedKey{
			label:          entry.Label,
			digest:         digest,
			privileges:     privileges,
			weight:         weight,
			fairSharePerIP: fairSharePerIP,
		})
	}
	return store, nil
}

// keyLabelPattern is the accepted format for key labels (R15): one or
// more letters, digits, underscores or hyphens. Labels travel verbatim
// in the X-AI-Buddy-Principal header, so whitespace, commas, control
// characters and non-ASCII bytes are rejected.
var keyLabelPattern = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)

// keyStoreReloadInterval is how often the running gateway re-reads the
// key store file.
const keyStoreReloadInterval = 5 * time.Second

// reloadKeyStore performs one hot reload attempt: it reads and validates
// the key store file and swaps the active store if and only if the result
// is fully valid. Loaded stores are immutable and the atomic pointer
// hands each request exactly one consistent snapshot, so a swap never
// disturbs a request that is already running. On any error the previous
// store stays active.
func reloadKeyStore(path string, active *atomic.Pointer[keyStore]) error {
	next, err := loadKeyStore(path)
	if err != nil {
		return err
	}
	active.Store(next)
	return nil
}

// startKeyStoreReload re-reads the key store every interval in the
// background and returns the function that stops the worker. The stop
// function blocks until the worker goroutine has actually exited, so
// callers can rely on "stop returned" meaning no reload activity can
// follow; it is safe to call repeatedly. Errors are logged once per
// failure episode so a broken file cannot spam the log; loadKeyStore
// errors only name paths, field names and labels, never key material.
// There is no mtime shortcut and no filesystem watcher on purpose: the
// fixed interval keeps the reload path identical whether or not anything
// changed.
func startKeyStoreReload(path string, active *atomic.Pointer[keyStore], interval time.Duration, logf func(string, ...any)) func() {
	stop := make(chan struct{})
	done := make(chan struct{})
	go func() {
		defer close(done)
		ticker := time.NewTicker(interval)
		defer ticker.Stop()
		failed := false
		for {
			select {
			case <-stop:
				return
			case <-ticker.C:
				err := reloadKeyStore(path, active)
				switch {
				case err != nil && !failed:
					logf("key store reload failed, keeping last valid store: %v", err)
					failed = true
				case err == nil && failed:
					logf("key store reload recovered")
					failed = false
				}
			}
		}
	}()
	var once sync.Once
	return func() {
		once.Do(func() { close(stop) })
		// Wait until the worker goroutine has returned. Repeated calls
		// are cheap: once done is closed this returns immediately.
		<-done
	}
}

// parseDigest decodes a SHA-256 digest given as 64 hexadecimal characters
// (upper or lower case). Error messages never echo the digest itself.
func parseDigest(s string) ([]byte, error) {
	if len(s) != 64 {
		return nil, fmt.Errorf("sha256 must be 64 hex characters, got %d", len(s))
	}
	digest, err := hex.DecodeString(s)
	if err != nil {
		return nil, errors.New("sha256 must be hexadecimal")
	}
	return digest, nil
}

// matchKey reports the identity of the key that matches the candidate.
// The digest of the candidate is compared against every stored digest in
// one full scan without early exit and in constant time; subtle.
// ConstantTimeSelect tracks the index of the matching entry, so neither a
// match nor its position leaks through timing. An empty store matches
// nothing and denies every request.
func (s *keyStore) matchKey(key string) (storedKey, bool) {
	if s == nil {
		return storedKey{}, false
	}
	sum := sha256.Sum256([]byte(key))
	idx := -1
	match := 0
	for i, entry := range s.entries {
		eq := subtle.ConstantTimeCompare(sum[:], entry.digest)
		// Select the candidate index in constant time: idx becomes i
		// exactly when the digest compares equal, otherwise it is kept.
		idx = subtle.ConstantTimeSelect(eq, i, idx)
		match |= eq
	}
	if match != 1 {
		return storedKey{}, false
	}
	return s.entries[idx], true
}

const bearerScheme = "Bearer"

// extractCredential reads the API key from a request. Both supported AI-Buddy
// mechanisms are accepted: "Authorization: Bearer <key>" and "X-API-Key:
// <key>". More than one header of the same mechanism, or credentials
// delivered through both mechanisms at once (regardless of their values),
// are rejected as ambiguous. The returned key is never logged by callers.
func extractCredential(r *http.Request) (string, bool) {
	authValues := r.Header.Values("Authorization")
	apiValues := r.Header.Values("X-API-Key")
	// Multiple headers of one mechanism are ambiguous.
	if len(authValues) > 1 || len(apiValues) > 1 {
		return "", false
	}
	// Credentials through both mechanisms at once are contradictory,
	// whatever their values are.
	if len(authValues) == 1 && len(apiValues) == 1 {
		return "", false
	}
	if len(authValues) == 1 {
		return bearerToken(authValues[0])
	}
	if len(apiValues) == 1 {
		return apiKeyValue(apiValues[0])
	}
	return "", false
}

// bearerToken extracts the token of an "Authorization: Bearer <key>"
// header. The scheme is case-insensitive as required by RFC 7235.
func bearerToken(value string) (string, bool) {
	scheme, token, found := strings.Cut(value, " ")
	if !found || !strings.EqualFold(scheme, bearerScheme) {
		return "", false
	}
	token = strings.TrimSpace(token)
	if !validCredentialValue(token) {
		return "", false
	}
	return token, true
}

// apiKeyValue validates a raw X-API-Key header value.
func apiKeyValue(value string) (string, bool) {
	trimmed := strings.TrimSpace(value)
	if !validCredentialValue(trimmed) {
		return "", false
	}
	return trimmed, true
}

// validCredentialValue rejects empty values and values carrying embedded
// whitespace or commas: such values cannot be a single API key and often
// mean several credentials were combined into one header.
func validCredentialValue(v string) bool {
	if v == "" {
		return false
	}
	return !strings.ContainsAny(v, ", \t\r\n")
}

// authErrorBody and authzErrorBody are the static JSON error bodies
// shared with the AI-Buddy proxy. Fixed strings cannot fail to marshal,
// so they are written verbatim with no error path (R16).
const (
	authErrorBody  = `{"error":{"message":"missing or unknown api key","type":"invalid_request_error","code":"invalid_api_key"}}`
	authzErrorBody = `{"error":{"message":"insufficient privileges","type":"permission_error","code":"insufficient_privileges"}}`
)

// writeAuthError answers HTTP 401 with the standard AI-Buddy error body
// and the Bearer realm challenge. It never echoes the presented
// credential or any stored key material.
func writeAuthError(w http.ResponseWriter) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("WWW-Authenticate", `Bearer realm="ai-buddy"`)
	w.WriteHeader(http.StatusUnauthorized)
	io.WriteString(w, authErrorBody)
}

// writeAuthzError answers HTTP 403 with the standard privilege error
// body. It carries no challenge header: the credential was valid, the
// identity simply lacks the route's required privilege.
func writeAuthzError(w http.ResponseWriter) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusForbidden)
	io.WriteString(w, authzErrorBody)
}
