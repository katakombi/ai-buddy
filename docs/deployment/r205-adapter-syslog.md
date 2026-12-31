<!-- pi-language: de -->
# R205 — Inference-Adapter und Syslog-Receiver auf `aibuddy`

<!--
Dieser Bericht dokumentiert die Reproduktion der vollständigen
LLM-Backend-Funktionalität auf der neuen Produktions-VM `aibuddy`, unabhängig
von gpu25. Er ist secretfrei: private Schlüssel, Gateway-Secrets und WireGuard-
Keys werden niemals ausgedruckt oder committet.
-->

## 0. Zusammenfassung

**Status: ERFOLGREICH.** Der Inference-Adapter und der Syslog-Receiver (R110)
laufen auf `aibuddy` als bootpersistente User-Units, bound an die Backend-
WireGuard-Adresse `10.78.0.11` (Adapter TCP 8886, Receiver UDP 5514) mit dem
lokalen gewell-Upstream `127.0.0.1:8889`. Alle Abnahmekriterien sind erfüllt;
gpu25, die produktiven Gateway-Routen und Uberspace wurden nicht geändert.

## 1. Read-only Abgleich gpu25 ↔ develop

Der gpu25-Live-Zustand wurde read-only erfasst (keine Restarts, keine
Änderungen). `inference_adapter.py` und `kv_budget.py` sind auf gpu25 **md5-
identisch** zu `develop` (`e1f3d31…` bzw. `55fdc79…`). Einzige funktionale
Divergenz ist die Bind-Adresse: gpu25 nutzt `10.78.0.10`, das aibuddy-Ziel ist
`10.78.0.11`. Die Unit-Flags (upstream 8889, trusted-gateway 10.78.0.1,
budget-mode cap) sind identisch.

## 2. Adapter-Installation

- Code läuft aus dem gepinntem Repo-Checkout `~/src/ai-buddy-repo/adapter`
  (identisch zu develop), sudo-frei.
- Angepasstes User-Unit `~/.config/systemd/user/ai-buddy-adapter.service`:
  `--listen-host 10.78.0.11 --listen-port 8886`, `--upstream-host 127.0.0.1
  --upstream-port 8889`, `--trusted-gateway 10.78.0.1`, `--required-privilege
  service.llm`, Startgate wartet auf `10.78.0.11/24` + Isolation-Marker
  (fail-closed, kein LAN-Fallback), `WantedBy=default.target`, lingering.
- Gateway-Secret unter `~/r205-secrets/gateway-auth.txt` (0600, nur auf
  aibuddy, nie in Git). Für autorisierte Tests wurde eine temporäre 0600-Kopie
  auf dem Hub verwendet und danach entfernt.
- Unit aktiv + enabled; Listener `10.78.0.11:8886` bestätigt.

## 3. Syslog-Receiver (R110)

- User-Unit mit `UMask=0077`, `AIBUDDY_SYSLOG_HOST=10.78.0.11`, Port 5514,
  Rotation via `AIBUDDY_SYSLOG_MAX_BYTES=8388608`/`_BACKUPS=3`, Log unter
  `~/logs/ai-buddy-gateway-syslog.log` (0600).
- Unit aktiv + enabled; UDP-Listener `10.78.0.11:5514` bestätigt.
- **Firewall-Prüfung:** UDP 5514 ist *nicht* in der R204-Isolation. Der Receiver
  bindet ausschließlich an die Backend-Adresse und allowlistet `10.78.0.1` +
  `127.0.0.1`, die Exposure ist damit begrenzt. Ein optionaler Isolation-
  Zusatz (UDP-5514-Drop außer vom Hub) wird **nur nach Betreiberfreigabe**
  vorgeschlagen und wurde **nicht** angewendet.

## 4. Validierung (Abnahmekriterien)

Alle Tests wurden vom Hub (`10.78.0.1`) gegen `10.78.0.11:8886` ausgeführt:

| Kriterium | Ergebnis |
|---|---|
| Model Discovery (`/v1/models`) | 200, 1 Modell |
| Chat-Completions | 200 |
| Streaming | 200 (SSE) |
| Tool-Calls | 200 |
| Fehlerbehandlung (ungültiges JSON) | 400 |
| Zwei parallele Requests | [200, 200] |
| Erreichbarkeit vom Hub | ja |
| Unautorisierter Zugriff (ohne Secret) | 401 |
| Fehlendes Privilege | 403 |

Syslog: synthetische Gateway-Zeile persistiert, Nicht-Gateway-Zeile gefiltert;
Live-Rotationstest (temporäre Instanz, `MAX_BYTES=200`, `BACKUPS=2`) erzeugte
`.log`/`.1`/`.2`. Regressionstests: 227 Adapter/KV-Tests + 8 Syslog-Tests ok.

## 5. Installationsskript

`scripts/deployment/r205-adapter-syslog.sh` ist idempotent und sudo-frei:
`--check` (read-only), `--apply` (Dateien/Units installieren + enable, ohne
Start), `--start`, `--verify`. Es erzeugt das Secret nur wenn es fehlt und
überschreibt bestehende Units nicht stillschweigend mit anderen Pfaden.

## 6. Rollback

- User-Units deaktivieren/entfernen: `systemctl --user disable --now
  ai-buddy-adapter.service ai-buddy-syslog-receiver.service` und Unit-Dateien
  entfernen.
- Secret-Datei entfernen (nur auf aibuddy).
- Keine Änderungen an gpu25/Flint-2/Uberspace erforderlich.

## 7. Offene Punkte

- Optionaler UDP-5514-Isolation-Zusatz (nur nach Betreiberfreigabe).
- Produktiver Cutover (Gateway-Route auf 10.78.0.11) bleibt eine separate,
  explizit freizugebende Aufgabe (nicht Teil von R205).