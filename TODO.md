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
- [ ] HF-Cache-Repo `models--Buttermilk03--parakeet-primeline-onnx` per **Symlink**
      (nichts kopieren, nichts löschen) ins Service-Verzeichnis
      `~/parakeet/.../models/` leggbar machen, damit `HF_HOME=models/` es findet
- [ ] `asr/parakeet_service/config.py`: neuen Eintrag in `MODEL_CONFIGS` ergänzen
      (`parakeet-primeline-de` → hf_id `Buttermilk03/parakeet-primeline-onnx`,
      quantization `int8`), Doku-Kommentar ergänzen
- [ ] Verifizieren, dass `onnx_asr.load_model(...)` den Buttermilk03-Export
      (Dateinaming `encoder-model-int8.onnx`) mit `quantization="int8"` lädt;
      Eintrag ggf. anpassen (z. B. `quantization=None`)
- [ ] Service mit `PARAKEET_DEFAULT_MODEL=parakeet-primeline-de` starten
      (aktuell läuft er interaktiv per `python server.py`; Startbefehl + Restart
      im README dokumentieren, alten Prozess kontrolliert beenden)
- [ ] Test: deutsche Äußerung → korrektes Transkript; englische Äußerung → prüfen,
      ob vom Fine-Tune noch abgedeckt (sonst dokumentieren)

### 2. Proxy: ASR-Route, Key-Gate, Injektion (`proxy/hyoai-serve.py`)
- [ ] Flags: `--mic` (aktiviert alles), `--mic-dir` (default `<skript>/mic`),
      `--asr-url` (default `https://ai.kombrink.page/parakeet`),
      `--mic-max-seconds` (default 60)
- [ ] Route `/asr/<pfad>`: Forward (POST-Multipart + GET) zu `--asr-url` via
      `http.client`, nach dem Muster von `_upstream_try`; connect 5 s / read 120 s
- [ ] Key-Gate auf `/asr/*`: dieselbe Bearer-Prüfung wie `/llm` (bestehende
      Key-Validierung aus `buddy-keys.py`-Store wiederverwenden)
- [ ] Route `/mic/<datei>`: statisch aus `--mic-dir`, nur `mic.js`/`mic.css`,
      Pfad-Escape-guarded, `Content-Type: text/javascript`, `no-store`
- [ ] HTML-Injektion: bei `--mic` hinter das Defaults-Script
      `<script src="/mic/mic.js" defer data-asr="/asr/v1/audio/transcriptions"
      data-max-seconds="60" data-auth="1"></script>` setzen
      (Erweiterung der bestehenden `inject_defaults`-Stelle für `.html`)

### 3. `proxy/mic/mic.js` (neu, Vanilla JS, keine Dependencies)
- [ ] Composer-`textarea` finden (aria-label/Größe), Button absolut im Wrapper
      positionieren, Re-Attach per gedrosseltem `MutationObserver`
- [ ] Inline-Styles + SVG-Mikrofon-Icon; Zustände idle/recording(red+puls+Timer)/
      transcribing(spinner)/error; `aria-label`, `aria-pressed`, Touch-Target ≥ 44 px
- [ ] Aufnahme: `getUserMedia({audio:true})` + `MediaRecorder` (webm/opus);
      Toggle-Klick Start/Stopp; `Esc` bricht ab; Auto-Stop bei `data-max-seconds`
- [ ] Upload: FormData (`file`, `model=whisper-1`, `response_format=json`) an
      `data-asr`, `Authorization: Bearer` mit dem Key aus `lc:config`
      (Nutzer-Override, `models[].apiKey` des Default-Modells); ohne Key:
      Hinweis „API-Key in den Einstellungen hinterlegen"
- [ ] Insertion ohne Auto-Send: React-kompatibel via nativem Value-Setter +
      `input`-Event (bubbles), Einfügung an Cursor-Position mit Leerzeichen-Separator
- [ ] Fehlerfälle: Mikrofon verweigert, 401 (Key fehlt/falsch), ASR down,
      leeres Transkript — je deutlicher Status am Button, Textfeld bleibt unangetastet
- [ ] Secure-Context-Hinweis: unter LAN-`http://gpu25:8888` blockiert der Browser
      das Mikrofon (nur `localhost`/HTTPS ausgenommen) — in README dokumentieren

### 4. Proxy: Audio-Anhänge transkribieren (Zusatzfrage / `/props`-Capability)
- [ ] Im POST-Body-Pipeline-Schritt (neben `normalize_max_tokens`): wenn Body
      `"input_audio"` enthält und ASR aktiviert ist → JSON parsen, alle
      `{type:"input_audio"}`-Parts in `messages[].content[]` finden
- [ ] Pro Part: base64 dekodieren → intern an `--asr-url` posten (Loopback-intern,
      ohne separates Key-Gate, da der /llm-Request bereits authentifiziert war)
      → Part ersetzen durch `{type:"text", text:"(Audio-Transkript) …"}`
- [ ] Größen-Guard: Parts > ~20 MB base64 → `413` mit klarer JSON-Fehlermeldung
- [ ] Transkriptions-Fehler → `502` mit deutscher Fehlermeldung (kein stiller
      Ersatz-Text), damit der Nutzer das Problem sieht
- [ ] Latenz-Doku: Inline-Transkription verzögert den ersten Token um die
      ASR-Zeit (~1–5 s); `--audio`-Flag in `start-hyoai.sh` bleibt gesetzt,
      damit HyoAIs Attachment-Gate offen bleibt

### 5. Betrieb, Tests, Doku
- [ ] `proxy/start-hyoai.sh`: `--mic`, `--asr-url` (per `HYOA_*`-Variable schaltbar)
      ergänzen; VM-Service-Startbefehl mit `PARAKEET_DEFAULT_MODEL` dokumentieren
- [ ] `proxy/smoke-test.py`: Checks für `GET /mic/mic.js` (200, JS-Type),
      `GET /asr/health` (durchgereichte Parakeet-Health), `/asr` ohne Key → 401
- [ ] `README.md`: Abschnitt „Spracheingabe" (Architektur, Modell, Keys,
      Restart-Prozeduren, known limitations)
- [ ] End-to-End-Test auf `https://ai.kombrink.page`: Button sichtbar, deutsche
      Sprachnotiz → Transkript im Feld, Audio-Anhang → transkribiert → Antwort von
      Gemma; LAN-Test `http://192.168.0.37:8888` (Mic wegen Secure Context erwartet
      blockiert, /asr per curl mit Key testbar)
- [ ] Commit in `main` (proxy-Änderungen, mic.js, Tests, Doku); ASR-Config-Change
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