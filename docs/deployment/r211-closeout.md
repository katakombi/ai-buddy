<!-- pi-language: de -->
# R211 — Closeout: Bereinigung der Altlasten + gpu25-Entkopplung + Reboot-Test

<!--
Dieser Bericht dokumentiert den Abschluss der Migration gpu25 -> aibuddy:
Bereinigung ehemaliger AI-Buddy-Umgebungen, Nachweis der gpu25-Entkopplung,
Boot-Persistenz-Test und den Abschließungsstatus. Er ist secretfrei.
-->

## 0. Zusammenfassung

**Status: Erledigt bis auf den VM-Backup-Abschluss (PENDING, Betreiber bestätigt).**
Die Migration gpu25 -> aibuddy ist abgeschlossen. Alle vier produktiven Routen
(`/llm`, `/llm/v1/models`, `/asr`, `/images`) laufen auf aibuddy (`10.78.0.11`).
gpu25 ist aus dem AI-Buddy-Request-Pfad entfernt. Die Bereinigung der Altlasten
ist freigegeben und ausgeführt. Der Reboot-Test der aibuddy-VM war erfolgreich.

## 1. Bereinigung (freigegeben: Kategorien A, B, C, E, F)

### gpu25 (Kategorie A, B, C)

Entfernt (ehemalige AI-Buddy-Prod-Dienste, jetzt auf aibuddy):

- User-Units gestoppt/deaktiviert/entfernt: `ai-buddy-adapter`,
  `ai-buddy-syslog-receiver`, `hyoai-proxy` (Legacy), `parakeet`,
  `teveration-serve`.
- Prod-Secret `~/ai-buddy-staging/config/gateway-auth.txt` gelöscht.
- `wg-quick@aibuddy_backend` deaktiviert + `/etc/wireguard/aibuddy_backend.conf`
  entfernt (Backend-WireGuard-Peer samt Private-Key-Config).
- Isolation entfernt: `/etc/aibuddy-isolation.nft`,
  `/usr/local/sbin/aibuddy-isolation-apply`,
  `/etc/systemd/system/aibuddy-isolation.service`.

**Unangetastet (per Betreiberentscheid):**

- `gewell`, `qwen4-35b`, `strata` (Dev/Benchmark, deaktiviert, laufen nicht).
- strata-Daten (`.local/share/strata`, ~264 GB) — nicht angetastet.
- `~/models` (~94 GB: qwen4, glimmer-1.5, muse-glimmer) — Entwicklung/Benchmark,
  erhalten.
- Entwicklungsumgebungen und Benchmarkdaten.

### Flint 2 (Kategorie B, F)

- gpu25-Backend-Peer (`10.78.0.10/32`) aus `aibuddy_backend` entfernt — aus der
  laufenden Config per `wg set ... remove` (kein Interface-Reload, kein
  Endpoint-Churn auf aibuddy) und aus der persistenten uci-Config. Es verbleibt
  nur der aibuddy-Peer (`10.78.0.11/32`).
- Deutlich überholte alte Config-Backups entfernt (`config.json.pre-15b`,
  `config.json.pre-pool1-20261220-095506`).
- **Erhalten (Rollback-/Restore-Sicherheit):** aktuelle Rollback-Backups
  (`config-prod.json.pre-r208`, `.pre-r209`, `config.json.pre-r210`), alle
  Key-Stores samt Backups.

### diphda (Kategorie F)

- `~/bin/wireproxy-guard.sh` entfernt (war von keinem Service referenziert,
  Drift). Die wireproxy-Backups wurden bereits früher (R207b) shreddert.
- **Erhalten:** Restore-Backups (`~/backups`), aktuelle wireproxy-Konfiguration.

### aibuddy (Kategorie E)

- Unbenutztes `~/r205-secrets/gateway-auth.txt` (seit R208 durch
  `gateway-auth-prod.txt` ersetzt) entfernt.
- Test-Artefakte `~/r206-audio` entfernt.
- **Erhalten (benötigt):** `~/r205-secrets/gateway-auth-prod.txt` (Prod-Adapter),
  `~/r210-dev-secrets/gateway-auth-dev.txt` (Dev-Adapter),
  `~/r204-wireguard` (gesichertes Schlüssel-Backup), `models`, `parakeet`,
  `venvs`, `teveration`, `build`, `src`.

## 2. gpu25-Entkopplung — Nachweis (Test approximiert)

Ein physikalischer gpu25-off-Test ist **nicht durchführbar**, weil gpu25 den
Agent-Host und die strata-Inferenz-Provider trägt (getrennt vom AI-Buddy-Stack).
Der Nachweis „AI-Buddy Prod/Dev hängt nicht von gpu25" führt daher über einen
Konfigurationsnachweis:

- Prod-Gateway-Config (`config-prod.json`): **0** Verweise auf `10.78.0.10`;
  Upstreams ausschließlich `10.78.0.11` (`:8886`, `:5092`, `:8188`).
- Dev-Gateway-Config (`config.json`): **0** Verweise auf `10.78.0.10`;
  Upstreams ausschließlich `10.78.0.11` (`:8887`, `:5092`, `:8188`).
- gpu25 AI-Buddy-Dienste entfernt, WG-Peer entfernt, `wg-quick` deaktiviert.

Damit ist der AI-Buddy-Betrieb auf aibuddy von gpu25 entkoppelt; ein Abschalten
von gpu25 würde den AI-Buddy-Stack nicht beeinflussen.

## 3. Reboot-Test aibuddy (bestanden)

aibuddy wurde am 2026-12-31 20:36 neu gestartet (freigegebene Wartung,
BeaverNet-Zeitfenster). Validierung nach dem Reboot:

| Kriterium | Ergebnis |
| --- | --- |
| Alle 6 User-Units active + enabled | PASS |
| `wg-quick@aibuddy_backend` active, Adresse `10.78.0.11/24` | PASS |
| `aibuddy-isolation` active, Marker `/run/aibuddy-isolation.active` gesetzt | PASS |
| Listener `10.78.0.11:8886/8887/5092/8188` + `127.0.0.1:8889` | PASS |
| Hub-Handshake mit aibuddy neu etabliert (Ping 2/2, ~4.4 ms) | PASS |
| Extern Prod/Dev: Root 200, `/llm/v1/models` 401 (Auth erzwungen) | PASS |
| Syslog-Empfang läuft (Prod- + Dev-Gateway-Einträge) | PASS |
| Prod-LLM-Kette: echter Traffic (`principal=ui`) 200 + direkter autorisierter Test 200 | PASS |

Alle Dienste sind boot-persistent (`enabled` + `Linger=yes`); der Reboot war
kurz, die Erholung automatisch.

## 4. VM-Backup

Der Betreiber hat das vzdump-Backup der aibuddy-VM auf `pve-prod` manuell
angestoßen. Der Abschluss ist vom Betreiber zu bestätigen (kein Assistant-
Zugriff auf `pve-prod`).

## 5. Abschließende Abnahme

| Kriterium | Status |
| --- | --- |
| Bereinigung A/B/C/E/F ausgeführt | PASS |
| strata + gpu25-Modelle unangetastet | PASS |
| AI-Buddy Prod/Dev ohne gpu25-Abhängigkeit | PASS (approximiert) |
| Reboot-Persistenz aibuddy | PASS |
| VM-Backup | PENDING (Betreiber bestätigt Abschluss) |
| Dokumentation + Commit | PASS |

## 6. Verbleibende Punkte

- VM-Backup-Abschluss durch Betreiber bestätigen.
- gpu25 bleibt als Agent-Host + strata-Inferenz-Provider + Dev/Benchmark-Host
  im Betrieb; eine vollständige Außerbetriebnahme ist keine AI-Buddy-Migration
  mehr und bleibt Betreiber-Entscheid.
- Untracked Debug-Artefakte im Haupt-Repo-Working-Tree
  (`kernel-hw-errors.log` ~862 MB, `picfg.tgz` ~295 MB, `json`,
  `gateway/ai-buddy-gateway`) wurden **nicht** committet; Bereinigung ist
  Betreiber-Entscheid (nicht Teil dieser Migration).
