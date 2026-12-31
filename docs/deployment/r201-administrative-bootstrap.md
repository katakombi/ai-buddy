# R201 — Administrative Bootstrap und Systemvalidierung

## 0. Scope und Schutzregeln

Ziel ist die neue Produktions-VM `aibuddy` (`holu@192.168.0.103`) für einen
reproduzierbaren AI-Buddy-Stack auf Basis von `develop`. Diese Aufgabe ist
ausschließlich ein administrativer Bootstrap und eine Validierung. Sie ist
**nicht** die Installation von gewell, Modell-Downloads, WireGuard-Migration,
nftables-Migration, Adapter-Deployment, ASR/Bildgenerierung, Produktions-Cutover
oder das Entfernen von sudo-Rechten.

Verbindlich:

- keine Änderungen an Proxmox, Router, Uberspace oder produktiven Netzwerkpfaden;
- keine Neuinstallation funktionierender Komponenten;
- keine Partitionierungsänderungen ohne Betreiberfreigabe;
- keine Secrets im Repository, in Logs oder in diesem Bericht;
- keine zusätzlichen unnötigen Abhängigkeiten;
- keine automatischen Commits oder Pushes;
- kein Reboot ohne ausdrückliche Betreiberfreigabe;
- keine Abhängigkeit von gpu25.

Das Skript `scripts/deployment/r201-administrative-bootstrap.sh` führt in
`--check` und `--dry-run` ausschließlich Read-only-Prüfungen aus. `--apply`
ändert nur Home-Verzeichnisse und die CUDA-Profil-Einträge als `holu`.
Privilegierte Kommandos werden nur ausgegeben und niemals vom Skript ausgeführt.

## 1. Verifizierter Ausgangszustand

| Bereich | Verifizierter Zustand |
|---|---|
| Host | `aibuddy`, Ubuntu 26.04.1 LTS, Kernel `7.0.0-56-generic`, KVM-Gast |
| Benutzer | `holu`, Home `/home/holu`, Mode `0750`, Owner `holu:holu` |
| CPU | Gast: 8 vCPUs; `lscpu` meldet 8 Cores/Socket und 1 Thread/Core als virtuelle Sicht. Operator bestätigt physisch 4 Cores mit HyperThreading (4C/8T); keine Ressourcenabweichung |
| RAM/Swap | 45 GiB RAM, 8 GiB Swap-Datei `/swap.img`; Swap war bei der Inventur unbenutzt |
| Storage | LVM-Root `ubuntu--vg/ubuntu--lv`, 98 GiB gesamt, 19 GiB belegt, 75 GiB frei, 20 % belegt; Inodes 2 % belegt |
| Disks | QEMU `sda` 128 GiB; `sda3` LVM2-Member 124,9 GiB; `/boot` 2 GiB, `/boot/efi` 1 GiB |
| LVM-Details | Durch den Operator verifiziert: PV `/dev/sda3` -> VG `ubuntu-vg` (LVM2), PSize `<124.95g`, PFree `<24.95g`; VG mit 1 PV/1 LV, VSize `<124.95g`, VFree `<24.95g`; LV `ubuntu-lv` 100.00g, Attribut `-wi-ao----`. Das Dateisystem `/` bleibt 98 GiB, 19 GiB belegt, 75 GiB frei. |
| GPU | NVIDIA GeForce RTX 3090, 24.576 MiB, UUID `GPU-63529033-7099-9d81-3fb9-0d02046d78a8` |
| Treiber | NVIDIA 580.196.11; DKMS `nvidia/580.196.11` für Kernel `7.0.0-56-generic` |
| gpu_unlock | DKMS `gpu-unlock/2.0.0` installiert; Bootparameter `gpu_unlock.targets=0000:01:00.0`; nach VM-Reboot `-114`/`-EALREADY` bei bereits unlocked GPU gemäß Operator-Beobachtung und Source; NVIDIA-Treiber lädt und `nvidia-smi` antwortet |
| Geräterechte | `/dev/nvidia*` Welt-Lesen/Schreiben; `/dev/dri` Root:Video oder Root:Render `0660`; `holu` ist in Video/Render; keine zusätzlichen pauschalen Rechte vergeben |
| CUDA | `/usr/local/cuda-13.1/bin/nvcc`, Release 13.1, V13.1.115; GCC/G++ 15.2.0 |
| Build-Tooling | CMake 4.2.3, Ninja 1.13.2, Make 4.4.1, patch 2.8, pkg-config 2.5.1 |
| Python | Python 3.14.4, `python3-venv` installiert, ensurepip 25.1.1; `python3-pip` nicht installiert |
| CUDA-Umgebung | `~/.profile` enthält bereits `CUDA_HOME=/usr/local/cuda-13.1` und den CUDA-`bin`-Pfad; `~/.bashrc` enthält den freigegebenen R201-Block; interaktive Non-Login-Shell verifiziert `CUDA_HOME` und `nvcc` |
| GPU-Betrieb nach Operator-Aktion | Powerlimit 250 W, Persistence Mode `Enabled`; `Linger=yes` |
| Root-Unit | `/etc/systemd/system/gpu-powerlimit.service` existiert, ist enabled und nach Reboot automatisch `active (exited)` mit `Result=success`; Powerlimit/Persistence nach Reboot verifiziert |

Bestehende Kernel-/Service-Befunde, die nicht durch R201 verursacht wurden:

- `gpu_unlock` aktueller Boot (21:19:49): out-of-tree module taints kernel;
  `module verification failed: signature and/or required key missing - tainting kernel`.
  Für PCI `0000:01:00.0` meldet `stage=gfw plm=0xffffffff ss0=0x88888888 ss1=0x8
  wpr2_hi=0x0`, danach `failure unlock_transaction_gfw:960 error=-114`,
  `stage=handoff ret=-114` und `unlock failed (-114)`. Der Source-Pfad
  `unlock_610.c:958-960` ist `-EALREADY` bei open PLM/already unlocked. Der
  vorherige Boot (19:53:38/39) hatte `plm=0xffffff8f`, `stage=handoff ret=0` und
  `unlocked`. Der Operator bestätigt, dass die GPU nach VM-Reboot unlocked bleibt;
  NVIDIA-Treiber und `nvidia-smi` funktionieren.
- KHO (21:19:49): `Failed to reserve lowmem scratch buffer` und
  `Failed to reserve scratch area, disabling kexec handover`; das betrifft den
  Kexec-Handover, nicht den GPU-Unlock.
- shpchp (21:19:49): `pci_hp_register failed with error -16` und
  `Slot initialization failed` an `0000:05:01.0`, `0000:05:02.0`, `0000:05:03.0`,
  `0000:05:04.0` und `0000:07:1c.0`; diese Slots sind nicht die GPU
  `0000:01:00.0`.
- `nvidia-powerd.service` (21:19:55): `ERROR! Running on an unsupported system
  (PCI device Id: 0x2204)`, danach DBus-Verbindung und `Quit successfully`;
  Unit ist `inactive/dead`, `Result=success`, `ExecMainStatus=0`.
- `nvidia-persistenced.service` ist `active/running`; das Log meldet das Gerät
  `0000:01:00.0` als registriert, Persistence Mode enabled und NUMA memory onlined.
  `nvidia-smi` bestätigt persistence `Enabled` und power limit `250.00 W`.
- Gezielter aktueller Boot-Check: `xid=0`, `vfio=0`, `hardware_error=0`; nur die
  NVRM-Modul-Lademeldung `580.196.11` ist vorhanden.

Nach den CUDA-Tests wurden keine neuen Xid-/NVRM-Fehler gefunden. Die oben
genannten bestehenden Warnungen sind vorerst vom Operator als akzeptierte
Altlasten angenommen und dokumentiert; keine R201-Reparatur oder Host-Änderung
wurde durchgeführt.

## 2. Durchgeführte Änderungen

| Aktion | Ergebnis |
|---|---|
| Read-only-Inventur | Abgeschlossen; keine vertraulichen Dateiinhalte ausgegeben |
| Paketinstallation | Keine; für die Gewell-Buildbasis waren keine fehlenden Systempakete vorhanden |
| CUDA-Profil | Bestehende `.profile`-Einträge bestätigt; keine unnötige Änderung vorgenommen |
| CUDA-bashrc | Freigegebener R201-Block in `~/.bashrc` ergänzt; interaktive Non-Login-Shell verifiziert `CUDA_HOME` und `nvcc` |
| SM86-Test | Als `holu` ohne sudo kompiliert und ausgeführt; Device Compute Capability 8.6; Build/Run Return Code 0 |
| BF16-Smoke-Test | Ebenfalls erfolgreich; durchschnittlicher Kernel-Durchlauf 4,536 µs; keine Bandbreitenangabe abgeleitet |
| Temporäre Testartefakte | Entfernt; keine `r201-*`-Verzeichnisse mehr unter `/tmp` |
| Operator-GPU-Kommandos | `nvidia-smi -pm 1`, `nvidia-smi -pl 250` und `loginctl enable-linger holu` durch den Operator ausgeführt |
| Root-Unit | Operator hat Unit angelegt und gestartet; nach Reboot automatisch enabled/active (exited), Result=success |
| Reboot-Validierung | Boot 2026-12-30 21:19:47; Unit startet automatisch; GPU 250 W/Enabled; `-EALREADY`-Verhalten nach Operator-Hinweis dokumentiert; PVE-Power-Cycle nicht durch R201 ausgeführt |
| User-systemd-Test | Ohne SSH-Sessionvariablen: Manager `running`; Start, Stop, Restart und Log/Journal erfolgreich; Testunit und Log entfernt |
| Storage-Schreibtest | Temporäre Datei in `/home/holu` erfolgreich geschrieben und entfernt; keine Partitionen angelegt |
| Home-Layout | Freigegebenes `--apply` hat `models`, `src`, `build`, `venvs` und `logs` als `holu:holu`, Mode `0750` angelegt; alle sind schreibbar |
| LVM-Detailinventur | Operator-Ausgabe für PV/VG/LV verifiziert; read-only, keine Storage-Änderung |

Es wurden keine Modell-Downloads, kein Gewell-Build, keine Produktivservices
neu gestartet und keine Netzwerk- oder Router-Komponenten verändert.

## 3. Paketliste und Versionen

| Paket | Installierte Version / Status |
|---|---|
| `build-essential` | `12.12ubuntu2.26.04.2` |
| `cmake` | `4.2.3-2ubuntu2` |
| `ninja-build` | `1.13.2-1` |
| `patch` | `2.8-2ubuntu0.26.04.2` |
| `pkg-config` | `2.5.1-4` |
| `python3-venv` | `3.14.3-0ubuntu2` |
| `libssl-dev` | `3.5.5-1ubuntu3.8` |
| `libpng-dev` | `1.6.57-1ubuntu0.1` |
| `libjpeg-dev` | `8c-2ubuntu12` |
| `libavformat-dev`, `libavcodec-dev`, `libavutil-dev`, `libswscale-dev`, `libswresample-dev` | jeweils `7:8.0.1-3ubuntu2` |
| NVIDIA-Treiber | `580.196.11` |
| gpu_unlock | DKMS `2.0.0` |
| CUDA-Toolkit-Dateien | `/usr/local/cuda-13.1`, V13.1.115; das dpkg-Paket `cuda-toolkit-13-1` ist nicht sichtbar |
| `python3-pip` | nicht installiert; ensurepip/venv funktioniert ohne diese Installation |
| cuDNN 8/9 | nicht installiert; für das spätere User-Space-Deployment ausdrücklich zurückgestellt |

Die Referenz ist `engine/docs/build.md`: CMake 3.25+, C++17, Ninja oder Make,
CUDA 12.8+ mit cuBLAS/cuBLASLt, cuDNN 9, OpenSSL, libpng, libjpeg, FFmpeg-8-
Dev-Pakete, pkg-config und patch. XGrammar und CUTLASS werden beim Configure
abgerufen; dafür waren in R201 keine zusätzlichen Systempakete nötig.

## 4. Verzeichnislayout und Platzbedarf

Proposal für das spätere, separat freizugebende Application-Deployment:

| Pfad | Zweck | R201-Status |
|---|---|---|
| `~/models/` | Basisverzeichnis für spätere gewell-Modellbundles | angelegt; keine Modell-Downloads |
| `~/src/` | Basisverzeichnis für späteres Repository-Deployment | angelegt; kein Checkout |
| `~/build/` | Basisverzeichnis für CMake-Build-Artefakte | angelegt; kein Gewell-Build |
| `~/venvs/` | Basisverzeichnis für Python-Venvs | angelegt, Mode `0750`, `holu:holu` |
| `~/logs/` | Basisverzeichnis für spätere Anwendungslogs | angelegt, Mode `0750`, `holu:holu` |

Das Skript `--apply` kann nur die Basisverzeichnisse `models`, `src`, `build`,
`venvs` und `logs` unter `/home/holu` anlegen und die CUDA-Profil-Einträge
idempotent sicherstellen. Es lädt keine Modelle und installiert keine
Anwendungsabhängigkeiten.

R200-Schätzwert für den essentiellen Pfad: etwa 25–35 GiB für Modelle plus
Build/Frontend. Auf `aibuddy` sind aktuell 75 GiB frei; damit ist der essentielle
Pfad mit Reserve möglich. Optionale Zweit-Engines (Qwen4, strata, Glimmer) sind
nicht Bestandteil dieser Aufgabe und benötigen die separate F9-Entscheidung.
Keine Partition oder kein Storage-Umfang wurde verändert.

## 5. Reproduzierbare Kommandos

Alle SSH-Kommandos werden als `holu` ausgeführt. Das Skript wird aus dem
Repository-Wurzelverzeichnis auf dem Admin-Host referenziert.

### 5.1 Read-only-Inventur / Dry-run

```bash
ssh holu@192.168.0.103 'bash -s -- --dry-run' \
  < scripts/deployment/r201-administrative-bootstrap.sh
```

Alternativ `--check`; beide Modi ändern nichts.

### 5.2 Privilegierte Kommandos nur ansehen

```bash
ssh holu@192.168.0.103 'bash -s -- --sudo-plan' \
  < scripts/deployment/r201-administrative-bootstrap.sh
```

Dieses Kommando gibt den Plan aus, führt ihn aber nicht aus.

### 5.3 Unprivilegierter Apply (durchgeführt)

Mit ausdrücklicher Freigabe für diese Home-Änderungen ausgeführt:

```bash
ssh holu@192.168.0.103 'bash -s -- --apply' \
  < scripts/deployment/r201-administrative-bootstrap.sh
```

`--apply` führt kein `sudo`, keine Paketinstallation, keinen Reboot und keine
Netzwerkänderung aus. Privilegierte Schritte werden anschließend nur ausgegeben.

### 5.4 Manuelle Root-Kommandos für den Operator

Die folgenden Kommandos wurden durch den Operator ausgeführt oder sind als
Referenz für eine spätere, separat freigegebene Installation zu verstehen:

```bash
sudo pvs
sudo vgs
sudo lvs
sudo nvidia-smi -pm 1
sudo nvidia-smi -pl 250
sudo loginctl enable-linger holu
```

Die LVM-Kommandos wurden durch den Operator für die Detailinventur ausgeführt;
die GPU- und Linger-Befehle wurden bereits ausgeführt. Keine dieser Befehle
wurde vom Agenten ausgeführt.

Referenz für die Root-Unit (nur bei Abweichung und mit Freigabe neu installieren):

```bash
sudo tee /etc/systemd/system/gpu-powerlimit.service >/dev/null <<'UNIT'
[Unit]
Description=AI-Buddy GPU power limit and persistence mode (R201)
After=nvidia-persistenced.service
Wants=nvidia-persistenced.service
ConditionPathExists=/dev/nvidia0

[Service]
Type=oneshot
ExecStart=/usr/bin/nvidia-smi -pm 1
ExecStart=/usr/bin/nvidia-smi -pl 250
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now gpu-powerlimit.service
```

### 5.5 Validierungskommandos

```bash
nvidia-smi --query-gpu=name,uuid,persistence_mode,power.limit,driver_version \
  --format=csv,noheader
loginctl show-user holu -p Linger --no-pager
systemctl is-enabled gpu-powerlimit.service
systemctl is-active gpu-powerlimit.service
bash -lc 'printf "CUDA_HOME=%s\n" "$CUDA_HOME"; command -v nvcc; nvcc --version'
bash --rcfile "$HOME/.bashrc" -ic 'printf "CUDA_HOME=%s\n" "$CUDA_HOME"; command -v nvcc'
pkg-config --modversion libavformat libavcodec libavutil libswscale libswresample
python3 -m venv /tmp/r201-venv-check
```

Der letzte Venv-Befehl ist nur ein Beispiel für eine spätere Prüfung und wurde
von R201 nicht als dauerhafte Installation ausgeführt; temporäre Testvenvs wurden
entfernt.

## 6. Validierungsmatrix

| Abnahmekriterium | Status | Konkrete Evidence / Blocker |
|---|---|---|
| CUDA SM86 ohne sudo | **PASS** | RTX 3090 Compute Capability 8.6; native Kernel kompiliert und ausgeführt, Return Code 0 |
| gpu_unlock und NVIDIA-Treiber weiter im Betrieb | **PASS** | NVIDIA 580.196.11/`nvidia-smi` funktionieren; Operator bestätigt GPU nach VM-Reboot unlocked; Source `unlock_610.c:958-960` erklärt `-EALREADY` für open PLM/already unlocked |
| Vollständige Build-Umgebung | **PASS** | Alle für die Gewell-Buildbasis benötigten Pakete vorhanden; CMake/Ninja/FFmpeg/GCC/Python-venv geprüft |
| LVM-Detailinventur | **PASS** | Operator-Ausgabe: PV `/dev/sda3`, VG `ubuntu-vg`, LV `ubuntu-lv` 100.00g; keine Storage-Änderung |
| CPU-Topologie | **PASS** | Gast 8 vCPUs; Operator bestätigt physisch 4 Cores mit HyperThreading (4C/8T); Gast-`lscpu` bleibt 8 Cores/1 Thread pro Core |
| GPU-Unit-Start | **PASS** | Unit enabled/active (exited), Result=success; 250 W/Enabled verifiziert |
| Reboot-persistentes 250-W-Limit und Persistence Mode | **PASS** | Boot 2026-12-30 21:19:47; Unit automatisch active (exited), Result=success; GPU 250 W/Enabled |
| User-systemd ohne aktive SSH-Sitzung | **PASS** | Manager running; Start/Stop/Restart/Log erfolgreich; temporäre Unit entfernt |
| CUDA in interaktiven Non-Login-Shells | **PASS** | `~/.bashrc` Zeilen 119-121; `CUDA_HOME=/usr/local/cuda-13.1`; `nvcc=/usr/local/cuda-13.1/bin/nvcc` |
| holu-Zugriff auf alle geplanten Anwendungsverzeichnisse | **PASS** | `models`, `src`, `build`, `venvs`, `logs` als `holu:holu`, Mode `0750`; alle schreibbar |
| Keine neuen relevanten GPU-/Hardwarefehler | **PASS** | Nach VM-Reboot `-114`/`-EALREADY` bei bereits unlocked GPU; kein neuer Unlock-Fehler. Bestehende Signaturwarnung und nvidia-powerd-Meldung bleiben dokumentiert |
| Bestehende Hardwarewarnungen | **PASS (vorerst akzeptiert)** | Operator akzeptierte gpu_unlock-Signaturwarnung, KHO/shpchp-Meldungen und nvidia-powerd `unsupported system` vorerst als dokumentierte Altlasten; keine R201-Reparatur |
| Administrative Doku | **PASS** | Diese Datei und das Skript sind angelegt |
| Keine gpu25-Abhängigkeit | **PASS** | R201 verwendet nur `aibuddy`; keine gpu25-Zugriffe oder -Änderungen |

Gesamtstatus: **PASS** (mit dokumentierten, vorerst vom Operator akzeptierten
Altlasten). Die CPU-Topologie ist als Ressourcenabweichung durch Operator-Klärung
**PASS** (8 vCPUs = 4 physische Cores mit HyperThreading); Home-Verzeichnisse,
Non-Login-CUDA, Reboot-Persistenz und gpu_unlock-Verhalten sind **PASS**. Die
bestehenden Hardwarewarnungen sind dokumentiert und vorerst akzeptiert; keine
R201-Reparatur oder Host-Änderung wurde durchgeführt.

## 7. Offene Voraussetzungen und Blocker

1. **Bestehende Hardwarewarnungen (vorerst akzeptiert):** Der detaillierte
   Boot-/Service-Nachweis ist in Abschnitt 1 dokumentiert. Der Operator akzeptierte
   gpu_unlock-Signaturwarnung, KHO/shpchp-Meldungen und `nvidia-powerd`
   `unsupported system` vorerst als dokumentierte Altlasten; keine R201-Reparatur
   oder Host-Änderung wurde durchgeführt.
2. **Spätere Abhängigkeiten:** cuDNN und Python-Anwendungsabhängigkeiten bleiben
   für das separate User-Space-Deployment zurückgestellt.
3. **Optionale Zweit-Engines:** Modelle und Engine-Bestand sind nicht Teil von
   R201; die F9-Entscheidung bleibt offen.

## 8. Rollback-Optionen

- **Skript/Home:** Ein von `--apply` hinzugefügter CUDA-Block kann nur im
  `~/.profile` entfernt werden. Der manuell ergänzte `.bashrc`-Block ist getrennt
  zu behandeln und nur mit ausdrücklicher Freigabe zu entfernen. Basisverzeichnisse
  dürfen nur entfernt werden, wenn sie leer und vom Skript angelegt wurden; kein
  `rm -rf` und keine Partitionierungsaktion.
- **Root-Unit:** Ein Stop/Disable/Entfernen der Unit und eine Rücksetzung von
  Powerlimit/Persistence Mode sind privilegierte, potenziell disruptive
  Operationen und ausschließlich mit ausdrücklicher Betreiberfreigabe zulässig.
  Sie wurden in R201 nicht durchgeführt.
- **Keine Produktiv-Rollback:** Es gibt keine Änderung an produktiven Diensten,
  Router, Uberspace oder gpu25, die zurückgerollt werden müsste.

## 9. Manuell durchgeführte Installationsschritte

- Systempakete: keine Installation durch den Agenten; keine fehlenden Pakete für
  die Gewell-Buildbasis.
- GPU: Operator hat Powerlimit, Persistence Mode und Linger gesetzt und die Unit
  angelegt.
- CUDA: bestehende `.profile`-Konfiguration bestätigt; SM86/BF16-Tests temporär
  ausgeführt und bereinigt.
- Home/CUDA: Das freigegebene `--apply` hat die fünf Basisverzeichnisse als
  `holu:holu` mit Mode `0750` angelegt; der `.bashrc`-CUDA-Block wurde manuell
  als `holu` ergänzt und die interaktive Non-Login-Shell erfolgreich geprüft.
  `.profile` blieb unverändert; das Skript ändert keine `.bashrc`.
- Application/Models: ausdrücklich nicht Teil von R201; spätere Installation nur
  nach separater Freigabe.
- Commits/Pushes: keine durch R201.

## 10. Dateien

- `scripts/deployment/r201-administrative-bootstrap.sh`
- `docs/deployment/r201-administrative-bootstrap.md`

Beide Dateien sind uncommitted Working-Tree-Änderungen; es wurde kein Commit und
kein Push durchgeführt.
