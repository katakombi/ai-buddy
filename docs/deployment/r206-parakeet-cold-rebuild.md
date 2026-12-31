<!-- pi-language: de -->
# R206 — Parakeet ASR Cold Rebuild auf `aibuddy`

<!--
Dieser Bericht dokumentiert die reproduzierbare, gpu25-unabhängige
Bereitstellung des Speech-to-Text-Dienstes (Parakeet) auf der neuen
Produktions-VM `aibuddy`. Er ist secretfrei.
-->

## 0. Zusammenfassung

**Status: ERFOLGREICH.** Der Parakeet-ASR-Dienst läuft auf `aibuddy` als
bootpersistente User-Unit, gebunden an `10.78.0.11:5092` (CPU-only, kein
VRAM-Bedarf), mit fail-closed-Startgate.gpu25, die produktiven Gateway-Routen
und Uberspace wurden nicht geändert. Alle Abnahmekriterien erfüllt.

## 1. Read-only Inventur gpu25

- **Modell:** `Buttermilk03/parakeet-primeline-onnx`, HF-Revision
  `2e2f9169c7030984cf0e9e35c0a68eadfac376e4`, Default `parakeet-primeline-de`.
- **Engine:** onnx-asr / onnxruntime (CPU), Python-3.14-Venv; Code md5-identisch
  zum Repo `asr/`.
- **CPU/GPU:** `PARAKEET_USE_GPU=false`, `ORT_INTRA_THREADS=6` auf gpu25
  (CPU-only, kein VRAM).
- **Unit:** `scripts/parakeet.service` (User-Unit), Listener `0.0.0.0:5092`.
- **API:** OpenAI-kompatibel `POST /v1/audio/transcriptions` (+`/health`,
  `/healthz`, `/v1/audio/transcriptions/batch`).

## 2. Reproduzierbare Umgebung auf aibuddy

- Venv `~/venvs/parakeet` aus gepinntem `asr/requirements.txt`:
  onnx-asr 0.12.0, onnxruntime 1.32.0, fastapi 0.170.8, numpy 2.6.0,
  audioop-lts 0.3.1, uvicorn 0.58.0.
- Code aus dem gepinntem Repo-Checkout `asr/` (md5-identisch zu gpu25).
- Modell bei gepinnter Revision geladen (3,3G); kein Modell-Update.

## 3. Dienst und Startgate

- User-Unit `~/.config/systemd/user/parakeet.service`:
  `PARAKEET_HOST=10.78.0.11`, `PARAKEET_PORT=5092`, `USE_GPU=false`,
  `DEFAULT_MODEL=parakeet-primeline-de`, `MODELS_DIR=~/parakeet/models`,
  `ORT_INTRA_THREADS=4` (Kopfiraum für Gewell; tunebar).
- Fail-closed-Startgate analog zum Inference-Adapter: wartet auf
  `10.78.0.11/24` + Isolation-Marker; `WantedBy=default.target`, lingering.
- Unit aktiv + enabled; Listener `10.78.0.11:5092`.

## 4. Validierung (Abnahmekriterien)

| Kriterium | Ergebnis |
|---|---|
| API-Kompatibilität | `/health` ok; DE- und EN-Testaudio korrekt transkribiert |
| Hub-Anbindung | Hub-`/health` 200 über 10.78.0.11:5092 |
| Unautorisierter Zugriff blockiert | Service bindet nur 10.78.0.11; LAN-` :5092`-Versuch von Isolation gedroppt (Counter 5) |
| Latenz | warm ~0,20 s für ~5 s Audio |
| RAM | Parakeet-RSS ~1,7 GB; parallel zu Gewell ~11,9 GB belegt, ~35 GB verfügbar |
| CPU | idle ~3,5 %; ORT intra=4 |
| VRAM | 0 (CPU-only; nicht in nvidia-smi compute apps; Gewell hält 22,9 GB) |
| Parallelbetrieb mit Gewell | gewell 200 + parakeet 200 gleichzeitig, beide Units active |
| Bootpersistenz | enabled + lingering |

## 5. Installationsskript

`scripts/deployment/r206-parakeet.sh` ist idempotent und sudo-frei:
`--check`, `--apply` (Venv/Modell/Unit + enable, ohne Start), `--start`,
`--verify`. Es lädt das Modell nur wenn es fehlt und überspringt vorhandene
Komponenten.

## 6. Rollback

- `systemctl --user disable --now parakeet.service` und Unit-Datei entfernen.
- Venv `~/venvs/parakeet` und Modell `~/parakeet/models` entfernen (nur auf
  aibuddy). Keine Änderungen an gpu25/Flint-2/Uberspace erforderlich.

## 7. Offene Punkte

- Produktiver Cutover der Gateway-ASR-Route auf 10.78.0.11 bleibt eine separate,
  explizit freizugebende Aufgabe (nicht Teil von R206).
- Ein zusätzlicher Reboot-Gegencheck der Bootpersistenz ist bei Bedarf möglich.