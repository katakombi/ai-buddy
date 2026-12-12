<!-- pi-language: de -->
# Staging-Integration: Go-Gateway + Inferenzadapter (Task 14b)

Stand: 2026-12-12, Referenz `develop` (Task 14a: `ec4ad07`). Begleitdokumente:
`staging.md` (Ressourcenplan), `production-baseline.md`, `../adapter/README.md`.

Task 14b verbindet den Go-Gateway mit dem neuen Minimal-Inferenzadapter in einer
isolierten Staging-Umgebung und verifiziert die vollständige Request-Kette
**Client → Gateway → Inferenzadapter → Gewell**. Die Produktion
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