<!-- pi-language: de -->
# Proxy-Inventar — AI-Buddy Gateway (Task 01)

Stand: 2026-12-10 · Repo `katakombi/ai-buddy`, Branch `main`, Commit `24dc7b7`.
Reine Bestandsaufnahme des aktuellen Repository-Stands — keine Implementierung,
keine Änderungen an Sourcecode oder laufenden Diensten. Alle References sind
konkrete Datei-/Funktionsnamen.

Zwei Hinweise zum Ist-Zustand:

- **gpu25 war bei der Aufnahme nicht per SSH erreichbar** (Banner-Timeout,
  öffentliche Seite `https://ai.kombrink.page` antwortete 502). Diese
  Bestandsaufnahme stützt sich auf den Repo-Code, die Repo-Doku
  (`README.md`, `proxy/README.md`) und den dokumentierten Produktionsstand.
- **Repo-Deployment-Divergenz:** Der CORS-Commit `2afdd35` wurde aus Repo und
  GitHub zurückgesetzt (`git reset --hard` auf `24dc7b7`), auf gpu25 läuft
  jedoch weiterhin der CORS-aktivierte Build. Dieses Inventar beschreibt den
  **Repo-Stand** (Same-Origin-Design, keine CORS-Header); die Divergenz ist in
  den offenen Fragen vermerkt.

Aktuelle Topologie (nach `README.md` und `proxy/start-hyoai.sh`):

```
Browser ── https://ai.kombrink.page ──► diphda.uberspace.de (User "kombrink")
                                          │ uberspace web backend: / → localhost:8888
                                          ▲ autossh -N -R 8888 (Tunnel gpu25 → VM)
gpu25 (192.168.0.37, RTX 3090 ×2):        ▼
  hyoai-serve.py (Proxy, 0.0.0.0:8888)
    ├──► statisch: ~/hyoai/out (Next.js-Statischer Export, HyoAI v1.8.2)
    ├──► /llm/*  → gewell 127.0.0.1:8889 (Gemma-4 31B G32, ohne Auth, loopback)
    ├──► /asr/*  → parakeet 127.0.0.1:5092 (systemd-User-Service, CPU/ONNX int8)
    └──► /mcp, /img/*, /imgview/* (Bild-Tool, ohne Auth)
         flux-backend: strata 127.0.0.1:8890 (VRAM-Orchestrierung)
                       flux3-klein-studio 127.0.0.1:7866 (Subprozess, on-demand)
```

---

## 1. Relevante Quelldateien und Verantwortlichkeiten

### Request-Pfad (Proxy)

| Datei | Zeilen | Verantwortlichkeit |
|---|---|---|
| `proxy/hyoai-serve.py` | 1779 | **Das Monolith-Stück.** Statische Auslieferung + HTML-Injection, `/llm`-Proxy auf gewell, API-Key-Gate, `/props`-Synthese, `max_tokens`-Injection, System-Prompt-Seed, ASR-Forwarding + Audio-Attachment-Transkription, MCP-Endpunkt (`/mcp`), Bild-Job-Auslieferung (`/img/*`), Viewer-/Mic-Assets, IP-Rate-Limit, `--keys-file`-Verwaltung, `ThreadingHTTPServer` mit SIGTERM-Shutdown. |
| `proxy/fluxctl.py` | 410 | VRAM-Orchestrierung fürs Flux-Backend: `FluxOrchestrator` (strata Idle-Gate, `vram_set_reserve`/`ensure_free`/`restore_reserve` mit Metrics-Readback, Studio-Subprozess `studio_start`/`studio_stop`, `studio_generate`/`studio_job`/`studio_download`, `clamp_size`). Stdlib-only, von `hyoai-serve.py` importiert. |
| `proxy/mic/mic.js` | 1109 | Vom Proxy ausgeliefertes Script (Spracheingabe): Mic-Button im Composer (Click-Toggle + Hold-PTT, `PTT_HOLD_MS=400`), MediaRecorder-Aufnahme, POST an `/asr/v1/audio/transcriptions` mit Bearer-Key aus `findApiKey()` (localStorage `lc:config`, Fallback `abk_`-Regex-Scan über alle `lc:*`-Werte), Auto-Send per Klick auf den Composer-Send-Button. |
| `proxy/mic/strings.de.json` | 22 | Deutscher String-Katalog für `mic.js` (Fallback-Strings sind Englisch in `mic.js`). |
| `proxy/imgview/imgview.js` | 401 | Vom Proxy ausgeliefertes Script (Bild-Viewer): `MutationObserver` erkennt `a[href*='/img/']`, pollt `/img/<id>.json` (3 s, max 240), Shimmer-Pill bei pending, Inline-Swap auf `img.aib-img-inline` bei done, Lightbox mit Download, `body.aib-img-open` versteckt die Inline-Kopie. |
| `proxy/imgview/strings.de.json` | 17 | Deutscher String-Katalog für `imgview.js`. |
| `proxy/img/stub.png` | (binär) | Placeholder-Bild fürs Stub-Backend; erzeugt von `scripts/make-stub-png.py`. |

### Start-/Stop- und Betriebs-Skripte

| Datei | Verantwortlichkeit |
|---|---|
| `proxy/start-hyoai.sh` (137) | Detached-Start + `--supervise`-Restart-Loop (`HYOA_RESTART_DELAY=5`, PID-Files `/tmp/hyoai-server*.pid`, Log `~/logs/hyoai-server-<stamp>.log`). Übersetzt Env-Variablen in CLI-Flags (siehe §2/§8). Liest Env/Flags **nur einmal** beim Start. |
| `proxy/stop-hyoai.sh` (47) | SIGTERM an Supervisor + Kind via PID-Files. |
| `proxy/start-gewell.sh` (196) / `proxy/stop-gewell.sh` (50) | Engine-Start (Modi `mtp`/`mtp1`/`batch`/`legacy`, `GEWELL_*`-Env); Metrics-Sampler läuft nur im detacheden Nicht-Supervise-Zweig. |
| `scripts/gewell.service`, `scripts/hyoai-proxy.service`, `scripts/strata.service`, `scripts/parakeet.service` | User-systemd-Units auf gpu25 (`Restart=always`, `WantedBy=default.target`); `strata.service` mit `RemainAfterExit=yes` + `ExecStop` (Launch-Handoff). |
| `scripts/sync-to-gpu25.sh` | Deployment: `proxy/` → `gpu25:~/ai-buddy/gewell-setup/`, `config/` → `gpu25:~/ai-buddy/hyoai/`, `--with-live-config` aktualisiert `~/hyoai/public/config.json`. Frontend **nicht** per Skript (Build + rsync `frontend/out` → `gpu25:~/hyoai/out`). |
| `proxy/smoke-test.py` (547) | E2E-Prüfungen gegen die laufende Stack (Health, Gate, Chat, Props, Seeds, Mic, MCP/Bild, Tools, Vision, Langkontext). Key via `--key`/`AI_BUDDY_KEY`; ohne Key laufen nur die ungegateten Checks. |

### Hilsskripte (nicht im Request-Pfad)

`proxy/gewell-serialize.py` (166, nur `GEWELL_MODE=legacy`: Serialisierung gegen
den sm_86-MTP-Bug, `/health`+`/metrics` umgehen den Lock),
`proxy/gewell-metrics-sampler.py` (145, CSV-Sampler), `proxy/gewell-bench.py`
(108) + `proxy/bench-gewell.sh` (49) (Benchmarks), `proxy/repro-mtp-sm86.sh`
(53, Issue-Repro), `proxy/make-hyoai-pr.sh` (110) +
`proxy/pr-hyoai-german-locale.md` (historisch, seit dem Subtree-Umzug),
`proxy/translate-catalog.py` (271, Locale-Übersetzung gegen lokalen
OpenAI-kompatiblen Server).

### Config, Keys, angrenzende Komponenten

| Datei/Ordner | Verantwortlichkeit |
|---|---|
| `config/config.json` (199) | **Einzige Quelle** der HyoAI-Konfiguration: `seedVersion: 2`, `appName`, `defaultModel: gemma4`, `mcp.servers` (`{id: images, url: /mcp, transport: auto}`), `models[0]` (`gemma4`, `baseUrl: /llm`, `type: llama.cpp`, `tools: true`, `runtimeProps: true`, `thinking`/`effort`), `tools.enabledByDefault`, `suggestions` (de/en), `uiDefaults` (skin/lang/theme/chatWidth, `tools.policies: clock/current_time=allow`, sampling/penalties), `systemPrompt` (de). |
| `auth/keys.example.json` | Nur Vorlage; der echte Store: `gpu25:~/ai-buddy/auth/keys.json` (Mode 0600, per `.gitignore` ausgeschlossen). |
| `proxy/buddy-keys.py` (175) | Key-Minting/-Verwaltung (siehe §3). |
| `frontend/` | HyoAI v1.8.2 als Git-Subtree + deutscher Locale-Overlay-Commit; statischer Export `frontend/out` wird per rsync deployed. |
| `asr/` | Parakeet-TDT-0.6b-v3-FastAPI-Service (upstream `groxaxo/...` + Eintrag `parakeet-primeline-de`); OpenAI-kompatible `/v1/audio/transcriptions`, Health `/health`. |
| `engine/` | gewell-Engine-Quellspiegel (`leDissolution/gewell`, Stand `305b28c`). |
| `proxy/README.md`, `TODO.md` | Betriebsdoku bzw. Entstehungshistorie. **Teils veraltet** (siehe offene Fragen). |

---

## 2. Alle vorhandenen HTTP-Endpunkte

Dispatch in `hyoai-serve.py`: `do_GET = do_HEAD = do_POST = do_PUT =
do_DELETE = do_OPTIONS = _route`. `Handler._route` matcht in dieser Reihenfolge:

| Pfad | Methoden | Auth | Handler | Ziel / Zweck |
|---|---|---|---|---|
| `/llm/*` (Prefix `--prefix`, Default `/llm`) | alle (geleitet) | **Key-Gate** | `_proxy()` → `Upstream.exchange()` | gewell `127.0.0.1:8889`. Passthrough für `/v1/chat/completions`, `/v1/completions`, `/v1/models`, `/health`, `/metrics` u. a. |
| `/llm/props` | GET/HEAD | Key-Gate | `_proxy()` → `Props.snapshot()` | llama.cpp-artige Capabilities (synthetisiert, s. §6), TTL-Cache `--props-ttl` (15 s). |
| `/asr`, `/asr/*` | GET/POST | **Key-Gate** | `_asr()` → `asr_exchange()` | parakeet `127.0.0.1:5092` (`--asr-url`; Startskript-Default `http://127.0.0.1:5092`). Genutzt: `POST /asr/v1/audio/transcriptions`, `GET /asr/health`. Body-Cap `ASR_MAX_BODY_BYTES` 64 MiB → 413. |
| `/mic/mic.js`, `/mic/strings.<lang>.json` | GET/HEAD | keine | `_mic_static()` | Whitelist (`mic.js` + `strings.<lang>.json`), `cache-control: no-store`. |
| `/mcp` (auch `/mcp/*`) | POST, DELETE (GET → 405) | **keine** (öffentlich) | `_mcp()` | MCP-Streamable-HTTP-Subset, s. §7. JSON-RPC, Body-Cap `MCP_BODY_LIMIT` 1 000 000 Bytes → 413, Content-Type muss `application/json` sein → 415. |
| `/img/<id>.png` | GET/HEAD | keine | `_img()` | Job aus `ImageJobs` oder `_disk_job()`-Fallback; nur bei `status == done`; Stub-Bytes oder Flux-Artefakt `<artifact_dir>/<id>.png`; `?download=1` → `content-disposition: attachment`. pending/unknown → 404. |
| `/img/<id>.json` | GET/HEAD | keine | `_img()` → `_img_json()` | Job-Status `{id, status, phase, backend, seed, error, url, created, finished}`; von `imgview.js` gepollt. |
| `/imgview/imgview.js`, `/imgview/strings.<lang>.json` | GET/HEAD | keine | `_imgview_static()` | Whitelist wie `/mic/`. |
| `/healthz` | GET | keine | `_route()` | Probe-JSON: `status, site, upstream, api_keys` (+ `asr`, `image_gen, image_backend, mcp_rate, mcp_exempt` wenn aktiv). |
| `/config.json` | GET | keine | `_static()` | aus `--config` (`gpu25:~/hyoai/public/config.json`), `cache-control: no-store`, **ohne Credentials**. |
| `/` + alle übrigen Pfade | GET/HEAD (sonst 405) | keine | `_static()` → `_resolve()` | statischer Build `--site` (`~/hyoai/out`); Path-Traversal-Guard, Trailing-Slash-Fallback `<route>/index.html`, `404.html`-Fallback. `.html`-Antworten erhalten injected Scripts (§6). Alle statischen Antworten: `cache-control: no-store` (der `_next/static`-Immutable-Block ist auskommentiert). |

**Injizierte Scripts** (in `_static()`, via `inject_defaults()` als Erstes in `<head>`, vor dem Pre-Paint-Script der App):
`ui_defaults()`-Seed-Script + (falls `--mic`) `<script src="/mic/mic.js" defer
data-asr="/asr/v1/audio/transcriptions" data-max-seconds="…">` + (falls
`--image-gen`) `<script src="/imgview/imgview.js" defer>`.

**MCP-JSON-RPC-Methoden** (`mcp_handle_message`): `initialize` (Session-ID im
Header `mcp-session-id`, nicht in der Message; Protokoll-Defaults
`MCP_SUPPORTED_PROTOCOLS = ("2025-06-18","2025-03-26","2024-11-05")`,
`MCP_SERVER_INFO = aibuddy-images 0.1.0`), `notifications/*` (202), `ping`,
`tools/list` (`generate_image`), `tools/call`; unbekannte Methode → -32601;
fehlende/ungültige Session → 404/-32001. `DELETE /mcp` verwirft die Session (202).

**Interne Upstream-Aufrufe** (nicht öffentlich): gewell `GET /metrics`
(`fetch_capacity`, Regex auf `gewell:kv_cache_capacity_bytes{tier="gpu"}`) und
`GET /v1/models` (`Props.model_alias`); strata `GET /metrics`, `POST /v1/vram`;
Studio `GET /api/health`, `POST /api/generate`, `GET /api/jobs/<id>`.

---

## 3. API-Key-Verwaltung

**Store** (`auth/keys.example.json` als Vorlage; echt auf gpu25, Mode 0600,
außerhalb des Repos):

```json
{ "version": 1, "default": "<label>",
  "keys": [ { "label": "<label>", "value": "abk_<32 hex>", "created": "<ISO>", "rotated": "<ISO>?" } ] }
```

Ein Eintrag trägt entweder ein Plaintext-`value` oder einen `sha256`-Digest
(`load_keys` akzeptiert beides). `default` markiert nur den primären Key.

**Minting** (`proxy/buddy-keys.py`): `new_key()` = `"abk_" +
secrets.token_hex(16)`. Kommandos `add|remove|rotate|show|list|default`;
`write_store()` schreibt atomar (tmp + `os.replace`) und setzt Mode 0600.
Store-Pfad: `$AI_BUDDY_KEYS` oder Default `~/ai-buddy/auth/keys.json` —
dieselbe Variable steuert Skript **und** Proxy (`start-hyoai.sh`:
`HYOA_KEYS_FILE` → `AI_BUDDY_KEYS` → Default).

**Validierung im Proxy** (`hyoai-serve.py`):

- `load_keys(path)` — liest den Store, **mtime-gecacht** (`_cache`);
  fehlende/ungibbare Datei → keine Keys → **Gate aus**.
- `provided_key(headers)` — liest `Authorization: Bearer …` oder `x-api-key`
  (case-insensitive `bearer `-Präfix wird abgeschnitten).
- `match_key(candidate, keys)` — SHA-256-Digest des Kandidaten, danach
  `hmac.compare_digest` pro Eintrag (Plaintext **oder** Digest) — Konstantzeit.

**Gate-Abdeckung:** nur `/llm/*` und `/asr/*` (`_proxy()`, `_asr()`).
Fehlend/falsch → `401` mit Body
`{"error":{"message":"missing or unknown api key","type":"invalid_request_error","code":"invalid_api_key"}}`
und `WWW-Authenticate: Bearer realm="ai-buddy"`.

**Nicht abgedeckt (bewusst offen):** `/mcp`, `/img/*`, `/imgview/*`, `/mic/*`,
`/healthz`, `/config.json`, alle statischen Pfade. Begründung (Code-Kommentar
+ README): MCP-Header aus `config.json` werden an den Browser ausgeliefert und
können daher kein Geheimnis tragen; `/mcp` schützt stattdessen das
IP-Rate-Limit (§7).

**Grundsatz:** Der Proxy gibt **niemals** einen Key aus — weder in
`config.json` noch im HTML (`_static()`-Kommentar; Smoke-Check
"no credential is served with the site"). Keys werden pro Gerät manuell in
HyoAI eingetragen (§4). `rotate` macht alte Keys ab der nächsten Anfrage
ungültig; kein Neustart nötig (mtime-Cache).

---

## 4. Browser-Authentifizierung

**Es gibt keine Browser-Authentifizierung im Sinn von Login/Session/Cookie.**
Die Seite ist öffentlich; Absicherung erfolgt ausschließlich über das
API-Key-Gate (§3). Konkreter Ablauf:

1. Nutzer öffnet HyoAI → *Settings → Models → API key* und gibt seinen Key
   (`abk_…`) einmal pro Gerät ein.
2. HyoAI speichert ihn im `localStorage` dieses Browsers als
   `lc:config`-Override (`ConfigOverride`, `models[].apiKey`) und sendet ihn
   bei jedem `/llm`-Aufruf als `Authorization: Bearer`.
3. `mic.js` `findApiKey()` liest denselben Key aus `lc:config` (bevorzugt den
   Eintrag zum `defaultModel`, sonst den ersten mit `apiKey`); Fallback:
   Regex-Scan `/abk_[A-Za-z0-9_\-]{8,}/` über alle `lc:*`-Werte. Ohne Key geht
   der `/asr`-Aufruf ohne Header → 401.

**Wichtig / nicht verwechseln:** Das injizierte `ui_defaults()`-Script schreibt
zwar `localStorage` (`lc:settings`, `lc:skin`, `lc:locale`, `theme`, Marker
`lc:buddy-prompt`, `lc:buddy-tools`, `lc:buddy-settings`, `lc:buddy-version`),
das ist aber **Config-Seeding, keine Authentifizierung** (Seed-/Enforce-
Semantik mit `seedVersion`-Zwangsdurchlauf, s. §6). Es gibt keine CSRF-Token
(nötig, da Header-Auth ohne Cookies), keine Accounts, keine Quotas pro Key und
keine Key-Revocation außerhalb von `buddy-keys.py remove/rotate`.

---

## 5. Weiterleitung von Requests und Streaming-Responses

**Upstream-Verbindung** (`Upstream.exchange`): `http.client.HTTPConnection`
mit `timeout=None`, streicht `HOP_BY_HOP`-Header + `host`, setzt
`connection: close`. **Keine Connection-Pooling/Wiederverwendung** — pro
Request eine neue TCP-Verbindung.

**`_proxy()`-Ablauf:** Body via `content-length` lesen → Key-Gate → ggf.
`/props`-Short-Circuit → Transformationen (§6) → `_upstream_try()` → Antwort
kopieren.

**Antwort-Kopieren:** `send_response(status)` + alle Upstream-Header außer
`HOP_BY_HOP`, `server`, `content-length`; dazu Annotationen
`x-gewell-max-tokens` (bei injizierten Cap), `x-gewell-audio-transcripts`,
`x-gewell-system-prompt` (§6). Bei deklariertem `content-length` Chunk-Kopie
(64 KiB); sonst **SSE-Passthrough**: zeilenweises Lesen, chunkierte
Transfer-Encoding mit Flush pro Zeile.

**`stream_paced()`** (optional, `--stream-pace-ms`, Default 0 = aus): retimet
SSE-Frames auf einen geraden Takt (Queue + Reader-Thread, erstes Frame sofort,
`max_backlog=6` begrenzt Zusatzlatenz). Der Server setzt
`disable_nagle_algorithm = True`, damit kleine SSE-Frames nicht im Kernel
koaleszieren.

**`_upstream_try()` (Budget-Retry):** Bei einem 400, das nur durch das
injizierte `max_tokens` entstand (`budget_error()` matcht "exceed the
configured GPU KV capacity" / "budget"), wird dieselbe Anfrage mit kleinerem
Cap wiederholt (`injected` → `max(injected//4, 256)` → `256`); ein vom Client
gewolltes 400 geht über einen `Refusal`-Shim unverändert durch.

**Server:** `ThreadingHTTPServer`, `daemon_threads = True` — ein Thread pro
Verbindung; `SIGTERM`/`SIGINT` → sauberer Shutdown.

**ASR-Weiterleitung** (`asr_exchange`): Raw-Socket + optional TLS
(`ssl.create_default_context()`), streicht `host`, `authorization`,
`x-api-key`, `cookie` — **Credentials werden nie an parakeet weitergereicht**.
Antwort wird vollständig gelesen (kein Streaming); Timeouts
`ASR_CONNECT_TIMEOUT=5 s`, `ASR_READ_TIMEOUT=120 s`.

**MCP:** Ein JSON-RPC-POST pro Anfrage, **kein Server-→-Client-Stream**
(`GET /mcp` → 405 "no server stream"). Sessions sind eine In-Memory-`set`
(`imggen["sessions"]`).

**Bild-Auslieferung** (`_img`): Artefakt wird vollständig in den RAM gelesen
und ausgeliefert (keine Streaming-Auslieferung von Dateien).

---

## 6. KI-spezifische Request- und Response-Transformationen

### Request-Seite

| Transformation | Funktion | Detail |
|---|---|---|
| Output-Cap-Injection | `normalize_max_tokens(body, default)` | Füllt fehlendes/`-1`-`max_tokens` mit Default (`--max-tokens`; CLI-Default 2048, Startskript 4096). Gewell sonst Default 256 (stille Kürzung) bzw. Ablehnung von `-1`. |
| Audio-Attachment-Transkription | `transcribe_input_audio(mic, body)` | Ersetzt **jede** `input_audio`-Part (base64) durch `{"type":"text","text":"(Audio transcript) …"}` via parakeet (`transcribe_bytes` → `build_multipart`). Cap `ASR_MAX_AUDIO_BYTES=20 MB`; erster Fehler → `AsrError` → HTTP-Fehler an den Client. |
| System-Prompt-Injection | `inject_system_prompt(body, prompt, only_if_absent)` | **Nur** aus `--system-prompt` (CLI). Der `config.json`-`systemPrompt` wird stattdessen in den Browser geseedet (§4), damit ihn der Nutzer lesen/ändern kann. Prompt wird byte-identisch vorangestellt (Prefix-Cache), eigener Conversation-Prompt bleibt danach. |
| Content-Length-Reparatur | `_headers_for(body)` | Setzt `content-length` nach Body-Mutation neu. |

### Response-Seite

| Transformation | Funktion | Detail |
|---|---|---|
| Header-Annotationen | `_proxy()` | `x-gewell-max-tokens: <n> (injected)`, `x-gewell-audio-transcripts: <count>`, `x-gewell-system-prompt: injected\|kept (<n> chars)`. |
| Cap-Synthesis | `Props.snapshot()` / `derive_context_tokens()` / `fetch_capacity()` | `GET /llm/props` wird **synthetisiert**: `n_ctx` aus gewells KV-Capacity-Metrik (`usable = capacity - LOCAL_RING_BYTES`, `GLOBAL_BYTES_PER_TOKEN=26240`, Ganze 256-Token-Seiten), Fallback `--ctx-fallback` 65536; `model_alias` aus `/v1/models`; `modalities.vision/audio`; `chat_template_caps.supports_tool_calls`; `total_slots`. TTL-Cache. |
| Tool-Result-Text | `_start_flux_job()` / `mcp_handle_message()` | Flux-Pfad: Text instruiert das Modell, den Markdown-Bildlink `![generated image](/img/<id>.png)` in die finale Antwort zu aufnehmen; Stub-Pfad: Placeholder-Markdown. |
| Job-Status-Schema | `_img_json()` | `{id, status, phase, backend, seed, error, url, created, finished}`. |
| Config-Seed-Script | `ui_defaults()` + `inject_defaults()` | Aus `config.json` (`uiDefaults`, Root-`systemPrompt`, `seedVersion`) wird ein Seed-Script erzeugt und in `<head>` injiziert. Validiert gegen Whitelists (`SKIN_IDS`, `LANG_IDS`, `THEME_IDS`, `CHAT_WIDTH_IDS`, `TOOL_POLICIES`) und `SETTING_RANGES` (Sampling-/Penalty-Grenzen; `presencePenalty`/`frequencyPenalty` ≠ 0 → Log-Warnung, gewell antwortet 400). |
| Budget-Retry | `_upstream_try()` | s. §5 (verändert den **Request**-Body nachträglich). |

**Nicht transformations-behaftet:** Video wird nicht unterstützt; PDFs werden
client-seitig von HyoAI verarbeitet (nicht im Proxy).

---

## 7. Tool-Calling und Tool-Ausführung

Es gibt **zwei getrennte Mechanismen**:

### a) Modell-native Tool-Calls (im Browser ausgeführt)

Das `tools`-Array wird im Chat-Body zum Modell mitgesendet; **ausgeführt** wird
client-seitig von HyoAI (eingebautes `clock`-Tool `current_time`, sowie MCP-
Tools aus `config.json` `mcp.servers`). Der Proxy sieht und validiert diese
Calls **nicht**; er meldet nur via `/props` die Capability
`supports_tool_calls` und seedet Werkzeug-Richtlinien
(`uiDefaults.tools.policies`, z. B. `clock/current_time: allow`) in den
Browser. Policy-Auswertung (`ask|allow|deny`) passiert in HyoAI.

### b) Proxy-hosted MCP-Server `/mcp` (Bild-Tool)

- **Server:** `aibuddy-images 0.1.0`, ein Tool `generate_image`
  (`IMAGE_TOOL`): `prompt` (required), optionales `image` (`{data|url}`),
  `width`/`height` (Default 1024, Vielfache von 32).
- **Ausführung Stub** (`--image-backend stub`): `ImageJobs.create()` →
  sofort `done`, liefert `proxy/img/stub.png`.
- **Ausführung Flux** (`--image-backend flux`, Startskript-Default):
  `_start_flux_job()` legt einen Job an und startet
  `fluxctl.FluxOrchestrator.run()` in einem Daemon-Thread. Phasen:
  `idle_wait` (strata muss idle sein, `IDLE_TIMEOUT_S=90`) → `shrink`
  (`ensure_free`: Ziel `FREE_TARGET_MIB=10240`, absoluter
  `reserve_mib` + widening-Marge, bis 6 Versuche, per `GET /metrics`-Readback
  verifiziert) → `start` (Studio-Subprozess `run.sh`, `KLEIN_PORT=7866`,
  `CUDA_VISIBLE_DEVICES=0`, Health-Poll bis 300 s) → `generate`
  (`POST /api/generate`, multipart, `steps=16`, optional
  Input-Image) → Job-Poll `GET /api/jobs/<id>` (2 s, Timeout 600 s) → `copy`
  (Bild-Bytes nach `<artifact_dir>/<id>.png`) → `done`; im `finally`:
  `studio_stop` (terminate → 15 s Grace → kill), 2 s Pause,
  `restore_reserve` auf den **konfigurierten** Idle-Reserve
  (`DEFAULT_IDLE_RESERVE_MIB=512`, verifizierter Retry).
  **Single-Flight-Lock:** gleichzeitig nur ein Job; zweiter Aufruf →
  "another image job is already running".
- **Input-Image:** `_image_input_bytes()` (akzeptiert `data`/base64/Data-URL,
  auch im `url`-Feld) bzw. `_fetch_public_image()` mit **SSRF-Guard** (nur
  http/https, lehnt private/loopback/link-local/unspecified ab, `urljoin`
  gegen Site-Base aus `Host` + `X-Forwarded-Proto`, Cap 20 MB,
  UA `aibuddy-proxy`, Timeout 30 s).
- **Rate-Limit:** `McpRateLimiter` — fix 3600-s-Fenster **pro IP**, zählt nur
  `tools/call`-Messages, Exempt-Liste (`--mcp-exempt`), Überschuss → `429` +
  JSON-RPC-Fehler `-32029` + `Retry-After`. Client-IP via `_client_ip()`
  (erster `X-Forwarded-For`-Hop → `X-Real-IP` → Peer; Uberspace setzt XFF,
  in Produktion verifiziert). Default `--mcp-rate 6`/h (`0` = aus). Die
  Exempt-Liste muss bei wechselnder Maintainer-IP nachgezogen werden.
- **Jobs/State:** `ImageJobs` (In-Memory-Dict + `_seq`, IDs
  `<uuid8>-<seq:04d>`); `_disk_job()` rekonstruiert done-Jobs aus dem Artefakt-Verzeichnis
  nach Proxy-Restart (ID-Regex `^[A-Za-z0-9_-]{1,64}$`, kein Path-Traversal).
- **Client-Seite:** HyoAI-MCP-Client bindet `/mcp` über `config.json`
  `mcp.servers` ein; das Tool-Timeout (~60 s) begrenzt den Aufruf —
  das Ergebnis ist ein Job-Link, `imgview.js` pollt `/img/<id>.json` und
  swappt die Inline-Anzeige.

---

## 8. Zuordnungsvorschlag: Uberspace / OpenWrt / KI-VM

Zuordnung der **vorhandenen** Funktionen (keine neuen Features). Zielbild aus
der Task-Beschreibung: Uberspace = HTTPS/Web-UI/Weiterleitung, OpenWrt =
generisches Go-Gateway (Auth/AuthZ/Routing), KI-VM = Inferenz-Adapter +
KI-Funktionen.

| Vorhandene Funktion (aktuell `hyoai-serve.py`/`fluxctl.py`) | Zielkomponente | Bemerkung |
|---|---|---|
| TLS/HTTPS für `ai.kombrink.page` | **Uberspace** | besteht bereits (`uberspace web backend / → localhost:8888`); künftig WireGuard statt autossh. |
| Statische Web-UI (`frontend/out`) | **Uberspace** | aktuell von gpu25 ausgeliefert. Die HTML-Injection (`ui_defaults`-Seed, Mic-/Imgview-Tag) muss mitwandern oder build-/deploy-seitig gelöst werden; `config.json` muss dort lesbar sein. |
| `/config.json`-Auslieferung | **Uberspace** oder Gateway | wird pro Request mit mtime-Cache gelesen; enthält bewusst keine Secrets. |
| API-Key-Gate (`load_keys`/`provided_key`/`match_key`, 401-Semantik) | **OpenWrt-Gateway** | Key-Store muss für das Gateway lesbar sein (Datei-Sync oder Key-Service); mtime-Cache für Hot add/remove erhalten. |
| IP-Rate-Limit `/mcp` (`McpRateLimiter`, `_client_ip`) | **OpenWrt-Gateway** | XFF-Vertrauenskette neu definieren; Exempt-Liste (Maintainer-IP) muss bei IP-Wechsel nachgezogen werden. |
| Pfad-Routing `/llm`→Inferenz-Adapter, `/asr`→ASR, `/mcp`+`/img`→Bild-Tool | **OpenWrt-Gateway** | reiner Router; SSE-Passthrough **ohne Pufferung**. |
| `/healthz` | **OpenWrt-Gateway** (aggregiert) | interne Probes der Einzelteile bleiben. |
| gewell-Forwarding + Transformationen (`normalize_max_tokens`, `inject_system_prompt`, `_upstream_try`, `Props`/`derive_context_tokens`) | **KI-VM** | engine-spezifisch (KV-Metrik-Name, Fehler-Strings, Modellkonstanten `LOCAL_RING_BYTES`/`GLOBAL_BYTES_PER_TOKEN` für gemma4-31b-g32 fp8). |
| Audio-Attachment-Transkription (`transcribe_input_audio`) | **KI-VM** | läuft im Request-Pfad **vor** gewell; ASR-Service ist host-lokal (`:5092`). |
| MCP-Server `/mcp` + `ImageJobs` + `/img/*` + `/imgview/*` | **KI-VM** | State in-memory; Artefakt-Verzeichnis host-lokal. |
| Flux-Orchestrierung (`fluxctl.FluxOrchestrator`) | **KI-VM** | **zwingend host-lokal**: strata-Launch-JSON (mit API-Key) unter `~/.local/state/strata/...`, Studio-Subprozess, `CUDA_VISIBLE_DEVICES`, GPU. |
| Asset-Auslieferung `/mic/*`, `/imgview/*` | **KI-VM** oder Uberspace | statisch, Whitelist; bei UI-Migration nach Uberspace mitziehen. |
| `buddy-keys.py` | wo der Key-Store liegt | schreibt atomar (0600); beim Gateway-Zugriff entscheiden: Datei-Sync oder Key-Service. |
| Start/Stop/Supervision (`start-hyoai.sh --supervise`, systemd-Units) | **pro Komponente** | je Ziel-Host eigene Unit; `sync-to-gpu25.sh` muss pro Komponente splitten. |

---

## 9. Abhängigkeiten, die eine Trennung erschweren

1. **HTML-Injection koppelt UI-Auslieferung an Config + Feature-Flags.**
   `ui_defaults()`/`inject_defaults()`/Mic-/Imgview-Tags hängen an `--mic`/
   `--image-gen` und lesen `config.json` pro Request (mtime-Cache). Zieht die
   UI nach Uberspace, muss die Injection dort nachgebildet oder in einen
   Build-/Deploy-Schritt verlagert werden.
2. **Key-Store ist eine lokale Datei auf gpu25** (`~/ai-buddy/auth/keys.json`,
   0600), geschrieben von `buddy-keys.py`. Ein OpenWrt-Gateway braucht
   Lesezugriff (Datei-Sync, geteiltes Volume oder Key-Service); die
   sofortige Wirksamkeit via mtime-Cache muss erhalten bleiben.
3. **`fluxctl` ist host-gebunden:** strata-Launch-JSON mit API-Key,
   Studio-Subprozess (`run.sh`), `CUDA_VISIBLE_DEVICES`, Artefakt-Dir.
   Bild-Orchestrierung kann die KI-VM nicht verlassen; `/img`-Auslieferung
   liest dasselbe Artefakt-Verzeichnis — entweder ko-lozieren oder Artefakt-
   Store einführen.
4. **`/props`-Synthese ist an gewell-Interne gekoppelt** (Metrik-Name
   `gewell:kv_cache_capacity_bytes`, modell-spezifische Konstanten für
   gemma4-31b-g32 fp8). Gehört zum Inferenz-Adapter; bricht bei
   Engine-/Modellwechsel.
5. **Audio-Transkription mutiert den Chat-Body vor gewell**
   (`transcribe_input_audio`). Muss auf dem Hop zwischen Gateway und gewell
   liegen (oder das Gateway selbst ASR aufrufen — bräuchte dann ASR-Endpoint
   und Body-Parsing).
6. **Streaming-Pfad:** SSE wird zeilenweise chunked mit Flush weitergereicht,
   optional gepaced, Nagle deaktiviert. Jeder Zwischenschritt (heute Uberspace-
   Backend/Tunnel, künftig OpenWrt) muss reiner Passthrough oder korrekt
   streaming sein — Pufferung bricht TTFT und Token-Rhythmus.
7. **In-Memory-State:** MCP-Sessions (`set`), `ImageJobs`-Dict, Rate-Limiter-
   Hits, Single-Flight-Lock sind prozesslokal. Split/Skalierung braucht
   Sticky-Routing oder externen State; ein Restart verliert pending Jobs
   (done-Jobs überleben via `_disk_job`).
8. **Client-IP-Kette:** `_client_ip` vertraut dem ersten XFF-Hop (Uberspace
   setzt XFF, verifiziert). Mit WireGuard/OpenWrt dazwischen ändert sich die
   IP-Semantik; das Rate-Limit-Exempt (Maintainer-Residential-IP, in
   `start-hyoai.sh` als `HYOA_MCP_EXEMPT`-Default) ist ein bekannter
   Operation-Bruch (IP wechselt).
9. **`/mcp` ist bewusst ohne Auth** (Browser-MCP-Client kann keinen Secret-
   Header senden, s. §3). Führt das Gateway Auth ein, muss ein
   key-loser Pfad für Browser-MCP-Clients bleiben oder Rate-Limit-only akzeptiert werden.
10. **Budget-Retry `_upstream_try`** schreibt den Request-Body nach und
    hängt an gewells Fehler-Strings — engine-spezifische Kopplung im
    Inferenz-Adapter.
11. **Deployment-Werkzeuge setzen den Monolithen voraus:**
    `sync-to-gpu25.sh` synchronisiert `proxy/`+`config/` per rsync auf einen Host; systemd-
    Units wrappen Startskripte mit `--supervise`; PID-Files in `/tmp`;
    `smoke-test.py` zielt auf einen Origin für UI **und** API. Ein Split
    braucht Deployment und Tests pro Komponente.
12. **Doku-Drift:** `proxy/README.md` beschreibt teils den Zustand vor dem
    Subtree-Umzug (UI-Port 4118 in einem Beispiel, "MCP ist aus
    (`mcpServers: []`)" — `config.json` hat inzwischen `mcp.servers`). Das
    Inventar folgt dem **Code**, nicht der README; beim Split ist die Doku
    pro Komponente neu zu schreiben.

---

## Offene Fragen

- **Repo/Deployment-Divergenz (CORS):** gpu25 läuft der CORS-Build `2afdd35`,
  das Repo wurde auf `24dc7b7` zurückgesetzt. Welche Variante ist die Soll-
  Version? (CORS-Commit war per Anweisung zurückgesetzt, Deployment nicht.)
- **Live-Verifikation:** gpu25 war bei der Aufnahme nicht per SSH erreichbar
  (Banner-Timeout), öffentliche Seite 502 — dieses Inventar ist reine
  Repo-Analyse; der Ist-Zustand der laufenden Dienste ist damit nicht
  gegengeprüft.
- **Key-Store-Zugriff für das OpenWrt-Gateway:** Datei-Sync vs. Key-Service?
- **HTML-Injection bei UI-Migration:** Nachbau auf Uberspace oder Verlagerung
  in den Build?
- **`/mcp`-Auth-Konzept:** bleibt rate-limit-only, oder führt das Gateway eine
  key-lose Browser-MCP-Ausnahme ein?
- **In-Memory-State bei Multi-Instanz:** Sticky-Routing vs. externer State
  für MCP-Sessions/ImageJobs/Rate-Limit.
- **XFF-Kette nach WireGuard/OpenWrt** und Pflege der Exempt-IP.
- **`smoke-test.py`-Split:** Monolith-Annahme (ein Origin) pro Komponente
  neu schneiden.