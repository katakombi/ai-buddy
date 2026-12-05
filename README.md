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
| `proxy/` | `hyoai-serve.py` (Proxy), Start/Stopp/Benchmark-Skripte, `buddy-keys.py`, Betriebsdoku (`README.md`), Entstehungshistorie (`TODO.md`) | `gpu25:~/ai-buddy/gewell-setup/` (Arbeitsstand inkl. offener Änderungen, `--audio`-Flag) |
| `config/` | Produktive HyoAI-`config.json`, deutscher UI-Katalog `messages/de.json` (876 Schlüssel), Locale-Patch, Übersetzungs-Cache | `gpu25:~/ai-buddy/hyoai/` |
| `frontend/` | HyoAI-Quelltext (Next.js, v1.7.3) inkl. Branch-Info | `gpu25:~/hyoai/` — Fork von `zenetys/hyoai`, deutscher Locale auf Branch `add-german-locale`, gepusht zu `katakombi/hyoai` |
| `asr/` | Parakeet TDT 0.6b v3 FastAPI-Service, OpenAI-kompatible `/v1/audio/transcriptions` (Whisper-API), ONNX int8 CPU | `kombrink@diphda:~/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai/` — upstream `groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai`, VM-Stand unmodifiziert |
| `engine/` | gewell-Inferenz-Engine (C++/CUDA) | `gpu25:~/gewell-main/` — `leDissolution/gewell`, Stand identisch mit `origin/main` (`305b28c`); `build/` (556 MB) bleibt auf gpu25 |
| `auth/` | Nur `keys.example.json` — echte `keys.json` liegt auf gpu25 (`~/ai-buddy/auth/`, Mode 0600) und ist per `.gitignore` ausgeschlossen | `gpu25:~/ai-buddy/auth/` |
| `docs/` | `ai-buddy-README.md` (betriebsalte Fassung), `handoff/` (Machine-Migration, Samples, CUDA-Defekt-Fallstudie) | `gpu25:~/ai-buddy/` |
| `scripts/` | Deployment-Werkzeuge (`sync-to-gpu25.sh`) | — |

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
- **Parakeet-API**: `POST /parakeet/v1/audio/transcriptions` (OpenAI-Whisper-kompatibel,
  `model=whisper-1` wird akzeptiert); Health: `GET /parakeet/health`. Loaded-Modell:
  `parakeet-tdt-0.6b-v3`, Backend CPU int8. Modelle (640 MB) liegen auf der VM unter
  `~/parakeet/.../models/` und sind hier bewusst nicht gespiegelt.
- **Proxy-Start** (gpu25): `hyoai-serve.py --listen-port 8888 --site ~/hyoai/out
  --config ~/hyoai/public/config.json --upstream-port 8889 --audio --keys-file ~/ai-buddy/auth/keys.json`
  via `proxy/start-hyoai.sh` (Supervision), Engine via `proxy/start-gewell.sh`.
- **Keys**: `proxy/buddy-keys.py add|list|rotate|remove|show` verwaltet die
  Proxy-Keys; gewell selbst bleibt unauthentifiziert auf Loopback.

## Sprach-Eingabe (nächster Schritt)

Parakeet spricht die OpenAI-Whisper-API → das Frontend kann den Endpoint
`https://ai.kombrink.page/parakeet/v1/audio/transcriptions` direkt als STT-Backend
nutzen. Der Proxy hat bereits ein `--audio`-Flag (in `proxy/hyoai-serve.py`);
die Frontend-Integration (Mikrofon-Button in HyoAI) steht noch aus.

## Sync zurück in die Produktion

```bash
scripts/sync-to-gpu25.sh --dry-run   # erst prüfen
scripts/sync-to-gpu25.sh             # Proxy + Config nach gpu25:~/ai-buddy/
```

Das Skript überschreibt nur die Spiegelfile auf gpu25 (`~/ai-buddy/`), nie die
Modelle oder `keys.json`. Auf der VM diphda wird nichts verändert.