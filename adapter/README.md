<!-- pi-language: de -->
# Minimal-Inferenzadapter (Task 14a)

Eine schlanke, eigenständige Python-Komponente **parallel** zum bestehenden
`proxy/hyoai-serve.py`. Sie übernimmt ausschließlich die für Production V1
benötigte Inferenz-Brücke zwischen dem AI-Buddy-Gateway (künftig) bzw. einem
OpenAI-kompatiblen Client und einem gewell-/llama.cpp-Style-Upstream.

**Status:** implementiert und validiert (isolierte Mock-Tests + begrenzte
Live-Tests auf gpu25 gegen das laufende Gewell-Backend, dann wieder beendet).
Kein dauerhafter Dienst, kein Autostart.

---

## 1. Architektur und Verantwortlichkeiten

Der Adapter lauscht auf eine konfigurierbare Adresse (Standard
`127.0.0.1:8886`) und leitet OpenAI-kompatible LLM-Anfragen an einen
gewell-Upstream (Standard `127.0.0.1:8889`) weiter. Er ist bewusst **dünn**
gehalten:

```text
Client / Gateway  ──HTTP──▶  inference_adapter  ──HTTP──▶  gewell (llama.cpp-Style)
                              (diese Komponente)            (Inferenz-Engine)
```

Verantwortungen des Adapters:

- OpenAI-kompatible LLM-Endpunkte bereitstellen (`/v1/models`,
  `/v1/chat/completions`, `/v1/completions`).
- Gewell-/llama.cpp-Kompatibilität für HyoAI: `GET /props` mit echten
  Fähigkeiten (Kontextgröße, Modalitäten, Tool-Support), abgeleitet aus dem
  lebenden Upstream statt aus statischer Config.
- Bewährte Kontext- und Token-Limit-Logik (siehe §3).
- SSE-Streaming **ohne zusätzliche Pufferung** (Direkt-Weitergabe Zeile für
  Zeile, chunked).
- Client-Cancellation zum Upstream propagieren.
- Begrenzte Timeouts und kontrollierter Ressourcenverbrauch.
- Einfacher Health-Endpoint (`/healthz`, öffentlich, nicht sensibel).
- Vertrauensgrenze für die internen Gateway-Header (siehe §5).

**Nicht** Verantwortungen (bewusst entfallen, vom Gateway übernommen oder außerhalb
von Production V1): keine API-Key-Datenbank/-Validierung, kein Rate-Limiting,
keine Ressourcenverteilung/fair sharing, keine Benutzerverwaltung, keine
WebUI-Auslieferung, keine Browser-Konfigurationsverwaltung, keine ASR-/TTS-/
Bildgenerierung, keine Tool-Orchestrierung.

---

## 2. Übernommene und entfallene Proxy-Funktionen

| Funktion (hyoai-serve.py) | Adapter | Anmerkung |
|---|---|---|
| `normalize_max_tokens` | **übernommen** | Output-Cap füllen, `-1`/fehlend ersetzen |
| `budget_error` + KV-Budget-Retry (`_upstream_try`) | **übernommen** | Retry mit kleinerem Cap bei KV-Ablehnung |
| `fetch_capacity` / `derive_context_tokens` | **übernommen** | n_ctx aus gewell `/metrics` (2048-MiB-Formel) |
| `Props` (llama.cpp-`/props`) | **übernommen** | Modellinfos/Modalitäten/Tool-Support, TTL-Cache |
| `model_alias` aus gewell `/v1/models` | **übernommen** | echter Modell-ID |
| System-Prompt-Injection (`inject_system_prompt`) | **übernommen** | optional, `--system-prompt[-if-absent]` |
| SSE-Streaming (Zeilenweise, chunked) | **übernommen** | aber **ohne** `stream_paced` |
| `stream_paced` (SSE-Pacing/Burst-Glättung) | **entfallen** | Task verlangt „ohne zusätzliche Pufferung" |
| HOP_BY_HOP-Header-Filtering | **übernommen** | + internes Strippen (siehe §5) |
| Key-Gate (`load_keys`/`match_key`) | **entfallen** | Gateway authentisiert; Adapter hat keine Key-DB |
| ASR / `input_audio`-Transkription | **entfallen** | außerhalb von Production V1 |
| Bildgenerierung (`/mcp`, `/img`, flux) | **entfallen** | außerhalb von Production V1 |
| `McpRateLimiter` | **entfallen** | Gateway übernimmt Rate-Limiting |
| Statische Dateien / WebUI / `ui_defaults` | **entfallen** | Gateway/Webserver liefert die UI aus |
| CORS-Wildcard + Preflight | **entfallen** | Adapter ist server-zu-Server, kein Browser-CORS nötig |

---

## 3. Kontext- und Token-Limit-Logik (übernommen, bewährt)

- **`normalize_max_tokens`:** HyoAI sendet `max_tokens` nur, wenn der Nutzer das
  Feld füllt; „unlimited" ist `-1` (gewell lehnt ab, erlaubt ist 1..context).
  Gewell defaultet auf 256 (schneidet Antworten ab). Der Adapter füllt einen
  fehlenden/ungültigen Cap mit `--max-tokens` (Standard 2048; `0` = nie injizieren).
- **KV-Budget-Retry:** Lehnt gewell mit „exceed the configured GPU KV capacity"
  ab und war es der injizierte Cap, wiederholt der Adapter mit `cap//4` (min.
  256) und zuletzt 256 — der Prefix-Cache macht den zweiten Prefill günstig.
- **`derive_context_tokens`:** `n_ctx = (KV-Pool - Ring) // 26240`, auf 256er
  Seiten abgerundet. Der Pool wird live aus `gewell:kv_cache_capacity_bytes{tier="gpu"}`
  in gewell`s `/metrics` gelesen; Fallback `--ctx-fallback` (65536) oder
  festes `--ctx`. Live auf gpu25 ermittelt: **105216** Tokens.

Seit Task 15d.2a läuft der Staging-Adapter im **dynamischen Modus**
(`--budget-mode cap`): Die statische Cap-Injection bleibt als Modus
`static` erhalten, die dynamische KV-basierte Budgetierung ist
Abschnitt 13 gewidmet.

---

## 4. Konfiguration und Endpunkte

Start (wichtigste Optionen; vollständige Liste: `--help`):

```bash
python3 inference_adapter.py \
  --listen-host 127.0.0.1 --listen-port 8886 \
  --upstream-host 127.0.0.1 --upstream-port 8889 \
  --prefix /llm \
  --trusted-gateway 127.0.0.1 \
  --gateway-secret-file /etc/ai-buddy-adapter/gateway-auth.txt \
  --required-privilege service.llm \
  --max-tokens 2048 --ctx 0 --ctx-fallback 65536 \
  --max-connections 16 \
  --model gemma-4-31b-g32 \
  --upstream-timeout 120 --request-timeout 300 --max-body-bytes 33554432
```

| Option | Bedeutung |
|---|---|
| `--listen-host/--listen-port` | Bind-Adresse (Loopback halten, sofern nicht konfiguriert) |
| `--upstream-host/--upstream-port` | gewell-Adresse |
| `--prefix` | Gateway-Route-Präfix zum Strippen; sowohl präfixierte als auch nackte Pfade werden akzeptiert |
| `--trusted-gateway` | Quell-IP, deren `X-AI-Buddy-*` vertraut wird; leer = geschützte Endpunkte lehnen alle ab (fail-closed) |
| `--gateway-secret-file` | Datei mit dem Shared Secret, das das vertraute Gateway als `X-AI-Buddy-Gateway-Auth` vorweisen muss (R45); leer = nur Quell-IP-Prüfung |
| `--required-privilege` | Privileg, das in `X-AI-Buddy-Privileges` enthalten sein muss |
| `--max-connections` | Maximalezahl gleichzeitig bearbeiteter Requests (Standard 16); darüber 503 (R46) |
| `--max-tokens` | injizierter Output-Cap (0 = nie) |
| `--ctx` / `--ctx-fallback` | Kontext für `/props` (0 = aus Upstream ableiten) |
| `--system-prompt` / `--system-prompt-if-absent` | serverseitige Prompt-Injection (inline oder `@datei`) |
| `--upstream-timeout` | begrenzter Socket-Timeout für Upstream (Standard 120 s) |
| `--request-timeout` | begrenzter Timeout pro Anfrage auf der Listen-Seite (Standard 300 s) |
| `--max-body-bytes` | Request-Body-Obergrenze (Standard 32 MiB, darüber 413) |

Endpunkte (nach Prefix-Stripping):

| Methode | Pfad | Schutz | Verhalten |
|---|---|---|---|
| GET | `/healthz` (auch ohne Präfix) | öffentlich | `{"status":"ok",...}` |
| GET | `/props` | geschützt | llama.cpp-Style-Fähigkeiten (lokal answered) |
| GET | `/v1/models` | geschützt | Modellliste (an Upstream weitergeleitet) |
| POST | `/v1/chat/completions` | geschützt | Chat, Non-Stream + SSE |
| POST | `/v1/completions` | geschützt | Legacy-Completions |
| — | sonst | — | 404 |

---

## 5. Sicherheits- und Vertrauensgrenzen

Das Gateway setzt interne Autorisierungs-Header:
`X-AI-Buddy-Principal`, `X-AI-Buddy-Privileges`, `X-AI-Buddy-Request-ID`,
`X-AI-Buddy-Client-IP`.

- **Vertraut nur der konfigurierten Gateway-Adresse:** Die Header werden nur
  ausgewertet, wenn die Quell-IP des Requests exakt `--trusted-gateway`
  entspricht. Andernfalls werden sie ignoriert (fail-closed).
- **Quell-IP allein ist kein hinreichender Schutz (R45, Task 15a):** Die IP-Prüfung
  bleibt als erste Schicht bestehen, wird aber nicht als alleinige
  Sicherheitsgarantie betrachtet — ein Test auf Flint 2 zeigte, dass dessen
  WAN-Masquerade (`masq '1'`) jede LAN→WAN-Weiterleitung auf die Router-IP
  (192.168.0.76) umschreibt, sodass andere LAN-Teilnehmer für den Adapter
  wie das Gateway aussehen. Deshalb zusätzlich ein **Shared Secret**:
  Ist `--gateway-secret-file` gesetzt, muss jeder geschützte Request das
  Secret in `X-AI-Buddy-Gateway-Auth` vorweisen (konstanter Zeitvergleich;
  fehlend/falsch/mehrdutig → 401). Das Secret liegt ausschließlich in einer
  geschützten Konfigurationsdatei (0600/0640), wird nie protokolliert und
  nie an Gewell weitergegeben (der `X-AI-Buddy-*`-Stripping deckt es ab).
  Das Gateway setzt den Header aus seiner eigenen Routenkonfiguration
  (`upstream_secret_file`).
- **Ablehnung bei fehlend/mehrdutig/ungültig:** Auf geschützten Endpunkten führt
  ein fehlender oder leerer Principal, ein mehrdeutiger (duplizierter) Principal
  oder eine nicht vertrauenswürdige Quelle (ungleich der Gateway-Adresse) zu **401**. Ein gültiger
  Principal ohne das erforderliche Privileg führt zu **403**.
- **Keine Weitergabe interner Auth-Header an Gewell:** Vor dem Upstream werden
  alle `X-AI-Buddy-*`-Header sowie `Authorization`, `x-api-key` und `Cookie`
  entfernt (plus HOP_BY_HOP). Gewell (unauthentifiziert, loopback) sieht weder
  die Gateway-Interna noch die Client-Credentials.
- **Genau ein `Content-Length`:** Der Adapter wirft jedes vom Client mitgesandte
  `Content-Length` (Casevarianten) und setzt genau eines für den tatsächlich
  gesendeten Body — wichtig, weil gewell duplizierte `Content-Length`-Header
  ablehnt (bei Mock-Tests nicht spürbar, live schon).
- **Keine öffentliche Freigabe:** Standard-Bind ist `127.0.0.1`; die Validierung
  auf gpu25 erfolgte ausschließlich loopback. Keine Firewall-/Routing-Änderungen.
- **Keine Secrets:** Der Adapter logged nur Request-Zeilen, Principal, Status und
  Dauer — nie Header, Bodies oder Keys.

### 5.1 Unverschlüsselte Gateway-Adapter-Strecke (R52) — behoben in Task 15d.5b

**Historie (Task 15b/15c):** Die Strecke vom Gateway (Flint 2) zum Adapter
(gpu25, `192.168.0.37:8886`) lief als **unverschlüsseltes HTTP über das LAN**.
Risiken: Mitschneiden des `X-AI-Buddy-Gateway-Auth`-Secrets und Fälschen
interner Header; da Flint 2 WAN LAN→WAN-Traffic auf `192.168.0.76` masqueradet
(siehe `staging-gateway-adapter.md` §9.2), erschien ein Angreifer im Flint-2-LAN
zusätzlich als vertrauenswürdige Quell-IP — in Kombination mit einem mitgelesenen
Secret vollständige Identität.

**Aktueller Stand (Task 15d.5b, 2026-12-14 — R52 behoben):** Die Strecke läuft
jetzt über das **WireGuard-Backend-Netz** (`10.78.0.0/24`, Hub Flint 2):

- Der Adapter bindet ausschließlich an die Backend- WireGuard-Adresse
  `10.78.0.10:8886` und vertraut nur der Hub-Quelle `10.78.0.1`
  (`--trusted-gateway 10.78.0.1`). Keine Bindung an die physische LAN-Adresse,
  kein Fallback auf unverschlüsseltes LAN-HTTP: fehlt das WireGuard-Interface,
  verweigert die `ExecStartPre`-Bedingung den Start (das Unit startet nicht
  ungeschützt auf einer anderen Adresse).
- Das Gateway-Upstream der Staging-Route ist `http://10.78.0.10:8886`
  (Verschlüsselung auf Netzwerkebene; das HTTP-Schema bleibt intern korrekt).
- Der Adapter ist über `192.168.0.37:8886` **nicht mehr** erreichbar;
  reguläre LAN-/WLAN-Clients und Uberspace-Peers haben keinen direktiven
  Zugang zum Adapter (verifiziert, siehe `docs/deployment/staging.md` § 9).
- Das Shared Secret (R45) bleibt als zusätzliche Sicherheitsebene verpflichtend
  (Quell-IP-Prüfung + Secret + verschlüsseltes Transportsegment).

Vollständige Architektur, Adressplan, Firewall-Modell, Peer-Verwaltung und
Betriebsanleitung: `docs/deployment/staging.md` § 9.

---

## 6. Unterschiede zwischen produktivem Proxy und Repository

Die im Task-14.0-Backup verifizierte **Produktions**-Fassung
(`hyoai-serve.py`, sha256 `bd741cf1…`, 1815 Zeilen) weicht funktional nur in
einem Punkt vom **Repository**-Stand (`4152873a…`, 1779 Zeilen) ab:

- **CORS-Handling:** Die Produktionsfassung setzt bewusst
  `Access-Control-Allow-Origin: *`, `Access-Control-Expose-Headers`
  (u. a. `mcp-session-id`, `retry-after`, `x-gewell-*`) und beantwortet
  OPTIONS-Preflights (204). Die Repository-Fassung hat kein CORS. Alle übrigen
  ~1779 Zeilen (Gewell-Kompatibilität, Transformationen, Prompt-Injection,
  Token-Limits, Modellinfos, SSE, Zeittool) sind identisch.

**Folge für den Adapter:** CORS ist für ihn irrelevant (server-zu-Server hinter
dem Gateway, kein Browser-CORS), daher übernimmt der Adapter kein CORS. Die
Abweichung Produkt/Repo wird **dokumentiert, nicht angleichen** (keine
produktiven Dateien geändert).

Eigenständige Unterschiede des Adapters zum bestehenden Proxy (bewusst):
kein `stream_paced` (Direkt-Streaming), begrenzte Upstream-/Request-Timeouts
(der Proxy nutzte `timeout=None`), Strippen interner Header + exakt ein
`Content-Length`, 401/403-Vertrauensgrenze statt Key-Gate, keine statischen
Dateien/ASR/Bild/MCP.

---

## 7. Zeittool-Integration

Das Zeittool ist **rein clientseitig** und benötigt **keine serverseitige
Komponente**:

- Implementierung: `frontend/lib/tools/clock.ts` — ein `ToolProvider`
  (`id: "clock"`) mit dem einen Tool `current_time`.
- Ausführung: vollständig im Browser (`new Date()` + `Intl.DateTimeFormat`
  mit `context.locale` und optionaler IANA-Zeitzone). Kein Netzwerk, kein
  Storage, kein Server.
- Registrierung: als Built-in-Provider (`BUILTIN_TOOL_PROVIDERS` in
  `frontend/lib/plugins/builtin.ts`).
- Ablauf: Das Frontend sendet `tools`/`tool_choice` im Chat-Request → das Modell
  antwortet mit `tool_calls` → das Frontend führt `current_time` im Browser aus
  → das Ergebnis geht als `tool`-Message zurück.
- Deutsches Locale-Overlay: wirkt nur auf das formatierte `local`-Feld
  (`context.locale`) und die Tool-Beschriftung (`tools.clockCurrentTime` =
  „Aktuelle Zeit" in `messages/de.json`).

**Folgerung:** HyoAI bleibt unverändert (bis auf das deutsche Locale-Overlay)
übernommen. Der Adapter muss lediglich die OpenAI-Tool-Calling-Felder
(`tools`, `tool_choice`, `tool_calls`, `tool`-Messages) **unverändert
durchreichen** — was er durch Proxying des Bodies (abgesehen von
`max_tokens`-Normalisierung und optionaler Prompt-Injection) tut. Eine
serverseitige Zeitkomponente oder eine minimale Server-Schnittstelle ist
**nicht erforderlich**; es wurde bewusst keine allgemeine Tool-Orchestrierung
implementiert.

---

## 8. Start-, Stop- und Testverfahren

**Start** (siehe §4). **Stop:** SIGTERM/SIGINT (graceful); der Server
schließt sauber. Es gibt keinen Autostart und keinen dauerhaften Dienst.

**Isolierte Tests** (nur Mock-Upstream, keine produktiven Keys):

```bash
cd adapter && python3 test_inference_adapter.py
```

33 Tests decken ab: Modellinfos (`/props`, `/v1/models`), Chat-Completions
(Normalisierung, Cap-Erhalt), SSE-Streaming (inkrementell, ohne Pufferung),
Kontext-/Token-Limits (KV-Budget-Retry, n_ctx-Ableitung), Upstream-Fehler
(500-Passsthrough), Timeouts (504) und Cancellation (Client-Disconnect
propagiert), Vertrauensgrenze (vertrauenswürdige/nicht vertrauenswürdige/
gefälschte Quelle),
Ablehnung manipulierter Header (fehlend/leer/mehrdutig), Nicht-Weitergabe
interner Auth-Header an den Upstream, Ressourcenfreigabe, Prompt-Injection.

**Live-Validierung auf gpu25** (Task 14a, begrenzt): Adapter loopback auf
8886, zuerst Mock-Upstream (Test-suite), dann wenige kurze Anfragen gegen das
laufende Gewell (Chat „PONG", SSE-Stream, `/props`, `/v1/models`,
Trust-Grenze), einzeln, mit beobachtetem Produktionsmonitor (keine
Zustandswechsel) und gewell-KV-Überwachung. Danach Prozess beendet.

---

## 9. Voraussetzungen für die spätere Gateway-Integration

1. **Bind-Adresse:** Der Adapter lauscht loopback (oder hinter der
   Uberspace-/Router-Firewall). Für die Gateway-Anbindung muss die
   Gateway-Quell-IP als `--trusted-gateway` eingestellt sein.
2. **Route im Gateway:** Das Gateway richtet eine Route (z. B. `/llm`) auf
   `127.0.0.1:8886` (bzw. die Adapter-Adresse) mit `strip_prefix` — der Adapter
   akzeptiert sowohl präfixierte als auch nackte Pfade.
3. **Authforwarding:** Das Gateway muss die `X-AI-Buddy-*`-Header setzen
   (Principal, Privileges, Request-ID, Client-IP) und das erforderliche
   Privileg (z. B. `service.llm`) ins Spiel bringen.
4. **Kein Key-Gate im Adapter:** Die API-Key-Validierung bleibt beim Gateway;
   der Adapter vertraut ausschließlich den Gateway-Headern.
5. **Upstream:** `--upstream-host/port` zeigt auf gewell (loopback
   `127.0.0.1:8889`).
6. **Keine öffentliche Freigabe** des Adapters; keine Firewall-Änderungen im
   Rahmen von Task 14a erfolgt.

---

## 10. Codeumfang und Abhängigkeiten

- `inference_adapter.py`: ~650 Zeilen, **nur Python-Standardbibliothek**
  (`argparse`, `hmac`, `http.client`, `http.server`, `json`, `os`, `re`,
  `signal`, `socket`, `sys`, `threading`, `time`, `urllib.parse`). Keine
  dritten Pakete.
- `test_inference_adapter.py`: isolierte Tests (Mock-Upstream + Adapter als
  Subprozess), ebenfalls stdlib-only; 45 Tests inklusive R45–R49-Regressionen.
- `mock-staging.py`: kontrollierbarer Mock-Upstream für die Mehrhost-
  Validierung (Task 15a) mit Modus-Umschaltung (`/_control`), Zustands-
  abfrage (`/_state`) und Verbindungs-Zählern (`client_gone`,
  `write_failures`) — loopback only.
- Getestet mit Python 3.12 (Development) und Python 3.14.4 (gpu25).

---

## 11. Task 15a: Härtung (R45–R49)

| Befund | Umsetzung |
|---|---|
| **R45** Vertrauensgrenze | Quell-IP-Prüfung bleibt, ist aber nicht alleinige Garantie; zusätzlich Shared Secret (`--gateway-secret-file`, Header `X-AI-Buddy-Gateway-Auth`, konstanter Zeitvergleich). Secret nur in geschützten Dateien (Adapter 0600, Gateway 0640 root:nogroup), nie geloggt, nie weitergegeben. Gateway-Seite: Routenfeld `upstream_secret_file` (siehe `gateway/config.go`). |
| **R46** Ressourcenlimit | `--max-connections` (Standard 16): Semaphore pro Request; überzählige Requests erhalten 503 `server_overloaded`. `/healthz` bleibt auch bei vollen Slots answerbar (kein False-Down unter Last). |
| **R47** KV-Retry | `budget_error()` matcht nur noch explizit identifizierte Kapazitätsfehler (gewell „exceed the configured GPU KV capacity“ und der Standard „maximum context length“); der generische Teilstring „budget“ wurde entfernt, damit fremdartige Fehler nie einen erneuten Versuch auslösen. |
| **R48** Kontextspezifik | Die Herleitungskonstanten (`GLOBAL_BYTES_PER_TOKEN` usw.) sind bewusst **modellspezifisch** (gemma4-31b-g32 mit fp8-KV auf gewell); für andere Modelle/Engines gibt es `--ctx` (explizit) statt einer generischen Modellabstraktion. Dokumentiert in den Code-Kommentaren. |
| **R49** JSON-Typ-Validierung | `inject_system_prompt()` prüft `isinstance(payload, dict)`, bevor auf `messages` zugegriffen wird; Nicht-Objekt-Bodies (Liste, String, Zahl) werden unverändert durchgereicht statt zu crashen. |

Zusätzlich (Auftrag 15a, Testpunkt „Mid-Stream-Stall“): Ein Upstream, der
mitten im Stream verstummt, wird durch den Upstream-Timeout beendet — der
Adapter protokolliert „upstream stream timeout“, schließt die
Client-Verbindung sauber (`close_connection`) und gibt die Upstream-
Verbindung frei; der Client sieht eine abgeschnittene Antwort statt eines
Hängers.

## 12. Task 15b: Härtung (R50–R52)

| Befund | Umsetzung |
|---|---|
| **R50** Secret-Pflicht bei Nicht-Loopback | Bindet der Adapter an eine Nicht-Loopback-Adresse (alles außer `127.0.0.1`, `::1` und `localhost`), ist das gemeinsame Gateway-Secret (`--gateway-secret-file`) Pflicht; startet er ohne Secret auf einer Nicht-Loopback-Adresse, bricht der Start ab. Loopback-Mock-Tests bleiben secret-frei möglich (Helfer `_is_loopback_host`). |
| **R51** Thread-Begrenzung | `--max-connections` begrenzt nun auch die Thread-Erzeugung: `ThreadingHTTPServer` erzeugt sonst einen Thread pro TCP-Verbindung (auch Leerlauf-Verbindungen belegten durchgehend einen Thread). Ein `process_request`-Override mit Verbindungszähler schiebt Überlauf vor dem Thread-Start ab (503, danach schließen); der bisherige Semaphore (R46) begrenzt nur laufende Requests. Der Request-Timeout wird zusätzlich schon in `setup()` (vor dem Header-Parsen) scharfgestellt, damit langsame oder unvollständige Requests begrenzt werden, ohne leerlaufende SSE-Streams zu beeinträchtigen. |
| **R52** Unverschlüsselte Strecke | Das Risiko der unverschlüsselten Gateway-Adapter-Strecke ist in Abschnitt 5.1 dokumentiert; in Task 15b wurde keine zusätzliche VPN-Infrastruktur umgesetzt. |

## 13. Task 15d.2a: Dynamische KV-basierte Output-Budgetierung

### 13.1 Motivation und Modul-Schnittstelle

Abschnitt 3 beschrieb die bewährte statische Cap-Injection. Task 15d.2a
ersetzt sie im Staging durch eine **dynamische Budgetierung am tatsächlich
freien KV-Pool** — als eigenständiges Modul `adapter/kv_budget.py`
(nur Standardbibliothek, keine HTTP-/Gateway-/Auth-Abhängigkeiten,
unverändert in den ZKRD-Fork portierbar):

| Komponente | Verantwortung |
|---|---|
| `KvSnapshot` | Unveränderlicher Momentaufnahme der KV-Metriken (monotones `taken_at`, `metrics_present`-Flag) |
| `parse_metrics(text)` | Parst die /metrics-Exposition (GPU-Tier-Filter, labelled und bare Gauges); fehlende Metriken bleiben von echten Nullen unterscheidbar |
| `horizon_from_capacity(bytes)` | Kontext-Horizont: `(Pool - Ring) // 26240`, auf 256er-Seiten abgerundet (3 210 326 016 B → 105 216, gewell's eigenes `n_ctx`) |
| `CapacityCache(fetcher, ttl, max_age, wait_timeout)` | Threadsicherer Single-Flight-Cache, genau eine Instanz pro Upstream (R66); keine globale veränderliche Instanz |
| `estimate_prompt_tokens(payload)` | Prompt-Schätzung auf dem **finalisierten** Payload (nach Systemprompt-Injection, R65); verändert den Request nie |
| `decide_budget(body, mode, ...)` | Reine, deterministische Budgetentscheidung → `(body, BudgetDecision)` |
| `BudgetDecision` | Strukturiertes Ergebnis: effektiver Cap, Action, Grund, alle Diagnosewerte — inhaltsfrei für das Logging |

### 13.2 Budgetformel

```text
share = free_tokens // (running + 1)          konservativer fairer Anteil
room  = min(horizon, share)
cap   = room - prompt_tokens - margin
cap   = min(cap, ceiling)                    nur wenn ceiling > 0
```

Fallback ohne nutzbare Metriken (R64, Formel korrigiert durch R67):

```text
remaining = horizon - prompt_tokens - margin    (horizon nur wenn bekannt)
cap       = min(fallback, remaining), durch positiven Deckel begrenzt
```

Ein fehlender Horizont ist **nicht** ein erschöpfter Horizont; ein nicht
positiver Rest ist ein kontrollierter `prompt-too-large`-Fehler, nie ein
nicht positives oder unlimitiertes Cap.

Modi: `fill` (ersetzt fehlende/ungültige Limits dynamisch; gültige
Client-Limits bleiben vorbehaltlich eines positiven Deckels erhalten) und
`cap` (senkt zusätzlich Client-Limits, die nicht ins Budget passen —
niemals angehoben). `-1` (HyoAIs „unlimited“) und ein fehlendes `max_tokens`
bedeuten automatische Budgetierung; Boolean, `0`, Negative, Strings und
Fließkommazahlen gelten kontrolliert als automatisch. Ein positiver
serverseitiger Deckel (`--budget-ceiling`) begrenzt jedes effektive
Budget; `ceiling <= 0` bedeutet **keinen** zusätzlichen statischen Deckel,
nicht unbegrenzten KV-Speicher. Eine Budgetentscheidung ist nie null,
negativ oder unlimitiert: sie ist entweder `>= 1` oder ein kontrollierter
Fehler mit geklärter HTTP-Semantik (R73/R76): `prompt-too-large` → 400
(permanenter Kontextmangel), `kv-pool-exhausted`/`kv-budget-insufficient`
→ 503 (temporer Mangel).

### 13.3 Schätzparameter (Schätzungen, keine Garantien)

4 Zeichen pro Text-Token, 12 Tokens Framing pro Nachricht, 1120 Tokens pro
Bild, 1024 Tokens Sicherheitsmarge (`--budget-margin`). Base64-Bilddaten
werden nie als Text gezählt; Tool-Definitionen, `tool_choice`,
Assistant-`tool_calls` und Tool-Ergebnisse zählen über ihre
JSON-Serialisierung. Calibriert 2026-12-04 im ZKRD-Fork (~1.0 Token pro
Wort plus Framing); bei ungewöhnlichen Tokenizern oder starkem Unicode
kann die echte Prompt-Größe in beide Richtungen abweichen — die begrenzte
Retry-Leiter und gewell's eigene Admission-Prüfung bleiben das Netz.

### 13.4 Konfigurationsparameter (Adapter-CLI)

| Parameter | Default | Bedeutung |
|---|---|---|
| `--budget-mode` | `static` | `static`: legacy `--max-tokens`-Injection; `fill`/`cap`: dynamisch |
| `--budget-ceiling` | `-1` | Positiv: begrenzt jedes effektive Budget; `-1`: kein statischer Deckel |
| `--budget-margin` | `1024` | Sicherheitsmarge vom verfügbaren KV-Room |
| `--budget-fallback` | `4096` | Statisches Budget, wenn Metriken fehlen oder zu alt sind |
| `--budget-preferred-min` | `4096` | Nur diagnostisch, nie erzwungen (R62) |
| `--budget-ttl` | `2.0` | Cache-TTL für Budgetentscheidungen |
| `--budget-max-age` | `10.0` | Ältere Snapshots werden nie für Entscheidungen genutzt (R64) |
| `--budget-metrics-timeout` | `2.0` | Kurzer, separater Timeout für /metrics-Abrufe (R64) |
| `--budget-wait-timeout` | `2.0` | Begrenzte Wartezeit auf eine laufende Metrik-Abfrage (R66) |

`--max-tokens` wirkt nur noch im Modus `static` (dynamische Modi
ignorieren es); der Staging-Unit-Wert 4096 bleibt als Rückfallschema
stehen.

### 13.5 Enginespezifische Konstanten

`LOCAL_RING_BYTES` (425 MiB), `GLOBAL_BYTES_PER_TOKEN` (26 240) und
`GLOBAL_PAGE_TOKENS` (256) sind **modellspezifisch** (gemma4-31b-g32,
fp8-KV, 24-GiB-Karte) und jetzt an einer Stelle konsolidiert:
`kv_budget.py` (der Adapter re-exportiert die Namen für bestehende
Aufrufer/Tests). Ein anderes Modell, eine andere KV-Quantisierung oder
Engine braucht eigene Werte oder ein explizites `--ctx`. Gewell-Logdateien
werden zur Laufzeit **nicht** ausgewertet.

### 13.6 Fallback-Verhalten (R61/R64)

- Metriken fehlen, der Abruf scheitert oder der Snapshot ist älter als
  `--budget-max-age` → konservativer statischer Fallback
  `--budget-fallback` (4096), begrenzt durch den verbleibenden Restkontext
  (`horizon − prompt~ − margin`, R67), einen positiven Deckel, einen
  bekannten Horizont und explizite kleinere Client-Limits.
- **Tatsächlich erschöpfter Pool (0 freie Tokens) ist kein Metrik-Ausfall**:
  kontrollierter 503 (`kv-pool-exhausted`), niemals ein Rückfall auf den
  gesamten Kontext-Horizont (R61).
- Verbleibt kein positives Budget → kontrollierter Fehler: `prompt-too-large`
  (HTTP 400), wenn Prompt-Schätzung plus Marge den bekannten Horizont
  erreicht oder überschreitet (R76 — dieselbe Klassifikation wie im dynamischen
  Pfad), sonst `kv-budget-insufficient` (HTTP 503), niemals ein künstliches
  Anheben auf 4096 (R62).
- Eine teils lesbare Exposition (Kapazität ohne freie Bytes) gilt als
  fehlgeschlagener Refresh — „fehlend“ ist nicht „null“.

### 13.7 Bekannte Grenzen bei Parallelität (R63)

Der Divisor `running + 1` ist eine konservative Schätzung: gewell's
Admission reserviert bei Request-Beginn bereits den Worst Case
(`prompt + max_tokens`) laufender Anfragen, die Aufteilung zählt damit
absichtlich doppelt. Messungen im ZKRD-Fork zeigten, dass gleichzeitig
eintreffende Anfragen häufig denselben `running=0`-Snapshot sehen — die
Heuristik bleibt eine Schätzung, keine atomare Speicherreservierung.
Gegenmittel: kurzer TTL, Single-Flight-Cache, begrenzte Wartezeit und
die **erhaltene begrenzte Retry-Leiter** (jetzt strikt fallend: ein
Retry hebt ein bereits reduziertes Cap nie wieder an). Verbleibende Race
Conditions werden dokumentiert; es gibt keine adapterseitige
KV-Reservierungsverwaltung, keine Request-Queue und keine über die
Inferenzdauer gehaltenen Locks.

### 13.8 Deployment und Rollback (Staging)

Das Deployment betrifft **drei Artefakte**:

1. `adapter/kv_budget.py` **und** `adapter/inference_adapter.py` →
   gpu25 `~/ai-buddy-staging/app/` (beide Dateien gemeinsam, das Modul
   wird importiert)
2. `adapter/deploy/ai-buddy-adapter.service` →
   gpu25 `~/.config/systemd/user/` (`daemon-reload` + Restart)
3. Staging-Konfiguration → diphda `~/ai-buddy-staging/hyoai-config.json`
   (`sampling.maxTokens: -1`; Hot-Reload über den mtime-Cache, kein
   Backend-Restart) — seit Task 15d.6 wird diese Datei aus `config/config.json` +
   `config/staging.overrides.json` per `scripts/config-deploy.py` erzeugt und nicht
   mehr manuell gepflegt

Rollback: Backups einspielen (`inference_adapter.py.pre-budget-*`,
Unit-Backup `ai-buddy-adapter.service.pre-budget-*`,
`hyoai-config.json.pre-budget-*` auf diphda) und den Adapter neu starten;
`kv_budget.py` ist additionsorientiert — das Löschen alone bricht den
Import, also immer die Adapter-Datei mit zurückspielen. Solange die Unit
keinen `--budget-mode`-Parameter trägt, läuft der Adapter im Modus
`static` (altes Verhalten).

### 13.9 Vorgehen zur Übernahme in den ZKRD-Proxy

`kv_budget.py` hat keine AI-Buddy-spezifischen Abhängigkeiten
(Authentifizierung, Gateway, HTTP-Handler, Deployment): Die Datei
unverändert nach `patches/gewell-llm/` kopieren und dort die bisherigen
`runtime_capacity`/`normalize_max_tokens`-Aufrufe durch `CapacityCache`
+ `decide_budget` ersetzen (Fetcher-Schließung über das jeweilige
Upstream-Exchange, `--budget-mode cap`). Die Konstanten und
Schätzparameter sind dieselben gemessenen Werte; nur falls der ZKRD-Stack
ein anderes Modell oder KV-Format fährt, sind sie anzupassen. Die
bestehende Retry-Leiter des ZKRD-Proxys bleibt erhalten.

### 13.10 Review-Korrekturen aus Task 15d.2b (R67–R73)

Das Code-Review nach Task 15d.2a identifizierte sieben Schwachstellen;
alle sieben waren zutreffend und sind korrigiert:

| Befund | Korrektur |
|---|---|
| **R67** Fallback ignorierte Restkontext und Deckel | Fallback-Budget = `min(fallback, horizon − prompt~ − margin)`; ein positiver Deckel greift auch im Fallback; nicht positiver Rest → kontrollierter Fehler; fehlender Horizont ≠ erschöpfter Horizont |
| **R68** Ungültige Metriken konnten den Cache blockieren | `parse_metrics` weist NaN/Inf/negative Werte als „fehlend“ ab; widersprüchliche Pool-Metriken (free/used > Kapazität) gelten als fehlgeschlagener Refresh; die Snapshot-Erzeugung steht vollständig unter der Fehlerbehandlung, `_fetching` und wartende Threads werden immer im `finally` zurückgesetzt — nach einem Fehlschlag ist ein weiterer Refresh möglich |
| **R69** `--ctx` wurde bei der dynamischen Entscheidung ignoriert | Die bekannte Kontextgrenze ist das Minimum aus explizitem `--ctx` und physischem Horizont; sie deckt sowohl den dynamischen Room als auch den Fallback, damit Budget und `/props` dieselbe maximale Kontextgröße melden |
| **R70** Socket-Timeout begrenzte nicht die Gesamtdauer | `fetch_metrics_text` liest mit einer monotonen Gesamt-Deadline über Connect, Header und Body (jeder Sockelvorgang mit der Restzeit neu scharfgestellt, `TimeoutError` wird zu `MetricsFetchError`); das 1-MiB-Limit bleibt erhalten, die Verbindung wird immer geschlossen, es entstehen keine Hintergrundthreads, Inferenz-Timeouts sind unverändert |
| **R71** `/v1/completions`-Prompt nicht geschätzt | Das klassische `prompt`-Feld (String, String-Array, Token-IDs, verschachtelte Batch-Arrays) wird über `_count_prompt_value` gezählt; nicht unterstützte Formen (Objekte, Gleitkommazahlen) tragen nichts bei; unerwartete Datentypen (z. B. eine Zahl als Text-Part) lösen keine Exceptions aus |
| **R72** Rohes Client-`max_tokens` im Log | `BudgetDecision.requested` ist eine bereinigte Anzeige: feste Kategorien (`missing`, `auto`, `invalid`, `out-of-range`) oder eine begrenzte Zahl — keine Strings, Listen oder Objekte aus Client-Payloads erreichen das Journal |
| **R73** Temporärer Mangel als Client-Fehler | HTTP-Semantik: `prompt-too-large` → 400 `invalid_request_error`; `kv-pool-exhausted`/`kv-budget-insufficient` → 503 `server_error`; kein `Retry-After` (keine begründete Wartezeit ableitbar), keine automatischen Wiederholungen, bei lokaler Ablehnung wird nie etwas an Gewell weitergeleitet |

Regressionstests: 73 kv_budget- plus 79 Adapter-Tests (152 gesamt); nachgewiesen,
dass 32 der neuen/geänderten Tests gegen den Stand vor der Korrektur
(3837d82) fehlschlagen und nach der Korrektur alle grün sind.

**Auswirkung auf die ZKRD-Portierung:** unverändert — `kv_budget.py` bleibt
stdlib-only und dependency-frei; die Hilfsfunktionen `_count_prompt_value`
und `_sanitize_requested` liegen im Modul, die Deadline-Fetch-Funktion
`fetch_metrics_text` im Adapter (der ZKRD-Fork kann seine eigene
Upstream-Anbindung behalten oder die Funktion direkt übernehmen).
## 14. Task 15d.4: Verbindungssicherheit und Review-Korrekturen (R58–R60, R74–R77)

Das Review nach Task 15d.2b identifizierte weitere Befunde; alle waren gegen
den aktuellen Code verifiziert und sind korrigiert (R77 ist diese
Dokumentation selbst).

### 14.1 HTTP-Verbindungsbehandlung (R58–R60)

**Grundregel (R60):** Wenn ein Request-Body nicht vollständig und eindeutig
konsumiert wurde, darf die Verbindung nicht für weitere Requests
wiederverwendet werden. Correctly verarbeitete Requests behalten ihr
Keep-Alive unverändert.

- **Zentrale Durchsetzung:** Ein `handle_one_request`-Override setzt nach
  jedem Request das Flag `close_connection`, wenn ein deklarierter Body
  nicht (vollständig und eindeutig) konsumiert wurde. Abgedeckt sind damit
  alle frühen Pfade: `/healthz` und `/` mit Body (200 ohne Body-Lesen —
  der Close wird jetzt zusätzlich im Header angekündigt), nicht unterstützte
  Methoden (501, z. B. PATCH mit Body), unbekannte Routen (404),
  Authentifizierungsfehler (401/403), 413 und 503, ungültige oder
  mehrdeutige `Content-Length`-Angaben sowie `Transfer-Encoding`-Varianten.
- **Transfer-Encoding:** Chunked und andere Framing-Varianten werden mit
  einem kontrollierten 400 `invalid_request_error` abgelehnt, statt ohne
  Body weitergeleitet zu werden (der Gateway sendet regulär
  `Content-Length`; der ablehnende Pfad verhindert zusätzlich TE.CL-Smuggling).
- **`Content-Length: 0`:** wird jetzt beantwortet, statt die Verbindung hängen zu lassen (der frühe
  Return greift nur, wenn wirklich eine Fehlerantwort senden wurde —
  `_reject_sent`-Flag).
- **Begrenztes Drain (R58):** `_reject` sendet die Fehlerantwort ZUERST
  (ein langsam sendender Client kann sie nie verzögern) und drainet danach
  höchstens 65536 Bytes innerhalb von maximal 1.0 s (keine
  Hintergrundthreads; Socket-Timeout wird pro Lesen neu scharfgestellt und
  danach restauriert). Danach schließt die Verbindung immer. Ein
  Größenlimit allein verhindert keine lange Blockierung — deshalb sind Byte-
  und Zeitbudget beides begrenzt. Der B01-Desync-Schutz bleibt erhalten.

**Regressionstests:** `ConnectionSafetyTests` (8) plus der verstärigte
B01-Desync-Test (R59: erwarteter 404-Status und -Body, `Connection: close`,
exakt eine Antwort, pipelinede Bytes werden nicht als weiterer Request
verarbeitet, Folge-Request auf neuer Verbindung erfolgreich — der alte Test
prüfte nur die Abwesenheit von „Bad request syntax").

### 14.2 Konsistente Kontextgrenze in /props (R74)

`/props` meldet jetzt dieselbe effektive maximale Kontextgröße wie die
dynamische Budgetierung: Minimum aus explizitem `--ctx` (wenn positiv) und
bekanntem physischem Horizont; ein expliziter `--ctx` kann den physischen
Horizont nicht überschreiben. Die Quelle ist derselbe Cache wie bei den
Budgetentscheidungen (`set_budget_cache`), es entstehen keine zusätzlichen
Metrik-Abrufe; bei unbekanntem Horizont bleibt der bisherige verlorene
Live-Fetch bzw. `--ctx-fallback` als Fallback erhalten. Die dynamisch freie
KV-Reserve wird weiterhin nie als Kontextgröße gemeldet.

### 14.3 Validierter Metrik-Abruf (R75)

`fetch_metrics_text` prüft die Antwort-Framing, bevor der Body als Snapshot
gilt: Chunked-Transfer-Encoding, `Content-Encoding`, widersprüchliche oder
ungültige `Content-Length`-Header und vorzeitig abgebrochene Antworten
(truncated) lösen `MetricsFetchError` auf und werden nie als Snapshots
veröffentlicht. Die monotone Gesamt-Deadline (R70) und das 1-MiB-Limit
bleiben erhalten.

**Unterstützte Upstream-Annahmen (dokumentiert):** Gewells `/metrics`
antwortet mit `Content-Length` + `Connection: close` (verifiziert
2026-12-14); die Antwort endet entweder über die deklarierte Länge oder über
den Verbindungsende-Zustand. **Bekannte Einschränkung:** Die DNS-Auflösung
selbst wird von der Gesamt-Deadline nicht begrenzt — der Upstream muss eine
IP-Literal sein (wird so konfiguriert). Eine vollständige allgemeine
HTTP-Client-Implementierung wurde bewusst nicht entwickelt
(unverhältnismäßig komplex für einen lokalen Endpoint); die verbleibende
Einschränkung wird hiermit zurückgestellt und dokumentiert.

### 14.4 Einheitliche Fehlerklassifikation an der Kontextgrenze (R76)

Permanenter Kontextmangel ist jetzt überall derselbe Test:
`prompt_tokens + margin >= bekannter maximaler Kontext` → HTTP 400
`prompt-too-large` (der Prompt kann selbst mit vollem Pool nie passen).
Ist der Prompt grundsätzlich zulässig, die momentane KV-Reserve aber nicht
ausreichend → HTTP 503 (`kv-pool-exhausted`/`kv-budget-insufficient`).
Die Klassifikation ist identisch, ob aktuelle Metriken verfügbar sind oder
nicht, sofern dieselbe maximale Kontextgrenze bekannt ist (der Fallback
brauchte dafür bereits `remaining <= 0`; der dynamische Pfad nutzte
vorher `prompt >= horizon` ohne Marge). Grenzwert-Konvention:
Prompt-Schätzung plus Marge, die exakt den Horizont erreicht, ist zu groß
(null Rest). Die OpenAI-kompatible Fehlerstruktur bleibt unverändert.

### 14.5 Testnachweis

180 Tests grün (79 kv_budget + 101 Adapter). Nachgewiesen, dass die neuen
Regressionstests vor den Korrekturen fehlschlagen: R58/R60 4 FAIL + 1 ERROR
(der Slow-Body-Test blockierte im alten Drain-first-Code), R74/R75/R76
8 FAIL + 2 ERROR (Unit) plus 2 FAIL (HTTP), R55 das Credential-Leck bei
HTTPS-zu-HTTP-Downgrade im alten netloc-Handler belegt, R54 die fehlende
authentifizierte WebUI-Prüfung belegt.

---

## 15. Task 15d.5a: HTTP-Härtung (R78–R79)

### 15.1 Echte Gesamt-Deadline beim Body-Drain (R78)

**Problem:** `_drain_request_bounded()` las mit `self.rfile.read(n)` — ein
gepuffertes `read(n)` läuft intern so lange, bis `n` Bytes oder EOF erreicht
sind; der Socket-Timeout wurde nur einmal pro `read()`-Aufruf gesetzt und gilt
dann für jeden internen `recv()`. Ein Client, der langsam und kontinuierlich
kleine Datenmengen sendet (Slow Drip), löst daher nie den einzelnen
Socket-Timeout aus, und die 1,0-Sekunden-Gesamtdeadline wurde nie erzwungen.

**Korrektur:** Jede Drain-Runde liest jetzt mit `read1()` — genau ein
unterlagerter Socket-Read, der zurückkehrt, sobald irgendeine Daten verfügbar
ist, statt bis zur Puffer-Füllung zu warten. Vor jeder Runde wird die verbleibende
Zeit aus der monotonen Deadline neu berechnet und der Socket-Timeout entsprechend
nachgerüstet; der ursprüngliche Timeout wird zuverlässig wiederhergestellt.
Das Byte-Limit (65536) und die Gesamt-Deadline (1,0 s) bleiben erhalten; EOF,
Timeout und Verbindungsfehler werden kontrolliert behandelt; die Fehlerantwort
wird weiterhin vor dem Drain ausgeliefert; `Connection: close` bleibt;
oversized 413-Bodies werden weiterhin nicht gedrainet. Keine zusätzlichen
Threads oder Dependencies.

### 15.2 Strikte Content-Length-Validierung (R79)

**Problem:** Ungültige, negative oder mehrdeutige Content-Length-Angaben wurden
nicht durchgehend vor der Verarbeitung abgelehnt: negative Werte erreichten
`rfile.read(-n)` (Lesen bis EOF); explizite Pluszeichen, leere, nichtnumerische,
kommagetrennte und mehrfache Header wurden als „nicht vorhanden" behandelt und
der Request trotzdem verarbeitet; `/healthz` ignorierte fehlerhaftes Framing.

**Korrektur:** Die zentrale `_validate_framing()` läuft zuerst in `_route()` —
vor frühen Rückgaben, Sonderpfaden (wie `/healthz`) und der Upstream-Weiterleitung:

- Fehlende Content-Length bedeutet keinen deklarierten Body (gültig);
  `Content-Length: 0` ist gültig.
- Akzeptiert wird ausschließlich eine einzelne, nichtnegative dezimale
  Ganzzahl (ASCII-Ziffern). Mehrfache Header (auch bei identischen Werten),
  kommagetrennte/widersprüchliche Angaben, explizite Vorzeichen, leere und
  nichtnumerische Werte werden abgelehnt: HTTP 400 in der bestehenden
  OpenAI-kompatiblen Fehlerstruktur, `Connection: close`, kein Body-Drain
  (die Länge ist uneindeutig), keine Weiterleitung an Gewell.
- Nicht unterstütztes Transfer-Encoding wird weiterhin abgelehnt — auch in
  Kombination mit Content-Length (Transfer-Encoding entscheidet).
- Extrem große Ziffernfolgen werden kontrolliert behandelt: führende Nullen
  tragen keine Größe, und eine breitere Ziffernfolge als das Body-Limit ist
  sicher als oversized gewertet → 413, ohne unbeschränkte Integer-Konvertierung.
- Gültige Body-Größen oberhalb des Limits werden weiterhin mit 413 abgelehnt.
- Die validierte Länge wird einmal ermittelt und konsistent für Body-Read,
  Reject-Drain und die Connection-Reuse-Entscheidung verwendet.

### 15.3 Testnachweis

196 Tests grün (79 kv_budget + 117 Adapter). Neu: der R78-Slow-Drip-Test
prüft die tatsächliche Drain-Beendigung (Verbindungsende innerhalb der
Deadline, Connection-Slot freigegeben, Folge-Request funktioniert) und nicht
nur die vorher gesendete Fehlerantwort; `R79FramingTests` deckt 15 Framing-
Fälle ab (jeweils mit tatsächlichem Status, Verbindungsende und ausbleibender
Upstream-Weiterleitung). Pre-Fix-Nachweis bei 351c1fe: 11 von 17
neuen/aktualisierten Tests schlagen vor den Korrekturen fehl.

## 16. Task 15d.5c: Firewall-Interface-Isolation (R81)

TCP 8886 ist auf gpu25 zusätzlich firewall-seitig isoliert (Defense in
Depth): die nftables-Tabelle `aibuddy_isolation` (System-Unit
`aibuddy-isolation.service`, persistente Boot-Aktivierung) lässt Requests
auf den Adapter nur über das Backend-WireGuard-Interface
`aibuddy-backend` von der Gateway-Adresse `10.78.0.1` zu; Loopback bleibt
für lokale Health-Checks erlaubt. Das `ExecStartPre`-Gate der Adapter-Unit
wartet zuzüglich auf den Isolation-Marker `/run/aibuddy-isolation.active`
(exakter `10.78.0.10/24`-Vergleich, R82): fehlt der Marker, startet der
Adapter nicht (Fail-Closed, kein schutzloser Betrieb). Die
Applikations-Prüfungen (Gateway-Secret, vertrauenswürdige Quell-IP) bleiben
unverändert bestehen. Zugriffsschutz-Tests, Rollback und der Task-16b-Plan
für die spätere Produktionshärtung: `docs/deployment/staging.md` §§ 9.11
und 10. Die Isolation-Artefakte sind seit Task 15f.1 unter
`adapter/deploy/isolation/` versioniert (Rules-Datei, gehärtetes Apply-
Skript, Unit, Install-/Rollback-README); Details: `docs/deployment/staging.md` § 12.
