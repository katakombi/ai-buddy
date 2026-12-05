# AIBuddy

Zentralisierte Quelle aller AIBuddy-Komponenten: ein Web-Chat mit lokaler KI
(Gemma 4 31B auf gewell), Browser-Interface HyoAI, selbstgeschriebener Python-Proxy
dazwischen — plus Parakeet-Spracherkennung (ASR) für Sprach-Eingabe.

Dieses Repo hält **nur Quelltexte, Configs und Doku** — keine Modelle, keine
Build-Artefakte, keine Secrets. Der Produktivbetrieb läuft auf zwei Servern,
dorthin wird per `scripts/sync-to-gpu25.sh` zurückgespielt.

## Architektur (Produktion)

```
Browser ── https://ai.kombrink.page ──► diphda.uberspace.de (CentOS-VM, User "kombrink")
                                          │  uberspace web backend: /          → localhost:8888
                                          │                  /parakeet → 127.0.0.1:5092 (Legacy, Dienst dort ruht)
                                          ▲  autossh -R 8888 (Tunnel gpu25 → VM, läuft seit Dez 2026)
                                          │
gpu25 (192.168.0.37, Ubuntu, RTX 3090):  ▼
  hyoai-serve.py (Proxy, :8888) ──► statisch: ~/hyoai/out (Next.js-Statischer Export)
                               ├──► /llm/* → gewell :8889 (Gemma-4 31B G32, Vision, MTP)
                               └──► /asr/* → parakeet :5092 (systemd-User-Service, CPU/ONNX int8)
```

Der Proxy (`proxy/hyoai-serve.py`) erledigt, was gewell allein nicht kann:
CORS via gleicher Origin, Ausgabe-Limits, `/props`-Capabilities, Default-Settings,
API-Key-Gate (`auth/keys.json`, Verwaltung mit `proxy/buddy-keys.py`, Präfix `abk_`)
und Seed des globalen Systemprompts ins Browser-Lokalstorage.

## Verzeichnisstruktur

| Ordner | Inhalt | Quelle (Stand 2026-12-05) |
|---|---|---|
| `proxy/` | `hyoai-serve.py` (Proxy), Start/Stopp/Benchmark-Skripte, `buddy-keys.py`, `mic/` (Mic-Button `mic.js` + deutscher String-Katalog), Betriebsdoku (`README.md`), Entstehungshistorie (`TODO.md`) | `gpu25:~/ai-buddy/gewell-setup/` (Arbeitsstand inkl. offener Änderungen, `--audio`-Flag) |
| `config/` | Produktive HyoAI-`config.json`, deutscher UI-Katalog `messages/de.json` (876 Schlüssel), Locale-Patch, Übersetzungs-Cache | `gpu25:~/ai-buddy/hyoai/` |
| `frontend/` | HyoAI-Quelltext (Next.js, v1.7.3) inkl. Branch-Info | `gpu25:~/hyoai/` — Fork von `zenetys/hyoai`, deutscher Locale auf Branch `add-german-locale`, gepusht zu `katakombi/hyoai` |
| `asr/` | Parakeet TDT 0.6b v3 FastAPI-Service, OpenAI-kompatible `/v1/audio/transcriptions` (Whisper-API), ONNX int8 CPU; lokaler Zusatz: Eintrag `parakeet-primeline-de` in `MODEL_CONFIGS` | `gpu25:~/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai/` als systemd-User-Service; auf diphda liegt die alte Fassung noch (Deprecated, nichts gelöscht) — upstream `groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai` |
| `engine/` | gewell-Inferenz-Engine (C++/CUDA) | `gpu25:~/gewell-main/` — `leDissolution/gewell`, Stand identisch mit `origin/main` (`305b28c`); `build/` (556 MB) bleibt auf gpu25 |
| `auth/` | Nur `keys.example.json` — echte `keys.json` liegt auf gpu25 (`~/ai-buddy/auth/`, Mode 0600) und ist per `.gitignore` ausgeschlossen | `gpu25:~/ai-buddy/auth/` |
| `docs/` | `ai-buddy-README.md` (betriebsalte Fassung), `handoff/` (Machine-Migration, Samples, CUDA-Defekt-Fallstudie) | `gpu25:~/ai-buddy/` |
| `scripts/` | Deployment-Werkzeuge (`sync-to-gpu25.sh`, `parakeet.service` → `gpu25:~/.config/systemd/user/`, `start-asr-vm.sh` → historisch `diphda:~/parakeet/start-asr.sh`) | — |

## Upstream-Remotes

| Komponente | Remote |
|---|---|
| ai-buddy (Betriebsskripte, Doku) | `github.com/katakombi/ai-buddy` |
| hyoai (Frontend) | `github.com/zenetys/hyoai` (origin), `github.com/katakombi/hyoai` (fork) |
| parakeet ASR | `github.com/groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai` |
| gewell (Engine) | `github.com/leDissolution/gewell` |

## Betriebliches Wissen (Snapshot 2026-12-05)

- **Uberspace-Backends** (VM diphda): `ai.kombrink.page/ → http:8888` (Tunnel zum Proxy).
  `ai.kombrink.page/parakeet → http:5092 --remove-prefix` ist Legacy: der ASR-Dienst
  läuft seit der Migration nicht mehr auf der VM, der Endpunkt antwortet 502;
  Abschalten oder Wiederbeleben ist eine offene Entscheidung. Ein toter
  `ai-test.kombrink.page`-Eintrag existiert noch.
- **Tunnel**: `autossh -N -R 0.0.0.0:8888:localhost:8888 kombrink@diphda.uberspace.de` von gpu25.
- **Parakeet-API**: `POST /v1/audio/transcriptions` (OpenAI-Whisper-kompatibel) auf
  gpu25 `:5092`, außen nur über den Proxy `/asr/*` (Key-Gate); das `model`-Feld wird
  gegen `MODEL_CONFIGS` validiert — weglassen (= Default-Modell) oder einen
  registrierten Namen angeben, `whisper-1` gibt 400. Health: `GET /health`.
  Loaded-Modell: `parakeet-primeline-de` (deutsch), Backend CPU int8. Modelle liegen
  auf gpu25 unter `~/parakeet/.../models/` und sind hier bewusst nicht gespiegelt.
- **Proxy-Start** (gpu25): `hyoai-serve.py --listen-port 8888 --site ~/hyoai/out
  --config ~/hyoai/public/config.json --upstream-port 8889 --audio --mic
  --keys-file ~/ai-buddy/auth/keys.json` via `proxy/start-hyoai.sh` (Supervision),
  Engine via `proxy/start-gewell.sh`.
- **ASR-Service** (gpu25): systemd-User-Unit `parakeet.service`
  (`scripts/parakeet.service` → `gpu25:~/.config/systemd/user/`, Linger=yes,
  `Restart=always`, `RestartSec=5`). Status/Start/Stop: `systemctl --user
  parakeet.service`; Logs: `journalctl --user -u parakeet.service -f`. Die Unit
  setzt die Speicher-Limits (`PARAKEET_ORT_INTRA_THREADS=3`,
  `PARAKEET_ORT_INTER_THREADS=1`, `PARAKEET_WAITRESS_THREADS=1`,
  `PARAKEET_USE_GPU=false`) und `PARAKEET_DEFAULT_MODEL=parakeet-primeline-de`.
  Python-Umgebung: `~/venvs/parakeet` (Python 3.12, onnx-asr 0.12.0, onnxruntime
  1.32 CPU). Historischer Fallback auf diphda: `~/parakeet/start-asr.sh`
  (`scripts/start-asr-vm.sh`); dort ruht der Dienst.
- **Keys**: `proxy/buddy-keys.py add|list|rotate|remove|show` verwaltet die
  Proxy-Keys; gewell selbst bleibt unauthentifiziert auf Loopback.

## Spracheingabe (Mic-Button)

Implementiert (Dez 2026). Der HyoAI-Quelltext bleibt unangetastet — der
Mic-Button wird vom Proxy zur Laufzeit ins servierte HTML injiziert.

- **Button**: `proxy/mic/mic.js` (Vanilla JS, ohne Dependencies) hängt sich an
  den Composer: 32×32 px (`size-8`-Geometrie wie die Send-Buttons), 16-px-Glyph,
  verankert **links neben der Send-Button-Gruppe**, vertikal auf den Send-Button
  zentriert (Fallback: Ecke der Composer-Zeile). Die Mikrofon-Erlaubnis wird
  **beim Seitenladen** abgefragt (Warm-up via Permissions API + `getUserMedia`);
  da Firefox den Prompt bis zur ersten User-Interaktion oder Fokus verzögern
  kann, wiederholt der Warm-up sich bei Klick/Taste/Focus/Visibility (max. 5).
  Blockierte Erlaubnis → Button im Blockiert-Zustand mit Hinweis. Öffnet ein
  Modal-Dialog (`role="dialog"`, z. B. Einstellungen), verschwindet der Button
  (z-40 unter hyoais z-50-Overlays + expliziter Dialog-Check). Zwei Modi:
  **Klick** startet/stoppt die Aufnahme (`MediaRecorder`, webm/opus) — das
  Transkript wird per React-kompatiblem Value-Setter + `input`-Event in das
  Textfeld eingefügt, **kein Auto-Send**. **Gedrückt halten** (ab 400 ms)
  aktiviert Push-to-Talk: Beim Loslassen wird transkribiert und der
  Send-Button sofort geklickt (wartet kurz, falls das Modell beschäftigt ist;
  sonst bleibt das Transkript im Feld). `Esc` bricht ab, Auto-Stop nach 60 s
  (im PTT-Modus wird dann automatisch gesendet). Auf Touch-Geräten gilt
  dasselbe per Touch-Pointer (plus Touch-Event-Fallback für Browser ohne
  Pointer-Events); während der Aufnahme pulsieren Halo-Ring und Zeit-Pille um
  den Button als Sichtbarkeits-Feedback. Status-/Fehlermeldungen laufen in eine
  Pille neben dem Button (mit HTTP-Status + Body-Snippet); Diagnosen per
  Konsole (`?micdebug=1` oder `localStorage aib:micdebug=1`). Deutsche Oberfläche
  über `proxy/mic/strings.de.json` (Locale-Katalog), englische Fallbacks in `mic.js`.
- **ASR-Route**: `/asr/*` leitet an `--asr-url` (Default
  `http://127.0.0.1:5092`, Override `HYOA_ASR_URL`) weiter — mit demselben Key-Gate wie
  `/llm` (Bearer `abk_…`). `mic.js` liest den Key aus `lc:config`
  (Einstellungen → Models → API key); ohne Key zeigt der Button einen Hinweis.
- **Modell**: `parakeet-primeline-de` — deutscher Fine-Tune von
  parakeet-tdt-0.6b-v3 (`Buttermilk03/parakeet-primeline-onnx`, ~930 MB int8,
  CC-BY-4.0; ~2,95 % WER Deutsch). Die Modelldateien liegen auf gpu25 im
  Service-Modellverzeichnis (Stream-Kopie vom diphda-HF-Cache); registriert in
  `asr/parakeet_service/config.py`. Englisch per curl gemessen: funktioniert
  einwandfrei (JFK-Sample), ebenso Deutsch — über den Proxy-`/asr`-Weg.
- **Betriebshinweis**: Startete der Service ohne `PARAKEET_*`-Variablen, stirbt
  er beim Laden (SIGKILL); die Unit setzt sie deshalb selbst. Ausfälle heilt
  `Restart=always` in ≤5 s (Kill-Test am 2026-12-05 bestanden).
- **Audio-Anhänge**: Mit `--mic` transkribiert der Proxy `input_audio`-Parts
  in Chat-Requests (Base64 → Parakeet → `(Audio transcript)`-Textpart), bevor
  sie zu gewell gehen. Die `/props`-Ankündigung `modalities.audio` wird damit
  wahr. Latenz: ~2–3 s pro Anhang (der erste Token verzögert sich entsprechend).
- **Latenz/Speed**: ohne die `PARAKEET_*`-Thread-Limits stirbt das Laden des
  Modells (SIGKILL) — nie roh `python server.py` starten, immer die Unit.
- **Limitationen**: `getUserMedia` verlangt einen Secure Context — auf
  `http://192.168.0.37:8888` (LAN) ist der Mic blockiert, nutzbar nur über
  `https://ai.kombrink.page` (oder localhost). Der öffentliche `/parakeet`-
  pfad ist Legacy (Dienst ruht, Endpunkt 502); key-gated ist der `/asr`-Weg.
- **Rollback**: `HYOA_MIC=0 ./start-hyoai.sh` auf gpu25 — HyoAI-Quelltext und
  Build bleiben unberührt.

## Sync zurück in die Produktion

```bash
scripts/sync-to-gpu25.sh --dry-run   # erst prüfen
scripts/sync-to-gpu25.sh             # Proxy + Config nach gpu25:~/ai-buddy/
```

Das Skript überschreibt nur die Spiegelfile auf gpu25 (`~/ai-buddy/`), nie die
Modelle oder `keys.json`. Auf der VM diphda wird nichts verändert.