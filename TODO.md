# Plan: Release 0.1.0-6 — Produktions-Cutover auf die neue Chain

Ziel: `https://ai.kombrink.page` von der Alt-Chain (autossh-Reverse-Tunnel
gpu25:8888 → diphda:8888 → Alt-Proxy `hyoai-serve.py`) auf die neue Chain
(diphda-Proxy-Instanz → Wireproxy-Tunnel 18888 → Produktions-Gateway
Flint 2:8888 → Adapter gpu25:8886 → Gewell/Parakeet) umstellen. Die Alt-
Chain bleibt bis zum Cutover unverändert aktiv und ist der Rollback-Pfad.
Alle Fakten dieses Plans sind am 2026-12-20 verifiziert (siehe
`docs/deployment/release-0.1.0-gateway-topology.md`).

## Verifizierte Fakten (Stand 2026-12-20)

- Uberspace-Web-Layer: `ai.kombrink.page/ http:8888` ist bereits gesetzt —
  **keine Web-Layer-Änderung** beim Cutover; die Instanz bindet nur
  den Port, den der Web-Layer ohnehin erwartet.
- `diphda:8888` wird derzeit vom autossh-Forward belegt
  (`autossh-tunnel.service`, System-Unit auf gpu25, active/running;
  `sudo` dort interaktiv → **Operator-Schritt**).
- Die neue Proxy-Instanz läuft auf diphda:8885 (`~/ai-buddy-prod/`,
  Watchdog-Cron minute-genau + `@reboot`); ihr Watchdog-Skript matcht den
  Prozess **am Pfad, nicht am Port** (`ai-buddy-prod/serve-staging.py`).
- Der Web-Backend-Check von `uberspace web backend list` zeigt für 8888
  auch bei aktiver Alt-Chain "NOT OK, no service" (der sshd-Forward zählt
  nicht als eigener Prozess) — Verifikation immer per curl, nicht per
  diesem Check.
- Produktions-Gateway (Flint 2:8888), Adapter-Secret-Liste, Staging-Pool 1
  und die alten Produktions-Keys sind live und verifiziert (200/401/403-
  Matrix).
- Alt-Proxy gpu25:8888 = User-Unit `hyoai-proxy.service` (active);
  Strata (8890), Parakeet (5092), Gewell (8889) bleiben unangetastet.
- Config der neuen Chain: skin warm, seedVersion 4, Audio aus, kein
  MCP-Server — ein Seed-Bump ist für den Cutover **nicht** nötig.

## Tasks

- [ ] **1. Pre-Checks auf 8885 (leichter Abnahme-Lauf, keine Änderung):**
  Streaming-Chat (SSE), Nicht-Streaming-Chat, `/asr/health` 200/401,
  `/llm/v1/models` 200/401, `/_status` 200, zwei parallele Chats,
  `/` mit Seed und Mic-Tag; Baseline: Produktionsmonitor-Status,
  aibuddy4.me und Staging unverändert; md5/Bytes der ausgelieferten
  index.html notieren.
- [ ] **2. Cutover-Fenster (Sekunden-Downtime, Reihenfolge kritisch):**
  - 2a. **Operator:** `sudo systemctl stop autossh-tunnel` auf gpu25 —
    diphda:8888 wird frei, der Produktionseintritt ist ab hier DOWN.
  - 2b. diphda: Watchdog-Skript `--port 8885` → `--port 8888`, die
    laufende 8885-Instanz beenden (der Watchdog würde sie sonst am
    Pfad-Muster wieder für "läuft" halten), Watchdog einmalig ausführen →
    Instanz lauscht auf 8888.
  - 2c. Verifikation auf 8888: dieselbe Liste wie Task 1, dazu
    Produktionsmonitor grün und aibuddy4.me/Staging unverändert.
  - 2d. **Operator:** `sudo systemctl disable autossh-tunnel` (Autostart
    aus; Rollback = `enable` + `start`).
- [ ] **3. Canary-Phase 48 h:** Produktionsmonitor und reale Nutzung
  beobachten; Alt-Proxy läuft weiter, ist aber vom Web-Layer her
  unerreichbar; keine Config- oder Codeänderungen in dieser Phase.
- [ ] **4. Deprecation der Alt-Infrastruktur (separate Freigabe nach der
  Canary-Phase):** `systemctl --user stop+disable hyoai-proxy.service`
  auf gpu25; `autossh-tunnel.service` ist ab Task 2d gestoppt und
  disabled; Strata/Parakeet/Gewell/Adapter/beide Gateways bleiben;
  Flux und MCP bleiben zurückgestellt (bekannter Backlog-Punkt).
- [ ] **5. Doku, Backlog und Release:** Runbook-Abschnitt in
  `docs/deployment/release-0.1.0-gateway-topology.md` mit Datum und
  Ergebnissen nachziehen, Backlog-Zeile 0.1.0-6 schließen (0.1.0-7/8/9
  bleiben offen und werden im Abschluss benannt), TODO-Checkboxes,
  Commit und Push ausschließlich nach develop, deutscher Bericht.

## Offene Punkte / Operator-Aktionen

- `sudo systemctl stop/disable autossh-tunnel` auf gpu25 (zwei Befehle,
  interaktives sudo) — ohne sie kein Cutover und keine Deprecation.
- Zeitpunkt des Cutover-Fensters (Sekunden-Downtime) vom Betreiber.
- Canary-Dauer: Vorschlag 48 h, abweichende Dauer möglich.
- Tag `0.1.0`: Vorschlag nach Deprecation (Task 4), nicht beim Cutover —
  Entscheidung bei Task 5.

## Risiken und Gegenmaßnahmen

- **Bind-Reihenfolge:** lauscht die neue Instanz auf 8888, bevor der
  autossh-Forward gestoppt ist, scheitert der Bind mit EADDRINUSE;
  deshalb zuerst 2a, dann 2b.
- **Watchdog-Falle:** das Pfad-Muster matcht die alte 8885-Instanz weiter;
  die alte Instanz muss manuell beendet werden, sonst startet der
  Watchdog nie die 8888-Instanz.
- **Irreführender Web-Backend-Check:** "NOT OK, no service" für 8888 ist
  auch bei funktionierender Alt-Chain normal; Verifikation per curl.
- **Monitor-Lücke:** der Produktionsmonitor meldet während des Fensters
  einmalig Fehlschläge; der State erholt sich, kein Eingriff nötig.
- **Rollback jederzeit vor Task 4:** 8888-Instanz beenden, Watchdog auf
  8885 zurücksetzen und starten, `sudo systemctl start autossh-tunnel`
  (plus `enable`), Verifikation; keine Datenmigration nötig.
- **Flux/Strata:** Strata (8890) bleibt für den Agenten aktiv; Flux
  hängt an der Alt-Chain und verschwindet mit Task 4 — bewusst
  zurückgestellt und im Backlog dokumentiert.

## Rollback (vor Task 4, Sekunden-Downtime)

1. Neue 8888-Instanz auf diphda beenden.
2. Watchdog-Skript auf `--port 8885` zurücksetzen und einmalig ausführen.
3. Operator: `sudo systemctl start autossh-tunnel` (und `enable`, falls
   deaktiviert).
4. Verifikation: `https://ai.kombrink.page/` 200 über die Alt-Chain,
   Monitor grün, Staging und aibuddy4.me unverändert.