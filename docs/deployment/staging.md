<!-- pi-language: de -->
# Staging-Umgebung — Ressourcenplan und Stand

Stand: 2026-12-12 (Task 14.0, aktualisiert in Task 14a/14b/15b, aktuell in Task 15c). Begleitdokumente:
`production-baseline.md` (Produktionszustand), `backup-restore.md` (Sicherung),
`staging-gateway-adapter.md` (Gateway-Adapter-Integration, Task 14b).

Leitsatz: **Produktion bleibt unangetastet.** Alle Staging-Komponenten laufen in
eigenen Verzeichnissen, eigenen Ports, eigenen Key-Stores und eigenen
Service-Namen.

**Aktueller Stand (Task 15c):** Staging ist eine dauerhaft genutzte Instanz. Das
Staging-Backend (8887) liefert die statische HyoAI-WebUI (v1.9.1, öffentlich —
die frühere Basic-Auth-Sperre wurde entfernt; öffentliche Erreichbarkeit wie die
Produktions-WebUI) plus `/llm`-Weiterleitung aus; das Go-Gateway läuft dauerhaft auf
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
- **8886**: Staging-Adapter (Task 15d.5b, 2026-12-14): bindet ausschließlich an
  die Backend-WireGuard-Adresse `10.78.0.10:8886` (siehe § 9); die frühere
  LAN-Bindung `192.168.0.37:8886` ist aufgelöst, Port im LAN nicht mehr
  erreichbar. Zusätzlich firewall-seitig isoliert (Task 15d.5c, R81): TCP 8886
  ist nur über `aibuddy-backend` von `10.78.0.1` erreichbar (nft-Tabelle
  `aibuddy_isolation`, System-Unit `aibuddy-isolation.service`, siehe § 9.11)

### Flint 2 (Router)
- 22 (dropbear), 53 (dnsmasq), 80/443 (nginx), 8080/8443 (uhttpd)
- **9100**: Staging-Gateway (Task 15a/15b) — Bind `10.77.0.2:9100` (nur über den Uberspace-WireGuard-Tunnel `uberspace` erreichbar), Dienst aktiv, Autostart aktiviert (`/etc/rc.d/S99ai-buddy-gateway`); Upstream `/llm` → `http://10.78.0.10:8886` (Backend-Netz, Task 15d.5b)
- **51821/udp**: Backend-WireGuard-Listener (Task 15d.5b, siehe § 9) — nur für
  den gpu25-Peer freigegeben (Firewall-Regel `Allow-Backend-WG`, Quelle
  `192.168.0.37/32` fixiert); keine WAN-Portfreigabe, für das Internet nicht erreichbar

---

## 3. Verbindliche Zuordnung (Vorschlag des Auftrags — keine Konflikte, unverändert übernommen)

| Komponente | Produktion | Staging | Status |
|---|---|---|---|
| Uberspace HTTP-Backend | bestehend (`ai.kombrink.page → 8888`) | **8887** (`ai-dev.kombrink.page`) | 8887 aktiv seit 2026-12-12 |
| Flint 2 Gateway | nicht vorhanden | **9100** | Staging-Instanz aktiv (Task 15a/15b): `10.77.0.2:9100` (WG-Bind), Dienst läuft, Autostart aktiviert; Upstream `http://10.78.0.10:8886` (Task 15d.5b) |
| KI-VM Inferenz-Adapter | bestehender Proxy (`gpu25:8888`) | **8886** | Aktiv als User-Unit mit Autostart (Lingering): `10.78.0.10:8886`, vertrauenswürdiges Gateway `10.78.0.1`; firewall-seitig isoliert (Task 15d.5b/15d.5c, siehe § 9) |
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
| Staging-Backend (8887) | nur Statusseite hinter Bearer-Gate | statische HyoAI-WebUI (v1.9.1) unter `/` öffentlich (Basic-Auth-Sperre entfernt, wie Produktions-WebUI), Statusseite unter `/_status`, `/llm/*`-Weiterleitung zum Gateway, öffentliche `/healthz` |
| Flint-2-Gateway (9100) | installiert, gestoppt, kein Autostart | dauerhafter procd-Dienst (nobody), Autostart (rc.d K10/S99), Auto-Restart (respawn), dauerhafter Key-Store |
| gpu25-Adapter (8886) | validiert, Prozess beendet | dauerhafte systemd-User-Unit (Restart=always, MemoryMax 512M, TasksMax 64), Autostart (enable + Lingering) |
| Staging-Monitor | — | `staging-monitor.py` (healthz/webui/llm/llm_gate, keine Inferenz; webui-Check erwartet öffentliches 200 + AI-Buddy-Merkmal, R55: origin-sichere Redirects), cron-Watchdog + @reboot |
| HyoAI-Frontend | v1.9.0 | v1.9.1 (Produktion + Staging, gemeinsamer statischer Build, Blue-Green-Swap mit Rollback) |

Zugriffsschutz: WebUI und `/config.json` werden öffentlich ausgeliefert (die
frühere HTTP-Basic-Auth-Sperre wurde entfernt; öffentliche Erreichbarkeit wie die
Produktions-WebUI), die Statusseite `/_status` behält das Bearer-Key-Gate,
`/llm/*` wird zentral am Gateway authentifiziert (keine Schlüssel in statischen
Dateien). `/healthz` bleibt öffentlich.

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

---

## 9. Backend-Netzwerk: verschlüsselte Gateway-Adapter-Strecke (Task 15d.5b, R52)

Seit 2026-12-14 läuft die Strecke Flint-2-Gateway → gpu25-Inferenzadapter
nicht mehr über unverschlüsseltes LAN-HTTP (R52), sondern über ein dediziertes,
dauerhaft erweiterbares **WireGuard-Backend-Netz** (Hub-and-Spoke). Betreiber-
freigabe lag für dieses Netz ausdrücklich vor.

### 9.1 Architektur (Hub-and-Spoke)

```text
Uberspace (diphda)
    |
    | WireGuard "uberspace" (bestehend, unverändert: 10.77.0.0/24)
    |
Flint 2  (Hub)
    |  Go-Gateway (10.77.0.2:9100, unverändert)
    |
    | WireGuard-Backend-Netz "aibuddy_backend" (neu, 10.78.0.0/24, UDP 51821)
    |
    +-- gpu25 (10.78.0.10)          Inference-Adapter (8886) + Gewell (8889, loopback)
    +-- 10.78.0.11 …               zukünftige Backend-VMs (nicht belegt, nicht an Dienste gekoppelt)
```

- Flint 2 ist zentraler Hub; jedes Backend hat ein **eigenes Schlüsselpaar**
  und kennt ausschließlich den Hub (`AllowedIPs` auf die Hub-IP beschränkt).
- **Keine** direkte Kommunikation zwischen Backend-Peers (Firewall-Forward REJECT
  + `/32`-AllowedIPs + kein Forwarding-Eintrag für die Zone).
- Keine zusätzlichen Userspace-Proxys, keine neuen Daemons, keine Anwendungs-
  dependencies (native Kernel-WireGuard auf beiden Seiten).
- Das bestehende Uberspace-WireGuard-Netz (10.77.0.0/24) bleibt unverändert.

### 9.2 Adressplan

| Adresse | Rolle |
|---|---|
| `10.78.0.0/24` | Backend-Netz (kein Überlapp mit 192.168.0.0/24, 192.168.8.0/24, 10.77.0.0/24) |
| `10.78.0.1`   | Flint 2 (Hub/Gateway) |
| `10.78.0.10`  | gpu25 (erster Backend-Peer: Adapter 8886) |
| `10.78.0.11+` | reserviert für künftige Backends — **nicht** an Dienste koppeln, solange die VM nicht existiert |

Adressierung koppelt an **Backend-VMs**, nicht an einzelne Dienste: mehrere
Dienste auf derselben VM nutzen dieselbe Backend-IP mit unterschiedlichen Ports.
Keine Default-Route über das Backend-Netz (beide Seiten: nur `AllowedIPs`-Routen
bzw. verbundene Subnetzrouten).

### 9.3 Beispielkonfigurationen (bereinigt — keine echten Schlüssel/Secrets)

**Flint 2 (UCI, `/etc/config/network` + `/etc/config/firewall`):**

```text
# /etc/config/network — eigenes Interface, eigener Schluessel, eigener Port
config interface 'aibuddy_backend'
        option proto 'wireguard'
        option private_key '<HUB-PRIVATE-KEY — nur auf dem Router, 0600>'
        option addresses '10.78.0.1/24'
        option mtu '1420'
        option listen_port '51821'

config wireguard_aibuddy_backend
        option public_key '<PEER-PUBLIC-KEY>'
        option allowed_ips '10.78.0.10/32'
        option route_allowed_ips '1'
        # kein endpoint_host/endpoint_port: der Hub lernt den Peer-Endpoint
        # beim ersten Handshake; kein persistent_keepalive (kein NAT noetig)

# /etc/config/firewall — eigene Zone, Default-Deny
config zone
        option name 'aibuddy'
        option network 'aibuddy_backend'
        option input 'REJECT'
        option output 'ACCEPT'
        option forward 'REJECT'
        option masq '0'

# Nur die benoetigten Verbindungen erlauben:
config rule
        option name 'Allow-Backend-WG'
        option src 'wan'
        option proto 'udp'
        option src_ip '192.168.0.37'      # genau der erste Peer, /32-fixiert
        option dest_port '51821'
        option target 'ACCEPT'

config rule
        option name 'Allow-Backend-ICMP'  # Diagnose-Ping in die Zone (kein Admin-Dienst)
        option src 'aibuddy'
        option proto 'icmp'
        option src_ip '10.78.0.0/24'
        option target 'ACCEPT'
```

Hinweise: fw3-Zonennamen dürfen höchstens 11 Zeichen haben (`aibuddy`, nicht
`aibuddy_backend`); die UCI-Sektion darf länger heißen. Es gibt **keine**
Portfreigabe (Redirect) für 51821 und **kein** Masquerading im Backend-Netz.

**Backend-VM (gpu25, `/etc/wireguard/aibuddy-backend.conf`, 0600 root):**

```ini
# AI-Buddy backend WireGuard peer. Hub: Flint 2 (10.78.0.1).
# No default route: AllowedIPs is limited to the hub address only.
[Interface]
PrivateKey = <VM-PRIVATE-KEY — nur lokal erzeugt, 0600>
Address = 10.78.0.10/24

[Peer]
PublicKey = <HUB-PUBLIC-KEY>
Endpoint = 192.168.0.76:51821
AllowedIPs = 10.78.0.1/32
```

Aktivierung: `wg-quick up aibuddy-backend` + `systemctl enable
wg-quick@aibuddy-backend` (Boot-Autostart). Die physische LAN-Adresse und die
Default-Route der VM bleiben unverändert (ens18).

### 9.4 Firewall- und Vertrauensmodell

- **Zone `aibuddy` (Flint 2):** input REJECT (keine Router-Admin-Dienste über
  das Backend-Netz; SSH/HTTP/HTTPS von Peers verifiziert blockiert), output
  ACCEPT (der Hub initiiert die Gateway→Adapter-Verbindungen), forward REJECT
  (kein Forwarding zwischen Peers und in andere Zonen), kein Masquerade.
- **Peer-Isolation** (Drei-Fach-Schutz): (1) Forward REJECT in der Zone,
  (2) `AllowedIPs` jedes Peers auf /32 (der Hub routet nur zur Ziel-IP),
  (3) kein Forwarding-Eintrag für die Zone — zusätzlich kann ein Peer über
  seine auf die Hub-IP beschränkten `AllowedIPs` andere Peers nicht adressieren.
- **Uberspace-Peers** erreichen die KI-Backends **nicht** unter Umgehung des
  Go-Gateways: Forward aus der `uberspace`-Zone ist DROP, es gibt keinen
  Forwarding-Eintrag uberspace→aibuddy, und auf Uberspace-Seite existiert
  keine Route zu `10.78.0.0/24` (verifiziert: nicht erreichbar ohne Gateway).
- **Kein WAN-Zugang:** keine Portfreigabe für 51821; die Eingangs-Regel `Allow-Backend-
  WG` ist auf die Quell-IP des ersten Peers fixiert; WAN-Input bleibt DROP.
- **Vertrauensgrenze App-Ebene unverändert:** Gateway-Secret (R45) +
  Principal/Privileges bleiben verpflichtend — das Backend-Netz ist eine
  zusätzliche Schicht (Transportverschlüsselung + echte Peer-Identität statt
  masqueradeter LAN-IP), ersetzt aber keine App-Authentifizierung.
- **gpu25-Host-Firewall:** bewusst **nicht** aktiviert (ufw bleibt inaktiv —
  keine pauschale Aktivierung, die bestehende Dienste beeinträchtigen könnte);
  Isolation entsteht über die Zone auf Flint 2 + Binden des Adapters nur an die
  Backend-IP.

### 9.5 Boot- und Service-Abhängigkeiten

- **Flint 2:** Interface + Zone + Rules sind UCI-persistent (netifd/fw3
  aktivieren sie beim Boot automatisch, wie alle anderen Interfaces).
- **gpu25:** `wg-quick@aibuddy-backend` ist als System-Dienst enabled
  (multi-user.target).
- **Adapter (User-Unit):** kann nicht nach der System-Unit `wg-quick@…`
  ordnen; stattdessen wartet eine befristete `ExecStartPre`-Bedingung (max.
  30 s) auf die Backend-IP. Fehlt sie, **verweigert** der Adapter den Start —
  ein ungeschützter Start auf einer anderen Adresse ist ausgeschlossen
  (`Restart=always` versucht es alle 5 s erneut, bis die IP da ist).
- **Gateway:** nutzt ausschließlich die konfigurierte Backend-IP; ist die VM
  nicht verfügbar, schlägt der Backend-Zugriff kontrolliert fehl (Upstream-
  Fehler an den Client) — **kein** automatischer Rückfall auf unverschlüsselte
  LAN-Verbindungen (nur ein Upstream konfiguriert, keine Fallback-Route).
- **WoL/VM-Lebenszyklus:** kompatibel — wenn die VM offline ist, ist der Tunnel
  down (kontrollierter Fehler); beim Boot startet `wg-quick@` automatisch und
  der Adapter wartet auf die IP. Die WoL-Infrastruktur selbst wurde nicht
  verändert.

### 9.6 Weiteren Backend-Peer hinzufügen

1. Auf der neuen VM: eigenes Schlüsselpaar erzeugen
   (`wg genkey` / `wg pubkey`), `PrivateKey` in `0600`-Datei, `Address =
   10.78.0.<n>/24` (freie Adresse aus 9.2), `[Peer]` = Hub-Public-Key,
   `Endpoint = 192.168.0.76:51821`, `AllowedIPs = 10.78.0.1/32`.
2. `wg-quick up <interface>` + `systemctl enable wg-quick@<interface>`.
3. Auf Flint 2: neuen `wireguard_aibuddy_backend`-Peer-Sektor mit
   `public_key` + `allowed_ips '10.78.0.<n>/32'` + `route_allowed_ips '1'`
   anlegen, `uci commit`, `ifup aibuddy_backend` (bzw. `service network
   reload`).
4. Falls der Peer **vom WAN aus** initiiert (nicht der Fall im Heim-LAN):
   zusätzliche `Allow-Backend-WG`-Regel mit dessen Quell-IP — sonst entfällt
   dieser Schritt (der Hub initiiert Verbindungen zum Peer über den bekannten
   Endpoint).
5. Verifikation: `wg show aibuddy_backend` (Handshake), Ping, Dienst-Test.

### 9.7 Backend-Peer entfernen

1. Auf Flint 2: Peer-Sektor löschen (`uci delete network.<iface>_peer_<n>`),
   `uci commit`, `service network reload` — der Hub sendet dann nichts mehr an
   den Peer; bestehende Flows laufen aus.
2. Firewall-Regel `Allow-Backend-WG` bei Bedarf auf die verbleibenden Peers
   begrenzen (aktuell: gpu25 `/32`).
3. Auf der VM: `wg-quick down` + `systemctl disable wg-quick@<interface>`,
   `/etc/wireguard/<interface>.conf` entfernen (Schlüssel vernichten oder
   sicher archivieren).
4. IP aus dem Adressplan frei geben (9.2 aktualisieren).

### 9.8 Schlüsselrotation

1. Neues Schlüsselpaar auf der VM erzeugen (9.6 Schritt 1).
2. Flint 2: `public_key` des Peer-Sektors durch den neuen Public Key ersetzen,
   `uci commit`, `service network reload`.
3. VM: neue `PrivateKey` in die `0600`-Conf schreiben, `wg-quick down/up`.
4. Hub-Keys rotieren (seltener): neuen Private Key auf Flint 2 erzeugen, UCI
   `private_key` ersetzen, `ifdown/ifup aibuddy_backend`, **danach auf allen
   Peers** den neuen Hub-Public Key eintragen und `wg-quick down/up`.
5. Verifikation: Handshake auf beiden Seiten, Funktionstest des Diensts.
   Private Schlüssel verlassen nie ihren Host und landen nie im Repo.

### 9.9 Diagnose und Rollback

**Diagnose:**
- `wg show aibuddy_backend` (Flint 2) / `sudo wg show aibuddy-backend` (gpu25):
  `latest handshake` muss frisch sein, `transfer` muss steigen.
- Ping: Hub→Peer und Peer→Hub (ICMP ist für die Zone freigegeben).
- Adapter: `journalctl --user -u ai-buddy-adapter.service` (Start-Weigerung bei
  fehlender WG-IP steht im Journal), `ss -tlnp | grep 8886` (nur 10.78.0.10).
- Kette: `curl` gegen `https://ai-dev.kombrink.page/llm/...` mit Staging-Key.

**Rollback (nur Staging; Produktion bleibt unberührt):**
1. Gateway-Upstream zurückstellen: `sed -i
   "s|http://10.78.0.10:8886|http://192.168.0.37:8886|"
   /etc/ai-buddy-gateway/config.json` (oder Backup
   `/root/backups-aibuddy-20261214/gateway-config.json.pre-r52` zurückspielen),
   `service ai-buddy-gateway restart`.
2. Adapter-Unit zurückstellen: Backup
   `~/.config/systemd/user/ai-buddy-adapter.service.pre-r52-20261214`
   (Bind `192.168.0.37:8886`, `--trusted-gateway 192.168.0.76`, ohne
   ExecStartPre-Gate) restoring, `systemctl --user daemon-reload`, Restart.
3. Betroffene Staging-Dienste kontrolliert neu starten (Gateway + Adapter).
4. Neues Backend-Interface und ausschließlich dessen zusätzliche Firewall-
   Regeln deaktivieren: `ifdown aibuddy_backend`, Zonen-/Regel-Sektionen
   entfernen (`uci delete`), `uci commit`, Firewall-Reload. **Kein**
   Zurückspielen globaler Netzwerk-/Firewall-Konfigurationen.
5. Produktion und Staging erneut überprüfen (Monitor + Smoke-Chat).

### 9.10 Verifikation (Task 15d.5b, 2026-12-14)

- Handshake beidseitig, bidirektionale Erreichbarkeit (Ping 0 % Loss),
  korrekte Routingtabellen, **keine** Default-Route über das Backend-Netz.
- Zugriffsschutz: ohne Secret → 401 `gateway secret missing`; falsches Secret →
  401 `gateway secret invalid`; gültiges Secret + Principal + Privilege → 200.
- `192.168.0.37:8886` nicht mehr erreichbar (LAN/WLAN-Client verifiziert);
  Uberspace ohne Gateway nicht erreichbar; Router-Admin-Dienste (22/80/443)
  für Peers blockiert; Peer-Isolation regelbasiert bestätigt.
- Bestehender Uberspace-Tunnel und alle SSH-/Management-Verbindungen intakt;
  Produktionsmonitor durchgehend ok.
- Staging-E2E über die öffentliche Kette: WebUI (authentifiziert 200),
  /models, /props (n_ctx 105216), Chat, SSE, dynamisches KV-Budget
  (`x-adapter-max-tokens` injiziert), parallele Requests, Cancellation
  (Adapter loggt `client cancelled`, Folge-Request 200).
- Performance: RTT Hub↔Peer ≈ 8–10 ms (0 % Loss), 50 MiB TCP-Test ≈ 71 Mbit/s
  (Setup: temporärer Test-Listener auf einer nicht-öffentlichen Adresse,
  Übertragung über das Backend-Netz; die Engstelle wurde nicht isoliert — ob
  Listener, WG-Verschlüsselung oder Pfad begrenzt, ist offen), Router-CPU-Last
  0.00, realer SSE-Chat ohne messbare Zusatzlatenz. Keine MTU/TCP-
  Optimierungen nötig (kein Messbefund dafür).

**R52 ist damit als behoben dokumentiert** (verschlüsselte Strecke +
Ausschluss des direkten LAN-Zugriffs verifiziert); der Backlog-Eintrag in
`docs/backlog/staging-followups.md` § 2 ist entsprechend aktualisiert.

### 9.11 Interface-Isolation des Adapters (Task 15d.5c, R81, 2026-12-14)

Die Bind-Adresse allein (10.78.0.10) garantiert nicht, dass Pakete
ausschließlich über das Backend-Interface angenommen werden. TCP 8886 ist
deshalb zusätzlich firewall-seitig isoliert (Defense in Depth; das
Gateway-Secret und die Quell-IP-Prüfung bleiben weiterhin wirksam).

**Umsetzung (minimal, gezielt, kein globales Default-Deny):**

- nftables-Tabelle `inet aibuddy_isolation` (`/etc/aibuddy-isolation.nft`),
  Hook `input` mit Priorität `filter - 10`, drei Regeln:
  1. `iifname "lo" accept` — lokale Health-Checks und Administration auf
     gpu25 bleiben möglich (Loopback ist inhärent vertrauenswürdig);
  2. `tcp dport 8886 iifname != "aibuddy-backend" drop` — Pakete auf 8886,
     die über ein anderes Interface (z. B. ens18) eintreffen, werden verworfen;
  3. `tcp dport 8886 ip saddr != 10.78.0.1 drop` — über das Backend-Interface
     ist nur das Gateway-Hub erlaubt.
  Alle anderen Ports und Dienste bleiben unberührt; das Ruleset enthält
  sonst keine Einträge (gpu25 hatte vorher keine aktive Host-Firewall, ufw
  bleibt inactive).
- System-Unit `aibuddy-isolation.service` (oneshot, `RemainAfterExit=yes`),
  angewendet über `/usr/local/sbin/aibuddy-isolation-apply` (idempotent —
  ausschließlich die dedizierte Tabelle wird neu erstellt). **Boot-Persistenz:**
  enabled (Symlink `multi-user.target.wants`); nur konfigurationsgeprüft
  (kein Reboot, wie beauftragt). WoL bleibt kompatibel (UDP-Broadcast, kein
  TCP-8886-Traffic).
- **Fail-Closed-Startgate:** Die Unit legt nach erfolgreicher Regel-Aktivierung
  den Marker `/run/aibuddy-isolation.active` an. Das `ExecStartPre` des
  Adapters (User-Unit — kann das nft-Ruleset ohne root nicht lesen) wartet
  bis zu 30 s auf die exakte Adresse `10.78.0.10/24` UND den Marker; fehlt
  einer der beiden Werte, startet der Adapter nicht (kein schutzloser Start),
  `Restart=always` versucht es erneut. Live verifiziert: mit gestoppter
  Isolation-Unit (Marker entfernt) scheitert der Startversuch nach ~31 s,
  Listener-Zahl auf 8886 = 0; nach Wiederherstellung active + healthz 200.

**Zugriffsschutz-Tests (2026-12-14):**

- Gateway-Pfad (Flint 2 → 10.78.0.10:8886 über `aibuddy-backend`): gültiges
  Secret → 200; ohne Header → 401 `gateway secret missing`; falsches Secret →
  401 — die Prüfungen auf Applikationsebene sind unverändert.
- Öffentliche Kette (diphda → ai-dev.kombrink.page): ohne Key → 401, mit Key
  → 200; Staging-Monitor 5/5 ok, Produktions-Monitor 3/3 ok.
- Direkter physischer Zugriff: `192.168.0.37:8886` bleibt unerreichbar
  (Bindung und Firewall). Der direkte Zugriff auf die WG-Zieladresse über ein
  nicht-Backend-Interface ist mit einem kontrollierten Test bewiesen
  (Netzwerk-Namespace mit expliziter Route nach 10.78.0.10, tcpdump am
  veth-Interface: drei SYNs treffen ein, null SYN-ACKs — Verlust im
  Input-Pfad; alle Testressourcen danach vollständig entfernt).
- Intranet-Testendpunkte vor/nach identisch (von Latitude 192.168.8.217):
  22 (SSH) offen, 8888 (Produktionsproxy) 200, 8890 (strata) 200,
  5092 (parakeet) 404, 8777 (assetfurnace) 401 — nichts neu exponiert,
  nichts geschlossen.

**Rollback (gezielt):** `systemctl disable --now aibuddy-isolation.service`
entfernt Tabelle und Marker (`ExecStop` der Unit; andere Regeln bleiben
unberührt — es gibt keine). Da der Adapter ohne Marker nicht (neu) startet,
läuft er nach einem Rule-Entfernen nur noch weiter, wenn er bereits aktiv
war; für einen vollständigen Stopp zusätzlich
`systemctl --user stop ai-buddy-adapter.service`. Dateien:
`/etc/aibuddy-isolation.nft`, `/usr/local/sbin/aibuddy-isolation-apply`,
`/etc/systemd/system/aibuddy-isolation.service` (alle entfernbar).

### 9.12 Schlüsselrotation des Uberspace-Tunnels (Task 15d.5c, R80b, 2026-12-14)

Der private Schlüssel der bestehenden Uberspace-WireGuard-Schnittstelle auf
Flint 2 war bei einer Bestandsaufnahme in einer Tool-Ausgabe durchgesickert
(der Schlüssel gilt damit als kompromittiert) und wurde rotiert. Der private
Schlüssel des Backend-Netzes war bereits in Task 15d.5b rotiert und wurde
hier nicht erneut angefasst.

- **Vorgehen:** neues Schlüsselpaar host-lokal auf Flint 2 erzeugt; der neue
  öffentliche Schlüssel wurde in der `[Peer]`-Sektion von diphdas
  `wireproxy.conf` ersetzt; Aktivierung in einem engem Fenster
  (`ifdown`/`ifup uberspace` auf Flint 2, danach manueller wireproxy-Neustart
  auf diphda — wireproxy hat keinen Watchdog). Adresse, MTU, Routing,
  Port-Mapping (45600) und Keepalive blieben unverändert; das Backend-Netz
  und der Produktions-autossh-Tunnel wurden nicht angefasst.
- **Verifikation:** neuer Handshake beidseitig, Transfer fließt,
  Staging-Kette vollständig funktionsfähig (Monitor 5/5), Backend-Netz und
  Produktion unverändert, SSH/Management intakt.
- **Unterbrechung:** die Staging-Transport-Schicht war rund 45 Sekunden
  unterbrochen (21:23:52–21:24:36 UTC+1); das war für die Rotation
  freigegeben und akzeptabel.
- **Alte Schlüssel:** der kompromittierte alte private Schlüssel ist aus allen
  aktiven Konfigurationen entfernt; das Rotations-Backup (inklusive der
  redundanten Kopie des neuen privaten Schlüssels) wurde am Ende des Auftrags
  gelöscht, und auch der ältere Netzwerk-Backup-Abzug aus Task 15d.5b trägt
  den alten Schlüssel nicht mehr (Wert durch `REDACTED-COMPROMISED` ersetzt).
  Der alte öffentliche Schlüssel (`aF0Xk8A5…`) ist kein gültiger Peer mehr;
  der neue öffentliche Schlüssel steht nur in den Konfigurationen beider
  Seiten (hier nicht abgedruckt — prüfbar per `wg show` auf Flint 2 bzw.
  diphdas `wireproxy.conf`).

## 10. Übergangsarchitektur und geplante Härtung nach der Produktionsmigration (Task 16b — Planung, nicht implementiert)

**Aktueller Zustand (Übergangsarchitektur):** Der neue Produktionspfad läuft
bereits vollständig über das Go-Gateway und das verschlüsselte Backend-Netz
(10.78.0.0/24) mit der Interface-Isolation für Port 8886 (R81, § 9.11).
Bestehender administrativer Intranet-Testzugriff auf gpu25 (SSH, 8888, 8890,
5092, 8777) wird bewusst beibehalten, bis die Migration abgeschlossen ist;
der alte Produktionsproxy (gpu25:8888 über autossh/diphda) bleibt unverändert.

**Geplante Maßnahmen für Task 16b (nach erfolgreichem Produktions-Switch) —
hier nur dokumentiert, in Task 15d.5c nicht umgesetzt:**

1. Alten Produktionsproxy und nicht mehr benötigte Tunnel (autossh) entfernen,
   sobald der Produktionspfad vollständig über Gateway + Backend-Netz läuft.
2. Direkte Produktions-Inferenz-Endpunkte inventarisieren und schließen;
   Produktions-Inferenz-Engines auf Loopback oder explizit benötigte
   geschützte Interfaces binden.
3. Für administrativen Zugriff SSH-Port-Forwarding bevorzugen (keine
   dauerhaft lauschenden LAN-Listener für Administration).
4. Restriktive Produktions-Firewall aufsetzen (Muster der gezielten Regeln
   aus § 9.11 als Vorlage; ein globales Default-Deny nur bei expliziter
   Entscheidung).
5. Entwicklungszugriff auf eine separate Dev-Maschine/VM verlegen.

Die finale Produktionshärtung muss abgeschlossen sein, bevor AI-Buddy für
externe Nutzer geöffnet wird. Nicht Bestandteil von Task 15d.5c: kein
Produktions-Switch, keine Änderungen am Produktionsproxy, autossh-Tunnel,
gewell/strata-Konfigurationen, Proxmox oder WoL-Infrastruktur.

## 11. Task 15e.2: STT-Integration für Staging (2026-12-15)

Task 15e.2 aktiviert Speech-to-Text in der Staging-WebUI
(`https://ai-dev.kombrink.page`) durch Wiederverwendung der bestehenden
Parakeet-Installation auf gpu25 über das Go-Gateway und das Backend-Netz.
Die Produktion bleibt unverändert. Alle Arbeiten auf dem Develop-Zweig
(Referenz-Commit `1f6e48f`).

### 11.1 Architektur und Request-Kette

Die Staging-STT-Kette: HyoAI-Browser → ai-dev.kombrink.page → Uberspace-Edge
→ serve-staging.py (diphda) → WireProxy-Tunnel (18889) → Go-Gateway
(Flint 2, 10.77.0.2:9100) → Backend-Netz (WireGuard, 10.78.0.0/24) →
Parakeet (gpu25, 10.78.0.10:5092).

- **Go-Gateway /asr-Route:** prefix `/asr`, upstream `http://10.78.0.10:5092`,
  strip_prefix true, required_privilege `service.asr`, resource_pool
  `stt-staging`, max_body_bytes 16 MiB, upload_timeout_seconds 30,
  response_header_timeout_seconds 120. Bewusst OHNE upstream_secret_file,
  da Parakeet unauthentifiziert ist (Absicherung über die Firewall-Isolation).
- **stt-staging-Resource-Pool:** max_concurrent 1 (dediziert, begrenzte
  Queue), requests_per_minute 30, burst 2, max_queue_size 2, max_wait_seconds 30.
- **service.asr-Privilege:** zum Profil `llm-user` hinzugefügt; nur der
  Test-Key `staging-llm` nutzt dieses Profil, `staging-bare` bleibt unverändert.
- **gpu25 Parakeet-Isolation:** TCP 5092 isoliert analog R81 (Port 8886) —
  nur über das Backend-Netz von 10.78.0.1 plus Loopback erreichbar; Loopback
  erhält den Produktionsproxy-Zugriff. Keine zweite Parakeet-Instanz, kein
  neues WireGuard-Link.

### 11.2 serve-staging.py Mic-Wiring

- `serve-staging.py` erhielt Mic-Wiring: `/asr/*`-Weiterleitung (über
  `_proxy_gateway`, umbenannt von `_proxy_llm`) + `/mic/*`-Auslieferung
  (mic.js + strings.de.json) + Script-Tag-Injection in die WebUI.
- Mic-Aktivierung über die Existenz von mic.js im Mic-Verzeichnis
  (`~/ai-buddy-staging/mic`) statt über ein CLI-Flag, weil der diphda-Cron-
  Watchdog serve-staging.py nur mit `--llm-upstream` neu startet.
  (Task 15f.4/R100: die `/asr/*`-Weiterleitung ist seitdem bedingungslos;
  mic.js steuert nur die Mic-UI-Injektion und die `/mic/*`-Asset-Auslieferung
  — siehe Abschnitt 15.4.)
- mic.js + strings.de.json aus dem Repo (`proxy/mic/`) nach diphda deployt.

### 11.3 Tests (alle bestanden)

- **Parakeet direkt + öffentliche Route:** dieselbe deutsche Aufnahme
  (10.5 s) wurde akkurat transkribiert; direkt 0.25 s (~42x Realtime-Faktor),
  öffentliche Route 0.98 s (~10.8x), Transport-Overhead ~0.73 s.
- **Zwei parallele STT:** Pool-Serialisierung verifiziert (max_concurrent 1;
  einer lief ~0.9 s, der andere wartete und lief danach).
- **STT parallel zu LLM:** beide erfolgreich; Decode-Impact ~0.09 s (gering,
  STT auf CPU/Parakeet, LLM auf GPU/gewell).
- **Key-Handling:** Key fehlt/ungültig 401, Basic-Auth-alone 401 (kein
  API-Zugriff), gültiger Key ohne service.asr 403.
- **Monitore:** beide vollständig grün (staging 4 Checks, prod 3 Checks).

## 12. Task 15f.1: Backend-Isolation-Härtung und reproduzierbares Deployment (2026-12-15)

### 12.1 Versionierte Firewall-Artefakte (R83/R95)

Die in Task 15d.5c (R81) eingeführte und in Task 15e.2 um den STT-Port
(TCP 5092) erweiterte Isolation existierte nur als Live-Artefakt auf gpu25.
Seit diesem Task sind die Artefakte unter `adapter/deploy/isolation/`
versioniert:

- `aibuddy-isolation.nft` — Ruleset (Regeln inhaltsgleich zum Live-Stand):
  Tabelle `inet aibuddy_isolation`, Chain `input` (Priorität `filter - 10`,
  Policy `accept`), Loopback-Akzept als erste Regel, danach je zwei Drop-
  Regeln für TCP 8886 und 5092 (alles außer `aibuddy-backend` von `10.78.0.1`
  wird verworfen). Die Regeln sind inet-Familie, damit IPv6-Pfade zu den
  geschützten Ports ebenfalls verworfen werden.
- `aibuddy-isolation-apply` — gehärtetes Apply-Skript (siehe 12.2).
- `aibuddy-isolation.service` — gehärtete System-Unit (siehe 12.2).
- `README.md` — Install-, Update- und Rollback-Verfahren.

Das Repository ist damit die einzige Quelle; die Live-Dateien auf gpu25
wurden daraus installiert (md5-identisch verifiziert). Keine globalen
Firewall-Regeln ersetzt, keine fremden Tabellen verändert, keine Änderungen
an WireGuard-Topologie oder Schlüsseln.

### 12.2 Gehärtete Isolation (R84)

Das bisherige Apply-Skript entfernte und erzeugte die Tabelle in zwei
getrennten Schritten — mit einem kurzzeitigen Fenster, in dem die Ports
8886/5092 ungeschützt waren — und die Unit setzte den Marker bedingungslos;
ein fehlgeschlagener Reload konnte einen veralteten Marker hinterlassen.
Härtung:

- Das Apply-Skript entfernt den Marker VOR jeder Regeländerung (kein
  veralteter Marker überlebt eine fehlgeschlagene Installation).
- Die Regeln werden als EINE atomare nft-Transaktion installiert:
  `delete table` und die Table-Definition werden in einer temporären Datei
  zusammengeführt und mit einem einzigen `nft -f`-Aufruf angewendet — keine
  kurzzeitige Freigabe beim regulären Reload.
- Nach der Installation verifiziert das Skript die aktiven Regeln gegen die
  fünf erwarteten Regel-Signaturen; der Marker wird erst nach der
  Verifikation gesetzt.
- Bei Fehler endet das Skript mit Exit-Code ungleich Null; die Unit schlägt
  fehl, der Marker fehlt, und das Adapter-Startgate bleibt Fail-Closed.
- Das `ExecStartPost` der Unit prüft den Marker nach (kein bedingungsloses
  `touch` mehr).

**Verbleibende Grenze (explizit):** Ein manuelles Entfernen der Tabelle bei
aktiver Unit (`nft delete table inet aibuddy_isolation`) wird nicht erkannt
— es gibt bewusst keinen Polling-Daemon. Der Fail-Closed-Schutz deckt
Installations- und Service-Lifecycle-Fehler ab; nach manuellem Entfernen
stellt erneutes Anwenden der Unit die Regeln wieder her. Die Marker-Datei ist
ein Lifecycle-Signal, kein nachträglicher Beweis für einen aktiven Ruleset.

### 12.3 Exakte IP-Prüfung im Adapter-Gate (R85)

Das `ExecStartPre`-Gate der Adapter-Unit verwendete einen Substring-Grep
(`grep -q "10.78.0.10/24"`); seit diesem Task nutzt es den exakten awk-
Feldvergleich (`ip -4 -o addr show dev aibuddy-backend | awk '$4 ==
"10.78.0.10/24" { found=1 } END { exit !found }'`). Pre-Fix-Beweis: das
alte Gate ließ `110.78.0.10/24` als Substring-Fehlalarm durch, das neue
Gate verweigert es. Die begrenzte 30-s-Wartezeit, die Marker-Prüfung und
das Restart-Verhalten bleiben unverändert. systemd parst die verschachtelten
Quotes korrekt (verifiziert per `systemctl --user show`).

### 12.4 Gateway-Konfigurationsbeispiel (R96)

`gateway/deploy/staging/gateway-config.example.json` wurde um die tatsächlich
verwendete `/asr`-Route (Upstream `http://10.78.0.10:5092`,
`strip_prefix: true`, `required_privilege: service.asr`, Pool `stt-staging`,
`max_body_bytes` 16 MiB, Upload-Timeout 30 s, Response-Header-Timeout 120 s)
und den `stt-staging`-Pool (30 rpm, Burst 2, max_concurrent 1, Queue 2, Wait
30 s) ergänzt — passend zur Live-Konfiguration auf Flint 2. Die Feldnamen
wurden gegen `gateway/config.go` verifiziert. Die `/llm`-Route und der
`llm-staging`-Pool bleiben unverändert (Beobachtung: der `/llm`-Upstream im
Beispiel ist weiterhin der historische `192.168.0.37:8886`, live ist
`10.78.0.10:8886` — im Auftrag explizit nicht geändert). Keine API-Keys,
Digests oder Secrets übernommen.

### 12.5 Tests

- Isolierte Suite `scripts/test_isolation_deploy.py` (29 Tests, grün):
  strukturelle Gültigkeit der Rules-Datei (Loopback-Akzept zuerst, nur
  8886/5092 gefiltert, kein Default-Deny, keine fremden Tabellen),
  idempotente Installation über einen nft-Shim, atomare Einzeln-Transaktion
  (delete+create in einer Datei), keine veralteten Marker bei
  Installations-/Verifikationsfehler, Temp-Datei-Cleanup, exaktes IP-Gate
  mit positiven und negativen Fällen, Unit-Lifecycle-Semantik, Gateway-
  Beispiel (Werte, Schema-Feldnamen, keine Secrets). Destruktive Szenarien
  wurden ausschließlich über Shim/Netzwerk-Namespace simuliert, nie an der
  Live-Tabelle.
- `nft -c -f`-Syntaxprüfung der Rules-Datei auf gpu25 (nur Check-Modus,
  temporärer Tabellenname): bestanden.
- Live-Smoke-Tests (alle bestanden): Adapter-Healthz lokal 200; Parakeet
  über 127.0.0.1 und 10.78.0.10 je 200; Adapter und Parakeet über das
  Backend-Netz von Flint 2 je 200; direkter WLAN-Zugriff auf 8886/5092
  verworfen (LAN-Pfad dieselbe Regelklasse, in Task 15e.2 empirisch
  gezeigt); IPv6-Isolation empirisch per Netzwerk-Namespace-Nachweis
  (Port 22 unfiltered verbindet sich mit SSH-Banner, SYNs auf 8886/5092
  treffen ein aber bleiben unbeantwortet = Drop); öffentliche Staging-LLM-
  und STT-API mit gültigem Key 200 (Transkription akkurat); fehlende und
  ungültige Keys 401; Produktion unverändert (200, Monitor ok); beide
  Monitore vollständig grün.

### 12.6 Vorgenommene Live-Änderungen

Es wurden nur unmittelbar notwendige Datei-Installationen durchgeführt, KEINE
Dienst-Neustarts (der Live-Zustand war bereits korrekt):

- gpu25: `/etc/aibuddy-isolation.nft`, `/usr/local/sbin/aibuddy-isolation-apply`
  (0755) und `/etc/systemd/system/aibuddy-isolation.service` aus dem
  Repository installiert (md5-identisch); `daemon-reload`; die
  Isolation-Service bleibt aktiv — das gehärtete Skript/die Unit wirkt bei
  der nächsten Aktivierung.
- gpu25: User-Unit `ai-buddy-adapter.service` aktualisiert plus
  `daemon-reload --user`; der Adapter läuft ununterbrochen weiter — das neue
  Gate wirkt beim nächsten Start.
- Backups: `/root/backups-aibuddy-20261215/*pre-15f1*` (Isolation-Artefakte,
  Verzeichnis 0700, Dateien 0600) und
  `~/.config/systemd/user/ai-buddy-adapter.service.pre-15f1`.
- Flint 2 und diphda: unverändert (die Live-Gateway-Konfiguration enthielt
  die /asr-Route bereits; die Beispieldatei existiert nur im Repository).

Rollback: die Artefakte aus dem Backup-Verzeichnis wiederherstellen und die
Isolation-Unit neu starten; die Adapter-Unit aus der `.pre-15f1`-Sicherung
wiederherstellen und per `daemon-reload --user` übernehmen.

## 13. Task 15f.1a: Firewall-Lifecycle-Korrektur (R101–R104) (2026-12-15)

### 13.1 Befunde und Korrekturen

**R101 — Atomare Firewall-Updates:** Das Apply-Skript aus Task 15f.1
arbeitete atomar, aber `ExecStop` der Unit löschte die Tabelle bei
`systemctl restart` VOR dem Apply — ein ungeschütztes Zeitfenster blieb.
Korrektur: `ExecStop` entfernt nur den Marker `/run/aibuddy-isolation.active`,
die Schutzregeln bleiben bei Stop und Restart aktiv; explizites
`ExecReload=/usr/local/sbin/aibuddy-isolation-apply` für das atomare Apply;
ein fehlgeschlagener Reload erhält die vorher gültigen Regeln (die nft-
Transaktion ist all-or-nothing) und lässt den Marker fehlen (Fail-Closed-
Signal). Bewusstes Entfernen der Isolation ist nur als separater
administrativer Schritt dokumentiert (`systemctl disable --now` +
explizites `nft delete table inet aibuddy_isolation`), nie als Teil des
Unit-Lebenszyklus.

**R102 — Regelverifikation:** Die bisherige grep-basierte Prüfung von fünf
Regel-Signaturen war kein vollständiger Nachweis. Die Verifikation prüft
jetzt: Tabelle und Base-Chain (das List-Kommando selbst schlägt fehl, wenn
sie fehlen oder umbenannt wurden), die exakte Chain-Zeile
(`type filter hook input priority filter - 10; policy accept;` — Typ, Hook,
Priorität und Policy), sowie die exakte Regelreihenfolge, -anzahl und das
Fehlen zusätzlicher Regeln, die die Isolation aushebeln könnten (Strengvergleich
der normalisierten Regelliste). Nur vorhandene nftables-Ausgabemöglichkeiten
(sh+awk+grep), keine neue Dependency.

**R103 — Gateway-Konfigurationsbeispiel:** Der veraltete LLM-Upstream
`192.168.0.37:8886` (vor R52) wurde auf den verifizierten Live-Wert
`10.78.0.10:8886` korrigiert. Die laufende Gateway-Konfiguration auf
Flint 2 wurde nicht geändert.

**R104 — Boot-Reihenfolge:** Die Kombination `After=network-pre.target` +
`Wants=network-pre.target` gab keine Reihenfolge-Garantie gegenüber den
geschützten Diensten (Parakeet und Adapter laufen unter `user@1000.service`,
das bei Boot unabhängig in die Transaktion einsteigt). Ersetzt durch
`Before=user@1000.service` — die Isolation ist jetzt explizit vor dem User-
Manager geordnet, der beide geschützten Services hostet.
`WantedBy=multi-user.target` bleibt (bewährte Boot-Aktivierung). Empirische
Boot-Timing-Messung (Task 15f.1a): die Regeln waren ~1.5 s nach Boot aktiv,
vor jedem geschützten Port-Binder; die Reihenfolge ist jetzt deterministisch
statt timing-basiert. Es wird keine weitergehende Garantie behauptet: ein
manuelles `nft delete table` bei aktiver Unit wird weiterhin nicht erkannt
(kein Polling-Daemon by design). Für die Parakeet-Instanz (gemeinsame
Produktionsnutzung) waren keine Änderungen oder Neustarts erforderlich.

### 13.2 Tests

`scripts/test_isolation_deploy.py` wurde gezielt erweitert (42 Tests, grün):

- **Lifecycle-Semantik (R101):** die echten ExecStop/ExecReload-Skripte aus
  der Unit extrahiert und gegen einen zustandsbehafteten nft-Shim ausgeführt,
  der transaktionale All-or-Nothing-Semantik modelliert: Stop entfernt nur
  den Marker und ruft nft nie auf; Restart behält die Regeln während der
  gesamten Phase bei; fehlgeschlagener Reload erhält die vorherigen Regeln;
  erfolgreicher Reload ist atomar (delete+create in EINER Transaktionsdatei).
- **Verifikation (R102):** falsche Priorität, geänderte Policy, falsche
  Regelreihenfolge und zusätzliche Aushebelungs-Regeln werden jeweils
  erkannt (Exit ungleich Null, kein Marker); nur das exakte Ruleset besteht.
- **Unit-Syntax/Boot-Reihenfolge (R104):** `systemd-analyze verify` für
  beide Units (Umgebungswarnungen über nicht installierte Deployment-Pfade
  gefiltert); Direktiven-Assertions auf `Before=user@1000.service`,
  `WantedBy=multi-user.target` und die Entfernung der
  network-pre-Kombination.
- **Gateway-Beispiel (R103):** Backend-Adressen `10.78.0.10:8886`/`:5092`,
  kein `192.168.0.37` mehr in der Datei.
- **Pre-Fix-Beweis:** Im temporären Worktree bei 52e0e29 schlagen 12 von 42
  Tests fehl — alle den Befunden R101–R104 zurechenbar (ExecStop/ExecReload/
  Lifecycle, vier Verifikations-Varianten, Backend-Adresse, Boot-Reihenfolge).

### 13.3 Live-Änderungen und Verifikation (gpu25, 2026-12-15)

Deployte Artefakte (Backups `*.pre-15f1a-20261215-083957` in
`/root/backups-aibuddy-20261215/`):

- `/usr/local/sbin/aibuddy-isolation-apply` (neu, 0755)
- `/etc/systemd/system/aibuddy-isolation.service` (neu, 0644)
- `/etc/aibuddy-isolation.nft` unverändert (md5 identisch mit der Repo-Kopie)

Installation nur mit `daemon-reload` — die Unit blieb aktiv, ein Neustart war
nicht nötig. Anschließend der kontrollierte Restart-Test als Live-Nachweis
für R101: `systemctl restart aibuddy-isolation.service` → Exit 0, Ruleset
vorher/nachher byte-identisch (kein ungeschütztes Fenster, im Gegensatz zum
alten ExecStop), Marker neu gesetzt, adapter und parakeet jeweils healthz 200.

Weitere Live-Prüfungen nach dem Deployment:

- Adapter `10.78.0.10:8886` healthz 200, Parakeet `127.0.0.1:5092` healthz 200
- öffentliche Kette: `/llm/v1/models` 200 (`gemma-4-31b-g32`), Chat 200,
  `/asr`-Transkription 200 in 0.65 s (korrekter deutscher Text)
- fehlender und ungültiger Key: je 401 auf `/llm` und `/asr`
- LAN-/WLAN-Sonden auf TCP 8886 und 5092 blockiert (Timeout)
- beide Monitore vollständig grün (Staging 4/4, Produktion 3/3)

Der temporäre sudo-Grant wurde am Task-Ende entfernt, alle Testdateien
(generierte Sprachaufnahme, Staging-Key-Kopie) auf gpu25 und Latitude
vernichtet. Rollback: Backups zurückkopieren + `daemon-reload`, kein
Neustart der geschützten Dienste erforderlich.

## 14. Task 15f.3: Proxy- und Upload-Härtung (R98) (2026-12-15)

### 14.1 Befund und gewählte Lösung

Befund R98: `_proxy_gateway` in `staging/serve-staging.py` las den gesamten
Request-Body mit `self.rfile.read(length)` in den Arbeitsspeicher, bevor er an
das Go-Gateway weiterleitete. Jeder Upload wurde damit vollständig gepuffert,
bevor das Gateway über Authentisierung und Ressourcen-Admission entschied; der
Speicherbedarf wuchs linear mit der Upload-Größe, und frühe Gateway-Ablehnungen
(401/403/429/503) erzwangen trotz Ablehnung den vollständigen Upload.

Messbare Baseline vor dem Fix (öffentliche Kette, 1-MiB-JSON-Body mit
ungültigem Key, `curl --limit-rate 50K`): Die 401-Antwort des Gateways erfolgte
erst nach `time_total=20.49 s`, also erst nach vollständigem Upload.

Gewählte Lösung: bedingungsloses Streaming des Request-Bodys über einen
Raw-Socket-Forward mit zentraler Framing-Validierung und per-service
Größenbegrenzung. `Expect: 100-continue` wurde bewusst nicht verwendet, weil
sich dessen Semantik entlang der gesamten Kette (insbesondere der Uberspace-
Plattformproxy) nicht verifizieren lässt; der Body wird daher immer inkrementell
weitergeleitet.

### 14.2 Body-Weiterleitung: Framing-Validierung und Streaming

- Zentrale Framing-Validierung (`_validate_proxy_framing`): Erlaubt ist genau ein
  nur aus Ziffern bestehender `Content-Length`. `Transfer-Encoding`, mehrfache
  `Content-Length`-Header (auch bei gleichen Werten), nicht-ziffrige Werte und
  widersprüchliches Framing werden mit einem kontrollierten 400 nebst
  `Connection: close` abgelehnt. Ein fehlender `Content-Length` bedeutet 0;
  Ziffernfolgen, die breiter sind als die dezimale Darstellung des Limits,
  liefern einen Oversized-Sentinel und vermeiden unbounded Ganzzahl-Konvertierung.
- Per-service Größenlimits: `/asr` nutzt `MAX_ASR_BODY` (16 MiB, entspricht dem
  `max_body_bytes` der Gateway-/asr-Route), `/llm` nutzt `MAX_LLM_BODY` (32 MiB).
  Überschreitet der deklarierte `Content-Length` das Limit, antwortet das Proxy
  mit 413 (`_reject_proxy`), bevor der Body gelesen wird.
- Streaming-Forward (`_stream_request_body`): Der Request-Head wird sofort an das
  Gateway gesendet (`socket.create_connection`, `LLM_CONNECT_TIMEOUT`); danach
  wird der Body in `PROXY_CHUNK`-Runden (64 KiB) über `rfile.read1()`
  weitergeleitet. Jede Runde prüft per `select([gw], [], [], 0)` auf eine frühe
  Gateway-Antwort; ein früher Fehler (EPIPE oder lesbarer Socket) wird sofort
  relaiert und stoppt den Body-Transfer. Client-Abbrüche (BrokenPipe,
  ConnectionReset, leerer Chunk) schließen den Gateway-Socket, wodurch die
  Abbrechkaskade weitergegeben wird. Die Gesamtzeit ist durch `UPLOAD_TIMEOUT`
  (120 s, monotone Deadline) begrenzt; das Client-Socket-Timeout wird pro
  Leservorgang auf `min(remaining, PROXY_CHECK_CAP 2.0)` begrenzt und
  anschließend auf den gespeicherten Wert zurückgesetzt, damit langsame SSE-Reader
  keinen 2-s-Write-Timeout erleben.
- Antwort-Relay (`_relay_gateway_response`) über
  `http.client.HTTPResponse(gw_socket)` plus `begin()`: Ein deklariertes
  `Content-Length` wird in 64-KiB-Chunks kopiert, andernfalls wird SSE zeilenweise
  erneut chunked (ein Flush pro Zeile). Fehlerzuordnung: RemoteDisconnected,
  BadStatusLine oder HTTPException ergeben 502, socket.timeout ergibt 504,
  OSError ergibt 502. Client-Abbrüche werden bewusst geschluckt, damit die
  Abbrechkaskade wirkt.
- Eine Verbindungs-Wiederverwendung unterbleibt, wenn der Body nicht vollständig
  gelesen wurde oder das Framing mehrdeutig war (`Connection: close` auf Reject-
  und Abort-Pfaden).
- Der Speicherbedarf ist unabhängig von der Upload-Größe (kein Voll-Puffern);
  `test_bounded_memory_for_large_upload` weist ein RSS-Delta unter 4 MiB bei einem
  16-MiB-Upload nach.

### 14.3 Größen- und Zeitlimits

| Grenze | Wert | Quelle |
| --- | --- | --- |
| LLM-Body-Limit | 32 MiB | `MAX_LLM_BODY` (Bestand) |
| ASR-Body-Limit | 16 MiB | `MAX_ASR_BODY` (entspricht Gateway-/asr-`max_body_bytes`) |
| Upload-Gesamtdeadline | 120 s | `UPLOAD_TIMEOUT` (monotone Gesamtdauer, nicht pro-read) |
| Proxy-Check-Cap | 2.0 s | `PROXY_CHECK_CAP` (Client-Lesetimeout im Body-Loop) |
| Connect-Timeout | 10 s | `LLM_CONNECT_TIMEOUT` (Bestand) |
| Read-Timeout | 300 s | `LLM_READ_TIMEOUT` (Bestand) |

Die Upload-Begrenzung ist eine begrenzte GESAMTDauer (monotone Deadline) und
keine Per-Read-Timeouts; slow-drip-Uploads sind dadurch gedeckelt.

### 14.4 Frühzeitige Gateway-Ablehnung und verbleibende Pufferung

Nachweis über die öffentliche Kette (1-MiB-Body mit ungültigem Key,
`--limit-rate 50K`):

| Kennzahl | vor R98 | nach R98 |
| --- | --- | --- |
| Status | 401 | 401 |
| `time_total` | 20.49 s | 2.00 s |
| upload | 1048576 B (100 %) | 102400 B (10 %) |

Die 401 erfolgte nach dem Fix, nachdem nur etwa 10 % des Bodys gesendet waren —
die frühzeitige Gateway-Ablehnung erzwingt keinen vollständigen Upload mehr. Die
Uberspace-Plattformproxy puffert den Body nicht vollständig (die 401 erreichte
den Client, während dieser noch uploadete); der kleine Restwert von rund 100 KiB
bzw. 2 s entspricht der Chunked-Granularität des Forwardings und keinem
Voll-Puffern.

### 14.5 Tests und Pre-Fix-Nachweis

Die neue Suite `staging/test_serve_staging.py` (21 Tests; `serve-staging.py`
besaß keine Suite) nutzt einen lokalen Raw-Socket-Mock-Upstream und echte
HTTP-Verbindungen und deckt ab: reguläre JSON- und Multipart-Requests,
byte-identische Weiterleitung, inkrementelle Weiterleitung vor Abschluss des
Client-Uploads (5×64-KiB-Drip), begrenzter Speicher bei großem Upload,
fehlender/ungültiger Key (401-Relay), fehlende Berechtigung (403-Relay), früher
Gateway-Fehler mitten im Upload, Überschreiten der Größenlimits (413),
ungültiger/mehrfacher `Content-Length` (400), `Transfer-Encoding` und
widersprüchliches Framing (400), abgebrochener Upload, slow-drip,
Verbindungs-Freigabe nach Fehler, erfolgreiche Folgeanfrage, unveränderte
SSE-Relay und Abbruch während der Generierung.

Pre-Fix-Nachweis in einem temporären Worktree bei 8edc2c9 (altes Buffering
verifiziert): 7 Failure und 2 Error von 21, alle R98 zurechenbar; 12 Tests
bestanden auch vor dem Fix (Grundweiterleitung, SSE-Relay, einfaches 401/403-
Relay). Nach dem Fix: 21/21 grün.

### 14.6 Deployment, Rollback und Grenzen

Deployment (nur Staging, über den bestehenden Watchdog-Mechanismus): Sicherung
`serve-staging.py.pre-15f3-20261215-094554` (0600, md5 `17dd7e67` = Vor-R98-Stand),
neue `serve-staging.py` (md5 `a77cb957`), alten Prozess beendet, Watchdog startet
den neuen Prozess mit `--llm-upstream 127.0.0.1:18889`.

Rollback: `serve-staging.py.pre-15f3-20261215-094554` auf
`~/ai-buddy-staging/serve-staging.py` zurückspielen (md5 gegen `17dd7e67`
prüfen), Prozess beenden; der Watchdog startet automatisch den alten Stand.

Grenzen der Lösung:
- `Expect: 100-continue` wird bewusst nicht genutzt, weil sich dessen Semantik
  entlang der Uberspace-Plattformproxy nicht verifizieren lässt.
- Der `Handler` setzt `protocol_version` nicht auf HTTP/1.1; alle Antworten sind
  HTTP/1.0 (Bestand, von R98 nicht geändert).
- POST-Bodies an Nicht-Proxy-Routen (etwa `/mic/*`) werden weiterhin nicht
  gelesen (vorbestehende Lücke, bewusst außerhalb von R98).
- Die Uberspace-Plattformproxy puffert nicht vollständig, behält aber eine kleine
  Chunked-Granularität (im Nachweis rund 100 KiB) bei.
## 15. Task 15f.4: Proxy-Korrekturen (R107–R109), ASR-Entkopplung (R100), Mic-Wiring-Tests (R97), ASR-Monitor-Check (R99) (2026-12-15)

Bezug: Commit 82a5b49 (Task 15f.3), Branch `develop`. Keine neuen Features;
minimal korrigierende Implementation, vorhandene Tests/Infrastruktur
weiterverwendet.

### 15.1 R107: Upload-Übertragungspausen über zwei Sekunden brachen den Upload ab

**Befund:** `_stream_request_body` begrenzt das Client-Lese Timeout auf
`PROXY_CHECK_CAP` (2 s) und macht nach `socket.timeout` einen neuen
Leseversuch — aber CPython-Socket-
Dateiobjekte tragen ein sticky `_timeout_occurred`-Flag: nach dem ersten
Read-Timeout wirft `read1` auf demselben Dateiobjekt dauerhaft `OSError`
(`cannot read from timed out object`). Empirisch auf einem echten Socket
reproduziert: jede Übertragungspause über 2 s brach den Upload mit
`OSError 107` (ENOTCONN) bzw. `BrokenPipeError` ab, obwohl weit innerhalb
von `UPLOAD_TIMEOUT` (120 s); der Upstream sah nur den ersten Chunk.

**Fix (minimal):** Im `socket.timeout`-Zweig wird das Client-Dateiobjekt neu
erzeugt (`self.rfile = self.connection.makefile('rb')`), wodurch das Flag
gelöscht wird. Das ist korrekt, weil ein `read1`-Timeout bedeutet, dass der
`BufferedReader`-Puffer leer war — kein Body-Byte geht verloren und es läuft
kein paralleler Raw-Socket-Lesen. Verworfen: direktes Lesen vom Raw-Socket
(verliert gepufferte Bytes), `select()` auf dem Client-Socket (gepufferte
Bytes sind unsichtbar), Zurücksetzen des privaten `_timeout_occurred`-Attributs
(CPython-Internals).

### 15.2 R108: Strikte Gesamtdeadline beim Gateway-Schreiben

Die Restzeit wurde vor dem Client-Read berechnet und der veraltete Wert für
`gw.settimeout` vor dem Gateway-Schreiben wiederverwendet — ein Gateway-Stall
konnte die tatsächlich verbleibende Deadline überschreiten. Jetzt wird
unmittelbar vor jedem `settimeout`/`sendall` eine frische `send_left`
berechnet; bei Ablauf wird ein kontrolliertes `socket.timeout` (→ 504)
geworfen, Ressourcen werden im `finally` freigegeben. Hinweis: Der veraltete Wert ist
nur nach einem Timeout-Zyklus (also nach R107) observierbar, daher existiert
kein eigenständiger Pre-Fix-Nachweis; abgedeckt als Regression.

### 15.3 R109: Konsistente `Expect`-Behandlung und Interim-Antworten

Zwei Defekte, beide bestätigt: Der `Expect`-Header wurde an das Gateway
weitergeleitet (unbeabsichtigte 100-continue-Negotiation), und jede wartende Antwort am Gateway-Socket wurde als finale Ablehnung
interpretiert —
ein Interim-`100 Continue` plus eine Body-Pause über 2 s stoppte die
Body-Weiterleitung (empirisch reproduziert: der Client erhielt keine Antwort,
der Mock sah nie `body_done`). Fix: `expect` wird aus den weitergeleiteten
Headern gefiltert (100-continue wird bewusst nie verhandelt; curl fällt nach
kurzer Wartezeit auf das Senden des Bodys zurück, Browser senden `Expect`
nie); der neue MSG_PEEK-basierte Guard `_pending_response_is_interim` gibt
`True` nur für 1xx-Statuszeilen zurück (der Peek verbraucht nichts,
unvollständige Statuszeilen werden in der nächsten Runde erneut gepeekt,
Parse-Fehler werden konservativ als final behandelt). Die Relay-Seite war
bereits safe (`http.client` überspringt Interim-100 in `begin()`).

### 15.4 R100: ASR-Routing vom mic.js Vorhandensein entkoppelt

`/asr` und `/asr/*` werden jetzt bedingungslos zum Gateway weitergeleitet
(analog zu `/llm/*`); das Gateway bleibt die einzige Instanz für
Authentifizierung, Berechtigungen und Admission. Das mic.js-Vorhandensein
steuert nur die Mic-UI-Injektion und die `/mic/*`-Asset-Auslieferung. Keine
zusätzliche Konfiguration.

### 15.5 R97: Mic-Wiring-Regressionstests

`TestMicWiring` (4 Tests) deckt ab: Script-Tag-Injektion genau einmal, wenn
mic.js existiert, keine Injektion, wenn es fehlt, korrekte `data-asr`- und
`data-max-seconds`-Attribute, Auslieferung von mic.js und Locale-Katalogen,
Ablehnung unzulässiger Asset-Pfade (`/mic/evil.js`, `/mic/strings.de.xml`,
`/mic/../keys.json` → 404) und unveränderte normale WebUI-Auslieferung.
Zwei Subprozess-Läufe von `main()` beweisen das mic.js-Vorhandensein-Gate
real. Keine Frontend-Patches.

### 15.6 R99: ASR-Ketten-Check im Staging-Monitor

Neuer Check `asr_health` (Intervall 60 s): Authentifiziertes GET
`/asr/health` läuft über die /asr-Route des Gateways (`strip_prefix`) zu
Parakeets bestehendem GET `/health`, Erwartung 200 +
`{"status":"healthy","ready":true}`. Ein kleine Request beweist die ganze
Kette (Uberspace-Edge → serve-staging → wireproxy → Gateway-Route +
`service.asr`-Berechtigung → WireGuard-Backend → geladenes Modell) ohne
periodische Transkriptionen und ohne neue Health-API. Ein erwartetes 401
ohne Key ist ausdrücklich kein Verfügbarkeitsbeweis für Parakeet, daher
trägt der Check immer den Key und schlägt ohne Key-Datei mit
`config_error` fehl (fail closed). Der Produktionsmonitor bleibt unverändert.
6 neue Tests (`monitoring/test_monitors.py`, Suite: 20). Live nach dem
Deployment: Status ok (200, 323 ms).

**Coverage:** Erkannt werden — Kettenausfall an jeder Station, fehlende oder
falsche Gateway-Route, fehlende `service.asr`-Berechtigung, Parakeet-
Prozessausfall, nicht geladenes Modell (`ready:false`), defekte JSON-
Antwort. Nicht erkannt wird — ob eine Transkription tatsächlich funktioniert
(keine Audio-Verarbeitung, kein Modell-Lauf).

### 15.7 Tests und Pre-Fix-Nachweis

`staging/test_serve_staging.py` von 21 auf 36 Tests erweitert (neu:
`TestUploadPauses` 3, `TestDeadlineStrictness` 3, `TestExpectAndInterim` 2,
`TestAsrRoutingDecoupling` 3, `TestMicWiring` 4). Pre-Fix-Nachweis in einem
temporären Worktree bei 82a5b49 (alter Stand verifiziert): 8 von 36
fehlgeschlagen, alle R107/R108/R109/R100 zurechenbar (2× R107-Pause, 2×
Deadline-504-Tests vor dem Fix dominiert von R107, 2× R109 Expect/Interim,
2× R100 ASR-Entkopplung); der Stall-Gateway-Deadline-Test besteht auch
pre-fix (der veraltete Wert ist erst nach einem Timeout-Zyklus observierbar).
Nach dem Fix: 36/36 grün. Alle übrigen Suiten erneut grün: Monitoring 20,
Config-Deploy 96, Isolation-Deploy 42, Inference-Adapter 117, KV-Budget 79.

### 15.8 Offene Sicherheitsnachweise (Abschnitt 5 des Auftrags)

- **ASR-16-MiB-Limit (live):** Raw-Socket-Request mit deklariertem
  `Content-Length: 17000000` und ~1 KB Body → 413 nach 0,05 s
  (`Server: aibuddy-staging/0.1`, `request_too_large`), d. h. das Limit
  wird anhand der deklarierten Länge vor jedem Body-Read erzwungen; kein Key nötig
  (das Limit läuft vor dem Gateway).
- **Ungültige Audiodatei (live):** Multipart-Upload mit Blindtext → 415
  `{"detail":"Audio could not be decoded"}` (kontrollierte Ablehnung),
  `/asr/health` danach weiterhin `healthy, ready=true` (kein Crash).
- **Öffentliche `config.json` (live):** 3895 Bytes gegen Secret-Muster
  geprüft (64-Hex-Digests, lange Hex-Folgen, `sk-`-Keys, Base64-Blobs,
  Bearer-Literale, Private-Key-Blöcke, secret-nahe Werte): null Treffer;
  einziger secret-naher Schlüsselname ist `uiDefaults/sampling/maxTokens`
  (ein Sampling-Parameter). Werte wurden nie ausgegeben.
- Bereits dokumentiert (nicht wiederholt): fehlende/ungültige Keys 401,
  gültiger Key ohne `service.asr` 403, Basic-Auth-alone 401 (Abschnitte
  11/14).
- **Deutsche STT (live, nach Deployment):** frisches espeak-Deutsch-
  Beispiel (5,1 s) → 200 in 0,43 s, exakter Text. Die beiden 15e.2-
  Beispieldateien in `/tmp` zeigten sich als ein fast stiller 6-s- und eine
  englische 10-s-Datei — Inhaltsfragen, keine Ketten-Regression.

### 15.9 Deployment und Rollback

Deployment (nur Staging, über den bestehenden Watchdog-Mechanismus),
2026-12-15 13:00: Sicherungen `serve-staging.py.pre-15f4-20261215-125959`
und `staging-monitor.py.pre-15f4-20261215-125959` (beide 0600, an Ort und
Stelle); neue `serve-staging.py` (md5 `9830f415`, 0755) und
`staging-monitor.py` (md5 `7c133540`, 0644) installiert, beide Prozesse
über ihre Watchdogs mit unveränderten CLI-Args neu gestartet. Rollback:
Sicherungen zurückspielen (md5-Prüfung), Prozesse beenden; die Watchdogs
starten die alten Stände automatisch.

Live-Smokes (alle grün): öffentliche WebUI + `config.json` + `/mic/mic.js`
200; LLM-Chat 200; SSE 200 (10 Events); deutsche STT 200 in 0,43 s (exakter
Text); paralleles LLM+STT beide 200 in 0,62 s; Early-Rejection-Baseline
(1 MiB, ungültiger Key, `--limit-rate 50K`) 401 nach 2,00 s / 102400 B
hochgeladen — identisch zu den 15f.3-Zahlen; R107-Pause-Variante (32 KB,
3 s Pause, ungültiger Key) 401 nach 3,15 s (pre-fix: 502/RST bei ~2,05 s);
beide Monitore grün (Staging 5/5 inkl. `asr_health` ok 200; Produktion 3/3
ok); Produktion unverändert (`config.json` und WebUI 200). Temporäre
Testdateien auf beiden Hosts entfernt.

### 15.10 R110: dokumentierte Grenze (keine Code-Änderung)

Der Proxy antwortet HTTP/1.0 (der Handler setzt `protocol_version` nie) und
nutzt trotzdem `Transfer-Encoding: chunked` für Antworten ohne deklariertes
Content-Length (SSE-Pfad) — HTTP/1.0 mit Chunked-Framing ist nicht
normkonform. Ein isolierter HTTP/1.1-Switch wurde in dieser Aufgabe bewusst
nicht vorgenommen (er würde die Verbindungs-Lebenszyklus- und Keep-Alive-
Semantik komplett neu validieren lassen); bleibt als dokumentierte Grenze.

### 15.11 Verbleibende Grenzen

- `Expect: 100-continue` wird bewusst nie zum Gateway verhandelt (R109 macht
  die Behandlung konsistent, keine volle 100-continue-Unterstützung).
- Der MSG_PEEK-Interim-Guard behandelt nicht parsebare wartende Daten
  konservativ als finale Antwort (fail safe Richtung Weiterleitung, nicht
  Richtung Authentifizierung).
- R110 wie oben; POST-Bodies an Nicht-Proxy-Routen bleiben ungelesen
  (vorbestehend, seit R98 bewusst außerhalb).
- Der Staging-Monitor-Check `asr_health` beweist keine Transkriptionsqualität
  (siehe 15.6).
