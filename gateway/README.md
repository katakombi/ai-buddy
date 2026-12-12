<!-- pi-language: de -->
# Gateway — Minimaler Reverse-Proxy mit Service-Routing, API-Key-Auth, Route-Autorisierung, Authorization-Context, Client-IP, Ressourcen-Pools mit gewichteter Admission, HTTP-Härtung, Privacy-Logging und OpenWrt-Deployment (Task 13)

Eigenständiges Go-Modul (`gateway/`) für das künftige AI-Buddy Access
Gateway auf OpenWrt. **Entwicklungsstadium: ausschließlich für lokale
Tests** — keine zusätzlichen Dependencies (nur Go-Standardbibliothek),
kein Hot-Reload der Gateway-Konfiguration.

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
wirken. Seit Task 06a kann der Key-Store wiederverwendbare
Privilege-Profile enthalten, die einem Key über das optionale Feld
`profile` zugeordnet werden. Seit Task 06b wird die Autorisierung
durchgesetzt: Jede Route verlangt ein verpflichtendes
`required_privilege`, den die authentifizierte Identität exakt
(case-sensitiv) besitzen muss — sonst HTTP 403 ohne Upstream-Aufruf.
Seit Task 07 erhält der Upstream für authentifizierte und autorisierte
Requests zusätzlich einen vertrauenswürdigen Authorization-Context als
interne `X-AI-Buddy-*`-Header (siehe eigener Abschnitt). Seit Task 08
ermittelt der Gateway zusätzlich die vertrauenswürdige Client-IP
(unmittelbarer Absender oder, bei vertrauenswürdigen Proxys, `X-Real-IP`)
und gibt sie als `X-AI-Buddy-Client-IP` an den Upstream weiter. Seit Task 09
gattern Routen optional benannte Ressourcenpools und können Key-Store-Profile
relative Gewichte (`weight`) tragen; seit Task 10 verwaltet jeder Pool seine
Kapazität aus Token, Parallelitäts-Slots und Warteschlange in einem
integrierten Scheduler, der nach den Profilgewichten auswählen kann. Task 10a
vollendet den Scheduler: `fair_share_per_ip` wird als zweite Scheduling-Ebene
durchgesetzt (Round Robin zwischen den wartenden Client-IP-Gruppen eines Keys),
Queue-Größe und maximale Wartezeit sind pro Pool konfigurierbar, und der
Scheduler räumt geleerte Zustände sofort ab (siehe eigener Abschnitt).
Seit Task 11 härtet der Gateway die HTTP-Oberfläche für den Multiuser-
Betrieb: konfigurierbare Server-Timeouts und Größenlimits, explizit
konfigurierte Upstream-Transporte mit Verbindungs-Timeouts, Upload-
Grenzen pro Route, kontrollierte Fehlerantworten (502/504/413) und
Graceful Shutdown auf SIGINT/SIGTERM (siehe eigener Abschnitt).
Seit Task 12 protokolliert der Gateway optional jede Anfrage als eine
einzelne, datenschutzfreundliche JSON-Zeile (Access-Log) mit serverseitig
erzeugter Request-ID, einer einheitlichen Outcome-Taxonomie und ohne
sensible Daten; konfiguriert wird dies über den optionalen Abschnitt
`logging` sowie `http.upload_timeout_seconds` mit Routen-Override
(siehe eigener Abschnitt).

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
  "http": {
    "read_header_timeout_seconds": 10,
    "idle_timeout_seconds": 60,
    "max_header_bytes": 32768,
    "max_body_bytes": 33554432,
    "upload_timeout_seconds": 120,
    "shutdown_timeout_seconds": 30
  },
  "logging": {
    "level": "info",
    "requests": true,
    "client_ip": false
  },
  "routes": [
    {
      "prefix": "/llm",
      "upstream": "http://127.0.0.1:8888",
      "strip_prefix": false,
      "required_privilege": "service.llm",
      "resource_pool": "dialog"
    },
    {
      "prefix": "/asr",
      "upstream": "http://127.0.0.1:5092",
      "strip_prefix": true,
      "required_privilege": "service.asr",
      "resource_pool": "orchestrator",
      "max_body_bytes": 20971520,
      "upload_timeout_seconds": 300
    }
  ],
  "trusted_proxies": [
    "10.10.0.2/32"
  ],
  "resource_pools": {
    "dialog": {
      "requests_per_minute": 20,
      "burst": 2,
      "max_concurrent": 2,
      "max_queue_size": 16,
      "max_wait_seconds": 10
    },
    "orchestrator": {
      "requests_per_minute": 30,
      "burst": 2,
      "max_concurrent": 2,
      "max_queue_size": 8,
      "max_wait_seconds": 30
    }
  }
}
```

| Feld | Typ | Bedeutung |
|---|---|---|
| `listen` | string | Lausch-Adresse `host:port` (erforderlich, z. B. `127.0.0.1:8080`) |
| `keys_file` | string | Pfad zum Key-Store (erforderlich); relative Pfade werden relativ zur Konfigurationsdatei aufgelöst |
| `routes` | array | mindestens eine Route (erforderlich) |
| `http` | object | optionaler Härtungsabschnitt (seit Task 11): `read_header_timeout_seconds` (Standard 10), `idle_timeout_seconds` (Standard 60), `max_header_bytes` (Standard 32768), `max_body_bytes` (Standard 33554432), `upload_timeout_seconds` (Standard 120, seit Task 12), `shutdown_timeout_seconds` (Standard 30); explizite Werte müssen positiv sein, Timeouts dürfen den `time.Duration`-Bereich nicht überschreiten; fehlende Felder verwenden die Defaults |
| `logging` | object | optionaler Abschnitt für die Anfragenprotokollierung (seit Task 12): `level` (`debug`/`info`/`warn`/`error`, Standard `info`), `requests` (Access-Log pro Anfrage, Standard `true`), `client_ip` (Client-IP ins Access-Log aufnehmen, Standard `false`); ungültige Werte → Konfigurationsfehler vor dem Listener-Start |
| `routes[].prefix` | string | Pfadpräfix, muss mit `/` beginnen |
| `routes[].upstream` | string | HTTP(S)-Origin, z. B. `http://127.0.0.1:8888` |
| `routes[].strip_prefix` | bool | Präfix aus dem Upstream-Pfad entfernen |
| `routes[].required_privilege` | string | Erforderliches Privilege (verpflichtend, seit Task 06b); fehlt es, ist es leer oder ungültig → Konfigurationsfehler vor dem Listener-Start |
| `trusted_proxies` | array | optionale CIDR-Liste vertrauenswürdiger Proxys (seit Task 08); ungültige CIDRs → Konfigurationsfehler vor dem Listener-Start; fehlende oder leere Liste bedeutet: kein vertrauenswürdiger Proxy |
| `routes[].resource_pool` | string | optionaler Name eines `resource_pools`-Eintrags (seit Task 09); unbekannter Name → Konfigurationsfehler; ohne Pool bleibt die Route unbegrenzt |
| `resource_pools` | object | optionale Map Name → Kapazität (seit Task 09); `requests_per_minute` (Auffüllrate, 0 = unbegrenzt), `burst` (max. Kapazität, positiv wenn Rate-Limit aktiv), `max_concurrent` (max. parallel zugelassene Requests, seit Task 10 durchgesetzt, 0 = unbegrenzt); negative Werte → Konfigurationsfehler |
| `resource_pools[].max_queue_size` | int | optionale harte Obergrenze wartender Requests pro Pool (seit Task 10a); Standard 32; `0` deaktiviert das Warten (übersättigte Pools antworten sofort 429); negative Werte → Konfigurationsfehler; aus ihr wird die Identitäts-Grenze abgeleitet (die Hälfte der Queue, aufgerundet) |
| `resource_pools[].max_wait_seconds` | int | optionale maximale Wartezeit in der Queue (seit Task 10a); Standard 30; muss positiv sein (0 oder negativ → Konfigurationsfehler); nach Ablauf entfernt der Scheduler den Wartenden und antwortet 429; die Grenze betrifft ausschließlich die Queue, nicht die Upstream-Verarbeitung |
| `routes[].max_body_bytes` | int | optionales Upload-Limit dieser Route (seit Task 11), z. B. für Audio-/Bild-Uploads; muss positiv sein; fehlt das Feld, gilt das globale `http.max_body_bytes` |
| `routes[].response_header_timeout_seconds` | int | optionaler Überschreibung des Upstream-Antwort-Header-Timeouts dieser Route (seit Task 11); muss positiv sein; fehlt das Feld, gilt der Transport-Standard (120 s); für überschreibende Routen wird bei Bedarf eine zusätzliche Transport-Instanz gebaut |
| `routes[].upload_timeout_seconds` | int | optionaler Überschreibung des Upload-Deadlines dieser Route (seit Task 12); muss positiv sein; fehlt das Feld, gilt `http.upload_timeout_seconds` |

Unbekannte Felder (auf jeder Ebene) werden abgelehnt. Lauffähige Vorlagen:
`config.example.json` und `keys.example.json` (beide werden bei jedem
`go test` gegen die Validierung geprüft).

## Key-Store (API-Keys)

Das Gateway verwendet das bestehende AI-Buddy-Format in einer auf
SHA-256 beschränkten Variante, ergänzt um Privilege-Profile:

```json
{
  "version": 1,
  "default": "example-user",
  "profiles": {
    "standard": {
      "privileges": [
        "service.llm",
        "service.asr",
        "tool.time"
      ],
      "weight": 5,
      "fair_share_per_ip": true
    }
  },
  "keys": [
    {
      "label": "example-user",
      "sha256": "<64 Hexzeichen>",
      "profile": "standard",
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
- Eindeutige Labels im Format `[A-Za-z0-9_-]+` (R15 — da das Label
  wortgleich als `X-AI-Buddy-Principal` weitergereicht wird); keine
  doppelten Digests.
- Das optionale Feld `profile` verweist auf einen Namen aus dem
  `profiles`-Block; Keys ohne Profil bleiben gültig und besitzen keine
  Privileges. Verweise auf unbekannte Profile werden abgelehnt.
- Vorhandene Metadaten (`default`, `created`, `rotated`) werden akzeptiert
  und ignoriert; `created` und `rotated` sind Zeitstempel-Strings (so
  speichert sie `buddy-keys.py`), ein boolesches `rotated` wird abgelehnt;
  `version` muss `1` sein; leere Key-Listen sind zulässig.
- Objektfeldnamen mit Nicht-ASCII-Zeichen werden abgelehnt: `encoding/json`
  faltet Feldnamen per `unicode.SimpleFold` (z. B. ſ → s), `strings.ToLower`
  kann davon abweichen — der Gateway lehnt solche Feldnamen ab, statt zu
  raten, welche Faltung gilt. Werte wie Profilnamen dürfen weiterhin
  Nicht-ASCII enthalten; Key-Labels unterliegen seit R15 dem ASCII-Format.
- Ungültige oder nicht lesbare Key-Datei → Programmabbruch **vor** dem
  Listener-Start (Exit-Code 1).
- Ein gültiger leerer Key-Store (`"keys": []`) ist zulässig und verweigert
  sämtliche Zugriffe.
- Keys oder Digests werden nie in Logs oder Fehlermeldungen ausgegeben.

Der Beispiel-Digest in `keys.example.json` ist zufällig erzeugt; es gibt
bewusst keinen zugehörigen Klartext. Vor dem Einsatz durch einen echten
Store ersetzen (z. B. mit `proxy/buddy-keys.py` erzeugte Digests
übernehmen).

## Privilege-Profile (Task 06a)

Profile sind benannte, wiederverwendbare Privilege-Listen auf oberster
Ebene des Key-Stores (`profiles`). Pro Key ordnet das optionale Feld
`profile` ein Profil zu. Regeln:

- Privileges sind **case-sensitive** Strings im gemeinsamen Format (R14):
  `[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*` — durch Punkte getrennte Segmente
  aus Buchstaben, Ziffern, Unterstrichen und Bindestrichen. Leerzeichen,
  Steuerzeichen, Kommas, Wildcards und leere Segmente werden abgelehnt.
  Keine Wildcards, keine Vererbung zwischen Profilen.
- Leere Privilege-Listen sind zulässig (das Profil gewährt nichts); ein
  fehlendes `privileges`-Feld entspricht einer leeren Liste.
- Leere Privilege-Namen und exakt doppelte Privileges innerhalb eines
  Profils werden abgelehnt; denselben Namen in einem anderen Profil zu
  führen ist erlaubt.
- Leere Profilnamen werden abgelehnt.
- Profile werden **gemeinsam mit den Keys** gelesen, validiert und über
dasselbe `atomic.Pointer` ausgetauscht — es gibt nie einen Moment, in dem
Keys und Profile inkonsistent sind.
- Geladene Stores und Privilege-Slices sind immutable; mehrere Keys im
selben Profil teilen denselben (nie veränderten) Slice.
- Die Validierung durchläuft die Profile in sortierter Namensreihenfolge,
damit Fehlermeldungen deterministisch bleiben.

**Task 06a** löst die Zuordnung (Key-Identität + Privileges) bei
erfolgreicher Authentifizierung lediglich auf, durchsetzt sie aber noch
nicht; die Durchsetzung folgt mit Task 06b (Route-Autorisierung).
Identity- oder Privilege-Header gibt es weiterhin nicht.

## Route-Autorisierung (Task 06b)

Jede Route verlangt ein verpflichtendes `required_privilege`. Nach
erfolgender Authentifizierung und **vor** dem Upstream-Aufruf prüft der
Gateway, ob die authentifizierte Identität dieses Privilege besitzt:

- Exakter, **case-sensitiver** String-Vergleich gegen die Privileges des
  Profils des Keys. Keine Wildcards, keine impliziten Berechtigungen,
  keine Vererbung.
- Keys ohne Profil (oder mit leerem Privilege-Liste) besitzen keine
  Zugriffsrechte und werden abgelehnt.
- Es wird ausschließlich die bereits authentifizierte Identität aus
  demselben Key-Store-Snapshot verwendet — kein erneutes `active.Load()`
  und keine zusätzliche Abfrage des Key-Stores.
- Privilege-Namen unterliegen dem gemeinsamen Format (R14) aus den
  Privilege-Profilen; dieselbe Validierungsfunktion prüft Key-Store und
  Routenkonfiguration.

Statusverteilung:

| Situation | Antwort |
|---|---|
| Unbekannte Route | 404 |
| Fehlender oder ungültiger Key | 401 |
| Gültiger Key ohne das erforderliche Privilege | 403 |
| Gültiger Key mit erforderlichem Privilege | normales Forwarding |

HTTP 403 antwortet mit diesem Körper (ohne Challenge-Header — die
Credential war gültig, es fehlt allein das Privilege):

```json
{
  "error": {
    "message": "insufficient privileges",
    "type": "permission_error",
    "code": "insufficient_privileges"
  }
}
```

Abgelehnte Requests erreichen den Upstream nie (durch Test mit
zählendem Mock-Backend abgesichert). Bei überlappenden Präfixen
entscheidet das längste Präfix, welches Privilege verlangt wird: ein
Key mit dem Berechtigung des Elternpfads gelangt nicht in eine
Unterroute, die ein anderes Privilege verlangt, und umgekehrt.

## Authorization-Context (Task 07)

Für jeden Request, der Authentifizierung **und** Autorisierung
passiert hat, erhält der Upstream den autorisierten Kontext als drei
interne Header:

| Header | Inhalt |
|---|---|
| `X-AI-Buddy-Principal` | Label des authentifizierten Keys (Format `[A-Za-z0-9_-]+`, R15) |
| `X-AI-Buddy-Privileges` | vollständige Privilege-Liste des Keys, kommagetrennt ohne Leerzeichen; da die Route ein nicht leeres Privilege verlangt, enthält jeder weitergeleitete Request mindestens einen Eintrag |
| `X-AI-Buddy-Request-ID` | 16 Zufallsbytes aus `crypto/rand`, hexadezimal kodiert (32 Kleinbuchstaben), eindeutig pro Request — für Korrelation/Logging, **nicht** zur Authentifizierung |
| `X-AI-Buddy-Client-IP` | vertrauenswürdige Client-IP des Requests (Task 08); unveränderte Darstellung, IPv4-mapped IPv6 wird entmappt, keine /64-Aggregation (siehe Abschnitt Vertrauenswürdige Client-IP) |

Mechanik:

- Der Kontext wird im Handler aus **derselben** Key-Store-Snapshot-
  Identität gebaut, gegen die authentifiziert wurde — kein erneutes
  Laden des Key-Stores.
- Er reist **request-lokal** über `context.Context` zur `Rewrite`-
  Funktion des ReverseProxy; es gibt keine global veränderlichen
  Request-Daten.
- Die Header werden **in** `Rewrite` gesetzt, nachdem die
  Go-Standardbibliothek die Hop-by-Hop-Header entfernt hat: Ein
  manipulierter `Connection`-Header kann die erzeugten internen Header
  deshalb nicht wieder löschen (in Tests abgesichert).
- Sämtliche clientseitigen `X-AI-Buddy-*`-Header werden weiterhin
  entfernt (Task 04a); gefälschte Werte werden nie übernommen.
- Externe Credentials (`Authorization`, `X-API-Key`) und Digests
  erreichen den Upstream weiterhin nicht.
- Hot-Reload wirkt sofort auf neue Requests: geänderte Privileges
  erscheinen ab dem nächsten Request in `X-AI-Buddy-Privileges`
  (in `reload_test.go` abgesichert).

**Vertrauensmodell — ausdrücklich:** Backends dürfen diese Header
**ausschließlich von einem vertrauenswürdigen Gateway** akzeptieren.
Das Gateway entfernt clientseitige Kopien seiner eigenen Header, aber
dieser Schutz gilt nur für Requests, die durch das Gateway laufen: Wer
den Backend-Port direkt erreichen kann (fehlende Netzwerk-Trennung,
offener LoadBalancer, Sidecar ohne Firewall), kann die Header fälschen.
Der Backend muss daher sicherstellen, dass er nur vom Gateway erreichbar
ist (z. B. Binden an `127.0.0.1`/privates Interface, Firewall,
mTLS) — die Header selbst sind keine Authentifizierung.

## Vertrauenswürdige Client-IP (Task 08)

Grundlage für späteres Rate Limiting. Die Client-IP wird **vor** dem
Entfernen der eingehenden Forwarding-Header ermittelt:

1. Unmittelbarer Absender = Host-Teil von `RemoteAddr`.
2. Absender ist **kein** konfigurierter vertrauenswürdiger Proxy →
   ausschließlich die unmittelbare IP wird verwendet; sämtliche
   übermittelten Forwarding-Header werden ignoriert.
3. Absender **ist** vertrauenswürdiger Proxy (Treffer in einer
   `trusted_proxies`-CIDR, `net/netip`) → ausschließlich `X-Real-IP`
   wird verwendet. Der Header muss **genau eine** gültige IP-Adresse
   enthalten; fehlen, mehrfach (auch kommagetrennt) oder ungültig
   (inkl. Zonen-Identifier) → **HTTP 400 ohne Upstream-Aufruf**.

Weitere Regeln:

- `X-Forwarded-For` wird **nie** ausgewertet.
- IPv4-mapped IPv6-Adressen werden via `Unmap()` normalisiert
  (`::ffff:203.0.113.7` → `203.0.113.7`).
- Adressen mit Zonen-Identifier (`fe80::1%eth0`) werden abgelehnt.
- Authentication und Autorisierung laufen vor der Client-IP-Prüfung:
  ohne gültigen Key gibt es weiterhin 401, ohne Privilege 403; der 400
  trifft nur Requests, die sonst weitergeleitet worden wären.
- Die ermittelte Adresse reist im Authorization-Context als
  `X-AI-Buddy-Client-IP` zum Upstream; clientseitige Kopien werden
  weiterhin entfernt (Task 04a).
- Die tatsächliche IPv6-Adresse bleibt für die Weiterleitung unverändert
  erhalten — die /64-Aggregation (Task 10a) dient ausschließlich den
  internen Fair-Sharing-Gruppen und wird nicht auf
  `X-AI-Buddy-Client-IP` angewandt.

**Vertrauensmodell — ausdrücklich:** Der vertrauenswürdige Proxy muss
`X-Real-IP` **selbst setzen und clientseitige Kopien überschreiben**,
sonst kann er die von ihm gemeldete Client-IP nicht von einem
forgten Wert unterscheiden. Nur Proxys in `trusted_proxies` dürfen
`X-Real-IP` setzten; alle anderen Absender werden aus ihrer
unmittelbaren IP bestimmt, unabhängig von ihren Headern.

## Ressourcenpools, Profilgewichte & Scheduler (Task 09–10a)

Grundlage für die dynamische, gewichtete Ressourcenverteilung.

**Ressourcenpools** (Gateway-Konfiguration): Routen referenzieren über das
optionale Feld `resource_pool` einen benannten Pool; mehrere Routen können
denselben Pool verwenden und teilen sich dann denselben Kapazitäts-Scheduler.
Jeder Pool besitzt einen unabhängigen Kapazitätszustand. Routen ohne Pool
bleiben unbegrenzt. Unbekannte Pool-Referenzen sind Konfigurationsfehler
vor dem Listener-Start.

**Kapazitäts-Scheduler** pro Pool (nebenläufig sicher, ein gemeinsam
genutzter Mutex): Token-Zustand, Parallelitäts-Slots (`max_concurrent`)
und Warteschlange leben in **einer** Sperre — Token-Verbrauch,
Warteschlangen-Auswahl und Slot-Vergabe geschehen atomar zusammen, ohne
verschachtelte Locks und ohne redundante Kapazitätsprüfungen.

- Kontinuierliche Auffüllung mit `requests_per_minute` Tokens/Minute
  anhand verstrichener Zeit, initial vollständig gefüllt bis `burst`;
  eine Zulassung kostet einen Token und einen Slot, keine Akkumulation
  oberhalb von `burst`.
- Ist Kapazität frei, wird der Request sofort zugelassen; ist sie es
  nicht, **wartet** er in der Pool-Warteschlange, bis Token und Slot
  verfügbar werden — Erschöpfung führt seit Task 10 **nicht** mehr
  sofort zu 429.
- Die Wartezeit bis zum nächsten Token wird intern exakt als
  `time.Duration` geführt und speist einen einmaligen Weck-Timer; nur
  das `Retry-After`-Header rundet auf ganze Sekunden auf.
- `requests_per_minute: 0` bedeutet unbegrenzte Rate, `max_concurrent: 0`
  unbegrenzte Parallelität; ein Pool mit beiden Werten 0 erhält gar
  keinen Scheduler und bleibt unbegrenzt. Negative Werte sind
  Konfigurationsfehler.
- Die Prüfung erfolgt nach Authentifizierung, Autorisierung und
  Client-IP-Ermittlung unmittelbar vor dem Upstream-Aufruf: ungültige,
  nicht authentifizierte oder nicht autorisierte Requests erreichen den
  Scheduler gar nicht und verbrauchen daher keine Kapazität.
- **Gewichtete Auswahl (Defizit-Round-Robin):** Die nächste Zulassung
  geht an die Identität mit dem höchsten relativen Gewicht unter den
  Wartenden — jede Identität sammelt pro Runde Defizit-Gutschrift in
  Höhe ihres Profilgewichts, eine Zulassung kostet eine Gutschrift;
  die Round-Robin-Position und die Restgutschrift bleiben über
  einzelne Zulassungsentscheidungen hinweg erhalten (ohne diese
  Persistenz würde der Scheduler bei einzeln frei werdender Kapazität
  zu ungewichtetem Round Robin verfallen). Keys desselben Profils
  bleiben eigenständige Identitäten.
- **Fair Sharing pro Client-IP (Task 10a, zweite Ebene):** Ist das Profil
  eines Keys `fair_share_per_ip: true`, verteilt der Scheduler die
  Zulassungen innerhalb des Keys per Round Robin auf die wartenden
  Client-IP-Gruppen — FIFO innerhalb einer Gruppe. IPv4-Adressen stehen
  für sich, IPv6-Adressen werden auf ihr /64-Präfix aggregiert. Verwendet
  wird ausschließlich die vertrauenswürdig ermittelte Client-IP (Task 08);
  zusätzliche IPs erhöhen das Gesamtgewicht eines Keys **nicht**. So kann
  eine einzelne IP nicht dauerhaft alle Zulassungsmöglichkeiten ihres
  Keys belegen.
- **Queue-Konfiguration (Task 10a):** `max_queue_size` (Standard 32) ist
  die harte Obergrenze wartender Requests pro Pool; `0` deaktiviert das
  Warten — übersättigte Pools antworten dann sofort 429. `max_wait_seconds`
  (Standard 30, muss positiv sein) begrenzt die Wartezeit einzelner
  Requests: nach Ablauf werden sie entfernt und mit **HTTP 429** nebst
  `Retry-After` beantwortet, ohne Upstream-Aufruf. Die Grenze betrifft
  ausschließlich die Queue, nicht die anschließende Upstream-Verarbeitung
  oder SSE-Streams. Tritt der Timeout gleichzeitig mit einer Zulassung
  ein, gewinnt die Zulassung; der Slot wird genau einmal zurückgegeben.
- **Kein Queue-Bypass (R20):** Sofortige Zulassung erfolgt ausschließlich
  bei leerer Warteschlange. Sind bereits Requests eingereiht, läuft jede
  weitere Zulassung über den Scheduler — neue Requests können sich nicht
  vordrängeln.
- **Timer-Regeln (R21):** Ein Token-Timer wird gemieden, wenn sämtliche
  Verarbeitungsslots belegt sind; bei Slot-Freigabe wird der Token-Zustand
  aktualisiert und die Wartenden neu bewertet. Redundante Timer-Neustarts
  werden unterdrückt (ein früherer oder gleicher Weckzeitpunkt wird
  behalten).
- **Aufräumen historischer Zustände (R18/R19):** Identitäten und IP-Gruppen
  verlassen den Scheduler, sobald ihre Warteschlange leer ist — Maps und
  Round-Robin-Ringe wachsen nicht mit historischen Zuständen, und die
  Defizit-Gutschrift einer geleerten Key-Warteschlange wird verworfen:
  ein erneut aktiver Key beginnt ohne historisches Guthaben.
- **Feste Scheduling-Parameter pro Warteschlange (R22):** `weight` und
  `fair_share_per_ip` werden bei der Erstellung einer Key-Warteschlange
  gesnapshottet und bleiben bis zu ihrer Leerung konstant — auch wenn der
  Key-Store sie in der Zwischenzeit ändert. Die nächste neu angelegte
  Warteschlange verwendet die dann aktuellen Parameter. Bereits wartende
  Requests behalten außerdem ihren Authorization-Context (sie wurden vor
  dem Einreihen gegen den jeweiligen Store-Snapshot authentifiziert).
- **Warteschlangenschutz:** pro Pool höchstens `max_queue_size` wartende
  Requests (Standard 32), pro Identität höchstens die Hälfte davon
  (`ceil(size/2)`) — eine einzelne Identität kann die Warteschlange nicht
  dauerhaft blockieren, und mindestens die Hälfte bleibt für andere Keys
  verfügbar. Requests über eine dieser Grenzen erhalten **HTTP 429** mit
  statischer JSON-Fehlerantwort
  `{"error":{"message":"rate limit exceeded","type":"rate_limit_error","code":"rate_limit_exceeded"}}`
  und `Retry-After` als aufgerundete Anzahl Sekunden; kein Upstream-Aufruf.
  Mit den Standard-Grenzen ist die Identitätsgrenze die wirksame
  Schutzschicht; beide Grenzen bleiben Defense-in-depth.
- **Cancellation-Sicherheit:** Bricht der Client ab, bevor der
  Upstream-Aufruf startet, wird ein bereits vergebener Slot genau einmal
  zurückgegeben (admitted/released-Flags unter der Mutex) — kein Slot
  geht verloren, keiner wird doppelt frei gegeben; abgebrochene Wartende
  werden aus der Warteschlange entfernt.
- Der Scheduler-Zustand lebt mit den Routen und wird durch Key-Store-
  Reloads **nie** zurückgesetzt (testabgesichert).

**Profilgewichte** (Key-Store-Profile): optionale Felder `weight` (relatives
Gewicht, Wertebereich 1–100, **keine** Prozentangabe und **kein** festes
Rate Limit; fehlendes Gewicht entspricht 1, explizite 0 ist ungültig) und
`fair_share_per_ip` (optional, Standard `false`). Beide werden analog zu den
Privileges beim Laden aufgelöst, über den bestehenden atomaren Hot-Reload
ausgetauscht und sind mit dem geladenen Store unveränderlich; Keys desselben
Profils bleiben eigenständige Identitäten. Die Gewichte steuern seit Task 10
die gewichtete Auswahl der wartenden Identitäten (Defizit-Round-Robin);
`fair_share_per_ip` wird seit Task 10a als zweite Scheduling-Ebene durchgesetzt
(Round Robin zwischen den IP-Gruppen eines Keys, siehe oben). Änderungen von
`weight`/`fair_share_per_ip` wirken auf die nächste neu angelegte
Key-Warteschlange (R22).

## HTTP-Härtung & Lifecycle (Task 11)

**Server** (optionaler `http`-Abschnitt, Validierung vor dem
Listener-Start): `read_header_timeout_seconds` (Standard 10) begrenzt
das Warten auf vollständige Request-Header; `idle_timeout_seconds`
(Standard 60) begrenzt idle Keep-Alive-Verbindungen; `max_header_bytes`
(Standard 32768) — größere Requests beantwortet der Server selbst mit
HTTP 431 (zu beachten: Go erlaubt auf diese Grenze eine feste 4096-Byte-
Puffer hinaus);
`max_body_bytes` (Standard 33554432) ist das globale Upload-Limit;
`shutdown_timeout_seconds` (Standard 30) ist das Graceful-Shutdown-
Fenster. Explizite Werte müssen positiv sein und Timeouts den
`time.Duration`-Bereich nicht überschreiten. **Bewusst gibt es keinen
globalen `WriteTimeout` und keinen pauschalen Request-Timeout:** lange
SSE-Streams und langsame Uploads werden durch keine allgemeine Frist
abgeschnitten.

**Upstream-Transport:** Alle Upstream-Calls laufen über einen
gemeinsam genutzten, explizit konfigurierten `http.Transport` mit
TCP-Connect-Timeout 10 s, TLS-Handshake-Timeout 10 s, Response-Header-
Timeout 120 s, Idle-Connection-Timeout 90 s und Expect-Continue-Timeout
1 s. Connection Pooling und Keep-Alive bleiben aktiv; `HTTP_PROXY` und
`HTTPS_PROXY` werden **nicht** aus der Umgebung übernommen (das Proxy-
Feld ist bewusst nil). Der Response-Header-Timeout ist pro Route über
`response_header_timeout_seconds` überschreibbar; dafür wird nur bei
Bedarf eine zusätzliche Transport-Instanz gebaut. Bereits laufende
SSE-Streams haben keine pauschale zeitliche Begrenzung; Client-
Cancellation propagiert weiterhin zum Upstream.

**Upload-Grenzen:** Request-Bodies werden durch `max_body_bytes`
(bzw. `routes[].max_body_bytes`) begrenzt. Eine zu große **bekannte**
Content-Length wird mit HTTP 413 abgelehnt, **bevor** der Request in
die Scheduler-Admission gelangt. Unbekannte Content-Length und
Chunked-Requests werden beim Streamen über `http.MaxBytesReader`
begrenzt — ohne vollständige Pufferung im RAM, ohne temporäre Dateien
und ohne Body-Analyse. **Einschränkung:** Bei unbekannter Content-
Length können zum Zeitpunkt der Grenzüberschreitung bereits Teile des
Bodys zum Upstream übertragen worden sein; für diesen Fall wird keine
vollständige Upstream-Isolation versprochen.

**Fehlerbehandlung:** Ein eigener ReverseProxy-`ErrorHandler` ersetzt
die Standardantwort. Die Standardbibliothek ruft ihn nur auf, solange
noch keine Response-Header geschrieben wurden — eine zweite Fehler-
antwort nach Beginn eines Streams ist damit ausgeschlossen.

| Situation | Status | Fehler-Code |
|---|---|---|
| Upstream nicht erreichbar | 502 | `bad_gateway` |
| Upstream-Timeout vor Response-Beginn (Connect, TLS, Response-Header) | 504 | `gateway_timeout` |
| Body-Grenze überschritten (solange keine Antwort begann) | 413 | `request_too_large` |
| Shutdown läuft | 503 | `server_shutting_down` |

Alle Antworten sind statische JSON-Body-Texte im bestehenden Fehler-
format, ohne interne Adressen, Credentials oder detaillierte Netzwerk-
fehler; Request-Bodies und Authorization-Header werden nie geloggt.
Client-Cancellation beendet die Verarbeitung ohne Antwort. Das
strukturierte Request-Logging (Access-Log) wird in Task 12 beschrieben.

**Graceful Shutdown (SIGINT/SIGTERM):** Während des Shutdowns werden
keine neuen Requests mehr angenommen (HTTP 503), Wartende aus den
Scheduler-Queues werden kontrolliert mit 503 entlassen und keine neuen
Scheduler-Admissionen mehr erteilt. Laufende Requests bekommen das
konfigurierte Shutdown-Fenster zum Abschließen; nach Ablauf werden
verbleibende Verbindungen zwangsweise geschlossen, wodurch ihre
Upstream-Calls abgebrochen und Slots über den bestehenden
Cancellation-Pfad genau einmal freigegeben werden. Beim Abschluss
werden alle Scheduler-Timer gestoppt, der Key-Store-Reload-Worker
beendet kontrolliert und die Idle-Verbindungen der Upstream-Transporte
geschlossen. Mehrere Routen desselben Ressourcenpools teilen sich eine
Scheduler-Instanz und werden genau einmal geleert.

**Scheduler-Ergänzungen (R23–R26):** R23 begrenzt bei aktivem
`fair_share_per_ip` jede IP-Gruppe auf die Hälfte der Queue-Kapazität
ihres Keys (aufgerundet, mindestens 1) — bei sehr kleinen Queue-Größen
ist keine vollständige Platzreservierung für weitere Identitäten oder
IPs möglich. R24 entfernt geleerte IP-Gruppen vollständig aus `ipCount`
und `ipOrder`. R25 lässt Callbacks alter Token-Timer über eine Timer-
Generation unter der bestehenden Mutex außer Kraft wirken; Queue-Timeouts
bewerten den Token-Timer neu, insbesondere wenn die letzte Wartende
entfernt wurde. R26 konsolidiert die Queue-Entfernungslogik in einer
gemeinsamen Primitive (`detachEntryLocked`) und bereinigt Referenzen im
Backing Array.

## Privacy-Logging & Observability (Task 12)

Seit Task 12 protokolliert der Gateway optional jede Anfrage als genau
eine strukturierte JSON-Zeile auf `stderr` (kein Dateilog, keine
Rotation, keine externe Infrastruktur). Konfiguriert wird über den
optionalen Abschnitt `logging`:

| Feld | Typ | Bedeutung |
|---|---|---|
| `level` | string | `debug`, `info` (Standard), `warn` oder `error`; steuert die Schwelle des `log/slog`-JSON-Handlers |
| `requests` | bool | Access-Log pro Anfrage aktivieren (Standard `true`); `false` unterdrückt alle Request-Logs |
| `client_ip` | bool | Client-IP ins Access-Log aufnehmen (Standard `false`); nur bei expliziter Aktivierung |

**Request-ID (R27):** Zu Beginn der Request-Verarbeitung — vor Routing,
Authentifizierung und Scheduler — wird eine serverseitige Request-ID
(16 Zufallsbytes, hexadekodiert) erzeugt. Client-seitige IDs werden
ignoriert. Die ID wird als `X-AI-Buddy-Request-ID` an den Client
zurückgegeben, an den Upstream weitergeleitet und in jedem Log-Ereignis
der Anfrage geführt. Auch abgelehnte Anfragen (400/401/403/404/413/429/
503) tragen die ID.

**Access-Log:** Pro Anfrage entsteht genau ein Eintrag mit `request_id`,
`method`, `route` (nur das konfigurierte Präfix, nie der volle Pfad),
`resource_pool`, `principal`, `status`, `outcome`, `duration_ms`,
`queue_wait_ms`, `upstream_duration_ms` und `response_bytes`. Phasen,
die nicht gelaufen sind (z. B. `queue_wait_ms` ohne Pool), werden
weggelassen statt erfunden. Ein Status wird nur geloggt, wenn tatsächlich
eine Antwort gesendet wurde. Die Outcome-Taxonomie umfasst: `success`,
`bad_request`, `not_found`, `auth_error`, `authz_error`, `queue_limit`,
`queue_timeout`, `upload_limit`, `upload_timeout`, `upstream_error`,
`upstream_timeout`, `client_cancellation` und `shutdown`.

**Upload-Deadline (R28):** `http.upload_timeout_seconds` (Standard 120)
begrenzt ausschließlich die Phase des Body-Lesens und lässt sich pro
Route über `upload_timeout_seconds` überschreiben. Die Deadline wird mit
der ersten Body-Lesung nach der Scheduler-Admission gestartet (die
Queue-Wartezeit zählt nicht mit) und zurückgesetzt, sobald der Body
vollständig gelesen ist; Upstream-Verarbeitung und SSE-Antworten werden
nicht begrenzt. Bei Überschreitung wird der Upstream-Call abgebrochen
und, solange keine Antwort begonnen hat, HTTP 408 geantwortet; der Slot
wird über den bestehenden Cancellation-Pfad genau einmal freigegeben.

**Scheduler-Observability:** Auf `debug`-Stufe meldet der Scheduler pro
Pool die Anzahl laufender und wartender Requests sowie die Anzahl
wartender Identitäten (`snapshot()` unter der bestehenden Mutex, ohne
Blockade durch Log-Aufrufe). Es werden keine vollständigen Queue-Dumps
und keine historischen Statistiken geführt; es gibt keine laufenden
Hintergrund-Worker.

**Datenschutz:** Geloggt werden niemals API-Keys oder -Digeste,
Authorization-/Cookie-Header, Request-/Response-Bodies, Prompts oder
generierte Inhalte, volle URLs oder Query-Parameter noch beliebige
Client-Header. Die Client-IP erscheint nur bei aktivem
`logging.client_ip`. Netzwerkfehler werden nicht automatisch im Detail
protokolliert; auch Key-Store-Reload-Fehler enthalten keine sensiblen
Werte.

**Bekannte Einschränkung:** Die Upload-Deadline gilt ausschließlich der
Body-Lese-Phase und wird aufgehoben, sobald der Body vollständig gelesen
ist (erkannt am `EOF`); Upstream-Verarbeitung und Response-Streaming
(SSE) sind nicht der Deadline unterworfen — sie werden nach dem
vollständigen Upload nicht mehr begrenzt. Seit Task 13 (R30) wird die
Deadline über die Lese-Deadline der Verbindung
(`http.ResponseController.SetReadDeadline`) erzwungen, ohne dass dazu
ein Lese-Goroutine gestartet wird; läuft sie ab, antwortet der Gateway
unverzüglich mit 408 und gibt den Scheduler-Slot frei. Der eigene
HTTP-Client des Rufers gibt die 408-Antwort jedoch frühestens zum Ende
des Body-Schreibens frei (Standardverhalten von Go's `http.Client`);
die 408-Zeitpunkte werden daher serverseitig über das Access-Log
gemessen.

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
- Der Reload-Worker endet kontrolliert: Die Stop-Funktion schließt erst,
  wenn der Worker-Goroutine tatsächlich beendet ist (done-Channel, R12);
  mehrfaches Aufrufen ist idempotent. Profile werden zusammen mit den
  Keys mit ausgetauscht.
- Auch Privileges wirken ohne Neustart: Ein beim Reload entzogenes oder
  erteiltes Privilege ändert ab dem nächsten Request die
  Autorisierungsentscheidung (403 oder Forwarding).

Bewusst **keine** mtime-Optimierung und **kein** Filesystem-Watcher: Das
feste Intervall hält den Reload-Pfad identisch, ob sich etwas geändert
hat oder nicht.

## Authentifizierung

Unterstützt werden die bisherigen AI-Buddy-Mechanismen:

- `Authorization: Bearer <key>` (Schema case-insensitive, RFC 7235)
- `X-API-Key: <key>`

Der SHA-256-Digest des übermittelten Keys wird in einem einzigen
vollständigen Scan mit `crypto/subtle.ConstantTimeCompare` gegen alle
gespeicherten Digests verglichen (kein Early Exit, R13); der Index des
Treffers wird über `subtle.ConstantTimeSelect` konstantzeitmäßig
ermittelt. Bei erfolgreicher Authentifizierung stehen Key-Identität
(Label) und die Privileges des zugeordneten Profils zur Verfügung
(Task 06a); seit Task 06b prüft jede Route ihr `required_privilege`
dagegen (siehe Route-Autorisierung). Mehrdeutige oder widersprüchliche
Credential-Header werden abgelehnt: mehrere Header desselben Typs **oder**
Credentials über beide Mechanismen gleichzeitig — unabhängig von ihren
Werten (auch ein leerer Gegenpartner oder ein unbrauchbarer
`Authorization`-Header neben einem brauchbaren `X-API-Key`). Werte mit
eingebetteten Whitespace oder Kommata (zusammengefasste, kommagetrennte
Credentials) gelten ebensowenig als gültiger einzelner Key.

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
Authentifizierung), mehrdeutige Pfade HTTP 400. Ein gültiger Key ohne
das erforderliche Routen-Privilege erhält HTTP 403 (nach der
Authentifizierung, vor dem Upstream-Aufruf).

## Credential-Schutz

Vor der Weiterleitung werden `Authorization` und `X-API-Key` aus dem
Request entfernt — der externe API-Key erreicht niemals den Upstream.
Die einzigen neuen Header, die der Gateway selbst setzt, sind die drei
`X-AI-Buddy-*`-Header des Authorization-Context (Task 07); clientseitige
Kopien davon werden entfernt.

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

Der Upstream erhält seinen eigenen `Host`-Header (über `SetURL`). Neue
Header erzeugt der Gateway ausschließlich im Authorization-Context
(Task 07): `X-AI-Buddy-Principal`, `X-AI-Buddy-Privileges` und
`X-AI-Buddy-Request-ID` — gesetzt in der `Rewrite`-Funktion, nachdem die
Standardbibliothek die Hop-by-Hop-Header entfernt hat. Forwarding-Header
bleibt weiterhin keiner erzeugt. SSE-Streaming,
Cancellation-Propagation, Query-Erhalt und Prefix-Stripping bleiben
unverändert erhalten.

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

Profil-Tests (Task 06a): gültige Profile und ihre Zuordnung (inkl.
Case-Sensitivität und leerer/fehlender Privilege-Listen), Keys ohne
Profil, unbekannte Profilverweise, leere und doppelte Privileges,
fehlende/leere Profilnamen und falsche Profilstrukturen (table-driven
in `auth_test.go`); atomarer Reload geänderter Privileges sowie
ungültige Profilkonfiguration beim Reload (letzter gültiger Store bleibt
aktiv, HTTP-Verhalten unverändert — in `reload_test.go`). Der R12-
Regressionstest prüft deterministisch, dass nach Rückkehr der
Stop-Funktion keinerlei Reload-Aktivität mehr folgt (Reparatur der kaputten
Datei erzeugt keine Recovery-Meldung) und dass Stop idempotent ist.

Autorisierungs-Tests (Task 06b, `authz_test.go`): Zugriff mit passendem
Privilege, Zugriff ohne erforderliches Privilege (403 mit exaktem
Körper, ohne Challenge-Header), Key ohne Profil und Key mit leerer
Privilege-Liste, unterschiedliche Berechtigungen für unterschiedliche
Routen, Case-Sensitivität, überlappende Routen mit unterschiedlichen
Privileges (längstes Präfix entscheidet), beide Credential-Mechanismen
sowie 401 vor 403; ein zählendes Mock-Backend beweist, dass abgelehnte
Requests den Upstream nicht erreichen. Dazu das gemeinsame
Privilege-Format (R14) als Valid-/Invalid-Tabelle für Key-Store und
Routenkonfiguration. In `reload_test.go` zeigt
`TestKeyStoreReloadPrivilegeGrantAndRevoke`, dass ein Privilege per
Hot-Reload entzogen (403) und wieder erteilt (200) werden kann.

Authorization-Context-Tests (Task 07, `authz_test.go`):
`TestAuthorizationContextForwarding` prüft mit einem Header
aufzeichnenden Mock-Backend, dass der Upstream Principal und vollständige
Privilege-Liste erhält, unterschiedliche Keys unterschiedliche Kontexte
bekommen, gefälschte `X-AI-Buddy-*`-Header nicht übernommen werden, ein
manipulierter `Connection`-Header die erzeugten internen Header nicht
entfernen kann, Request-IDs gültig (32 Hexzeichen) und pro Request
eindeutig sind und kein Credential-Header den Upstream erreicht.
`TestKeyStoreReloadPrivilegeChangeReachesContext` (`reload_test.go`)
zeigt, dass eine Privilege-Änderung per Hot-Reload bei neuen Requests
korrekt weitergegeben wird. R15 liefert Label-Formatzeilen in
table-driven Invalid-Tests von `auth_test.go`.

Client-IP-Tests (Task 08, `clientip_test.go`): direkter IPv4-Client
(Absender-IP, gefälschtes `X-Real-IP` und `X-Forwarded-For` werden
ignoriert), direkter IPv6-Client über den IPv6-Loopback (übersprungen,
falls kein IPv6 verfügbar), vertrauenswürdiger Proxy mit gültigem
`X-Real-IP` (inkl. Unmapping IPv4-mapped IPv6, ignoriertem
`X-Forwarded-For`), manipulierter `Connection`-Header gegen
das erzeugte `X-AI-Buddy-Client-IP`, Tabelle aus fehlendem/leerem/
ungültigem/mehrfachem/kommagetrenntem `X-Real-IP` (jeweils 400,
Backend wird nie getroffen), Vorrang von Authentication vor der
Client-IP-Prüfung (401), CIDR-Parsing der Konfiguration
(`TestTrustedProxiesConfigParsing`) sowie gültige/ungültige
`trusted_proxies`-Zeilen in `config_test.go`.

Scheduler-Tests (Task 10, `scheduler_test.go`): Token-Lebenszyklus mit
expliziten Zeitwerten über eine injizierbare Uhr statt Sleeps (initial
voll, Verbrauch, Auffüllung, Burst-Obergrenze); exakte interne
Token-Wartezeit als `time.Duration` im Gegensatz zum aufgerundeten
`Retry-After`; unabhängige Scheduler-Zustände; nebenläufige Zulassungen
(exakt Burst-Zulassungen unter `-race`); Defizit-Round-Robin mit exakter
50:10-Verteilung für Gewichte 5:1 — auch mit `max_concurrent: 1`, wobei
eine Zulassung erst nach Freingabe des einzigen Slots erfolgt (explizite
Abdeckung von Review-Punkt 3); Warteschlangenschutz mit Identitätsgrenze
und harter Obergrenze (eigenen und Standard-Grenzen); Cancellation
(vor der Zulassung abgebrochene Wartende, Zulassung-gegen-Abbruch-Rennen über 100
Iterationen unter `-race` mit genau-einem-Release, Cancellation-Flood
mit sauberem Endzustand und gestopptem Timer — Review-Punkt 2); 429-
Schreibpfad (`TestWriteRateLimitError`).

Ressourcenpools-Tests (Task 09/10, `pool_test.go`): HTTP-Verhalten mit
Queue-Semantik — Zulassungen bis zur Burst-Kapazität, danach wartende
Requests bis zum nächsten Token (letztendlich alle 200), gemeinsamem
Scheduler mehrerer Routen desselben Pools, unabhängigen Pools über
blockierende Backends (ein blockierter Slot hält nur den eigenen Pool),
unbegrenzten Routen ohne Pool, 401/403 ohne Kapazitätsverbrauch und
Scheduler-Erhalt über einen Key-Store-Reload hinweg. Profilgewichte:
Auflösungstest (gültig, fehlend, `null`, Randwerte 1/100, Key ohne
Profil) plus Ungültig-Tabelle (0, 101, negativ, Bruch, Nicht-Zahl,
Nicht-Boolean) in `auth_test.go` und Gewichtwechsel per Hot-Reload in
`reload_test.go`; Pool-/R17-Konfigurationszeilen in `config_test.go`.

Task-10a-Tests: `fairshare_test.go` deckt die IP-Gruppen-Normalisierung
(IPv4 einzeln, IPv6 auf /64 aggregiert), die hierarchische Fairness
(Gewichte 2:1 zwischen Keys, exakte 8:4-Verteilung; Round Robin zwischen
den IP-Gruppen mit exakten Zählern), die Verhinderung von
Queue-Monopolisierung durch eine einzelne IP, zusätzliche IPs ohne
Gewichts-Boost, das Entfernen geleerter IP-Gruppen und Identitäten (R18),
die Zurücksetzung der Defizit-Gutschrift (R19), die Queue-Bypass-
Verhinderung (R20: der Wartende wird vor dem Neuankömmling zugelassen),
die Token-Auffüllung bei belegten Slots ohne Timer (R21), die fixierten
Scheduling-Parameter pro Warteschlange (R22), das globale Queue-Limit
mit drei Keys, den Wartezeit-Timeout (429 + `Retry-After`, Entry
entfernt) und die gegenseitige Exklusivität von Timeout und Zulassung.
`pool_test.go` prüft das Wartezeit-Timeout, die deaktivierte Warteschlange
(`max_queue_size: 0`) und die konfigurierbare Queue-Grenze über HTTP;
`config_test.go` die neuen Felder (Gültig-, Ungültig- und Default-Zeilen
inkl. abgeleiteter Identitäts-Grenze).

Task-11-Tests: `http_test.go` prüft die Header-Größenbegrenzung (431),
die Ablehnung zu großer bekannter Content-Length **vor** der Scheduler-
Admission (413, kein Wartenden, kein Upstream-Hit), die streaming-
Begrenzung unbekannter/Chunked-Bodies (413 + beim Upstream beobachtete
Trunkierung), das Routen-Override für Upload-Limits, den Upstream-
Response-Header-Timeout (504), den Upstream-Connect-Timeout gegen eine
gesperrte Adresse (504), das Überleben langer SSE-Streams bei kurzen
konfigurierten Server-Timeouts sowie die Fehlerhandler-Zuordnung
(Cancellation ohne Antwort, 413/504/502 mit statischen Bodies) als
Unit-Test. `config_test.go` deckt den `http`-Abschnitt (explizite Werte,
Defaults, Ungültig-Zeilen für nicht positive, überlaufende und unbekannte
Felder sowie Route-Overrides). `fairshare_test.go` enthält die
R23–R25-Regressionen (IP-Queue-Kappe, Entfernen historischer IP-Gruppen,
von Generationen entkoppelte Token-Timer-Callbacks und das Neubewerten
des Token-Timers beim letzten Queue-Timeout). Die Shutdown-Tests prüften
kontrolliertes Entlassen wartender Requests (503), Abschließen laufender
Requests im Fenster, erzwungenes Ende nach Ablauf, 503 für neue Requests
und die vollständige Timer- und Warteschlangen-Bereinigung.

Task-12-Tests: `logging_test.go` prüft das Access-Log pro Anfrage (alle
Felder, `route` nur als Präfix, weggelassene Phasen), die Request-ID-
Konsistenz zwischen Response-Header, Access-Log und beim Upstream
eingangem Header, die Request-ID auf abgelehnten Anfragen (401/403/404/
400/413/503), die Outcome-Taxonomie (`queue_limit`, `queue_timeout`,
`upstream_error`, `upstream_timeout`, `client_cancellation`), das
Unterdrücken bei `requests: false`, die Client-IP nur bei
`client_ip: true`, einen Scan auf sensible Daten im Log (keine Keys,
`Bearer`, Pfade oder Query-Parameter), das Debug-Level des Scheduler-
Status sowie die Upload-Deadline: langsamer Body → 408 nahe der Deadline
(gemessen über das Access-Log, da Go's `http.Client` die Antwort erst zum
Ende des Body-Schreibens freigibt), kein 408 nach vollständigem Body
(trotz langsamer Upstream-Antwort), Queue-Wartezeit zählt nicht zur
Deadline, Routen-Override und die Slot-Freigabe nach Ablauf. `config_test.go`
deckt den `logging`-Abschnitt (Defaults, explizite Werte, ungültige Level
und Typen).

`review_test.go` (Task 13) deckt die Review-Korrekturen R30–R33 ab: die
Upload-Deadline-Guard-Logik (bei `EOF` wird die Deadline aufgehoben und
`uploadExpired` bleibt false; ein Timeout-Read setzt `uploadExpired` und
lässt die bereits abgelaufene Deadline unverändert; wiederholte Reads
sind idempotent), dass `accessRecorder` informationale Statuscodes
(100–199, einschließlich `101 Switching Protocols`) nicht als finalen
Status protokolliert, sowie dass das Access-Log das **scheduler-
effektive** Gewicht meldet: eine Anfrage, die einer bestehenden Queue
mit älterem Snapshot beitritt, meldet das Snapshot-Gewicht und nicht ihr
eigenes – deterministisch auf Scheduler-Ebene und als HTTP-Test mit
Hot-Reload.

## Verhalten

- Methode, URL-Pfad, Query-Parameter und Request-Body gehen **unverändert**
  an den Upstream (`httputil.ReverseProxy` mit `Rewrite`/`SetURL`, kein
  Director-Eingriff).
- Upstream-Statuscodes und Response-Bodies werden 1:1 durchgereicht.
- `FlushInterval = -1`: jeder Response-Write wird sofort geflusht — SSE-
  Events erreichen den Client ohne zusätzliche Pufferung.
- Client-Cancellation propagiert über den Request-Context an den Upstream
  (Standard-Verhalten von `ReverseProxy`, in Tests verifiziert).
- Nicht erreichbarer Upstream → HTTP 502; Upstream-Timeout vor
  Response-Beginn → 504; überschrittene Body-Grenze → 413; Shutdown
  läuft → 503 — jeweils als statische JSON-Fehlerantwort ohne interne
  Details (eigener `ErrorHandler`, task 11); mehrdeutiger Pfad → 400;
  keine Route → 404; fehlender/ungültiger Key →
  401; gültiger Key ohne das Route-Privilege → 403 (ohne
  Upstream-Aufruf).
- Authentifizierte und autorisierte Requests tragen den
  Authorization-Context als interne `X-AI-Buddy-*`-Header zum Upstream
  (siehe Abschnitt Authorization-Context); abgelehnte Requests tragen
  keine.
- Die vertrauenswürdige Client-IP wird vor dem Header-Stripping
  ermittelt (unmittelbarer Absender oder `X-Real-IP` eines
  vertrauenswürdigen Proxys); fehlendes/mehrfaches/ungültiges
  `X-Real-IP` → 400 ohne Upstream-Aufruf.
- Pools mit Scheduler werden nach Auth/Authz/Client-IP unmittelbar vor
dem Upstream geprüft: sofortige Zulassung nur bei leerer Warteschlange
(kein Queue-Bypass), sonst Warteschlange bis Token und Slot frei werden;
Überschreitung der Queue-Grenzen oder abgelaufene maximale Wartezeit →
429 mit `Retry-After`. Abgelehnte und nicht authentifizierte Requests
erreichen den Upstream nicht. Innerhalb eines Keys mit
`fair_share_per_ip` rotates die Zulassung zwischen den wartenden
Client-IP-Gruppen (IPv6 auf /64 aggregiert, FIFO pro Gruppe).
- Uploads werden durch `max_body_bytes` (global oder pro Route)
  begrenzt: zu große bekannte Content-Length → 413 vor der Scheduler-
  Admission; unbekannte/Chunked-Bodies werden beim Streamen begrenzt
  (Teile können bereits beim Upstream sein — keine vollständige
  Isolation zugesichert). Es gibt keinen globalen `WriteTimeout`: lange
  SSE-Streams und langsame Uploads werden nicht durch eine Sammelfrist
  abgeschnitten.
- Die Upload-Deadline (`http.upload_timeout_seconds`, pro Route
  überschreibbar) begrenzt nur die Body-Lese-Phase (Start nach der
  Scheduler-Admission, Reset nach vollständigem Body); Überschreitung
  bricht den Upstream-Call ab und antwortet, solange keine Response
  begann hat, mit 408. Sie schneidet Upstream-Verarbeitung und SSE nicht
  ab.
- Seit Task 12 protokolliert der Gateway optional pro Anfrage genau eine
  JSON-Zeile (Access-Log) mit serverseitiger Request-ID und
  Outcome-Taxonomie; keine sensiblen Daten, Client-IP nur bei
  `logging.client_ip`. Auf `debug` meldet der Scheduler zusätzlich die
  Pool-Statistik (laufend/wartend/Identitäten).
- Auf SIGINT/SIGTERM: keine neuen Requests (503), Wartende werden mit
  503 entlassen, laufende Requests erhalten das Shutdown-Fenster, nach
  Ablauf werden Verbindungen erzwungen geschlossen; Scheduler-Timer und
  Reload-Worker stoppen, Idle-Upstream-Verbindungen werden geschlossen.

## OpenWrt-Deployment (Task 13)

Das Gateway läuft auf OpenWrt-Routern (Referenz: GL.iNet Flint 2 /
GL-MT6000, OpenWrt 21.02, aarch64) als statisch gelinktes ARM64-Binary.
Die Deployment-Dateien liegen in `deploy/openwrt/`:

- `ai-buddy-gateway.init` – procd-Init-Script für
  `/etc/init.d/ai-buddy-gateway`; startet das Binary mit `respawn`,
  leitet stdout/stderr (die JSON-Logs) an das System-Logging (logd)
  weiter und lässt den Dienst als `nobody`/`nogroup` laufen.
- `install.sh` – idempotente Installation (Binary, Konfigurations-
  verzeichnis, Init-Script). Kopiert `config.json` und `keys.json` nur,
  wenn sie fehlen (Updates überschreiben keine bestehende Konfiguration)
  und aktiviert **keinen** Autostart.
- `uninstall.sh` – stoppt und deaktiviert den Dienst und entfernt Binary
  und Init-Script; `/etc/ai-buddy-gateway` bleibt erhalten, außer bei
  Aufruf mit `--purge`.
- `README.md` – ausführliche Anleitung zu Installation, Update, Rollback
  und Sicherheitsgrenzen.

Pfade: Binary `/usr/bin/ai-buddy-gateway` (Modus `755`), Konfiguration
`/etc/ai-buddy-gateway/config.json` und `.../keys.json` (Besitz `root`,
Gruppe `nogroup`, Modus `640` – der Dienst kann die Schlüssel lesen aber
nicht verändern), Init-Script `/etc/init.d/ai-buddy-gateway`.

Ein dedizierter Systembenutzer lässt sich auf einer minimalen OpenWrt-
Installation nicht sauber anlegen (`busybox adduser -S` meldet
„no uids left", ein normales `adduser` vergibt eine reservierte UID).
Das Gateway läuft deshalb unprivilegiert als die vorhandenen Konten
`nobody`/`nogroup`; es werden keine zusätzlichen Pakete installiert.

Build des Deployment-Binaries (statisch, ARM64):

```sh
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 \
  go build -trimpath -ldflags="-s -w" -o ai-buddy-gateway .
```

Die Validierung erfolgte auf dem Flint 2 mit einer isolierten Testinstanz
auf `127.0.0.1` (freier Port, eigener Test-Key-Store, temporärer
Test-Upstream im LAN). Nach den Tests wurde die Testinstanz vollständig
entfernt. Produktionsdienste (Uberspace-Tunnel, Firewall, Python-Proxy,
ai.kombrink.page) wurden **nicht** angefasst; es gab keine öffentliche
Freigabe und keinen Autostart.

## Reihenfolge im Gateway-Plan

Task 01 (`docs/gateway/proxy-inventory.md`) → Task 02 (Forwarding-Grundgerüst)
→ Task 03 (Service-Routing) → Task 04 (API-Key-Authentifizierung) →
Task 04a (Review & Bugfixing R01–R08) → Task 05 (Key-Store-Hot-Reload) →
Task 06a (Privilege-Profile) → Task 06b (Route-Autorisierung) →
Task 07 (Authorization-Context) → Task 08 (Vertrauenswürdige Client-IP) →
Task 09 (Ressourcenpools & Profilgewichte) → Task 10 (Integrierte
Kapazitätsverwaltung & gewichtete Admission) → Task 10a (Scheduler-
Vervollständigung: Fair Sharing pro IP, Queue-Konfiguration, Wartezeit-
Timeout, Review-Korrekturen R18–R22) →
Task 11 (HTTP-Härtung & Lifecycle: Server-Timeouts, Upstream-
Transporte, Upload-Grenzen, kontrollierte Fehlerantworten, Graceful
Shutdown, Review-Korrekturen R23–R26) →
Task 12 (Privacy-Logging & Observability: Access-Log, Request-ID,
Upload-Deadline, Scheduler-Status, Review-Korrekturen R27–R29) →
**Task 13 (OpenWrt-Deployment & Validierung: statisches ARM64-Binary,
procd-Init-Script, isolierte Testinstanz auf dem Flint 2, Review-
Korrekturen R30–R33, dieses Update)**; danach WireGuard.