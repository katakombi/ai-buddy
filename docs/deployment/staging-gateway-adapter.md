<!-- pi-language: de -->
# Staging-Integration: Go-Gateway + Inferenzadapter (Task 14b + 15a + 15b + 15c)

Stand: 2026-12-12, Referenz `develop` (Task 14a: `ec4ad07`, Task 14b: `8b1b3c7`,
Task 15a: dieser Stand). Begleitdokumente: `staging.md` (Ressourcenplan),
`production-baseline.md`, `../adapter/README.md`.

Task 14b verbindet den Go-Gateway mit dem neuen Minimal-Inferenzadapter in einer
isolierten Staging-Umgebung und verifiziert die vollständige Request-Kette
**Client → Gateway → Inferenzadapter → Gewell** (Abschnitt 1–8). Task 15a überträgt
die Integration auf die realen Zielsysteme Flint 2 (Gateway) und gpu25 (Adapter)
und härtet die Vertrauensgrenze (Abschnitt 9). Task 15b bindet Uberspace,
WireGuard/wireproxy, das Flint-2-Gateway und den Adapter zu einer vollständigen
Staging-API unter `https://ai-dev.kombrink.page/llm/v1` zusammen und härtet
Staging-Backend und Adapter (Abschnitt 10). Die Produktion
(`https://ai.kombrink.page`) wurde zu keinem Zeitpunkt verändert; der
Produktionsmonitor zeigte während sämtlicher Live-Tests **keine
Zustandswechsel**.

---

## 1. Architektur und Request-Kette

Getestet wurde die Kette vollständig **loopback auf der KI-VM (gpu25)** — ohne
neue Netzwerkfreigaben, ohne Firewall-Änderungen, ohne Berührung
produktiver Dienste:

```text
curl (Testclient, 127.0.0.1)
   │  Authorization: Bearer <Test-Key>
   ▼
Go-Gateway          127.0.0.1:9100   (Route /llm, required_privilege service.llm)
   │  X-AI-Buddy-Principal / -Privileges / -Request-ID / -Client-IP
   │  (clientgesetzte Kopien werden verworfen, Authorization gestrippt)
   ▼
Inferenzadapter     127.0.0.1:8886   (--trusted-gateway 127.0.0.1)
   │  interne Header werden gestrippt, genau ein Content-Length
   ▼
Gewell (produktiv)  127.0.0.1:8889   (unauthentifiziert, loopback)
```

Zusätzliche Test-Endpunkte für Fehler- und Timeout-Verhalten (alles loopback,
alles nach den Tests beendet):

| Endpoint | Zweck |
|---|---|
| Route `/dead` → `127.0.0.1:9` | nicht erreichbares Backend (502) |
| Route `/slow` → Mock `127.0.0.1:18081` | Gateway-Header-Timeout (504) |
| Adapter B `127.0.0.1:8887` (`--upstream-timeout 3`) → Mock | Adapter-Upstream-Timeout (504) durchs Gateway |
| `slow-mock.py` (`127.0.0.1:18081`) | antwortet absichtlich erst nach 10 s |

**Integrationspunkte (Bestandsaufnahme):**

- Das Gateway wirft clientgesetzte `X-AI-Buddy-*`-, `Authorization`-,
  `X-API-Key`-, `Forwarded`-, `X-Real-IP`- und `X-Forwarded-*`-Header
  (`stripClientHeaders`, main.go) und setzt ausschließlich seine eigenen
  internen Header. Bereits in Task 11–13 implementiert und durch
  Spoofing-Regressionstests abgedeckt (`authz_test.go`, `clientip_test.go`);
  in Task 14b zusätzlich **live** verifiziert (Abschnitt 5, Test e/f).
- Der Adapter vertraut nur der konfigurierten Gateway-Adresse
  (`--trusted-gateway`); ohne Übereinstimmung oder ohne gültigen Principal
  lehnt er geschützte Endpunkte ab (fail-closed).
- Netzwerkverbindungen: **keine neuen** — alle hops sind loopback. Für den
  künftigen Mehrhost-Betrieb (Gateway auf Flint 2 : 9100, Adapter auf gpu25
  : 8886) wäre eine Firewall-/Routing-Entscheidung nötig; diese ist
  bewusst **nicht** Bestandteil von Task 14b (siehe `staging.md`).

---

## 2. Konfiguration

Die eingesetzte Gateway-Konfiguration liegt als
`gateway/deploy/staging/gateway-config.example.json` im Repo (ohne Secrets —
Keys stehen in einer separaten 0600-Datei, die **nie** eingecheckt wird):

```json
{
  "listen": "127.0.0.1:9100",
  "keys_file": "keys-staging.json",
  "routes": [
    {"prefix": "/llm",    "upstream": "http://127.0.0.1:8886", "strip_prefix": true,
     "required_privilege": "service.llm", "resource_pool": "llm-staging"},
    {"prefix": "/dead",   "upstream": "http://127.0.0.1:9",    "strip_prefix": true,
     "required_privilege": "service.llm", "resource_pool": "llm-staging"},
    {"prefix": "/slow",   "upstream": "http://127.0.0.1:18081", "strip_prefix": true,
     "required_privilege": "service.llm", "resource_pool": "llm-staging",
     "response_header_timeout_seconds": 3},
    {"prefix": "/slowllm", "upstream": "http://127.0.0.1:8887", "strip_prefix": true,
     "required_privilege": "service.llm", "resource_pool": "llm-staging"}
  ],
  "trusted_proxies": [],
  "resource_pools": {
    "llm-staging": {"requests_per_minute": 60, "burst": 4, "max_concurrent": 2,
                    "max_queue_size": 4, "max_wait_seconds": 10}
  }
}
```

Der Test-Keystore (`keys-staging.json`, Mode 0600) enthielt zwei **Wegwerf-Keys**
mit bekanntem Klartext (nur in 0600-Dateien auf gpu25, nie ausgegeben, nie
eing checked): `staging-llm` (Profil `llm-user` mit `service.llm`, `tool.time`)
und `staging-bare` (ohne Profil → 403). Nach den Tests wurden Keystore und
Klartextdateien gelöscht.

---

## 3. Deployment-Schritte (reproduzierbar)

1. **Gateway-Binary bauen** (auf der Dev-Maschine, amd64):
   `cd gateway && go build -trimpath -ldflags '-s -w' -o /tmp/ai-buddy-gateway .`
2. **Nach gpu25 kopieren** nach `~/ai-buddy-staging/app/` (Binary 755,
   Konfiguration und `slow-mock.py` ebenfalls dorthin bzw. nach `config/`).
3. **Test-Keystore generieren** (Python, `secrets`+`hashlib`): zwei Wegwerf-Keys,
   `keys-staging.json` und Klartextdateien Mode 0600, Verzeichnis `config/` 0700.
4. **Prozesse starten** (alle `nohup … < /dev/null &`, Logs nach
   `~/ai-buddy-staging/logs/`, PIDs verlässlich über `ss -tlnp` erfassen und in
   `logs/port-<port>.pid` ablegen):
   - `slow-mock.py` (Port 18081),
   - Adapter B (Port 8887, `--upstream-timeout 3`, Upstream = Mock),
   - Adapter A (Port 8886, Upstream = Gewell 8889,
     `--trusted-gateway 127.0.0.1 --required-privilege service.llm --max-tokens 256`),
   - Gateway (`app/ai-buddy-gateway -config config/gateway-config.json`, Port 9100).
5. **Smoke:** `curl -H "Authorization: Bearer $LLMKEY"
   http://127.0.0.1:9100/llm/v1/models` → 200 und Access-Log-Austrag
   `outcome=success, principal=staging-llm, weight=5`.
6. **Teardown:** alle Prozesse über ihre PID-Dateien beenden, Ports prüfen
   (18081/8887/8886/9100 frei), Wegwerf-Keys löschen. **Kein Autostart,
   kein dauerhafter Dienst.**

---

## 4. Testmatrix und Ergebnisse (Task 14b, alle bestanden)

| # | Test | Erwartung | Ergebnis |
|---|---|---|---|
| a | Ohne Key | 401 | ✅ 401 |
| b | Falscher Key | 401 | ✅ 401 |
| c | Key ohne `service.llm` | 403 | ✅ 403 |
| d | Gültiger Key | 200 | ✅ 200 |
| e | Key ohne Privileg **+ gefälschte** `X-AI-Buddy-Principal/-Privileges/-Request-ID` | 403 (Fälschung ignoriert) | ✅ 403, Adapter-Log enthält keinen `staging-bare`/`attacker`-Eintrag |
| f | Gültiger Key + gefälschter `X-AI-Buddy-Principal: attacker` | 200, Adapter sieht `staging-llm` | ✅ 200, Adapter-Log: `principal=staging-llm` |
| g | `GET /llm/v1/models` durch die Kette | 200, Modellliste | ✅ 200 |
| h | `GET /llm/props` durch die Kette | 200, `n_ctx` 105216, Tool-Support | ✅ identisch zum Direktaufruf |
| i | Chat non-stream („PONG", `max_tokens` 16) | 200 + Inhalt | ✅ 200 in 0,098 s, Prefix-Cache-Volltreffer |
| j | Chat SSE durch die Kette | alle Events + `[DONE]` | ✅ 40 bzw. 121 Events korrekt übermittelt |
| k | Vollständiger Tool-Calling-Zyklus | Phase 1 `tool_calls`, Phase 2 finale Antwort | ✅ `get_weather {"city":"Berlin"}` → „…sunny with a temperature of 22 degrees Celsius." |
| l | Client-Cancellation (Stream nach 1 s abgebrochen) | `client_cancellation` im Gateway-Log, Propagation bis Adapter | ✅ Gateway-Outcome `client_cancellation`, Adapter-Log „client cancelled" |
| m | Slot-Freigabe nach Cancellation | Folgeanfrage sofort 200 | ✅ 200, `queue_wait_ms: 0` |
| n | Nicht erreichbares Backend (`/dead`) | 502 | ✅ 502 `bad_gateway`, Outcome `upstream_error` |
| o | Gateway-Header-Timeout (`/slow`, 3 s gegen 10-s-Mock) | 504 nach ~3 s | ✅ 504 `gateway_timeout` in 3,003 s, Outcome `upstream_timeout` |
| p | Adapter-Upstream-Timeout (`/slowllm`, 3 s) durchs Gateway | 504 nach ~3 s | ✅ 504 `gateway_timeout` in 3,005 s |

Gateway-Regressionssuite (Dev-Maschine, zu Beginn von Task 14b): `go vet` ✓,
`go test -count=1` ok 20,3 s — enthält die Spoofing-Tests zu e/f.

---

## 5. Befunde

### 5.1 Streaming-Granularität wird von Gewell bestimmt

Alle SSE-Events wurden Ende-zu-Ende korrekt und vollständig übermittelt, aber
die **Token-Granularität** stammt nicht von Gateway oder Adapter:

- Direktaufruf gegen Gewell (ohne Adapter/Gateway): 121 SSE-Zeilen trafen
  **gesammelt** zum Generierungsende ein (2,6 s) — Gewell puffert den Stream
  selbst (Burst-/End-of-Stream-Verhalten).
- Adapter-Direktaufruf: gleiche Verteilung (111 Zeilen bei 2,5 s) — der Adapter
  liefert, was er erhält.
- Nachweis der Pufferfreiheit der eigenen Komponenten: Adapter
  (`test_sse_streams_incrementally` mit 0,3-s-Mock-Intervall, bestanden) und
  Gateway (`FlushInterval: -1`, SSE-Flush-Test der Suite) — sobald der
  Upstream inkrementell sendet, fließt die Kette inkrementell durch.

**Konsequenz:** Für token-live-Streaming müsste Gewell selbst feiner
streamen (oder `stream_paced`-Pacing wie im Produktionsproxy nachgerüstet
werden — das ist **keine** Aufgabe von Task 14b und bewusst nicht geschehen).

### 5.2 Timeout-Verhalten beim Streaming (Design-Hinweis)

- Das Gateway setzt bewusst **kein** Write-Timeout (SSE-Schutz, Task 11): Ein
  aktiver Stream wird nie vom Gateway abgeschnitten.
- Ein Mid-Stream-Stall (Upstream sendet Header, danach nichts mehr) würde erst
  durch den Adapter-Upstream-Timeout (`--upstream-timeout`, gilt auch für
  Body-Reads) beendet; da die Response-Header dann bereits gesendet sind,
  endet der Fall als Verbindungsabbruch statt als sauberer 504. Das ist
  konsistentes Verhalten beider Komponenten, wurde aber nicht live ausgelöst
  (kein Mock mit Mid-Stream-Stall gebaut — für spätere Aufgaben vorbehalten).
- Upload-Timeout (`upload_timeout_seconds`) und Header-Timeout greifen wie
  in Task 11–13 dokumentiert.

---

## 6. Sicherheitsgrenzen (live verifiziert)

- Alle Testkomponenten binden ausschließlich `127.0.0.1` — **keine öffentliche
  Erreichbarkeit** des Adapters oder Gateways, keine Firewall-/Routing-Änderung.
- Clientgesetzte interne Header werden vom Gateway verworfen (Tests e/f live +
  Suite-Regressionen); der Adapter vertraut nur `--trusted-gateway` und
  lehnt fehlende/mehrdutige Principals ab.
- Wegwerf-Keys nur für diesen Auftrag, Klartexte nie ausgegeben/ingechecked,
  nach den Tests gelöscht; keine Produktionskeys angefasst.
- Produktionsmonitor während aller Tests aktiv: **0 Zustandswechsel**, alle
  Checks `ok`.
- Gewell wurde nur mit wenigen kurzen Anfragen belastet (Chat/SSE/Tool-Zyklus,
  `max_tokens` ≤ 160, einzeln) — keine Lasttests, keine KV-Erschöpfung.

---

## 7. Teardown (durchgeführt)

Alle vier Testprozesse (Gateway 9100, Adapter A 8886, Adapter B 8887, Mock
18081) über ihre PID-Dateien beendet; Ports verifiziert frei;
`keys-staging.json` und beide Klartextdateien gelöscht. Workspace
`~/ai-buddy-staging/` (Binary, Konfiguration, Logs) bleibt ohne Dienst und
ohne Autostart bestehen. Produktionsbaseline erneut verifiziert (Abschnitt
4/6 + Abschlussbericht des Auftrags).

---

## 8. Voraussetzungen für die spätere (produktionsnahe) Integration

1. Gateway-Route auf den Adapter (`prefix /llm`, `strip_prefix true`,
   `required_privilege service.llm`, eigener Ressourcen-Pool).
2. `--trusted-gateway` des Adapters auf die exakte Gateway-Quell-IP setzen
   (bei Mehrhost: Flint-2-ETH-IP; Firewall-Freigabe ist Entscheidung der
   Migrationsaufgabe).
3. Keystore mit produktionsnahen Profilen (Keys via `sha256`, Klartexte nur
   im 0600-Store).
4. Port-Angleichung klären: Das bestehende WG-TCP-Tunnel-Ziel auf diphda ist
   `10.77.0.2:8888`, das geplante Gateway lauscht auf 9100 (siehe
   `staging.md`, Abschnitt Flint 2).
5. Bei Bedarf Streaming-Pacing evaluieren (Befund 5.1) — separat entscheiden.

---

## 9. Task 15a: Mehrhost-Kette Flint 2 → gpu25 (2026-12-12)

Task 15a überträgt die in Abschnitt 1–8 validierte Integration auf die realen
Zielsysteme. Produktionskomponenten blieben unverändert; der
Produktionsmonitor zeigte 0 Zustandswechsel über die gesamte Laufzeit.

### 9.1 Netzwerk-Mapping (read-only geplant, keine Regeländerungen)

```
Client (Latitude 192.168.8.217, br-lan)
  → Gateway   Flint 2  192.168.8.1:9100   (br-lan, nur LAN; WAN-Input DROP)
  → Adapter   gpu25    192.168.0.37:8886 (ens18, identisches Modem-LAN 192.168.0.0/24)
  → Upstream  gpu25    127.0.0.1:18081 (Mock) bzw. 127.0.0.1:8889 (Gewell)
```

- Flint 2 `eth1` = 192.168.0.76/24 (WAN-Seite, gleiches Modem-LAN wie gpu25);
  die Quelle von Gateway→Adapter ist daher **192.168.0.76** (`--trusted-gateway`).
- Bestehende Regeln genügen: lan-Forward ACCEPT (Latitude→gpu25), wan Output
  ACCEPT (Flint 2→gpu25), wan Input DROP (gpu25→Flint 2 blockiert, erwartet).
  **Keine Firewall-, Routing- oder Tunneländerung** durchgeführt oder nötig.
- gpu25 hat keine aktive Host-Firewall (ufw `ENABLED=no`, firewalld inaktiv);
  Port 8886 ist im LAN erreichbar. Eine Härtungsregel (z. B. ufw: 8886 nur für
  192.168.0.76) wäre möglich, wurde aber **nicht** angewandt (Betreiberfreigabe
  nötig — und siehe 9.2: sie wäre gegen masqueradete Quellen wirkungslos).
- gpu25 besitzt zusätzlich globale IPv6-Adressen; der Adapter bindet
  bewusst nur IPv4 (`192.168.0.37`), keine IPv6-Exposure.

### 9.2 Kritischer Befund: WAN-Masquerade entwertet Quell-IP-Vertrauen

Die WAN-Zone von Flint 2 setzt `masq '1'`: Jede LAN→WAN-Weiterleitung wird auf
**192.168.0.76** umgeschrieben. Ein Direktzugriffstest von Latitude (192.168.8.217)
auf den Adapter wurde im Adapter-Log als Quelle `192.168.0.76` protokolliert —
die Quell-IP-Prüfung (`--trusted-gateway`) kann Gateway- und LAN-Traffic über
ein Flint 2 hinweg **nicht** unterscheiden. Konsequenzen:

- Der **Shared Secret** (R45, Header `X-AI-Buddy-Gateway-Auth`) ist die
eigentliche Garantieleiste — genau so im Task-15a-Auftrag gefordert.
- Eine gpu25-seitige ufw-Quellrestrict auf 192.168.0.76 wäre **wirkungslos**
  gegen masqueradete Quellen und wird daher nicht als Mitigation empfohlen.
- Geräte direkt im 192.168.0.0/24 behalten ihre eigene Quelle und werden von
der IP-Prüfung korrekt abgewiesen.

### 9.3 Deployment (Staging, ohne Autostart)

**Flint 2 (Gateway):** ARM64-Build (CGO_ENABLED=0, -trimpath -s -w, statisch)
nach `gateway/deploy/openwrt/`; R34–R36 berücksichtigt: Service-Identität
`nobody:nogroup` (dedizierter User weiter unmöglich — „no uids left“ erneut
geprüft), atomarer Binary-Austausch (cp + `mv -f`), procd `term_timeout 35`
(Gateway-Drain 30 s + Puffer). Staging-Konfiguration
`/etc/ai-buddy-gateway/config.json`: Bind `192.168.8.1:9100`, separater
Key-Store `keys-staging.json` (Wegwerf-Keys), ein Ressourcen-Pool
`llm-staging` (rpm 60, burst 4, max_concurrent 2, queue 4, wait 10), Route
`/llm` → `http://192.168.0.37:8886` (`strip_prefix: true`,
`required_privilege: service.llm`, `upstream_secret_file: gateway-auth.txt`).
Key-Store und Secret 640 root:nogroup. Dienst per `/etc/init.d/... start`,
**nicht** enablet.

**gpu25 (Adapter):** `~/ai-buddy-staging/` (App, Config 0700, Logs); Adapter
auf `192.168.0.37:8886` mit `--trusted-gateway 192.168.0.76`,
`--gateway-secret-file config/gateway-auth.txt` (0600, identischer Wert wie auf
Flint 2), `--required-privilege service.llm`, `--max-connections 8`; zuerst
allein gegen den Mock (`mock-staging.py`, loopback 18081) validiert.

### 9.4 Testergebnisse ( Mehrhost, alle bestanden)

| Batch | Test | Ergebnis |
|---|---|---|
| A | Auth-Matrix ohne Key/falscher Key/nackter Key/gültiger Key | 401 / 401 / 403 / 200 ✓ |
| A | Gefälschte interne Header vom Client (Principal/Privileges/**Gateway-Auth**) | Gateway ersetzt Identität und Secret; nackter Key bleibt 403, gefälschter Secret wird verworfen ✓ |
| A | Direkter Adapterzugriff (Latitude → 8886) mit gefälschten Headern | 401 (Secret-Prüfung; IP allein täuscht, s. 9.2) ✓ |
| B1 | Gestaffeltes SSE end-to-end (5 Events à 0,3 s) | Ankunftszeiten verteilt — keine Pufferung in Adapter/Gateway ✓ |
| B2 | Client-Abbruch mitten im Stream | Mock zählt `client_gone` (Upstream-Verbindung tatsächlich geschlossen, nicht nur Gateway-Slot frei), Gateway-Outcome `client_cancellation`, Slot sofort frei ✓ |
| B3 | Mid-Stream-Stall (Upstream verstummt) | Stream nach 1 Event abgeschnitten, Adapter-Log „upstream stream timeout“, keine Hänger ✓ |
| B4 | Upstream-Timeout (Mock delay 10 s, Adapter-Timeout 5 s) | Adapter-504 nach 5,04 s, durch Gateway durchgereicht (Outcome `success` mit Upstream-Status) ✓ |
| B5 | Ressourcen-Freigabe | Mock idle nach den Tests, keine lekenden Handler ✓ |
| C1 | Gateway-Neustart (procd restart) | Adapter unberührt, Kette danach 200 ✓ |
| C2 | Adapter-Neustart | Gateway unberührt; Kette 502 während des Ausfalls, 200 nach Recovery ✓ |

**Betriebsnotiz:** Beim Adapter-Neustart einmal „EADDRINUSE“, weil der alte
Prozess den Port binnen einer Sekunde nicht freigegeben hatte. Verlässliches
Muster: Process killen, **auf freien Port warten** (Poll), dann neu starten.

### 9.5 Begrenzter Gewell-Livetest (sequentiell, max. 1 gleichzeitige Anfrage)

Nach Umstellung des Adapters auf `127.0.0.1:8889` (Gewell unverändert):

| Test | Ergebnis |
|---|---|
| `GET /llm/v1/models` | 200, Modellliste (0,03 s) ✓ |
| `GET /llm/props` | 200, `n_ctx` 105216 aus echten Gewell-KV-Metriken, tools/vision true ✓ |
| Chat non-stream („PONG“, max_tokens 16) | 200 in 0,18 s, Prefix-Cache aktiv (cached_tokens 7) ✓ |
| Chat SSE (max_tokens 32) | 200, 4 Datenzeilen ✓ |

Kein langer Kontext, keine Benchmark-Last, keine Gewell-Änderung. Danach:
Gewell wieder idle (`kv_cache_usage_perc` 0), Produktionsmonitor unverändert ok
(0 Changes), Produktions-Smoke 200/200/401 — Produktion identisch zur Baseline.

### 9.6 Teardown und verbleibende Punkte

Alle temporären Prozesse (Gateway auf Flint 2, Adapter und Mock auf gpu25)
wurden gestoppt; Ports 9100/8886/18081 frei; **kein Autostart** (keine RC-Links,
kein Cron für Testkomponenten). Verbleibend für den nächsten Auftrag:
Deployment-Artefakte und geschützte Staging-Konfigurationen (Flint 2
`/etc/ai-buddy-gateway/`, gpu25 `~/ai-buddy-staging/`).

- **Offen (Betreiberentscheidung):** Härtung der LAN-Erreichbarkeit von 8886
  (ufw auf gpu25 — nur wirksam gegen Nicht-masqueradete Quellen, s. 9.2);
  Port-Angleichung WG-Tunnel-Ziel 8888 vs. Gateway 9100 (aus 14b übernommen);
  dauerhafte Adapter-Betreuung (systemd-User-Unit) erst mit der
  Migrationsaufgabe.

---

## 10. Task 15b: WireGuard-Staging-Integration (öffentliche Kette, 2026-12-12)

Task 15b bindet Uberspace, WireGuard/wireproxy, das Flint-2-Gateway und den
Remote-Inferenzadapter zu einer vollständigen Staging-API unter
`https://ai-dev.kombrink.page/llm/v1` zusammen. Produktion
(`ai.kombrink.page`) blieb dabei vollständig unverändert.

### 10.1 Vollständige Request-Kette

```
Client
  → Uberspace-Edge (nginx, TLS, ai-dev.kombrink.page)
  → Staging-Backend (diphda, 0.0.0.0:8887, serve-staging.py)
  → wireproxy-Weiterleitung (diphda, 127.0.0.1:18889)
  → WireGuard-Tunnel (diphda 10.77.0.1 → Flint 2 10.77.0.2)
  → Go-Gateway (Flint 2, 10.77.0.2:9100)
  → Inferenzadapter (gpu25, 192.168.0.37:8886)
  → Mock-Upstream (gpu25, 127.0.0.1:18081)  bzw.  Gewell (gpu25, 127.0.0.1:8889)
```

Die API-Authentifizierung erfolgt zentral im Gateway (einziger Schlüsselbund
`keys-staging.json`); das Backend führt keine zweite LLM-Schlüsselverwaltung.
Die Statusseite bleibt über den eigenen Backend-Schlüsselbund (`keys.json`)
separat geschützt.

### 10.2 Infrastrukturänderungen (vom Betreiber freigegeben, rein additiv)

Zwei additiv und reversibel umgesetzte Änderungen (Backups vorher angelegt):

1. **diphda:** zweiter `[TCPClientTunnel]` in `~/etc/wireproxy/wireproxy.conf`
   (`127.0.0.1:18889` → `10.77.0.2:9100`); die bestehende Weiterleitung
   `18888 → 10.77.0.2:8888` blieb unberührt. Kurzer wireproxy-Neustart über
   `supervisorctl`. Backup: `~/etc/wireproxy/wireproxy.conf.pre-15b`.
2. **Flint 2:** neue Firewall-Regel `Allow-Uberspace-Gateway-9100`
   (`src 10.77.0.1/32` → `dst 10.77.0.2/32`, tcp 9100, ACCEPT) als Gegenstück
   zur vorhandenen `Allow-Uberspace-Proxy`-Regel; keine bestehende Regel
   geändert. Backup: `/root/backups/firewall-pre-15b/`.

Nach erfolgreicher Validierung dürfen beide Änderungen dauerhaft bestehen
(Betreiberentscheidung). Das Gateway bindet ausschließlich `10.77.0.2:9100`
(nur über den WireGuard-Tunnel erreichbar, keine WAN-Portfreigabe).

### 10.3 Staging-Backend: /llm-Weiterleitung und Härtung (R38–R44)

`staging/serve-staging.py` erhielt eine transparente `/llm/*`-Weiterleitung zum
Gateway (via wireproxy `127.0.0.1:18889`) sowie die Härtungen aus Task 14.0:

- **Transparente Weiterleitung:** Request-Body und SSE-Antwort ohne zusätzliche
  Pufferung (SSE zeilenweise, chunked, mit Flush); Client-Cancellation
  propagiert durch Schließen der Upstream-Verbindung; begrenzte Timeouts
  (Connect 10 s, Read 300 s, Request 120 s); `X-AI-Buddy-*`, `X-Forwarded-*`,
  `X-Real-IP` und Hop-by-Hop-Köpfe werden vor der Weiterleitung verworfen
  (Ein Client kann Identität oder Client-IP nicht fälschen); `Authorization`
  und `x-api-key` gehen zur Authentifizierung an das Gateway.
- **R38:** keine Protokollaufzeichnung von Query-Strings oder Zugangsdaten
  (nur Methode und Pfad).
- **R39:** Socket-Timeouts und begrenzte Parallelität (Verbindungsobergrenze
  32, Abschaltung vor dem Thread-Start; Request-Timeout schon vor dem
  Header-Parsen — das schließt langsame oder unvollständige Requests).
- **R40/R41/R42 (Watchdog):** Prozessidentität über ein Kommandozeilenmuster,
  parallele Watchdog-Starte durch `flock` verhindert (das Backend erbt den
  Lock-FD nicht, `9>&-`), `server.log`-Größe begrenzt.
- **R43/R44:** Schlüsselbund threadsicher (Lock) und strikt validiert
  (ein fehlerhafter Bund schlägt fehl, statt einen Thread zum Absturz zu bringen).

Die Weiterleitung lässt sich über das Flag `~/etc/ai-buddy-staging/llm-forward.enabled`
schalten: ohne Flag startet das Backend mit `--llm-upstream ""`, und `/llm/*`
antwortet 503 „llm forwarding disabled“, während die Statusseite erreichbar
bleibt.

### 10.4 Inferenzadapter-Härtung (R50/R51) und R52

- **R50:** Beim Binden einer Nicht-Loopback-Adresse ist das gemeinsame
  Gateway-Secret Pflicht; startet der Adapter ohne Secret auf einer
  Nicht-Loopback-Adresse, bricht der Start ab. Loopback-Mock-Tests bleiben
  secret-frei möglich.
- **R51:** `--max-connections` begrenzt nun auch die Thread-Erzeugung
  (ein `process_request`-Override mit Verbindungszähler schiebt Überlauf vor
  dem Thread-Start ab); der bisherige Semaphore begrenzte nur laufende
  Requests. Socket-Timeouts decken langsame oder unvollständige Requests ab.
- **R52:** Das Risiko der unverschlüsselten Gateway-Adapter-Strecke ist in
  `adapter/README.md` (Abschnitt 5.1) dokumentiert; es wurde keine zusätzliche
  VPN-Infrastruktur in Task 15b umgesetzt.

### 10.5 E2E-Testmatrix (öffentliche HTTPS-Adresse, nur gegen den Mock)

Alle Tests über `https://ai-dev.kombrink.page` (IPv4), gateway-seitig
authentifiziert:

| Test | Ergebnis |
|---|---|
| `GET /healthz` (öffentlich) | 200 ✓ |
| `GET /llm/v1/models` ohne Schlüssel | 401 (Gateway-JSON) ✓ |
| `GET /llm/v1/models` mit Schlüssel | 200, Mock-Modellliste ✓ |
| `GET /llm/v1/models` falscher Schlüssel | 401 ✓ |
| Statusseite `/` ohne Backend-Schlüssel | 401 ✓ |
| Chat non-stream | 200, Mock-Antwort ✓ |
| Chat SSE (4 Events à 0,3 s) | 4 Datenzeilen ✓ |
| Forgery `X-AI-Buddy-Principal: evil` + gültiger Schlüssel | 200 (Gateway ersetzt Kopf) ✓ |
| Forgery `X-AI-Buddy-Principal: evil` ohne Schlüssel | 401 ✓ |
| `GET /llm/props` | 200, Adapter-JSON ✓ |
| Fehlerweiterleitung (Mock 500) | 500 durchgereicht (siehe 10.7) ✓ |
| Client-Cancellation mittendrin | Mock-`client_gone` 0→1 ✓ |

Die Cancellation wurde über die **komplette** Kette nachgewiesen: nach dem
Abbruch des Clients stieg der Mock-`client_gone`-Zähler — die Upstream-Verbindung
schloss tatsächlich (nicht nur ein Gateway-Slot).

### 10.6 Begrenzter Gewell-Livetest (öffentliche Kette, sequenziell)

Nach Umstellung des Adapters auf `127.0.0.1:8889` (Gewell unverändert),
maximal eine gleichzeitige Anfrage, kleine `max_tokens`:

| Test | Ergebnis |
|---|---|
| `GET /llm/v1/models` | 200, Gewell-Modellliste (0,18 s) ✓ |
| Chat non-stream („PONG“, max_tokens 16) | 200 in 0,23 s, Prefix-Cache aktiv (cached_tokens 19) ✓ |
| Chat SSE (max_tokens 24) | 200, Chunk-Deltas durch die Kette ✓ |

Produktion währenddessen unverändert: Monitor-`changes` 0/0/0,
`ai.kombrink.page` healthz/UI 200, `/llm/v1/models` ohne Schlüssel 401.

### 10.7 Befunde

- **Uberspace-Edge ersetzt 5xx-Bodies:** Der Edge-Proxy (nginx) interceptet
  5xx-Antworten und liefert die Platform-Fehlerseite; der Statuscode bleibt
  erhalten, der JSON-Body geht verloren. 4xx-Antworten (401/403/404/413)
  passen als JSON durch. Das Backend leitet Fehler-JSON korrekt weiter
  (direkt verifiziert); das Ersetzen liegt allein am Edge (Plattform-Verhalten).
- **`ss` auf diphda unzuverlässig:** `ss -tln` zeigt User-Space-Listener auf
  diphda nicht (netstat schon). Der Watchdog ermittelt daher die PID über die
  Prozessabelle (`pgrep`), nicht über `ss`.
- **wireproxy-Todesiel-Zeitlimit:** Eine Verbindung durch einen wireproxy-Tunnel,
  dessen Zielport keinen Listener hat, läuft in etwa 6 s in ein Zeitlimit (kein
  schnelles Refused); die Tunnel-Erreichbarkeit muss mit einem echten Listener
  geprüft werden.
- **Client-IP-Sichtbarkeit:** Über den WireGuard-Tunnel erscheint für alle
  Staging-API-Clients die Quell-IP `10.77.0.1` (diphda) beim Gateway; die
  eigentliche Edge-Client-IP wird nicht durchgestellt (das Gateway verwirft
  client-gesetzte `X-Forwarded-*`- und `X-AI-Buddy-*`-Köpfe). Bewusste
  Vertrauensgrenze, in Task 15b nicht gelöst.

### 10.8 Teardown und Start-/Stopp-Verfahren (für Task 15c)

Durchgeführt: LLM-Weiterleitung deaktiviert (Flag entfernt, Backend mit
`--llm-upstream ""` neu gestartet → `/llm/*` 503), Statusseite erreichbar
(`/healthz` 200, `/` 401 ohne Schlüssel), Gateway (Flint 2), Adapter und Mock
(gpu25) gestoppt, Ports 9100/8886/18081 frei, **kein Autostart**.
Deployment-Artefakte und geschützte Konfigurationen bleiben erhalten
(Flint 2 `/etc/ai-buddy-gateway/` mit `config.json` (listen `10.77.0.2:9100`),
`keys-staging.json`, `gateway-auth.txt` 640; gpu25 `~/ai-buddy-staging/` mit
`config/gateway-auth.txt` 600). Die wireproxy-Weiterleitung `18889` und die
Firewall-Regel `9100` bleiben bestehen (freigegeben, aktuell ungenutzt).

Start-Reihenfolge für Task 15c: (1) Adapter und Mock auf gpu25, (2) Gateway auf
Flint 2 (`/etc/init.d/ai-buddy-gateway start`), (3) Flag
`llm-forward.enabled` auf diphda anlegen plus Backend-Neustart. Stopp in
umgekehrter Reihenfolge.

### 10.9 Produktionszustand und verbleibende Betreiberentscheidungen

Produktion vor und nach Task 15b identisch zur Baseline (healthz/UI 200,
`/llm/v1/models` ohne Schlüssel 401, Monitor-`changes` 0/0/0). Keine
Produktionsdienste, -schlüssel, -Ports, -Tunnel oder -Routinen geändert;
autossh blieb aktiv; Gewell unverändert.

- **Offen (Betreiberentscheidung):** Port-Angleichung WG-Tunnel-Ziel 8888 vs.
  Gateway 9100 (aus 14b/15a übernommen); Härtung der LAN-Erreichbarkeit von
  8886 (ufw auf gpu25 — nur wirksam gegen nicht masqueradete Quellen, siehe
  9.2); dauerhafte Adapter-Betreuung erst mit der Migrationsaufgabe.

---

## 11. Task 15c: Dauerhafter Staging-Betrieb und HyoAI-Release-Update (2026-12-12)

Task 15c macht `https://ai-dev.kombrink.page` zu einer dauerhaft nutzbaren
Staging-Instanz und aktualisiert HyoAI auf Release v1.9.1 — sowohl in der
Produktion als auch im Staging, bei unveränderter Produktions-Backend-Architektur.
Alle Arbeiten erfolgten auf dem Develop-Zweig (Referenz-Commit `de264d0`).

### 11.1 HyoAI-Frontend-Update auf v1.9.1

- **Release-Ermittlung:** Neuestes stabiles Release von `hyoai-upstream`
  (`https://github.com/zenetys/hyoai.git`) ist v1.9.1 (Tag `b73b48f`, 2026-12-12),
  ein Patch über dem bisherigen Subtree-Stand v1.9.0. Delta: 4 Commits, 5 Dateien,
  keine API-/Proxy-Kompatibilitätsprobleme.
- **Subtree-Pull:** `git subtree pull --squash` auf die explizite Referenz v1.9.1
  (ohne Re-Initialisierung): Commit `a8cafcd` plus Merge `6ecccb4` — genau die 5
  erwarteten Dateien, deutsches Overlay unversehrt, `package.json` bei 1.9.1.
- **Locale-Overlay:** v1.9.1 fügt keine neuen Übersetzungsschlüssel hinzu
  (`de.json` bleibt bei 911 Schlüsseln, identische Schlüsselmenge wie en/fr). Der
  einzige Verhaltenswechsel (Commit 933897e) ergänzt `resolveLocale()` plus
  `UNSUPPORTED_BROWSER_LOCALE 'en'`; deutsche Browser bleiben auf `de`. Der
  Upstream-Test `locale.test.ts` (nimmt an, `de` sei kein gültiges Locale) wurde in
  einem separaten Overlay-Commit `370cbd9` an das Overlay angepasst.
- **Verifikation:** Vitest 925/925, `tsc --noEmit` und ESLint grün.
  `prettier --check` meldet nur die unangetastete vendored Datei
  `lib/chat/__tests__/headless.test.ts` (vorbestehende kosmetische
  Umgebungsabweichung; nicht umformatiert, keine `package-lock.json` ergänzt).
- **Gemeinsamer Build:** Ein statischer Produktions-Build (Next.js 16.4.6
  Turbopack, 6 Seiten, 197 Dateien) für beide Umgebungen. `next.config.ts`
  exportiert statisch nur bei `NODE_ENV=production`; `config.json` wird bei der
  Auslieferung injiziert (kein `public/config.json` im Export). Version 1.9.1 via
  `NEXT_PUBLIC_APP_VERSION` in 3 Chunks eingebettet; deutscher Katalog in Chunks.

### 11.2 Produktions-Swap auf gpu25

Der v1.9.1-Build wurde per Blue-Green-Doppel-Rename atomar getauscht
(`mv ~/hyoai/out ~/hyoai/out.bak-v190-20261212 && mv ~/hyoai/out.v191 ~/hyoai/out`)
— ohne Proxy-Neustart, sofort wirksam (der Produktions-Proxy liest Static-Dateien
pro Anfrage von Disk und sendet `cache-control no-store`). Validierung: `healthz`
und UI 200, 1.9.1-Marker in Chunks, deutscher Katalog, `/config.json` 200,
`/llm/v1/models` ohne Schlüssel korrekt 401; authentifizierte Prüfung auf gpu25
(Modelle, Chat „PONG“, SSE, `tool_calls` mit `current_time`) bestanden;
Produktionsmonitor stabil (`changes` 0/0/0). Rollback: `mv out out.failed-v191 &&
mv out.bak-v190-20261212 out`. Vorbestehendes Backup `out.bak-v182-20261212`
blieb unberührt.

### 11.3 Dauerhafter Gateway-Betrieb auf Flint 2

- **Dauerhafter Key-Store:** `keys-staging.json` (root:nogroup 640) mit zwei
  Schlüsseln (`staging-llm` mit Profil `llm-user`, `staging-bare` ohne Profil),
  gespeichert als SHA-256-Digests; der alte Wegwerf-Store wurde als `.pre-15c`
  gesichert. Klartexte liegen am sicheren Abrufort auf diphda
  (`~/ai-buddy-staging/secrets/`, Verzeichnis 0700, Dateien 0600).
- **Autostart:** `/etc/init.d/ai-buddy-gateway enable` (rc.d `K10`/`S99`). Der
  Dienst läuft unprivilegiert als nobody/nogroup auf `10.77.0.2:9100`.
- **Auto-Restart:** procd `respawn` (bei Crash). Begrenzte Ressourcen über den
  `llm-staging`-Pool (max_concurrent 2, queue 4, rpm 60, burst 4, wait 10); keine
  zusätzlichen procd-Ulimits (bewusst, um init-Skript-Divergenz zu vermeiden).
- **Validiert (Neustart-Test, kein Host-Reboot):** `kill -9` → procd startet neu
  (PID-Wechsel), Port 9100 lauscht wieder, `logread` zeigt „gateway listening“.

### 11.4 Dauerhafter Inferenzadapter auf gpu25

- **Systemd-User-Unit** `ai-buddy-adapter.service` (`~/.config/systemd/user/`,
  Vorlage im Repo unter `adapter/deploy/`): läuft als `holu` mit `Restart=always`,
  `MemoryMax=512M`, `TasksMax=64`; Bind `192.168.0.37:8886`, Gewell-Upstream
  `127.0.0.1:8889`, `--trusted-gateway 192.168.0.76`, Secret-Datei,
  `--required-privilege service.llm`, `--max-connections 8`, `--max-tokens 2048`.
- **Boot-Persistenz:** aktiviert (Symlink in `default.target.wants`) plus aktives
  Lingering (der User-Dienst startet ohne interaktives Login). Nur aus der
  Konfiguration geprüft, kein Host-Reboot (wie beauftragt). Die vier produktiven
  User-Units bleiben unverändert.
- **Validiert (Neustart-Test):** `kill -9` → systemd startet neu (PID-Wechsel,
  `NRestarts` zählt), Port 8886 lauscht wieder.

**Aktualisierungen nach Task 15c (dieser Abschnitt dokumentiert den 15c-Zustand):**

- *Task 15d.2a/15d.2b:* dynamische KV-Budgetierung (`--budget-mode cap`,
  `--max-tokens 4096` nur als statischer Fallback) — siehe `adapter/README.md`
  Abschnitt 13.
- *Task 15d.5b (R52):* Der Adapter bindet nicht mehr an `192.168.0.37:8886`,
  sondern ausschließlich an die Backend-WireGuard-Adresse `10.78.0.10:8886`
  (`--trusted-gateway 10.78.0.1`); Gateway-Upstream der Staging-Route ist
  `http://10.78.0.10:8886`. Die direkte LAN-Erreichbarkeit ist aufgelöst.
  Maßgebliche Gesamtdokumentation inkl. Adressplan, Firewall-Modell, Peer-
  Verwaltung und Rollback: `docs/deployment/staging.md` § 9.
- *Task 15d.5c (R81):* TCP 8886 ist zusätzlich firewall-seitig isoliert
  (nftables-Tabelle `aibuddy_isolation`, System-Unit
  `aibuddy-isolation.service`): nur über `aibuddy-backend` von `10.78.0.1`;
  das Startgate des Adapters verlangt den Isolation-Marker
  `/run/aibuddy-isolation.active` (Fail-Closed: kein schutzloser Start).
  Details: `docs/deployment/staging.md` § 9.11.

### 11.5 Statische HyoAI-Auslieferung auf Uberspace

Das Staging-Backend (`staging/serve-staging.py`) liefert den gemeinsamen
v1.9.1-Statisch-Build unter `/` aus (keine Node.js-Runtime, kein zweiter
Webserver nötig):

- **WebUI-Auslieferung:** Die WebUI wird öffentlich unter `/` ausgeliefert
  (öffentliche Erreichbarkeit wie die Produktions-WebUI). Ursprünglich hinter
  HTTP-Basic-Auth (der Bearer-Gate der Statusseite war für die Browser-Navigation
  unbrauchbar); die Basic-Auth-Sperre wurde später entfernt. HyoAI muss unter `/`
  liegen (statischer Export ohne `basePath`).
- **Statusseite** verschoben nach `/_status` (behält den Bearer-Key-Gate);
  `/healthz` bleibt öffentlich; `/llm/*` und `/asr/*` bleiben ungegate
  (Authentifizierung zentral am Gateway); `/config.json` wird öffentlich
  ausgeliefert (wie die WebUI; die frühere Basic-Auth-Sperre entfiel).
- **Injektion:** Die Injektionslogik des Produktions-Proxys (uiDefaults,
  systemPrompt, Generierungs-Seeding, `lc:`-localStorage-Schlüssel) wurde wörtlich
  portiert, damit Sprache/Skin/Tool-Policies/Sampling wirksam sind (HyoAI konsumiert
  aus `config.json` nur `models` und `tools.enabledByDefault`).
- **Cache:** `/_next/static/*` (hashierte Assets) `public max-age=31536000
  immutable`; HTML und `config.json` `no-store`. Pfad-Traversal-Schutz via
  `normpath`, trailingSlash-Fallback auf `<route>/index.html`.
- **Konfiguration:** wird aus `config/config.json` (Basis) plus
  `config/staging.overrides.json` (ohne mcp-/images-Abschnitt, reduzierte
  Vorschlagslisten, `sampling.maxTokens: -1`) generiert und per
  `scripts/config-deploy.py deploy --env staging` auf diphda gelegt (seedVersion 3,
  `tools.enabledByDefault` true, uiDefaults warm/de/xlarge); die frühere manuelle
  Volldatei `staging/hyoai-config.json` ist entfernt (Task 15d.6). Keine Schlüssel
  in statischen Dateien/HTML/JS/Git/Logs.
- **WebUI-Passwort (obsolet):** Die frühere Basic-Auth-Sperre nutzte die
  Passwortdatei `~/etc/ai-buddy-staging/webui-auth` (0600) auf diphda. Nach der
  Entfernung der Sperre wird die Datei nicht mehr gelesen; sie bleibt liegen und
  ist beliebig entfernbar.

### 11.6 Staging-Monitor auf Uberspace

`monitoring/staging-monitor.py` (angepasste Kopie von `prod-monitor.py`, nur
stdlib, beobachtend) mit eigenem Watchdog plus zwei idempotenten cron-Einträgen
(jede Minute und `@reboot`). Vier Prüfungen: `healthz` (30 s, erwartet 200),
`webui` (60 s, erwartet 200 + AI-Buddy-`<title>`-Merkmal, öffentlich), `llm` (60 s, `/llm/v1/models` mit Staging-Key,
200 plus Datenliste — beweist die volle Kette) und `llm_gate` (300 s, 401 ohne
Key). **Keine Inferenz-Prüfung** (keine regelmäßigen GPU-Kosten). R43:
`_R43RedirectHandler` entfernt `Authorization` bei einem Redirect auf anderer
netloc (empirisch verifiziert). Der Produktionsmonitor bleibt unberührt.

### 11.7 Abnahme (E2E und Browser)

- **API-E2E (öffentliche Kette, 10/10):** Modelle 200, props 200, Kurz-Chat 200,
  SSE 200 (Chunk-Stream), Tool-Call `current_time` 200, ohne Key 401, falscher Key
  401, Bare-Key 403, gefälschte `X-AI-Buddy-*`-/`X-Forwarded-For`-Header mit
  Bare-Key 403 (keine Rechteausweitung), unbekanntes Modell 404 propagiert.
- **Browser-Abnahme (Headless Chromium über Tunnel):** Seite lädt auf Deutsch
  (`lang=de`), `config.json` lädt (Modell ersichtlich), Chat funktioniert
  (Wort-Wiederholung), das `current_time`-Tool wurde echt aufgerufen („1
  Tool-Aufruf“, Zeittabelle), Historie persistiert nach Reload (localStorage),
  **null externe Requests**, **null Console-Fehler**, laufende Version 1.9.1
  (Einstellungs-Changelog). Ein früherer „Frankösisch/keine-Config“-Befund des
  Nutzers war ein Netzwerk-Symptom (IPv4-BAN der Heim-IP gegenüber Uberspace),
  kein App-Fehler — bei sauberem Pfad lädt die WebUI korrekt auf Deutsch.

### 11.8 Betriebs-Validierung (Neustarts, kein Host-Reboot)

Alle vier dauerhaften Dienste wurden per `kill -9` auf Auto-Restart geprüft und
kamen automatisch wieder (PID-Wechsel plus Port/healthz wieder ok): gpu25-Adapter
(systemd `Restart=always`), Flint-2-Gateway (procd `respawn`), diphda-Staging-
Backend (cron-Watchdog) und diphda-Staging-Monitor (cron-Watchdog). Die Autostart-
Konfiguration ist für alle Dienste vorhanden (systemd enable plus Lingering, rc.d
`K10`/`S99`, cron `@reboot`). Gesamtkette nach allen Neustarten validiert:
healthz 200, WebUI 200 mit / 401 ohne Passwort, `/llm` 200 mit Key / 401 ohne.

### 11.9 Produktionszustand und Backlog

Die Produktion blieb während Task 15c durchgehend gesund (healthz/UI 200, Monitor
`changes` 0/0/0); kein Produktionsdienst, -schlüssel, -Port, -Tunnel oder
produktive systemd-Unit wurde geändert. Ein zwischenzeitlicher Produktions-Ausfall
(2026-12-12 21:14) wurde als externer IPv4-BAN der Heim-IP gegenüber Uberspace
diagnostiziert (nicht durch Task 15c verursacht; IPv6 und der Tunnel blieben über
IPv6 healthy). Backlog (dokumentiert, NICHT implementiert — siehe
`docs/backlog/`): Dependency-Härtung, LAN-Verschlüsselung Gateway↔Adapter,
vertrauenswürdige Client-IP-Weiterleitung von Uberspace, Gewell-SSE-Pufferung und
CPU-Notfall-LLM (`docs/backlog/cpu-emergency-llm.md`).
## 12. Task 15e.2: STT-Route /asr für Staging (2026-12-15)

Task 15e.2 fügt dem Go-Gateway eine /asr-Route für die Staging-STT-Integration
hinzu (Speech-to-Text in der Staging-WebUI). Details in `staging.md` § 11.

### 12.1 /asr-Route (Gateway-Config)

Die /asr-Route auf dem Flint-2-Staging-Gateway:

```json
{
  "prefix": "/asr",
  "upstream": "http://10.78.0.10:5092",
  "strip_prefix": true,
  "required_privilege": "service.asr",
  "resource_pool": "stt-staging",
  "max_body_bytes": 16777216,
  "upload_timeout_seconds": 30,
  "response_header_timeout_seconds": 120
}
```

- `strip_prefix: true` wandelt `/asr/v1/audio/transcriptions` zu
  `/v1/audio/transcriptions` auf Parakeet (gpu25) um.
- `required_privilege: service.asr` beantwortet 403, wenn der Key die
  Privileg fehlt.
- Bewusst OHNE `upstream_secret_file`, da Parakeet unauthentifiziert ist;
  die Absicherung erfolgt über die gpu25-Firewall-Isolation (TCP 5092 nur
  über das Backend-Netz von 10.78.0.1 plus Loopback).

### 12.2 stt-staging-Resource-Pool

```json
{
  "requests_per_minute": 30,
  "burst": 2,
  "max_concurrent": 1,
  "max_queue_size": 2,
  "max_wait_seconds": 30
}
```

Dedizierter Pool für STT (max_concurrent 1, begrenzte Queue). Grenzen aus
gemessenen Fakten gewählt (60-s-webm/opus-Aufnahme ~1 MB), nicht das
64-MiB-Limit des Produktionsproxies.

### 12.3 service.asr-Privilege

Das Profil `llm-user` in `keys-staging.json` erhält `service.asr` zusätzlich
zu `service.llm` und `tool.time`. Nur der Test-Key `staging-llm` nutzt dieses
Profil; `staging-bare` (ohne Profil) bleibt unverändert.

### 12.4 Tests (alle bestanden)

- Parakeet direkt + öffentliche Route: dieselbe deutsche Aufnahme akkurat
  transkribiert (direkt 0.25 s, öffentlich 0.98 s).
- Zwei parallele STT: Pool-Serialisierung (max_concurrent 1) verifiziert.
- STT parallel zu LLM: beide OK, Decode-Impact ~0.09 s.
- Key-Handling: fehlt/ungültig 401, Basic-Auth-alone 401, gültiger Key
  ohne service.asr 403.
- Monitore: beide vollständig grün.
