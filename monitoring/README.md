# Produktionsmonitor (ai.kombrink.page)

Ressourcenschonender Beobachtungsmonitor auf Uberspace (diphda), Task 14.0.
**Beobachtung only**: der Monitor startet, repariert oder konfiguriert nichts —
keine automatischen Neustarts, keine Eingriffe in Produktionssysteme.

## Checks

| Check | Intervall | Prüft | Erwartung |
|---|---|---|---|
| `https` | 30 s | TLS-validierter GET `/healthz` | 200 + `{"status":"ok"}` |
| `ui` | 60 s | GET `/` (HyoAI-Auslieferung) | 200 + `<title>` im Body |
| `api` | 60 s | GET `/llm/v1/models` | mit Key-Datei: 200 + Modellliste; ohne: **401 (Gate-Check)** |
| `inference` (optional) | 60 s | minimaler Chat-Completion | 200 — **standardmäßig deaktiviert** (GPU-Kosten) |

Eigenschaften: einzelne Schleife, sequentielle Checks (keine Überlappung),
begrenzte Timeouts (15 s Anfrage / 90 s Inferenz), TLS-Verifikation über
`ssl.create_default_context()`, keine Overlap-Dauerläufer, kein HTTP-Endpoint
(keine öffentliche Oberfläche), keine Neustarts.

## Redirect-Sicherheit (R43/R55, Task 15d.4)

Beide Monitore (Produktion und Staging) folgen Redirects nur mit einer
origin-sicheren Handler-Korrektur: Ein Redirect zählt nur dann als
same-origin, wenn Schema, Host und effektiver Port übereinstimmen. Bei
jeder Cross-Origin-Umleitung (fremder Host, abweichender Port oder ein
HTTPS-zu-HTTP-Downgrade) wird der `Authorization`-Header entfernt, bevor der
Request erneut gesendet wird — ein Monitoring-Credential kann so nie an eine
andere Origin gelangen. Parse-Fehler fallen safe aus (Credential verwerfen).
Der Staging-Monitor ist damit live; die Korrektur für den Produktionsmonitor
ist im Code vorbereitet und getestet, die Aktualisierung bzw. der Neustart
des Produktions-Monitors erfordert aber eine gesonderte Freigabe.

Der Staging-Monitor prüft die WebUI über den öffentlichen Check `webui`:
GET `/` ohne Zugangsdaten, Erwartung 200 + stabiles `<title>AI-Buddy`-Merkmal —
die WebUI wird öffentlich ausgeliefert (die frühere Basic-Auth-Sperre wurde
entfernt, öffentliche Erreichbarkeit wie die Produktions-WebUI), ein defektes
oder fehlendes WebUI bleibt so nicht unentdeckt. Der frühere authentifizierte
Check `webui_auth` (R54) entfiel mit der Basic-Auth-Sperre. Keine zusätzlichen
Zugangsdaten im Repository, in Kommandozeilenargumenten oder Logs; keine
Inferenzanfragen durchs Monitoring.

## Staging-Check `asr_health` (R99, Task 15f.4)

Der Staging-Monitor (`staging-monitor.py`) führt mit `asr_health` (Intervall
60 s wie `llm`) einen ressourcenschonenden ASR-Kettencheck aus: GET
`/asr/health` mit dem Staging-Key, Erwartung 200 +
`{"status":"healthy","ready":true}`. Der Request läuft über die /asr-Route
des Gateways (`strip_prefix`) zu Parakeets bestehendem GET `/health` — es
wird keine Audiodatei transkribiert, keine Inferenz ausgelöst und keine neue
Health-API installiert.

**Erkannte Fehler:** Ausfall der Kette Uberspace-Edge, serve-staging,
wireproxy, gateway oder WireGuard-Backend; fehlende oder falsche Gateway-Route;
fehlende `service.asr`-Berechtigung des Keys; Parakeet-Prozessausfall; nicht
geladenes Modell (`ready:false`); defekte JSON-Antwort.

**Nicht erkannte Fehler:** Der Check beweist nicht, dass eine Transkription
tatsächlich funktioniert (keine Audio-Verarbeitung, kein Modell-Lauf). Ein
erwartetes 401 ohne Key ist ausdrücklich **kein** Verfügbarkeitsbeweis für
Parakeet — der Check verwendet deshalb immer den Key und schlägt ohne
Key-Datei mit `config_error` fehl (fail closed). Der Produktionsmonitor
bleibt unverändert.

## Key-Politik (wichtige Entscheidung, task-Konformität)

Der Monitor läuft auf diphda; die produktiven API-Keys liegen auf gpu25.
Es wurde **kein produktiver Key nach diphda migriert** (Auftrag: keine Keys
erzeugen/rotieren/verändern; Key-Migration wäre ein eigenständiger
Betreiber-Entscheid). Standardbetrieb daher als **Gate-Check**: Der Monitor
erwartet `401` auf den authentifizierten Endpunkt und prüft damit TLS,
Erreichbarkeit, Proxy-Kette und dass der Key-Gate aktiv ist.

**Einschränkung:** Ein Gate-Check erkennt einen Ausfall von Gewell/hyoai-serve
**nicht** (das Gate antwortet vor dem Upstream). Für einen Vollcheck
(200 + Modellliste) muss der Betreiber entscheiden, einen Key sicher auf
diphda bereitzustellen:

```text
1. Key-Datei anlegen:  ~/etc/ai-buddy-monitor/api_key  (chmod 600, ein Key pro Zeile)
2. Monitor-neustart (Cron-Watchdog macht das automatisch in ≤ 1 Minute)
```

Der Monitor nutzt den Key ausschließlich im `Authorization`-Header und logged
ihn nie (verifiziert per Secret-Scan über Log-Verzeichnis und Config).

## Dateien (diphda)

| Pfad | Zweck |
|---|---|
| `~/ai-buddy-monitor/prod-monitor.py` | Monitor (Python 3.12, nur stdlib) |
| `~/ai-buddy-monitor/monitor-watchdog.sh` | Cron-Watchdog (jede Minute + `@reboot`) |
| `~/etc/ai-buddy-monitor/config.json` | Konfiguration (Intervalle, Timeouts, Key-Pfad, Inferenz-Schalter) |
| `~/etc/ai-buddy-monitor/api_key` | optional, 0600 — **nicht** angelegt (siehe Key-Politik) |
| `~/logs/ai-buddy-monitor/monitor.log` | menschenlesbar, größenbegrenzt (Tail-Rotation) |
| `~/logs/ai-buddy-monitor/events.jsonl` | JSONL: `monitor_start/stop`, `state_change`, `sample` |
| `~/logs/ai-buddy-monitor/state.json` | aktueller Snapshot pro Check (atomar geschrieben) |
| `~/logs/ai-buddy-monitor/last-check` | Watchdog-Heartbeat |
| `~/tmp/ai-buddy-monitor.pid` | PID-Datei des Watchdogs |

Ressourcen: ~19 MB RSS, ein Prozess, minimale CPU (Checks alle 30–60 s).

## Wiederverwendung für die Statistikseite

`events.jsonl` (zeitliche `sample`-Zeilen mit Status/Statuscode/Latenz pro
Check) und `state.json` sind ein stabiles, maschinenlesbares Format und können
direkt von der späteren Statistikseite gelesen werden (beide Dateien sind
größenbegrenzt; Langzeithistorie ggf. per externem Export/cron kopieren).

## Betrieb

- Start/Stop: via Cron-Watchdog (manuell: `~/ai-buddy-monitor/monitor-watchdog.sh`)
- logs einsehen: `tail -f ~/logs/ai-buddy-monitor/monitor.log`
- aktueller Zustand: `cat ~/logs/ai-buddy-monitor/state.json`
- Konfiguration ändert sich erst nach Monitor-Neustart (Watchdog: Prozess killen
  und einmal ausführen)