<!-- pi-language: de -->
# R207 — Cutover Readiness, Integration und Rollback (gpu25 → aibuddy)

<!--
Dieser Bericht dokumentiert die Vorbereitung der Produktionsmigration von gpu25
auf aibuddy OHNE produktiven Traffic umzuleiten. Er ist secretfrei.
-->

## 0. Readiness-Status

**Status: PASS für die Cutover-Vorbereitung — mit dokumentierter Rollback-
 Einschränkung.** Die beiden freigabepflichtigen Schritte (UDP-5514-Isolation und
 Reboot-Test) wurden vom Betreiber freigegeben und sind bestanden.

Die aibuddy-Seite (gewell, adapter, parakeet, syslog) ist vollständig
funktionsfähig und boot-persistent. Die neue Gateway-Konfiguration ist vorbereitet,
laufzeit-validiert und NICHT aktiviert. gpu25, die produktiven Gateway-Routen und
Uberspace wurden nicht geändert.

**Wichtige Einschränkungen:**

1. **Rollback-Ziel gpu25 ist für die LLM-Strecke degradiert.** gpu25 `gewell
   :8889` ist derzeit DOWN (kein Listener); nur strata `:8890` läuft. Die gpu25-
   Adapter-Kette (→ gewell :8889) ist damit nicht funktionsfähig. Ein echter
   Rollback würde einen gpu25-gewell-Neustart erfordern (Freigabe + gpu25-
   Änderung, in R207 verboten).
2. **pve-prod (192.168.0.158) SSH verweigert** (publickey,password). Ein VM-
   Backup (vzdump) von aibuddy kann vom Assistenten nicht erstellt werden und
   muss vom Betreiber auf pve-prod ausgeführt werden.
3. **diphda `wg.key` hat Rechte 664** (zu offen) — Betreiber-Hinweis zur
   Härtung auf 600.

## 1. Gateway-Konfiguration

### 1.1 Live-Base (`/etc/ai-buddy-gateway/config-prod.json`, Flint 2)

| Route | Upstream (live) | Pool | Privilege |
| --- | --- | --- | --- |
| `/llm` | 10.78.0.10:8886 | llm-prod | service.llm |
| `/llm/v1/models` | 10.78.0.10:8886 | models-prod | service.llm |
| `/asr` | 10.78.0.10:5092 | stt-prod | service.asr |
| `/images` | 10.78.0.10:8188 | — | service.llm |

`trusted_proxies` 10.77.0.1/32; `keys-prod.json` 10 Einträge; Secrets in
`gateway-auth-prod.txt` (nicht ausgegeben).

### 1.2 Neue Kandidaten-Konfiguration (`docs/deployment/r207/config-prod-aibuddy.json`)

- `/llm` und `/llm/v1/models` → `10.78.0.11:8886`
- `/asr` → `10.78.0.11:5092`
- `/images` → **unverändert** `10.78.0.10:8188` (gpu25, Teveration; Entscheidung
  offen)
- Authentifizierung (`upstream_secret_file`), Privileges, Resource Pools,
  KV-Budgetierung und Rate Limits **unverändert**.
- Diff = ausschließlich drei Upstream-Wechsel (siehe `git diff` / Snapshot).

### 1.3 Validierung

- JSON-Syntax gültig; Schema-Feld-Check gegen `RouteConfig`/`Config` bestanden.
- **Laufzeit-Test (isoliert):** Gateway-Binary mit der neuen Konfiguration auf
  `127.0.0.1:9200` gestartet → `gateway listening routes=4 keys=10`; `/llm/v1/
  models` und `/asr/health` ohne Key → 401 (Auth erzwungen, Routen verdrahtet);
  Instanz beendet und bereinigt. Produktive Instanz (8888) unberührt.
- **NICHT produktiv aktiviert.**

### 1.4 Syslog-Befund

Das Gateway-Schema nutzt `DisallowUnknownFields()`; `LoggingConfig` kennt nur
`level`, `requests`, `client_ip` — **kein Syslog-Feld**. Ein hinzugefügtes
`syslog`-Feld würde die Konfiguration ablehnen. Das Syslog-Ziel (10.78.0.11:5514/
UDP) ist daher **kein** Gateway-Config-Einstellpunkt, sondern das Flint-2-Log-
Forwarding; es wird in Task 3a als freigabepflichtige Router-Änderung vorbereitet.

### 1.5 Verbleibende gpu25-Abhängigkeit

`/images` (Teveration 8188) bleibt auf gpu25, bis die Bildgenerierungs-
Entscheidung (Task 5a) fällt. Solange diese Route besteht, ist gpu25 nicht
vollständig ablösbar.

## 2. Uberspace

- **Keine direkte gpu25-Abhängigkeit.** `hyoai-config.json` (prod und staging)
  nutzt relative `baseUrl: /llm`; die Proxies laufen über wireproxy
  (`AllowedIPs 10.77.0.2/32` → Flint-2-Gateway), nicht direkt zu gpu25.
- Legacy-Proxy/HyoAI auf gpu25 ist die stillgelegte Alternative, wird von
  Uberspace nicht referenziert.
- **Keine Uberspace-Änderung erforderlich**; der Cutover ist allein der Flint-2-
  Gateway-Routenwechsel. wireproxy-Tunnels 18888/18889 bleiben stabiler Web-Layer
  und Rollback-Pfad.

## 3. Netzwerk und Integration

- **3b Gemeinsam getestet:** gewell, adapter, parakeet, syslog alle active+
  enabled; Listener korrekt; gewell/parakeet healthy; adapter erzwingt Trust
  (401 lokal, 200 vom Hub); syslog filtert nicht erlaubte Quellen.
- **3c Isolierter Gateway-Test:** siehe 1.3 — bestanden.
- **3a UDP 5514 Isolation:** angewendet (Betreiberfreigabe); UDP-Drop per Counter
  verifiziert (1 Paket gedroppt).
- **3d Reboot-Test:** durchgeführt (Betreiberfreigabe); alle Dienste active+
  enabled, Isolation-Marker gesetzt, WireGuard bidirektional, UDP-5514-Regeln
  boot-persistent, gewell/parakeet healthy, Adapter-Trusterzwang. PASS.

### 3.1 Vorbereitete Isolation-Änderung (UDP 5514)

Die kanonische `adapter/deploy/isolation/aibuddy-isolation.nft` erhält zwei
zusätzliche Regeln (analog zu TCP):

```
udp dport 5514 meta iifname != "aibuddy_backend" counter drop
udp dport 5514 ip saddr != 10.78.0.1 counter drop
```

`aibuddy-isolation-apply` EXPECTED-Liste und `scripts/test_isolation_deploy.py`
wurden entsprechend erweitert; **alle 43 Tests bestehen**. Die Änderung ist
bereitgestellt, aber NICHT auf aibuddy installiert (Firewall-Freigabe erforderlich).

## 4. Backup und Rollback

| Artefakt | Ort | Status |
| --- | --- | --- |
| gpu25 Archive | gpu25 `~/backups` (2026-12-20, 2026-12-12) | vorhanden |
| Flint 2 Archive + Gateway-Rollback-Binary | Flint 2 `/root/backups` | vorhanden |
| diphda Archive | diphda `~/backups` (2026-12-20) | vorhanden |
| diphda wireproxy | `~/etc/wireproxy/` (conf + .bak) | vorhanden, **Drift** (live ≠ bak) |
| aibuddy WG-Key | aibuddy `~/r204-wireguard` (0700/0600) | gesichert (R204) |
| aibuddy VM-Backup | pve-prod | **BLOCKED** (SSH verweigert) |
| Modell-Manifeste | aibuddy `~/models/gewell/r202-manifest.json` | vorhanden |

### 4.1 Modell-Reproduzierbarkeit (4d) — PASS

- gewell: `r202-manifest.json` mit HF-Revisionen, Dateigrößen und Payload-SHA256
  (R202).
- parakeet: gepinnte Revision `2e2f9169c7030984cf0e9e35c0a68eadfac376e4`
  (R206-Report).

### 4.2 gpu25-Rollback-Ziel (4e) — DEGRADIERT

gpu25 `gewell :8889` ist DOWN; nur strata `:8890` läuft. Die gpu25-LLM-Strecke ist
nicht funktionsfähig. Ein Rollback auf gpu25 würde derzeit eine nicht funktionale
LLM-Strecke wiederherstellen und erforderte einen gpu25-gewell-Neustart (Freigabe +
gpu25-Änderung, in R207 verboten).

### 4.3 Cutover- und Rollback-Befehle (4f)

**Cutover (erst nach expliziter Betreiber-Freigabe, produktiver Wechsel):**

1. Auf Flint 2: `config-prod.json` sichern (`config-prod.json.pre-r208-<ts>`).
2. Neue Konfiguration aktivieren: `config-prod-aibuddy.json` →
   `/etc/ai-buddy-gateway/config-prod.json` (0640 root:nogroup), `uci commit` entfällt.
3. Gateway-Instanz neu starten: `/etc/init.d/ai-buddy-gateway-prod restart`
   (Konfiguration hat keinen Hot Reload).
4. Healthchecks: `/llm/v1/models` 200 mit Key / 401 ohne; `/asr/health` 200 mit
   Key / 401 ohne; Chat/Streaming 200; `https://ai.kombrink.page/` 200.

**Rollback:**

1. `config-prod.json.pre-r208-<ts>` zurückspielen (0640 root:nogroup).
2. `/etc/init.d/ai-buddy-gateway-prod restart`.
3. Healthchecks wie oben gegen gpu25-Upstream.
4. **Hinweis:** gpu25-LLM-Strecke ist derzeit degradiert (gewell down); ein
   vollständiger LLM-Rollback braucht zuerst einen gpu25-gewell-Neustart.

## 5. Abschluss

### 5.1 Bildgenerierung/Teveration-Entscheidung (5a)

Empfehlung: `/images`-Route bis zur Entscheidung auf gpu25 lassen (sieht die neue
Konfiguration so vor).gpu25 bleibt solange als Bild-Backend erhalten; eine
ablösefreie Migration wäre ein eigener Task.

### 5.2 Go/No-Go-Checkliste für R208 (5b)

| # | Kriterium | Status |
| --- | --- | --- |
| 1 | aibuddy gewell/adapter/parakeet/syslog aktiv + boot-persistent | PASS |
| 2 | Neue Gateway-Konfigurationlaufzeit-validiert, nicht aktiviert | PASS |
| 3 | UDP-5514-Isolation angewendet + signatur-getestet | PASS |
| 4 | aibuddy Reboot-Test bestanden | PASS |
| 5 | VM-Backup von aibuddy erstellt | BLOCKED (pve-prod-Zugriff) |
| 6 | gpu25-Rollback-Ziel LLM-funktionierend | FAIL (gewell down) |
| 7 | `/images`-Entscheidung gefallen | OFFEN |
| 8 | Betreiber-Freigabe für produktiven Routenwechsel | OFFEN |

### 5.3 Readiness (5c)

**PASS für die Vorbereitung**; die produktive Umschaltung (R208) ist **No-Go**,
solange die Checkliste-Punkte 3–8 offen sind.

## 6. Offene Punkte / Freigaben

- 4b: VM-Backup auf pve-prod (Betreiber, da SSH verweigert).
- R208: produktiver Gateway-Routenwechsel (explizite Betreiber-Freigabe).
- gpu25-LLM-Strecke (gewell :8889) ist degradiert; Rollback-Ziel für LLM braucht
  gpu25-gewell-Neustart (separate Freigabe).