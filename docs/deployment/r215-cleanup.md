<!-- pi-language: de -->
# R215 — Bereinigung der Migrations-Reste (aibuddy, Flint 2, diphda)

<!--
Dieser Bericht dokumentiert die Löschung der nach der Migration
übrig gebliebenen Backups und Reste. Er ist secretfrei.
-->

## 0. Zusammenfassung

**Status: ABGESCHLOSSEN.** Nach Inventur und ausdrücklicher
Betreiberentscheidung wurden alle gelisteten Reste auf aibuddy,
Flint 2 und diphda gelöscht. Keine Live-Datei, kein laufender
Dienst und kein Key-Material wurde berührt (die Live-Configs
blieben intakt, alle Services wurden nach dem Löschen verifiziert).

## 1. aibuddy (VM)

- A1: `~/.cache/pip` (1021 MB), `~/.cache/gpu-unlock` (354 MB),
  `teveration/teveration-2.0.0-linux-x64-cpu.zip`,
  `src/start-gewell.sh.pre-max-connections-…`, `r204-isolation/`,
  `logs/r202-*`, `logs/gewell-mtp-stats-*.jsonl`,
  `install-cuda-13-5.sh`.
- A2: `src/gewell/`, `src/gewell-upstream-305b28c/` (Rebuild-Quellen;
  laufendes Binary in `build/gewell/` unberührt).
- A3: `r204-wireguard/` (Key-Backup; Live-Config bleibt root-only
  in `/etc/wireguard/`).
- Verifiziert: alle sechs User-Services aktiv, Gewell `/health` ok.

## 2. Flint 2

- `/etc/ai-buddy-gateway/*.pre-*` (R208/R209/R210-Rollbacks und
  `keys-*.pre-*`).
- `/root/backups/` komplett (u. a. altes Gateway-Binary, Pre-
  Migrations-Baseline) und `/root/backups-r204-20261231/`
  (Network-Snapshot), `/tmp/cap.txt`.
- Verifiziert: nur Live-Dateien im Gateway-Verzeichnis, WireGuard-
  Peer aibuddy intakt, beide Gateway-Prozesse laufen.

## 3. diphda

- `hyoai.pre-*`/`hyoai.bak-*` (Build-Backups, 10 Einträge PROD,
  25 Einträge Staging), `hyoai-config.json.pre-*/.bak-*`,
  `keys.json.pre-*`, `serve-staging.py.pre-*`,
  `watchdog.sh.pre-*` (PROD und Staging).
- `~/backups/` komplett (Pre-Migrations-Baseline vom 12./20.12.,
  inkl. `ai-buddy-diphda-20261220-114320.tar.gz`).
- Verifiziert: Live-`hyoai/`, Configs, `serve-staging.py` und
  `watchdog.sh` intakt; PROD und Staging HTTP 200.

## 4. Offener Rest (Config, keine Datei)

`firewall.allow_backend_wg.src_ip` enthält noch `192.168.0.37`
(gpu25). Die Entfernung erfordert `uci` + Firewall-Reload und
braucht eine eigene Freigabe; sie wurde nicht ausgeführt.
