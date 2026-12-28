# Hardware-Erstabnahme — Dell Precision T5820 Nr. 2 (HW2-08)

**Zielsystem:** `nafets@192.168.0.158`, Dell Precision T5820 Nr. 2, Linux Mint 22.1,
Kernel 6.8.0-51-generic. **Erstellungsdatum:** 2026-12-28.

Dieser Bericht konsolidiert die Hardware-Prüfungen HW2-01 bis HW2-07 und HW2-B01.
Keine weiteren Tests oder Systemänderungen wurden für diesen Bericht durchgeführt.
Keine Zugangsdaten oder API-Keys sind enthalten.

## 1. Hardware-Inventar

| Bereich | Wert |
|---|---|
| CPU | Intel Xeon W-2223, 4 Kerne / 8 Threads, 3,60 GHz (Turbo-Maximum 3,9 GHz), Microcode 0x5003707, VT-x, VT-d/IOMMU, DMAR aktiv |
| Mainboard | Dell 06JWJY, Revision A01, Seriennummer G84HMW3 (SKU 0738), C422-Chipset |
| BIOS | 2.18.0, 04/13/2022 (Dell Inc.); UEFI-Boot, Secure Boot deaktiviert, TPM 2.0 |
| RAM | 4 × 16 GiB Micron 18ASF2G72PDZ-3G2R1, Dual Rank, ECC RDIMM (72 bit), nominal 3200 MT/s, konfiguriert 2666 MT/s; 8 Steckplätze, je ein Modul pro Kanal (DIMM1–DIMM4); EDAC pro Memory Controller und DIMM verfügbar |
| GPU 0 | NVIDIA RTX A2000 12 GiB (GA106), PCI 17:00.0, UUID `GPU-a4cd20ac-9434-26cc-a008-63fb13c34360`, Powerlimit 70 W, IOMMU-Gruppe 4 (mit 17:00.1 HD-Audio) |
| GPU 1 | NVIDIA GeForce RTX 3060 12 GiB (Lite Hash Rate), PCI 65:00.0, UUID `GPU-be8437d6-5374-b09e-d8ec-00d2ceea3c1a`, Powerlimit 170 W, IOMMU-Gruppe 2 (mit 65:00.1 HD-Audio) |
| NVIDIA-Treiber | 580.196.07 (CUDA 13.0), nouveau inaktiv, nvidia-persistenced aktiv |
| Storage | 1 × Seagate BarraCuda ST1000DM010, 931,5 GiB, SATA 7200 rpm, SMART PASSED (HW2-02; Alter 28.739 Power-on-Stunden) |
| PCIe | CPU-Root-Ports 16 (A2000) und 64 (3060); Gen 3 ×16 unter Last (Idle Gen 1 ×16); Above 4G Decoding aktiv; Resizable BAR unterstützt, aktuell 256 MiB (max. 8 GiB A2000 / 16 GiB 3060) |
| Netzteil | **UNKNOWN** — Modell und Nennleistung softwareseitig nicht ermittelbar (kein `/sys/class/power_supply`, keine PSU-Tabelle in dmidecode) |
| Virtualisierung | VT-x, VT-d/IOMMU (75 Gruppen), Interrupt Remapping, sysfs-Reset-Mechanismen (`reset`, `reset_method`) je GPU vorhanden |
| RAPL | PL1 120 W (10-s-Fenster), PL2 144 W; intel_pstate aktiv, Governor `powersave`, Skalierungsgrenzen 1,2–3,9 GHz |

## 2. Abnahmematrix

| Test | Methode | Dauer | Wesentliche Messwerte | Urteil | Einschränkungen |
|---|---|---|---|---|---|
| HW2-01 Treiberinstallation | nvidia-driver-550 (Metapaket → 580.196.07), Reboot | — | Beide GPUs geladen, nouveau inaktiv, keine NVRM-/Xid-Fehler | PASS | Keine Lasttests in diesem Schritt |
| HW2-02 Inventarisierung | dmidecode, sensors, EDAC, Journal | passiv | 4×16 GiB DDR4-2666 ECC, CPU 29–51 °C Idle, 0 MCE/EDAC | PASS (1 WARN: leere Hotplug-Slots) | Stabilität nicht prüfbar (passiv) |
| HW2-03 GPU-Stabilität/VRAM | Eigenes OpenCL-Programm, 6 Muster je GPU, 11 GiB (≥90 %), 600 s je Einzelkarte, 900 s kombiniert | 35 min | A2000 70,6 °C max 75 °C, 60,4 W; 3060 47,8 °C max 51 °C, 66,7 W; 0 VRAM-Fehler; PCIe Gen 3 ×16; 8,25 GB/s Transfer | PASS | A2000-VRAM-ECC deaktiviert; Replay-Zähler nicht verfügbar |
| HW2-B01 Strata-Benchmark | Engine direkt, `--gpu` 0/1/0,1, Prompts 1k/4k/16k, 512 Tokens, 3 Wiederholungen | ~35 min | PP/TG/Energie je Konfiguration (siehe Abschnitt 3) | PASS | Page-Cache warme Ladezeiten (15–18 s); Energie Prefill+Decode gemeinsam |
| HW2-04 CPU-Stabilität | stress-ng matrixprod / `--fma 8`, 5-s-Monitoring (RAPL, Throttling, EDAC) | 600 s | Single-Thread max 3,70 GHz; All-Core stabil 3,70 GHz, 73,4 W; FMA 3,40 GHz; max 70 °C; 0 Fehler | PASS (1 WARN: 4,0-GHz-Turbo nicht erreicht — Plattformmaximum 3,9 GHz) | Kurze Dauer; nur matrixprod/FMA |
| HW2-05 RAM/ECC | stress-ng `--vm`, `--verify`, 5-s-Monitoring | 30 min | Phase A: 52 GiB vollständig resident, 0 Fehler; Phase B: 4×12 GiB, nur ~12 GiB eingepagten; EDAC/MCE durchgehend 0; max 69 °C | PASS (1 WARN: Sicherheitsreserve in A unterschritten, min 2,42 GiB; Phase B nur teilweise abgedeckt) | Kein vollständiger Adressraum; Bandbreite/DIMM-Temperatur UNKNOWN |
| HW2-06 Kombinierte Volllast | Eigenes FP32-FMA-OpenCL-Programm + stress-ng CPU, 5-s-Monitoring mit Abbruchschwellen | 900 s | CPU max 84 °C / 79,3 W; A2000 max 69,8 W (99 % Limit), 76 °C; 3060 max 133,4 W (78 % Limit), 70 °C; Σ max 281,4 W; 0 Throttling/Fehler | PASS (1 WARN: 3060 nicht am Powerlimit) | Σ ist keine Steckdosenleistung; GPU-Verifikation in Hauptphasen durch Timeout-Guard gekappt |
| HW2-07 BIOS/Plattform | Passiv: dmidecode, sysfs, Journal, Herstellerrecherche | 10–15 min | BIOS 2.18.0 (aktuell 2.48.0); VT-x/VT-d aktiv, IOMMU-Gruppen sauber; PL1 120 W / PL2 144 W | PASS (2 WARN: BIOS veraltet, PSU UNKNOWN) | Keine BIOS-Einstellungen lesbar; Passthrough-Funktion nicht praktisch geprüft |

## 3. Strata-Performance-Baseline (HW2-B01)

**Reproduzierbare Konfiguration:** Strata 0.2.44 (q4_lite 0.1.94, CUDA 13), Modell
Qwen4-35B-A3B UD-IQ4_XS (`trunk40-UD-IQ4_XS.gguf` + PLE-Q4_K_XL-Shard), Engine direkt
mit `--serve`, effektive Produktionsargumente identisch, nur `--gpu` (0 / 1 / 0,1) und
`--prompt-cache 0 --conversation-cache-mib 0` (Prefix-Cache ausgeschlossen). Prompts
1.022 / 4.022 / 15.963 tatsächliche Tokens, 512 generierte Tokens, Temperatur 0,
Seed 42, je 3 Wiederholungen. Layer-Split (beide GPUs): K=20, A2000 Layer 0–19,
3060 Layer 20–39.

| Messgröße | A: nur A2000 | B: nur 3060 | C: beide |
|---|---|---|---|
| Ladezeit | 15,1 s | 15,1 s | 18,1 s |
| PP 1k / 4k / 16k | 1.326 / 1.595 / 1.591 tok/s | 1.493 / 2.070 / 1.983 tok/s | 1.524 / 1.811 / 2.809 tok/s |
| TG 1k / 4k / 16k | 141,7 / 137,9 / 134,1 tok/s | 220,3 / 213,6 / 208,7 tok/s | 189,5 / 185,3 / 180,2 tok/s |
| TTFT 1k / 4k / 16k | 0,79 / 2,54 / 10,07 s | 0,70 / 1,97 / 8,08 s | 0,69 / 2,25 / 5,71 s |
| Energie / 1.000 Tokens (aktive GPU) | 525 / 792 / 1.779 J | 863 / 1.335 / 3.048 J | 1.084 / 1.683 / 3.080 J |
| VRAM | 11.379 MiB | 11.382 MiB | 10.685 + 11.150 MiB |
| Temp. max | 71 °C | 66 °C | 64 / 62 °C |

**Befunde:** Die A2000 allein ist bei jedem Kontext die effizienteste Karte
(1,90 tok/J bei 1k) und liefert TG ~135–142 tok/s — für einen Orchestrator
ausreichend. Die 3060 ist 55–58 % schneller im Decode, aber 64 % energieintensiver
bei 1k. Kombiniert skaliert vor allem der Prefill (16k: +77 % vs. A2000 allein,
+42 % vs. 3060 allein); der Decode verbessert sich gegenüber der 3060 nicht.
Parallele Sessions serialisieren (FIFO, kein `--batch`).

## 4. Offene Befunde

1. **BIOS veraltet:** 2.18.0 (2022) vs. aktuell 2.48.0 (Dez. 2025, enthält 2023 Secure-Boot-Zertifikate); mehrere Dell Security Advisories liegen nach der installierten Version.
2. **Netzteil UNKNOWN:** Modell und Nennleistung softwareseitig nicht ermittelbar; physische Sichtprüfung offen.
3. **PCIe-Power-Faults:** Zwei bootzeitliche Meldungen (Slots 91/92, PCH-Root-Ports C/D, `PwrCtrl-`, keine Endgeräte) — leere Hotplug-Slots, keine Korrelation zu den GPUs; physische Slot-Zuordnung UNKNOWN.
4. **VFIO-Reset-Stabilität nicht praktisch geprüft:** IOMMU-Gruppen und sysfs-Resets vorhanden; keine Passthrough-Funktion behauptet.
5. **3060 nicht am Powerlimit:** Max. 133,4 W von 170 W (78 %) — latenzgebundene FMA-Kette; elektrische Belastungsprüfung dadurch begrenzt.
6. **HW2-06-Verifikation eingeschränkt:** Host-Verifikation in den Hauptphasen wurde vom Timeout-Guard gekappt (GPU-Last lief vollständig); Bestätigungsläufe danach bit-exakt (0 Mismatches).
7. **HW2-05 Sicherheitsreserve unterschritten:** Phase A MemAvailable-Minimum 2,42 GiB (Ziel ≥6 GiB); keine OOM, keine Fehler.
8. **Unvollständige Speicherabdeckung / begrenzte Testdauer:** Nur 52 GiB von 62,55 GiB nachweislich geprüft; Phase B nur ~12 GiB resident; alle Tests ≤ 30 min, keine Langzeitstabilität belegt.
9. **CPU-Maximaltemperatur 84 °C** unter kombinierter Last (HW2-06 Phase C) — innerhalb der 90-°C-Grenze, aber höchste je gemessene CPU-Temperatur.

## 5. Vorbereitung der späteren Inbetriebnahme (geplant, nicht implementiert)

- Manuelle BIOS-Inspektion (Setup-Menü, Fan-/Power-Einstellungen).
- Separat freizugebendes BIOS-Update auf 2.48.0 (eigener Schritt, mit Reboot).
- Physische Netzteilprüfung (Modell, Nennleistung, Kabelage).
- Erweiterung des NVMe-Storage (aktuell nur 1-TB-SATA-HDD).
- Optionale RAM-Aufrüstung: 128 GiB (8×16 GiB) oder 256 GiB (8×32 GiB RDIMM),
  symmetrisch; **192 GiB** als 4×32 GiB + 4×16 GiB mit je einem 32-GiB- und einem
  16-GiB-Modul pro Kanal ebenfalls symmetrisch möglich — konkrete Modulkompatibilität
  zu prüfen. Keine Vermischung von RDIMM und LRDIMM.
- Proxmox-Installation; GPU-Passthrough- und Reset-Tests (VFIO-Binding, Resizable-BAR-Vergrößerung).
- Spätere endgültige GPU-Aufteilung zwischen Produktion und Entwicklung.

## 6. Gesamturteil

**Erstbefund: Die Hardware ist in allen geprüften Bereichen stabil und geeignet.**
Alle Belastungstests (GPU, CPU, RAM, kombiniert) bestanden ohne Rechen-,
ECC- oder MCE-Fehler; Temperaturen und Leistungsaufnahme blieben in allen
Phasen unter den Sicherheitsgrenzen. Die Plattform ist für Proxmox und
GPU-Passthrough grundsätzlich geeignet (VT-x, VT-d, saubere IOMMU-Gruppen).

**Keine Aussage** über vollständige Langzeitstabilität (> 30 min),
Netzteilvalidierung (Modell/Leistung unbekannt) oder tatsächliche
Passthrough-Funktion (nicht praktisch geprüft). Verbliebene WARNs betreffen
ausschließlich Aktualität (BIOS), Dokumentationslücken (PSU) und
Testtiefe (3060-Powerlimit, Speicherabdeckung).
