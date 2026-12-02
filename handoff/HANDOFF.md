# Handoff: gewell (Gemma 4 31B G32) + HyoAI auf einer RTX 4090 / 5090 setzen

> **Stand im Repo `katakombi/ai-buddy`:** dieses Dokument entstand als Zip-Export
> und redet deshalb stellenweise von `files/gewell-setup/` und
> `files/hyoai/`. Im Repo liegen dieselben Dateien unter `gewell-setup/` und
> `hyoai/`; `handoff/` enthält nur diese Anleitung, `restore.sh`, die Proben und
> das Upstream-Issue. Nicht mehr existent ist `handoff/files/` — wer einem Pfad
> mit `files/`-Präfix begegnet, lässt das Präfix weg.

Dieses Archiv bündelt eine laufende Produktion: **gewell** (eigener CUDA-Inference-
Server, OpenAI-kompatible HTTP-API) mit dem **Gemma 4 31B G32**-Bundle, davor ein
selbstgeschriebener Same-Origin-Proxy **hyoai-serve.py**, der die statische
Chat-UI **HyoAI** ausliefert und `/llm/*` an gewell weiterreicht. Alles lief auf
einem RTX 3090-Host; Ziel ist eine 4090 (sm_89) oder 5090 (sm_120a).

Der Text ist so geschrieben, dass ein Agent ihn direkt abarbeiten kann: erst
Bauen, dann Konfigurieren, dann Verifizieren. Abschnitt 12 ist eine Checkliste
mit erwarteten Ausgaben. Abschnitt 11 ist die Liste der Defekte, die bereits
gefunden und behoben sind — bitte nicht erneut suchen.

Referenzwerte und Versionen der Quell-Maschine: `host-sysinfo.txt`.
Beispielechte Ausgaben: `samples/`.

---

## 1. Architektur

```
Browser ── HTTP :4118 ── hyoai-serve.py ──┬── statisch: HyoAI out/  (Next.js-Export)
                                          └── /llm/<pfad> ──HTTP──> gewell :8889  (GPU)
```

Warum der Proxy überhaupt: **gewell hat keinerlei CORS-Handling** (kein
`Access-Control` im Quelltext, kein OPTIONS-Handler), eine statische UI im Browser
kann also nicht direkt auf Port 8889 sprechen. Der Proxy löst das ohne Reverse-
Proxy-Installation, ohne sudo und ohne gewell-Patch: Gleiche Origin, relative
`baseUrl "/llm"`. Er erledigt zusätzlich vier Dinge, die gewell bzw. HyoAI nicht
allein hinkriegen (Abschnitt 8).

Portbelegung: `4118` UI (vom Browser benutzt), `8889` gewell, `8890` nur im
Legacy-Modus (alte 0.3.0-Binärdatei hinter Serialisierungs-Proxy).

## 2. Inhalt des Archivs

| Pfad | Was |
|---|---|
| `HANDOFF.md` | dieses Dokument |
| `restore.sh` | kopiert Dateien an ihren Platz, legt den HyoAI-Patch an, prüft SHA256; baut und lädt **nichts** herunter |
| `MANIFEST.md` | Dateiliste mit SHA256 und Größe |
| `files/gewell-setup/` | alle Start-, Stopp-, Mess- und Übersetzungsskripte inkl. `README.md` (detaillierte Betriebsdoku) und `TODO.md` (Entstehungsgeschichte, 40+ abgeschlossene Punkte) |
| `files/hyoai/public/config.json` | die produktive HyoAI-Konfiguration (Modelleintrag, uiDefaults, systemPrompt) |
| `files/hyoai/messages/de.json` | deutscher UI-Katalog, 876 Schlüssel, von gewell selbst übersetzt |
| `patches/hyoai-locale-de.patch` | die 4 Quelltextänderungen für Deutsch (66 Zeilen, Upstream-Stand `a6c12c9` = 1.7.3) |
| `upstream-issue/` | Komplette Untersuchung des sm_86-MTP-Fehlers (ISSUE.md, Fatbin-Audits, Reproduktionsskripte) |
| `samples/` | Startlog-Ausschnitt mit der ganzen KV-Abrechnung, `/llm/props`-Antwort, KV-Metrikzeilen |

Enthalten ist bewusst **nicht**: Modellgewichte (20,9 GB, Abschnitt 5),
`node_modules` (925 MB), `out/` (Build-Erzeugnis), `build/`.

## 3. Komponenten und Stände

| Komponente | Quelle | Stand auf der Referenzmaschine |
|---|---|---|
| gewell | `git clone https://github.com/leDissolution/gewell` | `305b28caf7c54c0161c7f5730de3c0f43e32081f` ("Fix copy_safe_token ODR fatbin mismatch on non-SM120 MTP proposals"). `--version` nennt trotzdem `gewell 0.3.0` — Binarien nur über den Pfad unterscheiden |
| Modell | `LeDissolution/Gemma-4-31B-it-Gewell_G32` | `weights.gwt` 20.231.729.152 B, Payload-SHA256 `a3503349ddf9597444ab9d8a1bcef385d010a57bd76e679133f3768fcd6d960d` |
| MTP-Assistent | `LeDissolution/Gemma-4-31B-it-assistant-Gewell_W8` | `model.safetensors` 482.084.088 B |
| HyoAI | `git clone --depth 1 https://github.com/zenetys/hyoai` | `a6c12c9a215e4822483eb81614cac5dd705a55bb` (1.7.3) plus 4-Dateien-Patch |
| Proxy | eigener Code in `files/gewell-setup/hyoai-serve.py` | nur Python-Standardbibliothek |

## 4. gewell bauen

Notwendig: CUDA-Toolkit, cuDNN 9, Ninja, OpenSSL, FFmpeg-Module. Der Build holt
`xgrammar` und `CUTLASS` per FetchContent, braucht also Netz.

**Zwei Fallen, die den Build komplett blockieren:**

1. **cuDNN 9 wird hart geprüft** (`CUDNN_MAJOR >= 9`), aber es muss nicht System-
   cuDNN sein. Ohne sudo:
   ```bash
   python3 -m venv .venv && .venv/bin/pip install nvidia-cudnn-cu13 nvidia-cublas nvidia-cuda-nvrtc
   CUDNN_ROOT=$PWD/.venv/lib/python*/site-packages/nvidia/cudnn   # include/cudnn.h ist vorhanden
   ```
   Damit der Runner die Bibliothek findet, muss `LD_LIBRARY_PATH` deren `lib/`
   enthalten — `start-gewell.sh` macht das automatisch, wenn `.venv` neben der
   Quelltextwurzel liegt.
2. **NVCC-Version und glibc:** CUDA 13.1 kompiliert auf dieser glibc (2.43) nicht —
   `crt/math_functions.h` kollidiert (`error: exception specification is
   incompatible with that of previous function rsqrt`, schon im
   `CMakeCUDACompilerId.cu`). CUDA 13.3 funktioniert. Auf der Zielmaschine mit
   anderer glibc gilt: eine Version wählen, deren Build tatsächlich durchläuft,
   und sie explizit setzen.

```bash
git clone https://github.com/leDissolution/gewell gewell-main && cd gewell-main
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CUDA_COMPILER=/usr/local/cuda-13.3/bin/nvcc \
  -DCUDNN_ROOT="$CUDNN_ROOT" -DBUILD_TESTING=OFF -DGEWELL_BUILD_DIAGNOSTICS=OFF
cmake --build build --target gewell --parallel "$(nproc)"     # ~5 min bei 10 Threads
build/gewell --version
```

Build-Zeit hängt an den CUDA-Architekturen: `gewell_cuda_target` härtet
`CUDA_ARCHITECTURES "120a-real"` ein, `gewell_cuda_dual_arch_target` nutzt
`"80;86-real;89-real;90;120a-real"`. Auf einer 4090/5090 ist daran **nichts** zu
ändern — die 3090 brauchte real eingebettetes `sm_86`-SASS, weil der Treiber
580.178.04 PTX-JIT mit "compiled with an unsupported toolchain" ablehnt. Wer nur
für eine Karte baut, kann die Liste verkleinern (CMakeLists.txt Zeile ~242/253);
das spart viel Zeit, ist aber für unsere Konfiguration nie nötig gewesen.

## 5. Modelle holen (21,4 GB)

Beide Repos liegen auf **Xet Storage**. Ohne `hf_xet` fällt `hf` auf plain HTTP
und läuft mit ~1,4 MB/s (Stunden). Also:

```bash
.venv/bin/pip install "huggingface_hub[cli,hf_xet]" hf_transfer
export HF_HUB_ENABLE_HF_TRANSFER=1
.venv/bin/hf download LeDissolution/Gemma-4-31B-it-Gewell_G32 \
    weights.gwt vision.safetensors tokenizer.json manifest.json --local-dir ~/models/gewell/gemma4-31b-g32
.venv/bin/hf download LeDissolution/Gemma-4-31B-it-assistant-Gewell_W8 \
    --local-dir ~/models/gewell/gemma4-31b-assistant-w8
```

Mit `hf_xet` wurden 4,4–8 MB/s gemessen. Abbrüche sind harmlos: `.incomplete`
im Download-Cache werden fortgesetzt, nicht neu begonnen. **Wichtig für ein
Abbruch-Skript:** kein `pkill -f 'hf download …'` aus einem Agenten-Shell heraus —
das Muster trifft die eigene Shell (Signal 143). Lieber PID-Datei nutzen.

Nach dem Download verifizieren (dauert ~70 s):

```bash
build/gewell inspect ~/models/gewell/gemma4-31b-g32/weights.gwt   # format gemma4-31b-g32-v1, 833 Tensoren
build/gewell verify  ~/models/gewell/gemma4-31b-g32/weights.gwt   # Payload-SHA256 wie oben
```

## 6. Start und Betriebsmodi

`start-gewell.sh` ist der Einstieg; alles ist über `GEWELL_*`-Umgebungsvariablen
überschreibbar (Defaultwerte in der Datei, Zeile ~60):

```bash
./start-gewell.sh            # startet abgetrennt (setsid nohup) mit while-true-Neustart
./stop-gewell.sh             # SIGTERM, nach 15 s SIGKILL, erst Supervisor dann Kind
./bench-gewell.sh            # Messlauf, schreibt Protokoll nach logs/
GEWELL_GPU=0 GEWELL_KV_GPU_MIB=2048 ./start-gewell.sh
```

Modi (`GEWELL_MODE`):

| Modus | Bedeutung |
|---|---|
| `mtp1` (Default) | MTP-Tiefe 5, `--max-batch 1`: schnellste Einzelantwort, größtes Kontextfenster pro Anfrage |
| `mtp` | MTP-Tiefe 5, `--max-batch 2`: zwei Anfragen gleichzeitig, etwas langsamer pro Anfrage |
| `batch` | `--mtp-depth 0`, `--max-batch 2`: ohne spekulatives Decoding, ~31 statt ~52 t/s |
| `legacy` | nur für das ungepatchte 0.3.0-Binar: MTP hinter Serialisierungs-Proxy, erzwingt greedy |

Die Flags, die zählen, und warum:

- `--max-batch N` ist **Pflicht** (kein Default) und muss `<= min(max_connections,
  kMaxChunkTokenCount)` sein; mit MTP gilt zusätzlich
  `max_batch * (mtp_depth+1) <= 4096`.
- `--kv-cache-gpu-mib N` ist der **einzige** Hebel für die Kontextlänge pro
  Anfrage (Abschnitt 7). `--kv-cache-cpu-mib` erhöht sie nicht, es ist nur ein
  kalter Prefix-Cache im Host-RAM.
- `--kv-local-format fp8 --kv-global-format fp8` speichert KV in FP8 — das ist
  Speicher, nicht Rechenweg.
- `--attention-local-compute` / `--attention-global-compute fp8` ist der
  Rechenweg: Auf sm_86 lehnt gewell das ab
  ("G32 backend requires BF16 attention compute"), und der FP8-MMA-Pfad
  `mma.sync…e4m3` ist mit `__CUDA_ARCH__ >= 890` geschützt. **Auf 4090/5090 ist
  das verfügbar** — hier wurde es nie getestet; erst A/B-messen (Qualität und
  Geschwindigkeit), dann entscheiden. Nicht blind übernehmen.
- `--mtp-depth 5` braucht `--assistant <datei>`, sonst warnt gewell und setzt
  Tiefe 0. `--mtp-stats <datei>` muss fehlen oder gültig sein, sonst startet
  gewell nicht ("unsupported statistics version"); `start-gewell.sh` erzeugt
  deshalb pro Start eine neue Datei.
- `--image-max-soft-tokens 280` begrenzt die Bildkosten (283 Prompt-Token pro
  Bild). HyoAI sendet `mm_processor_kwargs` nicht, dieser Wert gilt also immer.
  Pro Anfrage bis 1120 war getestet und ging auf 24 GB noch, bei vollem KV-Pool
  aber raus.
- `--vision <datei>` und `--assistant <datei>` sind optionale Bausteine: ohne
  `--vision` werden Bildanfragen abgelehnt, ohne Assistenten kein MTP.

## 7. VRAM-Budget und Kontextlänge

Die Startausgabe von gewell rechnet alles vor (Beispiel im Archiv:
`samples/gewell-startup-log-excerpt.txt`). Gemessen auf 24 GiB (RTX 3090),
`--kv-cache-gpu-mib 3072`, `--max-batch 1`, MTP 5:

| Posten | Größe |
|---|---|
| G32-Gewichte gerätefest | 16,22 GiB |
| Token-Einbettungen (Host-RAM, nicht GPU) | 2,62 GiB |
| MTP-Assistent W8 | 459,81 MiB |
| Vision W8 | 576,59 MiB |
| Lokaler Sliding-Window-Ring je gleichzeitiger Anfrage | 425 MiB (fp8) |
| Größe einer globalen KV-Seite | 6,41 MiB (256 Token) |
| Ausführungs-Scratch bei vollem Batch | ~740 MiB |
| CUDA-Kontext + cuBLAS/cuBLASLt | ~400–600 MiB |
| **GPU-Auslastung gesamt** | 22.880 MiB leerlaufend, 23.274 MiB bei 103.991-Token-Prompt |

Kontextlänge pro Anfrage, direkt aus den Metriken ableitbar (funktioniert auf
jeder Karte, deshalb hier die Formel statt einer Zahl):

```
n_ctx = (gewell:kv_cache_capacity_bytes{tier="gpu"} - 445_648_000) // 26_240   # auf volle 256er-Seiten abrunden
```

`445.648.000 B` = lokaler Ring + Seitentabelle, `26.240 B/Token` = globale
KV-Zeilen (10 Attention-Ebenen × 4 Köpfe × 656 B fp8). MTP-Staging ist bereits
herausgerechnet, nicht nochmal abziehen. Kontrollwerte: 2048 MiB → 64.512,
3072 MiB → 105.472, 4096 MiB → 146.432 Token. Deckungsgleich mit gewells eigener
Zeile "Single request tokens".

Gemessene Grenze der 24-GiB-Karte: **4096 MiB KV war zu viel** — Bildprefill
brach mit `500 execution_failed: cudaMalloc: out of memory` (1120 Soft-Tokens)
und zeitweise sogar bei 280 um; die Karte stand bei 24.070/24.576 MiB. Mit
3072 MiB lief alles, ein Request über der Horizontgrenze wird sauber mit
`400 … exceed the configured GPU KV capacity` abgelehnt. Gewichtsseitig ist die
4090 identisch bestückt (24 GiB) → **der Wert 3072 lässt sich direkt
übernehmen.** Auf einer 5090 (32 GiB) ist deutlich mehr drin; dann in Stufen
4608 → 6144 → 8192 erhöhen und jeweils `nvidia-smi -i <n>` sowie einen
Bildrequest mit 1120 Soft-Tokens prüfen. Als Faust: ~2 GiB Bildprefill-Spitze
bei 1120 Soft-Tokens einplanen.

Zwei weitere Limits: harte Modellgrenze `262144` Token
(`400 context_length_exceeded`), und die Admission reserviert den **Worst Case**
`prompt + max_tokens` — ein zu großes `max_tokens` kostet also Kontext, auch wenn
die Antwort früh endet.

## 8. HyoAI: Build, Konfiguration, was der Proxy ergänzt

```bash
git clone --depth 1 https://github.com/zenetys/hyoai && cd hyoai
```

**Fallie:** das Distro-npm (9.2.0) stürzt beim Auflösen der Vitest-Peer-Dependencies
ab (`Cannot read properties of null (reading edgesOut)`). Es gibt kein
`package-lock.json` und kein `packageManager`-Feld. Ohne sudo funktioniert ein
Nutzer-npm:

```bash
npm install --prefix ~/.npm-local --no-audit --no-fund npm@11
NPM="node $HOME/.npm-local/node_modules/npm/bin/npm-cli.js"   # kein bin/ symlink!
$NPM install && $NPM run build        # statischer Export in out/ (~1 min)
```

Konfiguration: `public/config.json` liegt im Auslieferungsroot, ist **gitignoret**
und wird ohne Neubauen gelesen — dort hinein gehören Modelleintrag, `uiDefaults`
und `systemPrompt` (unbekannte Root-Schlüssel entfernt HyoAIs Zod-Schema
still, sie stören nicht). Der Eintrag im Archiv nutzt `type "llama.cpp"` und
`runtimeProps: true`, weil nur dann `top_k`, `min_p`, `repeat_penalty` und die
`dry_*`-Felder gesendet werden und weil der Proxy `/props` liefert.

Was der Proxy kompensiert, und warum es sonst nicht geht:

| Problem | Lösung im Proxy |
|---|---|
| HyoAI sendet oft kein `max_tokens`; gewell defaultet dann auf **256** — Antworten enden mitten im Satz. HyoAIs "-1" (unbegrenzt) würde gewell mit 400 ablehnen | `--max-tokens` (Default 4096) setzt den Wert, wenn er fehlt oder ≤ 0 ist; Header `x-gewell-max-tokens` |
| Zu große Anfrage → `400 KV capacity` | Wiederholungsleiter mit demselben Körper: 4096 → 1024 → 256 (Prefix-Cache macht das zweite Prefill billig) |
| HyoAI kann die Kontextgröße nirgends abfragen (`/tokenize` fehlt, `/get_model_info` fehlt) | `/llm/props` wird aus den gewell-Metriken berechnet (Beispiel: `samples/props-from-proxy.json`), inklusive `n_ctx`, `total_slots`, `modalities.vision`, `chat_template_caps.supports_tool_calls`. Der Bundler-Token-Katalog enthält **keinen** `chat_template`, deshalb läuft die Werkzeug-Erkennung über `chat_template_caps` |
| Browser-Defaults (Sprache, Stil, Theme, Chat-Breite) | `uiDefaults` in `config.json`; der Proxy fügt ein Skript direkt nach `<head>` ein, das `lc:skin`, `lc:locale`, `theme` und eine zusammengeführte `lc:settings`-Teilmenge schreibt. Es gilt gegen gespeicherte Werte (sonst gewinnt HyoAIs eigener Default `"soft"`); `"enforce": false` in `uiDefaults` kehrt das um |
| Globaler System-Prompt | Root-Schlüssel `systemPrompt` in `config.json`, beim ersten Laden als Seed in `lc:settings` (Nutzer editiert ihn unter Einstellungen -> Verhalten); serverseitige Injection nur noch explizit mit `--system-prompt` |

Außerdem im Proxy behoben und **nicht nochmal suchen**: SSE wurde mit
`resp.read(4096)` durchgereicht — bei chunked Coding sammelt CPython bis 4096
Bytes und erzeugt Löcher bis 624 ms. Jetzt wird zeilenweise gereicht; ein
optionaler Takt (`--stream-pace-ms`, Default 0) glättet MTP-Schübe, kostet aber
~0,5 s pro 5,5-s-Antwort und ist deshalb aus.

Start/Stopp: `start-hyoai.sh` (wieder Supervisor-Schleife, PID-Dateien
`/tmp/hyoai-server*.pid`, Log nach `logs/`), `stop-hyoai.sh`.
Reihenfolge: erst gewell, dann HyoAI.

**Betriebsfallie, die Zeit kostet:** ein laufender Supervisor führt den Text aus,
den er beim Start geparst hat — geänderte Argumente im Startskript erreichen den
laufenden Prozess **nie**. Codeänderungen an `hyoai-serve.py` brauchen nur
`kill -TERM $(cat /tmp/hyoai-server-child.pid)` (der Loop startet neu), Argument-
Änderungen immer einen vollen `stop` + `start`.

## 9. Deutsche Oberfläche

Notwendig sind 4 Dateien / 7 Zeilen (Patch im Archiv) plus `messages/de.json`
(876 Schlüssel, von gewell selbst übersetzt):

```bash
cd hyoai
git apply <archiv>/patches/hyoai-locale-de.patch      # Stand a6c12c9 (1.7.3)
cp <archiv>/files/hyoai/messages/de.json messages/de.json
```

`types/plugin.ts` mitzuerweitern ist kein Detail am Rand: `catalogFor()` indexiert
`plugin.messages` mit dem `Locale`-Typ, ohne Erweiterung läuft der TypeScript-
Build weg. Der Build prüft die Typen (9,1 s auf der Referenzmaschine).

Neue Schlüssel nach einem HyoAI-Update übersetzt `files/gewell-setup/
translate-catalog.py` (Resume-Cache, harte Prüfung von Platzhaltern,
ICU-Pluralen und `#`-Zahl, Fallback auf das Original). Anleitung und Glossar:
`files/gewell-setup/README.md`, Abschnitt "Deutsche Oberfläche".
Vorsicht: `--only <bereich>` schreibt nur den ausgewählten Teil als Katalog und
überschreibt damit die komplette Datei — für Teilübersetzungen erst ohne
`--only` neu assemblyen lassen.

## 10. HyoAI-Verhalten, das man kennen muss

- Konfiguration wird nie zurücksch geschrieben; alles im Browser bleibt in
  `localStorage` (`lc:meta`, `lc:settings`, `lc:config`, `lc:convs`, …). Ein
  altes `lc:config` überdeckt still die ausgelieferte `config.json` — im
  Zweifel diese Schlüssel löschen.
- `uiDefaults` wirkt nur gegen gespeicherte Werte, aber eben bei jedem
  Seitenaufruf: ein manueller Sprach-/Stilwechsel hält bis zum nächsten Reload.
- Sprachauswahl und Stil sind im Überlaufmenü des Kopfs, nicht in den
  Einstellungen. HyoAI kennt nur `fr` und `en`; mit `de` nach dem Patch drei.
- Werkzeuge sind Browser-Werkzeuge (z. B. Uhr); gewell unterstützt OpenAI-Tool-
  Calls (`tools`, `tool_choice`, `parallel_tool_calls`), das funktioniert über
  den Proxy.
- Reasoning: gewell akzeptiert `reasoning_effort` (`none|low|medium|high`,
  überschreibt `chat_template_kwargs.enable_thinking`) und liefert
  `reasoning_content`. Im Modelleintrag gehört `thinking: {"disabled": true}`
  plus `effort`-Stufen mit ausdrücklichen Körpern — die HyoAI-Oberfläche zeigt
  Reasoning-Regler nur, wenn `supportsThinking` oder `effort.levels` gesetzt ist.
- Chunking in HyoAI braucht `POST /tokenize` und bleibt aus.
- gewell sendet pro Ausgabetoken genau einen SSE-Frame; nur wenn
  `stream_options.include_usage` gesetzt ist, trägt der letzte Frame `usage` und
  **keine** `choices` — Parser müssen über `choices or []` iterieren.
- HTTP-API-Strenge: `frequency_penalty`/`presence_penalty` müssen 0 sein
  (sonst `400 unsupported_parameter`), `n != 1`, `logit_bias`, `prompt`-Feld in
  Chat und `modalities` außer `["text"]` werden abgelehnt; unbekannte Schlüssel
  wie `min_p` werden im Generierungspfad ignoriert, im `prefill`-Pfad streng
  geprüft. Kontext-Deckel: 262.144 Token.

## 11. Bekannte Defekte — nicht erneut untersuchen

| Befund | Stand |
|---|---|
| MTP + nicht-gieriges Sampling (`temperature > 0`, ohne `top_k`) → `500 guard batch MTP proposal: no kernel image is available` auf sm_86 | **behoben** upstream in `305b28ca` (`copy_safe_token` war in zwei Übersetzungseinheiten mit unterschiedlicher Bindung definiert → Fatbin-Symbol ohne sm_86-Bild). Auf sm_89/sm_120a trat es nie auf. Restliche Untersuchung inklusive Fatbin-Audits in `upstream-issue/` |
| Startskript-Neustartschleife starb beim ersten Absturz | `wait "$child"; rc=$?` bricht unter `set -euo pipefail` ab. Richtig: `rc=0; wait "$child" || rc=$?` (in beiden Startskripten so) |
| SSE-Loecher durch `read(4096)` | behoben (zeilenweise), siehe Abschnitt 8 |
| Skin-/ Sprachdefault wurde nie gesetzt | Guard durfte gespeicherte HyoAI-Defaults nicht als "bewusste Wahl" behandeln; jetzt durchsetzen plus zusammenführen |
| `pkill -f <muster>` aus einer Agenten-Shell | trifft fast immer die eigene Shell (Signal 143) — Muster an Interpret + absoluten Pfad ankern (`^python3 /pfad/…`) oder PID-Datei benutzen |
| `--prefill-batch-tokens` und `--prefill-chunk-tokens` passen sich laut Doku gegenseitig an | passiert nicht wirksam: der wirksame Hebel für langes Prefill ist `--prefill-chunk-tokens` (Default 1024, max 4096, kostet ~700–900 MiB Scratch) |
| `gewell --version` auf dem gepatchten Stand | nennt weiter `0.3.0`; Unterscheidung nur über Pfad oder Git-HEAD |

## 12. Verifikations-Checkliste (erwartete Werte)

```bash
curl -s localhost:8889/health                      # {"status":"ok",...}
curl -s localhost:8889/v1/models                   # gemma-4-31b-g32
curl -s localhost:4118/healthz                     # {"status":"ok","site":...,"upstream":...}
curl -s localhost:4118/llm/props                   # n_ctx == gewells "Single request tokens"
./bench-gewell.sh
```

Erwartete Einzelwerte von der 3090 (4090 sollte in derselben Größenordnung liegen,
5090 deutlich darüber — die Speicherbandbreite ist der limitierende Faktor):

| Messung | RTX 3090 |
|---|---|
| Decode, MTP 5, Einzelanfrage | 48–54 t/s (kurze Antworten bis 68, Reasoning bis 91) |
| Decode ohne MTP (`batch`-Modus) | 31–32 t/s; zwei gleichzeitige ~30 je Anfrage |
| Prefill kalt | ~1.100 t/s bis ~20k Prompt-Token, danach Median ~680 t/s |
| TTFT bei Prefix-Cache-Treffer | 0,014 s |
| Bild (283 Prompt-Token) | 0,8–1,7 s |
| 71.615-Token-Prompt | 106 s bis First-Token |
| GPU-Belegung (KV 3072) | 22.880 MiB leerlaufend |

Nach dem Start immer die KV-Abrechnung im Log lesen (`samples/` zeigt das Format:
Abschnitt "G32 Backend" mit `G32 resident weight`, `KV local ring`, und darunter
"Single request tokens"). Pro Anfrage schreibt gewell eine Zeile
`Request N completed | prompt P, cached C, output O tokens | queue …, prefill R
t/s (GPU T), decode D t/s (GPU T) | MTP accepted a/b, median m/step`;
der Prefill-Wert bezieht sich auf `P - C`, nicht auf `P`. Weitere Messgrößen:
`/metrics` (vLLM-artige Zähler plus `gewell:kv_cache_*`, `gewell:mtp_*`) und
`GET /v1/cache/stats` / `/v1/cache/index`.

Prefix-Cache quantisiert auf volle 256-Token-Seiten: `cached` springt auf Werte
wie 65.536. Ein stabiler System-/Dokumentanfang ist der größte praktische Hebel.

## 13. Sicherheit

Beide Dienste binden auf `0.0.0.0` und haben **keine Authentifizierung** — jeder
im LAN kann 4118 und 8889 als LLM benutzen. gewell kennt auch kein API-Key-Konzept.
Optionen: auf `127.0.0.1` binden und nur den Proxy exponieren (der kann dann einen
Key prüfen und einsetzen), Firewall-Regel, oder VPN. Bewusst so hingenommen, aber
bitte entscheiden, bevor die Maschine am Netz hängt.

## 14. Plattenplatz

| Posten | Größe |
|---|---|
| Modell-Bundle | 20,9 GB |
| MTP-Assistent | 0,5 GB |
| gewell `build/` | 0,56 GB |
| `.venv` (cuDNN, hf) | 1,7 GB |
| HyoAI `node_modules` / `out` | 925 MB / 9,7 MB |
| **Summe** | ~24 GB |

## 15. Reihenfolge für die Zielmaschine (Kurzform)

1. `restore.sh` lesen und ausführen (Dateien an ihren Platz, HyoAI-Patch).
2. gewell klonen und bauen (Abschnitt 4), `--version` und `ldd build/gewell` prüfen.
3. Modelle laden und verifizieren (Abschnitt 5).
4. `start-gewell.sh` mit `GEWELL_MODE=mtp1`, erst mit `GEWELL_KV_GPU_MIB=2048`,
   dann in Stufen erhöhen (4090: bis ~3072; 5090: bis ~6144–8192) — Grenze ist
   erreicht, wenn ein Bildrequest mit 1120 Soft-Tokens noch durchgeht und
   `nvidia-smi` Luft lässt.
5. HyoAI bauen (npm 11!), `config.json` und `messages/de.json` einsetzen, neu bauen.
6. `start-hyoai.sh`, dann Checkliste Abschnitt 12 durchlaufen.
7. Performance-Baseline mit `bench-gewell.sh` dokumentieren und die Tabelle in
   `files/gewell-setup/README.md` um die neue Karte ersetzen.
8. FP8-Attention-Compute (`--attention-*-compute fp8`) als Versuch laufen lassen —
   auf sm_89/sm_120a erstmals möglich; Qualität und Geschwindigkeit messen, dann
   entscheiden. Nicht als Default setzen, bevor nicht gemessen wurde.
