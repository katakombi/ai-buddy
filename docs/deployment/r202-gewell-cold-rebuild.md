<!-- pi-language: de -->
# R202 — Gewell Cold Rebuild auf `aibuddy`

**Stand:** 2026-12-31<br>
**Ziel:** produktive Gewell-Engine als `holu` auf der neuen VM `aibuddy` (`holu@192.168.0.103`) vollständig aus versionierten Quellen reproduzieren.<br>
**Bezug:** `docs/deployment/r200-cold-rebuild-readiness-audit.md`, `docs/deployment/r201-administrative-bootstrap.md`, `docs/handoff/HANDOFF.md`, `engine/`, `proxy/start-gewell.sh`, `scripts/gewell.service`.<br>
**Modus:** ausschließlich User-Space als `holu`; kein `sudo` vom Agenten, keine Abhängigkeit von `gpu25`, keine Treiber-/Kernel-/`gpu_unlock`-Änderungen, keine Router-/Gateway-/WireGuard-Änderungen, kein produktiver Cutover, kein Reboot und keine automatischen Commits/Pushes.

**Gesamtstatus: PASS.** Alle R202-Abnahmekriterien sind erfüllt. Die Installation und die Service-/Funktions-/Benchmark-Tests wurden ohne `sudo` durchgeführt; das Installationsskript wurde zusätzlich zweimal mit `--apply` validiert (`RC=0`). Die bereits dokumentierten, vom Operator akzeptierten R201-Hardwarewarnungen sind keine neuen R202-Fehler.

## 0. Scope und Schutzregeln

R202 umfasst nur die Gewell-Engine, ihre Modelle, Build-Abhängigkeiten, Startkonfiguration, User-systemd-Service und Tests. Nicht Teil dieses Auftrags waren:

- Gewell-Build oder Modell-Downloads außerhalb der pinned Quellen;
- WireGuard-/nftables-Migration, Adapter-Deployment, ASR/Bildgenerierung;
- Produktions-Cutover oder Entzug von sudo-Rechten;
- alternative Inference-Engines;
- globale Python-Installationen, Treiberupdates, Kernel- oder `gpu_unlock`-Änderungen;
- Änderungen an Proxmox, Router, Gateway, Uberspace oder produktiven Netzwerkpfaden.

Es wurden keine Secrets in Repository, Logs oder diesen Bericht übernommen. Modelldateien, API-Keys und private Schlüssel wurden nicht ausgegeben.

## 1. Verifizierter Zielzustand

| Bereich | Verifizierter Zustand |
|---|---|
| Host | `aibuddy`, Ubuntu 26.04.1 LTS, Kernel `7.0.0-56-generic`, KVM-Gast |
| Benutzer | `holu`, Home `/home/holu`, `Linger=yes` |
| CPU/RAM | Gast 8 vCPUs; Operator bestätigt 4 physische Cores mit HyperThreading (4C/8T); 45 GiB RAM, 8 GiB Swap-Datei, Swap ungenutzt |
| GPU | NVIDIA GeForce RTX 3090, SM 8.6, 24.576 MiB VRAM, UUID `GPU-63529033-7099-9d81-3fb9-0d02046d78a8` |
| Treiber | NVIDIA 580.196.11, unverändert |
| GPU-Betrieb | `power.limit=250.00 W`, `persistence_mode=Enabled`; keine Powerlimit-Änderung durch R202 |
| Storage | LVM-Root 98 GiB; nach der Installation waren bei der finalen Inventur etwa 40 GiB frei |
| Service | `gewell.service` active und enabled; Loopback `127.0.0.1:8889` |

## 2. Versionierte Quellen und Quellergänzung

| Komponente | Gepinnter Stand |
|---|---|
| AI-Buddy-Repository | `https://github.com/katakombi/ai-buddy`, Branch `develop`, Commit `e1f2af658c49950fcd9c036def67613f3cd9867b` |
| Engine-Import | Commit `5192b8ca6743ce95daa9d61010341be1d9dca542` |
| Upstream-Ergänzung | `https://github.com/leDissolution/gewell`, Commit `305b28caf7c54c0161c7f5730de3c0f43e32081f` |
| `engine/CMakeLists.txt` | SHA256 `679cf8f1c154f2ee164ce39470f2cd75adc011314f4f5b9b4c33e3036da04350` |
| XGrammar-Patch | SHA256 `0275a1ddeb8392825681d0fe6aa5e0e8e876d2fd37a4199b865fdbec2277b5da` |
| Binary | `/home/holu/build/gewell/gewell`, 107.688.296 Bytes, `gewell 0.3.0`, SHA256 `2fabc3057c90121ff81f4f509ba7f4d245b3f48cf6abd79f2b5ed22de2d7a170` |

Das Repository-`engine/`-Baum war durch die Root-`.gitignore`-Regel `models/` unvollständig. Der Operator wählte die exakte Upstream-Ergänzung `305b28c...`; vorhandene Repository-Dateien blieben unverändert, fehlende Dateien wurden nur aus diesem Commit ergänzt. Es gab kein stillschweigendes Update auf einen neueren Upstream-Stand. Die hybride Quelle liegt unter `/home/holu/src/gewell`; der gepinnte Upstream-Checkout liegt unter `/home/holu/src/gewell-upstream-305b28c`.

## 3. Toolchain und User-Space-Abhängigkeiten

| Komponente | Version / Pfad |
|---|---|
| CUDA Compiler | `/usr/local/cuda-13.5/bin/nvcc`, Release 13.5, V13.5.79; Toolkit-Paket `cuda-toolkit-13-5` 13.5.1-1 |
| GCC/G++ | 15.2.0 |
| CMake | 4.2.3 |
| Ninja | 1.13.2 |
| Python | 3.14.4; venv `/home/holu/venvs/gewell`; pip/ensurepip 25.1.1 |
| cuDNN | `nvidia-cudnn-cu13==9.29.0.40` |
| cuBLAS | `nvidia-cublas==13.5.1.27` |
| NVRTC | `nvidia-cuda-nvrtc==13.5.79` |
| Hugging Face CLI | `huggingface_hub==2.9.0`, `hf-xet==1.8.2` |
| Vollständige Freeze-Datei | `/home/holu/venvs/gewell/requirements-freeze.txt` |

Die CUDA-13.5-Installation wurde vom Operator mit dem Installer `/home/holu/install-cuda-13-5.sh` mit Root-Rechten ausgeführt. Der Agent hat keine Paketinstallation und kein `sudo` ausgeführt. Treiber, Kernel und `gpu_unlock` blieben unverändert. `pip check` meldet nach beiden Apply-Läufen: `No broken requirements found.`.

## 4. Build

Die korrekte Configure-Form verwendet die versionierten Target-Properties; ein globales `CMAKE_CUDA_ARCHITECTURES`-Flag ist nicht erforderlich:

```bash
cmake -S /home/holu/src/gewell -B /home/holu/build/gewell -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CUDA_COMPILER=/usr/local/cuda-13.5/bin/nvcc \
  -DCMAKE_CUDA_HOST_COMPILER=/usr/bin/g++ \
  -DCUDNN_ROOT=/home/holu/venvs/gewell/lib/python3.14/site-packages/nvidia/cudnn \
  -DGEWELL_ENABLE_CUDA=ON -DBUILD_TESTING=OFF -DGEWELL_BUILD_DIAGNOSTICS=OFF
cmake --build /home/holu/build/gewell --target gewell --parallel 4
```

Die Target-Properties erzeugen `120a-real` für SM120-spezifische Ziele und `80;86-real;89-real;90;120a-real` für die Dual-Arch-Ziele. Der Build lief in 144 Schritten durch; es waren nur Compiler-Warnungen vorhanden. Ein nativer SM86-Test wurde als `holu` ohne `sudo` kompiliert und ausgeführt (`value=42`); temporäre Testartefakte wurden entfernt.

## 5. Modelle, Revisionen und Prüfsummen

Lokales Manifest: `/home/holu/models/gewell/r202-manifest.json`. Es enthält Quellen, Revisionen, Dateigrößen und Datei-SHA256-Werte. Es wurden keine doppelten globalen Gewichts-Caches erzeugt.

### 5.1 G32-Bundle

Repository `LeDissolution/Gemma-4-31B-it-Gewell_G32`, Revision `20e3cbde5656556cdc36a9506a7e64abc145df6a`:

| Datei | Bytes | SHA256 |
|---|---:|---|
| `weights.gwt` | 20.231.729.152 | `13e0887b0cb692634d9950355c3457d218b12b038b1ea6962a6b16b919a2fd14` |
| `manifest.json` | 2.018 | `e3043b3128781dfeb4bfb75405a69241a6d0d0161fc521a8ea84c33a00022e2a` |
| `tokenizer.json` | 32.169.626 | `cc8d3a0ce36466ccc1278bf987df5f71db1719b9ca6b4118264f45cb627bfe0f` |
| `vision.safetensors` | 603.492.576 | `2ddc22dd8050f9d0e1e6635a4b18b97270661faa693ee7bb45d8435ad8347042` |

### 5.2 W8-Assistant

Repository `LeDissolution/Gemma-4-31B-it-assistant-Gewell_W8`, Revision `853a605c0cf4bc4cef1711b439cced9920be4704`:

| Datei | Bytes | SHA256 |
|---|---:|---|
| `model.safetensors` | 482.084.088 | `2edb017a8e63448058ba2abae81f80579a0940fed8f31f2fdf1e646789493226` |
| `tokenizer.json` | 32.169.440 | `75a6583c1a418e2bbd79c60d95d28e0f5bf549ad3f2990b5bdb5238c6c2bf70c` |
| `config.json` | 2.316 | `d09487c1083a334a97545f204dd41ab1a40b0438bdead19558f0e1357e26d66a` |
| `generation_config.json` | 307 | `8e58004dc0e2407b63410b190bb8470efbdcfeb71533f1770e09c20abe193a6f` |
| `tokenizer_config.json` | 822 | `089594a3924fcfd4cb1c596a7906fbf476193519e5198f780912eed02b177e42` |
| `README.md` | 1.015 | `865a80727eeb8a010542d0afb2ecb56507197ed46156fad22c2a51cb51465a27` |
| `.gitattributes` | 1.570 | `34448b82c17d60fec9b65b1f093c115ddbaadc04beb1b0140b6bfed2e012a930` |

Verifikation:

```bash
/home/holu/build/gewell/gewell inspect /home/holu/models/gewell/gemma4-31b-g32/weights.gwt
/home/holu/build/gewell/gewell verify /home/holu/models/gewell/gemma4-31b-g32/weights.gwt
```

Ergebnis: Format `gemma4-31b-g32-v1`, 833 physische und logische Tensoren, vollständige Payload-Prüfung in 85,94 s, Payload-SHA256 `a3503349ddf9597444ab9d8a1bcef385d010a57bd76e679133f3768fcd6d960d` — **PASS**.

## 6. Engine-Konfiguration und User-systemd

Das versionierte `proxy/start-gewell.sh` wurde als Kopie nach `/home/holu/src/start-gewell.sh` übernommen. Nur zwei Patches wurden angewendet:

1. `GEWELL_BIN` kann ausdrücklich überschrieben werden.
2. `GEWELL_GPU_UUID` wählt den GPU-Index über `nvidia-smi`; eine nicht gefundene UUID beendet den Start mit einem Fehler.

Alle übrigen Sampling-, Modell-, API- und Supervisor-Verhalten bleiben unverändert. Die Unit `/home/holu/.config/systemd/user/gewell.service` enthält:

| Parameter | Wert |
|---|---|
| Modell | `gemma-4-31b-g32` |
| GPU | RTX 3090 per UUID; aktuell Index `0` |
| API-Bind | `127.0.0.1:8889` |
| GPU-KV | 3072 MiB |
| CPU-KV | 8192 MiB |
| Max Batch | 2 |
| MTP | Modus `mtp`, Tiefe 5 |
| CUDA | `/usr/local/cuda-13.5` |
| Bibliotheken | Venv-cuDNN und CUDA-13.5-lib64 ausdrücklich in der Unit |
| Neustart | `Restart=always`, `RestartSec=5` |

Start, Stop, Restart, Enable und `journalctl --user` wurden mit `SSH_CONNECTION`, `SSH_CLIENT` und `SSH_TTY` unset validiert. Der Service bleibt active und enabled; Linger ist aktiviert. Startlogs bestätigen `gpu=0 port=8889 kv=3072MiB batch=2 mtp=5`, 8-GiB-CPU-Cache und `Ready - http://127.0.0.1:8889`.

## 7. Funktionstests

| Test | Ergebnis |
|---|---|
| Modellinitialisierung | G32 und W8-Assistant geladen; GPU SM 8.6; Ready |
| HTTP-Health | `status=ok`, Modell `gemma-4-31b-g32` |
| OpenAI-Modellabfrage | `/v1/models` listet `gemma-4-31b-g32`, `owned_by=gewell` |
| Deutsch / Englisch | Beide Chat-Antworten mit `finish_reason=stop` |
| Streaming | SSE-Stream mit `data: [DONE]` und finaler Usage |
| Multi-Turn | Dialog mit `finish_reason=stop`; cached tokens werden gemeldet |
| MTP | `gewell:mtp_depth=5`; spekulativ emittierte Tokens stiegen von 73 auf 107 |
| Zwei parallele Anfragen | Beide erfolgreich, `finish_reason=stop` |
| Kontrollierter Restart | Start/Restart/Stop/erneuter Start erfolgreich; Port nach Stop frei |

Ausgaben: `/home/holu/logs/r202-functional/`. Es wurden keine OOM-, CUDA-, Xid- oder Prozessabbruch-Meldungen im Gewell-Journal gefunden.

## 8. Performance- und Stabilitätstests

### 8.1 Methodik und SpeicherBudget

Die v2-Benchmarks verwenden drei unterschiedliche Prompt-Präfixe, sodass Single- und parallele Requests keine Prefix-Cache-Kopplung haben. Alle Requests verwenden `max_tokens=32`, `temperature=0` und Streaming mit Usage. Prefill-Rate ist als `prompt_tokens / TTFT` und Decode-Rate als `completion_tokens / (total - TTFT)` geschätzt; dies sind HTTP-/Network-inclusive Schätzungen, keine offiziellen Kernel-Metriken.

Vor 32k wurde das SpeicherBudget geprüft: 32.032 Tokens (Prompt plus 32 Output) liegen unter der Full-Batch-Kapazität von 44.032 Tokens pro Request; Single-Kapazität sind 105.216 Tokens. Vorher waren 1.634 MiB VRAM frei, etwa 35,8 GiB RAM verfügbar und Swap ungenutzt. Erst danach wurde 32k ausgeführt.

### 8.2 Benchmark-Tabelle (v2)

| Context | Mode | Request | Prompt tokens | Completion tokens | TTFT s | Prefill tok/s | Decode tok/s | VRAM MiB | Peak temp C | Peak power W | RAM used GiB | Swap used GiB |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1024 | single | 1024-single | 1021 | 32 | 0.888 | 1149.21 | 78.17 | 22942 | 58.0 | 247.98 | 10.510 | 0.000 |
| 1024 | parallel | 1024-parallel-a | 1021 | 32 | 2.133 | 478.57 | 35.46 | 22942 | 62.0 | 249.84 | 10.580 | 0.000 |
| 1024 | parallel | 1024-parallel-b | 1025 | 32 | 2.135 | 480.08 | 28.41 | 22942 | 62.0 | 249.84 | 10.580 | 0.000 |
| 8192 | single | 8192-single | 8191 | 32 | 7.535 | 1087.00 | 48.46 | 22942 | 66.0 | 250.10 | 10.553 | 0.000 |
| 8192 | parallel | 8192-parallel-a | 8191 | 32 | 17.333 | 472.56 | 25.74 | 22942 | 67.0 | 250.20 | 10.460 | 0.000 |
| 8192 | parallel | 8192-parallel-b | 8190 | 32 | 17.408 | 470.47 | 25.74 | 22942 | 67.0 | 250.20 | 10.460 | 0.000 |
| 32768 | single | 32768-single | 32767 | 32 | 34.687 | 944.65 | 59.95 | 22942 | 68.0 | 250.06 | 10.677 | 0.000 |
| 32768 | parallel | 32768-parallel-a | 32767 | 32 | 79.846 | 410.38 | 20.88 | 22942 | 69.0 | 252.21 | 10.518 | 0.000 |
| 32768 | parallel | 32768-parallel-b | 32770 | 32 | 79.962 | 409.82 | 21.46 | 22942 | 69.0 | 252.21 | 10.518 | 0.000 |

Rohdaten: `/home/holu/logs/r202-bench/results-1k-8k-v2.json` und `results-32k-v2.json`. Die frühere Diagnose `results-1k-8k.json` bleibt erhalten, wird aber wegen Cache-Kopplung nicht für die Abschluss-Tabelle verwendet.

Die transienten Power-Draw-Spitzen von 250,20 W und 252,21 W sind Sampling-Beobachtungen; das konfigurierte Limit bleibt unverändert `250.00 W`, Persistence Mode `Enabled`. Es gab keine Swap-Nutzung, keine OOM-/CUDA-/Xid-Fehler und keine verwaisten Benchmark-Prozesse.

## 9. Idempotentes Installationsskript und geänderte Dateien

Neues Repository-Skript: `scripts/deployment/r202-gewell-user-space.sh`. Es unterstützt:

```bash
scripts/deployment/r202-gewell-user-space.sh --check
scripts/deployment/r202-gewell-user-space.sh --dry-run
scripts/deployment/r202-gewell-user-space.sh --apply
scripts/deployment/r202-gewell-user-space.sh --start-service
scripts/deployment/r202-gewell-user-space.sh --verify
```

Validierung auf `aibuddy`: `--check` und `--dry-run` PASS; `--apply` zweimal `RC=0`; `--start-service` PASS; `--verify` PASS mit korrektem Payload-SHA256. Das Skript startet bei `--apply` keinen Service und führt kein `sudo` aus.

Repository-Arbeitsbaum (uncommitted, keine Pushes):

- `TODO.md` — R202-Plan und Validierung aktualisiert;
- `docs/deployment/r202-gewell-cold-rebuild.md` — dieser Bericht;
- `scripts/deployment/r202-gewell-user-space.sh` — idempotentes User-Space-Installationsskript.

Dateien auf `aibuddy`:

- `/home/holu/src/gewell`, `/home/holu/src/gewell-upstream-305b28c`, `/home/holu/src/ai-buddy-repo`;
- `/home/holu/build/gewell`;
- `/home/holu/venvs/gewell` einschließlich Requirements und Freeze;
- `/home/holu/models/gewell` einschließlich `r202-manifest.json`;
- `/home/holu/src/start-gewell.sh`;
- `/home/holu/.config/systemd/user/gewell.service` und Enable-Symlink;
- `/home/holu/logs/r202-functional`, `/home/holu/logs/r202-bench`, `/home/holu/logs/r202-install`.

## 10. Einschränkungen und offene Punkte

- Der volle Cold Rebuild der übrigen AI-Buddy-Komponenten ist nicht Teil R202; keine produktive Freischaltung wurde durchgeführt.
- Die bereits dokumentierten R201-Warnungen (`gpu_unlock`-Signatur/`-114`, KHO, shpchp und `nvidia-powerd`) sind vom Operator vorerst als Altlasten akzeptiert; R202 verursachte keine neuen Hardwarefehler.
- Die Benchmark-Raten sind Schätzungen inklusive HTTP-/Network-Zeit, keine offiziellen Kernel-Metriken.
- Für einen frischen Rebuild werden sowohl das gepinnte AI-Buddy-Repository als auch der gepinnte gewell-Upstream-Commit benötigt, weil der Repository-Engine-Baum unvollständig ist.
- CUDA 13.5 wurde vom Operator installiert; der Agent hat keine Treiber-, Kernel- oder `gpu_unlock`-Änderung vorgenommen.

## 11. Abnahmekriterien

| Kriterium | Status | Nachweis |
|---|---|---|
| Build aus dokumentierten/versionierten Quellen | PASS | gepinnte Commits, Hashes, 144 Build-Schritte, SM86-Test |
| Vollständige verifizierte Modelle | PASS | Revisionen, Größen, Datei-Hashes, Payload-SHA256 |
| Funktionales MTP | PASS | Depth 5 und MTP-Metriken |
| Lokale API-Erreichbarkeit | PASS | Health, Modellliste, Chat auf `127.0.0.1:8889` |
| Zwei erfolgreiche parallele Requests | PASS | 1k, 8k und 32k |
| Keine OOM- oder CUDA-Fehler | PASS | Journal-Scan ohne Treffer |
| Persistenter User-Service | PASS | active/enabled, Linger, Start/Stop/Restart/Journal ohne SSH-Variablen |
| Ausreichender Storage- und RAM-Reserve | PASS | etwa 40 GiB frei; RAM verfügbar; Swap ungenutzt |
| Reproduzierbare Installation ohne `sudo` | PASS | `--apply` zweimal `RC=0`; `--start-service` und `--verify` PASS |
| Keine `gpu25`-Abhängigkeit | PASS | ausschließlich `aibuddy`-Pfade und Loopback |
| Dokumentation und geänderte Dateiliste | PASS | dieser Bericht und `TODO.md` |

**Gesamt: PASS.** Keine automatischen Commits oder Pushes wurden durchgeführt.
