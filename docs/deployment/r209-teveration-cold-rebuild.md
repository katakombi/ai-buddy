<!-- pi-language: de -->
# R209 — Teveration-Cold-Rebuild auf aibuddy

<!--
Dieser Bericht dokumentiert die reproduzierbare Installation des Teveration-Image-
dienstes auf aibuddy als letzte produktive Backend-Abhängigkeit von gpu25. Er ist
secretfrei.
-->

## 0. Zusammenfassung

**Status: Cold-Rebuild erfolgreich, validiert; produktiver Cutover steht aus
(Betreiberfreigabe).** Teveration läuft boot-persistent auf aibuddy mit sehr
niedriger Priorität, ohne GPU, ohne wesentliche Beeinträchtigung von Gewell/Parakeet.

## 1. Inventur (gpu25, read-only)

- Unit `teveration-serve.service` (User): `t2/teveration serve --model
  dl/Teveration-2.gguf --cpu --threads 6 --host 10.78.0.10 --port 8188`, Nice=10,
  active+enabled, lauscht 10.78.0.10:8188.
- Engine: vorbaute Binary (`teveration` + `libteveration.so`, linux-x64-cpu).
- Modelle: `Teveration-1-balanced.gguf` (2 786 772 032 B), `Teveration-2.gguf`
  (1 828 939 744 B).
- Quelle: GitHub `DmitrofNETDev/Teveration-2` (Releases, linux-x64-cpu 2.0.0) + HF
  `DmitrofNET/Teveration-2`. Das Repo hält nur Bench-Skripte + Benchmark-Doku.
- API: `POST /v1/images/generations`, `/v1/images/edits` (b64_json) + A1111 txt2img.
- **Befund:** Der Serve-Prozess ist eine Binary — ein Python-Venv ist für den Betrieb
  nicht erforderlich (nur fürs Python-Binding: NumPy + Pillow). Betreiberentscheidung:
  Prebuilt-Release, kein Venv.

## 2. Cold-Rebuild auf aibuddy

- Engine: `teveration-2.0.0-linux-x64-cpu.zip` (Release v2.0.0) nach
  `~/teveration/engine/` (`teveration`, `libteveration.so`, `teveration.h`, Lizenzen).
  sha256-Präfix `44ffb27c…`.
- Modell: `Teveration-2.gguf` von HF `DmitrofNET/Teveration-2` bei Revision
  `27870733589995971673070eb0490a3c03f9be74` nach `~/teveration/models/`; Bytegröße
  **1 828 939 744** verifiziert (SIZE_OK). sha256-Präfix `09cc4aab…`.
- Unit `~/.config/systemd/user/teveration-serve.service` (0644), aktiv + enabled:
  - `ExecStart=… serve --model … --cpu --threads 4 --host 10.78.0.11 --port 8188`
  - `Nice=19`, `CPUWeight=1`, `IOSchedulingClass=idle`, `IOWeight=1`, **kein** CPUQuota.
  - Fail-closed `ExecStartPre` analog Parakeet: wartet bis 30 s auf exakt
    `10.78.0.11/24` auf `aibuddy_backend` + Marker `/run/aibuddy-isolation.active`.
- Modell lädt in ~1.3 s; `serving on http://10.78.0.11:8188`.

## 3. Ressourcenpriorisierung (verifiziert)

- `cpu.weight=1` (Eltern-Slice `user@1000.service` = 100), `cpu.max=max` (kein Quota),
  `nice=19`, IO-Scheduling idle. Teveration nutzt ungenutzte Kapazität, weicht aber
  Gewell/Parakeet konsequent ab.
- RAM ~2 GB bei ~33 GB frei — ausreichende Reserven.
- Keine GPU-Nutzung (`--cpu`; `nvidia-smi` listet nur gewell, keine Teveration-VRAM).

## 4. Validierung

| Prüfung | Ergebnis |
| --- | --- |
| Bildgenerierung `/v1/images/generations` (b64_json) | 787 KB PNG, OpenAI-API ok |
| Generierungsdauer (512px, 4 Threads, niedrige Priorität) | ~25 s |
| RAM / GPU | ~2 GB RAM, 0 VRAM |
| Parakeet-Latenz ohne → mit paralleler Teveration-Last | 0.21 s → 0.29 s (+0.08 s) |
| Gewell-TTFT unter Teveration-Last | unverändert (Prefix-Cache) |
| Prod-Pools (models-prod/stt-prod) während der Tests | 24×200, keine 5xx |
| Isolation | bindet nur 10.78.0.11 (WG); LAN-Zugriff blockiert (rc=000); 8188-Drop-Regeln deployed |
| Bootpersistenz | enabled + linger gesetzt; echter Reboot erst nach Freigabe |

## 5. Install-Skript

`scripts/deployment/r209-teveration.sh` (sudo-frei, idempotent):
`--check` (read-only), `--apply` (Engine + Modell bei Bedarf laden, Unit schreiben,
enable ohne Start), `--start`, `--verify` (aktiv/Listener/cgroup/GPU).

## 6. Produktiver Cutover (durchgeführt, nach Betreiberfreigabe)

- Gateway-Config gesichert als `config-prod.json.pre-r209-20261231-191330`
  (0640 root:nogroup).
- Ausschließlich `/images`-upstream von `10.78.0.10:8188` (gpu25) auf
  `10.78.0.11:8188` (aibuddy) umgestellt; übrige Routen unverändert.
- `/etc/init.d/ai-buddy-gateway-prod restart` (kein Hot-Reload).
- Validierung: externe `/images`-Route ohne Key = 401 (verdrahtet, Auth erzwungen);
  Teveration direkt vom Hub validiert (Bildgenerierung 200); `ai.kombrink.page/` 200;
  Prod-Pools (models-prod/stt-prod) 13×200, keine 5xx.
- **Rollback:** `config-prod.json.pre-r209-20261231-191330` zurückspielen + Gateway-
  Neustart → `/images` zurück auf gpu25:8188 (gpu25 Teveration ist aktiv, Rollback
  damit funktionsfähig).

## 7. Verbleibende Punkte

1. Echter Reboot-Test der Bootpersistenz (separate Freigabe).
2. gpu25-Stilllegung erst nach Betreiberentscheidung (alle Routen jetzt auf aibuddy;
   gpu25 bleibt als Rollback-Ziel erhalten).