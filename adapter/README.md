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

### 5.1 Unverschlüsselte Gateway-Adapter-Strecke (R52, Task 15b)

In der Staging-Konfiguration läuft die Strecke vom Gateway (Flint 2, Quelle
`192.168.0.76`) zum Adapter (gpu25, `192.168.0.37:8886`) als **unverschlüsseltes
HTTP über das LAN**. Daraus ergeben sich Risiken:

- **Sniffing des Shared Secrets:** Ein Angreifer auf der Strecke kann den
  `X-AI-Buddy-Gateway-Auth`-Header mitlesen und sich damit gegenüber dem Adapter
  als Gateway ausgeben.
- **Manipulation interner Header:** Principal/Privileges könnten von einem
  Angreifer auf der Strecke gefälscht oder verändert werden.
- **Wechselwirkung mit der Masquerade:** Da Flint 2s WAN LAN→WAN-Traffic auf
  `192.168.0.76` masqueradet (siehe `staging-gateway-adapter.md` §9.2), erscheint
  ein Angreifer im Flint-2-LAN dem Adapter als vertrauenswürdige Gateway-Quelle —
  in Kombination mit einem mitgelesenen Secret ermöglicht das vollständige Identität. Angreifer direkt
  in `192.168.0.0/24` behalten ihre eigene Quell-IP und werden von der IP-Prüfung
  auch mit Secret abgewiesen.

**Aktuelle Gegenmaßnahmen:** Shared Secret (R45) als eigentliche Garantie,
Quell-IP-Prüfung als erste Schicht, Adapter bindet nur an die LAN-IP (nicht
`0.0.0.0`), keine WAN-Portfreigabe, Secret wird nie geloggt und nie weitergegeben.

**Mögliche spätere Absicherungen (in Task 15b nicht umgesetzt):**

1. **TLS zwischen Gateway und Adapter** (keine neue VPN-Infrastruktur):
   Der Adapter erhält TLS-Terminierung (`ssl`-Modul, Zertifikat + Key), die
   `ReverseProxy`-Konfiguration des Gateways zielt auf `https://`. Das verschlüsselt
   die Strecke und verhindert das Abhören des Secrets — die am wenigsten aufwändige Option.
2. **WireGuard für die Gateway-Adapter-Strecke:** Verschlüsselt und authentifiziert
   die Strecke auf der Netzwerkebene. Erfordert jedoch ein neues WG-Segment
   (Flint 2 ↔ gpu25) — **neue VPN-Infrastruktur** mit Betreiberfreigabe, ausdrücklich
   nicht Bestandteil von Task 15b.
3. **Netzwerk-Isolation / Host-Firewall:** Eine `ufw`-Regel auf gpu25, die `8886`
   auf Quelle `192.168.0.76` beschränkt, blockiert sie direkte LAN-Angreifer (eigene
   Quell-IP), aber **nicht** über Flint 2 gerouteten Traffic (Masquerade macht ihn
   zu `192.168.0.76`). Nur eine teilweise Absicherung; erfordert Betreiberfreigabe.

Task 15b setzt keine dieser Optionen um (keine neue VPN-Infrastruktur, keine
Firewall-Änderung auf gpu25); sie bleiben Entscheidungen der Migrationsaufgabe.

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