<!-- pi-language: de -->
# R200 — Cold-Rebuild Readiness Audit

**Stand:** 2026-12-30 · **Repo-Bezug:** `develop` = `14565aa` (Worktree `aibuddy-develop`; `main` ist mit `c0c50c2` vom 2026-12-14 im Hauptworktree im Rückstand und wurde für dieses Audit nicht verwendet)
**Modus:** ausschließlich lesend — keine Änderungen, keine Neustarts, keine Paketgriffe, keine Lasttests, keine Commits/Pushes, keine Secrets in Ausgaben.
**Frage:** Kann die AI-Buddy-Produktion auf einer frisch installierten GPU-VM ohne die bisherige `gpu25` vollständig neu errichtet werden — nur aus Repository, versionierten Upstream-Komponenten, Install-/Deployment-Skripten, explizit gesicherten Konfigurationen/Secrets/persistenten Daten und dokumentierten Modellquellen?

> **Lesehilfe:** `F` = belegte Tatsache (Sonde, Datei, Hash, Journal). `S` = Schluss aus Tatsachen.
> `A` = Annahme (unbelegt). `U` = nicht überprüfbar (UNKNOWN).
> Diese Version ersetzt den Tag-alten Entwurf vom 30.12. 13:32, dessen Kernbehauptung
> („laufende Chat-Engine ist `llamAmpere`/`llama-server` auf `:8890`") **falsch** ist; siehe §C.6.

## 0. Scope des Audits (Auftraggeber-Vorgabe vom 30.12.2026)

| Stufe | Komponenten | Konsequenz für das Audit |
|---|---|---|
| **essentiell** | `gewell` (Engine), Python-Inferenz-Adapter, WS-/WireGuard-Tunnel (wireproxy + `aibuddy_backend`), Go-Gateway | Cold Rebuild **muss** diese Kette aus Repo + gesicherten Daten reproduzieren |
| **wichtig** | HyoAI-Frontend (`frontend/`, `staging/serve-staging.py`), Website/Statik (`website/`, `kombrink.page`, `aibuddy4.me`) | müssen rekonstruierbar sein |
| **sekundär** | Parakeet (ASR), Teveration (Bild) | Rebuild soll möglich sein, Defizite sind P2/P3 |
| **nichtessenziell / Altlast** | `strata`, `llamAmpere`, Qwen4-/Glimmer-Modelle, Asset Furnace, Legacy-Monolith `hyoai-serve` | Rebuild ist **nicht** gefordert; Zustand muss aber klassifiziert werden |

## 0.1 Betriebslage zum Auditzeitpunkt (verifiziert)

**Der öffentliche Chat-Pfad ist am Audit-Tag seit 08:30 MEZ defekt.** Das ist kein Rebuild-Problem,
sondern ein Betriebsbefund, und er blockiert die Abnahmekriterien aus §5.7.

- `gewell.service` war ab Boot 07:11:56 aktiv (`F`: Journal „Ready — http://127.0.0.1:8889", 07:12:13)
  und wurde **manuell gestoppt**: `Stopping gewell.service` 08:30:24, `Stopped` 08:30:28
  (`F`: `journalctl --user -u gewell.service`; die Unit bleibt `enabled`).
- Erster 502 im Adapter eine Sekunde später: `2026-12-30T07:30:30.213Z "GET /llm/v1/models HTTP/1.1" 502`
  (`F`: `journalctl --user -u ai-buddy-adapter.service`; durchgehend seit 08:30, ca. alle 60 s = Monitor-Probe).
- Adapter und Legacy-Proxy zeigen beide auf `127.0.0.1:8889`; dort ist nichts mehr
  (`F`: `ss -ltnp` zeigt kein 8889; `curl 127.0.0.1:8889/healthz` → refused).
- Unverändert gesund: `/` = 200 (48 739 B), `/healthz` = 200, `/llm/v1/models` unauthentisiert = 401
  (Gateway-Auth vor Upstream), `GET 10.78.0.10:5092/health` = 200 (ASR),
  `GET 10.78.0.10:8188/health` = 200 (Bild) (`F`: öffentliche und interne Sonden).
- Auf `:8890` läuft eine **andere** Engine als in der Doku angenommen: `strata` control `0.1.96`,
  engine `0.1.94-linux-x86_64-cuda-cuda13`, Launch-Profil `iq3_s-256k`, Modell
  `qwen3.8-flash-next-iq3_s`, Modellname aus `/health` = `qwen3.8-flash-next-iq3_s`,
  `service: strata`, `max_context: 262144` — gestartet 14:01:40 aus einer interaktiven `-bash`
  (Eltern-PID 38218, Session-Scope, **keine Unit**) (`F`: `ps`, `/health`, Launch-JSON).
  `qwen4-35b.service` ist `inactive`/`disabled`; das Skript `~/qwen4-35b.sh` würde eine
  `llamAmpere`-`llama-server`-Instanz mit hartcodierter GPU-UUID und `--api-key` in der
  Kommandozeile starten (`F`: Dateiinhalt, hier nicht zitierbar).

`S`: Die dokumentierte und vom Betreiber als wesentlich definierte Kette (Gateway → Adapter → gewell)
ist rekonstruierbar, aber aktuell **nicht funktionsfähig**, weil die Engine abgeschaltet ist und der
Laufbetrieb auf eine nicht versionierte Zweit-Engine (`:8890`) verlegt wurde, die an keiner Stelle in
der Produktionskette eingehängt ist. `S`: Ein Rebuild nach Stand der Doku würde die **richtige** Kette
ergeben, aber die **aktuelle Runtime** (inkl. ~267 GB Zweit-Modellbestand) verlören.

---

## A. Repository und Dokumentation

### A.1 Versionierte Komponenten (Stand `develop` `14565aa`)

| Repo-Pfad | Rolle | Stand/Letzter Change | Beweislage |
|---|---|---|---|
| `engine/` | gewell-Engine (C++/CUDA), Version `0.3.0` | Upstream `github.com/leDissolution/gewell` @ `305b28c` (2026-12-01) | `F`: `engine/CMakeLists.txt` md5 `39f2977d4efb` == Build-Baum `gpu25:~/gewell-main/CMakeLists.txt`; `gewell --version` = `0.3.0`; Upstream-Checkout sauber (`git status` leer) |
| `adapter/` | Inferenz-Adapter + KV-Budget + Deploy-Units + Firewall-Isolation | R121 (27.12.), R130 (28.12.) | `F`: Hashes in §C.1 |
| `gateway/` | Go-Gateway (AuthN/AuthZ, Routing, Pools) + `deploy/openwrt/` + `deploy/production/` | R120 (27.12.) | `F`: `gateway/go.mod` (go 1.27); Init-Skripte identisch zu Router (`8da720c69c81`, `c35c1211580e`) |
| `staging/` | `serve-staging.py` (Produktions- **und** Staging-Proxy auf diphda), Watchdogs, `wireproxy-guard.sh` | R110 (23.12.) | `F`: Hashes in §C.1 |
| `frontend/` | HyoAI als git-subtree (`hyoai-upstream` v1.10.1) + Overlays | 17.Xb (Logo-Backport) | `F`: `git log --grep="Squashed 'frontend/'"` → `09f71b7` u. a. |
| `proxy/` | Legacy-Monolith `hyoai-serve.py` + Start/Stop-Skripte (Rollback-Pfad) | 15f (23.12.) | `F`: Hashes in §C.1 |
| `asr/` | Parakeet-Service, `requirements.txt`, Dockerfiles | 15f.4 | `F`: Pin `onnx-asr[hub]==0.12.0`, Rest Range-Pins |
| `config/` | `config.json`, Overrides, `patches/*.patch` (4), i18n | 20.12. | `F`: Build-Reihenfolge dokumentiert |
| `scripts/` | `gewell.service`, `hyoai-proxy.service`, `parakeet.service`, `strata.service`, `config-deploy.py`, `sync-to-gpu25.sh` | 20.12. | `F` |
| `monitoring/` | `prod-monitor.py`, `staging-monitor.py`, Watchdogs | 23.12. | `F`: Checks `https,ui,api,asr_health,llm_gate` gegen `https://ai.kombrink.page` |
| `syslog-receiver/` | Gateway-Log-Empfang auf gpu25 (R110) | 23.12. | `F`: Unit-Hash identisch |
| `website/` | Landing/About/Contacts + `build.py` + Tests, `dist/` | 17.3 | `F`: `website/dist/index.html` md5 `2ff0e637…` == diphda `~/aibuddy4-site/index.html` |
| `bench/`, `docs/benchmarks/` | Teveration-CPU-Benchmarks | 23.12. | `F` |
| `docs/` | 18 versionierte Markdown-Dateien, s. A.2 | 28.12. | `F`: `git ls-files docs` |

### A.2 Dokumentationsinventur

`README.md` (Architektur Release 0.1.0, Komponenten-/Topologietabellen, gpu25-Dienste),
`AGENTS.md` (Produktionsschutz, Secret-Regeln), `CHANGELOG.md`, `TODO.md`;
`docs/deployment/`: `production-baseline.md` (Baseline 2026-12-20 + Historie 2026-12-12),
`backup-restore.md`, `config-management.md`, `release-0.1.0-gateway-topology.md`,
`staging.md` (1227 Z.), `staging-gateway-adapter.md`, `production-logo-backport-17xb.md`;
`docs/hardware/hw2-acceptance-t5820.md`; `docs/gateway/proxy-inventory.md`;
`docs/handoff/HANDOFF.md` (+ `MANIFEST.sha256`, `restore.sh`); `docs/design/website.md`;
`docs/backlog/` (3: `staging-followups.md`, `cpu-emergency-llm.md`, `ssh-tunnel-hardening.md`),
`docs/benchmarks/teveration-cpu-20261223.md`, `docs/ai-buddy-README.md`,
`docs/handoff/{MANIFEST.md,upstream-issue/ISSUE.md}`; `engine/docs/` (`build.md`, `models.md`,
`launch.md`, `cli.md`, `http-api.md`, `cache.md`, `offline.md`, `benchmark.md`).

**Befunde zur Doku:**

1. **Kein Cold-Rebuild-Handbuch.** Es gibt keine durchgehende Runbook-Folge „leere VM → produktive
   Instanz". Die Information liegt verstreut über `production-baseline.md` (Ist), `backup-restore.md`
   (Restore-Splitter), `release-0.1.0-gateway-topology.md` (Migration 2026), `engine/docs/*`
   (Engine-Bau), `docs/design/website.md` §„Reproduzierbarer HyoAI-Build" (Frontend). `F`: Quersuche.
2. **Doku-Lücke gpu25-Tunnel:** `wg-quick`-Konfiguration und Schlüssel der gpu25 (`/etc/wireguard/`,
   root-only) sind in keiner Doku und in keinem Backup (§E, R200-P0-1). `F`: Backup-Listings §C.5.
3. **Doku-Widerspruch Engine-Träger:** `README.md` (Zeilen 168–172) nennt `qwen4-35b.service`
   („LLM-Server Port 8890") als gpu25-Dienst; diese Unit **liegt nicht im Repo** (nur
   `scripts/strata.service`). `production-baseline.md` (20.12.) beschreibt den Träger als
   „`llama-server` auf Port 8890, `qwen4-35b.service` (active)". Live ist 8890 eine `strata`-Instanz
   ohne Unit, `qwen4-35b.service` ist `disabled`. `F`/`S`: §0.1, §C.2.
4. **`docs/hardware/` ist unvollständig:** nur die Zweit-Maschine (HW2-08, A2000+3060) ist erfasst;
   für die Zielhardware (3090 + A2000) und den Ist-Zustand von `pve-prod` fehlt jeder Abnahmepunkt (§G).
5. **`docs/handoff/HANDOFF.md` ist der einzige Ort mit Modell-SHA256 und `hf`-Quellen** — für das
   gewell-Bundle ausreichend, aber als „Handoff" der Migrationsphase 2026-12 beschriftet und damit
   inhaltlich getarnt (P2). `F`: Zeile 65, 118–121.

## B. Istzustand gpu25 (VM `192.168.0.37`)

### B.1 Plattform

| Punkt | Wert | Quelle |
|---|---|---|
| VM | QEMU/KVM, `Q35 + ICH9`, OVMF, **Gast auf PVE-Host `192.168.0.83` (VM-ID 101, Name `gpu25`)** | `F`: `systemd-detect-virt`=kvm, DMI `Standard PC (Q35…)`, `kvm -id 101 -name gpu25` |
| VM-Ressourcen | 10 vCPU, 70 000 MiB RAM, 200 GB + 550 GB SCSI, `hostpci0` = `17:00.0`+`17:00.1`, `hostpci1` = `b3:00.0` | `F`: `ps`-KVM-Argumente |
| PVE-Host (alt) | `Precision 5820 Tower`, Xeon W-2245, 156 GB, `pve-manager/9.3.1`, Kernel `7.0.14-36-pve`, `intel_iommu=on iommu=pt`, vfio-pci-Bindungen für `10de:2204/1aef/2504/228e` u. a., **kein vzdump-Backup-Verzeichnis gefüllt** (`/var/lib/vz/dump` leer) | `F`: `pveversion`, DMI, `/proc/cmdline`, `modprobe.d`, `ls /var/lib/vz/dump` |
| Gast-OS | Ubuntu 26.04.1 LTS, Kernel `7.0.0-56-generic` | `F` |
| NVIDIA-Treiber | `nvidia-driver-580` = `580.178.04-1ubuntu1` (Ubuntu-Paket), dkms `nvidia/580.178.04` für `7.0.0-48` und `-56` | `F`: `dpkg -l`, `dkms status` |
| gpu_unlock | dkms `gpu-unlock/2.0.0`, Quelle `github.com/Zagitta/gpu-unlock` @ `7eb51bc`, Modul geladen, Kernel-Cmdline `gpu_unlock.targets=0000:01:00.0` (feste PCI-Adresse), Firmware `/lib/firmware/gpu-unlock/610.43.03` | `F`: `modinfo`, `git -C ~/gpu-unlock`, `/proc/cmdline` |
| GPUs | GPU 0 GeForce RTX 3090 24 576 MiB (23 512 MiB belegt), GPU 1 GeForce RTX 3060 LHR 12 288 MiB (idle) | `F`: `nvidia-smi` |
| Runtimes | Python 3.14.4, Node v22.22.1, npm 9.2.0, cmake 4.2.3, gcc 15.2.0, CUDA-Toolkits 13.1 und 13.3, kein Go gefunden | `F`: `--version`-Sonden |
| venvs | nur `~/venvs/parakeet` (Python 3.14.4) | `F` |
| Disks | `/` 199 GB (167 GB, 84 %), `/home` 550 GB (492 GB, 90 %) | `F`: `df -h` |
| Benutzer | ein privilegierter Benutzer `holu` (linger=yes), alle AI-Dienste als **User-Units** unter dieser UID; Gateway-Schichten laufen separat (Router/`nobody`, Uberspace/`kombrink`) | `F`: `loginctl`, `systemctl --user` |

### B.2 Dienste und Ports (live)

| Port | Prozess | Unit | Zustand |
|---|---|---|---|
| `10.78.0.10:8886` | `inference_adapter.py` (gewell/llama.cpp-kompatibler Upstream `127.0.0.1:8889`) | `ai-buddy-adapter.service` (enabled, active) | aktiv |
| `0.0.0.0:8890` | `strata` serve.server + `strata-host` engine 0.1.94 | **keine** (Session-Scope) | aktiv |
| `0.0.0.0:8888` | `hyoai-serve.py` (Legacy-Monolith, upstream `:8889`) | `hyoai-proxy.service` (enabled, active) | aktiv, ungenutzt |
| `127.0.0.1:8889` | gewell | `gewell.service` (enabled, **inactive**) | gestoppt 08:30 |
| `0.0.0.0:5092` | Parakeet ASR (CPU) | `parakeet.service` (enabled, active) | aktiv |
| `10.78.0.10:8188` | `teveration serve --cpu --threads 6` | `teveration-serve.service` (enabled, active) | aktiv |
| `10.78.0.10:8188`/`5092`/`8886` zusätzlich | durch nft-Tabelle `aibuddy_isolation` auf das WG-Backend beschränkt | `aibuddy-isolation.service` (System-Unit, enabled), Marker `/run/aibuddy-isolation.active` vorhanden | aktiv |
| `:8777`, `:5201` | Altlasten (Port-Prüfung: Alt-Prozess; `iperf3`) | keine | aktiv |
| `wg aibuddy_backend` | `10.78.0.10/24` | `wg-quick@aibuddy_backend.service` (enabled) | aktiv, Handshake < 2 min |
| `autossh-tunnel.service` | — | disabled | deaktiviert (Release 0.1.0 abgelöst) |

Weitere User-Units: `ai-buddy-syslog-receiver.service` (enabled/active), `assetfurnace.service`
(enabled/active, 3D-Werkzeug, nicht AI-Buddy-Kern), `user-session-migration.service`, Podman-Units.

### B.3 Tunnelkette (ist, verifiziert)

```
Uberspace (diphda, kombrink)
  ~/ai-buddy-prod/serve-staging.py --port 8888 --llm-upstream 127.0.0.1:18888
      └─ wireproxy [TCPClientTunnel] 127.0.0.1:18888 -> 10.77.0.2:8888
         WG-Interface diphda: 10.77.0.1/32, ListenPort 45600
Flint 2 (GL-MT6000, OpenWrt 21.02-SNAPSHOT, Kernel 5.4.238)
  /usr/bin/ai-buddy-gateway -config /etc/ai-buddy-gateway/config-prod.json   (läuft, nobody)
  listen 10.77.0.2:8888; routes: /llm + /llm/v1/models -> http://10.78.0.10:8886,
         /asr -> 10.78.0.10:5092, /images -> 10.78.0.10:8188
  Pools: llm-prod (60 rpm, max_concurrent 2, queue 4 / 10 s), stt-prod, models-prod; trusted_proxies 10.77.0.1/32
  WG aibuddy_backend: Peer gpu25 (10.78.0.10), WG uberspace: Peer diphda (10.77.0.1)
gpu25: wg-quick aibuddy_backend 10.78.0.10/24
```
`F`: `uberspace web backend list`, redigierte `wireproxy.conf`, redigierte `config-prod.json`,
`wg show`, `ss -ltnp`. Der **autossh-Rückwärtstunnel ist tot** (Unit disabled, kein Prozess) — der
laufende „WS-Tunnel" ist die WireGuard-Masche diphda↔Flint2↔gpu25. `S`.

### B.4 Altlasten und Zweitbestand (gpu25)

`llama-b13566`, `llamampere-{latest,v0.9.2.2,v0.9.3,v0.9.4,v0.9.6.1}-linux-x86_64-cuda12-server`,
`betelgeuze` (+ 608 MB Tarball), `betelgeuse-0.10.1-…tar.gz` (608 MB, 21.12.), `bf16bench`,
`audiocpp`, `assetfurnace`(-models), `Strata/`, `_internal/`, `~/2026-12-13.5.tar.gz` (19 MB),
`~/json`, `~/kernel-hw-errors.log`-gleiche Befunde im Hauptworktree, `~/picfg.tgz` (295 MB) auf dem
Entwicklerrechner. `F`: `ls ~`. Klassifikation: **4 — nicht mehr benötigt** (bis auf Entscheidungen in §5.6/F9).

## C. Soll-Ist-Abgleich (hashbasiert, md5)

### C.1 Übereinstimmung Repo ↔ live (Kernkomponenten)

| Artefakt | Repo `develop` | live | Befund |
|---|---|---|---|
| `adapter/inference_adapter.py` | `e1f3d313a4d1` | `~/ai-buddy-staging/app/…` `e1f3d313a4d1` | **gleich** |
| `adapter/kv_budget.py` | `55fdc790a52b` | `55fdc790a52b` | **gleich** |
| `adapter/deploy/ai-buddy-adapter.service` | `e582b0c034a6` | `~/.config/systemd/user/…` `e582b0c034a6` | **gleich** |
| `adapter/deploy/isolation/aibuddy-isolation.service` | `8fa531a7edac` | `/etc/systemd/system/…` `8fa531a7edac` | **gleich** |
| `syslog-receiver/ai-buddy-syslog-receiver.service` | `51b0f939e1d4` | `51b0f939e1d4` | **gleich** |
| `scripts/gewell.service` | `52d4c7b9dd92` | `52d4c7b9dd92` | **gleich** |
| `scripts/hyoai-proxy.service` | `eab9616159db` | `eab9616159db` | **gleich** |
| `scripts/parakeet.service` | `d36dee338462` | `d36dee338462` | **gleich** |
| `gateway/deploy/openwrt/ai-buddy-gateway.init` | `8da720c69c81` | `/etc/init.d/ai-buddy-gateway` `8da720c69c81` | **gleich** |
| `gateway/deploy/production/ai-buddy-gateway-prod.init` | `c35c1211580e` | `/etc/init.d/ai-buddy-gateway-prod` `c35c1211580e` | **gleich** |
| `staging/serve-staging.py` | `40d2e6422ac0` | diphda prod **und** staging `40d2e6422ac0` | **gleich** |
| `staging/watchdog-prod.sh` | `7e5d65eda07e` | diphda `~/ai-buddy-prod/watchdog.sh` `7e5d65eda07e` | **gleich** |
| `staging/watchdog.sh` | `f838170e59f5` | diphda staging `f838170e59f5` | **gleich** |
| `proxy/hyoai-serve.py` (Legacy) | `e8a488fb69b7` | `~/ai-buddy/gewell-setup/…` `e8a488fb69b7` | **gleich** |
| `proxy/start-hyoai.sh` | `1ceeff9885db` | `1ceeff9885db` | **gleich** |
| `proxy/fluxctl.py` | `3cfbf4f2c604` | `3cfbf4f2c604` | **gleich** |
| `engine/` (gewell) | `39f2977d4efb` (CMakeLists) | `~/gewell-main` `39f2977d4efb`, Commit `305b28c` | **gleich** |
| `website/dist/index.html` | `2ff0e637c169` | diphda `~/aibuddy4-site/index.html` `2ff0e637c169` | **gleich** |

### C.2 Abweichungen und Repo-fehlende Artefakte

| Artefakt | live | Repo | Differenz / Bewertung |
|---|---|---|---|
| `gewell-setup/start-gewell.sh` | `9b0b810a42e3` | `164a489bd16b` | **4 geänderte Zeilen:** `GPU_ID`-Default von `1` auf eine **GPU-UUID** (`GPU-aeb7…`, hier maskiert) und `KV_CPU_MIB` `8192` → `24576`. Reine Produktions-Tuning-Änderung, **nicht versioniert** → P1 |
| `gewell-setup/smoke-test.py` | `347908cef739` | `938f95596153` | Testdrift, unkritisch → P3 |
| `strata.service` | `50c405f133ab` | `c85384b0b0e7` | Unit live ≠ Repo (Preset/Exec-Drift) → P2 |
| `adapter/deploy/isolation/aibuddy-isolation.nft` | `/etc/aibuddy-isolation.nft` `a6220ebc614c` | `ba4a7fc580ae` | **Live-Regelwerk ≠ Repo** (IMG-02-Ära, Schutz 8188) → P1 (Firewall-Soll nicht rekonstruierbar) |
| `staging/wireproxy-guard.sh` | diphda `~/bin/wireproxy-guard.sh` `f848c41f3c8a` | `dfd029714ee1` | Drift → P2 |
| `hyoai/config.json` (gpu25) | `fdadff197fe9` | `config/config.json` `01fd936c4284` | Legacy-Ziel der Alt-Kette; produktive Config-Quelle ist diphda (`hyoai-config.json`, per `config-deploy.py`) → P3 |
| Produktions-Workdir `gpu25:~/ai-buddy` | Git-Checkout `main` = `c4272a8` (2026-12-03, also 25 Tage hinter `develop`), Arbeitsbaum **verschmutzt**: `M gewell-setup/{hyoai-serve,smoke-test,start-gewell,start-hyoai}.py/.sh`, `M hyoai/config.json`; untracked: `gewell-setup/{fluxctl.py,img/,imgview/,mic/,hyoai-serve.py.pre-skinfix-…}`, `auth/keys.json.pre-*` | `develop` `14565aa` | Der deployed-Code ist eine Mischung aus altem Checkout plus rsync-Ausgleich aus `proxy/` — **kein sauberer, nachvollziehbarer Deployment-Zustand**; `.pre-*`-Rückspielstände liegen im Arbeitsbaum → P1-10 |
| `qwen4-35b.service` | `85f0476657d0` (gpu25, disabled) | **fehlt** | Unit im README genannt, nicht im Repo → P1 |
| `~/qwen4-35b.sh` | 564 B, modifiziert 29.12. | **fehlt** | Startbefehl der Zweit-Engine, enthält **`--api-key` in der argv** und eine GPU-UUID → P1 (Secret-Hygiene, AGENTS R3/R5) |
| `teveration-serve.service` | `013ee5604da3` (enabled) | **fehlt** | Sekundärkomponente ohne Unit im Repo → P2 |
| `/etc/wireguard/*` (gpu25) | vorhanden (root-only), `wg-quick@aibuddy_backend` aktiv | **fehlt**, und **in keinem Backup** | P0-1 |
| diphda `~/etc/wireproxy/wireproxy.conf` | live `44ce0eaef957` | Backup 12.12. `c51612956e33` | Backup **veraltet** (Key-Rotation 14.12.) → P1 |
| Gateway-Binary Flint 2 | `/usr/bin/ai-buddy-gateway` 10 505 301 B vom 23.12. (`bced51e61be3…`), Vorversion im Router-Backup (`ai-buddy-gateway.pre-r110-…`, 7 143 584 B) | Quellcode R120 (27.12.) | **Deployed-Stand jünger als Baseline-Doku, aber älter als Repo-HEAD**; kein Versionsstempel im Binary → P2 |
| diphda `~/html/.ai` | eigener Git-Clone `code.kombrink.page/admin/mistralui.git` (letzter Commit 16.04.2026) | nicht im Repo | Alt-Frontend unter `kombrink.page/.ai` → P3 |

### C.3 Harte Kopplungen, die einen Rebuild bremsen

- GPU-Auswahl per **UUID** (`start-gewell.sh` live, `qwen4-35b.sh`) bzw. **PCI-Adresse**
  (`gpu_unlock.targets=0000:01:00.0`) — beide maschinenindividuell. `F`.
- Absolute Pfade `/home/holu/…` in `proxy/start-gewell.sh` (`GEWELL_HOME`-Fallbacks, Modellpfade) und
  in allen Units (`%h`-Platzhalter nur im Adapter-Unit). `F`.
- festschriebene WG-Adressen: `10.78.0.10/24` (Adapter-Startgate, nft-Signaturen), `10.77.0.2:8888`
  (Gateway-`listen`), `10.77.0.1/32` (`trusted_proxies`) — eine neue VM muss exakt diese Adresse
  behalten, sonst starten Adapter und Gateway nicht. `F`.
- Adapter-Startgate erwartet das Marker-File `/run/aibuddy-isolation.active` des System-Units
  `aibuddy-isolation.service`; ohne dieses Unit startet der Adapter **nicht** (fail-closed). Implizite
  Reihenfolge: nft-Isolation → WG-Interface → Adapter. `F` (Unit-Inhalt).
- Adapter ist auf **gewell**-spezifische Metriken gekoppelt (`gewell:kv_cache_*` aus `/metrics`,
  KV-Horizont-Ableitung für `gemma4-31b-g32`, `BUDGET_ERROR_STATUS` → 503). Eine andere Engine auf
  `:8889` würde das dynamische KV-Budget auf den Fallback `4096` zurückfallen lassen. `F` (Zeilen 88–162, 394–396).

### C.4 Keine serverseitige Nutzerdatenbank

`F`: Suche nach `sqlite|CREATE TABLE` in `gateway/*.go`, `staging/*.py`, `proxy/*.py`, `adapter/*.py`
→ keine Treffer. Konversationen liegen clientseitig (HyoAI/`localStorage`); API-Keys sind
Digest-Dateien (`keys-prod.json` auf dem Router, `keys.json` auf diphda) plus Plaintext-Exemplare im
0600-Store von `proxy/buddy-keys.py`. Registrierung: keine (privater Launch).

### C.5 Backups — Bestand und Deckung (hostlokal, verifiziert)

| Backup | Host | Inhalt / Umfang | Deckungslücke |
|---|---|---|---|
| `~/backups/ai-buddy-gpu25-20261220-114320.tar.gz` (98 MB, 527 Einträge, `MANIFEST.sha256` `9f4ce108…`) | gpu25 | `ai-buddy` inkl. `auth/keys.json` und Vorversionen, `ai-buddy-staging` inkl. `config/gateway-auth.txt` | **kein** `/etc/wireguard`, keine systemd-Units, kein `/etc/aibuddy-isolation.nft`, keine Modell-/Strata-Daten |
| `~/backups/ai-buddy-production-20261212/` (40 Dateien) | gpu25 | `auth/keys.json`, `hyoai-config/config.json`, `proxy-code/`, 5 Units (`gewell`, `hyoai-proxy`, `parakeet`, `strata`, `autossh-tunnel`), `records/parakeet-venv-freeze.txt`, `records/system-info.txt` | Units von Adapter, Isolation, teveration, qwen4 fehlen |
| `~/backups/ai-buddy-diphda-20261220-114320.tar.gz` (37 MB, `3cd5734b…`) | diphda | `ai-buddy-prod`, `ai-buddy-staging`, `ai-buddy-monitor`, `etc/ai-buddy-{prod,monitor,staging}` | `~/etc/wireproxy` **nicht** enthalten (nur im 12.12.-Backup, und das veraltet) |
| `/root/backups/ai-buddy-flint2-20261220-114320.tar.gz` (8,5 KB, `32ed67a0…`) + `/root/backups/ai-buddy-production-20261212/` + `ai-buddy-gateway.pre-r110-…` | Flint 2 | `/etc/ai-buddy-gateway` (Configs, Key-Stores, Secrets), Init-Skripte, `/etc/rc.d`; 12.12.: kompletter `/etc/config`-Baum | Key-Stores sind einmalig — Verlust wäre kapital |
| PVE-Host `192.168.0.83` | — | **keine** VM-Sicherung (`/var/lib/vz/dump` leer) | kein Image-Rollback der Produktion möglich → P1 |

### C.6 Korrektur des Vorab-Entwurfs (30.12. 13:32)

| Behauptung des Entwurfs | Nachprüfung |
|---|---|
| „Laufende Chat-Engine ist `llamAmpere v0.9.4` / `llama-server` Build 16764 auf `:8890`" | **widerlegt**: `:8890` ist `strata` (control 0.1.96, engine 0.1.94-cuda13, `/health` → `service: strata`). `llamAmpere`-Builds liegen nur ungenutzt auf der Platte (`F`) |
| „README beschreibt noch `gewell`/Gemma-4 als Engine ⇒ Doku veraltet" | **umzukehren**: `README.md` (Release 0.1.0) beschreibt exakt die vom Betreiber als wesentlich definierte Kette; **die Doku ist richtig, der Live-Betrieb weicht ab** (`F`/`S`) |
| „`/llm` antwortet 502" | **bestätigt**, aber erst seit 08:30:28 (gewell-Stop) und belegbar über Adapter-Journal, nicht über die öffentliche Sonde (401 vor Upstream) (`F`) |
| „Engine-Quelle/Checksumme nirgends dokumentiert" | für **gewell** falsch: `docs/handoff/HANDOFF.md` nennt `LeDissolution/Gemma-4-31B-it-Gewell_G32`, Gewichtsgröße und Payload-SHA256 sowie die `hf`-Download-Kommandos; korrekt ist es für die Zweit-Engine (§D) |

## D. Modelle und Modellserver

| Modell / Artefakt | Variante & Quantisierung | Quelle | Größe live | Prüfsummen | Engine | Startparameter | Klassifikation |
|---|---|---|---|---|---|---|---|
| `gemma4-31b-g32` | `gemma4-31b-g32-v1` (ConvRot INT4/G32), `vision.safetensors` W8 | HF `LeDissolution/Gemma-4-31B-it-Gewell_G32` (`F`: HANDOFF Z. 65, 118; HF-Cache im Modellordner) | `weights.gwt` 20 231 729 152 B, `vision` 603 492 576 B, `tokenizer.json` 32 169 626 B | `manifest.json`: `header_sha256` + Tokenizer-`sha256`; HANDOFF: Payload-SHA256 `a3503349…`; `gewell verify` verfügbar | gewell 0.3.0 (`sm_86`-Pfad verifiziert: RTX 3090, CC 8.6) | `--kv-cache-gpu-mib 3072`, `--max-batch 2`, `--mtp-depth 5`, `GEWELL_KV_CPU_MIB=24576` | **erneut ladbare Quelle vorhanden** (Backup optional, Klasse 2) |
| `gemma4-31b-assistant-w8` | MTP-Assistent W8 | HF `LeDissolution/Gemma-4-31B-it-assistant-Gewell_W8` | 482 084 088 B | HANDOFF/`hf` | gewell | Teil des Engine-Starts | Klasse 2 (re-download) |
| `qwen4` (`Qwen4-35B-A3B-ATX-24GB-4.6bpw` + `qwen4_ple_q8_0` + `mmproj` + `dflash2`-Drafter) | GGUF, 4.6 bpw + PLE-Q8 + mmproj-BF16 + Q5_K_M-Drafter | **keine dokumentierte Quelle** (kein HF-Ordner-README mit Repo-Id, keine `.sha256`) | 41 GB gesamt (20,47 + 21,76 + 0,90 + 0,35 GB) | **keine** | `llamAmpere` (ungelistete Builds v0.9.2.2…v0.9.6.1) | `qwen4-35b.sh`: `-c 262000 -np 1 --kv-unified -fa on -ctk/-ctv sjkvarn4 --cache-ram 16000 --spec-type draft-mtp-adaptive …`, GPU per UUID, `--api-key` in argv | **nicht reproduzierbar** → Klasse 1 (sichern) oder bewusst aufgeben (F9) |
| `glimmer-1.5` (`Muse-Glimmer-1.5-30B` INT4-Q4_K + mmproj + dflash + Betelgeuse-GGUF-Ordner) | GGUF INT4 | **keine dokumentierte Quelle** | 35 GB | **keine** | `betelgeuze`/llama.cpp-Zweig | — | Klasse 2/4 — Entscheidungsbedarf |
| `strata`-Bestand: `Strata-data/models` (226 GB), `packs` (4,7 GB), `dflash2` (823 MB), `mtp/rt`, `conversation-spill` (6,7 GB) | Pack-basiert (`iq3_s`, u. a. `Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S` 2-Shard + PLE + mmproj) | `strata`-Komponenten `control/0.1.96`, `engine/0.1.94-linux-x86_64-cuda-cuda13` (herstellerseitig, kein Quellpin im Repo) | 232 GB gesamt | **keine** | `strata` | Launch-JSON `iq3_s-256k.json`: `--max-context 262144 --kv int8 --kv-resident 32768 --spec 4 --vram-reserve-mib 700 --vision`, `gpu 0` | Launch-JSON Klasse 1 (enthält API-Key), Modellbestand Klasse 2/4 |
| `Teveration-2.gguf` (+ `Teveration-1-balanced.gguf`) | GGUF, CPU-Bildgenerator | Unit-Doku: `github.com/DmitrofNETDev/Teveration-2`; Engine-Zips `t1/t2-engine.zip` (lokal) | 1,83 GB (+ 2,79 GB) | **keine** | teveration (CPU, 6 Threads) | `serve --cpu --threads 6 --host 10.78.0.10 --port 8188` | Klasse 2 (Quelle benannt, Checksumme fehlt) |
| Parakeet `parakeet-primeline-de` | ONNX int8 (tdt-0.6b-v3) | HF `Buttermilk03/parakeet-primeline-onnx` (`F`: Modellpfad) | 891 MB | **keine** im Modellordner | onnxruntime CPU, 6 Intra-Threads | `parakeet.service` (Environment-Pins) | Klasse 2 (re-download) |
| `Strata`-Altmodelle (`qwen4-35b-moe-ud-iq4_xs-256k` etc.) | Pack |Launch-JSONs vom 15.–16.12. | in 226 GB enthalten | keine | strata | — | Klasse 4 (Altlast) |

**Regel des Audits befolgt:** keine vollständigen Hashes großer Dateien berechnet; fehlende Prüfsummen
sind als offene Punkte ausgewiesen (§5.3, R200-P2-4).

## E. Persistente Daten und Secrets (nur Pfade, Formate, Rechte — keine Inhalte)

| # | Artefakt | Speicherort | Format / Größe | Rechte | Backup | Klasse |
|---|---|---|---|---|---|---|
| 1 | Gateway-Key-Store Produktion (10 Keys, Digeste, Privilegien) | Flint2 `/etc/ai-buddy-gateway/keys-prod.json` | JSON, 1 859 B | `640 root:nogroup` | ja (12.12. + 20.12.) | **1** |
| 2 | Gateway-Key-Store Staging | Flint2 `/etc/ai-buddy-gateway/keys-staging.json` | JSON, 2 200 B | `640` | ja | **1** |
| 3 | Gateway→Adapter-Secrets | Flint2 `gateway-auth-prod.txt`, `gateway-auth.txt` (je 65 B); gpu25 `~/ai-buddy-staging/config/gateway-auth.txt` (130 B) | Text | `640` / `600` | prod: ja; gpu25-Kopie: ja (20.12.) | **1** |
| 4 | Proxy-Key-Store diphda | `~/ai-buddy-prod/keys.json` (1 390 B) + `~/ai-buddy/auth/keys.json` gpu25 (Legacy) | JSON | `600` | ja | **1** |
| 5 | Monitor-API-Key | diphda `~/etc/ai-buddy-monitor/api_key` (36 B) | Text | `600` | ja | **1** |
| 6 | WireGuard-Schlüsselpaar diphda | `~/etc/wireproxy/wg.key`/`wg.pub` + `wireproxy.conf` (privater Schlüssel enthalten) | Text | `600`/`666`; conf `600` | nur 12.12., **veraltet** | **1** |
| 7 | WireGuard-Schlüsselpaar gpu25 | `/etc/wireguard/` (wg-quick, root-only) | Text | `600 root` | **nein** | **1** (P0) |
| 8 | WireGuard-Konfiguration Flint2 | `/etc/config/network` (Segment `uberspace`, `aibuddy_backend`) | UCI | `600` | ja (12.12.) | **1** |
| 9 | HyoAI-Config (produktiv) | diphda `~/ai-buddy-prod/hyoai-config.json`, `~/ai-buddy-staging/hyoai-config.json` | JSON, 4 077 B | `644` | nein, aber deterministisch generierbar (`config-deploy.py` aus `config/config.json`) | **3** |
| 10 | Strata-Launch-JSONs (enthalten API-Keys) | gpu25 `~/.local/state/strata/launch/*.json` | JSON | `600` | nein | **1** falls Zweit-Engine bleibt, sonst 4 |
| 11 | `/img`-Ablage (persistente Bild-Links) | diphda `~/images` | PNG, 9,1 MB, 13 Dateien | `755`/`644` | nein | **2** (Link-Erhaltung) |
| 12 | Request-/Gateway-/Adapter-Logs | diphda `~/logs/ai-buddy-{prod,staging}` (17 M/6 M), gpu25 `~/logs/ai-buddy-gateway-syslog.log*` (34 MB), Journald gpu25 1,2 GB + 483 MB | Text, rollierend | `600`/`640` | nein | **2** (Betriebsstatistik), 3 für Betrieb |
| 13 | BeaverNet-Beziehung | keine eigene Datei:extern propagierte Keys = Einträge in #1/#4; `X-BeaverNet-Request-Id` nur Logfeld | — | — | mit #1/#4 abgedeckt | **1** (implizit) |
| 14 | Modellbestände | gpu25 `~/models/*`, `~/.local/share/strata/Strata-data` | GGUF/`.gwt`/Pack | `664` | nein | **2** (re-download) bzw. **1** für #D-Qwen4/Glimmer |
| 15 | Frontend-Builds | diphda `~/ai-buddy-prod/hyoai`, `~/ai-buddy-staging/hyoai` (je 9,8 MB), gpu25 `~/hyoai/out` (15 MB, Legacy) | Next.js-Export | `644` | nein | **3** |
| 16 | Website-Statik | diphda `~/aibuddy4-site` (md5 == `website/dist`), `~/html` (persönliche Seiten, `.ai`-Alt-Clone) | HTML/Assets | `644` | nein | **3** (bis auf `~/html`-Fremdinhalte → 3/4) |
| 17 | SSH-/Hostschlüssel | gpu25 `~/.ssh`, diphda `~/.ssh`, Entwicklerrechner | OpenSSH | `600` | nur gpu25 implizit nicht | **1** für bekanntes Host-Tracking, sonst 3 |
| 18 | TLS-Zertifikate | Uberspace-Plattform (ACME, `/etc/certificates` read-only) | PEM | plattformverwaltet | bewusst nicht | **3** |
| 19 | Nutzerdaten/Registrierung | **nicht vorhanden** (clientseitig im Browser) | — | — | — | 4 |

`S`: Ohne gpu25 fehlen heute die Klass-1-Positionen 7 (WG-Backend-Schlüssel) und — falls die
Zweit-Engine überleben soll — 10 und Teile von 14. Alles andere ist wiederherstellbar oder rekonstruierbar.

## F. Externe Infrastruktur

| System | Rolle | Verifizierter Stand | Änderung beim Umzug |
|---|---|---|---|
| Uberspace `diphda` | öffentlicher Einstieg, TLS, Statik + Proxy | `ai.kombrink.page → http:8888` (prod), `ai-dev → 8887`, Domainliste inkl. `ai-buddy.kombrink.page`, `ai-test.kombrink.page`, `kombrink.page`, `www.kombrink.page`; 3 Backends **NOT OK**: `aibuddy4.me (8891)`, `comfyui (8188)`, `guac (8080)`; Cron-Watchdogs je Instanz + `wireproxy-guard.sh` | **keine zwingende** — nur der `wireproxy`-Peer muss die neue VM-Adresse/Handshake überleben; `18888 → 10.77.0.2:8888` bleibt unverändert |
| DNS | `ai.kombrink.page` und `kombrink.page` lösen identisch auf die Uberspace-IPv6 auf | `getent` | unverändert |
| TLS | Uberspace-ACME | Doku + read-only-Pfad | unverändert |
| WireGuard-Masche | diphda (10.77.0.1/32, Port 45600) ↔ Flint2 (`uberspace`, `aibuddy_backend`) ↔ gpu25 (10.78.0.10) | `wg show`: beide Peers handshake < 2 min | **neuer Peer für die neue VM** (neuer Key, gleiches `10.78.0.10`), Flint2-Konfiguration muss geändert werden → Betreiberfreigabe (AGENTS R5) |
| Go-Gateway | einzige Autorisierungsschicht, 2 Instanzen (prod `:8888`, staging `:9100`) | Binär 23.12., Configs 27.12. | Routing unverändert; Upstream-Adresse bleibt `10.78.0.10` |
| BeaverNet | routet `ai.kombrink.page/llm/v1` mit eigenen Rate-Limits, > 100 Nutzer; Incident 27.12.: 21/22 Outage-Fenster durch Pool-Sättigung | `docs/backlog/staging-followups.md` §8.8, `release-0.1.0-gateway-topology.md` | Keys/Profile (#1) erhalten; Pool-Größen müssen zur kleineren Zielhardware passen (§G) |
| Kombrink-Website | `kombrink.page` = Apache-Statik `~/html` (persönliche Startseite, index md5 `bd113bd1…`), AI-Buddy-Landing liegt in `~/aibuddy4-site` = Repo-`website/dist` | Sonden + md5 | Rebuild: `python3 -m http.server 8891` ohne Watchdog ist **down** (`aibuddy4.me` → 502) → P2 |
| Externe APIs | keine ausgehenden Fremd-APIs im Produktivpfad (nur HF-Downloads bei Build/Setup) | Quellsonde | unverändert |

## G. Kompatibilität mit der neuen Zielhardware

**Ziel lt. Auftrag:** Dell Precision T5820, Xeon W-2223 (4C/8T), 64 GB ECC, RTX 3090 (24 GB) +
RTX A2000 (12 GB), Proxmox VE 9.3.1, ZFS, VFIO-Passthrough; 3090 = Dialogmodell, A2000 perspektivisch
Orchestrator.

Nachgewiesene Ist-Hardware (Abgrenzung, weil zwei T5820 im Feld sind):

| Host | Identität | GPU-Bestand | Rolle |
|---|---|---|---|
| `192.168.0.83` (`pve`) | Precision 5820 Tower, W-2245 (16 Threads), 156 GB, PVE 9.3.1, BIOS 2.53.0, vfio-Bindungen aktiv | RTX 3090 + RTX 3060 LHR (an VM 101 `gpu25` durchgereicht) | **bisheriger** Produktions-Host |
| `192.168.0.158` | läuft PVE 9.3.1 (API-Port 8006 antwortet); Hardware-Identität **nicht prüfbar** (kein SSH-Zugang: `Permission denied (publickey,password)` nach genau einem Versuch) | `U` | **neuer `pve-prod`** — vermutlich die HW2-Maschine (HW2-08: W-2223, 4C/8T, 64 GiB, A2000 + 3060, BIOS 2.18.0, MCE/EDAC 0, IOMMU-Gruppen sauber) |

Bewertung:

1. **Dialogmodell auf der 3090: unverändert möglich.** `F`: gewell 0.3.0 läuft auf CC 8.6 mit
   `gemma4-31b-g32-v1`; `G32 resident weight 16.22 GiB`, Assistent 460 MiB, Vision 577 MiB,
   `KV local ring 425 MiB`, `KV-cache-gpu 3072 MiB` (gemessene Obergrenze: 4096 MiB OOM beim
   Bild-Prefill), `--max-batch 2`, `--mtp-depth 5`. Keine Anpassung nötig, außer der GPU-Erkennung
   (UUID statt Index, §C.3).
2. **A2000 als Orchestrator: mit `gewell` nicht möglich.** 12 GB < 16,22 GiB dauerhafte Gewichte.
   `F`. Die HW2-B01-Messung zeigt, dass auf der A2000 ein GGUF-MoE (Qwen4-35B IQ4_XS) mit
   11 379 MiB VRAM und 135–142 tok/s läuft — dafür wäre eine **andere Engine** nötig, was außerhalb
   dieses Audits liegt. → Entscheidungsauftrag F9/F11.
3. **CPU-Rückgang 10 vCPU → ≤ 4C/8T für den ganzen Host.** Konsequenzen: (a) gewell-Prefill läuft
   GPU-seitig, CPU-Artefakte sind Tokenisierung/Vision-Vorverarbeitung; (b) Teveration braucht
   6 Threads (13,8 s/Bild bei 6 Threads) und konkurriert dann mit Engine und Host; (c) Parakeet nutzt
   6 Intra-Threads. Auf 4 Kernen ist Bild + ASR gleichzeitig mit Chat nicht ohne Weiteres möglich.
   `F` (Thread-Pins, Benchmark-Doku) / `S`.
4. **RAM-Budget.** Ist: 67 GiB Gast-RAM, gewell-Journal „42 G memory peak", davon `KV_CPU_MIB=24576`
   (CPU-KV) + 2,62 GiB Host-Embedding + Gewichts-Cache. Ziel: 64 GiB **physisch**, abzüglich
   PVE-Host (≈ 4–8 GiB) und VFIO-Overhead → dem Gast bleiben realistisch 48–52 GiB. Die live
   eingestellten 24 GiB CPU-KV passen nur, wenn die Zweit-Modelle (strata/Qwen4/Glimmer, 267 GB
   Page-Cache-Kandidaten) nicht gleichzeitig geladen werden. Empfehlung als **Trennung optionaler
   Optimierungen**: Produktivwert `GEWELL_KV_CPU_MIB` auf 8 192 (Repo-Default) setzen, 24 576 nur bei
   belegbarem Rest-RAM. `F`/`S`.
5. **Storage.** Minimum für den essentiellen Pfad: gewell-Bundle 20,9 GB + Assistent 0,5 GB +
   Build-Baum + Frontend 10 MB ≈ 25–35 GB. Nur wenn die Zweit-Engine bleibt: + 41 GB (Qwen4)
   bzw. + 232 GB (strata) bzw. + 35 GB (Glimmer). `F`: `du`. `S`: Ziel-ZFS sollte die
   Klassen 1/2/4 trennen, sonst wiederholt sich die 90-%-Vollast von `/home`.
6. **gpu_unlock.** Modul + Firmware + Kernel-Cmdline (`gpu_unlock.targets=<PCI>`) sind auf der
   3090 relevant. Rebuild braucht dieselbe Prozedur mit **neuer PCI-Adresse**; im Repo fehlt dazu
   jede Anleitung. `F` (modinfo/cmdline, `git grep`) → P2.
7. **VFIO/Reset auf der Zielhardware ist nicht praktisch geprüft.** HW2-08: IOMMU-Gruppen und
   sysfs-Resets vorhanden, Passthrough **nicht** nachgewiesen; BIOS 2.18.0 veraltet (aktuell 2.48.0).
   `F` (HW2-08 §4, §5).

## H. Cold-Rebuild-Simulation (gedanklicher Totalverlust gpu25)

| Komponente | Installationsquelle | Zu installierende Version | Konfiguration | Wiederherzustellende Daten | Vorgänger-Abhängigkeit | Funktionsprüfung |
|---|---|---|---|---|---|---|
| Basis-OS/VM | PVE-Template + Ubuntu-26.04-Image (**kein Image-Pin im Repo**) | Ubuntu 26.04.1, Kernel `7.0.0-56` (ist) | 2 Disk, OVMF, 10 vCPU/67 GiB (ist), feste WG-Adresse | — | PVE-Host mit VFIO | `systemd-detect-virt`, `ip a` |
| NVIDIA + gpu_unlock | Ubuntu-Paket `nvidia-driver-580` = `580.178.04-1ubuntu1`; `github.com/Zagitta/gpu-unlock` @ `7eb51bc` | dkms `nvidia/580.178.04`, `gpu-unlock/2.0.0` | Kernel-Cmdline `gpu_unlock.targets=<PCI>`, Firmware `gpu-unlock/610.43.03` | — | VM mit durchgereichter GPU | `nvidia-smi`, `modinfo gpu_unlock` |
| gewell | **Repo `engine/`** == Upstream `305b28c` | 0.3.0 | CMake `Release`, live gebaut mit `CMAKE_CUDA_ARCHITECTURES=75` (nicht im Repo dokumentiert) + FFmpeg-8/cuDNN-Abhängigkeiten aus `engine/docs/build.md` | Modellbundle (§D) | CUDA 13.x, gcc, cmake ≥ 3.25 | `gewell --version`, `gewell verify`, `/v1/models`, `/metrics` |
| Modellbundle | HF `LeDissolution/Gemma-4-31B-it-Gewell_G32` + `…-it-assistant-Gewell_W8` (in HANDOFF dokumentiert) | `gemma4-31b-g32-v1` | Zielordner `~/models/gewell/…` | optional (Klasse 2) | `hf`-CLI, Netz | `header_sha256`/Payload-SHA256 `a3503349…` |
| Inferenz-Adapter | **Repo `adapter/`** + `deploy/ai-buddy-adapter.service` | `develop` `14565aa` | CLI-Flags laut Unit (R52/R82/R85/R100/R130) | `config/gateway-auth.txt` (Klasse 1) | `aibuddy_backend` UP, `aibuddy-isolation` aktiv | `GET /healthz`, `/v1/models` mit Gateway-Secret |
| Firewall-Isolation | Repo `adapter/deploy/isolation/` | — (live weicht ab!) | `aibuddy-isolation.service` + `.nft`, Marker `/run/aibuddy-isolation.active` | — | System-Unit vor Adapter | `nft list table …`, Marker-Datei |
| WireGuard-Backend | Paket `wireguard-tools` | distroaktuell | `/etc/wireguard/aibuddy_backend.conf` mit `10.78.0.10/24` | **Schlüsselpaar ist nirgends gesichert** → neues Paar + Peer-Änderung auf Flint 2 | Flint2-Konfig-Änderung (Freigabe nötig) | `wg show` Handshake, `ping 10.78.0.1` |
| Go-Gateway | **Repo `gateway/`**, `deploy/openwrt/README.md` (statischer ARM64-Build) | Repo `develop`; deployed ist Stand 23.12. | `/etc/ai-buddy-gateway/config-prod.json`, Init-Skripte identisch zu Repo | `keys-prod.json`, `gateway-auth-prod.txt` (Klasse 1) | WG zu diphda und gpu25 | `curl 10.77.0.2:8888` → 401 ohne Key |
| diphda-Proxy | **Repo `staging/serve-staging.py`** | `develop` | argv laut `uberspace web backend list`; `hyoai-config.json` via `config-deploy.py` | `keys.json`, `mic/`, wireproxy-Key | wireproxy-Peer zur neuen VM | `curl https://ai.kombrink.page/healthz` |
| wireproxy | Upstream `vxrd/wireproxy` (Versionspin **fehlt**) | unbestimmt (`U`) | `etc/wireproxy/wireproxy.conf` (Klasse 1) | `wg.key` (Backup veraltet) | WG-Enrollment | `ss -ltn` auf 18888 |
| HyoAI | **Repo `frontend/`** (subtree v1.10.1) + 4 Patches in dokumentierter Reihenfolge | v1.10.1 + Overlays | `npm test && npm run build`, tar-Pipe nach diphda | keine | Node 22 (kein `package-lock.json`, kein `engines`-Pin → **nicht deterministisch**) | md5 `index.html`, UI 200 |
| Website | **Repo `website/build.py`** → `dist/` | `develop` | `~/aibuddy4-site`, `python3 -m http.server 8891` | keine | — | `aibuddy4.me` 200 (heute 502) |
| ASR | **Repo `asr/`** + `requirements.txt` + venv Python 3.14 | `onnx-asr[hub]==0.12.0` | `parakeet.service` (Repo-Kopie identisch), Environment-Pins | Modell 891 MB (HF, re-download) | venv | `GET :5092/health` |
| Bild | Binary + Modell **nur auf gpu25**, Unit **nicht im Repo** | `U` | `serve --cpu --threads 6 --host 10.78.0.10` | Modell 1,83 GB | — | `GET :8188/health` |
| Monitoring | **Repo `monitoring/`** | `develop` | `prod-monitor.py`, Watchdog-Cron | `~/etc/ai-buddy-monitor/api_key` (Klasse 1) | öffentlicher Pfad grün | Checks 5/5 |
| Zweit-Engine (strata/llamAmpere) | **keine Quelle im Repo**, Binaries/Modelle nur auf gpu25 | `U` | Launch-JSONs (Klasse 1 falls erhalten) | 267 GB Modelle, keine Prüfsummen | — | `U` |

**Wo der Rebuild heute scheitert (Fail-Points):**

1. WG-Backend-Identity: Schlüssel nicht gesichert, Re-Enrollment nicht dokumentiert, erfordert
   Router-Änderung → **Abbruch ohne Vorarbeit**.
2. Firewall-Isolation: Live-`.nft` ≠ Repo; ohne korrekte Regeln startet der Adapter nicht (fail-closed)
   → **Abbruch/falsches Regelwerk**.
3. Engine-Tuning: `start-gewell.sh` live (GPU-UUID, `KV_CPU_MIB=24576`) existiert nur auf gpu25 →
   Rebuild erhält andere Parameter als der produktiv getestete Stand.
4. Bildkette: Unit + Modell + Engine-Binary nicht versioniert → Funktion nicht rekonstruierbar.
5. HyoAI-Build: keine Lockdatei → Build ist nicht reproduzierbar, nur „irgendein" Build.
6. Zweit-Engine- und Modellbestand (strata/Qwen4/Glimmer) verloren, ohne dokumentierte Quelle.
7. `wireproxy`-Version und -Konfiguration (live) nicht festgehalten → Tunnel-Identität nur durch
   Nachbau.

---

## 5.1 Executive Summary

### Gesamtbewertung: **READY WITH CONDITIONS** — begrenzt auf die als wesentlich definierte Kette

Begründung an Befunden:

*Für READY spricht:* die vier Kernkomponenten sind **vollständig im Repo und hash-genau deployed**
(§C.1): Adapter und Unit, Gateway inkl. Router-Init-Skripte, diphda-Proxy inkl. Watchdogs, gewell-
Quellcode == Upstream `305b28c` und identisch mit dem Build auf gpu25; das Modellbundle hat eine
dokumentierte HF-Quelle samt Payload-SHA256; Key-Stores, Gateway-Secrets und Proxy-Keys liegen in
hostlokalen Backups vom 12.12. und 20.12.; das Frontend ist als subtree + dokumentierter Patch-Kette
gebaut und die Website-Statik ist md5-genau deployed.

*Gegen bedingungsloses READY sprechen:* P0-1 (WG-Backend-Schlüssel nirgends gesichert),
P0-2 (Isolation-Regelwerk live ≠ Repo, Adapter startet ohne korrekt installierte Regeln nicht),
P1-1 (Engine-Tuning nur auf gpu25), P1-2 (Zielhardware/CPU/RAM erfordern neue Parameter),
P1-3 (keine VM-Sicherung vorhanden), P2-x (Bildkette, wireproxy-Pin, Frontend-Build nicht gelockt).

*Harte Einschränkung:* Was **nicht** reproduzierbar ist, ist der aktuelle Runtime-Zustand auf `:8890`
(`strata` mit `iq3_s-256k`, 232 GB Modellbestand, Launch-JSONs mit API-Keys) sowie `llamAmpere`/
Qwen4/Glimmer. Diese Kette ist nach Betreiber-Vorgabe nicht wesentlich; ihr Verlust ist aber eine
bewusste Entscheidung (F9), keine Automatik.

### Bedingungen, bis „READY" ohne Einschränkung gilt

| Bedingung | Bedingung im Klartext | Findings |
|---|---|---|
| **C1** | WG-Backend: Schlüssel/Config der gpu25 sichern **und** dokumentiertes Re-Enrollment-Verfahren für eine neue VM inkl. Freigabepunkt an Flint 2 | R200-P0-1 |
| **C2** | Isolation-Regelwerk (`.nft`) versionieren und aus dem Repo deploybar machen (Signaturtest) | R200-P0-2 |
| **C3** | `start-gewell.sh` (GPU-Auswahl, `KV_CPU_MIB`) versionieren; GPU-Auswahl portabel machen | R200-P1-1 |
| **C4** | Engine-Kette wieder live verdrahten und `/llm` end-to-end 2xx/4xx-stabil machen, bevor der Rebuild abgenommen wird | R200-OPS-1 |
| **C5** | Bildkette (Unit, Engine-Binary, Modellquelle) und `wireproxy`-Version versionieren oder als optional kennzeichnen | R200-P2-1, R200-P2-3 |
| **C6** | Reproduzierbaren Frontend-Build herstellen (Lockdatei + Node-Pin) | R200-P1-4 |

## 5.2 Komponentenmatrix

| Komponente | Ist-Version | Installationsquelle | Konfiguration | Backup nötig | reproduzierbar | offene Punkte |
|---|---|---|---|---|---|---|
| Basis-OS/VM | Ubuntu 26.04.1, `7.0.0-56-generic` | Distro (kein Pin) | manuell, keine Antwortdatei | nein | teilweise | kein OS-/Cloud-Init-Pin (P2-5) |
| NVIDIA-Treiber | `580.178.04-1ubuntu1` (dkms) | Ubuntu-Repo | dkms, `nvidia-persistenced` inaktiv | nein | ja | Treiberpin nur im `system-info.txt` |
| gpu_unlock | `2.0.0` @ `7eb51bc` (Zagitta/gpu-unlock) | GitHub | `gpu_unlock.targets=<PCI>` in Cmdline | nein | teilweise | keine Anleitung im Repo (P2-6) |
| gewell (essentiell) | `0.3.0`, `305b28c` | **Repo `engine/`** == Upstream | `start-gewell.sh` (live-drift), env `GEWELL_*` | nein | **ja** | Build-Arch `75` undocumented (P2-7), live-Tuning drift (P1-1) |
| gewell-Modellbundle | `gemma4-31b-g32-v1` | HF `LeDissolution/Gemma-4-31B-it-Gewell_G32` | Modellordner + `manifest.json` | optional (2) | **ja** | Quelle nur in HANDOFF dokumentiert (P2-8) |
| Inferenz-Adapter (essentiell) | `develop` `14565aa` | **Repo `adapter/`** | Unit-CLI + `gateway-auth.txt` | ja (Secret) | **ja** | an gewell-Metriken gekoppelt (P2-9) |
| WS-/WG-Tunnel (essentiell) | wireproxy (Version `U`), `wg-quick`, `aibuddy_backend` | Upstream wireproxy, distro wireguard-tools | `wireproxy.conf`, `/etc/wireguard/*`, Flint2-UCI | **ja (kritisch)** | **nein** (Schlüssel/Config teils unverlustgesichert) | **P0-1**, P1-5 |
| Go-Gateway (essentiell) | deployed 23.12. (Binary), Repo `develop` | **Repo `gateway/`** (ARM64 statisch) | `config-prod.json`, Init identisch zu Repo | **ja (Keys)** | ja | deployed ≠ HEAD, kein Versionsstempel (P2-2) |
| diphda-Proxy | `develop` | **Repo `staging/serve-staging.py`** | argv + `hyoai-config.json` | ja (Keys) | **ja** | `wireproxy-guard.sh` drift (P2-10) |
| HyoAI-Frontend | v1.10.1 + 4 Overlays | **Repo `frontend/`** (subtree) | `config-deploy.py` | nein | **eingeschränkt** | keine Lockdatei (P1-4) |
| HyoAI-Config | md5 `01fd936c4284` (prod) | `config/config.json` + Overrides | `config-deploy.py` | nein (Klasse 3) | **ja** | gpu25-Legacy-Copy drift (P3-3) |
| ASR Parakeet | `onnx-asr[hub]==0.12.0`, Unit == Repo | **Repo `asr/`** | Unit + Environment | Modell (2) | ja | Modell ohne Checksumme (P2-4) |
| Bild Teveration | Engine + `Teveration-2.gguf` nur live | GitHub-Referenz in Unit-Doku | `teveration-serve.service` (nicht im Repo) | Modell (2) | **nein** | **P2-1** |
| Zweit-Engine strata | control `0.1.96`, engine `0.1.94-cuda13` | keine Quelle im Repo | Launch-JSON (`600`) | Launch-JSON (1) falls erhalten | **nein** | P1-6, P1-7 |
| Zweit-Engine llamAmpere | v0.9.2.2…v0.9.6.1 ungenutzt | keine Quelle im Repo | `qwen4-35b.sh` (nicht im Repo) | nein | **nein** | P1-6, P1-8 (Key in argv) |
| Monitoring | `develop` | **Repo `monitoring/`** | `prod-monitor.py` + Cron | API-Key (1) | ja | — |
| Website | == `website/dist` | **Repo `website/`** | `build.py`, Ad-hoc-Server 8891 | nein | ja | Dienst ohne Watchdog, `aibuddy4.me` 502 (P2-11) |
| Altlasten (`~/llama-*`, `betelgeuze`, Asset Furnace, `hyoai-proxy` alt) | diverse | teils keine Quelle | teils keine Units | nein | nicht gefordert | P3-1 |

## 5.3 Findings

**Betrieb (außerhalb der Rebuild-Klassifikation, aber vordringlich)**

- **R200-OPS-1 (P1-Schwerpunkt, Betrieb):** Der produktive Chat-Pfad ist seit 2026-12-30 08:30:28
  gestört: `gewell.service` manuell gestoppt, Adapter und Legacy-Proxy zeigen weiter auf `:8889`
  → 502 auf `/llm`. ASR und Bild sind gesund. Der Audit hat **nichts** geändert (Leseverbot,
  AGENTS R2). Behebung ist ein Freigabeakt des Betreibers (Engine wieder starten **oder** Upstream
  verdrahten) — die Wahl entscheidet zugleich über F9.

**P0 — blockiert den Cold Rebuild**

- **R200-P0-1:** WireGuard-Identität der gpu25 (`/etc/wireguard/`, `wg-quick@aibuddy_backend`) ist in
  **keinem** Backup (gpu25-Backups: 0 Treffer für `wireguard|wireproxy|\.key`) und nicht dokumentiert.
  Ohne gpu25 existiert kein Weg, den Backend-Tunnel identisch aufzubauen; ein neues Schlüsselpaar
  verlangt eine Konfigurationsänderung an Flint 2 (Produktion, AGENTS R5).
- **R200-P0-2:** Das Firewall-Regelwerk, das der Adapter-Start zwingend erwartet, ist live
  (`/etc/aibuddy-isolation.nft` `a6220ebc614c`) **nicht** der versionierte Stand
  (`ba4a7fc580ae`). Ein Rebuild aus dem Repo installiert ein anderes Regelwerk; ohne korrekte Regeln
  startet der Adapter nicht (fail-closed Gate auf `/run/aibuddy-isolation.active`).

**P1 — gefährdet Sicherheit, Stabilität oder Datenintegrität**

- **R200-P1-1:** Produktions-Tuning der Engine existiert nur auf gpu25: `start-gewell.sh` live mit
  GPU-**UUID** und `GEWELL_KV_CPU_MIB=24576` statt `1`/`8192`; Diff = 4 Zeilen, unversioniert.
- **R200-P1-2:** Zielhardware weicht fundamental ab (4C/8T + 64 GB statt 10 vCPU + 67 GiB auf
  156-GB-Host). `KV_CPU=24 GiB` + Zweit-Modelle sind auf 64 GB nicht sicher darstellbar;
  Thread-Pins von Teveration (6) und Parakeet (6) kollidieren.
- **R200-P1-3:** Kein VM-Backup der Produktions-VM: `/var/lib/vz/dump` auf `192.168.0.83` ist leer,
  kein vzdump-Job verifizierbar. Ein Image-Rollback ist unmöglich.
- **R200-P1-4:** Frontend-Build ist nicht reproduzierbar: `frontend/` enthält **keine**
  `package-lock.json` (nur `package.json`), kein `engines`/`packageManager`-Pin; dev Node 22.23.0,
  gpu25 Node 22.22.1.
- **R200-P1-5:** Backup der Tunnel-Konfiguration ist veraltet: diphda `wireproxy.conf` live
  `44ce0eaef957` vs. Backup `c51612956e33` (Key-Rotation 14.12. nicht nachgezogen).
- **R200-P1-6:** Die laufende Engine auf `:8890` hat keine Quelle, keinen Versionspin im Repo, keine
  Prüfsummen auf 232 GB Modellbestand und keinen Unit-Träger (Start aus interaktiver Session →
  kein Boot-Persistenz, Tod beim Session-Ende).
- **R200-P1-7:** Strata-Launch-JSONs (`0600`, `~/.local/state/strata/launch/`) enthalten API-Keys und
  sind in keinem Backup (Backup-Regel schließt sie bewusst aus — jetzt widersprüchlich, weil die
  Engine selbst auch nicht versioniert ist).
- **R200-P1-8:** `~/qwen4-35b.sh` übergibt den Engine-API-Key als **Kommandozeilenargument**
  (in `ps`/`/proc/<pid>/cmdline` lesbar) — Verstoß gegen AGENTS R3/R5. (Im Alt-Entwurf als
  `llama-server`-Befund gemeldet; gilt weiterhin für das Skript, auch wenn es gerade nicht läuft.)
- **R200-P1-9:** README nennt `qwen4-35b.service` als gpu25-Dienst, die Unit fehlt im Repo — ein
  Rebuild nach Doku bleibt mit unbekanntem Träger für `:8890` stehen.
- **R200-P1-10:** Der gpu25-Produktions-Workdir ist ein **veralteter, verschmutzter Checkout**
  (`main` `c4272a8`, 25 Tage hinter `develop`) mit lokalen Änderungen an vier Start-/Proxy-Skripten
  und unversionierten Zusatzdateien (`fluxctl.py`, `img/`, `imgview/`, `mic/`, `keys.json.pre-*`).
  Es gibt keine maschinenlesbare Erklärung, welche Datei aus welchem Repo-Stand stammt; `scripts/sync-to-gpu25.sh`
  spiegelt `proxy/` per rsync **ohne** `--delete` → gelöschte Repo-Dateien überleben auf gpu25.

**P2 — erschwert Reproduzierbarkeit oder Wartung**

- **R200-P2-1:** `teveration-serve.service` und die Teveration-Binaries/Modelle sind nicht im Repo;
  Quelle nur als README-URL der Unit dokumentiert, keine Prüfsumme.
- **R200-P2-2:** Deployter Gateway-Stand (Binary 23.12.) ist jünger als die Baseline-Doku (12.12.
  genannt, 7,1 MB) und älter als Repo-HEAD (R120, 27.12.); kein Versionsstempel im Binary →
  Deployed-Stand nicht eindeutig zuordbar (Vorversion nur als Router-Backup-Datei).
- **R200-P2-3:** `wireproxy` hat keinen Versionspin und keine Build-Anleitung im Repo; die
  lauffähige Konfiguration ist nur als Backup (veraltet) vorhanden.
- **R200-P2-4:** Für Qwen4, Glimmer, Teveration und Parakeet liegen **keine** Prüfsummen vor
  (nur das gewell-Bundle hat `header_sha256`/Tokenizer-`sha256` plus HANDOFF-Payload-SHA256).
- **R200-P2-5:** Kein OS-Image-/Cloud-Init-Pin und keine Antwortdatei für den Gastaufbau; alle
  Gast-Einstellungen sind nur indirekt aus dem laufenden KVM-Prozess ablesbar.
- **R200-P2-6:** `gpu_unlock` (Quelle, Firmware, Cmdline-Argument) ist nirgends im Repo dokumentiert.
- **R200-P2-7:** Build-Optionen des Engine-Binärs sind nicht festgehalten: live
  `CMAKE_CUDA_ARCHITECTURES=75` (+ `Release`), `engine/docs/build.md` empfiehlt nur generisch SM 8.0+/`sm_120a`.
- **R200-P2-8:** Modellquellen des essentiellen Bundles stehen ausschließlich in
  `docs/handoff/HANDOFF.md` (Migrationskontext), nicht in einer Betriebsdokumentation.
- **R200-P2-9:** Der Adapter ist fest an gewell-Metriken (`gewell:kv_cache_*`) gekoppelt; jede andere
  Engine fällt auf das statische Budget `--budget-fallback 4096` zurück, ohne dass das dokumentiert wäre.
- **R200-P2-10:** `staging/wireproxy-guard.sh` (dfd029714ee1) ≠ deployed auf diphda (`f848c41f3c8a`).
- **R200-P2-11:** `aibuddy4.me` liefert 502 (Backend-Port 8891 ohne Watchdog, Pid-Datei verwaist);
  die AI-Buddy-Landing ist damit offline, obwohl der Inhalt md5-genau aus dem Repo stammt.
- **R200-P2-12:** Adapter-App auf gpu25 ist eine **Kopie** (kein Git-Checkout, keine Unit-Referenz auf
  eine Quelle) mit elf `.pre-*`-Rückspielständen im App-Verzeichnis — nachvollziehbar, aber kein
  versionierter Deployment-Zustand.

**P3 — optionale Verbesserung**

- **R200-P3-1:** Altlastenbestand auf gpu25 (`llama-b13566`, `llamampere-*`, `betelgeuze`,
  `bf16bench`, `audiocpp`, `assetfurnace`, `~/json`, `Strata/`, `_internal/`) aufräumen oder als
  historisch markieren.
- **R200-P3-2:** Legacy-Kette (`hyoai-proxy.service`, `proxy/`, `~/hyoai/out`, `~/hyoai/public/config.json`)
  endgültig stilllegen oder klar als Rollback-Pfad mit eigenem Abschnitt kennzeichnen.
- **R200-P3-3:** `gpu25:~/hyoai/config.json` (fdadff197fe9) und `smoke-test.py`-Drift bereinigen.
- **R200-P3-4:** `~/html/.ai` (eigener Clone `mistralui`, letzter Stand 16.04.2026) und persönliche
  Statik auf diphda sind AI-Buddy-fremd — separat führen oder archivieren.

## 5.4 Backup-Manifest (Soll — zu sichernde Daten und Artefakte)

| # | Artefakt | Quelle/Pfad | Größe | Sensitivität | Restore-Ziel | Klasse |
|---|---|---|---|---|---|---|
| 1 | Gateway-Key-Store prod + staging | Flint2 `/etc/ai-buddy-gateway/keys-{prod,staging}.json` | ~4 KB | **hoch** (Digeste) | Flint2 | 1 |
| 2 | Gateway-Secrets | Flint2 `gateway-auth-prod.txt`, `gateway-auth.txt`; gpu25 `~/ai-buddy-staging/config/gateway-auth.txt` | ~260 B | **hoch** | Flint2 / neue VM | 1 |
| 3 | Gateway-Configs | Flint2 `config-prod.json`, `config.json` | ~3,3 KB | mittel (IPs, Pools) | Flint2 | 1 |
| 4 | Router-Netzwerk-/WG-UCI | Flint2 `/etc/config/{network,firewall,wireguard}` | ~30 KB | **hoch** (private Keys) | Flint2 | 1 |
| 5 | **gpu25 WG-Backend-Key + Config** | `/etc/wireguard/` (root-only) | < 1 KB | **hoch** | neue VM (neues Paar + Router-Freigabe) | 1 — **bisher ungesichert (P0-1)** |
| 6 | diphda wireproxy-Key + Config | `~/etc/wireproxy/{wireproxy.conf,wg.key,wg.pub}` | < 1 KB | **hoch** | diphda | 1 — Backup veraltet (P1-5) |
| 7 | Proxy-Key-Store diphda (+ gpu25 legacy) | `~/ai-buddy-prod/keys.json`, gpu25 `~/ai-buddy/auth/keys.json` | ~2,8 KB | **hoch** | diphda / gpu25 | 1 |
| 8 | Monitor-API-Key | diphda `~/etc/ai-buddy-monitor/api_key` | 36 B | mittel | diphda | 1 |
| 9 | SSH-Hostschlüssel aller Hosts | `~/.ssh/*` | klein | **hoch** | je Host | 1 |
| 10 | Isolation-Regelwerk | `/etc/aibuddy-isolation.nft` (+ Service) | 5 KB | niedrig | neue VM | 1 — live ≠ Repo (P0-2) |
| 11 | Engine-Startprofile | `start-gewell.sh` (live-Stand), `start-hyoai.sh`, `strata.service` (live), `teveration-serve.service`, `qwen4-35b.{sh,service}` | klein | mittel (GPU-UUID, Key-Muster) | neue VM | 1 — teils unversioniert |
| 12 | Strata-Launch-JSONs | `~/.local/state/strata/launch/*.json` | ~76 KB | **hoch** (API-Keys) | neue VM, falls Zweit-Engine bleibt | 1 bzw. 4 (Entscheidung F9) |
| 13 | gewell-Modellbundle + Assistent | `~/models/gewell/*` | 21,5 GB (21 G Bundle + 491 M Assistent) | niedrig | neue VM | 2 (HF-Quelle + SHA256 vorhanden) |
| 14 | Parakeet-Modell | `~/parakeet/…/parakeet-primeline-onnx` | 891 MB | niedrig | neue VM | 2 |
| 15 | Teveration-Modelle | `~/teveration-eval/dl/*.gguf` | 4,5 GB | niedrig | neue VM | 2 |
| 16 | Qwen4-Modellbestand | `~/models/qwen4` | 41 GB | niedrig | neue VM | **1 oder 4** — Quelle unbekannt |
| 17 | Glimmer-1.5-Bestand | `~/models/glimmer-1.5` | 35 GB | niedrig | neue VM | 2 oder 4 |
| 18 | strata-Modellbestand | `~/.local/share/strata/Strata-data` | 232 GB | niedrig | neue VM | 2 oder 4 |
| 19 | `/img`-Ablage | diphda `~/images` | 9,1 MB | niedrig (öffentliche Links) | diphda | 2 |
| 20 | Logs/Betriebsstatistik | diphda `~/logs/ai-buddy-*`, gpu25 `~/logs/ai-buddy-gateway-syslog.log*`, Journald | ~60 MB + 1,7 GB | mittel (Request-Metadaten) | Archiv | 2 |
| 21 | Venv-Freeze Parakeet | gpu25 `~/backups/…/records/parakeet-venv-freeze.txt` (vorhanden) | 4 KB | niedrig | neue VM | 3 (reproduzierbar aus `asr/requirements.txt`) |
| 22 | HyoAI-Builds | diphda `~/ai-buddy-{prod,staging}/hyoai`, gpu25 `~/hyoai/out` | 35 MB | niedrig | diphda | 3 |
| 23 | Website-Statik | diphda `~/aibuddy4-site` | ~1 MB | niedrig | diphda | 3 |
| 24 | HyoAI-Configs | diphda `hyoai-config.json` | 8 KB | niedrig | diphda | 3 (`config-deploy.py`) |
| 25 | Altlasten (llama/betelgeuse/assetfurnace/_internal, `~/2026-12-13.5.tar.gz`) | gpu25 | > 1 GB | niedrig | — | 4 |

Sicherungspolitik bleibt: hostlokal, Verzeichnis `0700`, Datei `0600`, je `MANIFEST.sha256`, niemals
in Git, niemals über Host-Grenzen kopieren (AGENTS R7). Klassen: 1 = zwingend, 2 = optional,
3 = automatisch rekonstruierbar, 4 = nicht mehr benötigt.

## 5.5 Rebuild-Reihenfolge (dependency-gerecht, von der leeren VM)

1. **PVE-Host vorbereiten** (ZFS, `intel_iommu=on iommu=pt`, vfio-Bindungen für die Ziel-GPUs,
   VFIO-Reset-Test je GPU). *Prüfung:* `vfio-pci`-Bindung, Reset ohne Fehler, keine Xid.
2. **Gast-VM anlegen** — feste WG-Adresse `10.78.0.10` muss später passen; Diskgrößen nach §G.5;
   OVMF, SCSI. *Prüfung:* Boot, `ip a` zeigt `ens18`.
3. **OS + Treiber + gpu_unlock** (Ubuntu 26.04, `nvidia-driver-580` = 580.178.04, dkms,
   gpu-unlock `7eb51bc` + Firmware, Cmdline `gpu_unlock.targets=<neue PCI>`). *Prüfung:* `nvidia-smi`
   sieht beide GPUs, `lsmod | grep gpu_unlock`, keine NVRM-Fehler.
4. **Modelle laden** (HF-Quellen gemäß HANDOFF; Q4-Fall: Restore aus Backup #13/#14/#15;
   Qwen4/Glimmer nur nach F9-Entscheidung). *Prüfung:* Größen + SHA256 gegen `manifest.json`/HANDOFF.
5. **gewell bauen** (`engine/` == `305b28c`, CMake-Flags inkl. `CMAKE_CUDA_ARCHITECTURES=<sm86|75>`,
   FFmpeg-8/cuDNN). *Prüfung:* `gewell --version` = 0.3.0, `gewell verify` = `a3503349…`.
6. **Engine starten und verifizieren** (versioniertes `start-gewell.sh` mit portabler GPU-Auswahl,
   `KV_CPU_MIB` nach Ziel-RAM, `--max-batch 2`, `mtp 5`). *Prüfung:* `:8889/health`, `/v1/models`,
   `/metrics` mit `gewell:kv_cache_*`, ein Chat + Streaming + Tool-Call direkt gegen die Engine.
7. **WireGuard-Backend enrollen** (neues Schlüsselpaar, `wg-quick@aibuddy_backend` mit `10.78.0.10/24`,
   **Betreiberfreigabe für Flint2-Peer-Änderung**). *Prüfung:* `wg show` Handshake < 60 s, Router sieht
   `10.78.0.10`.
8. **Firewall-Isolation installieren** (versionierte `.nft` + `aibuddy-isolation.service`,
   Signaturprüfung). *Prüfung:* `/run/aibuddy-isolation.active` vorhanden, `nft list ruleset` deckt
   8886/5092/8188 ab.
9. **Inferenz-Adapter deployen** (Repo `adapter/` + Unit, Secret aus Backup #2, Startgate-Dependency
   aus Schritt 7/8). *Prüfung:* `10.78.0.10:8886/healthz`, `/props` mit realen Werten, `/v1/models`
   nur mit Gateway-Secret, 401 ohne.
10. **ASR** (`asr/` in venv Python 3.14, Modell, `parakeet.service`). *Prüfung:* `:5092/health` 200.
11. **Bild** (`teveration-serve`, Modell; oder bewusst übersprungen). *Prüfung:* `:8188/health` 200.
12. **Gateway auf Flint 2 prüfen/aktualisieren** (statischer ARM64-Build aus Repo, Config + Keys aus
    Backup #1–#3; Restart nur mit Freigabe). *Prüfung:* `10.77.0.2:8888` → 401 ohne Key, Routen
    `/llm`, `/llm/v1/models`, `/asr`, `/images` erreichbar.
13. **diphda-Schicht** (wireproxy-Key/Konfiguration aus aktuellem Backup, `serve-staging.py`,
    Watchdogs, `keys.json`, `mic/`, `hyoai-config.json` via `config-deploy.py`).
    *Prüfung:* `uberspace web backend list` OK, `https://ai.kombrink.page/healthz` 200.
14. **HyoAI-Build deployen** (subtree-Stand + 4 Patches mit `git apply --check`, `npm ci` (nach C6),
    `npm test && npm run build`, tar-Pipe). *Prüfung:* `index.html`-md5 gegen Referenz, UI 200.
15. **Website** (`website/build.py` → `dist/`, tar nach `~/aibuddy4-site`, Server 8891 + Watchdog).
    *Prüfung:* `aibuddy4.me` 200.
16. **Monitoring** (`monitoring/`, API-Key aus Backup #8, Cron-Watchdogs). *Prüfung:* 5/5 Checks grün.
17. **End-to-End-Abnahme** nach §5.7 inkl. BeaverNet-Pfad, Neustartfestigkeit (Reboot der VM im
    Wartungsfenster, alle Units kommen ohne Login), Rollback-Nachweis.

**Ohne die Vorarbeiten C1–C3 bricht die Kette bei Schritt 7, 8 und 6 ab** (Schlüssel, Regelwerk,
Parameter).

## 5.6 Empfohlene Folgeaufträge (klein, unabhängig verifizierbar)

| ID | Auftrag | Finding | Abnahme |
|---|---|---|---|
| F1 | gpu25-WG-Config/Key hostlokal in ein Manifest-Backup aufnehmen **und** Re-Enrollment-Runbook schreiben (neuer Key, Flint2-Peer-Schritt mit Freigabemarkierung, Adresserhalt `10.78.0.10`) | P0-1 | `sha256sum -c MANIFEST`, Runbook enthält beide Seiten |
| F2 | `/etc/aibuddy-isolation.nft` live mit Repo-`adapter/deploy/isolation/` abgleichen, Differenz versionieren, Deploy-Pfad + Signaturtest dokumentieren | P0-2 | `diff` leer nach Deploy; Adapter-Gate besteht |
| F3 | `start-gewell.sh` in den Repo-Stand überführen: GPU-Auswahl portabel (Index **oder** per `nvidia-smi`-Lookups), `KV_CPU_MIB` als Umgebungswert ohne hostspezifischen Default | P1-1 | zwei Startläufe (Test/Prod) mit identischer Datei |
| F4 | `/llm`-Pfad wiederherstellen (gewell starten oder Upstream-Ziel festlegen) und die Kette 48 h beobachten | OPS-1 | Monitor 5/5, keine 502 im Adapter-Journal |
| F5 | Engine-Build-Flags + Treiber-/Toolkit-Pins in `docs/deployment/` festhalten (CMake-Architekturen, CUDA 13.x, Treiber 580.178.04) | P2-7 | Build aus der Anleitung liefert lauffähiges Binary |
| F6 | `teveration-serve.service` + Modellquelle + Dateigrößen/SHA256 ins Repo (oder als „optional" markieren) | P2-1 | Unit im Repo, Modellprüfung reproduzierbar |
| F7 | `package-lock.json` für `frontend/` erzeugen und ein Node-Pin (`engines`/`.nvmrc`) setzen; dokumentierter `npm ci`-Build | P1-4 | zweimaliger Build mit identischen Chunk-Hashes |
| F8 | Gateway-Binary mit Versionsstempel versehen (Build-Info im Binary) und deployed-Stand in der Baseline-Doku führen | P2-2 | `--version`/Log zeigt Commit + Build-Datum |
| F9 | **Entscheidung zum Zweit-Engine-Bestand** (strata/llamAmpere/Qwen4/Glimmer, 308 GB): behalten (→ Quellen, SHA256, Units ins Repo) oder aufgeben (→ Löschkonzept) | P1-6, P1-7 | dokumentierte Entscheidung + Manifest |
| F10 | Secret-Hygiene der Engine-Starts: API-Key aus argv entfernen (0600-Datei/Env), `qwen4-35b.{sh,service}` ins Repo oder löschen | P1-8, P1-9 | Key erscheint nicht mehr in `ps` |
| F11 | Zielhardware-Plan: 3090 = gewell, A2000 = Orchestrator (andere Engine nötig) — getrennte, einzeln freigebbare Tasks; CPU-/Thread-Budgets für Ziel-4C festlegen | P1-2 | dokumentiertes Ressourcenbudget |
| F12 | vzdump-Job für die Produktions-VM einrichten (Plan + Store, nur mit Freigabe) | P1-3 | ein verifiziertes Backup im Dump-Verzeichnis |
| F13 | diphda: `wireproxy.conf`-Backup aktualisieren, `wireproxy`-Versionspin dokumentieren, `wireproxy-guard.sh`-Drift bereinigen | P1-5, P2-3, P2-10 | Backup-md5 == live; Guard aus Repo |
| F14 | `aibuddy4.me`: kleinen Watchdog für Port 8891 (oder Backend auf eine der bestehenden Einheiten legen) | P2-11 | Domain liefert 200 |
| F15 | Altlastenbereinigung gpu25 (P3-1) und Endstilllegung Legacy-Kette (P3-2) nach Freigabe | P3 | `du`-Rückgang, nur noch dokumentierte Units |
| F16 | gpu25-Deployment zustandslos machen: Workdir auf einen definierten Repo-Stand bringen (Checkout + `git status` leer), rsync ohne `--delete` durch versioniertes Manifest (Dateiliste + Hashes) ersetzen, `.pre-*`-Stände in ein Backup-Verzeichnis statt in den Arbeitsbaum | P1-10 | `git status` leer bzw. Manifest-Prüfung `sha256sum -c` ohne Differenz |

## 5.7 Abnahmekriterien für den späteren Rebuild

| Bereich | Kriterium (prüfbar) |
|---|---|
| GPU-Funktion/Reset | `nvidia-smi` sieht beide GPUs mit korrekter Größe; VFIO-Reset je GPU ohne Xid/NVRM; gpu_unlock geladen, `targets` zeigt auf die 3090 |
| Modellserver | `gewell --version` = 0.3.0; `gewell verify` == dokumentierte SHA256; `:8889/health` ok; `/metrics` liefert `gewell:kv_cache_*` |
| Gateway + Auth | ohne Key 401, mit Key 200; Privilegien `service.llm`/`service.asr` trennen; Pools greifen (429 statt Queue-Durchgriff); Config-Reload ohne Key-Verlust |
| Multiuser | zwei parallele Chat-Requests bei `--max-batch 2` ohne 5xx; Queue-Verhalten entspricht `llm-prod`-Pool; keine 502 unter definiertem Ramp-Test (klein, mit Freigabe) |
| Streaming | SSE liefert Token-Folge und Finish; Client-Abbruch erzeugt `ab=1` im Proxy-Log |
| Tool-Calls | Function-Call end-to-end (Zeit-Tool mindestens einmal); Tool-Ergebnis im Trace sichtbar |
| Medien | `/asr` transkribiert eine Testdatei; `/images` liefert nach IMG-02 einen `/img/<id>.png`-Link (oder dokumentiert „übersprungen") |
| BeaverNet-Kompatibilität | `ai.kombrink.page/llm/v1` mit Partner-Key funktioniert; `X-BeaverNet-Request-Id` erscheint im Adapter-/Gateway-Log; `/llm/v1/models` läuft im `models`-Pool, nicht im `llm`-Pool |
| Monitoring | `prod-monitor` 5/5 Checks (`https`, `ui`, `api`, `asr_health`, `llm_gate`) über ≥ 24 h |
| Backup/Restore | alle Klasse-1-Positionen (Manifest §5.4) sind wiederhergestellt und `sha256sum -c`-verifiziert; Restore eines Keys zeigt Wirkung ohne Neustart des Gateways (≤ 5 s) |
| Externe Erreichbarkeit | `https://ai.kombrink.page/` 200, `/healthz` 200, `/llm/v1/models` 401 ohne Key; TLS gültig; `aibuddy4.me` 200 |
| Neustartfestigkeit | nach Reboot der VM (Wartungsfenster) starten ohne interaktiven Login: `wg-quick`, `aibuddy-isolation`, `gewell`, `ai-buddy-adapter`, `parakeet`, [`teveration-serve`]; Linger aktiv |
| Rollbackfähigkeit | früherer Stand (Repo-Tag + Manifest-Backup) ist innerhalb eines definierten Zeitfensters wiederherstellbar; Router-Gateway-Vorversion bleibt erhalten |

---

## Anhang A — Trennung von Fakt, Schluss, Annahme, UNKNOWN

**Fakten (Beispielauswahl, alle im Text belegt):** hash-gleiche Deployments (§C.1); 4-Zeilen-Drift in
`start-gewell.sh` (GPU-UUID, `KV_CPU_MIB=24576`); live `.nft` ≠ Repo; `qwen4-35b.service`/
`teveration-serve.service`/`/etc/wireguard` nicht im Repo; gpu25-Backups ohne WireGuard-Anteil;
diphda `wireproxy.conf`-Backup veraltet; `strata` auf `:8890` (control 0.1.96/engine 0.1.94-cuda13);
`gewell` manuell gestoppt 08:30:28; erste Adapter-502 um 08:30:30; ASR/Bild gesund; keine
serverseitige Nutzerdatenbank; kein gefülltes `vzdump`-Verzeichnis; keine `package-lock.json` in
`frontend/`; Modellgrößen und -pfade; HW2-Messwerte; PVE-Konfiguration der Alt-Maschine.

**Schlüsse:** Rebuild der essentiellen Kette ist möglich, scheitert aber an Tunnel-Identität,
Regelwerk-Drift und fehlendem Engine-Tuning; die Doku beschreibt die richtige Kette, der Live-Betrieb
nicht; Zielhardware erzwingt neue KV-/Thread-Parameter; die A2000 kann das Dialogmodell nicht halten.

**Annahmen (unbelegt):** die Zielmaschine `pve-prod` ist die HW2-Plattform (W-2223, 64 GiB, A2000)
und erhält die 3090; `gewell` bleibt die produktive Engine; die HF-Bundles bleiben verfügbar;
`strata`-Komponenten sind beim Hersteller wieder beziehbar.

**UNKNOWN:** Hardware-/VM-Zustand von `pve-prod` `192.168.0.158` (kein SSH-Zugang, API nicht
authentisiert; nur PVE 9.3.1 am Port 8006 bestätigt); Snapshot-Zustand und Details von VM 101
(`qm`/`pvesh` für den Nutzer `pi` ohne Rechte); exakte GPU-Belegung der Zielmaschine (3090 + A2000
gegenüber 3090 + 3060 auf `192.168.0.83`); `wireproxy`-Version; Kompatibilität der Zweit-Engine mit
den Adapter-Metriken (`/props`, `/metrics` hinter API-Key, nicht geprüft); Netzteildaten und
Langzeitstabilität der Zielhardware (HW2-08 WARNs); ob `gewell` endgültig oder gemischt produktiv ist.

## Anhang B — Methodensatz (reproduzierbar, lesend)

Sonden: `uname`, `lsb_release`, `nvidia-smi`, `lspci`, `lsmod`, `modinfo`, `dkms status`, `dpkg -l`,
`systemctl --user list-unit-files/list-units/cat/show`, `journalctl --user -u …`, `ss -ltnp`,
`ip -br addr`, `wg show`, `curl` (Loopback, WG-Adressen, öffentlich), `df`/`du`/`ls -la`,
`md5sum` auf Quell- und Deploy-Dateien, `tar -tzf` auf Backups, `git log/status/ls-files`,
`uberspace web backend/domain list`, `pveversion`, `/sys/class/dmi/id/*`, `ps`-KVM-Argumente.
Secret-Schutz: Config-Ausgaben nur mit Vorfilterung (`sed -E 's/[0-9a-fA-F]{20,}/<redacted>/g'`,
PrivateKey/PublicKey-Zeilen ersetzt); keine Key-Dateien gelesen; keine Key-Digeste zitiert;
GPU-UUID und PCI-Adressen von Secret-Trägern maskiert.
