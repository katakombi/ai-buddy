package main

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"strings"
)

// keyStore holds the SHA-256 digests of the accepted API keys. It is
// loaded once at startup (see loadKeyStore); there is no hot reload.
type keyStore struct {
	entries []storedKey
}

// storedKey is one accepted API key in memory: its label (metadata only,
// never sent to clients) and the decoded SHA-256 digest of the plaintext.
type storedKey struct {
	label  string
	digest []byte
}

// keysFile mirrors the AI-Buddy key store format, limited to SHA-256
// digests. The metadata fields of the original format (default, created,
// rotated) are tolerated; Keys is a pointer so that a missing "keys"
// array can be told apart from an explicit empty one.
type keysFile struct {
	Version int         `json:"version"`
	Default string      `json:"default"`
	Keys    *[]keyEntry `json:"keys"`
}

// keyEntry is one entry of the key store. Value exists only to detect and
// reject plaintext keys; the gateway store accepts SHA-256 digests only.
type keyEntry struct {
	Label  string `json:"label"`
	SHA256 string `json:"sha256"`
	Value  string `json:"value"`
}

// loadKeyStore reads and validates the key store file. Only SHA-256
// digests are accepted: plaintext "value" fields, malformed digests,
// empty or duplicated labels and duplicated digests are errors. An empty
// but valid store ("keys": []) is allowed and denies every request.
// Errors are returned before the listener starts, so an invalid store
// aborts the program.
func loadKeyStore(path string) (*keyStore, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("keys file %s: %w", path, err)
	}
	var kf keysFile
	if err := json.Unmarshal(data, &kf); err != nil {
		return nil, fmt.Errorf("parse keys file %s: %w", path, err)
	}
	if kf.Version != 1 {
		return nil, fmt.Errorf("keys file %s: unsupported version %d (want 1)", path, kf.Version)
	}
	if kf.Keys == nil {
		return nil, fmt.Errorf("keys file %s: missing keys array", path)
	}
	store := &keyStore{entries: make([]storedKey, 0, len(*kf.Keys))}
	labels := make(map[string]int, len(*kf.Keys))
	digests := make(map[string]int, len(*kf.Keys))
	for i, entry := range *kf.Keys {
		if strings.TrimSpace(entry.Label) == "" {
			return nil, fmt.Errorf("keys file %s: keys[%d] has an empty label", path, i)
		}
		if first, dup := labels[entry.Label]; dup {
			return nil, fmt.Errorf("keys file %s: label %q is duplicated (keys[%d] and keys[%d])", path, entry.Label, first, i)
		}
		labels[entry.Label] = i
		if entry.Value != "" {
			return nil, fmt.Errorf("keys file %s: keys[%d] (label %q) holds a plaintext key; only sha256 digests are accepted", path, i, entry.Label)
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
		store.entries = append(store.entries, storedKey{label: entry.Label, digest: digest})
	}
	return store, nil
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

// matchKey reports whether key matches one of the stored digests. The
// digest of the candidate is compared against every stored digest without
// early exit and in constant time, so neither a match nor its position
// leaks through timing. An empty store matches nothing and denies every
// request.
func (s *keyStore) matchKey(key string) bool {
	if s == nil {
		return false
	}
	sum := sha256.Sum256([]byte(key))
	match := 0
	for _, entry := range s.entries {
		match |= subtle.ConstantTimeCompare(sum[:], entry.digest)
	}
	return match == 1
}

const bearerPrefix = "Bearer "

// extractCredential reads the API key from a request. Both supported AI-Buddy
// mechanisms are accepted: "Authorization: Bearer <key>" and "X-API-Key:
// <key>". Ambiguous or contradictory credential headers are rejected: more
// than one header per mechanism, or credentials delivered through both
// mechanisms at once (including an unusable Authorization header next to a
// usable X-API-Key). The returned key is never logged by callers.
func extractCredential(r *http.Request) (string, bool) {
	authValues := r.Header.Values("Authorization")
	apiValues := r.Header.Values("X-API-Key")
	if len(authValues) > 1 || len(apiValues) > 1 {
		return "", false
	}
	bearer, hasBearer := "", false
	if len(authValues) == 1 {
		bearer, hasBearer = bearerToken(authValues[0])
	}
	apiKey, hasAPIKey := "", false
	if len(apiValues) == 1 {
		if trimmed := strings.TrimSpace(apiValues[0]); trimmed != "" {
			apiKey, hasAPIKey = trimmed, true
		}
	}
	if hasBearer && hasAPIKey {
		return "", false
	}
	if !hasBearer && len(authValues) == 1 && hasAPIKey {
		return "", false
	}
	if hasBearer {
		return bearer, true
	}
	if hasAPIKey {
		return apiKey, true
	}
	return "", false
}

// bearerToken extracts the token of an "Authorization: Bearer <key>"
// header. The scheme is case-insensitive as required by RFC 7235; an empty
// token does not count as a credential.
func bearerToken(value string) (string, bool) {
	if len(value) <= len(bearerPrefix) || !strings.EqualFold(value[:len(bearerPrefix)], bearerPrefix) {
		return "", false
	}
	token := strings.TrimSpace(value[len(bearerPrefix):])
	if token == "" {
		return "", false
	}
	return token, true
}

// authErrorResponse is the 401 body shape shared with the AI-Buddy proxy.
// Struct field order keeps the documented message/type/code ordering.
type authErrorResponse struct {
	Error authErrorDetail `json:"error"`
}

type authErrorDetail struct {
	Message string `json:"message"`
	Type    string `json:"type"`
	Code    string `json:"code"`
}

// writeAuthError answers HTTP 401 with the standard AI-Buddy error body
// and the Bearer realm challenge. It never echoes the presented
// credential or any stored key material.
func writeAuthError(w http.ResponseWriter) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("WWW-Authenticate", `Bearer realm="ai-buddy"`)
	w.WriteHeader(http.StatusUnauthorized)
	body, err := json.Marshal(authErrorResponse{
		Error: authErrorDetail{
			Message: "missing or unknown api key",
			Type:    "invalid_request_error",
			Code:    "invalid_api_key",
		},
	})
	if err != nil {
		// Unreachable with fixed strings; keep the response well-formed.
		fmt.Fprint(w, `{"error":{"message":"missing or unknown api key","type":"invalid_request_error","code":"invalid_api_key"}}`)
		return
	}
	w.Write(body)
}
