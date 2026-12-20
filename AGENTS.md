<!-- pi-language: de -->
# AGENTS.md

Kurzkontext für Agenten und Maintainer dieses Repositories (AI-Buddy:
HyoAI-Frontend, gewell-Inferenzbackend, Go-Gateway; Produktion:
`https://ai.kombrink.page`).

Diese Datei wurde am 2026-12-12 im Rahmen von Task 14.0 **neu angelegt** —
zuvor gab es keine AGENTS.md. Sie enthält ausschließlich Regeln und
Verweise; bestehende Inhalte wurden (falls später vorhanden) nie entfernt.

## Produktionsarchitektur (Kurzfassung)

- **Produktion:** `https://ai.kombrink.page` → Uberspace diphda (Web-Backend
  Port 8888) → autossh-Reverse-Tunnel → gpu25 (KI-VM): `hyoai-serve` (Proxy,
  8888), `gewell` (8889, loopback), `parakeet` (5092), `strata` (8890).
  details: `docs/deployment/production-baseline.md`
- **Staging:** `https://ai-dev.kombrink.page` → diphda (eigener Backend-Port
  8887, eigener Key-Store, eigener Watchdog). Details:
  `docs/deployment/staging.md`
- **Sicherung:** `docs/deployment/backup-restore.md` (Stand 2026-12-12)

## Produktionsschutz — 12 verbindliche Regeln

1. **Produktion first:** `https://ai.kombrink.page` muss verfügbar bleiben.
   Keine Änderung an Produktionskomponenten ohne explizite Freigabe des
   Betreibers.
2. **Keine Neustarts/Stopps:** Produktionsdienste (hyoai-serve, gewell,
   parakeet, strata, autossh-Tunnel, Router-Dienste nginx/uhttpd) dürfen ohne
   explizite Freigabe nicht neu gestartet, beendet oder umkonfiguriert werden.
3. **Keine Secrets in Git/Berichten/Chat:** API-Keys, Private Keys, Zertifikate
   und Key-Digests werden nie committet, ausgedruckt oder in Berichte
   geschrieben. Klartext-Keys liegen nur in 0600-Dateien auf ihrem eigenen Host.
4. **Keine Key-Manipulation:** Produktive API-Keys dürfen nicht erzeugt,
   rotiert, verändert oder migriert werden — auch nicht „nur vorübergehend".
5. **Keine Netzwerkänderungen ohne Freigabe:** Firewall, Routing, VPN/Tunnels
   (Uberspace `uberspace port`, WireGuard, autossh, nginx/uhttpd-Konfigurationen)
   bleiben unverändert, solange der Betreiber nichts anderes freigibt.
6. **Keine unkontrollierten Lasttests:** Geteilte Inferenz-Backends (gewell,
   strata, parakeet) werden nicht mit Lasttests belegt; Monitoring-Inferenz-
   checks sind standardmäßig deaktiviert und nur mit Bedacht zu aktivieren.
7. **Keine Auto-Deployments:** Es gibt keine automatische Auslieferung nach
   Produktion. Deployments sind manuell, explizit und Blue-Green (Umschaltung
   nur mit expliziter Betreiber-Freigabe).
8. **Produktions-Workdirs sind schreibgeschützt:** `~/ai-buddy`, `~/hyoai`,
   `~/gewell-main` (gpu25) und die Produktionspfade auf diphda werden in
   Entwicklungsaufgaben nicht verändert; kein Branch-Wechsel in
   Produktions-Workdirs, keine Branch-Umschaltungen in `~/ai-buddy`.
9. **Staging strikt getrennt:** Staging nutzt eigene Ports (Uberspace 8887,
   KI-VM 8886, Flint 2 9100), eigene Verzeichnisse, eigene Key-Stores und
   eigene Service-Namen; Staging-Änderungen berühren niemals
   Produktionskonfigurationen, -Keys oder -Dienste.
10. **Monitoring ist Beobachtung only:** Der Produktionsmonitor startet,
    repariert oder konfiguriert nichts; kein öffentlicher Monitoring-Endpoint;
    keine Secrets in Monitor-Logs; keine automatischen Eingriffe.
11. **Sicherung vor riskanten Änderungen:** Backups liegen auf dem eigenen
    Host (0700/0600), niemals in Git; Manifeste verifizieren; Restore-Schritte
    sind dokumentiert (`docs/deployment/backup-restore.md`).
12. **Dokumentation und Freigaben:** Produktionszustand ist an einen Commit
    gebunden (Tag `prod-baseline-20261212`); Abweichungen werden dokumentiert,
    nicht stillschweigend behoben; Produktionsumschaltung und
    Altinfrastruktur-Abschaltung erfordern die explizite Freigabe des
    Betreibers. Steht eine Aufgabe im Konflikt mit der Produktionsicherheit,
    ist die Arbeit zu unterbrechen und der Konflikt zu dokumentieren.

## Geteilte Backends und getrennte Gateway-Instanzen (Release 0.1.0)

- **Gemeinsam genutzt (Produktion und Staging):** der Inferenz-Adapter auf
  gpu25 (`ai-buddy-adapter.service`), gewell, Parakeet und Strata. Änderungen
  an deren Code, Configs oder ein Neustart wirken sich auch auf die
  Produktion aus und brauchen dieselbe Abstimmung wie Produktionsänderungen
  (Regeln 1 und 2). Der Adapter-Neustart berührt beide Gateways.
- **Instanzbezogen getrennt:** die beiden Go-Gateway-Instanzen auf Flint 2
  (Produktion `config-prod.json`/`keys-prod.json`, Staging
  `config.json`/`keys-staging.json`) haben eigene Konfigurationen, Key-Stores,
  Secrets und Pools; eine Änderung an einer Instanz betrifft nur diese.
- **Proxies auf diphda** sind zwei Instanzen desselben Skripts
  (`staging/serve-staging.py`) mit getrennten Verzeichnissen, Ports und
  Configs; ein Code-Update des Skripts betrifft aber beide und ist deshalb
  als gemeinsame Änderung zu behandeln.

## Vertrauliche Konfigurationen — verbindliche Schutzregeln (R80a)

Projektweit und dauerhaft gültig. Ergänzt die Produktionsschutz-Regel 3 und
gilt über Produktion und Staging gleichermaßen — auch für temporäre
Diagnose- und Rotationsarbeiten an Infrastruktur.

1. **Keine Secrets in Outputs:** Private Schlüssel, API-Keys, Passwörter und
   Gateway-Secrets werden nie in Tool-Outputs, Logs, Abschlussberichte oder
   Repository-Dateien ausgegeben oder committet.
2. **Keine unbereinigten Config-Ausgaben:** Potenziell vertrauliche
   Konfigurationsdateien werden niemals roh ausgegeben (kein `cat`, kein
   `uci show`, kein `type` auf schlüsselhaltige Dateien).
3. **Gezielte Abfragen:** Es werden ausschließlich die benötigten, nicht
   vertraulichen Konfigurationswerte gezielt abgefragt (z. B.
   `uci get network.<if>.address`, die `wg show`-Zusammenfassung mit
   öffentlichen Schlüsseln) — nie die komplette Sektion oder Datei.
4. **Bereinigung vor Ausgabe:** Vertrauliche Werte werden bereinigt, bevor
   sie ausgegeben werden — nicht nachträglich über Filterung bereits
   geleakter Outputs.
5. **Keine Secrets in Kommandozeilenargumenten:** Wo sicherere
   Übergabemechanismen verfügbar sind (Datei mit 0600, Stdin, `uci batch`
   aus Datei, Umgebungsvariable), werden Schlüssel nicht als
   argv-Argumente übergeben.
6. **Kein Shell-Tracing:** Bei vertraulichen Operationen ist
   `set -x`/`bash -x` deaktiviert; Traces können Secrets im Klartext
   logging.
7. **Hostlokale Backups:** Backups mit vertraulichen Inhalten liegen
   ausschließlich hostlokal mit restriktiven Rechten (Verzeichnis 0700,
   Datei 0600, eigener Host) — niemals in Git oder auf fremden Systemen.
8. **Offenlegung melden:** Bei versehentlicher Offenlegung ist der Betreiber
   sofort zu informieren und eine kontrollierte Rotation vorzubereiten; der
   exponierte Schlüssel ist als kompromittiert zu behandeln.

### Besonders kritische Befehle (niemals unbereinigt ausgeben)

- `uci show network` / `uci export network` (drucken private WireGuard-
  Schlüssel im Klartext)
- `wg showconf` (druckt den privaten Schlüssel des Interfaces)
- `wg show all dump` (binäres Dump mit privaten Schlüsseln)
- Vollständige WireGuard-Konfigurationsdateien
- Gateway-Key-Dateien
- systemd-Konfigurationen mit eingebetteten Secrets

Für diese Befehle gilt: sie nie direkt ausführen und ihren Output ungefiltert
in Tool-Outputs, Logs oder Berichte übernehmen. Stattessen gezielt die
nicht vertraulichen Einzelwerte abfragen (Regel 3).

## Weiterführende Dokumente

- `docs/deployment/production-baseline.md` — Produktionsbaseline (Inventur,
  Smoke-Test, Divergenzen, Tag-Entscheidung)
- `docs/deployment/backup-restore.md` — Sicherungen und Restore-Verfahren
- `docs/deployment/staging.md` — Staging-Ressourcenplan und Zugriffsschutz
- `gateway/README.md` — Go-Gateway (Architektur, Tests, OpenWrt-Deployment)
- `monitoring/README.md` — Produktionsmonitor (Checks, Key-Politik, Dateien)