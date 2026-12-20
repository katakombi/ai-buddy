<!-- pi-language: de -->
# Backups und Wiederherstellung — AI-Buddy-Produktion

Stand: 2026-12-12 (Task 14.0). Diese Sicherungen wurden **angelegt und
verifiziert, aber nicht getestet** — eine Wiederherstellung an der laufenden
Produktion wurde bewusst **nicht** durchgeführt (Auftragsvorgabe).

Begleitdokument: `production-baseline.md` (Zustand vor der Sicherung).

---

## 1. Gesicherte Backups (Verzeichnis, Inhalt, Rechte)

Alle Backups liegen **auf dem jeweiligen System** (keine Secret-Migration über
Host-Grenzen), Verzeichnisse `0700`, Dateien `0600`, je ein `MANIFEST.sha256`
(Pfade + Hashes, selbst `0600`). Vorhandene Backups/Artefakte wurden **nicht
überschrieben** (neues, datiertes Verzeichnis).

### 1.1 gpu25 (KI-VM) — `~/backups/ai-buddy-production-20261212/` (704 KB, 40 Dateien)

|pfad|inhalt|
|---|---|
|`auth/keys.json`|**Produktiver Key-Store** (0600; 8 Keys laut `/healthz`)|
|`hyoai-config/config.json`|Live-HyoAI-Config (`~/hyoai/public/config.json`)|
|`proxy-code/gewell-setup/`|laufende Proxy-Codebasis **ohne** `img/` (81 MB generierte Bilder = Laufzeit-Artefakte, bewusst nicht gesichert; `stub.png` ist repo-seitig regenerierbar)|
|`systemd-units/`|`gewell.service`, `hyoai-proxy.service`, `parakeet.service`, `strata.service`, `autossh-tunnel.service`|
|`records/parakeet-venv-freeze.txt`|`pip freeze` des parakeet-venv (Rebuild-Roadmap bei Venv-Defekt, siehe Incident 2026-12-10/12 in `README.md`)|
|`records/system-info.txt`|uname, Git-Refs aller Komponenten, Versionen, Disk|

Nicht gesichert (Begründung): `~/hyoai/out` (Build-Artefakt, aus Repo-`frontend/`
v1.9.0 neu baubar), Modellgewichte (21 GB, via `hf` neu ladbar), `build/` von
gewell (neu baut), `~/logs` (Laufzeit), strata-Launch-JSONs (Secrets, von
`strata launch` regenerierbar), `~/.ssh`-Materie.

### 1.2 diphda (Uberspace) — `~/backups/ai-buddy-production-20261212/` (52 KB, 13 Dateien)

|pfad|inhalt|
|---|---|
|`wireproxy/`|`wireproxy.conf`, `wireproxy.conf.bak`, `wg.pub`, **`wg.key`** (privater WireGuard-Schlüssel, 0600)|
|`services.d/`|`gitea.ini`, `wireproxy.ini` (supervisord-Programme)|
|`records/web-backends.txt`|`uberspace web backend list`-Snapshot|
|`records/web-domains.txt`|`uberspace web domain list`-Snapshot|
|`records/dns-records.txt`|`uberspace records list`-Snapshot|
|`records/crontab.txt`|crontab (zum Zeitpunkt: leer)|
|`records/processes.txt`, `records/system-info.txt`|Prozess-/System-Snapshot|

Nicht gesichert: `~/etc/certificates/` (von der Uberspace-Plattform verwaltet,
automatische ACME-Erneuerung; eine Sicherung der `.key`-Dateien würde nur
Secrets mehren, ohne Wiederherstellungswert).

### 1.3 Flint 2 (Router) — `/root/backups/ai-buddy-production-20261212/` (146 KB, 65 Dateien)

|pfad|inhalt|
|---|---|
|`config/`|kompletter `/etc/config`-Baum (inkl. `network` mit WireGuard-Segment `uberspace`, `firewall`, `wireguard`) — enthält private Schlüssel, daher 0600|
|`records/iptables.txt`|`iptables-save`-Snapshot|
|`records/ports.txt`|Listener-Snapshot|
|`records/wg-show.txt`|`wg show` (nur öffentliche keys)|
|`records/system-info.txt`|uname/Datum|

Auf dem Router laufen keine AI-Buddy-Dienste; das Backup sichert die
bestehende Infrastruktur (v. a. den WireGuard-Tunnel zu diphda).

### 1.4 Manifest-Verifikation (jederzeit, lesend)

```sh
ssh <system> 'cd <backup-dir> && sha256sum -c MANIFEST.sha256'   # busybox: ohne --quiet
```

Alle drei Backups wurden am 2026-12-12 mit `sha256sum -c` verifiziert (OK).

---

## 2. Vorhandene Rollback-Artefakte — ERHALTEN, nicht anfassen

| Artefakt | System | Zweck |
|---|---|---|
| `~/hyoai/out.bak-v182-20261212` | gpu25 | UI-Rollback auf HyoAI v1.8.2 (Backup vom Deploy-Tag 2026-12-12) |
| `~/hyoai/public/config.json.pre-repo` | gpu25 | Config-Rollback vor Repo-Umzug |
| `~/etc/wireproxy/wireproxy.conf.bak` | diphda | wireproxy-Config-Rollback (10. Dez) |
| Feature-Flags `HYOA_MIC=0`, `HYOA_IMAGE_BACKEND=stub`, `HYOA_IMAGE_GEN=0` | gpu25 | Startskript-Rollbacks ohne Dateaustausch |
| `docs/handoff/restore.sh` + `MANIFEST.sha256` (Repo) | gpu25 (historisch) | Migrationsskript der alten Maschine |

---

## 3. Wiederherstellungsprozeduren (prosystematisch)

> Grundregel: Erst **Smoke-Test der Produktion** (`production-baseline.md` §6),
> dann Eingriff. Nach jedem Schritt Produktion verifizieren. Keine Services
> starten, deren Zustand nicht geprüft ist.

### 3.1 gpu25 — Proxy/Schicht

1. **Key-Store verloren/beschädigt:**
   `install -m 600 ~/backups/ai-buddy-production-20261212/auth/keys.json ~/ai-buddy/auth/keys.json`
   — der Proxy liest mtime-gecacht, kein Neustart nötig; Key-Gate sofort wieder aktiv.
2. **Proxy-Code defekt:** Backup enthält die *laufende* Variante (weicht von
   Repo-`main` ab — siehe Baseline §3.5!). Wiederherstellen:
   `cp -a ~/backups/…/proxy-code/gewell-setup/. ~/ai-buddy/gewell-setup/`
   und `hyoai-proxy.service` neu starten (**nur nach Freigabe** — Service-Neustart
   der Produktion).
3. **HyoAI-Config defekt:** `config.json` aus `hyoai-config/` zurückspielen;
   kein Neustart (mtime-Cache).
4. **Venv parakeet defekt (Autoremove-Szenario):** `records/parakeet-venv-freeze.txt`
   als Roadmap nutzen; Python-3.14-venv neu bauen (Incident-Doku in `README.md`).
5. **UI defekt:** Rollback `out.bak-v182-20261212` → `out` (Operator-Entscheidung),
   oder v1.9.0 aus Repo-`frontend/` neu bauen + rsync (Build-Schritte: `README.md`).
6. **systemd-Units:** `systemd-units/` → `~/.config/systemd/user/` bzw.
   `/etc/systemd/system/`, dann `systemctl --user daemon-reload`.

### 3.2 diphda — Uberspace-Schicht

1. **wireproxy-Config/Schlüssel verloren:**
   `cp` aus `wireproxy/` (Rechte 0600 setzen), dann supervisord neu anlaufen lassen
   (`wireproxy.ini`: autostart/autorestart). **Nur nach Freigabe** — der Tunnel ist
   Teil der vorbereiteten Infrastruktur, nicht des aktuellen Request-Pfads.
2. **Web-Routing/Domain-Konfiguration:** Snapshots in `records/` als Soll-Bild;
   Nachbau mit `uberspace web domain add <domain>` +
   `uberspace web backend set <domain> / --http <port>`.
3. **Zertifikate:** automatisch durch die Uberspace-Plattform (ACME) — kein
   manuelles Eingreifen; nach Domain-(Re-)Registrierung automatisch neu.
4. **supervisord-Programme (gitea/wireproxy):** `services.d/*.ini` zurückspielen,
   supervisord-Konfiguration (`/etc/supervisord.conf`) ist plattform-managed.

### 3.3 Flint 2 — Router

1. **`/etc/config`-Beschädigung:** `config/`-Baum nach `/etc/config/` zurücksichern
   (Rechte der Originale beachten), dann `/etc/init.d/network restart` bzw.
   geplanter Reboot (**Reboot nur nach ausdrücklicher Freigabe**).
2. **WireGuard-Tunnel:** Segment `uberspace` in `config/network` (+ Peer auf
   diphda-Seite) stellt den Tunnel wieder her; Verifikation: `wg show`
   (Handshake < 60 s, AllowedIPs `10.77.0.1/32`).
3. **Firewall:** `config/firewall` + `records/iptables.txt` als Soll-Vergleich.

### 3.4 Verifikation nach jeder Wiederherstellung

```sh
curl -sS https://ai.kombrink.page/healthz        # status ok, api_keys > 0
curl -sS -o /dev/null -w '%{http_code}\n' https://ai.kombrink.page/   # 200
curl -sS -o /dev/null -w '%{http_code}\n' https://ai.kombrink.page/llm/v1/models  # 401
```

---

## 4. Regeln für zukünftige Backups

- Neuen Namen mit Datum verwenden (`ai-buddy-production-<JJJJMMDD>`), vorhandene
  Verzeichnisse nie überschreiben oder löschen.
- Secrets (keys.json, wg.key, /etc/config) nur **auf dem eigenen System** sichern,
  Verzeichnis `0700`, Datei `0600`; nie in Git, nie über Host-Grenzen kopieren.
- `MANIFEST.sha256` nach jedem Backup-Ergänzung erneuern.
- Große Artefakte (Modelle, `out/`, `build/`, generierte Bilder) nicht sichern —
  Regenerationswege dokumentiert (siehe 1.1–1.3).
## Sicherung der neuen Architektur (Release 0.1.0, Stand 2026-12-20)

Hostbezogene Sicherungen der neuen Produktionsarchitektur (alle Archive
0600, Zielverzeichnisse 0700, hostlokal, niemals in Git):

| Host | Archiv | Inhalt | SHA-256 (Anfang) |
|---|---|---|---|
| diphda | `~/backups/ai-buddy-diphda-20261220-114320.tar.gz` | `ai-buddy-prod`, `ai-buddy-staging`, `ai-buddy-monitor`, `etc/ai-buddy-{prod,monitor,staging}` | `3cd5734b5fa667f3` |
| Flint 2 | `/root/backups/ai-buddy-flint2-20261220-114320.tar.gz` | `/etc/ai-buddy-gateway` (Configs, Key-Stores, Secrets), Init-Skripte, `/etc/rc.d` | `32ed67a08ea0622b` |
| gpu25 | `~/backups/ai-buddy-gpu25-20261220-114320.tar.gz` | `ai-buddy` (Keys, gewell-setup), `ai-buddy-staging` (Adapter-App, Configs) | `9f4ce1084e033a29` |

Wiederherstellung (je Host, isolated verifiziert am 2026-12-20):

1. Archiv prüfen: `sha256sum <archiv>` gegen die Tabelle.
2. Entpacken nach `<host>:` mit `tar -C ~ -xzf <archiv>` bzw.
   `tar -C / -xzf <archiv>` (Flint 2); Rechte bleiben via tar erhalten.
3. Dienste anwenden: Gateway-Configs haben keinen Hot Reload —
   `/etc/init.d/ai-buddy-gateway[-prod] restart`; Key-Stores laden alle 5 s
   selbstständig nach. Proxies und Monitor starten der Cron-Watchdog neu
   (oder manuell mit derselben argv). Adapter: `systemctl --user restart
   ai-buddy-adapter.service`.
4. Keine Datenbank- oder Modellzustände sind gesichert; Modelle und Gewell-
   Cache liegen auf gpu25 und werden aus ihren Quellen rebuilt.

### Obsolete Betriebsroutinen (Identifikation, Deaktivierung nach Freigabe)

- `autossh-tunnel.service` (gpu25): deaktiviert und gestoppt; bleibt es bis
  zur endgültigen Deprecation (Rollback-Pfad).
- `hyoai-proxy.service` (gpu25, Monolith): läuft weiter als Rollback-Pfad;
  kontrollierte Stilllegung erst nach Canary-Ende und Betreiberfreigabe.
- `scripts/sync-to-gpu25.sh` und `gpu25:~/hyoai/out`: legacy Deploymentspfad
  der Monolith-Kette; nach der Deprecation entfernen oder als historisch
  markieren.
- `~/hyoai/public/config.json` (gpu25): legacy Config-Ziel des Monolithen;
  die aktuelle Config-Quelle ist `config/config.json` plus Overrides
  (Deployment nach diphda per `scripts/config-deploy.py`).
