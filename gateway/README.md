<!-- pi-language: de -->
# Gateway — Minimaler Reverse-Proxy mit Service-Routing, API-Key-Auth und Key-Store-Hot-Reload (Task 05)

Eigenständiges Go-Modul (`gateway/`) für das künftige AI-Buddy Access
Gateway auf OpenWrt. **Entwicklungsstadium: ausschließlich für lokale
Tests** — keine Privileges, kein Rate Limiting, kein Config-Hot-Reload,
keine zusätzlichen Dependencies (nur Go-Standardbibliothek).

Seit Task 03 wird das Upstream-Ziel über eine JSON-Konfiguration mit
mehreren Routen gesetzt (`--config <datei>`). Seit Task 04 authentifiziert
sich der Gateway vor dem Weiterleiten gegen einen SHA-256-Key-Store im
bestehenden AI-Buddy-Format.

Das Härtungspaket Task 04a ergänzte: den ReverseProxy via `Rewrite`/`SetURL`
mit bereinigten Client-Headern (R01), die konservative Ablehnung
mehrdeutiger Pfade (R02), Fehlermeldungen ohne URL-Rückspiegelung (R03),
strikte JSON-Validierung inklusive doppelter Feldnamen (R04/R05/R07),
vereinachte Credential-Header-Prüfung (R06) und Absicherungen gegen
blockierende Tests (R08). Seit Task 05 wird der Key-Store zusätzlich
alle 5 Sekunden neu eingelesen, sodass Key-Änderungen ohne Neustart
wirken.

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
Der Key-Store wird beim Start validiert eingelesen und danach im
Hintergrund alle 5 Sekunden neu eingelesen (siehe „Key-Store-Hot-Reload“);
die Konfiguration selbst wird **nicht** hot-reloadet — dafür ist ein
Neustart nötig.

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
  egal) werden akzeptiert; **das `value`-Feld wird grundsätzlich abgelehnt
  — auch als leerer String oder `null`.**
- Die JSON-Validierung ist strikt: unbekannte Felder auf jeder Ebene werden
  abgelehnt; doppelte Feldnamen (case-insensitive gefaltet, wie `encoding/json`
  Felder zuordnet) sind ein Fehler.
- Eindeutige, nicht leere Labels; keine doppelten Digests.
- Vorhandene Metadaten (`default`, `created`, `rotated`) werden akzeptiert
  und ignoriert; `created` und `rotated` sind Zeitstempel-Strings (so
  speichert sie `buddy-keys.py`), ein boolesches `rotated` wird abgelehnt;
  `version` muss `1` sein; leere Key-Listen sind zulässig.
- Objektfeldnamen mit Nicht-ASCII-Zeichen werden abgelehnt: `encoding/json`
  faltet Feldnamen per `unicode.SimpleFold` (z. B. ſ → s), `strings.ToLower`
  kann davon abweichen — der Gateway lehnt solche Feldnamen ab, statt zu
  raten, welche Faltung gilt. Werte (Labels, Digeste) dürfen weiterhin
  Nicht-ASCII enthalten.
- Ungültige oder nicht lesbare Key-Datei → Programmabbruch **vor** dem
  Listener-Start (Exit-Code 1).
- Ein gültiger leerer Key-Store (`"keys": []`) ist zulässig und verweigert
  sämtliche Zugriffe.
- Keys oder Digests werden nie in Logs oder Fehlermeldungen ausgegeben.

Der Beispiel-Digest in `keys.example.json` ist zufällig erzeugt; es gibt
bewusst keinen zugehörigen Klartext. Vor dem Einsatz durch einen echten
Store ersetzen (z. B. mit `proxy/buddy-keys.py` erzeugte Digests
übernehmen).

## Key-Store-Hot-Reload (Task 05)

Nach dem erfolgreichen Start liest der Gateway die Key-Datei alle
**5 Sekunden** erneut ein (`keyStoreReloadInterval`). Änderungen an
Labels, Digesten oder die Ersetzung durch einen leeren Store wirken ohne
Neustart:

- Der aktive Store wird über einen `atomic.Pointer[keyStore]` ausgetauscht;
  jeder Request authentifiziert gegen **genau einen** konsistenten
  Snapshot — ein laufender Request wird durch einen Reload nie unterbrochen
  oder mitten im Lauf umgeschaltet.
- Geladene Stores sind immutable; ersetzt wird der aktive Store
  ausschließlich durch einen vollständig validierten neuen Store.
- Fehlende, nicht lesbare oder ungültige Dateien lassen den **letzten
  gültigen Store** aktiv (kein Fail-Open).
- Reload-Fehler werden **einmal pro Fehlerepisode** protokolliert (kein
  Log-Spam bei dauerhaft kaputter Datei) plus einmalig bei Wiederherstellung;
  die Meldungen nennen nur Pfade, Feldnamen und Labels, niemals Key-Material.
- Ein gültiger **leerer** Store verweigert nach dem Swap sämtliche weiteren
  Requests (401).
- Der Reload-Worker endet kontrolliert über ein Stop-Signal, wenn der
  Server beendet wird.

Bewusst **keine** mtime-Optimierung und **kein** Filesystem-Watcher: Das
feste Intervall hält den Reload-Pfad identisch, ob sich etwas geändert
hat oder nicht.

## Authentifizierung

Unterstützt werden die bisherigen AI-Buddy-Mechanismen:

- `Authorization: Bearer <key>` (Schema case-insensitive, RFC 7235)
- `X-API-Key: <key>`

Der SHA-256-Digest des übermittelten Keys wird gegen alle gespeicherten
Digests mit `crypto/subtle.ConstantTimeCompare` verglichen (kein Early
Exit). Mehrdeutige oder widersprüchliche Credential-Header werden
abgelehnt: mehrere Header desselben Typs **oder** Credentials über beide
Mechanismen gleichzeitig — unabhängig von ihren Werten (auch ein leerer
Gegenpartner oder ein unbrauchbarer `Authorization`-Header neben einem
brauchbaren `X-API-Key`). Werte mit eingebetteten Whitespace oder Kommata
(zusammengefasste, kommagetrennte Credentials) gelten ebensowenig als
gültiger einzelner Key.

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
  Routing-Grenzen umgehen können. Die Prüfung ist bewusst konservativ:
  Jede URL-Kodierung im Request-Pfad (auch harmlos wie `%41`) sowie ein
  literales `%` im dekodierten Pfad werden sofort abgelehnt — das deckt
  kodierte Trennzeichen (`%2F`, `%5C`), kodierte und doppelt kodierte
  Dot-Segmente (`%2E`, `%252E`) und kodierte Steuerzeichen in einem
  Raster ab. **Dokumentierte Einschränkung:** Pfade, die zwingend
  Prozent-Kodierung benötigen (z. B. escaped gesendete Nicht-ASCII-Zeichen),
  werden ebenso abgelehnt; rohe, unescapte Nicht-ASCII-Pfade bleiben
  routbar. Zusätzlich abgelehnt: doppelte Schrägstriche (`//`), Dot-Segmente
  (`.`, `..`), Backslashes, Whitespace und Steuerzeichen im dekodierten
  Pfad. Ohne Automatische Normalisierung — abgelehnt wird, nicht
  umgeschrieben.
- **Prefix-Stripping-Ergebnis:** Auch der nach `strip_prefix` verbleibende
  Pfad durchläuft die Ambiguitätsprüfung (Defense in Depth).

## Header-Bereinigung (Task 04a, R01)

Vor der Weiterleitung entfernt der Gateway sämtliche clientseitigen Header
folgender Kategorien — Names-Vergleich case-insensitiv:

- `Forwarded`
- `X-Forwarded-*` (alle, z. B. `X-Forwarded-For/-Host/-Proto/-Port/-Prefix`)
- `X-Real-IP`
- `X-AI-Buddy-*` (zukunftsfähige Identity-Header)
- `Authorization` und `X-API-Key` (die externen Credentials selbst)

Der Upstream erhält seinen eigenen `Host`-Header (über `SetURL`); es
werden **keine** neuen Forwarding-, Identity- oder Privilege-Header
erzeugt. SSE-Streaming, Cancellation-Propagation, Query-Erhalt und
Prefix-Stripping bleiben unverändert erhalten.

## Konfigurationsvalidierung

Fehlerhafte Konfigurationen brechen **vor** dem Start des Listeners mit
Exit-Code 1 ab. Geprüft werden u. a.:

- fehlende oder ungültige JSON-Datei (inkl. Leerdatei, Folge-Inhalte nach
  dem JSON-Objekt),
- unbekannte Konfigurationsfelder, doppelte Feldnamen (case-insensitive
  Gefaltung wie bei `encoding/json`), fehlendes/leeres `keys_file`,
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
Credential-Header inkl. leerer Gegenpartner und kommagetrennter
Credentials, leerer Key-Store, fehlende/ungültige Key-Datei, ungültige
Digests, `value`-Felder, doppelte Labels/Digests, unbekannte Felder,
Entfernen der Credential-Header vor der Weiterleitung — mit
Mock-Backend-Absicherung, dass bei abgelehnten Requests **kein**
Upstream-Aufruf erfolgt), Routing (zwei Backends, überlappende Routen
`/llm` und `/llm/admin`, exaktes Präfix-Matching, längstes Präfix, 404,
Prefix-Stripping, Query-Erhalt, Ablehnung mehrdeutiger Pfade inkl.
Doppel-Slashes und Mehrfach-Kodierung mit 400 und ohne Upstream-Besuch),
Header-Bereinigung (case-insensitive, Host-Header, unrelated Header
überleben), Forwarding (GET/POST, Statuscode- und Binär-Passthrough),
SSE-Ohne-Pufferung (erster Event kommt an, **bevor** der Upstream den
Stream beendet), Client-Cancellation-Propagation und HTTP 502 bei nicht
erreichbarem Upstream. Verwendet werden ausschließlich synthetische
Test-Keys.

Teststabilität (R08): Alle Channel-Lesungen sind über einen `waitFor`
Helper mit Timeout abgesichert; HTTP-Testrequests laufen über einen
Client mit fester Timeout; das SSE-Mock-Backend wird auch bei vorzeitigem
Testabbruch freigegeben (`sync.Once` + `t.Cleanup` + Context-Select);
Synchronisation erfolgt über Channels statt fester Wartezeiten. Die
Suite läuft unter `go test -count=20 -timeout=120s` stabil.

Hot-Reload-Tests (Task 05, `reload_test.go`): Hinzufügen/Entfernen/
Rotieren eines Keys ohne Neustart, Swap gegen einen gültigen leeren
Store, fehlende/ungültige Datei nach erfolgreichem Start (letzter gültiger
Store bleibt aktiv), Wiederherstellung nach Reload-Fehler, laufende
Requests werden durch einen Mid-Flight-Swap nicht abgebrochen, der
Hintergrund-Worker greift Dateiänderungen selbst auf und endet kontrolliert
(negatives Fenster nach Stop), Reload-Fehler werden genau einmal pro
Episode protokolliert, sowie ein Nebenläufigkeitstest (mehrere
Auth-Requests während des Worker-Churns zwischen gültigen, leeren und
ungültigen Stores — alle Antworten 200/401, unter `-race`). Die
Reload-Auslösung selbst wird direkt und deterministisch über
`reloadKeyStore` getestet; die Worker-Tests nutzen 5–10 ms Intervalle und
begrenzte Poll-Fenster.

## Verhalten

- Methode, URL-Pfad, Query-Parameter und Request-Body gehen **unverändert**
  an den Upstream (`httputil.ReverseProxy` mit `Rewrite`/`SetURL`, kein
  Director-Eingriff).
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
→ Task 03 (Service-Routing) → Task 04 (API-Key-Authentifizierung) →
Task 04a (Review & Bugfixing R01–R08) → **Task 05 (Key-Store-Hot-Reload,
dieses Update)** → spätere Tasks: Privileges/Identity-Header, WireGuard.