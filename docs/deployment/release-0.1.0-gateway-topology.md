# Release 0.1.0 — Gateway-Topologie mit zwei Instanzen (Teile 0.1.0-2 und 0.1.0-3)

Stand 2026-12-20. Dieser Abschnitt dokumentiert die neue Gateway-Topologie
für Release 0.1.0 und den Cutover-Runbook-Entwurf für Teil 0.1.0-6. Die
Backlog-Zeilen 0.1.0-2 bis 0.1.0-5 in `docs/backlog/staging-followups.md`
verweisen hierher.

## Topologie

| Komponente | Host | Port / Bind | Artefakte | Rollback |
| --- | --- | --- | --- | --- |
| Produktions-Gateway-Instanz | Flint 2 | `10.77.0.2:8888` | `/etc/ai-buddy-gateway/config-prod.json`, `keys-prod.json`, `gateway-auth-prod.txt` (alle 640 `root:nogroup`), Init `/etc/init.d/ai-buddy-gateway-prod`, Autostart `S99ai-buddy-gateway-prod` | Instanz stoppen und disabled; die Alt-Chain läuft bis dahin unverändert |
| Staging-Gateway-Instanz | Flint 2 | `10.77.0.2:9100` | `/etc/ai-buddy-gateway/config.json` (`llm-staging` jetzt `max_concurrent` 1, Backup `config.json.pre-pool1-*`) | Backup zurückspielen, Neustart |
| Inferenz-Adapter | gpu25 | `10.78.0.10:8886` | User-Unit `ai-buddy-adapter.service`, Code `~/ai-buddy-staging/app/inference_adapter.py`, Secret-Datei `~/ai-buddy-staging/config/gateway-auth.txt` (zwei Zeilen: Staging- und Produktions-Secret) | Vorangehenden Commit-Stand des Adapters erneut ausrollen und Unit neu starten |
| Produktions-Proxy-Instanz | diphda | `0.0.0.0:8885` (temporär; ab Cutover `8888`) | `~/ai-buddy-prod/` (0700): `serve-staging.py`, `hyoai/` (Site-Wurzeln direkt, nicht `out/`), `hyoai-config.json`, `keys.json` (0600), `mic/`, `watchdog.sh`; Logs `~/logs/ai-buddy-prod/`; Cron-Watchdog minute-genau und `@reboot` | Instanz stoppen und Cron-Zeile entfernen; der Web-Layer zeigt weiterhin auf die Alt-Chain |
| Wireproxy-Tunnels | diphda | `18888 → 10.77.0.2:8888`, `18889 → 10.77.0.2:9100` | `~/etc/wireproxy/wireproxy.conf` | unverändert; beide Tunnels bestanden schon, 18888 war bis dahin tot |
| Alt-Chain (bis Cutover) | gpu25 → diphda | autossh `-R 0.0.0.0:8888:localhost:8888`, Alt-Proxy gpu25:8888 | unverändert | ist selbst der Rollback-Pfad |
| Backends | gpu25 | gewell 8889, parakeet 5092, strata 8890 | unverändert | unverändert |

Der Web-Layer von `ai.kombrink.page` zeigt bis zum Cutover auf
diphda:8888 (autossh-Endpunkt); ab dem Cutover bindet die neue
Proxy-Instanz 8888 direkt (siehe Runbook unten).

## Keys, Secrets und Privilegien

- `keys-prod.json` enthält die acht alten Produktions-Keys (Digeste aus
  `~/ai-buddy/auth/keys.json` auf gpu25, keine Rotation) im Profil
  `llm-user` mit `service.llm`, `tool.time` und `service.asr` — die alten
  API-Keys bleiben damit auf der neuen Chain gültig.
- Ein `llm-only`-Test-Key (Profil `llm-only` ohne `service.asr`) diente
  der Verifikation des 403-Pfads auf `/asr` und wurde nach der
  Abnahme-Matrix am 2026-12-20 wieder entfernt (Digest aus
  `keys-prod.json`, Plaintext-Datei auf gpu25 gelöscht); der
  dauerhafte Betrieb benötigt ihn nicht. Der Monitor-Key `monitor`
  bleibt für die authentifizierten Monitoring-Checks bestehen.
- Secrets pro Gateway-Instanz: die Produktions-Instanz liest
  `gateway-auth-prod.txt`; die Adapter-Secret-Datei auf gpu25 führt beide
  Secrets als eigene Zeilen, `evaluate_trust` akzeptiert jedes davon.
- Dateien, die der Gateway-Prozess als `nobody/nogroup` liest, müssen
  `640 root:nogroup` sein; `0600 root:root` führte beim ersten Start in
  eine Crash-Loop (`permission denied` auf das Secret).

## Verifikation (2026-12-20)

Über den bestehenden Tunnel `18888` auf diphda, mit dem alten
Produktions-Key aus gpu25:

| Prüfung | Ergebnis |
| --- | --- |
| `/llm/v1/models` mit altem Key | 200 |
| `/llm/v1/models` ohne Key | 401 |
| `/asr/health` mit altem Key | 200 |
| `/asr/health` ohne Key | 401 |
| `/asr/health` mit `llm-only`-Key | 403 |
| `/llm/v1/models` mit `llm-only`-Key | 200 |

Der `llm-only`-Test-Key wurde nach der Abnahme-Matrix entfernt (siehe
oben); die 403-Prüfung ist damit historisch, der Prüfpfad lässt sich
mit jedem Key ohne `service.asr` wiederholen.

Staging nach dem Adapter-Rollout und der Pool-Senkung:
`/llm/v1/models` 200, `/asr/health` 200 mit Key und 401 ohne,
Chat 200; zwei parallele Chats beide 200, der zweite mit
`queue_wait_ms ≈ 525` (Nachweis von `max_concurrent` 1).

Neue Proxy-Instanz auf diphda:8885: `/` 200 mit Seed-Skript und
Mic-Tag, `/config.json` mit `modalities.audio: "off"` und ohne MCP-Server,
`/llm/v1/models` 200 mit Key und 401 ohne, `/asr/health` 200 mit Key,
`/mic/mic.js` 200, `/img/test.png` 404 (Flux zurückgestellt),
`/_status` 200 mit Key.

## Cutover-Ausführung (Teil 0.1.0-6, executed 2026-12-20)

Der Cutover wurde am 2026-12-20 ausgeführt; die Reihenfolge und die
Ergebnisse:

1. Pre-Checks auf dem temporären Port 8885 grün (Streaming, Chat,
   STT, Keys, Parallelbetrieb, Monitor, Staging, aibuddy4.me).
2. `sudo systemctl stop autossh-tunnel` auf gpu25: diphda:8888 frei.
3. Watchdog-Skript auf `--port 8888` gesetzt, die 8885-Instanz beendet,
   der Watchdog startete die Instanz auf 8888 (das Pfad-Muster matcht
   nicht am Port, daher manuelles Beenden der alten Instanz nötig).
4. Verifikation auf 8888 und über `https://ai.kombrink.page/`: alle
   Checks grün; die ausgelieferte index.html hat dieselbe md5 wie die
   Pre-Check-Baseline (`8556cf3c7e86f15137a551c6259273d4`).
5. `sudo systemctl disable autossh-tunnel`: Autostart aus, Unit bleibt
   gestoppt; Rollback = `enable` + `start` plus Zurücksetzen des
   Watchdogs auf 8885.
6. Canary-Phase bis 2026-12-22: nur Beobachtung, keine Änderungen.

Die Deprecation der Alt-Infrastruktur (`hyoai-proxy.service` auf gpu25)
folgt nach der Canary-Phase und separater Freigabe.

## Cutover-Runbook (Referenz, ausgeführt am 2026-12-20)

1. Freigabe des Betreibers einholen (Produktionswechsel).
2. Auf diphda: die Proxy-Instanz auf Port 8888 umziehen — Cron-Watchdog
   und `~/ai-buddy-prod/watchdog.sh` auf `--port 8888` setzen, Instanz
   neu starten.
3. Autossh-Reverse-Tunnel auf gpu25 stoppen (`-R 0.0.0.0:8888:...`), damit
   diphda:8888 frei wird; der Web-Layer zeigt unverändert auf 8888.
4. Verifikation: `https://ai.kombrink.page/` 200 mit Seed und Mic-Tag,
   Chat und Streaming, STT, `/_status`, Produktionsmonitor grün,
   aibuddy4.me unverändert.
5. Rollback: Proxy-Instanz stoppen, Autossh mit
   `-R 0.0.0.0:8888:localhost:8888` neu starten, Alt-Proxy gpu25:8888
   übernimmt wieder; keine Datenmigration nötig.
6. Hinweis: ab dem Cutover nutzen beide Gateways denselben Adapter; ein
   Adapter-Neustart berührt dann auch die Produktion und braucht Freigabe.

## Betriebsartefakte und Cron (diphda)

Beide Proxy-Instanzen auf diphda laufen ohne systemd, sondern unter
Cron-Watchdogs (jede Minute und `@reboot`, flock-geschützt):

| Instanz | Watchdog-Skript | Cron-Zeile |
| --- | --- | --- |
| Staging (`ai-buddy-staging`, Port 8887) | `~/ai-buddy-staging/watchdog.sh` (Repo: `staging/watchdog.sh`) | `* * * * * /home/kombrink/ai-buddy-staging/watchdog.sh >/dev/null 2>&1` + `@reboot` |
| Produktion (`ai-buddy-prod`, Port 8888) | `~/ai-buddy-prod/watchdog.sh` (Repo: `staging/watchdog-prod.sh`) | `* * * * * /home/kombrink/ai-buddy-prod/watchdog.sh >/dev/null 2>&1` + `@reboot` |
| Produktionsmonitor | `~/ai-buddy-monitor/monitor-watchdog.sh` (Repo: `monitoring/monitor-watchdog.sh`) | analog |
| Staging-Monitor | `~/ai-buddy-staging-monitor/staging-monitor-watchdog.sh` (Repo: `monitoring/staging-monitor-watchdog.sh`) | analog |
| Wireproxy-Tunnels | `~/bin/wireproxy-guard.sh` (Repo: `staging/wireproxy-guard.sh`) | `* * * * * /home/kombrink/bin/wireproxy-guard.sh >/dev/null 2>&1` + `@reboot` |

Das Produktions-Watchdog-Skript startet die Instanz mit
`--port 8888 --llm-upstream 127.0.0.1:18888` und den Pfaden
`~/ai-buddy-prod/hyoai`, `hyoai-config.json`, `keys.json`, `mic`; das
Staging-Watchdog ohne `--port` (Default 8887) und
`--llm-upstream 127.0.0.1:18889`. Beide sind über die Flag-Datei
`~/etc/<instanz>/llm-forward.enabled` schaltbar: ohne die Flag bleibt die
Statusseite erreichbar, `/llm/*` bleibt deaktiviert.

## Boot-Verhalten und Reboot-Simulation (2026-12-20)

### Boot-Pfad gpu25

- `wg-quick@aibuddy_backend.service` ist enabled; die Konfiguration liegt
  in `/etc/wireguard/aibuddy_backend.conf` (0600 root:root); der Link
  `aibuddy_backend` trägt 10.78.0.10/24. Am 2026-12-23 auf den Unterstrich
  vereinheitlicht (vorher `aibuddy-backend` auf gpu25, `aibuddy_backend`
  auf Flint 2): beide Seiten und die nft-Regeln nutzen jetzt denselben
  Namen.
- `aibuddy-isolation.service` (System, enabled) installiert die nft-Regeln
  und legt `/run/aibuddy-isolation.active` an, bevor `user@1000.service`
  startet; das `ExecStartPre` des Adapter wartet auf Adresse und Marker
  (30 s).
- Linger ist aktiviert (`Linger=yes`), damit User-Units zur Boot-Zeit
  starten: `gewell`, `parakeet`, `qwen4-35b`, `ai-buddy-adapter` und
  `hyoai-proxy` sind enabled; `strata.service` ist für den Boot
  **deaktiviert** (Entscheid 2026-12-20: `qwen4-35b.service` trägt Port
  8890, sonst konkurrieren beide Units zur Boot-Zeit um den Port);
  `autossh-tunnel.service` bleibt disabled (Rollback-Pfad).

### Boot-Pfade diphda und Flint 2

- diphda: zusätzlich zu den vier Watchdogs ein neuer Wireproxy-Guard:
  die Zeilen `* * * * *` und `@reboot` führen
  `/home/kombrink/bin/wireproxy-guard.sh >/dev/null 2>&1` aus (Repo:
  `staging/wireproxy-guard.sh`). Das Skript startet wireproxy nur, wenn es
  nicht läuft (`pgrep` stumm — ohne Umleitung landete jede Minute die PID
  in der Cron-Mail) und trunkiert `~/logs/wireproxy.log` ab 1 MiB. Die
  vorher inline in der Cron-Zeile verschachtelten Quotes waren die Ursache
  der Fehler-Mails vom 2026-12-20 (letzte Mail 18:42, danach stumm);
  die Skript-Form schließt diese Fehlerklasse aus. Ohne den Guard würde
  wireproxy (manuell gestartet am 2026-12-14) nach einem Reboot nicht
  zurückkommen; nach einem Neustart erholt sich die Chain in ~1–2 min
  (Endpoint-Lernung).
- Flint 2: `rc.d/S20network` (netifd, inklusive der WireGuard-Interfaces
  `uberspace` und `aibuddy_backend`, beide nicht disabled) läuft vor
  `S99ai-buddy-gateway` und `S99ai-buddy-gateway-prod`; beide Instanzen
  sind enabled und setzen `procd_set_param respawn` sowie
  `term_timeout 35`.

### Reboot-Simulation (ohne echten Reboot, 2026-12-20)

- gpu25: alle User-Units gestoppt und boot-gemäß gestartet. Grün nach
  ~10 s: gewell (8889), parakeet (5092), hyoai-proxy (8888); qwen4-35b
  (8890) nach ~65 s (Modellload); der Adapter läuft — lokale Proben
  beantworten 401, was die korrekte Trust-Antwort ist (der Adapter
  vertraut nur 10.78.0.1). `strata.service` bleibt inactive, keine
  Crash-Schleife.
- Flint 2: beide Gateways über die Init-Skripte gestoppt und über denselben
  Pfad wie zur Boot-Zeit gestartet; die Chain war nach 5 s grün (models
  200/401, asr 200); genau zwei Gateway-Prozesse mit korrekter Config.
- Wireproxy-Restart: nach einem Restart erholt sich die Chain in ~1–2 min
  (Endpoint-Lernung über die Keepalives von Flint); der Minutenguard
  startet nach einem Crash innerhalb einer Minute neu.
- Endverifikation nach beiden Simulationen: Monitor 5/5 Checks ok,
  `/llm/props` n_ctx 105216, Staging und Produktion 200, Gate 401/401/200.

### Echter gpu25-Reboot (2026-12-23): Einweg-Tunnel und PersistentKeepalive

- gpu25 wurde am 2026-12-23 ~07:55 echt gebootet; alle lokalen Dienste kamen
  hoch (wg-quick, Isolation, Adapter, gewell, parakeet, qwen4-35b).
- `ai.kombrink.page` blieb aber ~5–10 min unerreichbar: die WireGuard-Session
  zwischen Flint 2 und gpu25 war einweg tot. Flint 2 hielt den veralteten
  Peer-Endpoint von gpu25 (Quellport des wg-Sockets von vor dem Reboot);
  WireGuard lernt einen neuen Endpoint nur aus eingehenden Paketen, und nach
  dem Boot sendete auf gpu25 nichts Richtung Flint 2 (der Adapter ist
  passiv, der Peer auf gpu25 hatte kein `PersistentKeepalive`). Flint 2
  dattete ins Leere (Proben 000), während gpu25→Flint funktionerte.
- Besserung: das erste gpu25-eigene Paket (diagnostisches Ping ~08:04)
  aktualisierte Flints Endpoint; die Chain erholte sich danach von selbst,
  der öffentliche Endpunkt antwortete 200.
- Dauerhafte Lösung (Betreiberfreigabe 2026-12-23): `PersistentKeepalive = 25`
  im `[Peer]` von `/etc/wireguard/aibuddy_backend.conf` auf gpu25, angewendet
  per `wg syncconf` ohne Downtime. Danach sendet gpu25 alle 25 s Pakete,
  der Endpoint kann nie wieder altern und die Session bleibt warm. Die
  Config und ihr Apply brauchen root auf gpu25 (Datei 0600 root, Verzeichnis
  0700 root).
- Am selben Tag wurde auch Flint 2 echt gebootet: Rückkehr innerhalb des
  Reboot-Fensters (~2 min), beide Gateways über `rc.d/S99` hoch, Handshakes
  auf beiden Interfaces frisch, Gates 401/401/200/200, Chat 200 und Monitor
  5/5 (ein `api:fail` stammt aus dem Down-Fenster und war im nächsten
  Zyklus ok). Die Keepalives halten beide Tunnel in beide Richtungen warm.

## Logging und Request-Identitäten (R110, deployed 2026-12-23)

- Die interne Request-ID entsteht am Edge (diphda-Proxy, `uuid4`-hex) und
  reist als `X-AI-Buddy-Request-ID` zum Gateway; das Gateway adoptiert sie
  nur vom vertrauenswürdigen Hop (`trusted_proxies` `10.77.0.1/32` in
  beiden Gateway-Configs), sonst erzeugt es eine frische ID. Client-eigene
  `x-ai-buddy-*`-Header bleiben verworfen.
- Der Proxy löst die Client-IP auf (erster gültiger
  `X-Forwarded-For`-Wert, sonst der direkte Peer) und sendet sie als
  `X-Real-IP`; das Gateway nutzt sie als einzige Client-IP-Quelle für
  vertrauerte Absender.
- Die externe `X-BeaverNet-Request-Id` wird separat validiert (max. 64
  Zeichen, `[A-Za-z0-9._-]`) und als `beavernet_request_id` in Gateway und
  Adapter geloggt — nie als interne Identität.
- Proxy, Gateway und Adapter loggen mit ISO-8601-UTC-Millisekunden; der
  Proxy schreibt je Request eine Abschlusszeile (Status, Gesamtlaufzeit,
  `ab=1` bei Streaming-Abbruch), und das Request-Log rotiert
  writer-verwaltet (`--log-file`, `--log-max-bytes`, `--log-backups`),
  sodass die Watchdogs nicht mehr truncen.
- Das Gateway-Log erreicht gpu25 über OpenWrt-Remote-Syslog (UDP 5514 nach
  10.78.0.10); der Receiver (`~/ai-buddy-syslog/receiver.py`, User-Unit
  `ai-buddy-syslog-receiver`) persistiert nur Zeilen mit Tag
  `ai-buddy-gateway` von den erlaubten Absendern 10.78.0.1 und 127.0.0.1
  in ein rotierendes Archiv.
- Backups vor dem Rollout: `~/backups/server.log.{prod,staging}.pre-r110-*`
  auf diphda (inklusive der bisherigen unlinked Live-Streams über
  `/proc/<pid>/fd/1`), `/root/backups/ai-buddy-gateway.pre-r110-*`,
  `config*.json.pre-r110-*` und `logread-gateway.pre-r110-*.log` auf
  Flint 2, `inference_adapter.py.pre-r110-*` auf gpu25 und
  `prod-monitor.py.pre-r110-*` auf diphda.
- End-to-End-Nachweis (2026-12-23): dieselbe Request-ID erscheint in der
  Proxy-Abschlusszeile, im auf gpu25 persistierten Gateway-Log und in der
  Adapter-Zeile; der Monitor-Parser zählt das neue Format (Sample: 75
  Requests, 39 4xx).

## Bildgenerierung über Teveration (IMG-02, live 2026-12-23)

Kette: Frontend-Tool `generate_image` (statischer Provider
`frontend/lib/tools/image.ts`) → Diphda-Proxy-Weiterleitung `/images`
(`staging/serve-staging.py`) → Gateway-Route `/images` in beiden Gateway-
Configs (`strip_prefix`, Upstream `http://10.78.0.10:8188`,
`required_privilege service.llm`, `max_body_bytes 16777216`,
`response_header_timeout_seconds 180`) → Teveration-2-Serve-User-Unit auf
gpu25 (`~/.config/systemd/user/teveration-serve.service`, `--cpu --threads 6`,
Bind 10.78.0.10:8188, `Restart=always`, `Nice=10`).

Asynchrones Job-Design: Der Tool-Call antwortet sofort mit einem
clientseitig erzeugten Job-Id-Link; das Hintergrund-Job erzeugt das Bild
(oder einen Edit über den JSON-Body `{image, task, prompt}`) und legt das
PNG unter derselben Id über `POST /img/store` ab. Das Inline-Bild im Trace
lädt mit Retries nach (5/15/30 s) und fällt sonst auf einen Link zurück.
Grund: Teveration ist eine serielle CPU-Engine; eine Einzel-Erzeugung dauert
bei Idle rund 14 s, unter parallelen Modell-Schritten aber bis zu 80 s —
länger als das Frontend-Tool-Limit (60 s). Ein synchroner Call erzeugte
Timeout-Fehler und Modell-Retries (zwei Tool-Calls pro Anfrage).

Bild-Persistenz: `POST /img/store` ist Key-gated (derselbe KeyStore wie
`/_status`), nimmt base64-PNG oder Data-URLs an, schreibt atomar und hält
Retention (500 Dateien, 200 MiB, älteste zuerst); `GET /img/<id>.png` ist
öffentlich und nicht ratsbar (32 Hex), Cache-Header immutable. Der Store
akzeptiert eine optionale Client-Id, damit Link und Datei dieselbe Name
tragen.

Key-Stores: Die Proxy-Stores sind jetzt Supersets der jeweiligen Gateway-
Key-Sets (Staging +10 Keys, Produktion +`monitor`), weil `/img/store` über
den Proxy-KeyStore gated ist — Sitzungen mit Keys, die nur im Gateway-Store
liegen, würden sonst beim Storen mit 401 scheitern. Backups:
`keys.json.pre-img02sync-*` auf diphda.

Isolation: Die beiden `tcp dport 8188`-Regeln liegen im Repo
(`aibuddy-isolation.nft` plus Signatur-Liste in `aibuddy-isolation-apply`);
ihre Installation auf gpu25 ist ein Operator-Schritt (sudo install plus
Restart von `aibuddy-isolation.service`). Bis dahin ist 8188 im gesamten
Netz erreichbar, denn die Tabelle hat kein default-deny.

Rollback-Pfade: Code über den Git-Stand vor `8f362c2`, Frontend über
`hyoai.pre-img02-*`, Gateway-Configs über `config*.json.pre-img02-*`; die
Proxy-Scrippte auf diphda wird per Git-Wiederherstellung zurückgeholt.

Verifikation (2026-12-23): Ende-zu-Ende auf Staging und Produktion
(Tool-Call, Freigabe, Inline-Bild 512×512 im Trace, Link 200), Edits über
die JSON-API 200, `/images` mit 401 ohne und 200 mit Key auf beiden Ketten,
Monitor 5/5.

## Model-Discovery-Isolation und Adapter-Refusal (R120/R121, vorbereitet 2026-12-27)

Grundlage ist die retrospektive Incident-Analyse vom 27.12.2026: 21 von 22
BeaverNet-Outage-Fenstern wiesen Sättigung des Inferenz-Pools auf (Probe
`GET /llm/v1/models` erhielt 429 `queue_timeout` nach 10 s oder sofort 429
`queue_limit`), und der Adapter produzierte 114 Traceback-Zeilen
`AttributeError: 'Refusal' object has no attribute 'headers'`, die als
Gateway-502 `upstream_error` sichtbar wurden.

**R120 (nur Konfiguration):** Die Gateway-Routenauflösung matcht nach längstem
Präfix (`matchRoute`), daher genügt eine zusätzliche Route vor der bestehenden
`/llm`-Route, ohne Code-Änderung:

```json
{"prefix": "/llm/v1/models", "upstream": "<wie /llm>", "strip_prefix": false,
 "required_privilege": "service.llm", "resource_pool": "models",
 "upstream_secret_file": "<wie /llm>"}
```

Die `upstream_secret_file` ist in den lebenden Configs Pflicht: ohne sie
verweigert der Adapter die Route mit 401 „gateway secret missing" (bei der
Ausrollung am 27.12.2026 zuerst beobachtet und anschließend ergänzt).

mit dem leichtgewichtigen Pool

```json
"models": {"requests_per_minute": 60, "burst": 8, "max_concurrent": 2,
           "max_queue_size": 8, "max_wait_seconds": 5}
```

`strip_prefix` bleibt `false`: ein Request exakt auf dem Präfix würde sonst
auf einen leeren Pfad strippen; der Adapter akzeptiert den geprefixten Pfad
wie heute über `/llm`. Authentifizierung, `required_privilege` und Rate-Limit
galten weiter; ein ausgefallener Upstream wird weiterhin durchgereicht (kein
statisches 200). Regressionstests: `gateway/route_isolation_test.go`
(saturierter Inferenz-Pool, voll belegte Queue, Upstream-Fehler).

**R121 (Adapter):** `RefusalResponse` ersetzt die inline-`Refusal`-Klasse; die
Sendepfad-Lesearten `headers` und `read(size)` stehen jetzt zur Verfügung,
`content-length` hält den Body am Exakt-Längen-Zweig, und die Refusal-Zeile
folgt R110 (UTC-ms-Stempel, Request-ID, BeaverNet-ID). Status, Fehlerstruktur
und die Unterscheidung 400/503/502/504 bleiben unverändert; R100 wird nicht
angefasst.

**Deployment-Reihenfolge (je ein Gate, Freigabe erforderlich):**

1. Staging-Gateway-Config um Route und Pool erweitern (`config.json`-Backup
   unter `/root/backups/`), Staging-Instance neu starten (staging-only).
2. Verifikation auf Staging: `/llm/v1/models` 200 während laufender Chats;
   429-Verteilung beobachten.
3. Adapter auf gpu25 aktualisieren (geteilte Instanz: Backup
   `inference_adapter.py.pre-r121-<ts>`, Restart ist produktionswirksam);
   R100-Präsenz vorher prüfen (`kv_budget.py` unverändert).
4. Produktions-Gateway-Config (`config-prod.json`) erweitern, Produktions-
   Instance neu starten (nach Freigabe).

**Rollback:** Config-Backups zurückspielen und die jeweilige Instance neu
starten; Adapter über `inference_adapter.py.pre-r121-<ts>` zurück.

**Ausrollung 2026-12-27 (freigegeben):** Staging-Config um Route und Pool
`models-staging` erweitert, Staging-Instance neu gestartet (`20:42:18Z`); Adapter auf gpu25 auf R121 gebracht und neu gestartet
(`20:44:04.292Z`, geteilte Instanz); Produktions-Config um Route und Pool
`models-prod` erweitert, Produktions-Instance neu gestartet —
**Produktionsaktivierung `2026-12-27T20:44:52.852Z`** (`gateway listening`,
`routes:4`, `keys:10`, pid 31048; SIGTERM der alten Instanz
`2026-12-27T20:44:22.842Z`, Drain bis zum Neustart). Funktionsprüfung je
Stufe: 401 ohne Schlüssel, 200 mit `data`-Liste, Streaming-Chat 200,
Request-Id-Korrelation Proxy↔Gateway, keine neuen Exceptions; der Monitor
zeigte während des Produktions-Neustarts einen einzigen `timeout`-Fail
(21:45:02+0100) und war ab 21:45:48+0100 wieder 5/5 ok. Canary-Beobachtung
48 h unter realer BeaverNet-Last ab 2026-12-27T20:44:52Z.

**Canary-Vorschlag:** Nach jedem Gate 24–48 h beobachten: Anteil
„Could not be reached" bei BeaverNet, 429-Rate auf `/llm/v1/models`,
Monitor-Checks 5/5 und Abwesenheit von `AttributeError` im Adapter-Journal.

## Offene Punkte

- Der Cutover (0.1.0-6) ist am 2026-12-20 ausgeführt (siehe oben);
  0.1.0-7 und 0.1.0-8 sind erledigt, 0.1.0-9 folgt nach Canary-Ende
  (~2026-12-22) und Betreiberfreigabe.
- Flux und MCP bleiben zurückgestellt; die Produktions-Config der neuen
  Chain trägt weder den MCP-Server `images` noch Bild-/Audio-Suggestions.