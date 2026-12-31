<!-- pi-language: de -->
# R204 — WireGuard-Enrollment und Netzwerkisolation auf `aibuddy`

**Stand:** 2026-12-31<br>
**Auftrag:** `aibuddy` sicher als zusätzlichen Peer in das bestehende `aibuddy_backend`-WireGuard-Netz aufnehmen, Netzwerkisolation vorbereiten und aktivierungsfähig machen.<br>
**Modus:** read-only Inventur und Vorbereitung; privilegierte Schritte werden vom Betreiber ausgeführt. Keine Gateway-Routen-Umstellung, keine gpu25-Änderungen, keine weiteren Inferenzdienste, keine Secrets in Git/Berichten.

**Status:** Inventur abgeschlossen. Aktivierung und Flint-2-Peer-Erweiterung erst nach Betreiberfreigabe.

## 1. Read-only Inventur

### 1.1 aibuddy

| Punkt | Ist-Zustand |
|---|---|
| Hostname | `aibuddy` |
| LAN-Adresse | `192.168.0.103/24` auf `ens18` |
| WireGuard | nicht installiert; kein `wg`-Kommando, kein `/etc/wireguard` |
| nftables | nicht installiert; kein `nft`-Kommando |
| `wg-quick`-Units | keine |
| Isolation | keine nft-Tabellen, kein Marker |
| Lauschend | SSH `:22`, gewell `127.0.0.1:8889` |
| sudo | Passwort erforderlich, keine passwordless sudo |
| Zieladresse | `10.78.0.11` lokal frei, keine Route zu `10.78.0.0/24` |

### 1.2 gpu25

| Punkt | Ist-Zustand |
|---|---|
| Backend-Interface | `aibuddy_backend` mit `10.78.0.10/24` |
| WireGuard-Dienst | `wg-quick@aibuddy_backend` active und enabled |
| Isolation-Dienst | `aibuddy-isolation` active und enabled |
| User-Units | adapter, parakeet, teveration, hyoai-proxy, syslog-receiver active/enabled; gewell inactive/disabled |
| Live-Isolation | `/etc/aibuddy-isolation.nft` md5 `a6220ebc614c8e1990737217849bbd13` |
| Repo-Isolation | md5 `ba4a7fc580aec12edf38a86246dc4f9b` |
| Divergenz | Repo enthält TCP-8188-Regeln für Teveration, gpu25-Live nicht |
| WireGuard-Verzeichnis | `/etc/wireguard` root-only, nicht im Backup (R200-P0-1) |

### 1.3 Flint 2

| Punkt | Ist-Zustand |
|---|---|
| Host | OpenWrt-Router, Root-Zugang verfügbar |
| `aibuddy_backend` | `10.78.0.1/24`, ListenPort `51821` |
| Bestehender Peer | gpu25 mit `allowed_ips 10.78.0.10/32`, Handshake aktiv |
| `uberspace` | `10.77.0.2/32`, Peer diphda `10.77.0.1/32`, Handshake aktiv |
| Zieladresse | `10.78.0.11` als Peer frei |
| Routen | `10.78.0.0/24` und statische `10.78.0.10` auf `aibuddy_backend` |

## 2. Adressierung und Routenkonflikte

Die bestehende Topologie verwendet auf der Backend-VM eine `/24`-Interface-Adresse und auf dem Hub `/32`-Peer-AllowedIPs. gpu25 nutzt `10.78.0.10/24` mit Hub-Peer `10.78.0.10/32`. Für `aibuddy` wird daher `Address = 10.78.0.11/24` und auf Flint 2 `allowed_ips '10.78.0.11/32'` verwendet.

Es gibt keinen Überlapp mit `192.168.0.0/24`, `192.168.8.0/24` oder `10.77.0.0/24`. Eine Default-Route über das Backend-Netz wird nicht gesetzt; die VM bleibt nur über die Hub-Adresse `10.78.0.1/32` angebunden. Damit besteht kein Routenkonflikt mit dem LAN oder dem Uberspace-Tunnel.

## 3. Isolation-Divergenz und Zielregeln

R200-P0-2 bestätigt: Das gpu25-Live-Regelwerk enthält keine TCP-8188-Regeln, während der Repo-Stand für IMG-02 bereits 8188 schützt. Für `aibuddy` wird der Repo-Stand als kanonisch übernommen und TCP 8886, 5092 und 8188 geschützt. Die Regeln werden atomar über `aibuddy-isolation-apply` installiert und mit Signaturtest geprüft. gpu25 bleibt unverändert.

Zielregeln für `aibuddy`:

- Tabelle `inet aibuddy_isolation`, Chain `input`, Policy `accept`, kein Default-Deny.
- Loopback erlaubt.
- TCP 8886/5092/8188 nur über `aibuddy_backend` von `10.78.0.1`.
- IPv6 wird über die inet-Family-Regeln mitgedeckt; das Backend-Interface bleibt IPv4-only.
- Keine Eingriffe in fremde Tabellen oder globale Firewall-Regeln.

## 4. Paketlücken auf aibuddy

Für WireGuard und nftables fehlen auf `aibuddy` die Systempakete:

| Paket | Kandidat |
|---|---|
| `wireguard-tools` | `1.0.20250521-1ubuntu1` |
| `nftables` | `1.1.6-1` |

Die Installation erfolgt nach Inventur und Betreiberfreigabe durch den Betreiber. Es werden keine weiteren Inferenzdienste installiert.

## 5. Nächste Schritte

1. Eigenständiges WireGuard-Schlüsselpaar und `wg-quick`-Config vorbereiten.
2. Isolation-Artefakte und Installationsbefehle vorbereiten.
3. Flint-2-Peer-Befehl und Rollback vorbereiten.
4. Betreiberfreigabe für Paketinstallation, WireGuard-Aktivierung und Flint-2-Peer einholen.
5. Aktivierung in der Reihenfolge Isolation → WireGuard → Peer durchführen.
6. Handshake, Counter, gpu25-Unversehrtheit und SSH-Management verifizieren.
## 6. Durchführung (nach temporärer Sudo-Freigabe)

Der Betreiber hat temporäre Sudo-Rechte auf `aibuddy` erteilt und angewiesen,
die Schritte selbstständig auszuführen und im Fehlerfall zu reparieren. Die
Reihenfolge Isolation → WireGuard → Peer wurde eingehalten.

### 6.1 Pakete

`wireguard-tools` und `nftables` wurden installiert (Kandidaten wie in §4).

### 6.2 Isolation (vor WireGuard)

Die Artefakte wurden nach `/home/holu/r204-isolation` gestaged und von dort mit
`install` nach `/etc/aibuddy-isolation.nft`, `/usr/local/sbin/aibuddy-isolation-apply`
und `/etc/systemd/system/aibuddy-isolation.service` übernommen, danach
`systemctl enable --now aibuddy-isolation.service`.

### 6.3 WireGuard

`/etc/wireguard/aibuddy_backend.conf` (0600, root) wurde aus
`/home/holu/r204-wireguard/aibuddy_backend.conf` installiert und
`wg-quick@aibuddy_backend.service` aktiviert und für den Boot persistent aktiviert.

### 6.4 Flint-2-Peer

Der zusätzliche Peer wurde mit `scripts/deployment/r204-flint2-peer.sh --apply`
hinzugefügt (`allowed_ips 10.78.0.11/32`, `route_allowed_ips '1'`,
`description aibuddy-r204`). Bestehende Peers und Gateway-Routen blieben
unverändert. Das hostlokale Backup liegt unter
`/root/backups-r204-20261231/network` (0600).

## 7. Gefundene und behobene Fehler

### 7.1 nft-Signaturtest scheiterte an Live-Counter-Renderings

Erster Startversuch der Isolation-Unit scheiterte: `nft list chain` rendert
Counter als `counter packets N bytes M drop`, während die Signatur
`counter drop` erwartete. Die Regeln waren installiert, nur der Verifikations-
schritt (und damit der Marker) fehlte.

Fix: `aibuddy-isolation-apply` normalisiert jetzt
`counter packets [0-9]+ bytes [0-9]+` zu `counter` vor dem Vergleich. Der
Testsatz `scripts/test_isolation_deploy.py` wurde um eine Variante
`counter-values` (Live-Rendering) und einen Normalisierungs-Test ergänzt;
alle 43 Tests sind grün. Danach lief
`systemctl restart aibuddy-isolation.service` erfolgreich: Unit aktiv, Marker
gesetzt, Signatur bestanden.

### 7.2 Hub-Firewall ließ aibuddy-Handshake nicht durch

Der WireGuard-Handshake von `aibuddy` (192.168.0.103) wurde vom Hub nicht
beantwortet. Ursache: die fw3-Regel `allow_backend_wg` (UDP 51821 ACCEPT) war
auf `src_ip 192.168.0.37` (gpu25) beschränkt. Fix:
`uci add_list firewall.allow_backend_wg.src_ip=192.168.0.103`, `uci commit
firewall`, Firewall-Reload. Danach_handshake sofort.

## 8. Verifikation

| Kriterium | Ergebnis |
|---|---|
| WireGuard-Handshake aibuddy↔Hub | ok (Endpoint 192.168.0.103:51822, keepalive 25 s) |
| Bidirektionale Reachability | ok (Hub→aibuddy und aibuddy→Hub ping 0% loss) |
| gpu25 unverändert | ok (Peer 10.78.0.10/32 bleibt, Ping ok) |
| SSH-Management erhalten | ok (Port 22 erreichbar) |
| Isolation-Regeln + Marker | ok (aktive, Marker gesetzt) |
| Firewall-Counter | ok (TCP-8886-Non-Backend-Drop Counter steigt bei fremdem SYN) |
| Reboot-Persistenz | Enabled, echter Reboot-Test noch ausstehend (separate Freigabe) |

Die Firewall-Denial-Verifikation erfolgt über die Counter der Drop-Regeln, wie
vereinbart, nicht über nicht erreichbare Dienste.

## 9. Rollback

- Flint-2-Peer entfernen: `scripts/deployment/r204-flint2-peer.sh --rollback`
  (entfernt nur den mit `description aibuddy-r204` markierten Peer).
- aibuddy WireGuard: `wg-quick down aibuddy_backend` und Unit deaktivieren.
- Isolation: Rules bleiben aktiv (Fail-Closed); das Entfernen der Tabelle ist
  ein separater administrativer Schritt.
- Firewall: `uci del_list`/Reload, um den aibuddy-`src_ip` zu entfernen.
- Backup: `/root/backups-r204-20261231/network` auf dem Hub.

## 10. Stand

WireGuard-Enrollment und Netzwerkisolation auf `aibuddy` sind aktiv und
verifiziert. gpu25 und die Produktionsrouten sind unverändert. Offen bleibt der
echte Reboot-Test der Persistenz (separate Betreiberfreigabe) sowie die
späteren Migrationsaufgaben aus `r203-migration-status.md`.
