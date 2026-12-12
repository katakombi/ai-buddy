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
| `config/` | Produktive HyoAI-`config.json` (einzige Quelle für Konfiguration; Live-Deployment per `scripts/sync-to-gpu25.sh --with-live-config`) | `gpu25:~/ai-buddy/hyoai/` und `gpu25:~/hyoai/public/config.json` |
| `frontend/` | HyoAI-Quelltext als **Git-Subtree** von `zenetys/hyoai` bei Tag `v1.9.0` plus deutscher Locale als Overlay-Commit (`messages/de.json`, 911 Schlüssel, und Locale-Plumbing in `types/settings.ts`, `lib/i18n.ts`, `types/plugin.ts`, `lib/url.ts`, `app/layout.tsx`) | Upstream-Merges per `git subtree pull --prefix=frontend hyoai-upstream <tag> --squash` (der initiale Import war gesquasht, ein normaler Pull scheitert sonst mit „unrelated histories"; Remote `hyoai-upstream` zeigt auf `zenetys/hyoai`); Deployment nach `gpu25:~/hyoai/` per Build + rsync |
| `asr/` | Parakeet TDT 0.6b v3 FastAPI-Service, OpenAI-kompatible `/v1/audio/transcriptions` (Whisper-API), ONNX int8 CPU; lokaler Zusatz: Eintrag `parakeet-primeline-de` in `MODEL_CONFIGS` | `gpu25:~/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai/` als systemd-User-Service; auf diphda sind Service und Modell am 2026-12-05 entfernt — upstream `groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai` |
| `engine/` | gewell-Inferenz-Engine (C++/CUDA) | `gpu25:~/gewell-main/` — `leDissolution/gewell`, Stand identisch mit `origin/main` (`305b28c`); `build/` (556 MB) bleibt auf gpu25 |
| `auth/` | Nur `keys.example.json` — echte `keys.json` liegt auf gpu25 (`~/ai-buddy/auth/`, Mode 0600) und ist per `.gitignore` ausgeschlossen | `gpu25:~/ai-buddy/auth/` |
| `docs/` | `ai-buddy-README.md` (betriebsalte Fassung), `handoff/` (Machine-Migration, Samples, CUDA-Defekt-Fallstudie) | `gpu25:~/ai-buddy/` |
| `scripts/` | Deployment-Werkzeuge (`sync-to-gpu25.sh`, `parakeet.service` → `gpu25:~/.config/systemd/user/`, `start-asr-vm.sh` → historisch `diphda:~/parakeet/start-asr.sh`) | — |

## Upstream-Remotes

| Komponente | Remote |
|---|---|
| ai-buddy (Betriebsskripte, Doku) | `github.com/katakombi/ai-buddy` |
| hyoai (Frontend) | `github.com/zenetys/hyoai` (Upstream, im Repo als Remote `hyoai-upstream`); `github.com/katakombi/hyoai` (historischer Fork, v1.7.3 + Locale-Branch, seit dem Subtree-Umzug nur Archiv) |
| parakeet ASR | `github.com/groxaxo/parakeet-tdt-0.6b-v3-fastapi-openai` |
| gewell (Engine) | `github.com/leDissolution/gewell` |

## Betriebliches Wissen (Snapshot 2026-12-05)

- **Uberspace-Backends** (VM diphda): `ai.kombrink.page/ → http:8888` (Tunnel zum Proxy).
  Der Legacy-Backend-Eintrag `ai.kombrink.page/parakeet → http:5092` wurde am
  2026-12-05 abgeschaltet (antwortet 404); zugleich wurden `~/parakeet`,
  `~/parakeet.broken`, der HF-Hub-Cache und `~/logs/parakeet.log` gelöscht.
  Ein toter `ai-test.kombrink.page`-Eintrag existiert noch.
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
  Python-Umgebung: `~/venvs/parakeet` (seit 2026-12-12 Python 3.14, onnx-asr
  0.12.0, onnxruntime 1.32 CPU, numpy 2.5.5, `audioop-lts` — `audioop` wurde
  mit Python 3.13 aus der Stdlib entfernt). Die alte Fassung auf diphda wurde am 2026-12-05 entfernt
  (Verzeichnisse und HF-Cache gelöscht); `scripts/start-asr-vm.sh` bleibt als
  historisches Dokument bestehen.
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
  pfad wurde am 2026-12-05 abgeschaltet (404); key-gated ist der `/asr`-Weg.
- **Rollback**: `HYOA_MIC=0 ./start-hyoai.sh` auf gpu25 — HyoAI-Quelltext und
  Build bleiben unberührt.

## Bildgenerierung (Stub-Tool)

Erster Ausbaustufe der Bildgenerierung: Ein Tool-Call liefert ein Stub-Bild,
bevor echter Generator angebunden wird. Architektur festgelegt 2026-12-05:

- **Tool-Route:** Der Proxy hostet einen handgeschriebenen Minimal-MCP-Server
  (Streamable-HTTP-JSON-RPC: `initialize`, `tools/list`, `tools/call`,
  Session-Header, `GET` = 405) unter `/mcp` — same-origin, ohne Key-Gate, weil
  MCP-Header im Browser ausgeliefert würden und keinen geheimen Key tragen
  können. Für einen echten Generator später absichern (Rate-Limit/Session-Token).
- **Tool:** `generate_image` nimmt `prompt` (Pflicht) und optionalen Bild-Input
  (`image.data` Base64/Data-URL oder `image.url`) — die Form einer Chatanfrage,
  damit die später echte Anbindung nur den Stub ersetzt. Hyoai meldet das Tool
  über den `mcp.servers`-Eintrag in `config.json` (`id: images`, `url: /mcp`);
  Aufrufe laufen durch die Hyoai-Tool-UI mit Approval (Default: fragen).
- **Async-Muster:** blockierender MCP-Call mit Live-Tool-UI (Runner-Limit 60 s);
  im Proxy liegt die Job-Struktur (`ImageJobs`: id, prompt, image, status, url)
  schon vor. Tool-Result-Text enthält den Markdown-Bildlink `/img/<id>.png`.
- **Bild-View:** HyoAI rendert Tool-Result-Markdown als untrusted (Bilder nur als
  Link). Das injizierte Skript `proxy/imgview/imgview.js` fängt Klicks auf
  `/img/*` ab und öffnet eine Lightbox mit Bild **und Download-Link**
  (`?download=1` setzt `Content-Disposition: attachment`); ESC/Backdrop schließen.
- **Stub-Bild:** `proxy/img/stub.png`, erzeugt per `scripts/make-stub-png.py`
  (reiner Python-PNG-Writer, 512×512, ~5,6 KB).
- **Backend flux (seit 2026-12-05):** `--image-backend flux` (Default über
  `start-hyoai.sh`, Rollback `HYOA_IMAGE_BACKEND=stub`) bindet das flux3-klein-
  Studio auf gpu25 (`/home/holu/flux3-klein/flux3-klein-studio`, uvicorn auf
  eigenem Port 7866). Der Tool-Call gibt sofort eine Job-ID zurück; ein
  Orchestrator-Thread (`proxy/fluxctl.py`) orchestriert den VRAM-Tanz:
  strata-IDLE abwarten → `POST /v1/vram` mit `{"reserve_mib": 11264}` (strata
  gibt damit ~11 GB frei, Expert-Cache schrumpft) → Studio-Subprocess starten
  und health-pollen → `POST /api/generate` (multipart, optional Bild-Input) →
  Job-Poll → Bildbytes in `proxy/img/<id>.png` kopieren → Studio stoppen →
  Reserve auf 512 zurücksetzen (immer, auch bei Fehlern). Genau ein Job zur
  Zeit; Timeouts für alle Warte-Schleifen. Das Studio-.venv läuft seit
  2026-12-12 auf Python 3.14 (vorher 3.12, von `apt autoremove` zerlegt —
  siehe „Boot-Persistenz" unten); `setup.sh` wurde entsprechend von
  `python3.12 -m venv` auf `python3 -m venv` gepatcht; der pydantic-Pin in
  der Studio-`requirements.txt` wurde auf 2.14.4 angehoben (pydantic-core
  2.33.2 hat keine cp314-Wheels). Die 17-GB-Modelle unter `models/` waren
  nicht betroffen. Außerdem liest `fluxctl.py` jetzt beide Metrics-Schemata:
  strata 0.1.78 meldet flach `engine.vram_free_mib` statt verschachtelt
  `engine.vram.*` und den Reserve-Wert nur als Echo der POST-Antwort auf
  `/v1/vram`; die Restore-Verifikation nutzt diesen Echo (mit Fallback auf
  die Metrics für ältere strata-Builds).
- **Bild-Input für Edits:** Das Tool akzeptiert `image` als `data` (base64 oder
  data-URL) oder als `url`. Modell-Echos relativer `/img/...`-Links werden
  gegen die Site-Base aufgelöst (Host-Header des MCP-Requests, `X-Forwarded-
  Proto` für das Schema), data-URIs im `url`-Feld werden dekodiert statt
  gefetcht; der SSRF-Guard (kein Loopback/privat) bleibt. Fehlermeldungen
  nennen die fehlgeschlagene URL, und jeder Call loggt
  `generate_image call: ... image arg: ...` für die Diagnose. Einschränkung:
  hyoai schickt Bild-Anhänge ans Modell als data-URI; MB-große base64-Echos
  sprengen das 4096-Token-Limit, echte Photo-Edits brauchen daher später eine
  Proxy-seitige Anhänge-Übergabe statt eines Modell-Echos.
- **Viewer-Polling:** `imgview.js` pollt `GET /img/<id>.json` (status/phase/
  seed/error) und zeigt bis zum Done den deutschen Phasentext aus
  `strings.de.json`; Download-Link erst bei Done.
- **Inline-Swap:** Ein MutationObserver watched den Chat, pollt jeden
  `/img/<id>.png`-Link und ersetzt ihn, sobald das Job `done` ist, durch ein
  echtes `<img>` — Feedback ohne Klick. Baut React den Link später neu auf
  (Konversationswechsel), tauscht der Observer wieder. Die Lightbox lässt
  sich von Link und Inline-Bild öffnen und öffnet nach dem Schließen korrekt
  erneut (Fix: die `overlay`-Variable wurde beim Schließen nicht geleert).
  Der Swap überspringt bewusst den Download-Link der Lightbox selbst. Solange
  die Lightbox offen ist, bleibt die Inline-Kopie per `body.aib-img-open`
  ausgeblendet und der Hintergrund fast deckend (85 % Schwarz): sonst war man
  mit einem hellen, versetzten Zweitelexemplar konfrontiert („doppeltes Bild“).
  Solange das Job pending ist, ersetzt der Link seine Blocktext-Zeile durch
  eine Shimmer-Pill „Bild wird erzeugt: <url>“; wird das Job failed oder
  timeoutet, kehrt der Originaltext zurück.
- **Gemessen (2026-12-05, gpu25):** kompletter Zyklus ~24 s (shrink 5 s,
  Studio-Cold-Start aus dem Page-Cache, 16 Steps, restore sofort); Bild
  1024×1024 ~1,4 MB; strata danach wieder bei reserve 512 / 9767 Slots.
- **Rate-Limit:** `/mcp` ist offen (die MCP-Header aus `config.json` liegen im
  Browser und können daher keinen Geheimnis-Key tragen); deshalb zählt pro IP
  ein fixes Fenster von 6 `tools/call`-Messages pro Stunde, danach HTTP 429
  mit JSON-RPC-Fehler -32029. Gezählt werden nur echte Generierungen; die IP
  kommt aus `X-Forwarded-For` (Uberspace setzt das Header, verifiziert
  2026-12-05); jeder `tools/call` wird mit der berechneten IP geloggt.
  Schalter im Start-Skript: `HYOA_MCP_RATE` (Default 6, `0` = aus) und
  `HYOA_MCP_EXEMPT` (kommagetrennte IPs ohne Limit; Default ist die
  Egress-IP des Maintainers zum Testen — bei Wechsel der IP anpassen).
- **Rollback:** `HYOA_IMAGE_GEN=0 ./start-hyoai.sh` auf gpu25; der Config-Eintrag
  `mcp.servers` kann separat entfernt werden.
- **Falle 1:** Ein Modell-Eintrag mit `"mcpServers": []` schließt ALLE MCP-Server
  aus (leere Liste = Scope ohne Mitglieder, `undefined` = alle). Der Feldwert war
  aus dem gemma4-Eintrag entfernt.
- **Falle 2:** Ein gespeichertes Config-Override kann so ein leeres `mcpServers`
  für ein Modell festhalten und schlägt die korrigierte Server-Config — der
  Hinweis „Diesem Modell nicht angeboten“ erscheint dann im Composer.
  Abhilfe: Einstellungen → Konfiguration (Raw-Editor) die Zeile entfernen, oder
  Einstellungen → Daten das Override zurücksetzen.
- **Test:** Smoke-Test prüft initialize/tools/list/tools/call, Stub-PNG,
  Download-Header, Job-Statusroute und 404 auf fremde IDs; Headless-E2E
  (Chromium) hat den ganzen Weg geprüft: Modell ruft Tool → Link → Lightbox
  mit Polling-Fortschritt → fertiges Bild (flux-E2E: Fuchs im Schnee,
  1024×1024) mit Download.

## Sync zurück in die Produktion

```bash
scripts/sync-to-gpu25.sh --dry-run   # erst prüfen
scripts/sync-to-gpu25.sh             # Proxy + Config nach gpu25:~/ai-buddy/
```

Das Skript überschreibt nur die Spiegelfile auf gpu25 (`~/ai-buddy/`), nie die
Modelle oder `keys.json`. Auf der VM diphda wird nichts verändert.
### Boot-Persistenz der Dienste (gpu25)

Alle vier gpu25-Dienste laufen als User-S systemd-Units (Linger=yes, starten
also schon vor dem Login nach dem Reboot): `parakeet.service` (ASR),
`gewell.service` und `hyoai-proxy.service` (beide über die `--supervise`-Loops
der Start-Skripte im Vordergrund) sowie `strata.service`
(`strata launch --preset "Qwen4 35B MoE UD-IQ4_XS 256K"`, Preset-Name mit
Leerzeichen muss quoted bleiben; die Unit braucht `RemainAfterExit=yes` plus
`ExecStop=strata launch --stop`, weil `strata launch` die Runtime detached
übergibt und mit 0 endet — ohne `RemainAfterExit` tötet systemd beim "Erfolg"
den frischen Runtime-Cgroup mit. Liveness daher per HTTP-Health auf 8890
prüfen, nicht per `systemctl is-active`, das immer "active (exited)" meldet.) Templates liegen in `scripts/*.service`;
Deploy: `scp scripts/<unit> gpu25:.config/systemd/user/ &&
systemctl --user daemon-reload && systemctl --user enable --now <unit>`.

**Incident 2026-12-10/12 (`apt autoremove` entfernte python3.12):** Am
2026-12-10 08:08 entfernte `apt autoremove` (als User `holu`) `python3.12`
einschließlich `python3.12-venv` und der Libs — Ubuntu 26.04 führt nur noch
Python 3.14. Die venvs von parakeet (`~/venvs/parakeet`) und
flux3-klein-studio (`~/flux3-klein/flux3-klein-studio/.venv`) waren gegen 3.12
gebaut → kaputte Symlinks → `parakeet.service` im 203/EXEC-Crash-Loop,
fluxctl konnte das Studio nicht starten (Bildgenerierung tot). Die
gelaufenen Prozesse überlebten über die bereits gelöschten, aber noch offenen
Binaries — der Reboot 08:21 legte den Schaden erst frei. Fix am 2026-12-12:
beide venvs auf Python 3.14 neu gebaut; alle Pins lösten auf cp314 auf,
einzige Ausnahme parakeets `numpy<2` (entschärft, onnxruntime 1.32 läuft mit
numpy 2.x). Lehre: venvs auf ein **nicht**-Default-System-Python gepinnt
brechen bei autoremove; das Default-`python3` ist davon geschützt.
Flux hat bewusst keine systemd-Unit — es startet on-demand pro Job durch
`fluxctl.py`; dort fehlte also kein Dienst, nur das venv.
