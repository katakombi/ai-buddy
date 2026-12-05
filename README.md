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
                                          │                  /parakeet → 127.0.0.1:5092
                                          ▲  autossh -R 8888 (Tunnel gpu25 → VM, läuft seit Dez 2026)
                                          │
gpu25 (192.168.0.37, Ubuntu, RTX 3090):  ▼
  hyoai-serve.py (Proxy, :8888) ──► statisch: ~/hyoai/out (Next.js-Statischer Export)
                               └──► /llm/* → gewell :8889 (Gemma-4 31B G32, Vision, MTP)
  parakeet-ASR läuft NICHT auf gpu25, sondern direkt auf der Uberspace-VM (:5092, CPU/ONNX int8)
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
| `asr/` | Parakeet TDT 0.6b v3 FastAPI-Service, OpenAI-kompatible `/v1/audio/transcriptions` (Whisper-API), ONNX int8 CPU; lokaler Zusatz: Eintrag `parakeet-primeline-de` in `MODEL_CONFIGS` | `kombrink@diphda:~/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai/` — upstream `groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai`; auf der VM ist `config.py` durch diese Fassung ersetzt (eine Datei) |
| `engine/` | gewell-Inferenz-Engine (C++/CUDA) | `gpu25:~/gewell-main/` — `leDissolution/gewell`, Stand identisch mit `origin/main` (`305b28c`); `build/` (556 MB) bleibt auf gpu25 |
| `auth/` | Nur `keys.example.json` — echte `keys.json` liegt auf gpu25 (`~/ai-buddy/auth/`, Mode 0600) und ist per `.gitignore` ausgeschlossen | `gpu25:~/ai-buddy/auth/` |
| `docs/` | `ai-buddy-README.md` (betriebsalte Fassung), `handoff/` (Machine-Migration, Samples, CUDA-Defekt-Fallstudie) | `gpu25:~/ai-buddy/` |
| `scripts/` | Deployment-Werkzeuge (`sync-to-gpu25.sh`, `start-asr-vm.sh` → `diphda:~/parakeet/start-asr.sh`) | — |

## Upstream-Remotes

| Komponente | Remote |
|---|---|
| ai-buddy (Betriebsskripte, Doku) | `github.com/katakombi/ai-buddy` |
| hyoai (Frontend) | `github.com/zenetys/hyoai` (origin), `github.com/katakombi/hyoai` (fork) |
| parakeet ASR | `github.com/groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai` |
| gewell (Engine) | `github.com/leDissolution/gewell` |

## Betriebliches Wissen (Snapshot 2026-12-05)

- **Uberspace-Backends** (VM diphda): `ai.kombrink.page/ → http:8888` (Tunnel zum Proxy),
  `ai.kombrink.page/parakeet → http:5092 --remove-prefix` (ASR). Ein toter
  `ai-test.kombrink.page`-Eintrag existiert noch.
- **Tunnel**: `autossh -N -R 0.0.0.0:8888:localhost:8888 kombrink@diphda.uberspace.de` von gpu25.
- **Parakeet-API**: `POST /parakeet/v1/audio/transcriptions` (OpenAI-Whisper-kompatibel);
  das `model`-Feld wird gegen `MODEL_CONFIGS` validiert — weglassen (= Default-Modell)
  oder einen registrierten Namen angeben, `whisper-1` gibt 400. Health:
  `GET /parakeet/health`. Loaded-Modell: `parakeet-primeline-de` (deutsch),
  Backend CPU int8. Modelle liegen auf der VM unter `~/parakeet/.../models/`
  (plus HF-Cache-Symlink) und sind hier bewusst nicht gespiegelt.
- **Proxy-Start** (gpu25): `hyoai-serve.py --listen-port 8888 --site ~/hyoai/out
  --config ~/hyoai/public/config.json --upstream-port 8889 --audio --mic
  --keys-file ~/ai-buddy/auth/keys.json` via `proxy/start-hyoai.sh` (Supervision),
  Engine via `proxy/start-gewell.sh`.
- **ASR-Service-Start** (VM diphda): `~/parakeet/start-asr.sh` — setzt die
  Speicher-Limits (`PARAKEET_ORT_INTRA_THREADS=3`, `PARAKEET_ORT_INTER_THREADS=1`,
  `PARAKEET_WAITRESS_THREADS=1`, `PARAKEET_USE_GPU=false`) und
  `PARAKEET_DEFAULT_MODEL=parakeet-primeline-de`; Quelle:
  `scripts/start-asr-vm.sh`. Python-Umgebung: `~/.micromamba/envs/parakeet`.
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
  `https://ai.kombrink.page/parakeet`) weiter — mit demselben Key-Gate wie
  `/llm` (Bearer `abk_…`). `mic.js` liest den Key aus `lc:config`
  (Einstellungen → Models → API key); ohne Key zeigt der Button einen Hinweis.
- **Modell**: `parakeet-primeline-de` — deutscher Fine-Tune von
  parakeet-tdt-0.6b-v3 (`Buttermilk03/parakeet-primeline-onnx`, ~930 MB int8,
  CC-BY-4.0; ~2,95 % WER Deutsch). Im HF-Cache der VM, per Symlink im
  Service-Modellverzeichnis registriert (`asr/parakeet_service/config.py`).
  Englisch per curl gemessen: funktioniert einwandfrei (JFK-Sample), ebenso
  Deutsch — beide Pfade (öffentlich `/parakeet` und proxy `/asr` mit Key).
- **Betriebshinweis**: Startete der Service ohne `PARAKEET_*`-Variablen, stirbt
er beim Laden (SIGKILL); das erklärt auch 502er am Mic-Button. immer
  `~/parakeet/start-asr.sh` auf der VM verwenden.
- **Audio-Anhänge**: Mit `--mic` transkribiert der Proxy `input_audio`-Parts
  in Chat-Requests (Base64 → Parakeet → `(Audio transcript)`-Textpart), bevor
  sie zu gewell gehen. Die `/props`-Ankündigung `modalities.audio` wird damit
  wahr. Latenz: ~2–3 s pro Anhang (der erste Token verzögert sich entsprechend).
- **Latenz/Speed auf der VM**: ohne die `PARAKEET_*`-Thread-Limits aus
  `scripts/start-asr-vm.sh` stirbt das Laden des Modells (SIGKILL) —
  `~/parakeet/start-asr.sh` starten, nicht roh `python server.py`.
- **Limitationen**: `getUserMedia` verlangt einen Secure Context — auf
  `http://192.168.0.37:8888` (LAN) ist der Mic blockiert, nutzbar nur über
  `https://ai.kombrink.page` (oder localhost). Der öffentliche `/parakeet`-
  pfad bleibt unkeyed bestehen; key-gated ist der neue `/asr`-Weg.
- **Rollback**: `HYOA_MIC=0 ./start-hyoai.sh` auf gpu25 — HyoAI-Quelltext und
  Build bleiben unberührt.

## Sync zurück in die Produktion

```bash
scripts/sync-to-gpu25.sh --dry-run   # erst prüfen
scripts/sync-to-gpu25.sh             # Proxy + Config nach gpu25:~/ai-buddy/
```

Das Skript überschreibt nur die Spiegelfile auf gpu25 (`~/ai-buddy/`), nie die
Modelle oder `keys.json`. Auf der VM diphda wird nichts verändert.