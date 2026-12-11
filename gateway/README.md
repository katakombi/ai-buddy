<!-- pi-language: de -->
# Gateway — Minimaler Reverse-Proxy mit Service-Routing (Task 03)

Eigenständiges Go-Modul (`gateway/`) für das künftige AI-Buddy Access
Gateway auf OpenWrt. **Entwicklungsstadium: ausschließlich für lokale
Tests** — keine Authentifizierung, keine Privileges, kein Rate Limiting,
kein Config-Hot-Reload, keine zusätzlichen Dependencies (nur Go-
Standardbibliothek).

Seit Task 03 wird das Upstream-Ziel nicht mehr per `--upstream` gesetzt,
sondern über eine JSON-Konfiguration mit mehreren Routen
(`--config <datei>`).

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
./gateway --config config.example.json
```

Einziger CLI-Parameter ist `--config` (erforderlich). Lausch-Adresse und
Routen kommen vollständig aus der Konfigurationsdatei.

## Konfigurationsformat

```json
{
  "listen": "127.0.0.1:8080",
  "routes": [
    {
      "prefix": "/llm",
      "upstream": "http://127.0.0.1:8888",
      "strip_prefix": false
    },
    {
      "prefix": "/asr",
      "upstream": "http://127.0.0.1:5092",
      "strip_prefix": true
    }
  ]
}
```

| Feld | Typ | Bedeutung |
|---|---|---|
| `listen` | string | Lausch-Adresse `host:port` (erforderlich, z. B. `127.0.0.1:8080`) |
| `routes` | array | mindestens eine Route (erforderlich) |
| `routes[].prefix` | string | Pfadpräfix, muss mit `/` beginnen |
| `routes[].upstream` | string | HTTP(S)-Origin, z. B. `http://127.0.0.1:8888` |
| `routes[].strip_prefix` | bool | Präfix aus dem Upstream-Pfad entfernen |

Unbekannte Felder (auf jeder Ebene) werden abgelehnt. Eine lauffähige
Vorlage liegt in `config.example.json` (wird bei jedem `go test` gegen
die Validierung geprüft).

## Routing-Regeln

- **Segmentgrenzen:** `/llm` matcht `/llm` und `/llm/v1/models`, aber
  nicht `/llmtest`.
- **Längstes Präfix gewinnt:** Bei mehreren passenden Routen wird die mit
  dem längsten Präfix genommen, egal in welcher Reihenfolge sie in der
  Datei stehen (die ReverseProxy-Instanzen werden einmal beim Programm-
  start erzeugt, nie pro Request).
- **Unbekannte Routen** → HTTP 404.
- **`strip_prefix: false`** erhält den vollständigen Request-Pfad;
  **`strip_prefix: true`** entfernt das konfigurierte Präfix; ein leer
  resultierender Pfad wird zu `/`.
- **Query-Parameter** bleiben in beiden Fällen unverändert erhalten.
- **Mehrdeutige Pfade** werden mit HTTP 400 abgelehnt, damit sie keine
  Routing-Grenzen umgehen können: Dot-Segmente (`.`/`..`, codiert oder
  nicht) und kodierte Trennzeichen (`%2F`, `%5C`, auch in Kleinbuchstaben
  sowie Backslashes im dekodierten Pfad). Doppelt kodiert wie `%252F`
  matcht kein Präfix und läuft ebenfalls ins Leere (404).

## Konfigurationsvalidierung

Fehlerhafte Konfigurationen brechen **vor** dem Start des Listeners mit
Exit-Code 1 ab. Geprüft werden u. a.:

- fehlende oder ungültige JSON-Datei (inkl. Leerdatei, Folge-Inhalte nach
  dem JSON-Objekt),
- unbekannte Konfigurationsfelder,
- leere Routenliste, fehlendes/leeres/ungültiges `listen`,
- doppelte Präfixe,
- ungültige Präfixe (kein führendes `/`, genau `/`, abschließendes `/`,
  codierte Zeichen, Leer-/Dot-/Leersegmente, Whitespace/Steuerzeichen),
- ungültige Upstream-URLs: erlaubt sind ausschließlich HTTP(S)-Origins
  ohne Credentials, Query, Fragment oder zusätzlichen Basispfad
  (`http://host` und `http://host/` sind gleichwertig).

## Tests

```sh
go test ./...
go test -race ./...
go vet ./...
```

Abgedeckt sind: Routing auf zwei Mock-Backends, exaktes Präfix-Matching
auf Segmentgrenzen, längstes passendes Präfix, 404 für unbekannte Routen,
Prefix-Stripping (inkl. leerer Restpfad → `/`), Erhalt der Query-Parameter,
Ablehnung mehrdeutiger/manipulierter Pfade sowie invalide
Konfigurationen (Tabellen Tests). Die bisherigen Forwarding-,
Streaming- und Cancellation-Tests aus Task 02 bleiben erhalten: GET mit
Query-Parametern, POST mit JSON-Body, Statuscode- und Binär-Passthrough,
SSE-Ohne-Pufferung (erster Event kommt an, **bevor** der Upstream den
Stream beendet), Client-Cancellation-Propagation und HTTP 502 bei nicht
erreichbarem Upstream.

## Verhalten

- Methode, URL-Pfad, Query-Parameter und Request-Body gehen **unverändert**
  an den Upstream (`httputil.NewSingleHostReverseProxy`, kein Director-Eingriff).
- Upstream-Statuscodes und Response-Bodies werden 1:1 durchgereicht.
- `FlushInterval = -1`: jeder Response-Write wird sofort geflusht — SSE-
  Events erreichen den Client ohne zusätzliche Pufferung.
- Client-Cancellation propagiert über den Request-Context an den Upstream
  (Standard-Verhalten von `ReverseProxy`, in Tests verifiziert).
- Nicht erreichbarer Upstream → HTTP 502 (Standard-`ErrorHandler`);
  mehrdeutiger Pfad → 400; keine Route → 404.

## Reihenfolge im Gateway-Plan

Task 01 (`docs/gateway/proxy-inventory.md`) → Task 02 (Forwarding-Grundgerüst)
→ **Task 03 (Service-Routing, dieses Modul)** → spätere Tasks:
Authentifizierung/Authorization, WireGuard.