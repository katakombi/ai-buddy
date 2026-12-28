# Changelog

Alle relevanten Änderungen an AI-Buddy. Format angelehnt an
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/), die Versionierung
orientiert sich an [SemVer](https://semver.org/lang/de/).

## [Unreleased]

### Added

- Bildgenerierung als Toolcall (IMG-02): Teveration 2 als CPU-Bild-Engine auf
  gpu25 (User-Unit `teveration-serve`, 6 Threads), Gateway-Route `/images` in
  beiden Configs, persistente `/img`-Ablage mit Retention auf diphda und
  Frontend-Tool `generate_image` als asynchrones Hintergrund-Job mit
  nachladendem Inline-Link; löst die zurückgestellte FLUX-Bildgenerierung ab,
  die Alt-Chain bleibt Rollback-Pfad.
- Reserved-Growth-Shadow-Evaluation (R130): der Adapter parst
  `gewell:kv_cache_reserved_growth_bytes` (GPU-Tier) und berechnet die native
  Reservierungsformel (`base − reserved_growth`, Tokens aufgerundet) parallel
  zur R100-Formel; nur die bisherige Formel wird angewendet, der Shadow
  erscheint ausschließlich in der R110-Budget-Zeile (`reserved_growth_bytes=`
  und `reserved_tokens=`, `shadow_raw_cap=` und `shadow_effective_cap=` sowie
  `admitted=`/`shadow_admitted=` mit Kategorien `same`/`diff`/
  `rejected-admitted`/`admitted-rejected`/`rejected-both`/`missing`/
  `invalid`). Fehlende und ungültige (inkonsistente) Metriken werden
  unterschieden; keine zusätzlichen Metrics-Abfragen, keine Änderungen an
  TTL oder Retry-Verhalten.
- Model-Discovery-Isolation (R120): eigene Gateway-Route `/llm/v1/models` mit
  leichtgewichtigem `models`-Pool, damit Modelllistenabfragen nicht mehr um
  Inferenz-Slots und -Queue-Plätze konkurrieren (429 queue_timeout/queue_limit
  bei gesättigtem `llm`-Pool); Authentifizierung, Privileg und Rate-Limit
  bleiben erhalten, Upstream-Fehler werden weiterhin durchgereicht.

### Fixed

- Adapter-Refusal-Pfad (R121): ein generisches 400 des Upstreams lief in ein
  `AttributeError: 'Refusal' object has no attribute 'headers'` und tötete die
  Verbindung, bevor der Body den Client erreichte (Gateway sah 502
  upstream_error); `RefusalResponse` stellt jetzt Status, Fehlerstruktur,
  `content-length` und die R110-Logzeile bereit. Die R100-KV-Budget-Semantik
  bleibt unverändert.

## [0.1.0] - 2026-12-20

Erster offizieller Release nach der Produktionsmigration auf die neue
Gateway-Architektur. **Release-Charakter: privater Launch mit bestehenden
API-Keys, keine öffentliche Selbstregistrierung.**

### Added

- Zwei unabhängige Go-Gateway-Instanzen auf Flint 2 (Produktion
  `10.77.0.2:8888`, Staging `10.77.0.2:9100`) mit getrennten Configs,
  Key-Stores, Gateway-Secrets und Ressourcenpools; der Inferenz-Adapter auf
  gpu25 akzeptiert eine Secret-Liste und vertraut damit beiden Gateways
  (`adapter/inference_adapter.py`, Commit `0b620c5`).
- Produktions-Proxy-Instanz auf diphda (`~/ai-buddy-prod`, Port 8888) mit
  eigenem Config-File, Key-Store, Mic-Verzeichnis und Cron-Watchdog;
  Cutover von `ai.kombrink.page` am 2026-12-20 (Blue-Green mit
  Rollback-Pfad über den deaktivierten autossh-Tunnel).
- `/props`-Synthese und Budget-Cap im Inferenz-Adapter; der Frontend-Context-
  Horizon wird aus der echten Gewell-Kapazität abgeleitet.
- Produktionsmonitor: Checks für das Authentifizierungs-Gate ohne Key
  (401) und den authentifizierten ASR-Health-Endpunkt; jedes Sample-Event
  trägt passive Log-Statistiken (`log_stats`: Request-Anzahl, 4xx/5xx).
- Key `pat` (volles Profil) und Key `monitor` (Monitoring-Checks) im
  Produktions-Key-Store; die acht alten Produktions-Keys bleiben gültig.
- Deployment-Artefakte für die zweite Gateway-Instanz
  (`gateway/deploy/production/`), Produktions-Watchdog-Skript
  (`staging/watchdog-prod.sh`) und dokumentierter, reproduzierbarer
  HyoAI-Build (`docs/design/website.md`).
- Hostbezogene Sicherungen der neuen Architektur mit MANIFEST und
  dokumentierten Restore-Schritten (`docs/deployment/backup-restore.md`).
- Aktuelle Produktionsbaseline (`docs/deployment/production-baseline.md`)
  und überarbeitete `README.md` sowie `AGENTS.md`-Abschnitt zu geteilten
  Backends und getrennten Gateway-Instanzen.

- Lückenloses Request-Logging (R110): interne Request-ID am Edge erzeugt
  und über vertrauenswürdige Hops weitergereicht, externe BeaverNet-ID
  separat validiert und als `beavernet_request_id` geloggt, ISO-8601-UTC-
  Millisekunden-Zeitstempel in Proxy-, Gateway- und Adapter-Logs, Status und
  Gesamtlaufzeit nach Request-Abschluss inklusive Streaming-Abbrüchen,
  rotierendes Request-Log mit konfigurierbaren Limits statt destruktiver
  Truncation, UDP-Syslog-Receiver auf gpu25 für das Gateway-Log und
  korrigierter Monitor-Parser; die Client-IP reist als `X-Real-IP` vom
  Edge, beide Gateway-Configs tragen `trusted_proxies` für die
  ID-Adoption.

### Changed

- Der WireGuard-Backbone-Interface-Name ist auf gpu25 von
  `aibuddy-backend` auf `aibuddy_backend` vereinheitlicht (wie auf
  Flint 2); nft-Regeln, Start-Gate und Doku folgen demselben Namen.
- `scripts/config-deploy.py`: Produktionsziel ist jetzt
  `diphda:~/ai-buddy-prod/hyoai-config.json`; die Basis-Config trägt die
  gemeinsamen Werte (`mcp: null`, `modalities.audio: off`, `seedVersion: 4`,
  gekürzte Vorschlagslisten), Staging-Abweichungen liegen in
  `config/staging.overrides.json`; Regressionstests für Ziele, deaktivierte
  Features und Deployment/Rollback je Umgebung.
- Staging-LLM-Pool auf `max_concurrent 1` gesenkt (Produktion 2);
  Überprovisionierung bewusst beibehalten.
- ASR-Route in beiden Gateways mit `required_privilege service.asr` und
  16-MiB-Body-Limit; unauthentifizierter Zugriff bleibt 401.
- Doku: `README.md` beschreibt die neue Architektur; die Monolith-/
  autossh-Darstellung ist als historisch gekennzeichnet;
  `docs/deployment/config-management.md` und
  `docs/deployment/release-0.1.0-gateway-topology.md` aktualisiert.

### Deprecated

- Python-Monolith `proxy/hyoai-serve.py` und der autossh-Reverse-Tunnel:
  bis zum Ende der Canary-Phase (2026-12-22) als Rollback-Pfad aktiv,
  danach kontrollierte Stilllegung nach Betreiberfreigabe.

### Removed

- Nichts entfernt: Bildgenerierung, MCP-Integration und Audio-Anhänge
  bleiben für diesen Release zurückgestellt (Config ohne `mcp`-Server,
  `modalities.audio: off`); Reaktivierung nur per expliziter
  Basis-Config-Änderung.

### Changed

- Boot-Garantie für gpu25 und Flint 2: Boot-Pfade inventarisiert und ohne
  echten Reboot simuliert; `qwen4-35b.service` trägt Port 8890 zur Boot-Zeit
  (`strata.service` für den Boot deaktiviert); Wireproxy auf diphda erhält
  einen Cron-Guard (pro Minute plus `@reboot`, begrenztes Log).

### Fixed

- KV-Budget-Gate zählt verdrängbare Idle-Cache-Blöcke
  (`gewell:kv_cache_reclaimable_bytes`, R100) in die Budgetbasis, begrenzt
  auf die physikalische Kapazität in Tokens; fehlende oder ungültige Metriken
  behalten die alte Basis (rückwärtskompatibel). Die Logzeile führt alte
  (`free~=`) und neue (`base~=`) Basis sichtbar. Staging verifiziert
  2026-12-23; Produktionsrollout offen bis zur Freigabe.
- Config-Schema-Konflikt: `modalities.audio` wurde als String `"off"`
  ausgeliefert, das HyoAI-Schema erwartet jedoch ein Boolean. Das fehlerhafte
  Feld ließ die gesamte Konfigurationsnormalisierung scheitern, leerte die
  Modellliste und zeigte irreführende Meldungen („Dieses Modell ist nicht
  mehr in der Konfiguration“, „Kein Modell verfügbar“). In beiden Umgebungen
  durch den Boolean-Wert `false` ersetzt; der Deploy-Validator lehnt
  nicht-Boolean-Werte in `modalities` jetzt vor jedem Fernschreiben ab, und
  Regressionstests prüfen die generierten Configs gegen das HyoAI-Schema
  (Task 0.1.0-RC1).
- Nach einem gpu25-Reboot konnte der WireGuard-Tunnel zwischen Flint 2 und
  gpu25 einweg tot bleiben, bis ein gpu25-eigenes Paket den veralteten
  Peer-Endpoint auf Flint 2 aktualisierte. Behoben mit
  `PersistentKeepalive = 25` auf der gpu25-Seite (Betreiberfreigabe
  2026-12-23, siehe `docs/deployment/release-0.1.0-gateway-topology.md`).

### Known limitations

- Queue-Wartezeit, Prefill/Decode-Geschwindigkeit, Cache-Hit-Rate und
  Engine-Uptime sind von diphda aus nicht erreichbar; Langzeitaggregation
  liegt im Backlog (Abschnitt 8.5).
- Eine Adapter-Instanz dient beiden Gateways; ein Adapter-Neustart wirkt
  sich auf beide Umgebungen aus.
- Die Gateway-Config hat keinen Hot Reload; der Key-Store lädt alle 5 s nach.
- Der Next.js-Build unterscheidet sich zwischen Builds nur durch die
  zufällige Build-Id; die Chunk-Hashes sind identisch (Reproduzierbarkeit
  verifiziert 2026-12-20).