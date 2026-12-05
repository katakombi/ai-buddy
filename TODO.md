# TODO — Mic-Button & Parakeet-Spracheingabe

## Goal
Spracheingabe im AIBuddy-Chat: ein per Proxy injizierter Mic-Button (HyoAI-Quelltext
bleibt unverändert), transkribiert mit dem deutschen Parakeet-Fine-Tune
(`Buttermilk03/parakeet-primeline-onnx`) auf der Uberspace-VM; zusätzlich werden
Audio-Anhänge im Proxy transkribiert, damit die `modalities.audio`-Ankündigung
unter `/props` tatsächlich funktioniert.

## Entscheidungen (abgestimmt)
- Mehrsprachig/Deutsch: deutsches Fine-Tune `parakeet-primeline` (bereits vollständig
  auf der VM gecacht, ~930 MB int8) wird Standard-ASR-Modell.
- Bedienung: Toggle-Klick (Start/Stopp), **kein** Auto-Send — Transkript landet
  editierbar im Textfeld.
- `/asr` ist **key-gated** (bearer `abk_…`, gleiches Gate wie `/llm`).
- Audio-Anhänge: Proxy interception von `input_audio`-Parts → Parakeet → Text-Part.

## Tasks

### 1. Deutsches ASR-Modell auf der VM (diphda) bereitmachen
- [x] HF-Cache-Repo `models--Buttermilk03--parakeet-primeline-onnx` per **Symlink**
      (nichts kopieren, nichts löschen) ins Service-Verzeichnis
      `~/parakeet/.../models/` leggbar machen, damit `HF_HOME=models/` es findet
- [x] `asr/parakeet_service/config.py`: neuen Eintrag in `MODEL_CONFIGS` ergänzen
      (`parakeet-primeline-de` → hf_id `Buttermilk03/parakeet-primeline-onnx`,
      quantization `int8`), Doku-Kommentar ergänzen
- [x] Verifizieren, dass `onnx_asr.load_model(...)` den Buttermilk03-Export
      (Dateinaming `encoder-model-int8.onnx`) mit `quantization="int8"` lädt;
      Eintrag ggf. anpassen (z. B. `quantization=None`)
- [x] Service mit `PARAKEET_DEFAULT_MODEL=parakeet-primeline-de` starten
      (aktuell läuft er interaktiv per `python server.py`; Startbefehl + Restart
      im README dokumentieren, alten Prozess kontrolliert beenden)
- [x] Test: deutsche Äußerung → korrektes Transkript (fehlerfrei, ~2 s Inferenz)
- [x] Englische Äußerung geprüft — JFK-Sample via curl, beide Pfade
      (öffentlich + /asr mit Key): einwandfrei; im README dokumentiert

### 2. Proxy: ASR-Route, Key-Gate, Injektion (`proxy/hyoai-serve.py`)
- [x] Flags: `--mic` (aktiviert alles), `--mic-dir` (default `<skript>/mic`),
      `--asr-url` (default `https://ai.kombrink.page/parakeet`),
      `--mic-max-seconds` (default 60)
- [x] Route `/asr/<pfad>`: Forward (POST-Multipart + GET) zu `--asr-url` via
      `http.client`, nach dem Muster von `_upstream_try`; connect 5 s / read 120 s
- [x] Key-Gate auf `/asr/*`: dieselbe Bearer-Prüfung wie `/llm` (bestehende
      Key-Validierung aus `buddy-keys.py`-Store wiederverwenden)
- [x] Route `/mic/<datei>`: statisch aus `--mic-dir`, nur `mic.js`/`mic.css`,
      Pfad-Escape-guarded, `Content-Type: text/javascript`, `no-store`
- [x] HTML-Injektion: bei `--mic` hinter das Defaults-Script
      `<script src="/mic/mic.js" defer data-asr="/asr/v1/audio/transcriptions"
      data-max-seconds="60" data-auth="1"></script>` setzen
      (Erweiterung der bestehenden `inject_defaults`-Stelle für `.html`)

### 3. `proxy/mic/mic.js` (neu, Vanilla JS, keine Dependencies)
- [x] Composer-`textarea` finden (aria-label/Größe), Button absolut im Wrapper
      positionieren, Re-Attach per gedrosseltem `MutationObserver`
- [x] Inline-Styles + SVG-Mikrofon-Icon; Zustände idle/recording(red+puls+Timer)/
      transcribing(spinner)/error; `aria-label`, `aria-pressed`, Touch-Target ≥ 44 px
- [x] Aufnahme: `getUserMedia({audio:true})` + `MediaRecorder` (webm/opus);
      Toggle-Klick Start/Stopp; `Esc` bricht ab; Auto-Stop bei `data-max-seconds`
- [x] Upload: FormData (`file`, `model=whisper-1`, `response_format=json`) an
      `data-asr`, `Authorization: Bearer` mit dem Key aus `lc:config`
      (Nutzer-Override, `models[].apiKey` des Default-Modells); ohne Key:
      Hinweis „API-Key in den Einstellungen hinterlegen"
- [x] Insertion ohne Auto-Send: React-kompatibel via nativem Value-Setter +
      `input`-Event (bubbles), Einfügung an Cursor-Position mit Leerzeichen-Separator
- [x] Fehlerfälle: Mikrofon verweigert, 401 (Key fehlt/falsch), ASR down,
      leeres Transkript — je deutlicher Status am Button, Textfeld bleibt unangetastet
- [x] Secure-Context-Hinweis: unter LAN-`http://gpu25:8888` blockiert der Browser
      das Mikrofon (nur `localhost`/HTTPS ausgenommen) — in README dokumentieren

### 4. Proxy: Audio-Anhänge transkribieren (Zusatzfrage / `/props`-Capability)
- [x] Im POST-Body-Pipeline-Schritt (neben `normalize_max_tokens`): wenn Body
      `"input_audio"` enthält und ASR aktiviert ist → JSON parsen, alle
      `{type:"input_audio"}`-Parts in `messages[].content[]` finden
- [x] Pro Part: base64 dekodieren → intern an `--asr-url` posten (Loopback-intern,
      ohne separates Key-Gate, da der /llm-Request bereits authentifiziert war)
      → Part ersetzen durch `{type:"text", text:"(Audio-Transkript) …"}`
- [x] Größen-Guard: Parts > ~20 MB base64 → `413` mit klarer JSON-Fehlermeldung
- [x] Transkriptions-Fehler → `502` mit klarer Fehlermeldung (kein stiller
      Ersatz-Text); Meldung englisch gemäß Sprachpolicy, nicht deutsch
- [x] Latenz-Doku: Inline-Transkription verzögert den ersten Token um die
      ASR-Zeit (~1–5 s); `--audio`-Flag in `start-hyoai.sh` bleibt gesetzt,
      damit HyoAIs Attachment-Gate offen bleibt

### 5. Betrieb, Tests, Doku
- [x] `proxy/start-hyoai.sh`: `--mic`, `--asr-url` (per `HYOA_*`-Variable schaltbar)
      ergänzen; VM-Service-Startbefehl mit `PARAKEET_DEFAULT_MODEL` dokumentieren
- [x] `proxy/smoke-test.py`: Checks für `GET /mic/mic.js` (200, JS-Type),
      `GET /asr/health` (durchgereichte Parakeet-Health), `/asr` ohne Key → 401
- [x] `README.md`: Abschnitt „Spracheingabe" (Architektur, Modell, Keys,
      Restart-Prozeduren, known limitations)
- [x] End-to-End-Test auf `https://ai.kombrink.page` (API-Ebene: smoke-test
      24/24, input_audio → `(Audio transcript)` → Gemma-Antwort verifiziert): Button sichtbar, deutsche
      Sprachnotiz → Transkript im Feld, Audio-Anhang → transkribiert → Antwort von
      Gemma; LAN-Test `http://192.168.0.37:8888` (Mic wegen Secure Context erwartet
      blockiert, /asr per curl mit Key testbar)
- [x] Commit in `main` (proxy-Änderungen, mic.js, Tests, Doku); ASR-Config-Change
      separat committen und per rsync auf die VM spielen (einzige Datei, die dorthin
      geht — ohne Löschung anderer Inhalte)

## Notes
- HyoAI-Quelltext und `out/`-Build bleiben unangetastet; alles läuft über
  Laufzeit-Injektion (analog zum Systemprompt-Seeding) — Rollback = `--mic` weglassen.
- Auf beiden Servern wird nichts gelöscht; Services werden nur kontrolliert neu
  gestartet, wo es ohne/neu nicht geht (ASR-Service: Modellwechsel; Proxy: Flags).
- `primeline` ist auf Deutsch fine-getuned (Basis v3, Englisch sollte erhalten sein,
  wird in Task 1 gemessen); `language`-Parameter des Service wird bewusst verworfen.
- Der öffentliche `/parakeet`-pfad auf Uberspace bleibt bestehen (unkeyed); der
  key-gated Weg ist `/asr` über den Proxy. Optional kann der Backend-Eintrag später
  entfernt werden — entscheidet der Nutzer, nicht im Scope.
- Latenz auf der VM: 20 Kerne, int8; kurze Clips ~1–3 s (`bench.py` für Messungen).
## Offen (nach Wunsch des Nutzers, später)

- [ ] Mic-Button-Platzierung weiter optimieren (aktuell: links neben der
      Send-Button-Gruppe, vertikal zentriert) — „geht fürs erste, später,
      wenn der Rest gelöst ist" (2026-12-05)
- [ ] Audio-Anhang-Output prüfen: kleine WAV-Datei wird korrekt transkribiert,
      aber die Modell-Antwort wirkt „ein bisschen weird" — prüfen, ob der
      `(Audio transcript)`-Marker, der Systemprompt oder das Modell selbst
      interferieren (2026-12-05)

## Nachtrag: Push-to-Talk (2026-12-05)

- [x] Mic-Button-Zweiter Modus: gedrückt halten (ab 400 ms) aktiviert
      Push-to-Talk; beim Loslassen wird transkribiert und der Send-Button
      sofort geklickt (wartet kurz bei beschäftigtem Modell — Label-Check
      `Senden`/`Send` vs. `Generierung stoppen`/`Stop generation` —, sonst
      bleibt das Transkript im Feld). Click-Toggle unverändert (kein
      Auto-Send), Keyboard-Aktivierung über den Click-Listener erhalten,
      `pointercancel` verwirft die PTT-Aufnahme, 60-s-Cap sendet im PTT-Modus.
      Headless-getestet (Chromium, Fake-Mikrofon, gestubbter `/asr`):
      Toggle ohne Auto-Send, PTT mit Auto-Send (POST
      `/llm/v1/chat/completions`, Eingabefeld geleert), Pill-Hinweis
      „Loslassen zum Senden".
- [x] Mobile/Touch: Tap = Toggle, Halten = PTT per Touch-Pointer; dazu
      Touch-Event-Fallback für Browser ohne Pointer-Events, Window-Release-
      Safety-Net (Pointer-Capture kann auf Mobile versagen), Press-Feedback
      (`:active`-Scale) und Halo-Ring + Zeit-Pille während der Aufnahme als
      Sichtbarkeits-Feedback. Headless per CDP-Touch im 390×844-Viewport
      verifiziert (Tap ohne Auto-Send, Hold mit Auto-Send). Nutzer-Report
      2026-12-05: Hold und Halo-Ring auf dem Handy funktionieren.

## Nachtrag: ASR-Migration nach gpu25 mit User-Systemd (2026-12-05)

Hintergrund: der parakeet-Dienst auf diphda starb erneut still (Log endet
15:09 ohne Fehlerspur). Uberspace-7-Stack auf diphda kann kein
User-Systemd (systemd 219, Manager startet nicht, Linger wirkungslos);
gpu25 hat systemd 259 mit laufendem User-Manager und Linger=yes.

- [x] Quelle `asr/` per rsync nach `gpu25:~/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai/`
      (ohne `__pycache__`/`temp_uploads`), Venv `~/venvs/parakeet` (Python 3.12,
      onnx-asr 0.12.0, onnxruntime 1.32 CPU, fastapi/uvicorn/multipart/waitress).
- [x] Modell `Buttermilk03/parakeet-primeline-onnx` per Stream-Relay
      (tar `-h` gegen den HF-Blob-Symlink-Store von diphda) nach
      `gpu25:.../models/` kopiert (891 MB, Byte-größe der Onnx-Dateien geprüft).
- [x] User-Unit `scripts/parakeet.service` deployet
      (`gpu25:~/.config/systemd/user/parakeet.service`), `enable --now`,
      `Restart=always`/`RestartSec=5`, Logs via `journalctl --user -u
      parakeet.service`. Kill-Test: SIGKILL auf den Main-PID ⇒ neuer PID in
      ≤10 s, Health 200.
- [x] Proxy umgestellt: `HYOA_ASR_URL`-Default in `start-hyoai.sh` jetzt
      `http://127.0.0.1:5092` (kein Uberspace-Hopf mehr im ASR-Pfad), deployed,
      Smoke-Test 24/24, DE- und EN-Transkription über `/asr` verifiziert.
- [x] Offene Entscheidung erledigt (Nutzer-Anweisung 2026-12-05):
      `uberspace web backend del ai.kombrink.page/parakeet` (antwortet jetzt 404)
      und Aufräumen auf diphda: `~/parakeet`, `~/parakeet.broken`,
      `~/.cache/huggingface/hub` (parakeet-exklusiv) und `~/logs/parakeet.log`
      gelöscht. Die frühere Regel „nichts löschen" gilt für diese Pfade nicht
      mehr; sonst bleibt sie bestehen.
