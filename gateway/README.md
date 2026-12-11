<!-- pi-language: de -->
# Gateway — Minimaler Reverse-Proxy mit Service-Routing und API-Key-Auth (Task 04)

Eigenständiges Go-Modul (`gateway/`) für das künftige AI-Buddy Access
Gateway auf OpenWrt. **Entwicklungsstadium: ausschließlich für lokale
Tests** — keine Privileges, kein Rate Limiting, kein Config-Hot-Reload,
kein Key-Store-Hot-Reload, keine zusätzlichen Dependencies (nur Go-
Standardbibliothek).

Seit Task 03 wird das Upstream-Ziel über eine JSON-Konfiguration mit
mehreren Routen gesetzt (`--config <datei>`). Seit Task 04 authentifiziert
sich der Gateway vor dem Weiterleiten gegen einen SHA-256-Key-Store im
bestehenden AI-Buddy-Format.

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
Auch lokale produktive Key-Dateien (`keys.json`, `keys.*.json`,
`*.keys.json`) sind per `.gitignore` geschützt; committet ist nur
`keys.example.json`.

## Start

```sh
./gateway --config config.example.json
```

Einziger CLI-Parameter ist `--config` (erforderlich). Lausch-Adresse,
Key-Store und Routen kommen vollständig aus der Konfigurationsdatei.
Der Key-Store wird **einmal beim Programmstart** eingelesen; Änderungen
erstreckt nach einem Neustart.

## Konfigurationsformat

```json
{
  "listen": "127.0.0.1:8080",
  "keys_file": "keys.example.json",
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
| `keys_file` | string | Pfad zum Key-Store (erforderlich); relative Pfade werden relativ zur Konfigurationsdatei aufgelöst |
| `routes` | array | mindestens eine Route (erforderlich) |
| `routes[].prefix` | string | Pfadpräfix, muss mit `/` beginnen |
| `routes[].upstream` | string | HTTP(S)-Origin, z. B. `http://127.0.0.1:8888` |
| `routes[].strip_prefix` | bool | Präfix aus dem Upstream-Pfad entfernen |

Unbekannte Felder (auf jeder Ebene) werden abgelehnt. Lauffähige Vorlagen:
`config.example.json` und `keys.example.json` (beide werden bei jedem
`go test` gegen die Validierung geprüft).

## Key-Store (API-Keys)

Das Gateway verwendet das bestehende AI-Buddy-Format in einer auf
SHA-256 beschränkten Variante:

```json
{
  "version": 1,
  "default": "example-user",
  "keys": [
    {
      "label": "example-user",
      "sha256": "<64 Hexzeichen>",
      "created": "2026-12-11T00:00:00Z"
    }
  ]
}
```

- Ausschließlich SHA-256-Digests (64 Hexzeichen, Groß-/Kleinschreibung
  egal) werden akzeptiert; **Klartext-Keys (`value`-Feld) werden abgelehnt.**
- Eindeutige, nicht leere Labels; keine doppelten Digests.
- Vorhandene Metadaten (`default`, `created`, `rotated`) werden toleriert
  und ignoriert; `version` muss `1` sein.
- Ungültige oder nicht lesbare Key-Datei → Programmabbruch **vor** dem
  Listener-Start (Exit-Code 1).
- Ein gültiger leerer Key-Store (`"keys": []`) ist zulässig und verweigert
  sämtliche Zugriffe.
- Keys oder Digests werden nie in Logs oder Fehlermeldungen ausgegeben.

Der Beispiel-Digest in `keys.example.json` ist zufällig erzeugt; es gibt
bewusst keinen zugehörigen Klartext. Vor dem Einsatz durch einen echten
Store ersetzen (z. B. mit `proxy/buddy-keys.py` erzeugte Digests
übernehmen).

## Authentifizierung

Unterstützt werden die bisherigen AI-Buddy-Mechanismen:

- `Authorization: Bearer <key>` (Schema case-insensitive, RFC 7235)
- `X-API-Key: <key>`

Der SHA-256-Digest des übermittelten Keys wird gegen alle gespeicherten
Digests mit `crypto/subtle.ConstantTimeCompare` verglichen (kein Early
Exit). Mehrdeutige oder widersprüchliche Credential-Header werden
abgelehnt: mehrere Header pro Mechanismus oder Credentials über beide
Mechanismen gleichzeitig (auch ein unbrauchbarer `Authorization`-Header
neben einem brauchbaren `X-API-Key`).

Authentifiziert werden sämtliche Requests an konfigurierte Backend-Routen,
**bevor** der ReverseProxy aufruft. Fehlende oder ungültige Keys liefern
HTTP 401 mit dem AI-Buddy-Standardfehler und dem Challenge-Header
`WWW-Authenticate: Bearer realm="ai-buddy"`:

```json
{
  "error": {
    "message": "missing or unknown api key",
    "type": "invalid_request_error",
    "code": "invalid_api_key"
  }
}
```

Unbekannte Routen liefern weiterhin HTTP 404 (Routing geschieht vor der
Authentifizierung), mehrdeutige Pfade HTTP 400.

## Credential-Schutz

Vor der Weiterleitung werden `Authorization` und `X-API-Key` aus dem
Request entfernt — der externe API-Key erreicht niemals den Upstream.
Interne Identity- oder Privilege-Header sind bewusst **nicht**
implementiert.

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
- unbekannte Konfigurationsfelder, fehlendes/leeres `keys_file`,
- leere Routenliste, fehlendes/leeres/ungültiges `listen`,
- doppelte Präfixe,
- ungültige Präfixe (kein führendes `/`, genau `/`, abschließendes `/`,
  codierte Zeichen, Leer-/Dot-/Leersegmente, Whitespace/Steuerzeichen),
- ungültige Upstream-URLs: erlaubt sind ausschließlich HTTP(S)-Origins
  ohne Credentials, Query, Fragment oder zusätzlichen Basispfad
  (`http://host` und `http://host/` sind gleichwertig),
- ungültiger Key-Store (siehe Abschnitt oben).

## Tests

```sh
go test ./...
go test -race ./...
go vet ./...
```

Abgedeckt sind: Authentifizierung (gültiger Bearer-Key, gültiger
X-API-Key, fehlender Key, falscher Key, mehrdeutige/widersprüchliche
Credential-Header, leerer Key-Store, fehlende/ungültige Key-Datei,
ungültige Digests, Klartext-Keys, doppelte Labels/Digests, Entfernung der
Credential-Header vor der Weiterleitung — mit Mock-Backend-Absicherung,
dass bei abgelehnten Requests **kein** Upstream-Aufruf erfolgt),
Routing (zwei Backends, exaktes Präfix-Matching, längstes Präfix, 404,
Prefix-Stripping, Query-Erhalt, Ablehnung mehrdeutiger Pfade),
Forwarding (GET/POST, Statuscode- und Binär-Passthrough), SSE-Ohne-
Pufferung (erster Event kommt an, **bevor** der Upstream den Stream
beendet), Client-Cancellation-Propagation und HTTP 502 bei nicht
erreichbarem Upstream. Verwendet werden ausschließlich synthetische
Test-Keys.

## Verhalten

- Methode, URL-Pfad, Query-Parameter und Request-Body gehen **unverändert**
  an den Upstream (`httputil.NewSingleHostReverseProxy`, kein Director-Eingriff).
- Upstream-Statuscodes und Response-Bodies werden 1:1 durchgereicht.
- `FlushInterval = -1`: jeder Response-Write wird sofort geflusht — SSE-
  Events erreichen den Client ohne zusätzliche Pufferung.
- Client-Cancellation propagiert über den Request-Context an den Upstream
  (Standard-Verhalten von `ReverseProxy`, in Tests verifiziert).
- Nicht erreichbarer Upstream → HTTP 502 (Standard-`ErrorHandler`);
  mehrdeutiger Pfad → 400; keine Route → 404; fehlender/ungültiger Key →
  401.

## Reihenfolge im Gateway-Plan

Task 01 (`docs/gateway/proxy-inventory.md`) → Task 02 (Forwarding-Grundgerüst)
→ Task 03 (Service-Routing) → **Task 04 (API-Key-Authentifizierung, dieses
Modul)** → spätere Tasks: Privileges/Identity-Header, WireGuard.