<!-- pi-language: de -->
# Staging-Umgebung — Ressourcenplan und Stand

Stand: 2026-12-12 (Task 14.0, aktualisiert in Task 14a/14b). Begleitdokumente:
`production-baseline.md` (Produktionszustand), `backup-restore.md` (Sicherung),
`staging-gateway-adapter.md` (Gateway-Adapter-Integration, Task 14b).

Leitsatz: **Produktion bleibt unangetastet.** Alle Staging-Komponenten laufen in
eigenen Verzeichnissen, eigenen Ports, eigenen Key-Stores und eigenen
Service-Namen. Noch sind auf Staging **nur** die Staging-Subdomain und ihr
minimales Backend aktiv — Gateway und Inferenz-Adapter sind geplant, aber
bewusst **nicht installiert**. Der Minimal-Inferenzadapter wurde in Task 14a
auf gpu25 (loopback, temporär) validiert; der Prozess wurde danach beendet, es
besteht kein dauerhafter Dienst und kein Autostart.

---

## 1. Ist-Zustand Staging (aktiv seit 2026-12-12)

| Komponente | Zustand |
|---|---|
| Subdomain `ai-dev.kombrink.page` | DNS → diphda (A + AAAA), von Betreiber angelegt |
| Uberspace-Domain | `uberspace web domain add ai-dev.kombrink.page` (eigener Vhost; `ai.kombrink.page`-Routing unverändert) |
| HTTPS | Let's Encrypt automatisch ausgestellt (Plattform), gültig bis 2027-03-12; TLS-Verifikation OK |
| HTTP-Backend | `ai-dev.kombrink.page/ → http:8887` (eigener Port, unabhängig vom Produktions-Backend 8888) |
| Staging-Backend | `~/ai-buddy-staging/serve-staging.py` (Python 3.12, stdlib): statische Statusseite hinter Bearer-Gate + öffentliche `/healthz`; KI-Endpunkte noch **nicht** bereitgestellt (gegate unbekannte Pfade → OpenAI-artige 404) |
| Supervision | Cron-Watchdog (`~/ai-buddy-staging/watchdog.sh`, jede Minute + `@reboot`); supervisord der Plattform wurde **nicht** angefasst |
| Logs | `~/logs/ai-buddy-staging/` (`server.log`, `watchdog.log`, `last-check`-Heartbeat) |

Verifiziert (2026-12-12): `/healthz` 200 (öffentlich), `/` ohne Key 401, mit
Key 200 (Bearer **und** `x-api-key`), falscher Key 401, reservierte
KI-Pfade mit Key 404, Zertifikat gültig, Watchdog-Heartbeat aktualisiert,
Produktion `ai.kombrink.page` weiterhin 200.

---

## 2. Port-Inventur (alle drei Systeme, gemessen 2026-12-12)

### diphda (Uberspace)
- User-Listener: **8887** (Staging-Backend, neu), 3000 (gitea), 18888 (wireproxy-TCP-Tunnel)
- Extern geöffnet (`uberspace port list`): nur **45600** (WireGuard/UDP für wireproxy)
- Web-Backends: **8888** (ai, Produktion), **8887** (ai-dev, Staging), 3000 (code),
  8988/8188/8080 (tote Legacy-Einträge)

### gpu25 (KI-VM)
- 22 (ssh), **5092** (parakeet), **8777** (assetfurnace — fremdes Projekt),
  **8888** (hyoai-serve, Produktion), **8889** (gewell, nur loopback), **8890** (strata)
- **8886 frei** ✓

### Flint 2 (Router)
- 22 (dropbear), 53 (dnsmasq), 80/443 (nginx), 8080/8443 (uhttpd)
- **9100 frei** ✓ (in Task 13 bereits als Testport validiert)

---

## 3. Verbindliche Zuordnung (Vorschlag des Auftrags — keine Konflikte, unverändert übernommen)

| Komponente | Produktion | Staging | Status |
|---|---|---|---|
| Uberspace HTTP-Backend | bestehend (`ai.kombrink.page → 8888`) | **8887** (`ai-dev.kombrink.page`) | 8887 aktiv seit 2026-12-12 |
| Flint 2 Gateway | nicht vorhanden | **9100** | geplant, Port frei, kein Dienst installiert |
| KI-VM Inferenz-Adapter | bestehender Proxy (`gpu25:8888`) | **8886** | Task 14a validiert (2026-12-12); Port wieder frei, kein dauerhafter Dienst |
| Gewell | 8889 (loopback) | später gemeinsam genutzt | unverändert |
| Transport | autossh (gpu25 → diphda) | später WireGuard | WG Flint 2 ↔ diphda existiert bereits (siehe baseline §4.3) |

---

## 4. Getrennte Ressourcen (Plan)

### diphda — aktiv
| Ressource | Pfad/Name |
|---|---|
| Arbeitsverzeichnis (App) | `~/ai-buddy-staging/` (`serve-staging.py`, `status/index.html`, `watchdog.sh`) |
| Konfiguration + Key-Store | `~/etc/ai-buddy-staging/` (Verz. 0700; `keys.json` 0600) |
| Logdateien | `~/logs/ai-buddy-staging/` |
| PID-Datei | `~/tmp/ai-buddy-staging.pid` |
| Service-Name | `ai-buddy-staging` (Cron-Watchdog) |
| Build-Artefakte | keine (reines Python, kein Build-Schritt) |

### gpu25 — Task 14a validiert, kein dauerhafter Dienst

**Status (Task 14a, 2026-12-12):** Der Minimal-Inferenzadapter (`adapter/inference_adapter.py`,
Repo-Develop-Branch) wurde auf gpu25 als Benutzers `holu` unter `~/ai-buddy-staging/`
(loopback `127.0.0.1:8886`, separates Config-/Log-Verzeichnis) validiert: erst
isolierte Mock-Tests, dann wenige kurze Anfragen gegen das live laufende Gewell
(Chat, SSE, `/props`, `/v1/models`, Vertrauensgrenze) — der Produktionsmonitor
zeigte keine Zustandswechsel. Danach wurde der Adapter-Prozess beendet; kein
Autostart, kein dauerhafter Dienst, Port 8886 wieder frei. Details: `adapter/README.md`.

| Ressource | Pfad/Name (geplant) |
|---|---|
| Staging-Wurzel | `~/ai-buddy-staging/` mit `app/`, `config/`, `logs/`, `build/` |
| Key-Store (Staging) | `~/ai-buddy-staging/config/keys-staging.json` (0600) — **nie** der produktive Store `~/ai-buddy/auth/keys.json` |
| Service-Name | `aibuddy-staging-adapter.service` (systemd-User-Unit, künftig) |
| Port | 8886 (Bind-Adresse erst in der Migrationsaufgabe festlegen) |
| Berührverbot | `~/ai-buddy/`, `~/hyoai/`, `~/gewell-main/`, `~/venvs/parakeet`, produktive systemd-Units, `~/backups/` |

### Flint 2 — geplant (noch nichts installiert)
| Ressource | Pfad/Name (geplant) |
|---|---|
| Binary/Config/Init | Schema aus `gateway/deploy/openwrt/` (task 13): `/usr/bin/ai-buddy-gateway`, `/etc/ai-buddy-gateway/`, `/etc/init.d/ai-buddy-gateway` |
| Service-Name | `ai-buddy-gateway` (procd) |
| Port | 9100 |
| Logs | logd/syslog (JSON-Logs des Gateways) |
| Hinweis | Der bestehende WG-TCP-Tunnel (wireproxy) zielt auf `10.77.0.2:8888` — das künftige Gateway lauscht auf 9100; die Angleichung (Tunnel-Ziel oder Gateway-Port) ist Entscheidung der Migrationsaufgabe, hier nur dokumentiert. |

---

## 5. Zugriffsschutzstrategie (gewählt und implementiert)

**Verfahren: Bearer-API-Key-Gate am Staging-Backend** (semantisch identisch zum
Produktions-Proxy und zum künftigen Go-Gateway):

- Anfragen müssen `Authorization: Bearer <key>` oder `x-api-key: <key>` senden;
  sonst **401** mit OpenAI-fehlerjson und `WWW-Authenticate: Bearer`.
- **OpenAI-Kompatibilität:** Clients setzen einfach `baseURL =
  https://ai-dev.kombrink.page` + `api_key` — keine cookies, keine Sessions,
  keine Browser-Authentifizierung; funktioniert mit jedem
  OpenAI-kompatiblen Client und mit `curl`.
- **Eigener Staging-Key-Store:** `~/etc/ai-buddy-staging/keys.json` (0600) auf
  diphda, Key-Präfix `abk_stg_`. Es wurde ein **neuer** Staging-Key erzeugt —
  keine produktiven Keys erzeugt, rotiert, verändert oder migriert. Der Klartext
  steht nur in der 0600-Datei auf diphda (nicht in Git, nicht im Bericht).
- **Fail-Closed:** fehlt/ist der Key-Store unlesbar, wird alles außer
  `/healthz` abgelehnt.
- `/healthz` ist bewusst öffentlich (liefert nur `{status, env, service}`,
  keine sensiblen Daten) und dient Erreichbarkeitsprüfungen.
- Künftige KI-Endpunkte (`/llm/*`, `/v1/*`, `/asr/*`) erben dasselbe Gate —
  oder das Go-Gateway übernimmt die Key-Validierung mit identischer 401-Semantik.

**Key-Zugriff für den Betreiber:** `ssh kombrink@diphda.uberspace.de` und
`~/etc/ai-buddy-staging/keys.json` lesen (0600). Rotation jederzeit mit einem
neuen Eintrag + `mtime`-Reload (kein Neustart nötig).

---

## 6. Plattformecke Uberspace (beobachtet, für künftige Aufgaben relevant)

1. **Backend-Listener müssen nicht-loopback binden:** Die Plattform-Proxy-Kette
   erreicht `127.0.0.1`-Listener des Users **nicht** (Test: loopback-only → 502;
   gitea `:::3000` und der Produktions-Tunnel `0.0.0.0:8888` funktionieren).
   Das Staging-Backend bindet deshalb `0.0.0.0:8887`.
2. **Isolation durch die Uberspace-Host-Firewall:** Port 8887 ist **nicht** über
   `uberspace port` geöffnet (Liste: nur 45600/WG) — nur der Web-Proxy erreicht
   das Backend. Gleiches Muster wie gitea.
3. **Supervision ohne Plattform-Eingriff:** Cron-Watchdog (jede Minute) statt
   supervisord-Eintrag — der plattform-managede supervisord (gitea, wireproxy)
   wurde nicht angefasst und nicht neu gestartet.
4. **Zertifikate:** automatisch per ACME nach `uberspace web domain add`
   (Dauer bis Ausstellung: wenige Minuten).
5. **IPv6:** Die Uberspace-Kante lehnt IPv6-Verbindungen von außen ab (gilt für
   `ai` und `ai-dev` gleichermaßen) — Plattform-Verhalten, IPv4 funktioniert.
6. **`uberspace web backend list`** meldet für laufende Tunnel-Backends
   fälschlich „NOT OK, no service" — Health-Check der Plattform unzuverlässig;
   maßgeblich ist der praktische Test (curl).

---

## 7. Bewusst nicht Bestandteil von Task 14.0

- Dauerhafter Inferenz-Adapter-Dienst auf gpu25:8886 (Task 14a hat den Adapter
dort validiert, aber den Prozess wieder beendet; Integration folgt in einer
späteren Migrationsaufgabe)
- Go-Gateway auf Flint 2:9100 (kein Dienst installiert)
- HyoAI-Deployment auf Staging, WireGuard-Integration, Änderungen an Gewell,
  Migration produktiver Keys, Produktionsumschaltung, Statistikseite,
  Registrierungssystem (siehe Auftragsliste „Nicht Bestandteil")