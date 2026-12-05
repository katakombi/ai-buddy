# TODO

## Goal
Zentralisierung aller AIBuddy-Quelltexte (Proxy, Frontend, ASR, Engine, Config/Doku) in einem
Monorepo unter `/home/holu/Projects/aibuddy` — nur Sources, keine Modelle/Blobs/Build-Artefakte.

## Tasks

### 1. Monorepo-Grundgerüst
- [ ] `git init` in `/home/holu/Projects/aibuddy`, Branch `main`
- [ ] `.gitignore` anlegen (Modelle, `node_modules/`, `out/`, `build/`, `__pycache__/`, Secrets wie `keys.json`, `*.wav`-Testdaten)
- [ ] Verzeichnisstruktur anlegen: `proxy/`, `frontend/`, `asr/`, `engine/`, `config/`, `docs/`, `scripts/`

### 2. Import: ai-buddy-Repo (inkl. offener Änderungen)
- [ ] Arbeitsstand von `holu@192.168.0.37:~/ai-buddy/` per rsync übernehmen (ohne `.git/`, ohne `auth/keys.json`)
- [ ] Uncommitted Stand der drei Dateien (`gewell-setup/hyoai-serve.py`, `gewell-setup/start-gewell.sh`, `hyoai/config.json`) ist damit automatisch enthalten
- [ ] Inhalt nach `proxy/` (aus `gewell-setup/`) und `config/` + `docs/` (aus `hyoai/`, `handoff/`) gliedern

### 3. Import: hyoai-Frontend-Quelltext
- [ ] Source von `holu@192.168.0.37:~/hyoai/` per rsync nach `frontend/` (Ausschlüsse: `node_modules/`, `out/`, `.git/`, `.next/`, Lockfiles behalten)
- [ ] Verifizieren: Branch-Info `add-german-locale` / Fork `katakombi/hyoai` in README festhalten

### 4. Import: parakeet-ASR-Service
- [ ] Source von `kombrink@kombrink.page:~/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai/` nach `asr/` (Ausschlüsse: `models/` 640 MB, `.git/`, `__pycache__/`, `*.wav`, `parakeet.png`)
- [ ] Upstream-Remote `groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai` in README dokumentieren

### 5. Import: gewell-Engine-Quelltext
- [ ] Source von `holu@192.168.0.37:~/gewell-main/` nach `engine/` (Ausschlüsse: `build/`, `.git/`, große Vendor-Binaries)
- [ ] Stand notieren: identisch mit `origin/main` von `leDissolution/gewell` (Commit `305b28c`)

### 6. Projekt-Dokumentation & Deploy-Skripte
- [ ] `README.md` (deutsch): Architekturdiagramm, Komponentenübersicht, Upstream-Remotes, Deployment-Weg zurück auf gpu25/diphda
- [ ] `scripts/sync-to-gpu25.sh`: rsync der relevanten Teile (Proxy, Config) zurück auf den KI-Server, mit Trockenlauf-Option
- [ ] Betriebliches Wissen aus den Analysen festhalten: Uberspace-Backends (`ai.kombrink.page` → :8888, `/parakeet` → :5092), autossh-Tunnel, Parakeet-API (`/v1/audio/transcriptions`, OpenAI-kompatibel)

### 7. Abschluss
- [ ] Initial-Commit des kompletten Bestands
- [ ] Endkontrolle: keine Secrets (`keys.json`), keine Modelle/Blobs im Repo (`du`-Check, `git ls-files`-Stichprobe)

## Notes
- Nur Sources zentralisieren — Modelle (`~/models/gewell/*` auf gpu25, `models/` auf diphda) und Build-Blobs bleiben auf den Servern.
- `auth/keys.json` (0600) gehört bewusst NICHT ins Repo; nur `keys.example.json`.
- Deployment-Richtung ist bislang immer gpu25 → Produktivbetrieb; dieses Repo wird künftige Quelle der Wahrheit, Rück-Sync per Skript (Task 6).
- Sprach-Einbau (Parakeet ins Frontend) ist Folgearbeit aus dieser Analyse, nicht Teil dieses Imports.