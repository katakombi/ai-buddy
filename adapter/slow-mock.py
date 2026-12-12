#!/usr/bin/env python3
"""Isolated slow mock upstream for task 14b timeout tests.

Listens on 127.0.0.1:18081 only. POST /v1/chat/completions sleeps 10 seconds
before answering so gateway/adapter response timeouts can be observed.
GET /metrics provides a KV capacity line for adapter context derivation.
GET /v1/models provides a minimal model list. No production traffic involved.
"""
import http.server
import time


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/metrics":
            body = b'gewell:kv_cache_capacity_bytes{tier="gpu"} 2147483648\n'
            self._send(200, body, "text/plain")
        elif self.path == "/v1/models":
            body = b'{"object":"list","data":[{"id":"mock-model","object":"model"}]}'
            self._send(200, body)
        else:
            self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        length = int(self.headers.get("content-length", "0") or 0)
        if length:
            self.rfile.read(length)
        time.sleep(10)
        body = b'{"error":{"message":"mock answered too late"}}'
        self._send(200, body)


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 18081), Handler)
    server.serve_forever()