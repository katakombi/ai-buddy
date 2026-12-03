# Chat-UI (HyoAI) an gewell anbinden — Plan

Projekt-Wurzeldatei: dieses `TODO.md` liegt in `/home/holu/gewell-setup/`
(dem Betriebsordner zu gewell); der HyoAI-Clone kommt nach `/home/holu/hyoai`,
der dazugehörige Server-Proxy nach `/home/holu/gewell-setup/`.

## Entscheidungen (von dir bestätigt)

| Punkt | Entscheidung |
|---|---|
| Erreichbarkeit | `0.0.0.0:4118` (LAN), **ohne Auth** |
| Port UI | 4118 |
| Modelle | nur `gemma-4-31b-g32` |
| Bild-Upload | an |
| Tools | nur das eingebaute `clock`-Tool (Zeit/Datum), Tool-Genehmigung bleibt an |
| MCP | aus |
| Start | manuell (kein Autostart) |

## Wichtige Vorab-Erkenntnisse

- HyoAI ist **rein statisch** (Next.js static export, kein Backend): der Browser
  redet direkt mit der Inferenz-API.
- **gewell kann kein CORS** (kein `Access-Control-*` im Quellcode, keine Flag).
  Lösung: ein kleiner Python-Stdlib-Server liefert den UI-Build **und** paart
  `/llm` auf gewell → gleiche Origin, kein CORS nötig. Genau dieser Weg ist in
  der HyoAI-Doku vorgesehen (relative `baseUrl`).
- Node v22.22.1 und npm 9.2.0 sind installiert; `/home` hat ~32 GB frei
  (`npm install` kostet ~1 GB, `out/` ein paar MB).
- HyoAI speichert Unterhaltungen nur im Browser (`localStorage`).

## Aufgaben

### 1. HyoAI holen und bauen

- [x] `git clone --depth 1 https://github.com/zenetys/hyoai /home/holu/hyoai`
- [x] `npm install` in `/home/holu/hyoai` (npm-Cache nach `/home/holu/.npm`, Log
      nach `/home/holu/logs/hyoai-npm-install.log`)
- [x] `npm run build` → statisches `out/` (Log `~/logs/hyoai-build.log`),
      Dauer einige Minuten prüfen
- [x] Build-Inhalt prüfen: `out/index.html`, `out/_next/…`, `config.json` am Root

### 2. Modellkonfiguration

- [x] `config.json` am UI-Root mit nur einem Eintrag: `baseUrl: "/llm"`,
      `type: "openai"`, `model: "gemma-4-31b-g32"`, `streaming: true`,
      Bild-Unterstützung an, `mcp` weglassen, `appName: "gewell"`
- [x] Prüfen, ob `config.json` Sampling-Parameter pro Modell setzen kann
      (wegen `top_k 40` — +3 % Decode-Tempo); wenn ja dort setzen, wenn nein:
      Hinweis in die README, dass es in *Settings → Model parameters* einmalig
      eingetragen wird
- [x] Prüfen, wie HyoAI Bilder sendet (Data-URL in `image_url`) und dass
      `mm_processor_kwargs`/Soft-Token-Budget nicht gebraucht wird (gewell-
      Default 280 ist gesetzt)

### 3. UI-Server mit Same-Origin-Proxy

- [x] `/home/holu/gewell-setup/hyoai-serve.py` (nur Python-Stdlib):
      liefert `/home/holu/hyoai/out` statisch, paart `/llm/<pfad>` auf
      `127.0.0.1:8889/<pfad>` inkl. SSE-Durchreichung, `/health`-Endpunkt für
      den Proxy selbst, Bind `0.0.0.0:4118`, Header `Cache-Control` für `/_next/`
- [x] `/home/holu/gewell-setup/start-hyoai.sh` und `stop-hyoai.sh` im Stil von
      `start-gewell.sh`/`stop-gewell.sh` (PID `/tmp/hyoai-server.pid`, Log
      `/home/holu/logs/hyoai-server-<stamp>.log`, Preflight: Build vorhanden,
      Port frei, gewell-Port erreichbar)

### 4. Funktionstest

- [x] `curl -s http://127.0.0.1:4118/` liefert HTML, `/config.json` liefert die Konfiguration
- [x] `curl -s http://127.0.0.1:4118/llm/v1/models` zeigt `gemma-4-31b-g32`
- [x] Chat-Request über den Proxy (streamend) — Token-Häppchen kommen an
- [x] Bild-Request über den Proxy (Base64-JPEG, wie beim gewell-Test) → ~283 Prompt-Tokens
- [x] `clock`-Tool: in der UI aktivieren und Genehmigungsdurchlauf testen
      (läuft im Browser, braucht keine Server-Unterstützung); Anleitung notieren
- [ ] Browser-Check durch dich: `http://<ip>:8888`, Modell wählbar, Bilder hochladbar
- [ ] Audio-Anhang in der UI durchprobieren (der Proxy meldet Audio seit heute; gewell
      antwortet auf den `input_audio`-Teil mit HTTP 400 `must be a text part`)
- [ ] Rauchtest-Lücke: der Test schickt seine Parameter selbst, übersetzt also nicht
      über HyoAIs `buildChatBody`. Genau dadurch ist der `type`-Irrtum durch
      (`top_k`/`min_p`/`repeat_penalty` fielen nie raus). Ein Request, der die
      Feldnamen der Webui benutzt, wäre der eigentliche Test

### 5. Doku

- [x] neuer Abschnitt „Chat-UI (HyoAI)" in `/home/holu/gewell-setup/README.md`
      (Start/Stopp, Port, Modell, Bild-Upload, clock-Tool, Sampling-Tipp,
      Hinweis dass alles ohne Auth im LAN offen ist)
- [x] `TODO.md`-Ergebnisse und gemessene Werte nachtragen

## Ergebnisse (ausgeführt)

- [x] **Audio-Cap in `/props` vorgetäuscht:** `HYOA_AUDIO` (Standard an) gibt
      `--audio` ans Startskript, der Proxy meldet `modalities.audio: true`, die UI
      zeigt den Audio-Anhänger. gewell kann kein Audio und lehnt den Base64-
      `input_audio`-Teil mit HTTP 400 `messages[0].content[1] must be a text part`
      ab — Request kaputt, Server gesund. Bewusst eine Lüge, deshalb steht sie im
      Startbanner (`/props: … audio=True`) und in der Doku.


- [x] **npm 9.2.0 (Distro) kann nicht installieren**: Abbruch mit
      `Cannot read properties of null (reading 'edgesOut')` beim
      Peer-Dep-Aufloesen (vitest). Behoben durch ein eigenes npm 11.21.3 in
      `/home/holu/.npm-local`; alle npm-Aufrufe laufen damit.
- [x] **Build**: 969 Pakete / 925 MB `node_modules`, statischer Export `out/`
      9.7 MB, Build unter 1 Minute. Zwei Install-Skripte
      (`@parcel/watcher`, `@swc/core`) wurden von npm 11 nicht ausgefuehrt und
      werden fuer den statischen Export auch nicht gebraucht.
- [x] **Proxy/Server** `/home/holu/gewell-setup/hyoai-serve.py` +
      `start-hyoai.sh` / `stop-hyoai.sh` (PID `/tmp/hyoai-server.pid`,
      Log `~/logs/hyoai-server-*.log`). Test: `/` 200 (42.6 KB HTML), alle
      `_next`-Assets 200 mit immutable-Caching, `/config.json` ohne Cache,
      Pfad-Traversierung geblockt (404), `/llm/v1/models` zeigt
      `gemma-4-31b-g32`.
- [x] **Funktionstest ueber den Proxy**: streamender Chat 104 SSE-Haemppchen
      (Prefix-Cache-Treffer, usage-Felder kommen durch), Bild-Request 283
      Prompt-Tokens, **Tool-Calling mit gewell funktioniert**
      (`finish_reason: tool_calls`, Argument `{"timezone":"Europe/Berlin"}` fuer
      `current_time`).
- [x] gewell akzeptiert `stream_options.include_usage`, `top_k`, `tools`,
      `tool_choice`; abgelehnt (HTTP 400) werden u. a. nicht-null `presence_penalty`
      / `frequency_penalty`, `n != 1`, `logit_bias`, `store`, `modalities != ["text"]`.
      Die HyoAI-Probes `/props`, `/get_model_info`, `/get_server_info` laufen in
      0.6-1.4 ms auf 404 (kein Haengen), die UI zeigt darum keine
      Kontextgroessen-Anzeige.

- [x] **VRAM-Grenze des KV-Pools gemessen.** Mit `--kv-cache-gpu-mib 4096`
      (vom Nutzer gesetzt) stand GPU1 bei 24 070/24 576 MiB; Bildanfragen
      schlugen mit `generate local chunk RoPE kernel launch: out of memory` fehl.
      Bei 3072: Leerlauf 22 880 MiB, Spitze 23 274 MiB bei 104k-Prefill, Bilder
      mit 280 und 1120 Soft-Tokens laufen, Horizont 105 472 Token, Requests
      darueber werden mit HTTP 400 abgelehnt (kein Crash). Betrieb laeuft jetzt
      mit 3072; 4096 nur ohne Bildnutzung vertretbar.

- [x] **Chatbreite als Default (xlarge)** ueber dasselbe Verfahren: `uiDefaults.chatWidth`
      landet als Teil-Objekt in `lc:settings`, das HyoAI mit den Defaults merged.
      Simuliert: frischer Browser bekommt `{"chatWidth":"xlarge"}`, zweiter Laden
      ueberschreibt nichts, App-Merge laesst alle anderen Defaults heil.
- [x] **Skin-/Sprach-Defaults ueber den Proxy gesetzt.** HyoAI hat dafuer keine
      config.json-Schluessel, also liefert `hyoai-serve.py` aus dem Objekt
      `uiDefaults` in `config.json` (`skin warm`, `lang en`, `theme system`) ein
      Pre-Paint-Skript vor dem eigenen Boot-Skript von `index.html` ein. Es
      schreibt `lc:skin`, `lc:locale` und `theme` nur, wenn sie fehlen (neue
      Browser). Verifiziert: Reihenfolge im HTML ok, `node --check` ok,
      Simulation eines frischen Browsers ergibt warm/en/system. Der Quelltext von
      HyoAI bleibt unveraendert.
- [x] **Statische Antworten auf GET/HEAD beschraenkt** (PUT/POST auf `/config.json`
      antworteten mit 200, geschrieben wurde nichts) -> jetzt 405.

- [x] **SSE-Stall im Proxy behoben:** `resp.read(4096)` sammelt bei chunked
      Coding bis 4096 Bytes -> Locher bis 624 ms in der UI. Jetzt zeilenweise
      durchgereicht (max Luecke 58.9 ms, identisch zu direkt).
- [x] **`--stream-pace-ms` (Default 20) gegen MTP-Schuebe:** Frames laufen auf
      einem gleichmaessigen Takt, erstes Frame sofort. Gemessen 260 Token:
      median 0 -> 20.2 ms, max 68 -> 40 ms, Jitter 27.4 -> 16.3 ms,
      Schuebe median 2 -> 1. Zusatz ~0.5 s am Ende einer 5.5-s-Antwort.
      `HYOA_STREAM_PACE_MS=0` schaltet es ab.
- [x] **stop-hyoai.sh Fallback-Muster geankert** (`^python3 /pfad/hyoai-serve\.py`):
      ein unabgeankertes Muster hatte den aufrufenden Shell-Prozess getoetet,
      dessen Kommandozeile den Dateinamen nur enthielt.

- [x] **Skin-Default wurde nie gesetzt:** der Guard liess gespeicherte
      HyoAI-Defaults (`soft`, `medium`) als bewusste Wahl gelten, deshalb blieb
      `warm` aus. Jetzt werden `uiDefaults` durchgesetzt (mit Merge der
      Settings-Gruppen, `"enforce": false` als Opt-out). Imitiert verifiziert:
      Browser mit `lc:skin=soft` -> `warm`, Sampling bleibt; `enforce:false` +
      `forest` -> `forest`.
- [x] **Pacing zurueckgenommen (Default 0):** der hollprige Eindruck kam vom
      `read(4096)`-Sammelfehler im Proxy, nicht von MTP. Nach dem Fix ist der
      Proxy so schnell wie direkt (48-49 vs 43.5 tok/s), die Schuebe sind nur
      ~2 Token. `--stream-pace-ms` bleibt als Option.

- [x] **Globaler System-Prompt im Proxy:** `systemPrompt` in config.json (ohne
      Neustart wirksam, leer = aus), Modus `HYOA_SYSTEM_PROMPT_IF_ABSENT=1`,
      Header `x-gewell-system-prompt`. Verifiziert:SYSOK-Test, eigener Prompt,
      `kept` bei Duplikaten, Sprachumschaltung live ohne Neustart.

- [x] **Deutsche Oberfläche in HyoAI:** Katalog `messages/de.json` (876 Keys) von
      gewell uebersetzt, Werkzeug `translate-catalog.py` mit harter Validierung
      (Platzhalter, ICU-Plurale, `#`-Zahl) und Resume-Cache; 4 Quellendateien,
      7 Zeilen, Build mit TypeScript ok. `uiDefaults.lang = de`.
- [x] **`--only` im Uebersetzer ist gefaehrlich:** mit Auswahl schreibt das Skript
      nur die Auswahl als Katalog und ueberschreibt damit die komplette Datei.
      Vollstaendiges Assembly ohne `--only`stellt es aus dem Cache wieder her.

- [x] **Export-Archiv fuer die Zielmaschine (4090/5090):**
      /home/holu/gewell-hyoai-export-2026-12-02.zip (106 KB, 44 Dateien) mit
      HANDOFF.md (15 Abschnitte: Build-Fallen, Modell-IDs, KV-Formel, VRAM-
      Tabelle, Proxy-Verhalten, bekannte Defekte, Checkliste), restore.sh,
      Manifest mit SHA256, allen Skripten, HyoAI config + de.json + Patch,
      Proben (Startlog, /llm/props, KV-Metriken) und der sm_86-Fallstudie.
      Patch auf frischem HyoAI-Clone (a6c12c9) verifiziert.

- [x] **Konsolidierung: Repo `katakombi/ai-buddy` (public):**
      gewell-setup ist Unterordner davon, /home/holu/gewell-setup ist Symlink,
      hyoai/public/config.json zeigt auf ai-buddy/hyoai/config.json, globale
      Git-Identitaet gesetzt, stop-hyoai.sh loest den eigenen Pfad statt ihn
      hartzukodieren. Deutsche Lokalisierung upstream als PR zenetys/hyoai#7.

- [x] **API-Key-Zugang im Proxy (gewell bleibt ohne Auth):**
      `hyoai-serve.py --keys-file` mit `Authorization: Bearer` / `x-api-key`,
      401 mit `invalid_api_key`, Key-Verwaltung `buddy-keys.py`
      (add/remove/rotate/default/show), Default-Key wird in die ausgelieferte
      config.json injiziert (Datei auf Platte bleibt key-frei), Store ausserhalb
      des Repos (auth/keys.json, gitignoret), gewell jetzt auf 127.0.0.1.
      smoke-test.py prueft 401/200/Injektion: 15 Pruefungen, 0 Fehler.

- [x] **Globaler System-Prompt in die UI statt in die Leitung:** der
      config.json-Wert wird beim ersten Laden in `lc:settings` (Schluessel
      `systemPrompt`) gesedet, Hybrid-Marker `lc:buddy-prompt` entscheidet:
      frischer Browser wird gesetzt, eine eigene Fassung bleibt stehen
      (Marker `manual`), eine unangetastete folgt einer Aenderung in
      config.json. Serverseitige Injection laeuft nur noch ueber
      `--system-prompt`. war vorher falsch dokumentiert: HyoAI hat laengst ein
      globales Feld (Einstellungen -> Verhalten). smoke-test.py: 16 Pruefungen,
      0 Fehler.

- [x] **Werkzeuge standardmaessig an, Uhrzeit auf allow:** config.json
      `tools.enabledByDefault: true` (native, Uebersteuerung durch UI oder
      Unterhaltung gewinnt weiter, `resolveToolsDefault`), Richtlinie
      `clock/current_time: allow` als Seed in `lc:settings` -> `tools.policies`
      (kein config.json-Schema dafuer), Marker `lc:buddy-tools`, fremde
      Richtlinien bleiben erhalten. Der Tool-Pruefpunkt war mit 200 Token und
      Default-Temperatur auf `finish_reason=length` gelaufen; jetzt
      temperature=0 und 400 Token, drei Laeufe stabil. smoke-test.py:
      18 Pruefungen, 0 Fehler.

- [x] **Sampling-Defaults fuer gewell:** config.json `uiDefaults.sampling` und
      `.penalties` in HyoAIS CamelCase (`topK`, `minP`, `repeatPenalty`), vom
      Proxy in `lc:settings` gegossen. War noetig, weil `DEFAULT_SETTINGS`
      beide Gruppen leer laesst — vorher ging die Anfrage ohne jedes Sampling
      raus. Wertebereiche spiegeln die UI-Eingabefelder, `maxTokens: 0` wird
      abgelehnt, nicht-null `presencePenalty`/`frequencyPenalty` warnen (gewell
      antwortet 400). Neu: ein bewusst geleertes Feld/fremde Policy bleibt weg,
      der Marker unterscheidet jetzt "nie gesetzt" von "entfernt". Messung ueber
      den Proxy, 3 Läufe a 300 Token: 52.0 tok/s mit den Defaults, 50.0 ohne,
      50.0 mit top_k=40. smoke-test.py: 20 Pruefungen, 0 Fehler.

- [x] **Marker fuer fehlende Einstellungen entwertet:** das Seed-Skript
      beurteilte "lc:settings fehlt" pro Block einzeln, aber der Prompt-Block
      schreibt das Objekt selbst — die Folgebloecke hielten es damit fuer
      vorhanden und liessen Sampling und Richtlinien beim dokumentierten Reset
      (nur lc:settings loeschen) leer. Jetzt wird vor allen Bloecken ein
      Snapshot gemacht. Fall B der Simulation ist damit korrekt, alle 14
      Einzelfaelle unveraendert.

- [x] **Bereitstellungs-Generation `uiDefaults.version`:** Zahl oder Label in
      config.json, Marker `lc:buddy-version` im Browser, bei Ungleichheit ein
      einmaliger Zwangsdurchlauf ueber alle deklarierten Felder (auch
      `manual`-Prompt und geloeschte Richtlinien), `enforce:false` wird dabei
      uebergangen. Verglichen wird auf Ungleichheit, nicht auf groesser, damit
      ein Ruecksetzen auf einen frueheren Wert ebenfalls ausrollt. Zwei eigene
      Fehler beim Bauen: `import re` existierte nur innerhalb einer Funktion,
      das Modul-Level-`re.compile` waere beim Import hochgegangen (py_compile
      merkt das nicht), und `re.match` verankert nicht am Ende, wodurch
      `version="mit leerzeichen x"` durchgewinkt wurde — jetzt `fullmatch`.
      Acht Faelle plus zwei enforce-Faelle simuliert, smoke-test.py prueft die
      ausgelieferte Generation: 21 Pruefungen, 0 Fehler.

- [x] **`seedVersion` ist der erste Key in config.json:** erst in `uiDefaults`, dann
      daneben, jetzt oben — die Zahl beschreibt die Datei als Ganze, nicht einen
      Block darunter. Reine Schlüsselreihenfolge, der Proxy liest sie beim Namen,
      Wert bleibt 1, also kein Bump für existierende Browser.

- [x] **Selbst verschuldet und zurückgeholt:** beim Nachziehen dieses Punktes habe ich
      in einem Bash-Heredoc ein `open(p2, "w")` ohne anschließendes Schreiben
      stehen lassen — das kürzt `gewell-setup/TODO.md` auf 0 Byte, und weil das
      Skript mit `git add -A` commitete, lag die leere Datei eine Runde auf GitHub.
      Wiederhergestellt aus `git show HEAD~1:…`, 300 Zeilen, byte-identisch.
      Regel fürs nächste Mal: eine Datei nur mit `open(..., "w")` anfassen, wenn im
      selben Block definitiv geschrieben wird, und vor `git add -A` die Liste der
      geänderten Dateien lesen statt sie anzunehmen.

- [x] **`seedVersion` in die config-Wurzel verschoben:** die Generation stand in
      `uiDefaults`, deckt aber mit dem System-Prompt ein Feld ab, das in
      config.json ein Wurzelkey ist — ein Bereich, der weiter reicht als sein
      Platz, warf mehr Fragen auf als er sparete. Wurzelkey gewinnt; wer
      `uiDefaults.version` editiert, bekommt eine Warnung im Log und wird weiter
      gehoert. Der Wert bleibt 1, existierende Browser sehen darin keinen Bump.

## Discovered Tasks (gefunden und behoben)

- [x] **`/props` im Proxy implementiert** statt Faehigkeiten in `config.json` zu
      behaupten: `hyoai-serve.py --props` liefert `default_generation_settings.n_ctx`,
      `modalities.vision`, `chat_template_caps.supports_tool_calls`, `model_alias`,
      `total_slots`. Modelleintrag auf `type: llama.cpp` + `runtimeProps: true`
      umgestellt, `modalities` aus der Datei entfernt.
      Kontextgroesse wird aus gewells Gauge `gewell:kv_cache_capacity_bytes`
      (tier=gpu) abgeleitet: `(pool - 425 MiB Ring) / 26240 B/Token`, auf 256er-
      Seiten gerundet. Bei `--kv-cache-gpu-mib 4096` (vom Nutzer hochgesetzt):
      **146 432**, identisch zur Startup-Zeile `Single request tokens 146,432`.
      Manuell uebersteuerbar: `HYOA_CTX`, Slots-Meldung `HYOA_SLOTS`.
      Getestet nach Umstellung: llama.cpp-Parametersatz (top_k, min_p,
      repeat_penalty, dry_*), Reasoning medium, Bild-Request, clock-Tool.

## Discovered Tasks (gefunden und behoben)

- [x] **Antworten brachen bei 256 Token ab.** HyoAI sendet `max_tokens` nur bei
      gesetztem Feld, gewell defaultet dann auf 256 (`include/gewell/http_api.h:77`);
      das UI-Feld `-1` (unbegrenzt) haette ausserdem HTTP 400 ausgeloesst.
      `hyoai-serve.py` fuellt jetzt fehlende oder `-1`-Werte mit 2048 auf
      (`--max-tokens`, per `HYOA_MAX_TOKENS`), legt den Header
      `x-gewell-max-tokens` und wiederholt bei KV-Kapazitaets-Ablehnung mit 512
      bzw. 256. Verifiziert: 1136 Token bis `finish_reason: stop` ohne Angabe,
      63 940-Token-Prompt automatisch mit Cap 512 fertig beantwortet.

- [x] **Thinking/Reasoning eingerichtet.** gewell unterstuetzt Thinking sehr wohl
      (`reasoning_effort` none|low|medium|high, `chat_template_kwargs.enable_thinking`,
      `preserve_thinking`, Denktext via `reasoning_content`); HyoAI blendet es nur ohne
      deklariertes Fragment ein. `config.json` hat jetzt Reasoning-Stufen im
      Modellmenue, plus Thinking-Schalter: `thinking.on = {}` (leer, damit die Stufen-ID
      durchkommt) und `thinking.off = {reasoning_effort: none}` (unterdrueckt die Stufen-ID,
      der Schalter schaltet also wirklich aus). Damit sagt das Feld „Thinking support"
      jetzt ja (`supportsThinking` kommt aus dem thinking-Fragment, lib/config.ts:172-177).
      Gemessen: aus 304 Token / 3.5 s, an+niedrig 724/8.1 s, mittel 719/8.3 s,
      hoch 778/8.9 s (Denktext 1028-1086 Zeichen);
      `preserve_thinking` wird von gewell akzeptiert. Injizierter Cap auf 4096 erhoeht,
      weil der Denktext zu den Ausgabe-Tokens zaehlt.

## Risiken / Hinweise

- **Ohne Auth auf `0.0.0.0`**: jeder im LAN kann den Rechner als LLM benutzen
  (Port 4118 und 8889). Später nachrüstbar: Bind auf `127.0.0.1` + VPN/Firewall
  oder API-Key-Injektion im Proxy.
- `config.json` liegt offen im Web → keine API-Keys eintragen (bei nur lokalem
  Modell nicht nötig).
- HyoAI ist Build-vom-Netzwerk-abhängig (`npm install` zieht ~1 GB); bei
  Verbindungsabbruch erneut ausführen, `node_modules` bleibt stehen.
- Tools in HyoAI sind Browser-Tools (`clock`), unabhängig von gewells eigener
  Tool-Call-Syntax — gewell-seitiges Tool-Calling testen wir separat.
