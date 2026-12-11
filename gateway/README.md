<!-- pi-language: de -->
# Gateway — Minimaler Reverse-Proxy (Task 02)

Eigenständiges Go-Modul (`gateway/`) für das künftige AI-Buddy Access
Gateway auf OpenWrt. **Entwicklungsstadium: ausschließlich für lokale
Tests** — keine Authentifizierung, keine Privileges, kein Rate Limiting,
kein Multi-Upstream-Routing, keine zusätzlichen Dependencies (nur Go-
Standardbibliothek).

## Build

Voraussetzung: Go 1.27+ (getestet mit go1.27.5).

```sh
cd gateway
go build -o gateway .
```

Cross-Compilation für OpenWrt (ARM64, statisch):

```sh
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -o gateway-arm64 .
# kleinere Variante ohne Debug-Informationen/Symbole:
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -ldflags "-s -w" -o gateway-arm64 .
```

Kompilierte Binaries werden **nicht** committet (siehe `.gitignore`).

## Start

```sh
./gateway --listen 127.0.0.1:8080 --upstream http://127.0.0.1:8889
```

| Flag | Default | Bedeutung |
|---|---|---|
| `--listen` | `127.0.0.1:8080` | Lausch-Adresse (`host:port`) |
| `--upstream` | — (erforderlich) | Basis-URL des Upstreams, nur `http`/`https` mit Host |

Fehlende oder ungültige Upstream-Konfiguration bricht **vor** dem Start
des Listeners mit Exit-Code 1 ab.

Beispiel gegen den bestehenden Python-Proxy (läuft auf gpu25):

```sh
./gateway --listen 127.0.0.1:8080 --upstream http://127.0.0.1:8888
# then http://127.0.0.1:8080/... is forwarded unchanged to the proxy
```

## Tests

```sh
go test ./...
go test -race ./...
go vet ./...
```

Abgedeckt sind: GET mit Query-Parametern, POST mit JSON-Body,
Weitergabe von Upstream-Statuscodes, unveränderte binäre Responses,
SSE-Ohne-Pufferung (der erste Event kommt beim Client an, **bevor** der
Upstream den Stream beendet), Client-Cancellation-Propagation an den
Upstream, HTTP 502 bei nicht erreichbarem Upstream sowie der
Abbruch bei ungültiger Startkonfiguration.

## Verhalten

- Methode, URL-Pfad, Query-Parameter und Request-Body gehen **unverändert**
  an den Upstream (`httputil.NewSingleHostReverseProxy`, kein Director-Eingriff).
- Upstream-Statuscodes und Response-Bodies werden 1:1 durchgereicht.
- `FlushInterval = -1`: jeder Response-Write wird sofort geflusht — SSE-
  Events erreichen den Client ohne zusätzliche Pufferung.
- Client-Cancellation propagiert über den Request-Context an den Upstream
  (Standard-Verhalten von `ReverseProxy`, in Tests verifiziert).
- Nicht erreichbarer Upstream → HTTP 502 (Standard-`ErrorHandler`).

## Reihenfolge im Gateway-Plan

Task 01 (`docs/gateway/proxy-inventory.md`) → **Task 02 (dieses Modul)** →
spätere Tasks: Authentifizierung/Authorization, Routing, WireGuard.