// Command gateway is a minimal HTTP reverse proxy.
//
// It forwards method, path, query parameters and request body unchanged,
// passes through upstream status codes and response bodies, streams SSE
// without additional buffering, propagates client cancellation to the
// upstream, and answers HTTP 502 when the upstream is unreachable.
//
// This stage is intended for local testing only: no authentication, no
// rate limiting, no multi-upstream routing, no extra privileges.
package main

import (
	"errors"
	"flag"
	"fmt"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
)

const defaultListen = "127.0.0.1:8080"

// parseUpstream validates a user-supplied upstream base URL. Only absolute
// http/https URLs with a non-empty host are accepted; anything else is a
// configuration error and aborts startup.
func parseUpstream(raw string) (*url.URL, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, fmt.Errorf("invalid upstream URL %q: %w", raw, err)
	}
	if u.Scheme != "http" && u.Scheme != "https" {
		return nil, fmt.Errorf("invalid upstream URL %q: scheme must be http or https", raw)
	}
	if u.Host == "" {
		return nil, fmt.Errorf("invalid upstream URL %q: missing host", raw)
	}
	return u, nil
}

// newReverseProxy builds the reverse proxy for the given target.
//
// FlushInterval -1 flushes after every write so that SSE events reach the
// client immediately instead of waiting for a full buffer. Client
// cancellation propagates automatically because ReverseProxy derives the
// upstream request from the inbound request context. The default error
// handler answers HTTP 502 when the upstream is unreachable.
func newReverseProxy(target *url.URL) *httputil.ReverseProxy {
	proxy := httputil.NewSingleHostReverseProxy(target)
	proxy.FlushInterval = -1
	return proxy
}

// run parses the CLI arguments, validates the configuration and serves
// until the process is terminated. Configuration errors are returned
// before the listener starts, so an invalid setup aborts at startup.
func run(args []string) error {
	fs := flag.NewFlagSet("gateway", flag.ContinueOnError)
	listen := fs.String("listen", defaultListen, "listen address (host:port)")
	upstream := fs.String("upstream", "", "upstream base URL, e.g. http://127.0.0.1:8889 (required)")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *upstream == "" {
		return errors.New("--upstream is required")
	}
	target, err := parseUpstream(*upstream)
	if err != nil {
		return err
	}

	srv := &http.Server{Addr: *listen, Handler: newReverseProxy(target)}
	log.Printf("gateway listening on %s, forwarding to %s", *listen, target)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	return nil
}

func main() {
	err := run(os.Args[1:])
	if errors.Is(err, flag.ErrHelp) {
		return
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "gateway: "+err.Error())
		os.Exit(1)
	}
}
