<!-- pi-language: de -->
# R203 — Migrationsstatus `gpu25` → `aibuddy`

**Stand:** 2026-12-31<br>
**Auftrag:** Bestandsaufnahme der Migration von `gpu25` auf `aibuddy`, Abgleich mit R200/R201/R202, Erfassung offener Abhängigkeiten und vollständiger Restaufgabenliste.<br>
**Modus:** ausschließlich read-only Bestandsaufnahme und Dokumentation. Keine Installationen, Konfigurationsänderungen, Service-Restarts, Reboots, Produktionsumschaltungen oder Pushes; Secret-Ausgaben sind ausgeschlossen.

**Gesamtstatus:** Die Migration ist technisch vorbereitet, aber **nicht produktiv umgeschaltet**. `aibuddy` verfügt über einen reproduzierten, funktionsfähigen gewell-Stack und einen abgeschlossenen administrativen Bootstrap. Die produktive Request-Kette läuft weiterhin über `gpu25`, Flint 2 und Uberspace. Für einen Cutover sind WireGuard-Enrollment, Adapter-/Isolation-Deployment, Gateway-Routenänderung und Betreiberfreigaben erforderlich.

> **Update (R204–R209, 2026-12-31):** Der produktive Cutover ist inzwischen
> **durchgeführt**. aibuddy ist als Backend-Peer (10.78.0.11) in WireGuard +
> Isolation enrolled (R204/R205); Gewell (R202), Inferenz-Adapter + Syslog-Receiver
> (R205), Parakeet (R206) und Teveration (R209) laufen boot-persistent auf aibuddy.
> Die Flint-2-Prod-Gateway-Routen `/llm`, `/llm/v1/models`, `/asr` (R208) und
> `/images` (R209) zeigen auf aibuddy (10.78.0.11). `gpu25` bleibt ausschließlich als
> Rollback-Ziel erhalten (Stilllegung erst nach Betreiberentscheidung). Details:
> `docs/deployment/r208-production-cutover.md` und
> `docs/deployment/r209-teveration-cold-rebuild.md`.

## 0. Scope und Schutzregeln

R203 erfasst nur den Migrationsstatus. Nicht Teil dieses Auftrags waren:

- Installation oder Neustart von Produktionsdiensten;
- Änderungen an WireGuard, nftables, Gateway, Uberspace oder Router;
- Produktions-Cutover, Blue-Green-Umschaltung oder Altinfrastruktur-Abschaltung;
- neue Inferenz-Engines, Modelldownloads oder Lasttests;
- Änderungen an Secrets, Schlüsseln oder unverwandten Dateien sowie keine Pushes.

Es wurden keine privaten Schlüssel, API-Keys, WireGuard-Keys oder Key-Digeste ausgegeben.

## 1. Executive Summary

| Bereich | Status |
|---|---|
| `aibuddy` Bootstrap (R201) | **PASS**; GPU-Powerlimit, Persistence, User-Systemd, Verzeichnisse und CUDA-Umgebung dokumentiert |
| `aibuddy` gewell (R202) | **PASS**; Engine, Modelle, User-Service, Funktionstests und Benchmarks reproduzierbar |
| `aibuddy` Gewell-Anpassung | **aktiv**; `GEWELL_MAX_CONNECTIONS` Default 8, Engine läuft mit `--max-connections 8` |
| produktive Kette | **weiterhin `gpu25`**; `aibuddy` ist nicht in den öffentlichen Pfad eingebunden |
| LLM-Produktionspfad | **eingeschränkt**; `gpu25` gewell inaktiv, Adapter-Upstream `:8889` down, R200-OPS-1 bleibt offen |
| WireGuard-Migration | **offen**; neues aibuddy-Enrollment und Flint-2-Peer-Änderung erforderlich |
| nftables/Isolation | **offen**; aibuddy hat kein Isolation-Regelwerk, R200-P0-2 bleibt offen |
| Adapter/ASR/Syslog auf aibuddy | **nicht installiert**; gpu25 bleibt Betriebsquelle |
| Backup/Rollback | **nicht vollständig ready**; gpu25-WG-Key fehlt im Backup, wireproxy-Backup veraltet, kein VM-Backup |

Die wichtigsten verbleibenden Blocker sind R200-P0-1 (WireGuard-Identität), R200-P0-2 (Isolation-Regelwerk), R200-OPS-1 (produktioneller LLM-Pfad) sowie die fehlende Adapter-/Gateway-Verdrahtung auf `aibuddy`.

## 2. Komponentenmatrix `gpu25` ↔ `aibuddy` ↔ Ziel

| Komponente | `gpu25` Ist | `aibuddy` Ist | Ziel/Migration | Offene Punkte |
|---|---|---|---|---|
| Gewell-Engine | `gewell.service` inactive, disabled; `:8889` nicht lauschend | `gewell.service` active/enabled, `127.0.0.1:8889` healthy | aibuddy als neue Engine-Basis | Produktions-LLM-Pfad bleibt beeinträchtigt, bis Adapter/Gateway umgestellt sind |
| Gewell-Modell | `gemma4-31b-g32` vorhanden, aber Engine gestoppt | pinverified G32 + W8 Assistant, `gewell verify` PASS | gleiche Modelle auf aibuddy | keine neuen Modellquellen nötig |
| Inferenz-Adapter | `ai-buddy-adapter.service` active/enabled, `10.78.0.10:8886` | nicht installiert | muss auf aibuddy deployed werden | R200-P0-2 Isolation-Gate, Secret-Deployment |
| Parakeet ASR | `parakeet.service` active/enabled, `:5092` | nicht installiert | für `/asr` auf aibuddy erforderlich | Modellquelle/Checksumme aus R200 P2-4 |
| Syslog-Receiver | `ai-buddy-syslog-receiver.service` active/enabled | nicht installiert | für R110-Request-Logs erforderlich | Deployment nach aibuddy |
| Teveration Bild | `teveration-serve.service` active/enabled, `10.78.0.10:8188` | nicht installiert | sekundär; Entscheidung offen | R200-P2-1, CPU-/Thread-Budget auf 4C/8T |
| WireGuard-Backend | `wg-quick@aibuddy_backend` active/enabled, `10.78.0.10/24` | kein aibuddy-Enrollment | neues Schlüsselpaar + Flint-2-Peer | R200-P0-1, Adressentscheidung |
| wireproxy/diphda | Tunnel zu Flint 2 dokumentiert | nicht auf aibuddy | diphda bleibt öffentlicher Einstieg | wireproxy-Backup veraltet, Versionspin fehlt |
| nftables-Isolation | `aibuddy-isolation.service` active/enabled | nicht installiert | muss auf aibuddy deployed werden | R200-P0-2 live ≠ Repo |
| Go-Gateway | Flint 2 Routen zeigen auf `10.78.0.10` | nicht betroffen | Routen/Peer auf aibuddy umstellen | Betreiberfreigabe + Instance-Restart |
| diphda-Proxy | `serve-staging.py` `:8888` produktiv | nicht betroffen | bleibt, solange Domain auf diphda zeigt | `wireproxy-guard.sh`-Drift |
| Monitoring | prod-monitor prüft öffentliche Kette | nicht installiert | nach Cutover auf aibuddy-Pfade prüfen | R200 F14/F16 |

## 3. Gewell auf `aibuddy`

### 3.1 Effektive Konfiguration und Service

| Punkt | Ist-Zustand |
|---|---|
| Unit | `/home/holu/.config/systemd/user/gewell.service`, active und enabled |
| Startskript | `/home/holu/src/start-gewell.sh --supervise` |
| Binary | `/home/holu/build/gewell/gewell`, `gewell 0.3.0` |
| Modell | `gemma-4-31b-g32`, HF-Revision `20e3cbde5656556cdc36a9506a7e64abc145df6a` |
| Assistant | W8, HF-Revision `853a605c0cf4bc4cef1711b439cced9920be4704` |
| GPU | RTX 3090 per UUID, aktuell Index 0 |
| Endpoint | `127.0.0.1:8889`, Health `status=ok` |
| KV | GPU 3072 MiB, CPU 8192 MiB |
| Batch | `--max-batch 2` |
| MTP | Tiefe 5 |
| Connections | `--max-connections 8` |
| CUDA | `/usr/local/cuda-13.5`, cuDNN aus holu-venv |

Laufende Engine-Args (read-only erfasst):

```text
/home/holu/build/gewell/gewell --log-format human serve-http \
  --model-dir /home/holu/models/gewell/gemma4-31b-g32 \
  --vision /home/holu/models/gewell/gemma4-31b-g32/vision.safetensors \
  --assistant /home/holu/models/gewell/gemma4-31b-assistant-w8/model.safetensors \
  --mtp-depth 5 --kv-local-format fp8 --kv-global-format fp8 \
  --kv-cache-gpu-mib 3072 --kv-cache-cpu-mib 8192 \
  --prefill-batch-tokens 2048 --image-max-soft-tokens 1120 \
  --max-batch 2 --max-connections 8 \
  --model gemma-4-31b-g32 --host 127.0.0.1 --port 8889
```

Die Unit setzt selbst kein `GEWELL_MAX_CONNECTIONS`; wirksam ist der Default aus `start-gewell.sh`.

### 3.2 `max-connections`-Anpassung

Seit R202 wurde in `proxy/start-gewell.sh` eine Umgebungsvariable `GEWELL_MAX_CONNECTIONS` mit Default `8` eingeführt und an `--max-connections` übergeben. Diese Änderung wurde auf `aibuddy` in `/home/holu/src/start-gewell.sh` übernommen und der Service neu gestartet. Backup der vorherigen Live-Datei:

```text
/home/holu/src/start-gewell.sh.pre-max-connections-20261231-075041
```

Wichtige Hashes nach der Anpassung:

| Datei | SHA256 |
|---|---|
| `/home/holu/src/start-gewell.sh` | `ede6ab51e78ba8b6a6a6e02eab15bf2b781a51ab279232fbd79a34d70ab55596` |
| `/home/holu/.config/systemd/user/gewell.service` | `2f571965e4a4c565ad627fe958ae55113dc00eabc2f1340a3a030468a1c994bd` |
| `/home/holu/build/gewell/gewell` | `2fabc3057c90121ff81f4f509ba7f4d245b3f48cf6abd79f2b5ed22de2d7a170` |
| `/home/holu/models/gewell/r202-manifest.json` | `10f78ff29a6ce26186acb7b2c3304cd406b81e1b2132809c0789b2dfb4065e4e` |

### 3.3 Funktionstests und Benchmarks

Bereits in R202 verifiziert und als Evidenz vorhanden:

| Test | Ergebnis |
|---|---|
| Health/Modellliste | PASS |
| Deutsch/Englisch, Streaming, Multi-Turn | PASS |
| MTP-Aktivierung | PASS, Depth 5 |
| Zwei parallele Requests | PASS |
| Kontrollierter Restart | PASS |
| 1k/8k/32k Einzel- und Parallel-Benchmarks | PASS, keine OOM/CUDA/Xid |

Evidenzpfade: `/home/holu/logs/r202-functional/`, `/home/holu/logs/r202-bench/results-1k-8k-v2.json`, `/home/holu/logs/r202-bench/results-32k-v2.json`. Die Benchmarks wurden vor der `max-connections`-Anpassung gefahren; diese Änderung erhöht die akzeptierte HTTP-Verbindungsgrenze, nicht die Inferenz-Parallelität (`--max-batch 2` bleibt unverändert).

### 3.4 Host-/GPU-Zustand

| Ressource | Ist-Zustand |
|---|---|
| CPU | Xeon W-2223, Gast-Sicht 8 CPUs, Operator-Bestätigung 4C/8T |
| RAM | 45 GiB, Swap 8 GiB ungenutzt |
| GPU | RTX 3090, 250 W Limit, Persistence Enabled, ca. 22,9 GiB VRAM genutzt |
| Storage | Root 98 GiB, ca. 40 GiB frei; Modelle 20 GiB, Build 559 MiB, venv 1,6 GiB |

## 4. WireGuard, wireproxy und nftables

### 4.1 Bestehender Zustand

Die dokumentierte und live verifizierte Kette bleibt:

```text
Uberspace diphda
  serve-staging.py :8888
    └─ wireproxy 127.0.0.1:18888 -> 10.77.0.2:8888
Flint 2
  ai-buddy-gateway config-prod listen 10.77.0.2:8888
    routes -> 10.78.0.10:8886 / :5092 / :8188
gpu25
  wg-quick aibuddy_backend 10.78.0.10/24
  adapter :8886, parakeet :5092, teveration :8188
```

Aktuelle read-only-Erfassung auf `gpu25`:

| Dienst/System | Zustand |
|---|---|
| `wg-quick@aibuddy_backend.service` | active, enabled |
| `aibuddy-isolation.service` | active, enabled |
| `ai-buddy-adapter.service` | active, enabled |
| `parakeet.service` | active, enabled |
| `teveration-serve.service` | active, enabled |
| `hyoai-proxy.service` | active, enabled |
| `ai-buddy-syslog-receiver.service` | active, enabled |
| `gewell.service` | inactive, disabled |
| `autossh-tunnel.service` | inactive, disabled |
| `strata.service` / `qwen4-35b.service` | not-found, aber `:8890` lauscht weiterhin |

### 4.2 Geplanter Zustand auf `aibuddy`

Für die Migration müssen die folgenden Punkte mit Betreiberfreigabe umgesetzt werden:

1. Neues WireGuard-Schlüsselpaar auf `aibuddy` und Enrollment als `wg-quick@aibuddy_backend`.
2. Entscheidung, ob `aibuddy` die Adresse `10.78.0.10` übernimmt oder vorübergehend eine andere Adresse nutzt.
3. Flint-2-Peer-Konfiguration für `aibuddy` anpassen; die bestehende gpu25-Kette bleibt bis zum Cutover Rollback-Pfad.
4. `aibuddy-isolation.nft` aus versionierter Quelle auf `aibuddy` deployen und Signaturtest ausführen.
5. Adapter-Start-Gate erst nach Isolation-Marker und WireGuard-Adresse aktivieren.

R200-P0-1 bleibt offen: Das gpu25-WireGuard-Schlüsselpaar ist in keinem Backup. R200-P0-2 bleibt offen: Live-Regelwerk und Repo-Stand divergieren.

## 5. Inference-Adapter, Parakeet und Syslog-Receiver

| Komponente | gpu25 Ist | aibuddy Ist | Migration |
|---|---|---|---|
| Inference-Adapter | active/enabled, Repo-Stand mit lokalem Drift-Risiko | nicht installiert | muss aus `adapter/` deployed werden; benötigt Gateway-Secret und Isolation-Marker |
| Parakeet ASR | active/enabled, Repo-Unit und requirements | nicht installiert | für `/asr` erforderlich; Modellbezug ohne Checksumme (R200-P2-4) |
| Syslog-Receiver | active/enabled | nicht installiert | für R110-Request-Logs erforderlich |
| Teveration Bild | active/enabled, sekundär | nicht installiert | Entscheidung offen; CPU-Budget auf 4C/8T prüfen |

Der Adapter ist fail-closed: Ohne `/run/aibuddy-isolation.active` und die exakte WireGuard-Adresse schlägt der Start fehl. Das Adapter-Deployment auf `aibuddy` ist daher blockiert, bis Isolation und WireGuard abgeschlossen sind.

## 6. Verbleibende Abhängigkeiten von `gpu25`

| Abhängigkeit | Klassifikation | Effekt ohne Migration |
|---|---|---|
| Öffentliche LLM-/ASR-/Bild-Routen zeigen auf `10.78.0.10` | blockierend für Cutover | aibuddy erhält keinen produktiven Traffic |
| gpu25 WireGuard-Identität | blockierend für identischen Tunnel | neues Key-Paar und Flint-2-Änderung nötig |
| Adapter/Isolation auf gpu25 | blockierend für produktiven Pfad | aibuddy hat keinen Adapter |
| Parakeet/Syslog/Teveration auf gpu25 | blockierend für volle Featureparity | ASR/Logs/Bild fehlen auf aibuddy |
| Monitoring prüft öffentliche Kette | nicht blockierend, aber verifizierend | nach Cutover Adjustments nötig |
| Zweit-Engine/Altlasten auf gpu25 | nicht essentiell | Entscheidung F9/F15 bleibt offen |

Der produktive LLM-Pfad ist bereits jetzt eingeschränkt, weil `gpu25` gewell inaktiv ist und der Adapter auf `:8889` zeigt. `aibuddy` hat eine gesunde Engine, aber sie ist nicht produktiv verdrahtet.

## 7. Flint 2 und Uberspace: notwendige Änderungen

### 7.1 Flint 2

Erforderliche Änderungen nach Betreiberfreigabe:

- WireGuard-Peer für `aibuddy` ergänzen oder gpu25-Peer beim Cutover ersetzen.
- Gateway-Config `config-prod.json` so anpassen, dass `/llm`, `/asr` und optional `/images` auf die aibuddy-Adapter-Adresse zeigen.
- Gateway-Instance neu starten; Config-Änderungen haben keinen Hot Reload.
- Rollback-Optionen erhalten: alte Config, `ai-buddy-gateway.pre-r110-*` Binary-Backup und gpu25-Chain.

Abnahmekriterien:

- `wg show` Handshake < 60 s für aibuddy-Peer.
- Gateway antwortet ohne Key mit 401 und mit key auf Health/Model-Route.
- `/llm`, `/asr` und `/images` erreichen aibuddy-Endpunkte.
- Rollback auf gpu25-Chain dokumentiert und getestet.

### 7.2 Uberspace

Zwingend notwendig ist keine Uberspace-Änderung, solange `ai.kombrink.page` auf diphda `:8888` zeigt. Zu prüfen bzw. offen:

- `wireproxy.conf`-Backup aktualisieren (R200-P1-5).
- `wireproxy`-Versionspin dokumentieren (R200-P2-3).
- `wireproxy-guard.sh`-Drift bereinigen (R200-P2-10).
- `aibuddy4.me` Port 8891 Watchdog oder Backend-Umstellung (R200-P2-11).
- DNS und TLS bleiben plattformverwaltet und unverändert.

## 8. Abgleich R200/R201/R202

| R200-Bedingung | Status nach R201/R202/R203 |
|---|---|
| C1 WireGuard-Backup/Re-Enrollment | **offen**; gpu25-Key ungesichert, aibuddy nicht enrolled |
| C2 Isolation-Regelwerk versionieren/deployen | **offen**; aibuddy hat keine Regeln, gpu25 live ≠ Repo |
| C3 `start-gewell.sh` versionieren/portabel machen | **teilweise**; R202-User-Space-Skript und `GEWELL_MAX_CONNECTIONS` existieren, aber Repo-Drift ist nicht vollständig bereinigt |
| C4 Engine-Kette live verdrahten | **offen**; gpu25 gewell inaktiv, aibuddy nicht produktiv eingebunden |
| C5 Bildkette/wireproxy versionieren | **offen**; Teveration und wireproxy weiter unversioniert/optional |
| C6 Frontend-Build reproduzierbar | **offen**; keine Lockfile/Node-Pin |

R201 ist als administrativer Bootstrap PASS dokumentiert. R202 ist als gewell-Cold-Rebuild PASS dokumentiert. R203 ergänzt den Migrationsstatus, hebt aber keine R200-P0/P1-Blocker auf.

Neu erfasste Divergenzen seit R200:

- `gpu25` `gewell.service` ist jetzt disabled, war in R200 als enabled/inactive dokumentiert.
- `strata.service` und `qwen4-35b.service` sind nicht mehr auffindbar, während `:8890` weiterhin lauscht.
- `aibuddy` hat einen aktiven gewell-Service mit `--max-connections 8`, was in R200/R202 noch nicht enthalten war.

## 9. Backup- und Rollback-Readiness

| Artefakt/Readiness | Status |
|---|---|
| Gateway-Key-Stores und Configs auf Flint 2 | gesichert nach R200-Manifest, aber Key-Store bleibt Klasse 1 |
| gpu25 WireGuard-Key/Config | **fehlt im Backup** (R200-P0-1) |
| diphda wireproxy-Key/Config | Backup veraltet (R200-P1-5) |
| VM-Backup der Produktions-VM | fehlt (R200-P1-3) |
| aibuddy gewell-Modellbundle | über HF-Revision und SHA256 reproduzierbar |
| aibuddy Startskript/Unit/Binary | Hashes dokumentiert, aber noch kein vzdump/VM-Backup |
| Rollback gpu25 | möglich, solange gpu25-Chain unverändert bleibt; aktueller LLM-Pfad ist aber beeinträchtigt |
| Rollback Flint 2 Gateway | Pre-R110-Binary-Backup vorhanden |

Vor einem Cutover müssen mindestens WireGuard-Enrollment-Runbook, Isolation-Deployment, Adapter-Deployment und ein verifizierter Backup-/Rollback-Pfad für die neue VM abgeschlossen sein.

## 10. Seit R201 vorgenommene Änderungen und Entscheidungen

- R201 Bootstrap abgeschlossen: GPU-Powerlimit 250 W, Persistence Mode, User-Systemd/Linger, Verzeichnislayout, CUDA-Umgebung.
- R202 gewell-Cold-Rebuild abgeschlossen: gepinnte Quellen, CUDA 13.5, Modelle, Build, User-Service, Funktionstests und Benchmarks.
- `proxy/start-gewell.sh` wurde um `GEWELL_MAX_CONNECTIONS` mit Default `8` erweitert.
- Die Änderung wurde auf `aibuddy` deployed und der Service neu gestartet; Engine läuft mit `--max-connections 8`.
- Backup der aibuddy-Vorversion: `start-gewell.sh.pre-max-connections-20261231-075041`.
- Keine Produktionsumschaltung, kein Gateway-Change, kein WireGuard-Change, kein gpu25-Eingriff über die read-only-Erfassung hinaus.

## 11. Vollständige Restaufgabenliste

| ID | Aufgabe | Abhängigkeiten | Freigabe | Abnahmekriterium |
|---|---|---|---|---|
| M01 | WireGuard-Adress- und Peer-Plan für aibuddy festlegen | R203 | Betreiber | dokumentierte Entscheidung: `10.78.0.10` übernehmen oder temporäre Adresse |
| M02 | aibuddy WireGuard-Key/Config erstellen und gpu25-Key-Backup-Strategie klären | M01 | Betreiber | Runbook und Manifest-Hash, kein Secret in Git |
| M03 | Flint-2-WireGuard-Peer für aibuddy ändern | M02 | Betreiber | Handshake < 60 s, Ping diphda/gateway |
| M04 | Isolation-Regelwerk versioniert auf aibuddy deployen | M01 | Betreiber | Marker `/run/aibuddy-isolation.active`, Signaturtest PASS |
| M05 | Inferenz-Adapter auf aibuddy deployen | M03, M04 | Betreiber | Adapter startet, Gateway-Secret wirksam, `/llm`-Gate 401/200 |
| M06 | Parakeet ASR auf aibuddy installieren und testen | R201-Basis | Betreiber | `:5092/health` 200, Gateway `/asr` erreichbar |
| M07 | Syslog-Receiver auf aibuddy deployen | R201-Basis | Betreiber | Request-Logzeilen mit R110-Format |
| M08 | Bildkette/Teveration auf aibuddy entscheiden und bei Ja deployen | M01, CPU-Budget | Betreiber | `/images/health` 200 oder dokumentierter Verzicht |
| M09 | Flint-2-Gateway-Routen auf aibuddy umstellen | M05, M06, M07, M08 je nach Scope | Betreiber | Routen 401/200, keine 5xx-Welle im Canary |
| M10 | diphda wireproxy-Backup aktualisieren und Versionspin dokumentieren | R203 | Betreiber | Backup-Hash == live, Guard-Drift bereinigt |
| M11 | Uberspace-Backends und aibuddy4.me-Check verifizieren | M09 | Betreiber | `ai.kombrink.page/healthz` 200, Domain-Mapping dokumentiert |
| M12 | VM-Backup-/Restore-Job für aibuddy einrichten | M01 | Betreiber | verifiziertes vzdump oder dokumentierte Alternative |
| M13 | Produktions-Canary und Blue-Green-Cutover | M03–M12 | Betreiber | Monitor 5/5, keine 5xx-Welle, Rollback getestet |
| M14 | gpu25-Rollback-/Stilllegungsentscheidung nach Canary | M13 | Betreiber | dokumentierte Entscheidung, keine informelle Abschaltung |
| M15 | R200/Baseline-Doku über gpu25-Unit-Divergenz und max-connections aktualisieren | R203 | keine | Doku-Commit ohne Secrets |
| M16 | R200-Follow-ups C5/C6 und Altlasten separate beauftragen | R203 | Betreiber | separate Tasks mit eigenen Abnahmekriterien |

## 12. Abschluss

R203 dokumentiert den Ist-Stand der Migration ohne Produktionsänderungen. `aibuddy` ist für den gewell-Bereich reproduzierbar und funktionsfähig, aber noch nicht produktiv eingebunden. Die verbleibenden Blocker sind primär WireGuard, Isolation, Adapter-Deployment und Flint-2-Routen. Bis zu diesen Abschlüssen bleibt `gpu25` trotz beeinträchtigter LLM-Kette der maßgebliche Produktionspfad und Rollback-Anker.