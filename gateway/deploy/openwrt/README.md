# AI-Buddy Gateway – Deployment auf OpenWrt (Flint 2)

Dieses Verzeichnis enthält die Deployment-Dateien für den Betrieb des
AI-Buddy Gateways auf einem OpenWrt-Router (Referenz: GL.iNet Flint 2 /
GL-MT6000, OpenWrt 21.02, aarch64).

Die Dateien sind:

| Datei | Zweck | Ziel auf dem Router |
| --- | --- | --- |
| `ai-buddy-gateway.init` | procd-Init-Script | `/etc/init.d/ai-buddy-gateway` |
| `install.sh` | Installation (idempotent) | – |
| `uninstall.sh` | Deinstallation | – |
| `README.md` | diese Dokumentation | – |

## Pfade

| Pfad | Inhalt | Berechtigung |
| --- | --- | --- |
| `/usr/bin/ai-buddy-gateway` | statisches ARM64-Binary | `755`, `root:root` |
| `/etc/ai-buddy-gateway/` | Konfigurationsverzeichnis | `750`, `root:nogroup` |
| `/etc/ai-buddy-gateway/config.json` | Gateway-Konfiguration | `640`, `root:nogroup` |
| `/etc/ai-buddy-gateway/keys.json` | Key-Store (SHA-256-Digests) | `640`, `root:nogroup` |
| `/etc/init.d/ai-buddy-gateway` | procd-Init-Script | `755`, `root:root` |

## Service-Account (unprivilegiert)

Ein **dedizierter** Systembenutzer lässt sich auf einer minimalen OpenWrt-
Installation nicht sauber anlegen: `busybox adduser -S` meldet *„no uids
left"* (der System-UID-Bereich ist erschöpft — erneut geprüft am 2026-12-12
in Task 15a, Befund R34), ein normales `adduser` vergibt eine reservierte
UID (2) mit Gruppenfehlersmeldung. Es werden keine zusätzlichen Pakete
installiert.

Das Gateway läuft deshalb **unprivilegiert** als die vorhandenen Konten
`nobody`/`nogroup` (UID/GID 65534). `config.json` und `keys.json` gehören
`root`, sind aber gruppenlesbar für `nogroup` (`640`). Der Dienst kann sie
also **lesen, aber nicht verändern** – ein kompromittierter Gateway-Prozess
kann seinen eigenen Key-Store nicht überschreiben. Das Bindet-Portal ist
ein Hochport (> 1024), für den kein root nötig ist.

## Vorbereitung

1. **Binary** statisch für ARM64 bauen (auf dem Build-Rechner):

   ```sh
   cd gateway
   CGO_ENABLED=0 GOOS=linux GOARCH=arm64 \
     go build -trimpath -ldflags="-s -w" -o ai-buddy-gateway .
   ```

   Architektur und statische Linkage prüfen:

   ```sh
   file ai-buddy-gateway        # ELF 64-bit ARM aarch64, statically linked
   ldd  ai-buddy-gateway        # "not a dynamic executable"
   sha256sum ai-buddy-gateway   # Prüfsumme notieren
   ```

2. **Konfiguration und Key-Store** bereitstellen. `config.json` muss u. a.
   `listen` (Adresse:Port), `keys_file` (Standard `keys.json`, relativ zur
   Konfigurationsdatei) und `routes` enthalten. `keys.json` enthält nur
   SHA-256-Digests, nie Plaintext-Keys. Vorlagen: `../../config.example.json`
   und `../../keys.example.json`.

3. Alle vier Quelldateien (`ai-buddy-gateway`, `ai-buddy-gateway.init`,
   `config.json`, `keys.json`) plus `install.sh` in ein Verzeichnis auf dem
   Router legen, z. B. `/root/ai-buddy-gateway-deploy/`:

   ```sh
   scp ai-buddy-gateway ai-buddy-gateway.init config.json keys.json install.sh \
       root@192.168.8.1:/root/ai-buddy-gateway-deploy/
   ```

## Installation

Auf dem Router:

```sh
cd /root/ai-buddy-gateway-deploy
sh install.sh
```

`install.sh` ist idempotent:

- kopiert das Binary **atomar** nach `/usr/bin/ai-buddy-gateway` (R35,
  Task 15a: Kopie auf eine temporäre Datei im selben Dateisystem plus `mv` —
  ein laufender Prozess wird nie inplace ersetzt und ein fehlgeschlagener
  Kopiervorgang lässt keine halbe Datei zurück),
- legt `/etc/ai-buddy-gateway/` mit restriktiven Rechten an,
- kopiert `config.json` und `keys.json` **nur wenn sie fehlen** – vorhandene
  Konfigurationen und Key-Stores werden bei einem Update **niemals
  überschrieben**,
- kopiert das Init-Script nach `/etc/init.d/ai-buddy-gateway`.

**Autostart wird nicht aktiviert.**

## Start / Stop / Neustart

```sh
/etc/init.d/ai-buddy-gateway start     # starten
/etc/init.d/ai-buddy-gateway stop      # stoppen (SIGTERM, graceful)
/etc/init.d/ai-buddy-gateway restart   # neu starten
/etc/init.d/ai-buddy-gateway status    # Status (sofern von rc.common unterstützt)
```

Logs (JSON) laufen über procd in das Systemlogging:

```sh
logread | ai-buddy-gateway   # bzw. grep auf "ai-buddy-gateway" / Request-IDs
```

**Termination-Timeout (R36, Task 15a):** Das Init-Script setzt
`procd_set_param term_timeout 35`. Das Gateway braucht nach SIGTERM bis zu
`shutdown_timeout_seconds` (Standard 30 s), um laufende Requests abzudrainen;
procd sendet erst danach SIGKILL und unterbricht damit kein drainendes
Gateway.

### Autostart (nur wenn gewünscht)

```sh
/etc/init.d/ai-buddy-gateway enable    # bei Boot starten
/etc/init.d/ai-buddy-gateway disable   # Autostart entfernen
```

## Update

1. Neues Binary bauen (siehe oben) und **zusammen mit** `install.sh` und dem
   Init-Script auf den Router kopieren.
2. `sh install.sh` ausführen. Das Binary und das Init-Script werden ersetzt;
   `config.json` und `keys.json` bleiben **unverändert** erhalten.
3. `/etc/init.d/ai-buddy-gateway restart`, damit das neue Binary lädt.

Ein Rollback ist einfach: das vorherige Binary zurückspielen (Schritt 1 mit
der alten Version) und den Dienst neu starten.

## Deinstallation

```sh
cd /root/ai-buddy-gateway-deploy
sh uninstall.sh           # entfernt Binary + Init-Script, behält /etc/ai-buddy-gateway
sh uninstall.sh --purge   # entfernt zusätzlich /etc/ai-buddy-gateway (Config + Key-Store)
```

`uninstall.sh` stoppt und deaktiviert den Dienst zuerst. Die Konten
`nobody`/`nogroup` sind vorhandene Systemkonten und werden nicht angefasst.

## Sicherheitsgrenzen

Dieses Deployment verändert **keine** bestehende Produktionsinfrastruktur:
es werden keine Firewall-Regeln, kein WireGuard/wireproxy, kein Routing,
kein DNS, kein WoL und keine bestehenden Dienste geändert oder entfernt.
Das Gateway bindet standardmäßig nur `127.0.0.1` (isolierte Testinstanz);
eine öffentliche Freigabe erfolgt bewusst **nicht**.
## Zweite Instanz: Produktion (`ai-buddy-gateway-prod`)

Seit Release 0.1.0-2/3 läuft auf demselben Router eine zweite,
unabhängige Gateway-Instanz für die Produktion. Sie teilt Binary und
Verzeichnis `/etc/ai-buddy-gateway`, hat aber eigene Konfiguration,
Key-Store und Secret-Datei:

| Artefakt | Repo-Quelle | Ziel auf dem Router |
| --- | --- | --- |
| Init-Script | `gateway/deploy/production/ai-buddy-gateway-prod.init` | `/etc/init.d/ai-buddy-gateway-prod` (755) |
| Konfiguration | `gateway/deploy/production/gateway-config.example.json` | `/etc/ai-buddy-gateway/config-prod.json` (640 root:nogroup) |
| Key-Store | (hostlokal, nicht im Repo) | `/etc/ai-buddy-gateway/keys-prod.json` (640 root:nogroup) |
| Upstream-Secret | (hostlokal, nicht im Repo) | `/etc/ai-buddy-gateway/gateway-auth-prod.txt` (640 root:nogroup) |

Installation (Reihenfolge wie am 2026-12-20 ausgeführt):

```sh
cp gateway/deploy/production/ai-buddy-gateway-prod.init /etc/init.d/ai-buddy-gateway-prod
chmod 755 /etc/init.d/ai-buddy-gateway-prod
# config-prod.json und keys-prod.json ablegen, dann:
chown root:nogroup /etc/ai-buddy-gateway/config-prod.json \
    /etc/ai-buddy-gateway/keys-prod.json \
    /etc/ai-buddy-gateway/gateway-auth-prod.txt
chmod 640 /etc/ai-buddy-gateway/config-prod.json \
    /etc/ai-buddy-gateway/keys-prod.json \
    /etc/ai-buddy-gateway/gateway-auth-prod.txt
/etc/init.d/ai-buddy-gateway-prod enable
/etc/init.d/ai-buddy-gateway-prod start
```

Besonderheiten aus dem Betrieb (2026-12-20):

- Die Secret-Datei muss `640 root:nogroup` sein: das Gateway läuft als
  `nobody/nogroup`, und eine `0600 root:root`-Datei führt zu einer
  Crash-Loop-Schleife (`permission denied` beim Öffnen von
  `upstream_secret_file`).
- Eine crash-loopende procd-Instanz startet unter Umständen nicht von
  allein wieder; nach der Fehlerbehebung explizit
  `/etc/init.d/ai-buddy-gateway-prod restart` ausführen.
- Die Instanz lauscht auf `10.77.0.2:8888` (WireGuard-Adresse des Routers);
  diphda erreicht sie über den bestehenden wireproxy-Tunnel
  `127.0.0.1:18888 -> 10.77.0.2:8888`. Die Staging-Instanz lauscht auf
  `10.77.0.2:9100` (Tunnel `18889`).
