<!-- pi-language: de -->
# R207a — Cutover-Blocker auflösen

<!--
Dieser Bericht dokumentiert die Auflösung der in R207 (Commit a56c6f1) offenen
Cutover-Blocker. Er ist secretfrei. Keine produktive Umschaltung des LLM-/ASR-
Verkehrs; das Router-Log-Forwarding wurde auf Wunsch des Betreibers auf aibuddy
umgestellt.
-->

## 0. Zusammenfassung

**Status: ERLEDIGT** mit dokumentierten Betreiber-Entscheidungen. Die in R207
offenen Blocker (VM-Backup, gpu25-LLM-Rollback-Ziel, diphda-Schlüsselrechte,
Syslog-Forwarding) sind bearbeitet bzw. für den Betreiber vorbereitet.

## 1. VM-Backup aibuddy auf pve-prod

pve-prod (`pi@192.168.0.158`) SSH verweigert derzeit (publickey,password), daher
kann der Assistent kein vzdump ausführen. Erforderliche Schritte für den
Betreiber (manuell auf pve-prod):

1. aibuddy-VMID ermitteln: `qm list` bzw. `pvesh get /cluster/hosts` / Web-UI.
2. Backup-Verzeichnis prüfen: `ls /var/lib/vz/dump` bzw. konfigurierten Storage.
3. Manuelles Backup: `vzdump <VMID> --mode snapshot --compress zstd --storage
   <backup-storage> --prune-backups keep-last=3` (Retention nach Bedarf).
4. Alternativ als Cron-Job: `pvesh create /cluster/backup --schedule ...` oder
   `/etc/pve/jobs.cfg` / Web-UI "Backup job" für die aibuddy-VM.
5. Verifikation: `qm termproxy`/Restore-Trockenlauf in isolierter VM.

**Status: vorbereitet, Ausführung beim Betreiber** (pve-prod-Zugriff fehlt).

## 2. gpu25-LLM-Backend (Rollback-Ziel)

Read-only-Prüfung:

- `gewell.service` (User-Unit) auf gpu25 ist **disabled + inactive**.
- Binary `~/gewell-main/build/gewell` und Modelle `gemma4-31b-g32` +
  `gemma4-31b-assistant-w8` sind **präsent**.
- gpu25 `:8890` (strata) läuft; gpu25 `:8889` (gewell) ist down.

**Wiederherstellungsmöglichkeit (nach Freigabe, gpu25-Änderung):**

```
systemctl --user enable --now gewell.service   # auf gpu25, als holu
```

Danach `curl 127.0.0.1:8889/health` und Adapter-/Gateway-Healthcheck. **Kein
Restart ohne Freigabe.** Solange gpu25-gewell down ist, ist das gpu25-Rollback-
Ziel für die LLM-Strecke nicht funktionsfähig.

## 3. Image-Route

`/images` bleibt **unverändert auf gpu25** (`10.78.0.10:8188`, Teveration). Die
Bildgenerierung wird separat migrier und ist **kein Blocker** für den LLM-/ASR-
Cutover.gpu25 bleibt solange für `/images` erhalten.

## 4. diphda WireGuard-Key-Berechtigungen

Befund: `~/etc/wireproxy/wg.key` war **664** mit ACL `other::r--` (weltlesbar),
Verzeichnis `~/etc/wireproxy` war **775**. `wireproxy.conf` enthält einen
PrivateKey; die Backups `wireproxy.conf.bak` und `.pre-15b` waren **664**.

Durchgesetzt (Betreiberfreigabe):

- `wg.key` → **0600**, weltlesbare ACL entfernt.
- `~/etc/wireproxy` → **0750**.
- alle `wireproxy.conf*` → **0600**.

**Rotationsbewertung:** `wg.key` war seit mind. 2026-12-10 weltlesbar. Der
exponierte WireGuard-Private-Key ist **als potenziell kompromittiert zu behandeln**.
Eine kontrollierte Rotation (neues KeyPair auf diphda + Updating des uberspace-
Peers auf Flint 2) ist ein separater, freigabepflichtiger Produktionseingriff und
wurde **nicht** ausgeführt; Empfehlung: Rotation zeitnah planen.

## 5. Flint-2-Router-Log-Forwarding (Syslog)

Befund: `system.@system[0].log_ip` war `10.78.0.10` (gpu25), `log_port` 5514,
`log_protocol` udp.

Durchgesetzt (Betreiberfreigabe "auf aibuddy umstellen"):

- `uci set system.@system[0].log_ip=10.78.0.11; uci commit system;
  /etc/init.d/log restart` → log_ip jetzt `10.78.0.11`.
- **R110-End-to-End-Test bestanden:** `logger -t ai-buddy-gateway
  r207a-e2e-test-from-flint2` auf Flint 2 wurde über den Forwarding-Pfad an
  aibuddy gesendet und in `~/logs/ai-buddy-gateway-syslog.log` persistiert.

**Rollback:** `uci set system.@system[0].log_ip=10.78.0.10; uci commit system;
/etc/init.d/log restart` (Syslog zurück zu gpu25).

## 6. Secret-Prüfung

`docs/deployment/r207/config-prod-live-snapshot.json` und
`config-prod-aibuddy.json` enthalten **keine Secrets** (nur `listen`, `routes`,
`resource_pools`, `trusted_proxies` und die Datei-Referenz `keys_file`).
Secret-Muster-Scan: keine Treffer. Keine sensiblen Werte ausgegeben.

## 7. Aktualisierte Go/No-Go-Checkliste für R208

| # | Kriterium | Status |
| --- | --- | --- |
| 1 | aibuddy gewell/adapter/parakeet/syslog aktiv + boot-persistent | PASS |
| 2 | Neue Gateway-Konfiguration laufzeit-validiert, nicht aktiviert | PASS |
| 3 | UDP-5514-Isolation angewendet + signatur-getestet | PASS |
| 4 | aibuddy Reboot-Test bestanden | PASS |
| 5 | Syslog-Forwarding auf aibuddy umgestellt + E2E-Test | PASS |
| 6 | diphda wg.key/wireproxy-Rechte gehärtet (0600/0750) | PASS |
| 7 | WireGuard-Key-Rotation bewertet | OFFEN (Betreiber-Entscheidung) |
| 8 | VM-Backup von aibuddy erstellt | OFFEN (Betreiber, pve-prod-Zugriff) |
| 9 | gpu25-Rollback-Ziel LLM-funktionierend | OFFEN (gewell down; Restart nach Freigabe) |
| 10 | `/images`-Migrationsentscheidung | OFFEN (separater Task) |
| 11 | Betreiber-Freigabe für produktiven LLM-/ASR-Routenwechsel | OFFEN |

## 8. Verbleibende Betreiberentscheidungen

1. **WireGuard-Key-Rotation** auf diphda (kompromittiert-Annahme) — zeitnah planen.
2. **VM-Backup** auf pve-prod ausführen (Zugriff fehlt dem Assistenten).
3. **gpu25-gewell-Neustart** (Rollback-Ziel LLM) — nur nach Freigabe.
4. **Bildgenerierungs-Migration** (/images) als separater Task.
5. **Produktiver LLM-/ASR-Routenwechsel** (R208) — explizite Freigabe.