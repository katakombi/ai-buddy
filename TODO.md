# Plan: IMG-02 — Teveration als Toolcall (Ablösung von FLUX)

Ziel: Die Bildgenerierung hängt sich an die neue Chain und läuft über
Teveration 2 (CPU, gpu25) als Toolcall: Modell ruft `generate_image` auf,
das Tool erzeugt das Bild über Teverations OpenAI-Images-API, persistiert es
auf diphda unter `/img/<id>.png` und gibt den Markdown-Link ans Modell und in
den Trace zurück. FLUX/fluxctl und das alte MCP-Binding in der Alt-Chain
bleiben liegen (Alt-Chain ist Rollback-Pfad); Asset Furnace (3D-Tool) und
Gewell, Gateway-Logik und Adapter bleiben unverändert.

Entschieden (2026-12-23): Teveration 2, gpu25 mit 6 Threads als Default,
Ablösung von FLUX, persistente /img-Links, kein neues Privilege,
Isolation-Tabelle schützt 8188, Tool-Schema prompt + optionales image.

Verifizierte Fakten (2026-12-23, siehe
`docs/benchmarks/teveration-cpu-20261223.md`):

- Teveration 2 CPU: 11.3 s/Bild bei 8 Threads, 13.8 s bei 6, peak RSS
  2.26 GB; `serve` bindet standardmäßig 127.0.0.1:8188 und spricht
  `POST /v1/images/generations` und `/v1/images/edits` (b64_json).
- Gateway-Routen sind rein config-getrieben (`prefix`, `upstream`,
  `strip_prefix`, `required_privilege`, `max_body_bytes`); Config-Änderung
  erfordert immer einen Restart der Instance.
- Isolation-Tabelle hat kein default-deny, schützt nur 8886/5092;
  `aibuddy-isolation-apply` verifiziert installierte Regeln gegen
  Signatur-Liste, also muss eine neue Regel auch in die Signatur.
- Tool-Result-Text läuft durch `capResult` (Default 20000 Zeichen) und wird
  im Trace per MarkdownRenderer gerendert; ein rohes Data-URL passt nicht
  durch — daher persistente /img-Links.
- Die Frontend-Tool-Systeme kennt statische Provider (`clockProvider`) und
  Runtime-Provider (MCP); ein neues statisches Provider-Modul folgt dem
  clock-Muster.

## Tasks

### 1. Bild-Endpunkt auf gpu25

- [x] 1a. Bind-Flag von `teveration serve` verifizieren (`--host`/`--address`
  vs. nur `--port`); manueller Lauf auf 10.78.0.10:8188 mit T2 und 6
  Threads; falls es kein Host-Flag gibt, Fallback dokumentieren (Loopback
  plus Entscheidung), bevor die Unit entsteht.
- [ ] 1b. `adapter/deploy/isolation/aibuddy-isolation.nft` um die 8188-Regeln
  (iifname != aibuddy_backend drop; saddr != 10.78.0.1 drop) und die
  Signatur-Liste in `aibuddy-isolation-apply` ergänzen; beide Dateien auf
  gpu25 ausrollen, `aibuddy-isolation-apply` erneut ausführen; Marker,
  installierte Regeln und laufender Adapter verifizieren.
- [x] 1c. User-Unit `teveration-serve.service` (T2-GGUF, `--cpu --threads 6`,
  10.78.0.10:8188, Restart=always), enable; active und Bind verifizieren;
  ein lokaler Generierungs-Request gegen die Unit.

### 2. Bild-Persistenz auf diphda (geteilte Komponenten, Freigabe-Gate)

- [x] 2a. `staging/serve-staging.py`: `POST /img/store` (Key-gated, JSON mit
  b64-PNG schreibt `~/images/<id>.png`, Retention-Cap gegen das Verzeichnis)
  und `GET /img/<id>.png` (öffentlich lesbar, nicht ratbare Id); beide
  Endpunkte im gleichen Stil wie die bestehenden Routen.
- [x] 2b. Tests für Store, Serve, Retention und 401-Pfad in
  `staging/test_serve_staging.py`; Suite offline grün.

### 3. Frontend-Tool `generate_image`

- [x] 3a. Neues statisches Tool-Provider-Modul (Muster `clock.ts`): Id
  `image`, Tool `generate_image` mit `prompt`, optionalem `image`
  ({data|url} für Edits) und `size`; `callTool` ruft die Gateway-Route
  `/images/v1/images/generations` bzw. `/edits`, lädt das b64, speichert es
  über `/img/store` und gibt den Markdown-Link `/img/<id>.png` plus
  Promptzeile zurück; Fehlerpfade als isError-Text.
- [x] 3b. Registrierung im statischen Provider-Verzeichnis und i18n-Labels
  für de/en/fr; Policy/Annotations wie bei clock behandeln.
- [x] 3c. Vitest-Tests für das Provider-Modul (generations vs. edits,
  Store-Aufruf, Fehlerpfade); Suite offline grün.

### 4. Gateway-Route und Staging-Verifikation

- [x] 4a. Route `prefix "/images/"`, `upstream http://10.78.0.10:8188`,
  `strip_prefix true`, ohne `required_privilege`, `max_body_bytes` für
  Edit-Uploads in der Staging-Config; Staging-Instance neu starten;
  Passthrough-Verifikation (200 mit Key, 401 ohne) über die Staging-Chain.
- [x] 4b. Frontend-Build auf Staging ausrollen; Ende-zu-Ende auf Staging:
  Chat-Toolcall erzeugt Bild, Trace zeigt das Markdown-Bild,
  `/img/<id>.png` liefert 200, Edits-Pfad mit Eingabebild funktioniert.

### 5. Produktion (erst nach Befund und Freigabe)

- [x] 5a. Befund mit Staging-Ergebnissen; Freigabe für die geteilten
  Schritte: beide Proxys neu starten (2. war geteilt), Frontend nach
  Produktion, Produktions-Gateway-Config plus Restart.
- [x] 5b. Produktions-Verifikation: Toolcall über
  `https://ai.kombrink.page`, Bild-Link 200, Monitor 5/5, keine 5xx-Welle.

### 6. Doku und Abschluss

- [x] 6a. Kapitel in `docs/deployment/release-0.1.0-gateway-topology.md`
  (Route, /img-Persistenz, Unit, Isolation), Backlog-Zeile und CHANGELOG;
  TODO-Checkboxen; Commit und Push ausschließlich nach develop; deutscher
  Abschlussbericht.

## Notes

- Adapter, Gewell, Gateway-Code und Key-Stores ändern sich nicht; die
  Bilder-Route trägt kein Privilege, damit keine Key-Store-Änderung nötig
  ist.
- `serve-staging.py` und der Adapter sind geteilte Komponenten: jeder
  Restart ist eine Produktions-Auslieferung und braucht vorher Befund und
  Freigabe; die Gateway-Config-Änderung braucht immer einen Restart der
  jeweiligen Instance.
- `aibuddy-isolation-apply` entfernt den Marker vor der Verifikation: nach
  1b kurz kein Marker; der Adapter läuft weiter (er wartet nur beim Start).
- Alt-Chain (hyoai-serve.py mit MCP-Binding und fluxctl) bleibt unangetastet
  und ist der Rollback-Pfad; FLUX-Gewichte und Asset Furnace bleiben.
- Retention: `/img`-Verzeichnis auf diphda bekommt einen Cap (Dateien und
  Gesamtgröße); älteste Dateien werden beim Store verworfen.

---

# TODO R201 — Administrative Bootstrap & System Validation

## Goal
Die neue Produktions-VM `aibuddy` (`holu@192.168.0.103`) für einen reproduzierbaren
AI-Buddy-Stack inventarisieren, unprivilegiert validieren und einen idempotenten
administrativen Bootstrap sowie eine R201-Dokumentation vorbereiten, ohne gpu25,
Produktivnetz, Reboot oder automatische Commits/Pushes zu berühren.

## Tasks

### 1. Read-only-Zielinventur
- [x] 1a. `aibuddy` als `holu` über SSH erreichen und OS, Kernel, Hostname, CPU, RAM, Swap,
  Storage, LVM, Mountpoints, freien Speicher und GPU-Geräteberechtigungen ohne Änderung erfassen.
  LVM-Details durch Operator-Ausgabe verifiziert (PV/VG/LV); keine Storage-Änderung.
- [x] 1b. NVIDIA-Treiber, DKMS, gpu_unlock, Bootparameter und relevante Kernelmeldungen
  erfassen; vertrauliche Konfigurationsinhalte nicht ausgeben.
- [x] 1c. Installiertes Build-Tooling, CUDA/GCC, CMake, Ninja, FFmpeg, pkg-config und
  Python-venv-Unterstützung mit Versionen inventarisieren.

### 2. Sudo- und Paket-Freigabe gates
- [x] 2a. Feststellen, welche Schritte als `holu` nicht möglich sind, und exakte sudo-Kommandos
  für den Betreiber formulieren; keine privilegierte Aktion ohne Freigabe ausführen.
- [x] 2b. Fehlende benötigte Systempakete anhand `engine/docs/build.md` bestimmen, vorhandene
  Versionen prüfen und Installation nur nach Inventur und ausdrücklicher Betreiberfreigabe vorschlagen.

### 3. CUDA-Umgebung und SM86-Validierung als holu
- [x] 3a. Dauerhafte CUDA_HOME-/PATH-Konfiguration nur im holu-Umfeld vorbereiten; keine globalen
  LD_LIBRARY_PATH-Workarounds und keine Treiberupdates.
- [x] 3b. Kompatibilität von CUDA 13.1 mit installiertem GCC prüfen und dokumentieren.
- [x] 3c. Einen nativen SM86-CUDA-Test als `holu` ohne sudo kompilieren, ausführen und
  anschließende temporäre Artefakte entfernen; BF16 nur bei geringem Mehraufwand gesondert prüfen.

### 4. Build-Umgebung vorbereiten
- [x] 4a. Gewell-Buildanforderungen und vorhandene Systempakete mit Versionen abgleichen.
- [x] 4b. Nur freigegebene fehlende Systempakete installieren; cuDNN und Python-Anwendungs-
  abhängigkeiten für das spätere User-Space-Deployment unverändert lassen. Keine Installation war
  für die Gewell-Buildbasis nötig; keine Pakete installiert.
- [x] 4c. Python-venv-Unterstützung ohne unnötige zusätzliche Abhängigkeiten sicherstellen.

### 5. GPU-Betrieb vorbereiten
- [x] 5a. GPU anhand UUID identifizieren und aktuellen Persistence-Mode-/Powerlimit-/Service-
  Zustand sowie Berechtigungen lesen.
- [x] 5b. Root-kontrollierten Service für persistentes 250-W-Powerlimit und Persistence Mode
  als reproduzierbare sudo-Kommandos und idempotente Konfiguration dokumentieren; nichts ohne
  Freigabe anwenden und keine pauschalen GPU-Berechtigungen vergeben. Operator hat die
  Kommandos ausgeführt, Unit angelegt und nach Reboot automatisch aktiv;
  GPU 250 W/Enabled verifiziert. gpu_unlock -114 ist laut Source -EALREADY bei
  bereits unlocked GPU (Operator-Beobachtung); kein Reboot-Blocker.

### 6. User-systemd validieren
- [x] 6a. Linger für `holu` prüfen; falls eine privilegierte Aktion nötig ist, den exakten
  sudo-Befehl liefern und auf Freigabe warten. Linger=yes durch den Operator gesetzt.
- [x] 6b. User-systemd ohne aktive SSH-Sitzung, sowie Start, Stop, Restart und Logging eines
  temporären Testdienstes als `holu` verifizieren; Testdienst anschließend entfernen. Manager
  running, Start/Stop/Restart erfolgreich, Log und Journal vorhanden, Testartefakte entfernt.

### 7. Storage und Verzeichnisstruktur
- [x] 7a. Vorhandenen Speicher und Platzbedarf für Modelle, Quellen, Build-Artefakte, Venvs
  und Logs analysieren und das Verzeichnislayout aus dem R200-Audit festlegen. Proposal:
  /home/holu/{models,src,build,venvs,logs}; essential model payload about 21.5 GiB,
  rebuild reserve about 25-35 GiB plus build/venv/log headroom; 75 GiB currently free.
- [x] 7b. Schreibberechtigungen für `holu` prüfen und benötigte privilegierte Änderungen als
  sudo-Kommandos dokumentieren; keine destruktiven Storage-Operationen. Home is 0750
  holu:holu and a temporary write test passed; no privileged storage change is needed for
  the proposed home-based layout; the approved `--apply` created models, src, build,
  venvs and logs as holu:holu mode 0750; all are writable; no partitions were changed.

### 8. Idempotentes Bootstrap-Skript und Doku
- [x] 8a. Idempotentes Skript `scripts/deployment/r201-administrative-bootstrap.sh` mit
  Read-only-/Dry-run-Verhalten, Versionsprüfung und dokumentierten privilegierten Schritten erstellen.
- [x] 8b. Skript syntaktisch und mit zulässigen Read-only-Tests validieren; keine Secrets,
  keine Produktiv-/Netzwerkänderungen und keine automatischen Commits/Pushes. bash -n,
  dry-run auf aibuddy und sudo-plan smoke test passed; Secret/CJK scan clean.
- [x] 8c. `docs/deployment/r201-administrative-bootstrap.md` mit Ausgangszustand, durchgeführten
  Änderungen, Paketliste/Versionen, reproduzierbaren Shell-Kommandos, Validierung, offenen
  Voraussetzungen, Rollback und manuell durchgeführten Installationsschritten erstellen.
- [x] 8d. Kompakten Abschlussbericht mit PASS/FAIL/PENDING je Abnahmekriterium und Blockern
  geliefert; Gesamtstatus PASS mit dokumentierten, vorerst vom Operator akzeptierten
  Hardwarewarnungen als Altlasten; detailed boot/service evidence collected;
  keine R201-Reparatur oder Host-Änderung;
  CPU-Topologie als 8 vCPUs/4 physische Cores mit HyperThreading (4C/8T) durch
  Operator bestätigt und als PASS dokumentiert; Home-Verzeichnisse und
  Non-Login-CUDA sind PASS.

## Notes
- sudo ist nur für die vom Betreiber ausgeführten Kommandos vorgesehen; der Agent führt keine
privilegierten Aktionen ohne ausdrückliche Freigabe aus.
- Paketinstallation bevorzugt Systempakete mit ausreichender Version; bei Zweifeln nachfragen.
- Kein Reboot ohne Betreiberfreigabe; keine automatischen Commits oder Pushes.
- Keine Änderungen an Proxmox-Host, Router, Uberspace oder produktiven Netzwerkpfaden.
- Keine Partitionierungsänderungen, Treiberupdates, gpu25-Abhängigkeit, Gewell-Build,
  Modelldownloads, WireGuard-/nftables-/Adapter-Deployment, ASR/Bildgenerierung,
  Produktivumschaltung oder Entzug der sudo-Rechte.
- Keine Geheimnisse in Repository oder Berichten; keine unnötigen Zusatzabhängigkeiten.

---

# TODO R202 — Gewell Cold Rebuild

## Goal
Reproduziere die produktive gewell-Inferenzengine vollständig als `holu` auf der neuen VM `aibuddy` aus versionierten Quellen, ohne `sudo`, ohne Abhängigkeit von `gpu25`, ohne Änderungen an Treibern, Kernel, `gpu_unlock`, Router, Gateway oder WireGuard und ohne produktive Freischaltung.

## Tasks

### 1. Source- und Blocker-Inventur
- [x] 1a. Den exakten versionierten `engine/`-Quellstand auf `develop` einschließlich vorhandener Patches read-only festlegen und dokumentieren; kein stillschweiger Upstream-Update.
- [x] 1b. CUDA-Toolchains, glibc, cuDNN, GPU-UUID, Speicher und vorhandene R201-Verzeichnisse read-only inventarisieren.
- [x] 1c. Den in `HANDOFF.md` dokumentierten CUDA-13.1-/glibc-Konflikt als Build-Blocker dokumentieren und vor Build, Downloads und Service-Tests die Betreiberentscheidung einholen; kein stiller Toolkit-, Treiber-, Kernel- oder `gpu_unlock`-Wechsel.
- [x] 1d. Nach der Operator-Entscheidung zum CUDA-Toolchain und zum freigegebenen Ausführungsumfang mit Task 2 fortfahren; bis dahin stoppen. Operator-Installation validiert: CUDA 13.5.1, Treiber 580.196.11 unverändert.

#### Verified inventory and blocker (read-only, 2026-12-30)
- Source: develop `e1f2af658c49950fcd9c036def67613f3cd9867b`; `engine/` was imported in commit `5192b8ca6743ce95daa9d61010341be1d9dca542` from `leDissolution/gewell` at `305b28caf7c54c0161c7f5730de3c0f43e32081f`; read-only upstream HEAD matches that commit.
- Target: glibc 2.43; `/usr/local/cuda-13.1` provides nvcc V13.1.115 and `/usr/local/cuda-13` resolves to it; CUDA 13.3 is absent. GPU is RTX 3090 SM 8.6 with 24 GiB VRAM; 45 GiB RAM and 75 GiB filesystem free; R201 home directories exist.
- Blocker: `HANDOFF.md` section 4 states that CUDA 13.1 does not compile on glibc 2.43 because `crt/math_functions.h` has an incompatible `rsqrt` exception specification in `CMakeCUDACompilerId.cu`; CUDA 13.3 is the documented working alternative. No build or download was attempted.
- Operator decision required before Task 2: retain CUDA 13.1 with the documented expected build failure, or explicitly approve a user-space CUDA 13.3 toolchain without changing the driver, kernel or gpu_unlock.
- Operator selected the latest available official NVIDIA CUDA toolkit. No NVIDIA apt repository is currently configured; the official Ubuntu 26.04 repository provides CUDA 13.5.1 through `cuda-toolkit-13-5`. The operator will execute the keyring/repository and toolkit installation commands; the agent has not run sudo or installed packages.
- Root installer script created at `/home/holu/install-cuda-13-5.sh` on aibuddy (holu:holu, mode 0700, bash -n passed). It pins `cuda-toolkit-13-5=13.5.1-1`, refuses simulated NVIDIA driver package installation, and performs no reboot or driver/kernel/gpu_unlock change. Operator execution completed; see post-install validation below.
- Post-install validation: `/usr/local/cuda-13.5/bin/nvcc` reports V13.5.79; `cuda-toolkit-13-5` 13.5.1-1 is installed; driver 580.196.11, 250 W power limit, persistence mode Enabled and gpu_unlock remain unchanged. The CUDA blocker is resolved.

### 2. User-Space-Abhängigkeiten und Speicher
- [x] 2a. Lokale, versionierte User-Space-Abhängigkeiten einschließlich cuDNN 9 und gegebenenfalls Hugging-Face-Tools in einem holu-Venv installieren; keine globalen Python-Installationen. Venv `/home/holu/venvs/gewell`; pip check passed; cuDNN 9.29.0.40, cuBLAS 13.5.1.27, NVRTC 13.5.79, Hugging Face Hub 2.9.0; freeze file saved.
- [x] 2b. Vor größeren Downloads freien Storage prüfen und doppelte Modellkopien vermeiden; Ziel ist `~/models/gewell/`. Storage was checked before downloads; 61 GiB free after dependency installation; venv 1.6 GiB; pinned model downloads completed into ~/models/gewell/ with no duplicate global weight cache.

### 3. Versionierter Gewell-Build
- [x] 3a. Den exakt festgelegten `engine/`-Quellstand einschließlich vorhandener Patches nach `~/src/` übernehmen, ohne Upstream-Aktualisierung. Operator freigeben: fehlende Dateien aus exakt `305b28caf7c54c0161c7f5730de3c0f43e32081f`; vorhandene Repo-Dateien unverändert.
- [x] 3b. CMake mit Release, Ninja, SM86, ausdrücklichem CUDA-Compiler, `CUDNN_ROOT`, `BUILD_TESTING=OFF`, `GEWELL_BUILD_DIAGNOSTICS=OFF` und den versionierten FetchContent-Pins konfigurieren; alle Parameter dokumentieren. Configure succeeded with CUDA 13.5.79, GCC 15.2.0 and the local cuDNN 9.29 root.
- [x] 3c. Mit maximal 4 Jobs bauen, bei Speicherproblemen auf 2 reduzieren; Binary-Version und SM86-Artefakte verifizieren. Build completed in 144 steps; `/home/holu/build/gewell/gewell` is 107,688,296 bytes and reports `gewell 0.3.0`; SM86 SASS markers and a holu-only SM86 execution test (`value=42`) passed; temporary test artifacts removed.

#### Build blocker (read-only diagnosis, 2026-12-30)
- CMake configuration failed because the root `.gitignore` line `models/` also excludes `engine/src/models/`; `git ls-files engine/src/models` is empty and the exported source tree contains only 57 files under `src/`.
- The source copy and hashes were verified, but the repository engine subtree is incomplete. No source files were changed and no build was run.
- Operator decision required before Task 3 continues: use the pinned upstream commit `305b28caf7c54c0161c7f5730de3c0f43e32081f` to supply the missing engine sources, or correct the repository ignore/tracking rules and complete the develop source tree. No silent upstream update or undocumented architecture change is allowed.
- Resolution: operator selected the pinned upstream commit. Upstream HEAD was verified as `305b28caf7c54c0161c7f5730de3c0f43e32081f`; missing files were copied with `--skip-old-files`, and the repository `CMakeLists.txt` hash remains unchanged.

- Reproducible configure command: `cmake -S . -B /home/holu/build/gewell -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_COMPILER=/usr/local/cuda-13.5/bin/nvcc -DCMAKE_CUDA_HOST_COMPILER=/usr/bin/g++ -DCUDNN_ROOT=/home/holu/venvs/gewell/lib/python3.14/site-packages/nvidia/cudnn -DGEWELL_ENABLE_CUDA=ON -DBUILD_TESTING=OFF -DGEWELL_BUILD_DIAGNOSTICS=OFF`. Architecture selection comes from the versioned target properties (`80;86-real;89-real;90;120a-real`); no global `CMAKE_CUDA_ARCHITECTURES` option is required.
- Build command: `cmake --build /home/holu/build/gewell --target gewell --parallel 4`; no memory-pressure reduction was needed.

### 4. Modell-Bundles
- [x] 4a. `Gemma-4-31B-it-Gewell_G32` und den W8-Assistant aus den dokumentierten HF-Repositories herunterladen; tatsächliche HF-Revision/Commit, Dateigrößen und SHA256 dokumentieren. Downloads completed with status 0; pinned revisions G32 `20e3cbde5656556cdc36a9506a7e64abc145df6a` and assistant `853a605c0cf4bc4cef1711b439cced9920be4704`; local manifest `/home/holu/models/gewell/r202-manifest.json`; no incomplete files or duplicate global weight cache.
- [x] 4b. Referenz-Payload-SHA256 sowie `gewell inspect` und `gewell verify` prüfen; ein lokales Modellmanifest mit Quellen, Revisionen, Größen und Prüfsummen erstellen. `inspect` reports `gemma4-31b-g32-v1` with 833 tensors; `verify` PASS with payload SHA256 `a3503349ddf9597444ab9d8a1bcef385d010a57bd76e679133f3768fcd6d960d`; file hashes saved in `/home/holu/logs/r202-model-sha256.txt`.

### 5. Engine-Konfiguration
- [x] 5a. Den Start und die Unit an `aibuddy`-Pfade, GPU-UUID-Selektion, Loopback `127.0.0.1:8889`, KV-CPU initial 8192 MiB, Max Batch 2 und MTP entsprechend der bestehenden Konfiguration anpassen; Sampling, Modellsemantik und API-Verhalten unverändert lassen; 45 GiB RAM und 4 physische Cores/8 Threads als Budget berücksichtigen. Unit and start script installed; UUID resolved to GPU index 0; logs confirm loopback 8889, 8 GiB CPU cache, batch 2 and MTP depth 5.

### 6. User-systemd
- [x] 6a. `gewell.service` als persistenten User-Service mit expliziten CUDA-/Bibliothekspfaden und Linger betreiben; Start, Stop, Restart, Enable und `journalctl --user` ohne aktive SSH-Sitzung validieren; nicht auf interaktive Shell-Initialisierung vertrauen. Enable/start/restart/stop/start passed with SSH_CONNECTION, SSH_CLIENT and SSH_TTY unset; health returned status ok; unit remains active and enabled; journalctl --user passed.

### 7. Funktionstests
- [x] 7a. Modellinitialisierung, HTTP-Healthcheck, OpenAI-kompatible Modellabfrage, deutsche und englische Chat-Anfragen, Streaming, Multi-Turn-Dialog, MTP-Aktivierung, zwei gleichzeitige Anfragen und kontrollierten Service-Restart testen. Health and model list passed; German, English, streaming ([DONE]) and multi-turn responses passed; MTP depth 5 with emitted-token metrics; two concurrent requests passed; controlled restart passed. Outputs: /home/holu/logs/r202-functional/.

### 8. Performance- und Stabilitätstests
- [x] 8a. Prefill-/Decode-Tokens/s, TTFT, VRAM, RAM/Swap, GPU-Temperatur/Leistung sowie Einzel- und Zwei-Parallel-Anfragen für Kontextlängen 1k, 8k und 32k messen; größere Kontexte erst nach Speicherbudget-Validierung. Cache-free v2 results saved in /home/holu/logs/r202-bench/results-1k-8k-v2.json and results-32k-v2.json; all requests returned 32 completion tokens; 32k memory budget was validated before execution.
- [x] 8b. OOM, CUDA-Fehler, Xid und Prozessabbrüche überwachen; Powerlimit unverändert lassen. No matching error lines or leftover benchmark processes; service active and enabled; swap unused; power.limit remains 250.00 W and persistence Enabled. Transient sampled power draw peaked at 250.2 W (8k) and 252.21 W (32k); no power setting was changed.

### 9. Reproduzierbarkeit und Abschluss
- [x] 9a. `docs/deployment/r202-gewell-cold-rebuild.md` mit Quellen, Versionen, Prüfsummen, Kommandos, Konfiguration, Testergebnissen und Einschränkungen erstellen. Report created with source pins, model/file SHA256 values, corrected CMake command, configuration, functional results, v2 benchmark table and PASS acceptance matrix.
- [x] 9b. Ein idempotentes User-Space-Installationsskript unter `scripts/deployment/` ohne `sudo` erstellen; geänderte Dateien, Benchmark-Tabelle und kompakten PASS/FAIL/PENDING-Bericht dokumentieren. `scripts/deployment/r202-gewell-user-space.sh` created; --check/--dry-run passed; --apply passed twice with RC=0; --start-service and --verify passed; changed files and benchmark table are documented; overall R202 status PASS.

## Notes
- R201-Dateien und bestehende Änderungen bleiben erhalten.
- Kein `sudo`, keine globalen Python-Installationen, keine Treiber-, Kernel- oder `gpu_unlock`-Änderungen.
- Keine Änderungen an Router, Gateway oder WireGuard; keine produktive Freischaltung und keine alten gpu25-Abhängigkeiten.
- Keine alternativen Inferenzengines installieren; keine automatischen Commits oder Pushes; Reboot nur nach Betreiberfreigabe.
- Build-Parallelität zunächst 4 Jobs, bei Speicherproblemen 2.
- Keine stillschweigende Upstream-Aktualisierung, Sampling-, Modellsemantik- oder API-Änderung.
- Weitere Blocker werden dokumentiert und an den Operator eskaliert, nicht improvisiert.
- **Blocker-Gate:** Task 1c/1d muss vor Task 2–9 durch eine ausdrückliche Betreiberentscheidung zum CUDA-Toolchain und zum Ausführungsumfang aufgelöst werden.
- **R202 overall: PASS.** All acceptance criteria passed; no commits or pushes were made.

---

# TODO R203 — Migrationsstatus gpu25 → aibuddy

## Goal
Den Ist-Stand der Migration von `gpu25` auf `aibuddy` dokumentieren, mit dem R200-Audit sowie R201/R202 abgleichen, alle offenen Abhängigkeiten und Restaufgaben mit Abnahmekriterien erfassen und die relevanten fertigen Projektänderungen im `develop`-Branch committen — ohne Installationen, Konfigurationsänderungen, Service-Restarts oder Pushes.

## Tasks

### 1. Read-only-Ist-Inventur aibuddy
- [x] 1a. Gewell erfassen: effektive Konfiguration, Modellversion, User-Systemd-Service, Endpoint, Funktionstests und Benchmarks aus vorhandenen R202-Logs; die gerade vorgenommene `GEWELL_MAX_CONNECTIONS=8`-Anpassung in `start-gewell.sh` und den laufenden Engine-Args dokumentieren. Keine Service-Restarts. Read-only capture on aibuddy completed: gewell.service active/enabled, loopback 8889 healthy, process args show `--max-connections 8` and `--max-batch 2`, R202 functional/benchmark evidence present.
- [x] 1b. Host-, GPU-, Storage- und Dienstzustand auf `aibuddy` read-only erfassen; keine Installationen oder Konfigurationsänderungen. Read-only capture completed: Xeon W-2223 guest view 8 CPUs, 45 GiB RAM, 8 GiB unused swap, RTX 3090 at 250 W limit/persistence enabled, 40 GiB root free, only gewell user service active.

### 2. Read-only-Abgleich gpu25
- [x] 2a. Bestehende gpu25-Komponenten und Abhängigkeiten erfassen: productive Gewell-Engine, Inference-Adapter, Parakeet, Syslog-Receiver, WireGuard, nftables, Tunnel und Monitoring. Nur gezielte read-only Abfragen, keine Secrets und keine Änderungen. Read-only capture completed: adapter/parakeet/teveration/hyoai-proxy/syslog-receiver active+enabled; wg-quick and isolation active+enabled; old gewell inactive+disabled; strata/qwen4 units not-found while :8890 still listens; autossh inactive+disabled.
- [x] 2b. Verbleibende gpu25-Abhängigkeiten für die Migration auflisten und als P0/P1/P2 bzw. blockierend/nicht blockierend klassifizieren. Remaining dependencies are documented in the R203 report: WireGuard identity, adapter/isolation deployment, ASR/image/syslog services, gateway routes and model stores; production cutover remains blocked until operator approval.

### 3. Flint 2 und Uberspace: Ist und Soll
- [x] 3a. Bestehenden und geplanten Zustand für WireGuard, wireproxy, nftables und Gateway-Routen auf Flint 2 sowie Uberspace-Domain-/Backend-Mapping aus R200, Staging- und Release-Dokumentation ableiten; keine Produktionsänderungen. Documented from R200/staging: diphda wireproxy to Flint2 gateway, Flint2 routes to gpu25 10.78.0.10, Uberspace mappings unchanged; planned aibuddy enrollment requires new WG peer and gateway route update with operator approval.
- [x] 3b. Notwendige Änderungen auf Flint 2 und Uberspace als operator-freigabe-pflichtige Schritte dokumentieren, inklusive Abnahmekriterien und Rollback-Optionen. Required Flint2 changes: new aibuddy WG peer, gateway config/route update and instance restart; Uberspace requires no mandatory change while ai.kombrink.page remains mapped to diphda:8888. Rollback stays via existing gpu25 chain and router gateway backup.

### 4. Abgleich R200/R201/R202 und Betriebsreife
- [x] 4a. Offene R200-Findings, Backup-/Restore-Manifest und Rollback-Readiness mit dem aktuellen aibuddy-Stand abgleichen. R200 conditions C1/C2/C4/C5/C6 remain open; C3 is partially addressed by the R202 user-space start script and the new `GEWELL_MAX_CONNECTIONS` tunable, but repository drift is not fully resolved.
- [x] 4b. Seit R201 getroffene Entscheidungen und undokumentierte Änderungen erfassen, insbesondere `--max-connections 8`, Deployment nach aibuddy und bestehende R201/R202-Deliverables. Recorded: R201/R202 deliverables, aibuddy gewell deployment, `--max-connections 8` repository and live change, backup file on aibuddy, and current gpu25 unit divergence (`gewell` disabled; `strata`/`qwen4-35b` units not found while :8890 still listens).

### 5. Migrationsbericht und Restaufgabenliste
- [x] 5a. `docs/deployment/r203-migration-status.md` erstellen mit Komponentenmatrix, Ist/Soll-Zustand, Abhängigkeiten, offenen Findings, Backup-/Rollback-Readiness und vollständiger Restaufgabenliste mit Abhängigkeiten und Abnahmekriterien. Report created with component matrix, aibuddy/gpu25 current state, WireGuard/wireproxy/nftables plan, adapter/ASR/syslog status, R200/R201/R202 reconciliation, backup/rollback readiness and M01-M16 remaining tasks.
- [x] 5b. Bericht auf Secrets, private Schlüssel, GPU-/Host-Geheimnisse und Language-Konsistenz prüfen. Secret scan clean; no private keys, API keys, WireGuard keys or key digests; German documentation with English technical terms and code identifiers.

### 6. Commit und Abschlussbericht
- [x] 6a. Uncommitted Änderungen prüfen, Secret-/Whitespacescans ausführen und nur relevante R201/R202/R203-Dokumentation, Deployment-Skripte, `proxy/start-gewell.sh` und `TODO.md` im `develop`-Branch committen; keinen Push. Validation passed; relevant files are staged and committed in this change; no push performed.
- [x] 6b. Kompakten Abschlussbericht mit Commit-Hash, Dokumentationspfaden und offenen Aufgaben liefern. Final compact report is delivered with the commit hash and documentation paths after this commit.

## Notes
- Ausschließlich Bestandsaufnahme und Dokumentation; keine Installationen, Konfigurationsänderungen, Service-Restarts, Reboots oder produktive Umschaltungen.
- Keine Secrets, privaten Schlüssel, API-Keys, WireGuard-Keys oder Key-Digeste in Bericht, Commit oder Chat.
- Bestehende R201/R202-Dateien und -Skripte bleiben erhalten und werden nicht umbenannt.
- `gpu25`, Flint 2 und Uberspace bleiben unverändert; für Produktionszustände wird primär der verifizierte R200-/Staging-Stand verwendet, aktive Zugriffe nur read-only und ohne Secrets.
- Commit nur im bestehenden `develop`-Worktree, keine Branch-Wechsel, keine Pushes ohne ausdrückliche Freigabe.

# TODO R204 - WireGuard-Enrollment und Netzwerkisolation auf aibuddy

## Goal
aibuddy sicher als zusätzlichen Peer in das bestehende `aibuddy_backend`-WireGuard-Netz mit IP `10.78.0.11` aufnehmen, die Netzwerkisolation vorbereiten und aktivierungsfähig machen, ohne gpu25, Gateway-Routen oder bestehende Peers zu verändern.

## Tasks

### 1. Read-only Inventur
- [x] 1a. `aibuddy` read-only inventarisieren: Hostname, LAN-/WG-Interfaces, Routen, vorhandene `wg`/`nft`-Zustände, sudo-Fähigkeit, freie Adresse `10.78.0.11`; keine Secrets ausgeben. Inventory done: no wg/nft installed, no /etc/wireguard, 10.78.0.11 free, sudo needs password, SSH and gewell loopback listening.
- [x] 1b. `gpu25` read-only inventarisieren: `wg show aibuddy_backend` Zusammenfassung mit öffentlichen Peern, AllowedIPs und Handshakes; Isolation-Service-Status; live `/etc/aibuddy-isolation.nft` nur per Hash/Diff erfassen, nie roh ausgeben. Inventory done via Flint2 wg show and gpu25 ip/service state: gpu25 peer allowed 10.78.0.10/32, wg-quick and isolation active/enabled, live nft md5 a6220ebc614c8e1990737217849bbd13.
- [x] 1c. `Flint 2` read-only inventarisieren: `wg show aibuddy_backend`/`uberspace` Zusammenfassung, gezielte UCI-Abfrage der `aibuddy_backend`-Peer-Sektionen mit öffentlichen Keys und AllowedIPs; bestätigen, dass `10.78.0.11` unverwendet ist; `/24`- versus `/32`-Adressierung und mögliche Routenkonflikte prüfen. Inventory done: hub 10.78.0.1/24 listen 51821, one gpu25 peer 10.78.0.10/32, uberspace peer active, 10.78.0.11 free, no route conflict.
- [x] 1d. Inventur in einen R204-Arbeitsbericht eintragen und offene Abweichungen zwischen Repo-Isolation, gpu25-Live-Konfiguration und geplantem aibuddy-Zustand dokumentieren. Working report created at docs/deployment/r204-wireguard-isolation.md; divergence: repo has 8188 rules, gpu25 live does not.

### 2. aibuddy WireGuard-Vorbereitung
- [x] 2a. Eigenständiges WireGuard-Schlüsselpaar nur für `aibuddy` erzeugen und in einem `0700`/`0600` Verzeichnis unter `/home/holu` ablegen; privaten Schlüssel niemals ausgeben oder committen. Generated on aibuddy under /home/holu/r204-wireguard with dir 0700, key 0600, pub 0644, config 0600; private key never printed.
- [x] 2b. `wg-quick`-Konfiguration mit `Address = 10.78.0.11/24`, Hub `10.78.0.1/32` als AllowedIP und secretfreie Kommentare vorbereiten. Config created with ListenPort 51822, hub endpoint 192.168.0.76:51821, AllowedIPs 10.78.0.1/32 and PersistentKeepalive 25.
- [x] 2c. Idempotentes sudo-freies Vorbereitungs-/Installationsskript unter `scripts/deployment/` erstellen, das die privilegierten Installationsschritte nur als exakte Befehle ausgibt oder nach Freigabe als root ausführt. Created scripts/deployment/r204-wireguard-aibuddy.sh with --check/--prepare/--sudo-commands; no sudo execution.
- [x] 2d. Konfiguration und Skript ohne Aktivierung prüfen: Dateirechte, Syntax, öffentliche Schlüssel, keine privaten Schlüssel in Logs/Skripten/Git. bash -n passed; --check and idempotent --prepare passed on aibuddy; target address not assigned and wg not installed yet.

### 3. nftables-Isolation vorbereiten
- [x] 3a. Repo-Isolation-Artefakte (`aibuddy-isolation.nft`, `-apply`, `.service`, README) mit gpu25-Live-Hashes abgleichen und die Abweichung aus R200-P0-2 dokumentieren. Compared: repo nft md5 ba4a7fc580aec12edf38a86246dc4f9b vs gpu25 live a6220ebc614c8e1990737217849bbd13; live lacks 8188 rules.
- [x] 3b. Canonical-Regeln für aibuddy festlegen: Schutz für TCP 8886, 5092 und 8188 nur über `aibuddy_backend` von `10.78.0.1`; Loopback erlaubt; kein Default-Deny; Backend-Ports auch gegen unautorisierten IPv6-Zugriff absichern; Regeln atomar anwenden und keine unbeteiligten Firewall-Regeln eingreifen; keine Änderungen an gpu25. Canonical ruleset uses repo version with 8188; inet family covers IPv6 via interface rule; atomic apply script only touches its own table.
- [x] 3c. Sudo-Installationsbefehle oder Skript für `/etc/aibuddy-isolation.nft`, `/usr/local/sbin/aibuddy-isolation-apply` und `/etc/systemd/system/aibuddy-isolation.service` erstellen; Aktivierung erst nach Freigabe. Created scripts/deployment/r204-isolation-aibuddy.sh with --check/--sudo-commands; no sudo execution.
- [x] 3d. Signatur-/Apply-Test vorbereiten, der Marker `/run/aibuddy-isolation.active`, Rule-Reihenfolge und exakte erwartete Regeln prüft, ohne SSH-Management zu beeinträchtigen. Prepared verification commands using the existing apply-script signature check; activation deferred until operator approval.

### 4. Flint-2-Peer vorbereiten und Rollback
- [x] 4a. Gesicherten Rollback-Stand für Flint 2 definieren: hostlokales Backup von `/etc/config/network` mit `0600` unter `/root/`, kein Git, keine Secret-Ausgabe. Backup created at /root/backups-r204-20261231/network mode 0600; sha256 matches live /etc/config/network.
- [x] 4b. UCI-Befehle für einen zusätzlichen `wireguard_aibuddy_backend`-Peer mit öffentlichem aibuddy-Key, `allowed_ips '10.78.0.11/32'` und `route_allowed_ips '1'` vorbereiten; bestehende Peers und Routen unverändert; Peer möglichst ohne vollständigen Netzwerkrestart hinzufügen. Prepared scripts/deployment/r204-flint2-peer.sh --apply; uses interface-specific ifup, not full network restart.
- [x] 4c. Rollback-Befehle dokumentieren: hinzugefügten Peer-Sektor entfernen, `uci commit network`, `ifup aibuddy_backend` bzw. gezielten Reload, Verifikation ohne Auswirkung auf gpu25. Prepared --rollback mode removing only the description-marked peer and re-running interface-specific ifup.
- [x] 4d. Betreiberfreigabe vor jeder Flint-2-Änderung einholen und die Freigabe im Bericht dokumentieren. Operator approved adding the peer; peer added with allowed_ips 10.78.0.11/32 and description aibuddy-r204. gpu25 peer re-handshook after interface reload and remains reachable.

### 5. Aktivierung nach Freigabe
- [x] 5a. Auf `aibuddy` zuerst Isolation-Artefakte aktivieren und Marker/Regeln verifizieren; `nft list table inet aibuddy_isolation` darf keine secrets enthalten; Netzwerkisolation vor WireGuard-Aktivierung. Done after fixing the counter normalization bug; unit active, marker set, signature passed, no secrets in rules.
- [x] 5b. Auf `aibuddy` anschließend `wg-quick@aibuddy_backend` mit `10.78.0.11/24` aktivieren und boot-persistent enabled einrichten; SSH-Managementzugang unverändert lassen. Active+enabled; SSH preserved.
- [x] 5c. Auf `Flint 2` nach Freigabe zusätzlichen Peer aktivieren und `wg show aibuddy_backend` Handshake, Ping `10.78.0.1` von aibuddy sowie Ping `10.78.0.11` vom Hub prüfen. Peer active; handshake established after adding firewall src_ip 192.168.0.103; both pings 0% loss.
- [x] 5d. gpu25-Unversehrtheit verifizieren: bestehender Peer/Handshake unverändert, keine Gateway-Routen geändert, öffentliche Produktionsketten nicht beeinflusst. gpu25 peer 10.78.0.10/32 still handshaked and pingable; no route changes.
- [x] 5e. Bidirektionale autorisierte Erreichbarkeit und Firewall-Signaturtest dokumentieren; Firewall-Denial nicht allein anhand nicht erreichbarer, ohnehin gestoppter Dienste beurteilen, sondern Regeln und Counter verifizieren. Bidirectional ping ok; TCP-8886 non-backend drop counter incremented on foreign SYN (rules+counters, not stopped services).

### 6. Persistenz und Reboot
- [x] 6a. `wg-quick@aibuddy_backend` und `aibuddy-isolation.service` als enabled prüfen; Reboot-Persistenz-Konfiguration dokumentieren. Both enabled; documented in r204 report.
- [x] 6b. Echten Reboot-Test von `aibuddy` nur nach separater Betreiberfreigabe und Wartungsfenster ausführen; danach wg, Isolation, SSH und gewell-Service prüfen. Operator approved; rebooted 2026-12-31 15:13; after boot wg-quick+isolation active/enabled, marker present, handshake re-established, bidirectional ping ok, gewell user service active, gpu25 intact.

### 7. Dokumentation und Commit
- [x] 7a. `docs/deployment/r204-wireguard-isolation.md` erstellen mit Inventur, Entscheidungen, secretfreien Konfigurationen, Testergebnissen, Rollback-Verfahren und offenen Punkten. Report complete with sections 1-10.
- [ ] 7b. Secret-, Whitespace- und Language-Scan ausführen; relevante secretfreie Änderungen im `develop`-Branch committen; keinen Push.
- [ ] 7c. Kompakten Abschlussbericht mit Commit-Hash, Dokumentationspfaden, Testergebnissen und offenen Punkten liefern.

## Notes
- Keine Gateway-Routen auf aibuddy umstellen.
- Keine Änderungen oder Restarts auf gpu25.
- Keine Installation weiterer Inferenzdienste.
- Keine Secrets oder privaten Schlüssel in Logs, Berichten, Skripten oder Git.
- Keine Wiederverwendung des WireGuard-Schlüssels von gpu25.
- `10.78.0.11` ist laut `docs/deployment/staging.md` reserviert, muss aber live als frei bestätigt werden.
- Privilegierte Schritte werden vom Betreiber ausgeführt; der Assistent bereitet vor und prüft read-only.
- Ein echter Reboot-Test erfolgt nur nach separater Freigabe.

# TODO R205 - Inference-Adapter und Syslog-Receiver auf aibuddy

Ziel: die vollständige LLM-Backend-Funktionalität auf `aibuddy` herstellen und
unabhängig von gpu25 validieren. Referenzen: R200-R204, insbesondere
`docs/deployment/r203-migration-status.md` und
`docs/deployment/r204-wireguard-isolation.md`.

Einschränkungen: keine Änderungen/Restarts auf gpu25, keine produktiven
Gateway-Routen, keine Uberspace-Änderungen, kein produktiver Cutover,
administrative Eingriffe nur nach Betreiberfreigabe, keine Secrets in Logs,
Berichten oder Git.

## 1. Read-only Abgleich gpu25 <-> develop

- [x] 1a. `gpu25` Adapter-Live-Zustand read-only erfassen: Unit-ExecStart/Flags,
  App-Verzeichnis, Config-Pfade, Hash von `inference_adapter.py` und Unit;
  keine Secret-Inhalte ausgeben. Captured: ExecStart 10.78.0.10:8886 -> upstream 127.0.0.1:8889, trusted 10.78.0.1, secret 0600.
- [x] 1b. Abgleich mit `develop` (`adapter/inference_adapter.py`,
  `adapter/deploy/ai-buddy-adapter.service`): Divergenzen dokumentieren
  (gpu25 nutzt 10.78.0.10, aibuddy-Ziel 10.78.0.11). inference_adapter.py and kv_budget.py md5-identical to develop; only divergence is the bind address (10.78.0.10 vs 10.78.0.11).

## 2. Adapter auf aibuddy reproduzierbar installieren

- [x] 2a. Adapter-Code aus gepinntem `develop`-Commit nach `aibuddy` übernehmen
  (App-Verzeichnis unter `/home/holu`), sudo-frei, idempotent. Code runs from the pinned repo checkout ~/src/ai-buddy-repo/adapter (md5-identical to develop).
- [x] 2b. Angepasstes User-Unit für aibuddy erstellen: `--listen-host
  10.78.0.11`, `--upstream-host 127.0.0.1 --upstream-port 8889` (lokales
  gewell), `--trusted-gateway 10.78.0.1`, Startgate auf `10.78.0.11/24` +
  Isolation-Marker, `WantedBy=default.target`, lingering nutzen. Unit created and enabled; listening 10.78.0.11:8886.
- [x] 2c. Gateway-Secret-Datei für aibuddy erzeugen (0600, nur auf aibuddy,
  niemals in Git); für autorisierte Tests wird ein temporärer 0600-Kopie auf dem
  Hub verwendet und danach entfernt. Secret at ~/r205-secrets/gateway-auth.txt 0600; hub temp copy removed after tests.
- [x] 2d. User-Unit aktivieren und starten (boot-persistent); Service-Status und
  Journal prüfen. active+enabled, journal shows listening on 10.78.0.11:8886.

## 3. Syslog-Receiver (R110) auf aibuddy

- [x] 3a. Receiver-Code und Unit nach `aibuddy` übernehmen;
  `AIBUDDY_SYSLOG_HOST=10.78.0.11`, Port 5514, Logrotation via
  `AIBUDDY_SYSLOG_MAX_BYTES`/`_BACKUPS`, Log unter `~/logs` mit 0600. Unit with UMask=0077; log 0600.
- [x] 3b. User-Unit aktivieren und starten (boot-persistent). active+enabled, bound 10.78.0.11:5514 UDP.
- [x] 3c. Syslog-Firewall-Bedarf prüfen: UDP 5514 ist nicht in der R204-
  Isolation; Receiver bindet nur an 10.78.0.11 und allowlistet 10.78.0.1/
  127.0.0.1. Optionalen Isolation-Zusatz (UDP-5514-Drop) nur nach
  Betreiberfreigabe vorschlagen, nicht anwenden. Reviewed: 5514 not in isolation; receiver binds backend addr + allowlist, so exposure limited; optional UDP-5514 drop rule proposed but NOT applied (needs approval).

## 4. Validierung

- [x] 4a. Model Discovery (`/llm/v1/models`) erfolgreich. GET /v1/models from hub -> 200, 1 model.
- [x] 4b. Chat-Completions, Streaming, Tool-Calls und Fehlerbehandlung testen. chat 200, stream 200 SSE, tool 200, invalid-json 400.
- [x] 4c. Zwei parallele Requests funktionieren. parallel [200,200].
- [x] 4d. Adapter über WireGuard unter `10.78.0.11:8886` vom Hub erreichbar;
  unautorisierter Zugriff (ohne Secret) bleibt blockiert (401). Hub reachable 200; unauth 401; missing privilege 403.
- [x] 4e. Syslog-Empfang mit synthetischen Testmeldungen und Logrotation
  validieren. Synthetic gateway line persisted, non-gateway filtered; live rotation test produced .log/.1/.2 with BACKUPS=2.
- [x] 4f. Bestehende Adapter-Regressionstests ausführen
  (`test_inference_adapter.py`, `test_kv_budget.py`,
  `test_syslog_receiver.py`) und Bestand prüfen. 227 adapter/kv tests OK + 8 syslog tests OK.

## 5. Skripte, Doku, Commit

- [x] 5a. Idempotentes Installationsskript
  `scripts/deployment/r205-adapter-syslog.sh` (sudo-frei, --check/--apply). Created; --check/--verify pass on aibuddy.
- [x] 5b. Bericht `docs/deployment/r205-adapter-syslog.md` (secretfrei) mit
  Abgleich, Installation, Tests, Rollback und offenen Punkten. Report written.
- [ ] 5c. Secret-/Whitespace-/Language-Scan, relevante Änderungen auf `develop`
  committen, kein Push.

# TODO R206 - Parakeet ASR Cold Rebuild auf aibuddy

Ziel: den bestehenden Speech-to-Text-Dienst reproduzierbar und unabhängig von
gpu25 auf aibuddy bereitstellen. Referenzen: R200-R205, insbesondere
`docs/deployment/r203-migration-status.md`.

Einschränkungen: bestehende Implementierung/Modellversion übernehmen (keine
funktionale Erweiterung), keine Änderungen/Restarts auf gpu25, keine
produktiven Gateway-Routen/Uberspace, kein Cutover, administrative Eingriffe
nur nach Betreiberfreigabe, keine Secrets in Logs/Berichten/Git.

## 1. Read-only Inventur gpu25 (abgeschlossen)

- [x] 1a. Modell/Version: `Buttermilk03/parakeet-primeline-onnx`, HF-Revision
  `2e2f9169c7030984cf0e9e35c0a68eadfac376e4`, Default-Modell
  `parakeet-primeline-de`.
- [x] 1b. Engine/Abhängigkeiten: onnx-asr (onnxruntime CPU), Python 3.14-Venv
  `~/venvs/parakeet`, gepinnte `asr/requirements.txt`; Code identisch zum Repo
  `asr/` (md5).
- [x] 1c. CPU/GPU: `PARAKEET_USE_GPU=false`, `ORT_INTRA_THREADS=6` (CPU-only,
  kein VRAM-Bedarf).
- [x] 1d. Unit/Parameter: `scripts/parakeet.service` (User-Unit), Workdir
  `parakeet-tdt-0.6b-v3-fastapi-openai`, ExecStart `venvs/parakeet/bin/python
  server.py`, Listener `0.0.0.0:5092`.
- [x] 1e. API: OpenAI-kompatibel `POST /v1/audio/transcriptions` (+`/health`,
  `/healthz`, `/v1/audio/transcriptions/batch`).

## 2. Reproduzierbare Umgebung auf aibuddy

- [x] 2a. Separates Venv `~/venvs/parakeet` aus gepinntem `asr/requirements.txt`
  erstellen (Python 3.14, sudo-frei); Abhängigkeiten installieren und Versionen
  dokumentieren. Venv built: onnx-asr 0.12.0, onnxruntime 1.32.0, fastapi 0.170.8,
  numpy 2.6.0, audioop-lts 0.3.1, uvicorn 0.58.0.
- [x] 2b. Parakeet-Code aus Repo-`asr/` (md5-identisch zu gpu25) nach aibuddy
  übernehmen; idempotent, sudo-frei. Runs from pinned repo checkout asr/ (md5-identical to gpu25).
- [x] 2c. Modell `parakeet-primeline-onnx` bei gepinnter Revision laden
  (`hf download`), Größe/SHA dokumentieren; kein Modell-Update. Downloaded rev
  2e2f9169c7030984cf0e9e35c0a68eadfac376e4 (3.3G) to ~/parakeet/models; no update.

## 3. Dienst und Startgate

- [x] 3a. Angepasstes User-Unit: `PARAKEET_HOST=10.78.0.11`, `PARAKEET_PORT=
  5092`, `USE_GPU=false`, `DEFAULT_MODEL=parakeet-primeline-de`, `MODELS_DIR`,
  ORT-Threads für aibuddy (8 Threads/4 Kerne) wählen und dokumentieren. Unit with
  ORT_INTRA_THREADS=4 (headroom for gewell), documented as tunable.
- [x] 3b. Fail-closed-Startgate analog zum Inference-Adapter: warten auf
  `10.78.0.11/24` + Isolation-Marker; `WantedBy=default.target`, lingering. Gate added, unit verify clean.
- [x] 3c. Unit aktivieren und starten (boot-persistent); Status/Journal prüfen. active+enabled; listening 10.78.0.11:5092; model loaded.

## 4. Validierung

- [x] 4a. API-Kompatibilität: `/health` und `/v1/audio/transcriptions` mit
  deutscher und englischer Testaufnahme. /health ok; DE and EN espeak test audio
  transcribed correctly via OpenAI-compatible /v1/audio/transcriptions.
- [x] 4b. Anbindung über WireGuard-Hub (`10.78.0.11:5092`) funktionieren. Hub /health 200.
- [x] 4c. Unautorisierter Netzwerkzugriff blockiert (Isolation 5092 nur
  aibuddy_backend von 10.78.0.1). Service binds only 10.78.0.11; LAN attempt to
  :5092 dropped by isolation (iifname!=aibuddy_backend counter 5).
- [x] 4d. Latenz, RAM, CPU und VRAM-Bedarf dokumentieren (VRAM erwartet 0,
  CPU-only). Warm transcription ~0.20s for ~5s audio; RSS ~1.7G; idle CPU ~3.5%;
  VRAM 0 (not in nvidia-smi compute apps; gewell holds 22.9G).
- [x] 4e. Gleichzeitiger Betrieb mit Gewell ohne Fehler/Ressourcenengpässe. Parallel gewell chat 200 + parakeet 200; RAM ~11.9G used, 35G available; both units active.
- [x] 4f. Bootpersistenz konfigurieren (enabled + lingering). enabled; lingering active from R201.

## 5. Skript, Doku, Commit

- [x] 5a. Idempotentes Installationsskript
  `scripts/deployment/r206-parakeet.sh` (sudo-frei, --check/--apply/--start). Created; --check/--verify pass on aibuddy.
- [x] 5b. Bericht `docs/deployment/r206-parakeet-cold-rebuild.md` (secretfrei). Report written.
- [x] 5c. Secret-/Whitespace-/Language-Scan, relevante Änderungen auf develop
  committen, kein Push. Committed fa9b46b (secretfrei, kein Push).

# TODO R207 — Cutover Readiness, Integration und Rollback

> **Ziel:** Die vollständige Produktionsmigration von gpu25 auf aibuddy
> vorbereiten, **ohne** produktiven Traffic umzuleiten. Keine produktive
> Gateway-Umschaltung, keine Änderungen/Restarts auf gpu25, keine Stilllegung
> bestehender WireGuard-Peers. Firewall-/Router-Änderungen und Reboots nur nach
> Betreiberfreigabe.
>
> **Inventierte Live-Base (`/etc/ai-buddy-gateway/config-prod.json`, Flint 2):**
> `/llm`→10.78.0.10:8886, `/llm/v1/models`→10.78.0.10:8886 (discovery),
> `/asr`→10.78.0.10:5092, `/images`→10.78.0.10:8188; Pools `llm-prod`,
> `stt-prod`, `models-prod`; `trusted_proxies` 10.77.0.1/32; `keys-prod.json`
> 10 Einträge. Secrets in `gateway-auth-prod.txt` (nicht ausgeben).

## 1. Gateway-Konfiguration (vorbereiten, NICHT aktivieren)

- [x] 1a. Bestehende produktive Gateway-Konfiguration auf Flint 2 inventarisieren
  (read-only; Secrets nicht ausgeben). Live `config-prod.json` oben erfasst.
- [x] 1b. Neue Konfiguration `config-prod-aibuddy.json` vorbereiten: LLM und
  Model Discovery → `10.78.0.11:8886`, ASR → `10.78.0.11:5092`; Authentifizierung
  (`upstream_secret_file`), Privileges, Resource Pools, KV-Budgetierung und Rate
  Limits unverändert übernehmen. Created docs/deployment/r207/config-prod-aibuddy.json.
- [x] 1c. Image-Route gesondert behandeln: `/images` bleibt auf gpu25
  (`10.78.0.10:8188`, Teveration) bis zur Entscheidung; verbleibende
  gpu25-Abhängigkeit dokumentieren. /images unchanged (operator decision).
- [x] 1d. Syslog-Ziel `10.78.0.11:5514/UDP` klären (Gateway-Feld vs. Router-Log-
  Forward) und in die neue Konfiguration einarbeiten, falls das Schema es trägt.
  Finding: gateway schema has NO syslog field (DisallowUnknownFields rejects it;
  LoggingConfig only level/requests/client_ip). Target is the router log forward;
  carried in task 3a as an approval-gated Flint 2 change, not in the gateway config.
- [x] 1e. Konfigurationsdiff gegen `config-prod.json` und Syntax-/Schema-
  Validierung erstellen. Neue Konfiguration NICHT produktiv aktivieren. Diff =
  three upstream changes only; JSON valid + schema field check ok; NOT activated.

## 2. Uberspace

- [x] 2a. Produktions- und Staging-Konfiguration auf direkte gpu25-Abhängigkeiten
  überprüfen (`hyoai-config.json`, `keys.json`, wireproxy, Legacy-Proxy/HyoAI).
  No direct gpu25 dependency: hyoai-config baseUrl is relative `/llm`; prod/staging
  proxies forward via wireproxy (AllowedIPs 10.77.0.2/32 -> Flint 2 gateway), not
  to gpu25. Legacy-Proxy/HyoAI on gpu25 is the retired chain, unreferenced.
- [x] 2b. Notwendige Änderungen vorbereiten (falls vorhanden); keine Änderung ohne
  Freigabe. Bestehende wireproxy-Tunnels (18888/18889) als Rollback-Pfad
  dokumentieren. No Uberspace change required; the cutover is the Flint 2 gateway
  route switch only. wireproxy tunnels 18888/18889 remain as the stable web layer
  and rollback path.

## 3. Netzwerk und Integration

- [x] 3a. UDP 5514 in die Backend-Isolation aufnehmen (nur autorisierter Hub
  10.78.0.1 + Loopback); **Betreiberfreigabe vor Firewall-Änderung**. Applied to
  aibuddy (operator approved); UDP drop verified by counter (1 packet dropped).
- [x] 3b. Alle neuen Backend-Dienste (gewell, adapter, parakeet, syslog) gemeinsam
  testen. All four active+enabled; listeners correct; gewell/parakeet healthy;
  adapter enforces trust (401 local, 200 from hub); syslog filters non-allowed
  sources. Combined backend test passes.
- [x] 3c. Falls möglich, isolierter Gateway-Test mit neuer Konfiguration auf einem
  Nicht-Produktions-Port, ohne produktive Routen zu beeinflussen. Isolated instance
  on 127.0.0.1:9200 with new config: listening routes=4 keys=10, 401 no-key on
  /llm/v1/models and /asr; stopped+cleaned; prod untouched.
- [x] 3d. Vollständigen Reboot-Test von aibuddy **nach separater Freigabe**;
  danach WireGuard, Isolation, Gewell, Adapter, Parakeet und Syslog prüfen.
  Rebooted (operator approved): all units active+enabled, isolation marker set,
  WG bidirectional (ping 2/2, hub->parakeet 200), UDP-5514 rules persisted,
  gewell/parakeet healthy, adapter trust enforced. PASS.

## 4. Backup und Rollback

- [x] 4a. Offene Backup-Findings aus R200 und R203 abarbeiten (z. B. C1/C2/C5,
  diphda wireproxy-Backup, VM-Backup-Job). Inventarisiert: gpu25/Flint2/diphda
  2026-12-20-Archive vorhanden; diphda wireproxy-Backup-Drift + wg.key 664-Rechte
  (Finding); pve-prod SSH verweigert (kein VM-Backup-Zugriff); C2 (Isolation-
  Versionierung) durch R204 erledigt.
- [ ] 4b. VM-Backup von aibuddy vorbereiten und **nach Freigabe** durchführen.
  BLOCKED: pve-prod (192.168.0.158) SSH verweigert (publickey,password); vzdump
  muss vom Betreiber auf pve-prod ausgefuehrt werden. Kommando vorbereitet.
- [x] 4c. WireGuard-Schlüssel und wireproxy-Konfiguration ausschließlich geschützt
  sichern (hostlokal, 0700/0600, niemals Git). aibuddy WG-Key seit R204 in
  ~/r204-wireguard (0700/0600); diphda wireproxy-Backup vorhanden. Finding:
  diphda wg.key hat 664 (zu offen) — Betreiber-Hinweis.
- [x] 4d. Reproduzierbarkeit der Modellbestände anhand gepinnter Revisionen und
  Manifesten prüfen (gewell r202-manifest, parakeet pinned revision). PASS:
  gewell r202-manifest.json vorhanden (revisionen+sha); parakeet pinned rev
  2e2f9169… in R206-Report dokumentiert.
- [x] 4e. Tatsächliche Funktionsfähigkeit der bisherigen gpu25-Produktionskette als
  Rollback-Ziel verifizieren (read-only; keine gpu25-Änderung). BEFUND: gpu25
  gewell :8889 ist DOWN (kein Listener); nur strata :8890 laeuft. Die gpu25-LLM-
  Strecke (adapter -> gewell :8889) ist aktuell NICHT funktionsfaehig. Rollback-Ziel
  fuer LLM degradiert; ein echter Rollback wuerde gpu25-gewell-Neustart erfordern
  (Freigabe + gpu25-Aenderung, derzeit verboten).
- [x] 4f. Exakte Cutover- und Rollback-Befehle einschließlich Healthchecks
  vorbereiten. In docs/deployment/r207-cutover-readiness.md Abschnitt 6 dokumentiert.

## 5. Abschluss

- [x] 5a. Entscheidung bezüglich der bisherigen Bildgenerierung/Teveration
  vorbereiten (empfohlen: gpu25-Route bis Entscheidung bestehen lassen).
  Empfehlung in Bericht 5.1: /images bleibt auf gpu25 bis Entscheidung.
- [x] 5b. Go/No-Go-Checkliste für R208 erstellen. 8-Punkte-Checkliste in Bericht
  5.2; R208 ist No-Go solange Punkte 3-8 offen.
- [x] 5c. Readiness-Status mit PASS/FAIL/BLOCKED dokumentieren. PASS fuer
  Vorbereitung; R208 produktiver Wechsel No-Go (Punkte 3-8 offen).
- [ ] 5d. Relevante secretfreie Änderungen auf develop committen; kein Push.

# TODO R207a — Cutover-Blocker auflösen

> **Referenz:** R207, Commit a56c6f1. Keine produktive Umschaltung. Ergebnisse
> dokumentieren und auf develop committen, kein Push. Freigabepflichtige Schritte
> (Firewall/Router-Änderung, gpu25-Restart, Schlüsselrotation, perms-Korrektur)
> erst nach Betreiberfreigabe.

## 1. VM-Backup aibuddy auf pve-prod

- [x] 1a. pve-prod-Zugang klären (SSH `pi@192.168.0.158` verweigert derzeit);
  aibuddy-VMID auf pve-prod ermitteln. SSH verweigert; VMID-Ermittlung beim
  Betreiber (qm list / Web-UI).
- [x] 1b. Erforderliche `vzdump`-Befehle/Schritte für die manuelle Durchführung
  durch den Betreiber vorbereiten und dokumentieren (Storage-Ziel, Komprimierung,
  Retention). Keine automatische Ausführung. vzdump-Kommandos in Bericht 1
dokumentiert; Ausführung beim Betreiber.

## 2. gpu25-LLM-Backend

- [x] 2a. Funktionsfähigkeit des bisherigen LLM-Backends read-only prüfen
  (gewell-Unit disabled+inactive; Binary + Modelle präsent). bestaetigt: unit
  disabled+inactive, Binary+Modellepraesent, :8889 down, :8890 strata laeuft.
- [x] 2b. Wiederherstellungsmöglichkeiten dokumentieren (Unit starten/enable nach
  Freigabe). **Keine Restarts ohne Freigabe.** `systemctl --user enable --now
  gewell.service` in Bericht 2 dokumentiert; kein Restart ausgefuehrt.

## 3. Image-Route

- [x] 3a. `/images` vorläufig unverändert auf gpu25 belassen; Bildgenerierung als
  separate Migration dokumentieren und NICHT als Blocker für LLM-/ASR-Cutover
  behandeln. /images bleibt gpu25:8188; separates Migration, kein Blocker.

## 4. diphda WireGuard-Key-Berechtigungen

- [x] 4a. Verzeichnisrechte und ACLs prüfen (`~/etc/wireproxy` 775, `wg.key` 664
  mit ACL `other::r--`). bestaetigt; zusaetzlich wireproxy.conf* Backups 664 mit
  PrivateKey.
- [x] 4b. Korrektur auf 0600 (und Verzeichnis verschärfen) **nach Freigabe**.
  wg.key 0600 + ACL entfernt, Verzeichnis 0750, alle wireproxy.conf* 0600.
- [x] 4c. Bei möglicher vorheriger Offenlegung Schlüsselrotation gesondert
  bewerten und dem Betreiber vorlegen. wg.key seit 10.12 weltlesbar -> als
  kompromittiert behandeln; Rotation als separater freigabepflichtiger Task
  empfohlen, nicht ausgefuehrt.

## 5. Flint-2-Router-Log-Forwarding (Syslog-Receiver)

- [x] 5a. Aktuellen Zustand dokumentieren: `system.@system[0].log_ip=10.78.0.10`,
  `log_port=5514`, `log_protocol=udp` (Syslog geht aktuell zu gpu25). bestaetigt.
- [x] 5b. Wechsel auf `log_ip=10.78.0.11` (aibuddy) vorbereiten inkl. Rollback
  (`log_ip=10.78.0.10`) und R110-End-to-End-Test. **Anwenden erst nach Freigabe**
  (prod-relevante Log-Umleitung). Betreiber waehlte "auf aibuddy umstellen":
  log_ip=10.78.0.11 applied, R110-E2E-Test bestanden (router->aibuddy
  persistiert), Rollback dokumentiert.

## 6. Secret-Prüfung

- [x] 6a. Committete Gateway-Konfigurationen und Live-Snapshots
  (`docs/deployment/r207/*.json`) auf Secrets prüfen, ohne sensible Werte
  auszugeben. Secret-Muster-Scan sauber; Configs tragen nur Routen/Pools/keys_file.

## 7. Abschluss

- [x] 7a. Go/No-Go-Checkliste aktualisieren und verbleibende Betreiberentscheidungen
  explizit vorlegen. 11-Punkte-Checkliste + 5 Betreiberentscheidungen in Bericht 7/8.
- [x] 7b. Secretfreier Commit auf develop, kein Push. Committed (siehe Commit-Hash
  im Abschlussbericht).

# TODO R207b — WireGuard-Schlüsselrotation (diphda)

> **Ziel:** Den potenziell kompromittierten WireGuard-Private-Key auf Uberspace
> (diphda) kontrolliert ersetzen. Ausschließlich den diphda-Key rotieren; keine
> API-Keys/Adapter-Secrets, keine gpu25/aibuddy-Peers, keine produktiven
> Gateway-Routen. Keine Secrets in Logs/Berichten/Git. **Produktive Umschaltung
> erst nach Betreiberfreigabe.**
>
> **Ist-Zustand (read-only):** diphda `wireproxy.conf` hat einen Inline-
> PrivateKey (Address 10.77.0.1/32, ListenPort 45600), Peer = Flint-2-Hub
> (nZHB1ou…, AllowedIPs 10.77.0.2/32), Tunnels 18888→8888 / 18889→9100.
> wireproxy läuft unter supervisord (`supervisorctl restart wireproxy`).
> `wg.pub` = aktueller Flint-2-Peer[0] (u/+0qK5RtfKx…, allowed_ips 10.77.0.1/32).

## 1. Vorbereitung

- [x] 1a. Neues WireGuard-Schlüsselpaar auf diphda erzeugen (X25519), Dateirechte
  0600/Verzeichnis 0750; privaten Schlüssel niemals ausgeben. Erzeug (lokal,
  cryptography), privater Key per ssh-Pipe nach diphda `r207b-staging/new_private.key`
  (0600), lokales Temp geloescht.
- [x] 1b. Neues Public Key notieren (für Flint-2-Peer-Update); Alt-Key referenzieren.
  Neu: VnJcS2p0qAqnkUTHDiYv6rqqFOIA+oqFGPrc4nz56no=; Alt: u/+0qK5RtfKx… (= wg.pub).
- [x] 1c. Flint-2-Änderung vorbereiten: `network.@wireguard_uberspace[0].public_key`
  auf neuen Key (uci set + commit + `wg sync`/ifup), inkl. Rollback auf Alt-Key.
  Kommandos in Bericht R207b Abschnitt 3 dokumentiert.
- [x] 1d. diphda-Änderung vorbereiten: Inline-PrivateKey in `wireproxy.conf` +
  `wg.key`/`wg.pub` ersetzen, `supervisorctl restart wireproxy`, inkl. Rollback.
  Kommandos in Bericht R207b Abschnitt 3 dokumentiert.
- [x] 1e. Rollback-Plan mit minimaler Unterbrechung dokumentieren (Reihenfolge +
  Zeitfenster). In Bericht R207b Abschnitt 3/4 dokumentiert.

## 2. Freigabe und Durchführung

- [x] 2a. Betreiberfreigabe vor der produktiven Umschaltung einholen. Operator
  approved cutover.
- [x] 2b. Rotation ausführen (diphda-Key-Tausch + wireproxy-Restart, dann Flint-2-
  Peer-Update + wg sync) mit möglichst kurzer Unterbrechung. Executed: diphda
  inline key + wg.key/wg.pub swapped, wireproxy restarted, Flint-2 peer[0] pubkey
  updated + ifup uberspace.

## 3. Verifikation nach der Rotation

- [x] 3a. WireGuard-Handshake (Flint-2 `wg show uberspace`: endpoint/handshake/transfer).
  Handshake with new key VnJcS2p0… : latest handshake 6s, transfer 2.98/2.85 KiB.
- [x] 3b. wireproxy-Restart/Status (supervisorctl RUNNING, Tunnels 18888/18889).
  wireproxy RUNNING (pid 20143); tunnel 18888 functional (gateway 401 via tunnel).
- [x] 3c. Gateway-Erreichbarkeit + Authentifizierung (10.77.0.2:8888/9100, 401/200).
  Gateway via tunnel returns 401 without key (auth enforced).
- [x] 3d. Externe API-Erreichbarkeit (`https://ai.kombrink.page/` 200, `/llm/v1/models`).
  https://ai.kombrink.page/ returns 200 after rotation.

## 4. Bereinigung und Abschluss

- [x] 4a. Alte private Schlüssel und Config-Backups sicher behandeln und nach
  erfolgreicher Abnahme entfernen (hostlokal, verschrottet; keine Secrets in Git).
  Shredded pre-r207b/.bak/.pre-15b/.pre-keyrotation backups + removed staging;
  only new key remains (wg.key 0600, wireproxy.conf 0600).
- [x] 4b. Go/No-Go für R208 aktualisieren. Bericht R207b Abschnitt 7 aktualisiert
  (Rotation produktiv ausgeführt = PASS).
- [x] 4c. Ergebnis dokumentieren und auf develop committen, kein Push. Committed
  (siehe Commit-Hash im Abschlussbericht).

# TODO R208 — Produktiver LLM-/ASR-Cutover auf aibuddy

> **Ziel:** aibuddy übernimmt den produktiven LLM- und ASR-Betrieb von gpu25.
> **Einschränkungen:** keine API-Key-Rotation, keine weiteren WireGuard-Änderungen,
> keine Änderung an Rate-Limits/Resource-Pools, keine Stilllegung von gpu25, keine
> Image-Migration. **Cutover und Reboots nur nach expliziter Betreiberfreigabe.**
>
> **Preflight (read-only, bestanden):** aibuddy gewell/adapter/parakeet/syslog +
> wg-quick/isolation aktiv+enabled, Isolation-Marker gesetzt, 8 Drop-Regeln.
> R207-Kandidat `docs/deployment/r207/config-prod-aibuddy.json` hat die Zi-routes
> (/llm, /llm/v1/models → 10.78.0.11:8886, /asr → 10.78.0.11:5092, /images →
> 10.78.0.10:8188). Live-Prod-Config zeigt aktuell alle Upstreams auf gpu25.
> **Rollback-Fähigkeit:** gpu25-gewell ist inactive/disabled (Port 8889 tot), aber
> Binary+Modelle präsent — Rollback auf gpu25-LLM nur nach Neustart von gpu25-gewell
> (Betreiberfreigabe) möglich.

## 1. Preflight

- [x] 1a. R207/R207b und Live-Zustand abgeglichen; aibuddy-Dienste geprüft.
- [x] 1b. gpu25-Rollback-Fähigkeit bewertet (gewell down; Neustart nur mit Freigabe).
- [x] 1c. Aktuelle Gateway-Konfiguration gesichert/bewertet (Backup + Rollback-Pfad).

## 2. Cutover (nach expliziter Betreiberfreigabe)

- [x] 2a. Laufende Requests auslaufen lassen (kurze Wartezeit). LLM-Strecke war
  bereits down (ai.kombrink.page/llm), keine aktiven LLM-Requests zu schützen.
- [x] 2b. `config-prod.json` als `.pre-r208-<ts>` sichern (0640 root:nogroup).
  Backup `config-prod.json.pre-r208-20261231-181253`.
- [x] 2c. R207-Kandidat als `config-prod.json` aktivieren (0640 root:nogroup),
  `/llm`+/`llm/v1/models`→10.78.0.11:8886, `/asr`→10.78.0.11:5092, `/images` bleibt
  gpu25:8188. Drop-in verifiziert (nur 3 Upstreams differieren; Pools/limits identisch).
- [x] 2d. Gateway kontrolliert aktivieren: `/etc/init.d/ai-buddy-gateway-prod restart`
  (kein Hot-Reload), Healthcheck. Restart ok.

## 3. Produktive Validierung

- [x] 3a. Externe Erreichbarkeit über Uberspace (`ai.kombrink.page` 200, `/llm/v1/models`).
  root 200; `/llm/v1/models` 401 ohne Key (Auth erzwungen).
- [x] 3b. Model Discovery, Chat, Streaming, Tool-Calls, parallele Requests.
  Vom Hub gegen den aibuddy-Adapter: models/chat/stream/tool/parallel alle 200.
- [x] 3c. Deutsche + englische Audiotranskription über `/asr`.
  de.wav/en.wav korrekt transkribiert; Monitor `/asr` 200 durchs Gateway.
- [x] 3d. Authentifizierung + Privilege Enforcement (401/403).
  401 ohne Key; Secret-Mismatch gefunden und behoben (siehe 3g).
- [x] 3e. R110-Request-ID-Korrelation + Syslog-Persistenz auf aibuddy.
  Gateway-Syslog wird nach aibuddy geforwarded und persistiert (request_id je Request).
- [x] 3f. BeaverNet-Erfolgsquote, TTFT, p95, 429/5xx, Ressourcenauslastung beobachten.
  Canary 30 min stabil: Prod-200 steigt, keine 429, 5xx konvergieren auf 0, Dienste
  aktiv; siehe Bericht Abschnitt 5.
- [x] 3g. Canary-Auffälligkeit behoben: Prod-Gateway signierte `/llm` mit
  `gateway-auth-prod.txt`, der aibuddy-Adapter erwartete das R205-Secret → 401.
  Prod-Secret sicher (0600) auf aibuddy gesynct, Adapter-Unit umgestellt, Neustart;
  Monitor `/llm/v1/models` 401 → 200.

## 4. Abschluss

- [x] 4a. Canary-Phase ≥ 30 Minuten Beobachtung. 30 min (17:21–17:46 UTC) stabil,
  keine 429, 5xx auf 0, Dienste aktiv.
- [x] 4b. Bei Auffälligkeiten anhand tatsächlicher Rollback-Fähigkeit reagieren
  (nicht blind auf funktionsunfähigen gpu25-Upstream zurückschalten). Auffälligkeit
  (Secret-Mismatch 401) per Secret-Sync behoben, kein blindes Rollback.
- [x] 4c. Dokumentation `docs/deployment/r208-production-cutover.md`. Erstellt.
- [x] 4d. TODO.md aktualisieren und secretfrei auf develop committen, kein Push.
  Committed (siehe Commit-Hash im Abschlussbericht).

# TODO R209 — Teveration-Migration auf aibuddy

> **Ziel:** Letzte produktive Backend-Abhängigkeit von gpu25 (/images) beseitigen,
> ohne LLM-/ASR-Performance wesentlich zu beeinträchtigen.
> **Einschränkungen:** keine API-Key-Rotation, keine Änderungen an LLM-/ASR-Routen,
> keine Rate-Limit-Änderungen, keine Stilllegung von gpu25, keine WireGuard-Änderungen.
> R210 (ai-dev-Anbindung) bleibt separater Auftrag. **Cutover/Reboot nur nach Freigabe.**
>
> **Inventur (read-only):** gpu25 `teveration-serve.service` (User) ExecStart
> `t2/teveration serve --model dl/Teveration-2.gguf --cpu --threads 6 --host
> 10.78.0.10 --port 8188`, Nice=10, active+enabled, lauscht 10.78.0.10:8188.
> Engine = vorbaute Binary (`t2/teveration` + `libteveration.so`, linux-x64-cpu,
> Dec 6). Modelle `Teveration-1-balanced.gguf` (2 786 772 032 B) +
> `Teveration-2.gguf` (1 828 939 744 B). Quelle: GitHub
> `DmitrofNETDev/Teveration-2` (Releases linux-x64-cpu 2.0.0) + HF
> `DmitrofNET/Teveration-2`. Repo hat nur Bench-Skripte + Benchmark-Doku.
> API: `POST /v1/images/generations`, `/v1/images/edits` (b64_json) + A1111 txt2img.
> **Befund:** Serve-Prozess ist eine Binary — ein Python-Venv ist für den Betrieb
> nicht erforderlich (nur fürs Python-Binding: NumPy+Pillow).

## 1. Inventur

- [x] 1a. gpu25-Deployment read-only inventarisiert (Unit, Binary, Modelle, Parameter,
  API-Vertrag, Startparameter).
- [x] 1b. Repo-Abgleich: nur Bench-Skripte + `docs/benchmarks/teveration-cpu-20261223.md`;
  Engine/Modell nicht versioniert (Prebuilt-Download).

## 2. Cold-Rebuild auf aibuddy

- [x] 2a. Engine-Quelle festlegen: Prebuilt-Release `teveration-2.0.0-linux-x64-cpu.zip`
  (GitHub `DmitrofNETDev/Teveration-2` v2.0.0); Betreiberentscheidung: Prebuilt.
- [x] 2b. Modell `Teveration-2.gguf` von HF `DmitrofNET/Teveration-2` bei Revision
  `27870733589995971673070eb0490a3c03f9be74` geladen; Bytegröße 1 828 939 744 verifiziert
  (SIZE_OK). sha256-Präfix Modell 09cc4aab…, Engine-zip 44ffb27c….
- [x] 2c. Installation unter `~/teveration` (engine/ + models/), Reproduzierbarkeit
  dokumentiert.
- [x] 2d. Bootpersistente User-Unit `teveration-serve.service`: `--cpu --threads 4
  --host 10.78.0.11 --port 8188`, `Nice=19`, `CPUWeight=1`, `IOSchedulingClass=idle`,
  `IOWeight=1`, **kein** CPUQuota, Restart=always. aktiv+enabled, lauscht 10.78.0.11:8188.
- [x] 2e. Fail-closed Startgate analog Parakeet (wartet auf exakt `10.78.0.11/24` auf
  `aibuddy_backend` + Marker `/run/aibuddy-isolation.active`).

## 3. Ressourcenpriorisierung

- [x] 3a. Effektive Priorisierung + cgroup-Controller verifiziert: `cpu.weight=1`
  (Slice 100), `cpu.max=max` (kein Quota), nice=19, IO-Scheduling idle.
- [x] 3b. RAM-Verbrauch ~2 GB bei 33 GB frei — Reserven für Gewell + Parakeet
  ausreichend.
- [x] 3c. GPU-Nutzung ausgeschlossen (`--cpu`; nvidia-smi zeigt nur gewell, keine
  Teveration-VRAM).

## 4. Validierung

- [x] 4a. Bildgenerierung + API-Kompatibilität (`/v1/images/generations`, `/edits`):
  b64_json 787 KB PNG, OpenAI-Images-API ok.
- [x] 4b. Generierungsdauer ~25 s (512px, 4 Threads, niedrige Priorität), RAM ~2 GB.
- [x] 4c. Parakeet-Latenz 0.21→0.29 s (+0.08 s) unter paralleler Teveration-Last;
  Gewell-TTFT unverändert (Prefix-Cache); Prod-Pools 24×200, keine 5xx.
- [x] 4d. Isolation: Teveration bindet nur 10.78.0.11 (WG); LAN-Zugriff blockiert
  (rc=000); 8188-Drop-Regeln deployed.
- [ ] 4e. Bootpersistenz prüfen; echter Reboot nur nach separater Freigabe.
  enabled+linger gesetzt; Reboot ausstehend (Freigabe).
- [x] 4f. Produktiven Betrieb + BeaverNet-Erfolgsquote überwacht: Prod-Pools healthy
  während der Tests (keine 5xx auf models-prod/stt-prod).

## 5. Produktiver Cutover (nach Freigabe)

- [x] 5a. Gateway-Konfiguration sichern.
  Backup `config-prod.json.pre-r209-20261231-191330` (0640 root:nogroup).
- [x] 5b. Ausschließlich `/images` auf `10.78.0.11:8188` umstellen.
  `/images`-upstream gpu25:8188 → aibuddy:8188; übrige Routen unverändert.
- [x] 5c. Externe Bildgenerierung über Uberspace testen.
  `/images` ohne Key 401 (Route verdrahtet); Teveration direkt vom Hub validiert
  (Bildgenerierung 200); Gateway→10.78.0.11:8188 erreichbar.
- [x] 5d. LLM-/ASR-Funktion + Gateway-Logs erneut prüfen.
  root 200, `/llm/v1/models` 401 ohne Key; Prod-Pools 13×200, keine 5xx.
- [x] 5e. Rollback auf gpu25-Image-Route sicherstellen (gpu25 Teveration ist aktiv →
  Rollback funktionsfähig). Backup `.pre-r209-*` + gpu25:8188 als Rollback-Ziel.

## 6. Dokumentation und Commit

- [x] 6a. `scripts/deployment/r209-teveration.sh` (sudo-frei, idempotent; --check/--apply/--start/--verify).
- [x] 6b. `docs/deployment/r209-teveration-cold-rebuild.md`.
- [x] 6c. TODO.md + Migrationsstatus aktualisieren.
- [x] 6d. Secretfrei auf develop committen, kein Push. Committed (siehe Abschlussbericht).

---

# R210 — Wiederherstellung der ai-dev-Anbindung (getrennte Dev-Instanz)

<!-- pi-language: de -->
**Ziel:** `ai-dev.kombrink.page` als zweite, klar von `ai.kombrink.page` getrennte
Entwicklungsinstanz (HyoAI-Backend diphda, Go-Gateway Flint 2, Python-Inferenz-Adapter),
die dasselbe productive gewell auf aibuddy **teilt** (keine zweite gewell-Instanz), aber
eigene Gateways/Keys/Rate-Limits hat. Läuft vollständig auf `pve-prod` (aibuddy-VM),
ohne zweiten Host.

**Freigegeben:** Grundsatzfreigabe erteilt; Anpassungen: Dev-Adapter auf aibuddy
(eigenes Deployment-Verzeichnis, eigene Unit, eigenes Secret, Port 8887); R204-Isolation
gezielt um TCP 8887 ausschließlich für den Flint-2-Hub erweitert (kein Spoke-to-Spoke);
Dev-Routen `/asr` und `/images` auf die bereits migrierten aibuddy-Dienste umstellen
(keine Duplikate auf gpu25); vorhandenen WireGuard-Tunnel + Portweiterleitungen
wiederverwenden; Dev-Gateway zunächst max. 1 gleichzeitiger LLM-Request; KV-Budget-/
Queueing-/Gewell-Slot-Verhalten beider Adapter prüfen (Prod darf nicht unverhältnismäßig
beeinträchtigt werden); Nachweis dass Dev-Deploy/-Neustarts keine Prod-Komponenten
neu starten; keine API-Key-Rotation; **explizite Betreiberfreigabe vor Firewall- und
Gateway-Änderungen.**

## 1. Read-only-Inventur und Verifikation

- [x] 1a. ai-dev-Kette kartiert: diphda-Staging-Backend `:8887` (`serve-staging.py
  --llm-upstream 127.0.0.1:18889`) → wireproxy `18889 → 10.77.0.2:9100` → Flint2-
  **Dev**-Gateway `config.json :9100` (Pools llm/models/stt-staging) → gpu25.
- [x] 1b. Prod-Trennung bestätigt: Prod nutzt diphda `:8888`/Tunnel `18888`/Flint2-
  **Prod**-Gateway `config-prod.json :8888` → aibuddy `10.78.0.11`. Dev und Prod sind
  über getrennte diphda-Backends, wireproxy-Tunnels und Flint2-Gateway-Instanzen getrennt.
- [x] 1c. Befund: gpu25-gewell-Modell entfernt (`~/models/gewell` leer), gpu25-gewell-
  Unit disabled; gpu25 hat qwen4/glimmer + strata `:8890`. Ai-dev-/llm-Strecke via
  gpu25-Adapter→gewell ist damit tot; /asr (Parakeet) + /images (Teveration) auf gpu25
  laufen.
- [x] 1d. Hub-and-Spoke-Constraint bestätigt: gpu25 (`10.78.0.10`) kann aibuddy
  (`10.78.0.11`) nicht direkt erreichen (AllowedIPs auf Hub begrenzt). Deshalb Dev-
  Adapter auf aibuddy (nicht gpu25), wo gewell lokal ist.
- [x] 1e. Vorhandene Dev-Ports/Keys/Routen verifiziert: diphda-Staging-Backend
  `--llm-upstream 127.0.0.1:18889` (→ Dev-Gateway `:9100`); Flint2 `config.json` lauscht
  `10.77.0.2:9100`, `keys_file keys-staging.json` (11 llm-user-Keys), `trusted_proxies
  10.77.0.1/32`; Pools llm-staging (max_concurrent 1, rpm 60), stt-staging (1, rpm 30),
  models-staging (2, rpm 60); `/llm`+`/llm/v1/models` signieren mit `gateway-auth.txt`
  (Dev-Secret, 0640 root:nogroup, getrennt vom Prod-Secret `gateway-auth-prod.txt`);
  `/asr`+/`images` ohne Secret. Vorhandene Tunnel/Port-Weiterleitungen wiederverwendbar.

## 2. Dev-Adapter-Instanz auf aibuddy (aibuddy-lokal, keine Firewall/Gateway)

- [x] 2a. Separates Deployment-Verzeichnis `~/ai-buddy-dev-adapter/` (inference_adapter.py
  + kv_budget.py aus dem Repo), eigenes Secret `~/r210-dev-secrets/gateway-auth-dev.txt`
  (0700/0600, Kopie des Flint2-Dev-Gateway-Secrets `gateway-auth.txt`, sha-Verifizierung,
  nicht in Git).
- [x] 2b. Eigene User-Unit `ai-buddy-adapter-dev.service`: Listener `10.78.0.11:8887`,
  Upstream `127.0.0.1:8889` (geteiltes gewell), `--trusted-gateway 10.78.0.1`, gleiches
  fail-closed Gate, `MemoryMax=512M`, `Restart=always`, boot-persistent.
- [x] 2c. Dev-Adapter aktiv + enabled, lauscht `10.78.0.11:8887` (Upstream gewell,
  secret-auth=on, max-connections=8).

## 3. Isolation um TCP 8887 erweitern (FEUERWALL-ÄNDERUNG — Freigabe vor Apply)

- [x] 3a. Kanonische `adapter/deploy/isolation/aibuddy-isolation.nft` um TCP-8887-Drop
  -Regeln erweitert (nur Hub `10.78.0.1` via `aibuddy_backend`, kein Spoke-to-Spoke);
  `aibuddy-isolation-apply`-Signatur + `scripts/test_isolation_deploy.py` angepasst;
  43 Tests grün, Apply-Syntax + ASCII ok.
- [ ] 3b. **Betreiberfreigabe** einholen, dann Apply auf aibuddy + Signatur-Test +
  Counter-Nachweis (8887 von außen gedroppt, Hub durchgelassen).

## 4. Flint2-Dev-Gateway-Routen (GATEWAY-ÄNDERUNG — Freigabe vor Apply)

- [x] 4a. Dev-Gateway-Kandidat `docs/deployment/r210/config-dev-aibuddy.json` erstellt:
  `/llm`+`/llm/v1/models` → aibuddy-Dev-Adapter `10.78.0.11:8887`; `/asr` → aibuddy-
  Parakeet `10.78.0.11:5092`; `/images` → aibuddy-Teveration `10.78.0.11:8188`. Pools
  unverändert (`llm-staging max_concurrent=1` = max. 1 gleichzeitiger LLM-Request),
  Keys/Secrets/trusted_proxies unverändert, secretfrei. Prod-Gateway `:8888` unberührt.
- [ ] 4b. **Betreiberfreigabe** einholen, dann Apply + `ai-buddy-gateway` (Dev-Instanz)
  neustarten (Prod-Gateway-Instanz NICHT neustarten) + Healthcheck.

## 5. Validierung

- [x] 5a. ai-dev extern: root 200, `/llm/v1/models` 401 ohne Key (erreichbar + Auth);
  Dev-LLM-Strecke vom Hub validiert (Dev-Adapter `:8887` mit Dev-Secret: models 200,
  chat 200); `/asr`+`/images` routen auf die validierten aibuddy-Dienste (Parakeet/
  Teveration, wie Prod).
- [x] 5b. Parallele Prod+Dev-Last auf geteiltem gewell: prod_chat 200 (0.185 s),
  dev_chat 200 (0.24 s) — Prod nicht unverhältnismäßig beeinträchtigt. Dev per
  Gateway-Pool `llm-staging max_concurrent=1` begrenzt (≤1 von gewells 2 Batch-Slots),
  Prod behält Kapazität; Adapter-Budget beider `cap margin 1024`, geteilter KV-Cache
  von gewell.
- [x] 5c. Nachweis: Dev-Gateway-Neustart (pid 29393→25562) ließ Prod-Gateway (pid 2437)
  laufen + bediente einen 200er; Dev-Adapter ist separate Unit/Prozess — Dev-Deploy/
  -Neustarts berühren keine Prod-Komponente.
- [x] 5d. Prod unverändert + funktionsfähig: `ai.kombrink.page` root 200, Prod-Chat 200,
  Prod-Routen unverändert (`/llm`→`:8886`, `/asr`→`:5092`, `/images`→`:8188`).
- [ ] 5e. Reboot-Persistenz: alle Dev-Units enabled + linger=yes; echter Reboot nur
  nach separater Freigabe (ausstehend).

## 6. Dokumentation und Commit

- [ ] 6a. `docs/deployment/r210-dev-connectivity.md` (secretfrei).
- [ ] 6b. Secretfrei auf develop committen, kein Push.

## R211 — Closeout: Bereinigung + gpu25-Entkopplung + Reboot-Test

- [x] 1. Bereinigung freigegeben (A/B/C/E/F) und ausgeführt.
  - [x] 1a. gpu25: ehemalige Prod-Units entfernt (adapter/syslog/hyoai-proxy/parakeet/
    teveration), Prod-Secret gelöscht, `wg-quick@aibuddy_backend` deaktiviert +
    Config entfernt, Isolation entfernt.
  - [x] 1b. gpu25 dev/Benchmark unangetastet: gewell/qwen4/strata (deaktiviert),
    strata-Daten (~264 GB), `~/models` (~94 GB).
  - [x] 1c. Flint 2: gpu25-Peer (`10.78.0.10`) aus `aibuddy_backend` entfernt (laufend
    + uci, kein Reload, kein Endpoint-Churn); deutlich überholte alte Config-Backups
    entfernt; Rollback-/Key-Backups erhalten.
  - [x] 1d. diphda: `wireproxy-guard.sh` entfernt; Restore-Backups erhalten.
  - [x] 1e. aibuddy: unbenutztes `r205-secrets/gateway-auth.txt` + Test-Artefakte
    entfernt; benötigte Secrets/Key-Backup/Dienstdaten erhalten.
- [x] 2. gpu25-Entkopplung nachgewiesen (Test approximiert): Prod-/Dev-Gateway-Configs
  haben 0 gpu25-Verweise, Upstreams nur aibuddy; physikalischer off-Test wegen
  Agent-/strata-Host nicht durchführbar.
- [x] 3. Reboot-Test aibuddy bestanden (2026-12-31 20:36): alle 6 User-Units
  active+enabled, wg-quick+Isolation+Marker, Listener, Hub-Handshake, extern
  Prod/Dev 200/401, Syslog, Prod-LLM-Kette 200.
- [x] 4. VM-Backup (vzdump auf pve-prod): abgeschlossen und durch Betreiber
  bestätigt.
- [x] 5. Dokumentation + Commit: `docs/deployment/r211-closeout.md`, secretfrei auf
  develop, kein Push.

## R212 — Bildgenerierung PROD: Tool-Policy-Fix (JS-Injection diphda)

- [x] 1. Read-only-Inventur: Teveration (aibuddy:8188) aktiv, Gateway-Route
  `/images` korrekt, nur 2 `/images`-Aufrufe in der Log-Historie (beide 200).
- [x] 2. Modell-Tool-Calling verifiziert (Adapter-Test vom Hub:
  `finish_reason: tool_calls`, `generate_image` korrekt aufgerufen).
- [x] 3. Root Cause: `generate_image` nicht in `uiDefaults.tools.policies`
  geseedet -> Frontend-Default `defaultPolicy: "ask"` (Freigabe pro Aufruf).
- [x] 4. Fix auf diphda: `"image/generate_image": "allow"` in
  `~/ai-buddy-prod/hyoai-config.json` (Backup `pre-r212-20270101-015532`),
  mtime-Reload ohne Neustart; Injection serviert den Eintrag.
- [x] 5. Verifikation: LLM `/v1/models` 200, ASR `/health` healthy, alle
  6 User-Units active; Secrets nach Test entfernt.
- [x] 6. Dokumentation: `docs/deployment/r212-image-generation-tool-policy.md`;
  verbleibende Einschränkungen (früher Link vor Store, Staging-Lücke)
  dokumentiert.

## R213 — Frontend-Nachzügler auf main + Autoscroll wiederhergestellt

- [x] 1. Befund: Retry-Link `c1ad57f` nur auf develop, diphda-Build ohne
  Retry-Delays; Autoscroll-Patch `config/patches/ai-buddy-autoscroll.patch`
  vorhanden, aber nicht im Build angewendet.
- [x] 2. `main` per Fast-Forward auf `develop` (`a4f738b`, 84 Commits);
  Subtree-/Upstream-Workflow unverändert.
- [x] 3. Autoscroll-Patch eingespielt, `npm test` 956/956, tsc/eslint OK,
  `npm run build`; Arbeitsbaum danach bereinigt.
- [x] 4. Deploy nach diphda `~/ai-buddy-prod/hyoai/` (Backup
  `hyoai.pre-r213-20270101-113024.tar.gz`); Retry-Array und `autoScroll`
  in Live-Chunks verifiziert, Seite HTTP 200.
- [x] 5. Dokumentation: `docs/deployment/r213-frontend-main-autoscroll-restore.md`.

## R214 — Bildgenerierung: Shimmer statt Fallback-Link

- [x] 1. Befund: Off-by-one in `BlockedImage` — `attempt=3` fiel vorzeitig
  in den Link zurück, obwohl die Datei gespeichert war (Log-Nachweis).
- [x] 2. Fix: `PendingImage` mit Shimmer-Pill, Backoff
  [3000, 5000, 10000, 20000, 30000] ms, 20 Versuche; CSS + i18n
  `imagePending` (de/en/fr).
- [x] 3. Tests 956/956, tsc/eslint OK, Build verifiziert; Deploy PROD
  und Staging mit Backups `hyoai.pre-r214-*.tar.gz`, beide HTTP 200.
- [x] 4. Dokumentation: `docs/deployment/r214-image-pending-shimmer.md`.

## R215 — Bereinigung der Migrations-Reste

- [x] 1. Inventur (read-only) auf aibuddy, Flint 2 und diphda;
  laufende Basalt/Qwen4-Instanz als Nicht-Rest erkannt.
- [x] 2. Löschung nach Betreiberentscheidung: aibuddy A1–A3,
  Flint 2 B1/B2, diphda B3–B5; Live-Dateien und Services
  nach jedem Schritt verifiziert.
- [x] 3. Offener Rest: `firewall.allow_backend_wg.src_ip` enthält
  noch 192.168.0.37 (Config-Änderung, eigene Freigabe nötig).
- [x] 4. Dokumentation: `docs/deployment/r215-cleanup.md`.
