# gewell auf GPU1 — Gemma 4 31B G32 (ConvRot + GPTQ)

Engine: **gewell** aus `github.com/leDissolution/gewell` (Stand `main`,
Commit `305b28c` — enthält den Fix für den sm_86-MTP-Bug, siehe unten)
Modell: **`gemma4-31b-g32-v1`** (`LeDissolution/Gemma-4-31B-it-Gewell_G32`)
Karte: **RTX 3090 #1** · Endpunkt: **`http://<host>:8889/v1`** (ohne Auth)

## Pfade

| | |
|---|---|
| Engine (Default) | `/home/holu/gewell-main/build/gewell` |
| Engine (Release 0.3.0, Fallback) | `/home/holu/gewell-0.3.0/build/gewell` |
| Modell-Bundle | `/home/holu/models/gewell/gemma4-31b-g32/` (`weights.gwt` 20 231 729 152 B, `vision.safetensors` 603 492 576 B) |
| MTP-Assistent (W8) | `/home/holu/models/gewell/gemma4-31b-assistant-w8/model.safetensors` |
| cuDNN-Runtime (nur Build/Audio-Turm) | `/home/holu/gewell-0.3.0/.venv/lib/python3.14/site-packages/nvidia/cudnn/lib` |
| Skripte (verbindlich, Git) | `/home/holu/ai-buddy/gewell-setup/` — Repo `katakombi/ai-buddy` |
| Skripte (Kompatibilitaetspfad) | `/home/holu/gewell-setup/` ist ein Symlink darauf |
| Chat-UI (HYOAI) | `/home/holu/hyoai` (Build: `out/`), served auf `0.0.0.0:$HYOA_PORT` (Standard **8888**) |
| Logs | `/home/holu/logs/gewell-server-*.log`, `gewell-metrics-*.csv`, `gewell-perf-*.md`, `gewell-mtp-stats-*.jsonl` |

## Wo die Dateien wirklich liegen (Git)

Alles Betriebseigene liegt im Repo **`katakombi/ai-buddy`** (public), Arbeits-
verzeichnis `/home/holu/ai-buddy`, Branch `main`. Diese Skriptmappe ist der
Unterordner `gewell-setup/` davon; `/home/holu/gewell-setup` ist nur ein
Symlink darauf, damit alle bestehenden Pfade, PID-Dateien und Log-Zeilen
unveraendert bleiben.

| verbindliche Datei | Symlink darauf |
|---|---|
| `/home/holu/ai-buddy/gewell-setup/…` | `/home/holu/gewell-setup` |
| `/home/holu/ai-buddy/hyoai/config.json` | `/home/holu/hyoai/public/config.json` |

Damit gibt es genau eine `config.json`; sie wird ohne Neubauen gelesen
(`hyoai-serve.py` liefert sie `no-store`). Der HyoAI-Quelltext liegt separat in
`/home/holu/hyoai` (Fork `katakombi/hyoai`, Upstream `zenetys/hyoai`); die
deutsche Lokalisierung ist als PR #7 upstream und zusätzlich als
`ai-buddy/hyoai/patches/german-locale.patch` abgelegt.

Aendern und nachziehen:

```bash
cd /home/holu/ai-buddy
git status --short && git diff            # vor jedem Eingriff
git add -A && git commit -m "…" && git push
```

Beide Startskripte loesen ihren eigenen Ordner ueber `dirname $0`, funktionieren
also aus jeder Lage. Die Stopp-Skripte erkennen laufende Prozesse an dem Pfad,
aus dem sie selbst gestartet wurden — beide Startarten zeigen daher auf dieselbe
Instanz.

## Ports und was erreichbar ist

| Port | Dienst | Standard-Bindung | Bedeutung |
|---|---|---|---|
| **8888** | `hyoai-serve.py` (UI + `/llm`-Proxy) | `0.0.0.0` | **der einzige Port, der nach aussen dient** (Port-Forwarding von der externen VM laeuft auf 8888) |
| 8889 | `gewell` (API, kein Auth) | `127.0.0.1` | Proxy-Upstream; nur lokal erreichbar, `GEWELL_HOST=0.0.0.0` macht ihn netzwerkoffen |
| 8890 | frei gehalten | — | im `legacy`-Modus ware das der Upstream-Port von gewell, der Greedy-Proxy saesse dann auf 8889. Achtung: aktuell belegt Strata diesen Port |

Der Port-Forward von aussen kann also nur die UI treffen. gewell laeuft deshalb
standardmaessig auf loopback — es hat gar keine Authentifizierung.

## Zugang: API-Keys im Proxy (gewell selbst bleibt ohne Auth)

gewell hat keinerlei Authentifizierung und bindet auf `127.0.0.1:8889`; ans Modell
kommt nur, wer den Proxy auf 8888 benutzt. Die Seite ist oeffentlich, jeder darf
sie laden — aber ohne gueltigen Key fragt sie das Modell nicht. Mit `--keys-file`
verlangt der Proxy jeden `/llm`-Aufruf (auch `/props` und `/v1/models`) mit einem
OpenAI-artigen Schluessel, `Authorization: Bearer abk_…` oder `x-api-key:`.
Fehlend oder falsch: `401` mit `code: "invalid_api_key"`.

```bash
./buddy-keys.py list
./buddy-keys.py add laptop          # pro Geraet oder Person ein eigener Schluessel
./buddy-keys.py rotate laptop       # alter Key -> ab der naechsten Anfrage 401
./buddy-keys.py remove laptop
./buddy-keys.py show laptop         # Wert noch einmal anzeigen
```

Ausgefuehrt wird es aus diesem Ordner (`./buddy-keys.py …`) oder mit absolutem
Pfad; es ist nicht im PATH. Beide Seiten — Skript und Proxy — zeigen auf
`~/ai-buddy/auth/keys.json`. Wer den Ort verschieben will, setzt `AI_BUDDY_KEYS`
(das das Skript liest) oder `HYOA_KEYS_FILE` (das der Startskript liest, mit
`AI_BUDDY_KEYS` als Rueckfall): ein Wert fuer beide, denn ein Key im falschen
Store ist ein Key, den der Proxy nicht kennt. `add` und `list` drucken den
aufgeloesten Pfad, das ist die schnelle Kontrolle.

Der Schluessel wird **einmal pro Geraet von Hand eingetragen**: Einstellungen ->
Modelle -> "API key" (maskiertes Feld). HyoAI legt ihn im localStorage genau
dieses Browsers ab (als `lc:config`-Override) und sendet ihn bei jedem API-Aufruf
mit. Skripte setzen den Header selbst.

Der Proxy liefert nirgends einen Schluessel aus — weder in `config.json` noch in
ausgeliefertem HTML. Ein Key, den beim Laden der Seite jeder bekommt, ist keine
Zugangskontrolle, sondern eine Einladung; genau das war der Fehler der ersten
Version. Der Store liegt in `/home/holu/ai-buddy/auth/keys.json` (Modus 0600,
**nicht in git**, Vorlage ist `auth/keys.example.json`) und wird per mtime-Cache
gelesen, ein `add`/`remove`/`rotate` wirkt also ab der naechsten Anfrage ohne
Neustart. Falls ein Key rausgerutscht ist: `rotate`, dann in den betroffenen
Geraeten neu eintragen.

## Selbsttest

```bash
./smoke-test.py                    # 13 Pruefungen, ~10 s
./smoke-test.py --quick            # ohne Bild- und Langkontext-Pruefung
```

Prueft: Erreichbarkeit beider Dienste, Chat direkt und stromend durch den Proxy,
die zwei Injektionen (`x-gewell-max-tokens`, `x-gewell-system-prompt`), `/llm/props`
inkl. Abgleich der gemeldeten Kontextlaenge mit den KV-Metriken, `reasoning_effort`,
Tool-Aufrufe, Bildanfragen und ein langes Prefill. Exit-Code 0 nur wenn alles
harte bestanden ist — nach jedem Neustart und nach jedem Skript-Pull laufen lassen.

## Bedienen

```bash
/home/holu/gewell-setup/start-gewell.sh      # startet gewell (nohup) + Metrics-Sampler
/home/holu/gewell-setup/stop-gewell.sh       # SIGTERM, sauberer Shutdown
/home/holu/gewell-setup/bench-gewell.sh      # Prefill/Decode-Messung + Report in ~/logs
curl -s http://127.0.0.1:8889/health
curl -s http://127.0.0.1:8889/metrics | head
tail -f "$(ls -t /home/holu/logs/gewell-server-*.log | head -1)"
```

Wichtig: **`LD_LIBRARY_PATH` auf das cuDNN-Verzeichnis im `.venv`** ist nötig
(`libcudnn.so.9`); das erledigt `start-gewell.sh` automatisch (es fällt auf
`gewell-0.3.0/.venv` zurück, wenn der Tree kein eigenes `.venv` hat).

### Chat-UI (HYOAI)

```bash
/home/holu/gewell-setup/start-hyoai.sh    # UI auf http://<host>:4118
/home/holu/gewell-setup/stop-hyoai.sh
curl -s http://127.0.0.1:4118/healthz     # Proxy selbst, gesund?
```

HYOAI ist eine reine Browser-App, der Build liegt in `/home/holu/hyoai/out`.
gewell schickt **keine CORS-Header**, deshalb liefert `hyoai-serve.py` den
Build und paart `/llm` auf `127.0.0.1:8889` — gleiche Origin, kein CORS. Die
Modelliste steht in `/home/holu/hyoai/public/config.json` und wird **ohne
Neubau** ausgeliefert (Änderung -> Browser-Neuladen). Nach einem `npm run build`
ist `out/` frisch; `config.json` bleibt erhalten.

- Modell: `gemma-4-31b-g32` über `baseUrl: "/llm"`, Typ `vllm` (nur dieser Typ
  sendet `top_k`, das gewell versteht; `min_p` und `repetition_penalty`
  ignoriert gewell stillschweigend).
- **`presence_penalty` / `frequency_penalty` müssen 0 bleiben** — gewell
  antwortet sonst mit HTTP 400 „not supported yet".
- Bild-Upload ist an (`modalities.image`); gewell-Default 280 Soft-Tokens.
- Datum/Uhrzeit: das eingebaute `clock`-Werkzeug (`current_time`) im Composer
  mit dem Schraubenschlüssel aktivieren. Getestet: gewell antwortet korrekt mit
  `finish_reason: tool_calls` und `{"timezone":"Europe/Berlin"}`.
- MCP ist aus (`mcpServers: []`), Chunking aus lassen (gewell hat kein
  `/tokenize`). Kontextgroesse kann die UI nicht erfragen (gewell hat kein
  `/props`), Requests ueber 64 512 Token lehnt gewell mit HTTP 400 ab.
- **Lange Antworten / `max_tokens`:** HyoAI sendet `max_tokens` nur, wenn das Feld
  in *Settings → Sampling → Max tokens* gesetzt ist; gewell sonst `max_tokens = 256`
  (Default aus `include/gewell/http_api.h`) und kappt die Antwort stillschweigend.
  Der Proxy fuellt deshalb eine fehlende oder `-1`-Angabe mit **2048** auf
  (`HYOA_MAX_TOKENS=…`, `0` schaltet es ab) und antwortet mit dem Header
  `x-gewell-max-tokens`. Reicht der Platz nicht (Prompt nahe am Horizont), lehnt
  gewell mit HTTP 400 und der Proxy versucht automatisch 512 und 256 — der
  Praefill sitzt dann im Prefix-Cache, der zweite Versuch ist billig.
  Gemessen: ohne Angabe 1136 Token bis `finish_reason: stop`; Prompt mit 63 940
  Token -> Cap 2048 abgelehnt, automatisch 512 benutzt, Antwort fertig.
  Empfohlen bleibt, das Feld in der UI sichtbar auf z. B. 2048 zu stellen.
- Sampler/Einstellungen (`temperature 0.6`, `top_p 0.95`, `top_k 40`) werden
  einmalig in *Settings → Model parameters* gesetzt und im Browser gespeichert.
- Update der UI: `cd /home/holu/hyoai && git pull && /home/holu/.npm-local/bin/npm
  install && /home/holu/.npm-local/bin/npm run build` (das npm des Systems, 9.2.0,
  bricht mit `Cannot read properties of null (reading 'edgesOut')` ab — deshalb
  `/home/holu/.npm-local`).

Tunebar per Umgebungsvariablen: `GEWELL_HOME`, `GEWELL_MODE`, `GEWELL_GPU`,
`GEWELL_PORT`, `GEWELL_KV_GPU_MIB`, `GEWELL_KV_CPU_MIB`, `GEWELL_MAX_BATCH`,
`GEWELL_MTP_DEPTH`, `GEWELL_PREFILL_BATCH_TOKENS`, `GEWELL_IMAGE_MAX_SOFT_TOKENS`.

## Modi

| `GEWELL_MODE` | Konfiguration | when |
|---|---|---|
| `mtp1` (Default) | MTP-Tiefe 5, `--max-batch 1` → voller 64k-Horizont pro Anfrage | wie früher llama.cpp single-slot, beste Einzel-Request-Latenz |
| `mtp` | MTP-Tiefe 5, `--max-batch 2` (Horizont sinkt auf ~44k) | zwei Clients gleichzeitig |
| `batch` | MTP aus, `--max-batch 2` | nur noch als Vergleich nötig |
| `legacy` | 0.3.0-Release-Build + greedy-erzwingender Proxy (`gewell-serialize.py`) | nur mit dem alten Build ohne Fix |

## Der sm_86-MTP-Bug (behoben)

Symptom in 0.3.0: jeder Request mit `temperature > 0` starb, sobald MTP aktiv
war — `guard batch MTP proposal: no kernel image is available for execution on
the device` (HTTP 500 + Prozess-Exit), unabhängig von MTP-Tiefe, KV-Format und
Concurrency. Ursache: `copy_safe_token` war ein `inline __global__` im Header und
damit in mehreren Übersetzungseinheiten definiert; die `sm_120a`-only-Version
gewann beim Linken, also fehlte das `sm_86`-Bild. Der Autor hat das mit
`305b28c "Fix copy_safe_token ODR fatbin mismatch on non-SM120 MTP proposals"`
behoben (Issue mit Repro-Paket: `/home/holu/gewell-mtp-sm86-issue.zip`).

Hausinterne Diagnose-Helfer (falls so etwas wieder auftritt):
`objarch.sh` und `kerneldiff.sh` im Issue-Verzeichnis vergleichen die
Fatbin-Architekturen pro Objektdatei.

## Tempo (gemessen, RTX 3090 GPU1, MTP-Tiefe 5)

| Szenario | Ergebnis |
|---|---|
| Decode `temperature 0.6` ohne `top_k` | **49.8 tok/s** (3 Läufe: 50.3 / 50.1 / 49.1) |
| Decode `temperature 0.6` mit `top_k 40` | **51.3 tok/s** (53.1 / 51.5 / 49.3) |
| Decode greedy | 49.4 tok/s |
| Decode ohne MTP (`batch`) | 31.7–32.5 tok/s |
| Zwei Requests parallel, `--max-batch 1` | 47.5 + 20.8 tok/s |
| Zwei Requests parallel, `--max-batch 2` | 24.4 + 26.1 tok/s (≈50 gesamt) |
| Prefill kalt | 1 014 tok/s (9.5k) · 702–713 tok/s (59k–64k) |
| Prefill Prefix-Cache-Treffer | TTFT 0.014–0.023 s |
| Bild 1200×1800 | 283 Prompt-Tokens, 1.1–1.7 s |

**`top_k` setzen lohnt sich** (Autorenhinweis: Gemmas Vokabular hat ~262k
Einträge, das Sortieren pro Token kostet; hier +3 %, bei höherer MTP-Tiefe
mehr). Empfohlene Client-Einstellungen: `temperature 0.6, top_k 40, top_p 0.95`.

## Thinking / Reasoning

gewell **kann** Thinking (`docs/http-api.md:68-71`): `chat_template_kwargs.enable_thinking`,
`preserve_thinking` und `reasoning_effort` (`none|low|medium|high`), der Denktext kommt
als `reasoning_content` zurück. HyoAI zeigt den Schalter bei den eingebauten Typen
grundsätzlich nicht an, solange kein `thinking`- oder `effort`-Fragment deklariert ist —
die Meldung „kein Thinking" war also eine Konfigurationsaussage, keine Prüfung.

In `config.json` sind deshalb **Thinking-Schalter und Reasoning-Stufen zusammen** deklariert —
die Kombination ist nicht egal, HyoAI mischt erst das `thinking`-Fragment und danach die Stufe:

```json
"thinking": { "on": {}, "off": { "reasoning_effort": "none" } },
"effort": { "default": "medium",
            "levels": [ { "id": "low",    "label": "Niedrig" },
                        { "id": "medium", "label": "Mittel" },
                        { "id": "high",   "label": "Hoch" } ] }
```

- `on` bleibt ein **leeres Objekt**: nur wenn das Fragment kein `reasoning_effort` setzt, schickt
  HyoAI die Stufen-ID (`low|medium|high`) an gewell.
- `off` setzt `reasoning_effort: "none"`, und weil dann schon ein Wert im Body steht,
  unterdrückt HyoAI die Stufen-ID — der Schalter kann also wirklich ausschalten.
- Stufen ohne `body`, damit sie nicht gegen den Schalter gewinnen.
- Das Info-Feld **„Thinking support"** in der Modell-Info sagt jetzt **ja**
  (`supportsThinking` leitet sich aus dem `thinking`-Fragment ab, `lib/config.ts:172-177`).

Gemessen (Rechenaufgabe, über den Proxy):

| Zustand | Body | Ergebnis |
|---|---|---|
| Thinking aus | `reasoning_effort: none` | 304 Token, kein Denktext, 3.5 s |
| an, Niedrig | `low` | 724 Token, 1028 Zeichen Denktext, 8.1 s |
| an, Mittel | `medium` | 719 Token, 1020 Zeichen, 8.3 s |
| an, Hoch | `high` | 778 Token, 1086 Zeichen, 8.9 s |

Der Denktext zählt zu den Ausgabe-Tokens und zum Kontext, deshalb ist der injizierte
Cap auf 4096 (`HYOA_MAX_TOKENS`) gesetzt.

Optional, nicht eingeschaltet: früher Denktext mit zurückschicken
(`chat_template_kwargs.preserve_thinking: true`, von gewell akzeptiert und getestet) —
kostet Kontext, hilft aber bei mehrstufigen Werkzeug-Abläufen.

## VRAM (gemessen, `nvidia-smi -i 1`)

| Konfiguration | belegt | frei |
|---|---:|---:|
| Default (MTP an, KV 2048 MiB, max-batch 1) | 21 916 MiB | 2 660 MiB |
| ohne MTP | 21 220 MiB | 3 356 MiB |

Startup-Log (`server_kv_capacity`): Gewichte auf Gerät 16.22 GiB
(`embed_tokens` 2.62 GiB im Host-RAM), Vision W8 576.6 MiB, Assistent W8
459.8 MiB, Local-Ring 425 MiB pro Ausführung, MTP-Staging 5.16 MiB,
Global-KV 6.41 MiB pro 256-Token-Seite, **Single request tokens 64,512**.

Kontext-Horizont bei fp8/fp8: 1024 MiB → 23.5k · 1536 → 44k · 2048 → 64.5k ·
3072 → 105k · 4096 → 146k. Darüber wird mit HTTP 400 abgelehnt, nicht gekürzt.

## KV-Pool, Kontext und die VRAM-Grenze (gemessen, RTX 3090 24 GiB)

Der KV-Pool ist der einzige große Hebel für den Kontext, und er teilt sich die
Karte mit Bild-Prefill. Gemessen bei `--max-batch 1`, `--mtp-depth 5`, fp8 KV:

| `--kv-cache-gpu-mib` | GPU1 im Leerlauf | Spitze unter Last | frei | Kontext/Request |
|---:|---:|---:|---:|---:|
| 2048 | 21 916 MiB | 21 916 MiB | ~2.6 GiB | 64 512 |
| **3072** (empfohlen) | 22 880 MiB | **23 274 MiB** (104k-Prefill) | ~1.3 GiB | **105 472** |
| 4096 | 24 070 MiB | OOM | ~0.5 GiB | 146 432 |

**4096 ist zu viel**, sobald Bilder im Spiel sind: Bildanfragen mit 280
Soft-Tokens schlugen intermittierend mit `generate local chunk RoPE kernel
launch: out of memory` fehl, 1120 Soft-Tokens sicher (`cudaMalloc: out of
memory`). Der Server überlebt das (Request wird abgebrochen, `/health` bleibt
ok), aber die Antwort fehlt. Bei 3072 laufen Bild mit 280 **und** 1120
Soft-Tokens, und ein 103 991-Token-Prompt braucht 85 s (663 tok/s kalt,
Prefix-Cache halbiert es).

Requests über dem Horizont lehnt gewell sauber ab (HTTP 400, `prompt and output
budget exceed the configured GPU KV capacity of 105…`), kein Absturz.

Der Proxy meldet die jeweils laufende Zahl in `/props` — nach jeder Änderung von
`GEWELL_KV_GPU_MIB` zeigt die UI also den neuen Kontext, ohne dass etwas an der
Konfiguration der UI geändert werden muss.

### `--kv-cache-cpu-mib` (Host-Prefix-Cache, Standard 0 = aus)

Das ist **nicht** der Kontext, sondern die **kalte Stufe des Prefix-Caches in
System-RAM**. Läuft der GPU-KV-Pool voll, werden ungenutzte Checkpoints erst
gedünnt (redundante, nie wiederverwendete Periodic-Einträge) und dann per
Prioritäts-CLOCK (low → normal → high, Neueinträge zuerst) verdrängt; was noch
in den CPU-Pool passt, wird dorthin **gespillt**, der Rest fällt weg. Beim
Wiederbenutzen desselben Präfix wird der Checkpoint zurück aufs GPU geladen
(`cpu_to_gpu`), statt den Prompt neu zu berechnen.

Kontrolliert wird das von drei Flags:

| Flag | Default | Wirkung |
|---|---:|---|
| `--kv-cache-cpu-mib` | 0 | RAM-Budget für verdrängte KV-Checkpoints |
| `--kv-cache-index-mib` | 512 | Host-Index + Seiten-/Owner-Metadaten dazu |
| `--kv-checkpoint-interval-tokens` | 8192 | Abstand der Periodic-Checkpoints (0 = aus) |

Der Horizont ändert sich dadurch **nicht** — ein Prompt über der GPU-Kapazität
bleibt HTTP 400, egal wie groß der CPU-Pool ist. Die 8 GiB sind ganz normale
(ungepinnte) RAM-Puffer; sichtbar im Prozess-RES. Blick in den Cache:
`curl -s localhost:8889/v1/cache/stats` (Auslastung beider Stufen, Checkpoints,
Seiten) und `curl -s localhost:8889/v1/cache/index` (Einzelheiten je Checkpoint).

Nach den 100k-Testläufen hier: CPU-Stufe **6.81 GiB von 8 GiB** belegt, Spitze
8.59 GiB (also gesättigt — manches wurde verworfen statt gespiellt), 16 Spills
`gpu_to_cpu`, 2 Restores `cpu_to_gpu`, GPU-Stufe im Leerlauf wieder leer.
gewell belegt dadurch **25.3 GiB RAM** (8 GiB CPU-KV + 2.62 GiB BF16-Embeddings
+ Host-Mapping). Bei regelmäßig 100k-Token-Dokumenten lohnt ein höherer Wert
(z. B. `GEWELL_KV_CPU_MIB=12288`), bei dem der RAM-Haushalt (99 von 122 GiB
benutzt) aber vorher zu prüfen ist.

### Skin, Sprache und Theme als Default (JSON, ohne HyoAI-Quelltext)

`config.json` kennt keine Haut-/Sprachschlüssel (die `configSchema`-Wurzeln sind
`models, appName, notice, placeholders, suggestions, tools, defaultModel,
embedOrigins, integrations, mcp, thinking, effort`) — HyoAI legt das im Browser
ab (`lc:skin`, `lc:locale`, `lc:settings`, Theme-Key `theme`). Der Proxy setzt
deshalb die **Defaults** beim Ausliefern: ein Zusatzobjekt in `config.json`,
das HyoAI beim Validieren ignoriert,

```json
"uiDefaults": { "skin": "warm", "lang": "en", "theme": "system", "chatWidth": "xlarge" }
```

wird von `hyoai-serve.py` als kleines Skript **vor** dem Pre-Paint-Skript von
`index.html` eingebettet (zur Datei `out/index.html` selbst wird nichts
geändert). Es schreibt die drei Schlüssel nur, wenn sie noch nicht existieren,
also für jeden neuen Browser; wer in der UI etwas verstellt hat, behält seine
Wahl. Haut-Ids: `flat, soft, contrast, warm, forest, dim`; Sprache `en, fr`;
Theme `system, light, dark`; Chatbreite `medium, large, xlarge`.
Die Breite kommt als **Teil-Objekt** in `lc:settings`
(`{"display":{"chatWidth":"xlarge"}}` — sie gehört in die Gruppe `display`),
was HyoAI beim Laden mit den Defaults zusammenführt
(`{...DEFAULT_SETTINGS, ...stored}` in `lib/stores/settings.ts`), also alle
anderen Einstellungen unberührt lässt. Änderungen an `uiDefaults` wirken ohne Neustart
(mtime-Cache), die Datei wird ohnehin `no-store` ausgeliefert.

### Globaler System-Prompt (config.json, ohne HyoAI-Änderung)

HyoAI kennt nur den System-Prompt je Unterhaltung. Der Proxy stellt daher jedem
`POST /v1/chat/completions` eine System-Nachricht voran:

```json
// /home/holu/hyoai/public/config.json  (Root-Schlüssel, von HyoAI ignoriert)
"systemPrompt": "Antworte immer auf Deutsch, auch wenn die Frage englisch ist."
```

- **Ohne Neustart wirksam:** die Datei wird über den mtime-Cache gelesen, die
  nächste Anfrage nutzt den neuen Text. Leerer String schaltet die Injection ab.
- **Vorrang:** `config.json` schlägt `--system-prompt TEXT|@datei` auf der
  Kommandozeile.
- **Modus:** Standard stellt den globalen Prompt **vor** den Unterhaltungs-Prompt
  (gewell akzeptiert beide; im Test gewinnt der globale). Mit
  `HYOA_SYSTEM_PROMPT_IF_ABSENT=1` bleibt ein eigener Prompt der Unterhaltung
  unangetastet — dieser Schalter braucht einen vollen Neustart.
- **Keine Duplikate:** trägt die Historie den Prompt schon, wird nichts eingefügt
  (Header antwortet dann `kept`).
- **Sichtbar im Response-Header** `x-gewell-system-prompt: injected|kept (N Zeichen)`.
- Der führende Prompt bleibt identisch, damit er in den Prefix-Cache fällt: bei
  drei verschiedenen Fragen mit gleichem globalen Prompt stieg `cached_tokens`
  von 29 auf 34.

Nachgemessen:

| Anfrage | Header | Ergebnis |
|---|---|---|
| ohne eigenen Prompt | `injected (108 chars)` | globaler Prompt befolgt (englische Frage, deutsche Antwort) |
| eigener Prompt `Antworte mit genau ZWEI.` (Standard-Modus) | `injected` | globaler Prompt führt, Antwort folgt ihm |
| eigener Prompt, Modus `if-absent` | `kept` | Unterhaltungs-Prompt gewinnt (`ZWEI`) |
| Historie enthält den Prompt bereits | `kept` | nichts dupliziert |

Randnotiz: `POST /v1/completions` mit `prompt`-Feld lehnt gewell grundsätzlich ab
(`400 unsupported_parameter: prompt is not supported yet`) — Injection betrifft
nur Chat-Anfragen.

### Ruckelndes Token-Streaming: der echte Fehler war der Proxy

gewell streamt **pro Token** (260 Token = 260 SSE-Frames). MTP bestaetigt pro
Verifikationsrunde mehrere Token, gemessen median **2 Token pro Schub** (max 6),
danach ~57 ms Pause - das ist die gesamte "Holkerei" vonseiten des Servers.

Der eigentliche Fehler sass in unserem Proxy: der SSE-Durchreicher rief
`resp.read(4096)` auf, und `HTTPResponse.read(n)` sammelt bei chunked Coding,
bis `n` Bytes zusammen sind. Daraus wurden **Loecher bis 624 ms**. Behoben durch
zeilenweises Durchreichen; damit ist der Proxy genauso schnell wie der
Direktzugriff:

| Messung (260 Token, t=0.6, top_k 40) | tok/s | max Luecke | Schuebe med/max |
|---|---:|---:|---|
| gewell direkt | 43.5 | 61 ms | 2 / 6 |
| Proxy nach dem Fix | 48-49 | 61-64 ms | 2-3 / 6 |
| Proxy vorher (read(4096)) | ~45 | **624 ms** | 2 / 6 |

Optionaler Takt: `--stream-pace-ms N` (`HYOA_STREAM_PACE_MS`) legt die Frames auf
ein gleichmaessiges Intervall (erstes Frame sofort, Backlog max. 6 Frames).
**Standard 0 = aus**, weil 20 ms gegenueber dem ~52-tok/s-Takt zu langsam ist und
eine 5.5-s-Antwort um ~0.5 s streckt; die Schuebe sind nur ~2 Token gross.
`HYOA_STREAM_PACE_MS=20 ./start-hyoai.sh` holt ihn zurueck (Vollstandiger
Neustart noetig, der Restart-Loop liest keine neuen Argumente).

### Deutsche Oberfläche für HyoAI

HyoAI bringt nur `fr` und `en`. Der deutsche Katalog wurde von **gewell selbst
übersetzt** (Gemma 4 31B G32, temperatur 0) — 876 Schlüssel, ~4.300 Wörter,
32.9 KB, in 44 Batches zu je ~1.300 Zeichen in rund 4,5 Minuten.

Werkzeuge dazu (in diesem Ordner):

| Datei | Zweck |
|---|---|
| `translate-catalog.py` | übersetzt Schlüsselkataloge Batch-für-Batch als `schluessel<TAB>Text`, prüft jede Zeile hart (Platzhalter, ICU-Form `{count, plural, …}`, `#`-Zahl, Klammerzahl), wiederholt fehlerhafte Zeilen mit Fehlermeldung, akzeptiert Teilergebnisse, setzt Originale als Fallback und speichert jeden Batch in einen Resume-Cache |
| `translate-instructions.de.txt` | die (bewusst deutschen) Übersetzungsregeln plus Glossar, getrennt vom Code; erste Zeile `pi-language: de` |

```bash
./translate-catalog.py --source /home/holu/hyoai/messages/en.json \
    --out /home/holu/hyoai/messages/de.json \
    --cache /home/holu/logs/de-cache.json
```

Nach einem HyoAI-Update einfach neu laufen lassen: der Cache hält die
bestehenden Übersetzungen, nur neue Schlüssel gehen ans Modell. Einzelne
Namensräume: `--only settings.config`, Kontrolle ohne Modell: `--dry-run`.

Notwendige Quelltextänderungen an HyoAI — **4 Dateien, 7 Zeilen**, danach
`npm run build` (TypeScript-Prüfung besteht):

| Datei | Änderung |
|---|---|
| `types/settings.ts` | `{ id: "de", label: "Deutsch" }` in `LOCALES` (der `Locale`-Typ folgt daraus) |
| `lib/i18n.ts` | `import de`, `type Locale`, `CORE_MESSAGES`, `MESSAGES` je eine Ergänzung |
| `types/plugin.ts` | `Record<"en" \| "fr" \| "de">`, sonst läuft der Katalog-Zugriff in `catalogFor` weg |
| `lib/url.ts` | `?lang=` im Embed-Modus |

Absichtlich englisch geblieben sind 52 Schlüssel, weil es Fachbegriffe, Marken
oder Platzhalter sind — `Top K`, `Top P`, `Min P`, `Sampling`, `Streaming`,
`MCP`, `Markdown`, `Map-reduce`, `llama.cpp webui`, `config.json`, `sk-...`,
`https://collector.example.com/feedback`. Das deckt sich mit dem französischen
Katalog, der an denselben Stellen nichts übersetzt. Per Hand korrigiert wurden
13 Werte, vor allem die Stil-Namen (`Weich, Flach, Warm, Wald, Gedämpft`) und
`Laufzeit`, `Kennung`, `Endpunkt`, `Temperatur`, `Strafen`, `Fortlaufend`.

Sprache umschalten: Kopf-Menü (Überlauf) → **Deutsch / English / Français**.
Achtung: `uiDefaults.lang` wird erzwungen, ein Wechsel im UI hält daher nur bis
zum nächsten Neuladen — `"enforce": false` in `uiDefaults` lässt die Wahl des
Browsers dauerhaft gelten.

Qualität: Maschinell, aber platzhalter- und icu-sicher; unübliche Formulierungen
bitte melden, einzelne Schlüssel lassen sich direkt in `messages/de.json` nach
dem Vorbild von `fr` korrigieren (danach neu bauen).

## Tuning-Hebel

- **Kontext**: nur `GEWELL_KV_GPU_MIB` (fp8-KV ist gesetzt, Faktor ~2).
- **Concurrency**: `GEWELL_MAX_BATCH` bzw. Modus `mtp` (kostet 425 MiB Local-Ring
  und halbiert den Horizont pro Slot).
- **Langer Kalt-Prefill**: `--prefill-chunk-tokens` ist der wirksame Hebel (31B
  Default 1024, bis 4096); `--prefill-batch-tokens` allein brachte messbar nichts.
- **Warmhaltung**: `--kv-cache-cpu-mib 8192` lagert Prefix-Checkpoints in
  Host-RAM (senkt Re-Prefill, erhöht TTFT beim Rückholen).
- **Bildauflösung**: `--image-max-soft-tokens` bzw. pro Anfrage
  `"mm_processor_kwargs":{"max_soft_tokens":1120}` (70/140/280/560/1120).
- **Niemals** `--attention-local-compute fp8` / `--attention-global-compute fp8`
  mit G32 kombinieren (bricht beim Start: "G32 backend requires BF16 attention
  compute"); FP8-*Speicherung* via `--kv-*-format fp8` ist richtig so.

## Build / Update

```bash
git clone https://github.com/leDissolution/gewell.git gewell-main
cd gewell-main
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CUDA_COMPILER=/usr/local/cuda-13.3/bin/nvcc \
  -DCUDNN_ROOT=/home/holu/gewell-0.3.0/.venv/lib/python3.14/site-packages/nvidia/cudnn \
  -DBUILD_TESTING=OFF -DGEWELL_BUILD_DIAGNOSTICS=OFF
cmake --build build --target gewell --parallel 8    # ~11 min frisch, danach inkrementell
```

Zwei Fallstricke auf diesem Rechner: **CUDA 13.1** bricht mit glibc 2.43
(`rsqrt`-Konflikt in `crt/math_functions.h`) — 13.3 ist nötig. Und **cuDNN 9 ist
Pflicht** beim Configure (`REQUIRED` in `CMakeLists.txt`), obwohl es inhaltlich
nur den EmbeddingGemma-2-Audio-Turm braucht. Treiber 580 kann keinen PTX von
CUDA 13.3 JIT, der Build liefert aber echtes `sm_86`-SASS.

Update-Stand prüfen: `git -C /home/holu/gewell-main log --oneline -3`
(aktuell `305b28c` Fix, `706fbee` SM80+-Targets, `0d5c1d8` SM86-FlashAttention).
