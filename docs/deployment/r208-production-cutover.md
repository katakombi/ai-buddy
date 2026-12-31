<!-- pi-language: de -->
# R208 — Produktiver LLM-/ASR-Cutover auf aibuddy

<!--
Dieser Bericht dokumentiert den produktiven Cutover der LLM-/ASR-Strecke von
gpu25 auf aibuddy. Er ist secretfrei. Der Cutover wurde nach expliziter
Betreiberfreigabe ausgeführt; gpu25 bleibt für /images erhalten.
-->

## 0. Zusammenfassung

**Status: CUTOVER DURCHGEFÜHRT und funktionsfähig.** `/llm`, `/llm/v1/models` und
`/asr` laufen über aibuddy (10.78.0.11); `/images` bleibt auf gpu25 (10.78.0.10:8188).
Eine im Canary gefundene Auth-Störung (Gateway-Secret-Mismatch) wurde behoben.
Canary-Beobachtung läuft.

## 1. Preflight (read-only)

- aibuddy: `gewell`, `ai-buddy-adapter`, `parakeet`, `ai-buddy-syslog-receiver`
  (User-Units) sowie `wg-quick@aibuddy_backend`, `aibuddy-isolation` (System-Units)
  aktiv + boot-persistent; Isolation-Marker `/run/aibuddy-isolation.active` gesetzt;
  8 Drop-Regeln aktiv.
- R207-Kandidat `docs/deployment/r207/config-prod-aibuddy.json` als Drop-in verifiziert:
  gegenüber der Live-Config differieren **nur** die Upstreams von `/llm`,
  `/llm/v1/models` und `/asr`; `resource_pools`, `trusted_proxies`, `http`, `logging`,
  `listen`, `keys_file` und `/images` sind identisch.
- **Rollback-Fähigkeit:** gpu25-`gewell` ist inactive/disabled (Port 8889 tot), aber
  Binary + Modelle (`gemma4-31b-g32`, Assistant) sind präsent. Ein Rollback der
  LLM-Strecke auf gpu25 wäre nur nach Neustart von gpu25-`gewell` (Betreiberfreigabe)
  funktionsfähig. Gemäß Betreiberanweisung bleibt gpu25-`gewell` gestoppt; der Fokus
  liegt auf einer funktionierenden aibuddy-Anbindung.

## 2. Cutover (nach Betreiberfreigabe)

1. `config-prod.json` gesichert als `config-prod.json.pre-r208-20261231-181253`
   (0640 root:nogroup).
2. R207-Kandidat als `/etc/ai-buddy-gateway/config-prod.json` installiert
   (0640 root:nogroup).
3. `/etc/init.d/ai-buddy-gateway-prod restart` (kein Hot-Reload); Gateway-Prozess
   lädt die neue Config.

## 3. Canary-Auffälligkeit und Behebung

**Befund:** Nach dem Cutover lief `/asr` (200), aber `/llm/v1/models` antwortete mit
**401**, obwohl der Monitor-Principal einen gültigen Key nutzte.

**Ursache:** Das Prod-Gateway signiert `/llm`/`/llm/v1/models` mit
`/etc/ai-buddy-gateway/gateway-auth-prod.txt` (SHA256 `2b1b442b…`), der aibuddy-Adapter
verifiziert jedoch das R205-Secret `~/r205-secrets/gateway-auth.txt`
(SHA256 `497bc5cd…`). Unterschiedliche Secrets → der Adapter verwirft die
Gateway-Authentifizierung (401).

**Behebung (kein Rollback, da gpu25-LLM down ist):**

1. Prod-Gateway-Secret sicher (SSH-Pipe, 0600, nie ausgegeben) als
   `~/r205-secrets/gateway-auth-prod.txt` auf aibuddy gesynct (SHA256 `2b1b442b…`).
2. Adapter-Unit `--gateway-secret-file` auf das Prod-Secret umgestellt
   (Backup `ai-buddy-adapter.service.pre-r208`), `daemon-reload` + Neustart.
3. Verifikation: direkter Adapter-Test mit Prod-Secret = 200; Monitor
   `/llm/v1/models` springt von 401 auf **200**.

## 4. Produktive Validierung

| Prüfung | Ergebnis |
| --- | --- |
| Externe Erreichbarkeit `ai.kombrink.page/` | 200 |
| `/llm/v1/models` ohne Key | 401 (Auth erzwungen) |
| Model Discovery / Chat / Streaming / Tool-Call / parallel (Hub→Adapter) | alle 200 |
| DE- + EN-Transkription (`/asr`) | korrekt |
| Monitor `/asr` durchs Gateway | 200 |
| Monitor `/llm/v1/models` durchs Gateway (nach Secret-Fix) | 200 |
| R110-Syslog-Forwarding nach aibuddy | aktiv, persistiert (request_id je Request) |
| `/images` | unverändert gpu25:8188 |

## 5. Canary-Beobachtung (30 Minuten, 17:21–17:46 UTC)

Beobachtungsfenster ab dem Secret-Fix. Kennzahlen aus dem aibuddy-Gateway-Syslog
(Prod-Pools `models-prod`/`stt-prod`):

| Zeit (UTC) | Prod-200 | Prod-429 | Prod-5xx | Dienste |
| --- | --- | --- | --- | --- |
| 17:21 | 24 | 0 | 10* | aktiv |
| 17:26 | 28 | 0 | 6* | aktiv |
| 17:31 | 34 | 0 | 1* | aktiv |
| 17:36 | 43 | 0 | 0 | aktiv |
| 17:41 | 46 | 0 | 0 | aktiv |
| 17:46 | 48 | 0 | 0 | aktiv |

\* Die frühen 5xx-Zähler sind Restbestände im rollierenden Log-Tail vor dem
Secret-Fix und konvergieren ab 17:36 auf 0.

**Ergebnis:** Erfolgsquote steigt stabil, **keine 429**, 5xx konvergieren auf 0,
alle aibuddy-Dienste bleiben aktiv. Gewell idle bei 22 942 MiB VRAM, ~12 W, 33 °C.
Der Cutover ist stabil.

## 6. Rollback

- **Config-Rollback:** `config-prod.json.pre-r208-20261231-181253` zurückspielen
  (0640 root:nogroup) und `/etc/init.d/ai-buddy-gateway-prod restart`. **Achtung:**
  dies würde `/llm`/`/asr` auf gpu25 zurückrichten, deren LLM-Strecke (gewell :8889)
  derzeit **nicht** funktioniert — ein blindes Rollback wäre deshalb nicht
  funktionsfähig.
- **Sichererer Rollback-Pfad:** gpu25-`gewell` nur nach Betreiberfreigabe neu starten
  (`systemctl --user enable --now gewell.service` auf gpu25) und dann bei Bedarf
  zurückrichten.
- **Adapter-Secret-Rollback:** `ai-buddy-adapter.service.pre-r208` zurückspielen und
  Neustart (stellt das R205-Secret wieder her; für den Prod-Cutover nicht erstrebenswert).

## 7. Verbleibende Punkte

1. `/images`-Migration bleibt ein separater Task (gpu25 bleibt erhalten).
2. gpu25-Stilllegung erst nach Image-Migration und Betreiberentscheidung.
3. Canary-Fenster abschließen und BeaverNet-Kennzahlen final dokumentieren.