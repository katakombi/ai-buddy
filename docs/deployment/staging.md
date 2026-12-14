<!-- pi-language: de -->
# Staging-Umgebung — Ressourcenplan und Stand

Stand: 2026-12-12 (Task 14.0, aktualisiert in Task 14a/14b/15b, aktuell in Task 15c). Begleitdokumente:
`production-baseline.md` (Produktionszustand), `backup-restore.md` (Sicherung),
`staging-gateway-adapter.md` (Gateway-Adapter-Integration, Task 14b).

Leitsatz: **Produktion bleibt unangetastet.** Alle Staging-Komponenten laufen in
eigenen Verzeichnissen, eigenen Ports, eigenen Key-Stores und eigenen
Service-Namen.

**Aktueller Stand (Task 15c):** Staging ist eine dauerhaft genutzte Instanz. Das
Staging-Backend (8887) liefert die statische HyoAI-WebUI (v1.9.1, Basic-Auth-
geschützt) plus `/llm`-Weiterleitung aus; das Go-Gateway läuft dauerhaft auf
Flint 2 (9100, procd-Dienst, Autostart) und der Inferenzadapter dauerhaft auf
gpu25 (8886, systemd-User-Unit, Autostart); ein Staging-Monitor überwacht die
öffentliche Kette. Die Abschnitte 1–7 unten beschreiben den historischen Aufbau
(Task 14a/14b/15b); der aktuelle Dauerbetrieb ist in § 8 zusammengefasst und in
`staging-gateway-adapter.md` § 11 ausführlich dokumentiert.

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
- User-Listener: **8887** (Staging-Backend), 3000 (gitea), 18888 + **18889** (wireproxy-TCP-Tunnels; 18889 → Flint-2-Gateway 9100, Task 15b)
- Extern geöffnet (`uberspace port list`): nur **45600** (WireGuard/UDP für wireproxy)
- Web-Backends: **8888** (ai, Produktion), **8887** (ai-dev, Staging), 3000 (code),
  8988/8188/8080 (tote Legacy-Einträge)

### gpu25 (KI-VM)
- 22 (ssh), **5092** (parakeet), **8777** (assetfurnace — fremdes Projekt),
  **8888** (hyoai-serve, Produktion), **8889** (gewell, nur loopback), **8890** (strata)
- **8886**: Staging-Adapter aus Task 15a (`192.168.0.37:8886`) — Prozess beendet, Port frei, kein Autostart

### Flint 2 (Router)
- 22 (dropbear), 53 (dnsmasq), 80/443 (nginx), 8080/8443 (uhttpd)
- **9100**: Staging-Gateway (Task 15a/15b) — Bind `10.77.0.2:9100` (nur über den WireGuard-Tunnel erreichbar), Dienst gestoppt, kein Autostart

---

## 3. Verbindliche Zuordnung (Vorschlag des Auftrags — keine Konflikte, unverändert übernommen)

| Komponente | Produktion | Staging | Status |
|---|---|---|---|
| Uberspace HTTP-Backend | bestehend (`ai.kombrink.page → 8888`) | **8887** (`ai-dev.kombrink.page`) | 8887 aktiv seit 2026-12-12 |
| Flint 2 Gateway | nicht vorhanden | **9100** | Staging-Instanz (Task 15a/15b): `10.77.0.2:9100` (WG-Bind), Dienst gestoppt, kein Autostart |
| KI-VM Inferenz-Adapter | bestehender Proxy (`gpu25:8888`) | **8886** | Mehrhost-Kette validiert (Task 15a): `192.168.0.37:8886`, vertrauenswürdiges Gateway `192.168.0.76`; Prozess beendet, kein Autostart |
| Gewell | 8889 (loopback) | später gemeinsam genutzt | unverändert |
| Transport | autossh (gpu25 → diphda) | WireGuard (Task 15b) | WG-Tunnel + additiver Weiterleitung `18889 → 10.77.0.2:9100` aktiv (Task 15b) |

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
| LLM-Forwarding-Flag | `~/etc/ai-buddy-staging/llm-forward.enabled` (Task 15b): vorhanden = `/llm/*` wird weitergeleitet, fehlt = 503 |
| wireproxy-Tunnel (verwendet) | `127.0.0.1:18889` → `10.77.0.2:9100` (Flint-2-Gateway), Task 15b additiv |

### gpu25 — Staging-Workspace (Task 14a/15a/15b validiert, kein dauerhafter Dienst)

**Status (Task 15b, 2026-12-12):** Der Adapter wurde mit den R50/R51-Härtungen
versehen und in der WireGuard-Staging-Kette Client → Uberspace-Edge →
Staging-Backend → wireproxy → Flint-2-Gateway → Adapter → Upstream validiert
(Mock-E2E über die öffentliche HTTPS-Adresse sowie ein begrenzter Gewell-Livetest;
Produktionsmonitor ohne Zustandswechsel). Danach gestoppt, kein Autostart.

**Status (Task 15a, 2026-12-12):** Der Inferenzadapter wurde auf gpu25 als
Benutzer `holu` unter `~/ai-buddy-staging/` an der LAN-Adresse
`192.168.0.37:8886` gebunden (`--trusted-gateway 192.168.0.76`, Shared-Secret
aus `config/gateway-auth.txt` 0600) und als Teil der Mehrhost-Kette
Client → Flint-2-Gateway → Adapter → Upstream validiert: zuerst ausschließlich
gegen den kontrollierten Mock-Upstream (`mock-staging.py`, loopback 18081),
danach wenige kurze Sequenz-Anfragen gegen das live laufende Gewell
(Modelliste, `/props`, Chat, SSE — Produktionsmonitor ohne Zustandswechsel).
Anschließend wurden Adapter- und Mock-Prozess beendet; kein Autostart, Port
8886 wieder frei. Workspace (App, Config, Logs) bleibt für den nächsten
Auftrag bestehen. Details: `staging-gateway-adapter.md` § 15a.

**Status (Task 14a, 2026-12-12):** Erstvalidierung des Minimal-Inferenzadapters
loopback auf gpu25 (Mock-Tests + kurze Gewell-Anfragen).

| Ressource | Pfad/Name |
|---|---|
| Staging-Wurzel | `~/ai-buddy-staging/` mit `app/`, `config/`, `logs/` |
| Adapter-Bind (Task 15a) | `192.168.0.37:8886` (LAN-Adresse, nicht 0.0.0.0); vertrauenswürdiges Gateway `192.168.0.76` |
| Shared Secret (R45) | `~/ai-buddy-staging/config/gateway-auth.txt` (0600, nie im Repo/Klartext-Protokoll) |
| Mock-Upstream | `~/ai-buddy-staging/app/mock-staging.py` (loopback 18081, nur für Staging-Tests) |
| Key-Store (Staging) | `~/ai-buddy-staging/config/keys-staging.json` (0600) — **nie** der produktive Store `~/ai-buddy/auth/keys.json` |
| Service-Name | künftig `aibuddy-staging-adapter.service` (systemd-User-Unit) — in Task 15a **nicht** installiert |
| Port | 8886 (Bind-Adresse in Task 15a auf LAN-IP festgelegt; öffentliche Freigabe erfolgt bewusst nicht) |
| Berührverbot | `~/ai-buddy/`, `~/hyoai/`, `~/gewell-main/`, `~/venvs/parakeet`, produktive systemd-Units, `~/backups/` |

### Flint 2 — Staging-Instanz installiert (Task 15a/15b, Dienst gestoppt)

**Status (Task 15a, 2026-12-12):** Das ARM64-Gateway (Repo-Develop-Branch,
inkl. R34–R36: nobody/nogroup-Service-Identität, atomarer Binary-Austausch,
`term_timeout 35`) wurde als Staging-Instanz installiert: `192.168.8.1:9100`,
separater Staging-Key-Store (`keys-staging.json`) und separater Ressourcen-Pool
(`llm-staging`), Route `/llm` → `http://192.168.0.37:8886` (Inferenzadapter auf
gpu25) mit Shared-Secret-Datei (`upstream_secret_file`). Der Dienst wurde nach
den Tests gestoppt; **kein Autostart** (keine RC-Links). Artefakte und
geschützte Konfigurationen bleiben für den nächsten Auftrag bestehen.

**Status (Task 15b, 2026-12-12):** Für die WireGuard-Staging-Integration bindet
das Gateway ausschließlich `10.77.0.2:9100` (WireGuard-Adresse, erreichbar nur
über den Tunnel diphda → Flint 2). Diphda leitet `/llm/*` über einen additiv
angelegten wireproxy-Tunnel (`127.0.0.1:18889` → `10.77.0.2:9100`) weiter; die
Firewall-Regel `Allow-Uberspace-Gateway-9100` (src `10.77.0.1/32` → dst
`10.77.0.2/32`, tcp 9100) wurde additiv ergänzt (Betreiberfreigabe; beides darf
bestehen bleiben). Der Dienst wurde nach den Tests wieder gestoppt.

**Wichtiger Netzwerk-Befund (Task 15a):** Die WAN-Zone von Flint 2 setzt
`masq '1'` — jede LAN→WAN-Weiterleitung wird auf die Router-IP `192.168.0.76`
umgeschrieben. Für den Adapter auf gpu25 sehen damit alle über Flint 2
gerouteten LAN-Teilnehmer aus wie das Gateway selbst; die Quell-IP-Prüfung
allein unterscheidet Gateway und LAN nicht. Der Shared Secret (R45) ist daher
die eigentliche Garantieleiste — belegt durch Direktzugriffstest (Latitude →
Adapter mit fremdem Secret → 401). Firewall-/Routing-Regeln wurden **nicht**
geändert; eine solche Härtung (z. B. ufw-Regel auf gpu25) erfordert
Betreiberfreigabe und ist nicht Teil von Task 15a.

| Ressource | Pfad/Name |
|---|---|
| Binary/Config/Init | Schema aus `gateway/deploy/openwrt/` (Task 13/15a): `/usr/bin/ai-buddy-gateway`, `/etc/ai-buddy-gateway/`, `/etc/init.d/ai-buddy-gateway` |
| Staging-Konfiguration | `/etc/ai-buddy-gateway/config.json` (640 root:nogroup), Beispielform: `gateway/deploy/staging/gateway-config.example.json` |
| Staging-Key-Store | `/etc/ai-buddy-gateway/keys-staging.json` (640 root:nogroup, Wegwerf-Keys für Task 15a) |
| Shared Secret (R45) | `/etc/ai-buddy-gateway/gateway-auth.txt` (640 root:nogroup; identischer Wert wie auf gpu25) |
| Service-Name | `ai-buddy-gateway` (procd, nobody/nogroup) — gestoppt, **nicht** enablet |
| Port | 9100 (`10.77.0.2`, nur WireGuard-Tunnel; WAN-Input DROP, keine Portfreigabe) |
| Logs | logd/syslog (JSON-Logs des Gateways) |
| Hinweis | Task 15b hat einen zweiten wireproxy-Tunnel (`18889` → `10.77.0.2:9100`) für das Staging-Gateway ergänzt; der bestehende Tunnel `18888` → `10.77.0.2:8888` bleibt unverändert (ungenutzt). Die generische Angleichung 8888/9100 bleibt Entscheidung der Migrationsaufgabe. |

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
---

## 8. Task 15c: Dauerhafter Staging-Betrieb (2026-12-12)

Task 15c macht Staging dauerhaft nutzbar und aktualisiert HyoAI auf v1.9.1
(Produktion und Staging, ein gemeinsamer statischer Build). Details in
`staging-gateway-adapter.md` § 11; hier die Kurzfassung:

| Komponente | Vorher (14b) | Jetzt (15c) |
|---|---|---|
| Staging-Backend (8887) | nur Statusseite hinter Bearer-Gate | statische HyoAI-WebUI (v1.9.1) unter `/` hinter Basic-Auth, Statusseite unter `/_status`, `/llm/*`-Weiterleitung zum Gateway, öffentliche `/healthz` |
| Flint-2-Gateway (9100) | installiert, gestoppt, kein Autostart | dauerhafter procd-Dienst (nobody), Autostart (rc.d K10/S99), Auto-Restart (respawn), dauerhafter Key-Store |
| gpu25-Adapter (8886) | validiert, Prozess beendet | dauerhafte systemd-User-Unit (Restart=always, MemoryMax 512M, TasksMax 64), Autostart (enable + Lingering) |
| Staging-Monitor | — | `staging-monitor.py` (healthz/webui/webui_auth/llm/llm_gate, keine Inferenz; R54: authentifizierter WebUI-Abruf, R55: origin-sichere Redirects), cron-Watchdog + @reboot |
| HyoAI-Frontend | v1.9.0 | v1.9.1 (Produktion + Staging, gemeinsamer statischer Build, Blue-Green-Swap mit Rollback) |

Der Zugriffsschutz ist jetzt dreistufig: WebUI und `/config.json` per HTTP-Basic
-Auth (Passwortdatei 0600, fail-closed), die Statusseite `/_status` behält das
Bearer-Key-Gate, `/llm/*` wird zentral am Gateway authentifiziert (keine
Schlüssel in statischen Dateien). `/healthz` bleibt öffentlich.

Validierung: API-E2E 10/10 über die öffentliche Kette; Browser-Abnahme (Deutsch,
config.json, Chat, current_time-Tool, Historie, null externe Requests, laufende
Version 1.9.1); Neustart-Validierung aller vier Dienste (Auto-Restart per
kill -9, kein Host-Reboot). Produktion blieb durchgehend gesund; der Zwischenfall
bei 21:14 war ein externer IPv4-BAN der Heim-IP gegenüber Uberspace, nicht durch
15c verursacht.

Backlog (dokumentiert, NICHT implementiert): siehe `docs/backlog/` —
Dependency-Härtung, Gateway-Adapter-LAN-Verschlüsselung (R52-Bewertung
2026-12-14: möglicher Migrationsblocker für Task 16a, Entscheidung offen),
vertrauenswürdige Client-IP-Weiterleitung von Uberspace, CPU-Notfall-LLM.
Die frühere Annahme „Gewell puffert die gesamte SSE-Antwort“ ist durch die
Messungen aus Task 15d.3 korrigiert (inkrementelles Streaming nachgewiesen);
B04 ist nicht mehr reproduzierbar (persönliche Abnahme erfolgreich, Ursache
ungeklärt) — Details in `docs/backlog/staging-followups.md`.
