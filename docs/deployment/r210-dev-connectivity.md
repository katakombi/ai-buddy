<!-- pi-language: de -->
# R210 — ai-dev-Anbindung (getrennte Dev-Instanz auf geteiltem gewell)

<!--
Dieser Bericht dokumentiert die Wiederherstellung von ai-dev.kombrink.page als
zweite, klar von ai.kombrink.page getrennte Entwicklungsinstanz. Er ist secretfrei.
-->

## 0. Zusammenfassung

**Status: ABGESCHLOSSEN.** `ai-dev.kombrink.page` ist als eigenständige
Dev-Instanz wiederhergestellt und läuft auf `pve-prod` (aibuddy-VM), ohne zweiten
Host und ohne zweite gewell-Instanz. Prod (`ai.kombrink.page`) bleibt unverändert
und funktionsfähig. Beide Endpunkte sind dauerhaft verfügbar.

## 1. Ziel und Constraint

Ziel war eine zweite Instanz zum Weiterentwickeln von HyoAI-Backend (diphda),
Go-Gateway (Flint 2) und Python-Inferenz-Adapter, mit getrennter API-Key-
Rate-Limitierung vom Prod, aber **ohne** eine zweite (ressourcenhungrige) gewell-
Instanz.

**Kernentscheidung:** gewell wird **geteilt**; die Trennung erfolgt auf
Gateway-/Backend-Ebene. Da gpu25 aibuddys gewell wegen Hub-and-Spoke-Isolation
nicht direkt erreichen kann und eine zweite gewell-Instanz unerwünscht ist, läuft
der **Dev-Adapter auf aibuddy** (neben gewell, leichter Prozess), nicht auf gpu25.

## 2. Architektur

| Ebene | Prod (`ai.kombrink.page`) | Dev (`ai-dev.kombrink.page`) |
| --- | --- | --- |
| diphda-Backend | Port 8888, Tunnel 18888 | Port 8887, Tunnel 18889 |
| wireproxy | `18888 → 10.77.0.2:8888` | `18889 → 10.77.0.2:9100` |
| Flint2-Gateway | `config-prod.json` :8888 | `config.json` :9100 |
| Inferenz-Adapter | Prod `10.78.0.11:8886` | **Dev `10.78.0.11:8887`** |
| gewell | geteilt `127.0.0.1:8889` (kein zweiter Stack) | |
| /asr, /images | aibuddy Parakeet :5092 / Teveration :8188 | gleiche aibuddy-Dienste |

Bestehende WireGuard-Tunnel und Portweiterleitungen wurden wiederverwendet; keine
neuen Tunnel, keine Schlüsselrotation.

## 3. Dev-Adapter-Instanz auf aibuddy

- Deployment-Verzeichnis `~/ai-buddy-dev-adapter/` (`inference_adapter.py` +
  `kv_budget.py` aus dem Repo).
- Eigenes Secret `~/r210-dev-secrets/gateway-auth-dev.txt` (0700/0600), Kopie des
  Flint2-Dev-Gateway-Secrets `gateway-auth.txt` (SHA-Verifizierung, nicht in Git).
- Eigene User-Unit `ai-buddy-adapter-dev.service`: Listener `10.78.0.11:8887`,
  Upstream `127.0.0.1:8889` (geteiltes gewell), `--trusted-gateway 10.78.0.1`,
  gleiches fail-closed Gate wie der Prod-Adapter, `MemoryMax=512M`, `Restart=always`,
  boot-persistent (linger). aktiv + enabled.

## 4. Isolation um TCP 8887 erweitert

Die kanonische `adapter/deploy/isolation/aibuddy-isolation.nft` erhielt zwei TCP-8887-
Drop-Regeln (nur Hub `10.78.0.1` via `aibuddy_backend`); kein Spoke-to-Spoke.
`aibuddy-isolation-apply`-Signatur und `scripts/test_isolation_deploy.py` wurden
angepasst (43 Tests grün). Auf aibuddy angewendet; **Counter-Nachweis:** unautorisierte
Port-8887-Pakete von der LAN-Seite erhöhten die Drop-Regel von 0 auf 6 Pakete.

## 5. Flint2-Dev-Gateway-Routen

Dev-Gateway `config.json :9100` auf aibuddy umgestellt (Kandidat
`docs/deployment/r210/config-dev-aibuddy.json`):

- `/llm` + `/llm/v1/models` → Dev-Adapter `10.78.0.11:8887`
- `/asr` → aibuddy-Parakeet `10.78.0.11:5092`
- `/images` → aibuddy-Teveration `10.78.0.11:8188`

Pools unverändert; `llm-staging max_concurrent=1` begrenzt Dev auf maximal einen
gleichzeitigen LLM-Request. **Nur die Dev-Gateway-Instanz** wurde neu gestartet
(`/etc/init.d/ai-buddy-gateway restart`); die Prod-Gateway-Instanz
(`/etc/init.d/ai-buddy-gateway-prod`) blieb unberührt. Backup
`config.json.pre-r210-20261231-195206` (0640).

## 6. Validierung

| Prüfung | Ergebnis |
| --- | --- |
| ai-dev extern | root 200, `/llm/v1/models` 401 ohne Key |
| Dev-LLM-Strecke (Hub→Dev-Adapter→gewell) | models 200, chat 200 |
| Parallele Prod+Dev-Last (geteiltes gewell) | prod 200 (0.185 s), dev 200 (0.24 s) |
| Prod-Unversehrtheit | root 200, Prod-Chat 200, Prod-Routen unverändert |
| Getrennte Neustarts | Dev-Gateway-Neustart ließ Prod-Gateway laufen + 200 bedienen |
| Boot-Persistenz | alle Dev-Units enabled + linger=yes (Reboot separat) |

**KV-Budget/Queueing/Gewell-Slots:** Beide Adapter teilen gewells KV-Cache und
`--max-batch 2`-Slots. Der Dev-Adapter ist per Gateway-Pool auf `max_concurrent=1`
begrenzt, damit Dev ≤1 Slot nutzt und Prod ≥1 Slot behält. Die parallele
Prod+Dev-Last ergab keine unverhältnismäßige Prod-Beeinträchtigung (Prod-Latenz
sogar niedriger als Dev). Adapter-Budget beider `cap margin 1024`.

## 7. Rollback

- **Dev-Gateway:** `config.json.pre-r210-20261231-195206` zurückspielen +
  `/etc/init.d/ai-buddy-gateway restart` (Prod-Gateway unberührt).
- **Isolation:** vorherige kanonische Ruleset-Version aus Git neu installieren +
  `aibuddy-isolation.service` neu starten (die 8887-Regeln sind additiv).
- **Dev-Adapter:** `ai-buddy-adapter-dev.service` stoppen/deaktivieren (Prod-Adapter
  `:8886` unberührt).

## 8. Verbleibende Punkte

1. Echter Reboot-Test der Bootpersistenz (separate Betreiberfreigabe).
2. Vollständiger extern authentifizierter ai-dev-Test mit einem Dev-API-Key (in
   `keys-staging.json` hashiert; nur der Betreiber verfügt über den Klartext-Key) —
   die Gateway→Adapter-Strecke ist mit dem Dev-Secret validiert.
3. gpu25-Stilllegung bleibt eine separate Entscheidung (gpu25 dient als
   Rollback-Referenz und läuft weiter).