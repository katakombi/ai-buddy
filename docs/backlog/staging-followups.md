<!-- pi-language: de -->
# Backlog: Staging-/Infrastruktur-Follow-ups (dokumentiert, NICHT implementiert)

Status: reine Dokumentation aus Task 14b–15d. **Keine Implementierung, kein
Prototyp, keine Aktivierung** — diese Datei sammelt bewusst nicht umgesetzte
Härtungs- und Optimierungspunkte für eine spätere, bedarfsgesteuerte Bewertung.
Das CPU-Notfall-LLM ist separat dokumentiert (`cpu-emergency-llm.md`), die
SSH-Tunnel-Härtung in `ssh-tunnel-hardening.md`. Abschnitte 5–7 ergänzen die
Ergebnisse aus Task 15d.3 (B04-Diagnose) und Task 15d.4 (Review-Befunde).

## 1. Dependency-Härtung (Frontend)

- **Ist-Zustand:** Das vendizierte HyoAI-Frontend führt bewusst **keine**
  `package-lock.json` (in Task 15c wurde kein einseitiges Hinzufügen beschlossen).
  `npm install` benötigt wegen eines Arborist-Bugs in npm 10.9.8 / node v22.23.0
  (`Cannot read properties of null (reading edgesOut)` bei der Peer-Dep-Auflösung
  von `vitest@4.1.12`) das Flag `--legacy-peer-deps`. `prettier --check` meldet
  nur die unangetastete vendored Datei `lib/chat/__tests__/headless.test.ts`
  (kosmetische Umgebungsabweichung, nicht umformatiert).
- **Möglich (später):** Lockfile-Pinning, regelmäßige Audit-Läufe,
  Renovate-/Dependabot-artige Aktualisierung, Review der Peer-Dep-Konflikte.
- **Warum nicht jetzt:** bewusste Entscheidung gegen einseitiges Lockfile; der
  Stand ist mit `--legacy-peer-deps` reproduzierbar grün (Vitest 925/925,
  `tsc --noEmit` und ESLint sauber).

## 2. LAN-Verschlüsselung Gateway ↔ Adapter

**Status (2026-12-14, Task 15d.5b): BEHOBEN.** Die Strecke läuft seit dem
WireGuard-Backend-Netz (`10.78.0.0/24`, Hub Flint 2) verschlüsselt; der Adapter
bindet ausschließlich an `10.78.0.10:8886` (vertrauenswürdiges Gateway
`10.78.0.1`), die direkte LAN-Erreichbarkeit (`192.168.0.37:8886`) ist
aufgelöst und verifiziert. Betrieb, Adressplan, Peer-Verwaltung und
Schlüsselrotation: `docs/deployment/staging.md` § 9. Die folgende Bewertung
(dokumentiert den Zustand vor der Behebung) bleibt als Historie erhalten.

- **Ist-Zustand (vor Task 15d.5b):** Die Strecke Flint-2-Gateway → gpu25-Adapter
  (`192.168.0.37:8886`) lief als unverschlüsseltes HTTP über das LAN. Der
  Shared Secret (R45) authentifiziert die Anfrage, war aber auf dem LAN
  mitlesbar. Aktuelle Gegenmaßnahmen: Shared Secret, Quell-IP-Prüfung
  (`--trusted-gateway 192.168.0.76`), LAN-only-Bind, keine WAN-Freigabe.
- **Möglich (später):** TLS am Adapter (selbstcontained, empfohlen), WireGuard für
  die Strecke (Betreiberfreigabe nötig, bewusst nicht in Task 15b), ufw-Isolation
  auf gpu25 (nur teilweise Härtung — über Flint 2 gerouteter Verkehr erscheint als
  `192.168.0.76`).
- **Warum nicht jetzt:** Die WAN-Masquerade entwertet das Quell-IP-Vertrauen
  (`staging-gateway-adapter.md` § 9.2), daher ist der Shared Secret die eigentliche
  Garantieleiste; siehe auch `adapter/README.md` (R52-Abschnitt) und
  `staging-gateway-adapter.md` § 10.9.

**R52-Bewertung (Task 15d.4, 2026-12-14, ausschließlich Read-only):**

- **Erreichbarkeit/Segmentierung:** Der Adapter bindet ausschließlich an
  `192.168.0.37:8886` (LAN-Adresse, einziges NIC ens18); Gewell hängt nur an
  `127.0.0.1:8889`. Flint 2 hat **keine** Portfreigaben (keine Redirects) und
  die WAN-Zone steht auf Input DROP/Forward REJECT — von außen ist der Adapter
  nicht erreichbar. Erreichbar ist er vom Modem-LAN (192.168.0.0/24) und —
  über Flint 2 geroutet — von der Router-/WLAN-Seite (192.168.8.0/24).
- **Masquerade empirisch bestätigt:** Ein Test von einem WLAN-Client
  (192.168.8.217) erreichte den Adapter; die Antwort war „gateway secret
  missing" — die Quell-IP-Prüfung war durch (Flint 2 masqueraded auf
  192.168.0.76). Die Quell-IP ist damit keine zuverlässige Authentifizierung;
  der Shared Secret ist die alleinige Garantieleiste.
- **Abweisung unberechtigter Clients:** Ohne Secret wird zuverlässig abgelehnt
  (401, empirisch bestätigt); gefälschte/mehrfache Secret-Header werden
  abgelehnt (invalid/ambiguous).
- **Risiko:** Secret, Prompts und Antworten laufen als unverschlüsseltes HTTP
  über das LAN/WLAN-Segment. Wer diesen Segment mithören kann (kompromittierte
  IoT-Geräte, ARP-Spoofing, WLAN-Reichweite), erlangt das Staging-Credential
  und liest Staging-Daten mit. Ausnutzung beschränkt sich auf den LAN-Zugang
  (private IPs) und den Staging-Umfang (eigener Key-Store, Pool-Limits).
- **Optionsvergleich (minimalinvasiv):**
  1. *Segmentierung/Zugriffsbeschränkung beibehalten* — Aufwand 0, kein
     zusätzlicher Gewinn; für Staging-only vertretbar, für Produktionsverkehr
     nicht ausreichend.
  2. *Dediziertes Netzwerksegment (VLAN/eigene NIC)* — isolation auf L2,
     hoher Sicherheitsgewinn; Aufwand mittel-hoch (gpu25 hat nur ein NIC,
     802.1Q setzt Switch/AP-VLAN-Support voraus), dauerhafter Pflegeaufwand
     mittel.
  3. *Verschlüsselter Transport Gateway↔Adapter* — TLS am Adapter (Go-Gateway
     kann TLS-Upstream; Adapter TLS via stdlib) oder WireGuard zwischen
     Flint 2 und gpu25 (zweiter WG-Peer, kernel-level, mustergleich zum
     bestehenden diphda-Tunnel, stellt die Quell-IP-Vertrauen über die WG-Peer-
     Identität wieder her). Aufwand mittel; großer Sicherheitsgewinn; TLS mit
     Zertifikatsrotation, WireGuard mit seltener Key-Rotation.
  Empfehlung: Option 3 mit WireGuard als musterfreundlichste Variante —
  **umgesetzt in Task 15d.5b** (Betreiberfreigabe liegt vor); Verifikation,
  Betriebsanleitung und Rollback in `docs/deployment/staging.md` § 9.
- **Migrationsauswirkung (Aufhebung):** Der mögliche Migrationsblocker für
  Task 16a ist durch das Backend-Netz entfallen — verschlüsselte Strecke und
  Ausschluss des direkten LAN-Zugriffs sind verifiziert. Bei der
  Produktionsumschaltung (Task 16a) kann das Backend-Netz für
  Produktions-Backends wiederverwendet werden (weitere Peers nach § 9.6);
  die Produktionsumschaltung selbst bleibt eine gesonderte Betreiber-
  entscheidung.

## 3. Vertrauenswürdige Client-IP-Weiterleitung von Uberspace

- **Ist-Zustand:** Alle Staging-Anfragen erscheinen dem Flint-2-Gateway über den
  WireGuard-Tunnel mit Quell-IP `10.77.0.1` (diphda) — alle Staging-API-Clients
  teilen damit eine Client-IP. Das Gateway strippt client-gesetzte
  `X-Forwarded-*`-/`X-AI-Buddy-*`-Header und setzt nur sein eigenes
  `X-AI-Buddy-Client-IP` aus der Verbindung. Die echte Uberspace-Edge-Client-IP
  ließe sich nicht weiterleiten, ohne ungeprüften Header-Takeover zu vertrauen.
- **Möglich (später):** Die Uberspace-Edge müsste einen vertrauenswürdigen
  Client-IP-Header ergänzen, den Backend und Gateway validieren; erst dann sind
  client-IP-basierte Limits und Logs für Staging sinnvoll.
- **Warum nicht jetzt:** bewusste Vertrauensgrenze (kein ungeprüfter
  Header-Takeover); dokumentiert in den 15b-Befunden
  (`staging-gateway-adapter.md` § 10.7) und hier konsolidiert.

## 4. Gewell-SSE-Pufferung (korrigiert in Task 15d.3 — keine Pufferung)

- **Korrektur (2026-12-14):** Die frühere Aussage „Gewell puffert die gesamte
  SSE-Antwort bis zum Ende der Generierung (kein inkrementelles Token-Streaming)"
  ist **falsch** und wurde durch die serverseitigen Messungen aus Task 15d.3
  widerlegt: Gewell streamt inkrementell in Tokens-Bursts (MTP
  Speculative-Decoding, ~5.7 Tokens pro Verifikationszyklus bei ~54 ms
  Zykluszeit); gemessen direkt an Gewell ~108 Tokens/s bei maximal 54,9 ms
  Gap, über die komplette Staging-Kette ~104 Tokens/s ( maximal 66,7 ms Gap).
  Siehe Abschnitt 5.
- **Verbleibende, reale Einschränkung:** Mid-Stream-Cancellation ist nur über
  den Mock-`client_gone`-Beweis (Task 15b) belegt; ob Gewell die Generierung
  bei Abbruch intern stoppt, ist nicht beobachtbar. Der Adapter stoppt beim
  Client-Abbruch das Lesen vom Upstream und schließt die Verbindung
  (Cancellation-Propagation).
- **Möglich (später):** Nicht mehr als Pufferung nötig; falls Gewell die
  Burst-Granularität optisch geglättet werden soll, gibt es den
  `stream_paced`-Mechanismus des Produktionsproxys (derzeit deaktiviert,
  `--stream-pace-ms 0`) — bewusst keine vorsorgliche Änderung (Auftrag
  Task 15d.4, Abschnitt 6).
## 5. B04: Periodische SSE-Streaming-Unterbrechungen (Task 15d.3, abgeschlossen)

- **Ergebnis:** B04 ist bei erneuter persönlicher Abnahme **nicht mehr
  reproduzierbar**: Produktion 55 t/s, Staging 57 t/s, beide Streams flüssig.
  Die ursprüngliche Ursache bleibt ungeklärt. B04 ist **kein Migrationsblocker**.
- **Serverseitige Messungen (Task 15d.3, 2026-12-14):** Sechs Messreihen über
  drei Pfade (Gewell direkt gpu25-Loopback; komplette Staging-Kette inkl.
  wireproxy/WireGuard/Gateway/Adapter/Uberspace-Edge in HTTP/1.1 und HTTP/2
  sowie mit und ohne Kompressions-Aushandlung; komplette Produktions-Kette
  inkl. autossh/Edge) — alles flüssig: maximal 111,8 ms Gap über alle
  Messreihen, **keine** Pause über 500 ms. Die unterbrechungsfreie Kette
  schließt alle serverseitigen Ursachen aus; die beobachteten 1–2 s-Pausen
  und die halbierte Rate (48–54 t/s statt ~104 t/s serverseitig) entstehen
  clientseitig (Browser-Rendering/Netzwerk) oder waren lastabhängig im
  Abnahme-Fenster. Anonymisierte Rohdaten: `/tmp/probe-*.jsonl` auf gpu25
  (nur Zeitstempel/Bytes/Kategorien, keine Prompts/Keys).
- **Performenz:** Produktion ~103–106 t/s vs. Staging ~104 t/s serverseitig —
  praktisch identisch. **Keine nachgewiesene Performance-Regression durch
  WireGuard oder wireproxy.** Persönlicher Vergleich (Abnahme): Produktion
  55 t/s, Staging 57 t/s, beide flüssig.
- **Keine Änderungen** aus B04: keine vorsorglichen TCP_NODELAY-, MTU-,
  Buffering-, Kompressions- oder SSE-Pacing-Änderungen (Auftragsbindung
  Task 15d.4 Abschnitt 6).

## 6. Befund-Status (B01–B04, R52, R54–R125)

| Befund | Status |
|---|---|
| B01 (Keep-Alive-Desync bei frühen Adapter-Fehlern, u. a. POST /tokenize) | **behoben** (Commit e01b8b2, Task 15d); R58/R59/R60 (Task 15d.4) härten die Fehlerpfade zusätzlich ab |
| B03 (Staging-Ausgabe deckelte bei 2048 Tokens) | **behoben** — dynamische KV-Budgetierung aktiv (595e8e0 Service-Parameter, 3837d82 Modul, 2991df6 Review-Korrekturen, 15d.4 R74–R77) |
| B04 (periodische Streaming-Unterbrechungen) | **nicht mehr reproduzierbar**, persönliche Abnahme erfolgreich, Ursache ungeklärt (Abschnitt 5) |
| R54 (authentifizierter WebUI-Monitor) | **behoben** (Task 15d.4): Check `webui_auth` (200 + `<title>`-Merkmal) neben dem 401-Check; Passwort nur aus der 0600-Datei, nie im Log/Repo/Args. Merkmal in Task 15d.5c auf `<title>AI-Buddy` aktualisiert (Commit 4d7b854). **Anpassung:** nach der Entfernung der WebUI-Basic-Auth-Sperre (öffentliche WebUI wie Produktion) entfiel der authentifizierte Check `webui_auth`; der `webui`-Check erwartet jetzt öffentliches 200 + `<title>AI-Buddy`-Merkmal |
| R55 (Credential-Leak bei Redirects) | **behoben** (Task 15d.4): origin-sichere Redirect-Handler (Schema/Host/effektiver Port) in beiden Monitoren; Staging live, Produktions-Monitor-Code vorbereitet und getestet, Deployment/Neustart ohne gesonderte Freigabe nicht |
| R58 (blockierendes Body-Drain) | **behoben** (Task 15d.4): Fehlerantwort zuerst, Drain begrenzt (65536 Bytes / 1,0 s), Verbindung immer schließen |
| R59 (schwacher B01-Regressionstest) | **behoben** (Task 15d.4): Test prüft jetzt Status, Fehler-Body, Connection: close, exakt eine Antwort und Folge-Request auf neuer Verbindung |
| R60 (weitere Desync-Pfade) | **behoben** (Task 15d.4): zentrale Keep-Alive-Regel (`handle_one_request`), Transfer-Encoding-Ablehnung (400), Content-Length: 0/ungültig/mehrdutig behandelt, /healthz-Close-Ankündigung; durch R79 (Task 15d.5a) zusätzlich strikt validiert |
| R74 (inkonsistente Kontextgrenze /props) | **behoben** (Task 15d.4): /props meldet min(--ctx, physischer Horizont), geteilter Cache ohne Zusatz-Abrufe |
| R75 (Raw-Socket-Metrik-Abruf) | **behoben soweit angemessen** (Task 15d.4): Framing-Validierung (chunked/Encoding/widersprüchliche/ungültige Content-Length/truncated abgelehnt); verbleibende Einschränkung: DNS nicht deadline-gebunden (Upstream muss IP-Literal sein) — bewusst zurückgestellt und dokumentiert |
| R76 (inkonsistente Fehlerklassifikation) | **behoben** (Task 15d.4): permanenter Kontextmangel einheitlich `prompt + margin >= Horizont` → 400, sonst transient → 503; identische Klassifikation mit und ohne Metriken |
| R77 (veraltete HTTP-Fehlersemantik-Doku) | **behoben** (Task 15d.4): `adapter/README.md` 13.2/13.6 korrigiert, neuer Abschnitt 14 |
| R52 (LAN-Vertrauensgrenze) | **behoben** (Task 15d.5b): WireGuard-Backend-Netz 10.78.0.0/24 (Hub Flint 2, Peer gpu25); Adapter bindet ausschließlich 10.78.0.10:8886, direkte LAN-Erreichbarkeit aufgelöst und verifiziert (Abschnitt 2, `docs/deployment/staging.md` § 9) |
| R78 (Drain ohne echte Gesamt-Deadline) | **behoben** (Task 15d.5a): `_drain_request_bounded` liest jetzt per `read1()` mit vor jeder Runde aus der monotonen Deadline neu berechneten Socket-Timeouts; langsam tropfende Clients können die 1,0-s-Gesamtdeadline nicht mehr überschreiten (`adapter/README.md` Abschnitt 15) |
| R79 (unklare Content-Length-Validierung) | **behoben** (Task 15d.5a): zentrale, eindeutige Framing-Validierung vor jeder Verarbeitung — negative/wertende/leere/nichtnumerische/kommagetrennte/mehrfache Content-Length-Header und Transfer-Encoding (auch in Kombination) werden mit 400 abgelehnt (kein Drain, Verbindung close, keine Weiterleitung); extrem große Zahlen kontrolliert als oversized (413) ohne unbeschränkte Integer-Konvertierung; gültige Größen über dem Limit weiterhin 413 (`adapter/README.md` Abschnitt 15) |
| R80a (vertrauliche Konfigurationen) | **behoben** (Task 15d.5c): verbindliche Schutzregeln in `AGENTS.md` (keine privaten Schlüssel/API-Keys/Passwörter/Gateway-Secrets in Tool-Ausgaben, Logs, Reports oder Repo-Dateien; kritische Befehle namentlich gelistet) — Commit 17429d6 |
| R80b (kompromittierter Uberspace-Tunnel-Schlüssel) | **behoben** (Task 15d.5c): neues Schlüsselpaar auf Flint 2 erzeugt, diphdas wireproxy-Peer-Key ersetzt, enges Aktivierungsfenster (~45 s Staging-Unterbrechung, freigegeben); alter öffentlicher Schlüssel ist kein Peer mehr; keine Schlüsselwerte in dieser Doku (`docs/deployment/staging.md` § 9.12) |
| R81 (Interface-Isolation gpu25) | **behoben** (Task 15d.5c): nftables-Tabelle `aibuddy_isolation` lässt TCP 8886 nur über `aibuddy_backend` von `10.78.0.1` zu (plus Loopback-Ausnahme); persistente System-Unit `aibuddy-isolation.service` mit Marker-File; Adapter-Startgate fail-closed (kein schutzloser Start); Zugriffsschutz-Tests bestanden (`docs/deployment/staging.md` § 9.11) |
| R82 (kleine Korrekturen) | **behoben** (Task 15d.5c): exakter `10.78.0.10/24`-Vergleich im ExecStartPre-Gate; veraltete Port-Inventur-Fakten (Gateway/Adapter: laufend, Autostart, Upstream `10.78.0.10:8886`) in `docs/deployment/staging.md` §§ 2–3 korrigiert; 71-Mbit/s-Aussage ohne unbelegte Limitierungs-Annahme dokumentiert; Flaky-Test `test_slow_body_does_not_delay_error_response` bestätigt als in Task 15d.5a bereits behoben |
| R83 (Firewall-Artefakte nur als Live-Artefakte vorhanden) | **behoben** (Task 15f.1): die Isolation-Artefakte (`aibuddy-isolation.nft`, `aibuddy-isolation-apply`, `aibuddy-isolation.service`) sind unter `adapter/deploy/isolation/` versioniert, inklusive README mit Install-/Update-/Rollback-Verfahren; das Repository ist die einzige Quelle, Live-Dateien werden daraus installiert (md5-verifiziert; kein Dienst-Neustart nötig, da der Live-Zustand bereits korrekt war) |
| R84 (Marker allein kein zuverlässiger Nachweis der Isolation) | **behoben** (Task 15f.1): das Apply-Skript entfernt den Marker vor jeder Änderung, installiert die Regeln als EINE atomare nft-Transaktion (`delete table` plus Table-Definition in einem `nft -f`-Aufruf — keine kurzzeitige Freigabe der Ports 8886/5092 beim Reload), verifiziert die aktiven Regeln vor dem Setzen des Markers und endet bei Fehler mit Exit-Code ungleich Null ohne veralteten Marker; `ExecStartPost` prüft den Marker nach (Fail-Closed). Verbleibende Grenze (dokumentiert): manuelles Entfernen der Tabelle bei aktiver Unit wird nicht erkannt — kein Polling-Daemon by design; der Fail-Closed-Schutz deckt Installations- und Lifecycle-Fehler ab |
| R85 (Substring-basierte IP-Prüfung im Adapter-Gate) | **behoben** (Task 15f.1): `ExecStartPre` nutzt jetzt den exakten awk-Feldvergleich (`$4 == "10.78.0.10/24"`) statt des Substring-Greps (der R82-Eintrag nannte den Vergleich „exakt", tatsächlich war es ein grep-Substring); Pre-Fix-Beweis: das alte Gate ließ `110.78.0.10/24` durch, das neue Gate lehnt es ab; positive und negative Fälle in `scripts/test_isolation_deploy.py` |
| R86 (umgebungsspezifische Endpunktvalidierung) | **behoben** (Task 15d.6a): effektive Konfiguration wird gegen die gewählte Zielumgebung validiert — absolute Modell-/Service-Endpunkte müssen den Umgebungs-Host tragen (`ai-dev.kombrink.page` / `ai.kombrink.page`, exakter Hostname-Vergleich); relative Endpunkte sind same-origin und umgebungsneutral; gemeinsam genutzte externe Endpunkte bleiben über `SHARED_ENDPOINT_HOSTS` erlaubt (`docs/deployment/config-management.md` § 10) |
| R87 (garantierter Erhalt der Dateirechte) | **behoben** (Task 15d.6a): `chmod --reference` ist zwingende Voraussetzung für den atomaren Tausch (ungedämpfte Fehlermeldung); bei Fehler bleibt die Zieldatei unverändert und die temporäre Datei wird entfernt; Backup schließt vor dem Tausch ab; fehlendes Ziel = kontrollierter Abbruch, kein blindes Anlegen (`docs/deployment/config-management.md` § 10) |
| R88 (strikte JSON- und Override-Validierung) | **behoben** (Task 15d.6a): doppelte Objektschlüssel, `NaN`/`Infinity`/nicht endliche Zahlenwerte abgelehnt; Basis-/Override-Objekt-Check; `_remove` validiert (Liste nichtleerer Pfade, nur Top-Level); `_remove` erscheint nie in der effektiven Konfiguration; Ausgabe mit `allow_nan=False` (`docs/deployment/config-management.md` § 10) |
| R89 (sichere Remote-Pfadbehandlung) | **behoben** (Task 15d.6a): alle dynamischen Remote-Shell-Argumente per `shlex.quote` gequotet; führender Bindestrich/`:`/Newline ausdrücklich abgelehnt; Leerzeichen/Apostrophen/Metazeichen korrekt behandelt; isolierte Tests mit echtem bash (`docs/deployment/config-management.md` § 10) |
| R90 (zuverlässiger und abgesicherter Rollback) | **behoben** (Task 15d.6a): Backup-Namen `<pfad>.bak-<zeitstempel>-<Suffix>` (kollisionsfrei; historisches Format bleibt auswählbar); Auswahl per im Namen eingebettetem Erstellungszeitstempel (nicht per mtime); Kandidaten-Validierung; Pre-Save der aktuellen Konfiguration; atomare Wiederherstellung mit erhaltenen Rechten; Produktions-Rollback erfordert `--yes` (`docs/deployment/config-management.md` § 10) |
| R91 (SSH- und SCP-Pfadbehandlung) | **behoben** (Task 15f.2): SSH-Ziele und Remote-Pfade gegen bewusst eingeschränkte, dokumentierte Allowlists validiert (Options-Injection, führende Bindestriche, Leerzeichen/Metazeichen/Doppelpunkte/Newlines abgelehnt); SCP-Ziel übergibt den rohen validierten Pfad — unter modernem SFTP-Transport verhalten sich Legacy- und SFTP-Befehl identisch (live verifiziert); Remote-Shell-Kommandos behalten `shlex.quote`; Standard-Deployment-Ziele unverändert |
| R92 (chronologische Backup-Auswahl) | **behoben** (Task 15f.2): Backup-Stempel mit Mikrosekunden-Komponente (`YYYYMMDD-HHMMSS-FFFFFF-<hex>`), damit innerhalb derselben Sekunde chronologisch sortierbar; Sortierschlüssel `(Sekunde, Mikrosekunde, Name)` absteigend, historische Backups ohne Mikrosekunde sortieren als `000000` (dokumentierter Tie-Break); historische Formate bleiben auswählbar; keine Backup-Datenbank, keine mtime-Abhängigkeit |
| R93 (vollständige Rollback-Validierung) | **behoben** (Task 15f.2): Rollback-Kandidaten durchlaufen striktes JSON-Parsing, Struktur-, umgebungsspezifische Endpunkt- und Secret-Validierung wie ein reguläres Deployment; ungültige Kandidaten werden übersprungen, ohne gültiges Backup bricht der Rollback kontrolliert ab (aktuelle Konfiguration unverändert); atomare Wiederherstellung/Rechte/Pre-Save und `--yes` für Produktion unverändert |
| R94 (verschachtelte `_remove`-Direktiven) | **behoben** (Task 15f.2): rekursive Ablehnung von `_remove` in jeder Tiefe (verschachtelte Objekte, Arrays, Objekte in Arrays, mehrfach verschachtelte Kombinationen) über `_assert_no_nested_remove` vor dem Merge; Merge-Semantik unverändert |
| R95 (reproduzierbare Isolation-Installation aus dem Repository) | **behoben** (Task 15f.1): die versionierten Artefakte unter `adapter/deploy/isolation/` ermöglichen die reproduzierbare Installation (README: Install/Update/Rollback); Syntax per `nft -c` auf gpu25 verifiziert; Verhalten isoliert getestet (29 Tests in `scripts/test_isolation_deploy.py`) und per Live-Smoke-Tests bestätigt |
| R96 (Gateway-Staging-Beispiel ohne STT) | **behoben** (Task 15f.1): `gateway/deploy/staging/gateway-config.example.json` um die `/asr`-Route (Upstream `http://10.78.0.10:5092`, `strip_prefix`, `service.asr`, Pool `stt-staging`, 16 MiB, 30 s/120 s) und den `stt-staging`-Pool (30/2/1/2/30 s) ergänzt, passend zur Live-Konfiguration; Feldnamen gegen `gateway/config.go` verifiziert; `/llm`-Route und `llm-staging`-Pool unverändert; keine Keys/Digests |
| R97 (Mic-Wiring ohne Regressionstests) | **behoben** (Task 15f.4): `staging/test_serve_staging.py` deckt das Mic-Wiring ab (`TestMicWiring`, 4 Tests): Script-Tag-Injektion genau einmal bei vorhandenem mic.js, keine Injektion bei fehlendem mic.js, korrekte `data-asr`- und `data-max-seconds`-Attribute, Auslieferung von mic.js und Locale-Katalogen, Ablehnung unzulässiger Asset-Pfade (404), unveränderte normale WebUI-Auslieferung; zwei Subprozess-Läufe von `main()` beweisen das mic.js-Vorhandensein-Gate; keine Frontend-Patches |
| R98 (Voll-Puffering des Request-Bodys vor der Gateway-Authentisierung) | **behoben** (Task 15f.3): `staging/serve-staging.py` leitet Request-Bodies jetzt als Streaming über einen Raw-Socket-Forward weiter — Speicherbedarf unabhängig von der Upload-Größe (kein Voll-Puffern); zentrale Framing-Validierung (genau ein nur aus Ziffern bestehender `Content-Length`; `Transfer-Encoding`, mehrfache oder widersprüchliche Header kontrolliert abgelehnt mit 400 und `Connection: close`); per-service Limits (`/llm` 32 MiB, `/asr` 16 MiB) mit frühem 413 vor dem Body-Read; frühe Gateway-Fehler (401/403/429/503) werden sofort relaiert, ohne erzwungenen Voll-Upload; Upload-Zeit als begrenzte Gesamtdauer (`UPLOAD_TIMEOUT` 120 s, monotone Deadline); `Expect: 100-continue` bewusst nicht genutzt (Plattformproxy-Semantik nicht verifizierbar); Live-Nachweis: 401 nach 2.0 s/100 KiB statt 20.49 s/1 MiB; 21 Tests in `staging/test_serve_staging.py` (Pre-Fix-Nachweis: 7 Failure + 2 Error), Details in `docs/deployment/staging.md` Abschnitt 14 |
| R99 (Staging-Monitor ohne ASR-Ketten-Check) | **behoben** (Task 15f.4): neuer Check `asr_health` (Intervall 60 s) in `monitoring/staging-monitor.py` — authentifiziertes GET `/asr/health` über die Gateway-/asr-Route (`strip_prefix`) zu Parakeets bestehendem GET `/health`, Erwartung 200 + `{"status":"healthy","ready":true}`; keine periodischen Transkriptionen, keine Inferenz, keine neue Health-API; ein erwartetes 401 ohne Key ist ausdrücklich kein Verfügbarkeitsbeweis (der Check trägt immer den Key, ohne Key-Datei `config_error`); Produktionsmonitor unverändert; 6 neue Tests in `monitoring/test_monitors.py` (Suite: 20); live ok (200, 323 ms); Details in `docs/deployment/staging.md` Abschnitt 15.6 |
| R100 (`/asr`-Routing hängt vom mic.js-Vorhandensein ab) | **behoben** (Task 15f.4): `/asr` und `/asr/*` werden bedingungslos zum Gateway weitergeleitet (analog zu `/llm/*`); Authentifizierung, Berechtigungen und Admission bleiben einzige Verantwortung des Gateways; mic.js steuert nur die Mic-UI-Injektion und die `/mic/*`-Asset-Auslieferung; keine zusätzliche Konfiguration; abgedeckt durch `TestAsrRoutingDecoupling` (3 Tests) |
| R101 (ExecStop löschte die Tabelle — ungeschütztes Fenster bei Restart) | **behoben** (Task 15f.1a): `ExecStop` entfernt nur den Marker, die Schutzregeln bleiben bei Stop/Restart aktiv; explizites `ExecReload` für das atomare Apply; fehlgeschlagener Reload erhält die vorher gültigen Regeln (all-or-nothing nft-Transaktion); bewusstes Entfernen der Isolation nur als separater administrativer Schritt im README (`disable --now` + explizites `nft delete table`) |
| R102 (grep-basierte Regelverifikation unvollständig) | **behoben** (Task 15f.1a): die Verifikation prüft jetzt Tabelle/Base-Chain (List-Kommandofehler), die exakte Chain-Zeile (Typ/Hook/Priorität/Policy) sowie die exakte Regelreihenfolge, -anzahl und das Fernoseiner zusätzlichen Regel; nur vorhandene nftables-Ausgabe genutzt (sh+awk+grep), keine neue Dependency |
| R103 (veralteter LLM-Upstream im Gateway-Beispiel) | **behoben** (Task 15f.1a): `192.168.0.37:8886` → `10.78.0.10:8886` (Live-Wert vorher verifiziert); die laufende Gateway-Konfiguration wurde nicht geändert |
| R104 (Boot-Reihenfolge ohne Garantie gegenüber geschützten Diensten) | **behoben** (Task 15f.1a): die Kombination `After=network-pre.target`/`Wants=network-pre.target` gab keine Reihenfolge gegenüber Parakeet/Adapter (beide unter `user@1000.service`) und wurde durch `Before=user@1000.service` ersetzt; `WantedBy=multi-user.target` bleibt; empirische Boot-Timing ~1.5 s vor allen geschützten Bindern; keine weitergehende Garantie (manuelles `nft delete table` bei aktiver Unit wird weiterhin nicht erkannt) |
| R105 (systemd-Boot-Ordering ist keine Erfolgsvoraussetzung für den Parakeet-Start) | **zurückgestellt** (Task 16b): `Before=user@1000.service` ordnet die Isolation vor dem User-Manager, aber ein manuell oder unabhängig davon gestarteter Parakeet-Start ist nicht daran gehindert; Härtung (z. B. ein Start-Gate in `parakeet.service`) ist Aufgabengegenstand von Task 16b |
| R106 (fehlgeschlagene Post-Apply-Verifikation stellt das vorherige Ruleset nicht automatisch wieder her) | **zurückgestellt** (Task 16b): schlägt die Verifikation nach dem atomaren Apply fehl, bleibt das neu installierte Ruleset aktiv (Marker fehlt, Adapter-Gate bleibt fail-closed); eine automatische Wiederherstellung des vorherigen Rulesets fehlt |
| R107 (Upload-Übertragungspausen über dem 2-s-Prüfintervall brechen den Upload ab) | **behoben** (Task 15f.4): CPython-Socket-Dateiobjekte tragen ein sticky `_timeout_occurred`-Flag (empirisch reproduziert: Pause >2 s → `OSError 107`/`BrokenPipeError` trotz `UPLOAD_TIMEOUT`); Fix: im `socket.timeout`-Zweig wird das Client-Dateiobjekt neu erzeugt (`makefile('rb')`), was das Flag löscht — korrekt, weil ein Read-Timeout einen leeren Buffer bedeutet (keine Body-Bytes verloren, kein paralleles Raw-Socket-Lesen); abgedeckt durch `TestUploadPauses` (3 Tests); Live-Nachweis: 3-s-Pause mit ungültigem Key → 401 nach 3,15 s (pre-fix: 502/RST bei ~2,05 s) |
| R108 (Gateway-Schreiben nutzt veraltete Restzeit) | **behoben** (Task 15f.4): die Restzeit wird unmittelbar vor jedem `gw.settimeout`/`sendall` neu berechnet; bei Ablauf kontrolliertes `socket.timeout` (→ 504) mit Ressourcen-Freigabe; der veraltete Wert war nur nach einem Timeout-Zyklus observierbar, daher kein eigenständiger Pre-Fix-Nachweis; abgedeckt durch `TestDeadlineStrictness` (3 Tests: langsamer Client, Gateway-Stall, Folgeanfrage) |
| R109 (`Expect`-Weiterleitung und Interim-Antworten fehlerhaft behandelt) | **behoben** (Task 15f.4): `Expect` wird nicht mehr an das Gateway weitergeleitet (100-continue wird bewusst nie verhandelt); neuer MSG_PEEK-Guard `_pending_response_is_interim` behandelt nur 1xx-Statuszeilen als Interim (Body-Weiterleitung läuft weiter; unvollständige Statuszeilen werden erneut gepeekt; Parse-Fehler konservativ als final); pre-fix empirisch reproduziert (Expect + 3-s-Pause → keine Client-Antwort); abgedeckt durch `TestExpectAndInterim` (2 Tests) |
| R110 (HTTP/1.0-Antworten mit `Transfer-Encoding: chunked` nicht normkonform) | **dokumentiert** (Task 15f.4, nur Dokumentation): der Proxy antwortet HTTP/1.0 (Handler setzt `protocol_version` nie) und nutzt aber Chunked-Framing für Antworten ohne deklarierten Content-Length (SSE-Pfad) — nicht normkonform; ein isolierter HTTP/1.1-Switch wurde bewusst nicht vorgenommen (würde die Verbindungs-Lebenszyklus- und Keep-Alive-Semantik komplett neu validieren lassen); siehe `docs/deployment/staging.md` Abschnitt 15.10 |
| R113 (Theme-Initialisierung vor dem ersten Paint kollidiert möglicherweise mit dem asynchronen Config-Fetch) | **behoben** (Task 17.1): das Theme-Modul wird synchron in `<head>` geladen und wendet gültige gespeicherte Werte vor dem ersten Paint an; der optionale Config-Fetch ist asynchron, blockiert nicht und füllt nur Lücken (fehlende/ungültige Werte), überschreibt gültige gespeicherte Werte nie — wiederkehrende Besucher sehen keinen Light→Dark- oder Skin-Flash; Erstbesucher: erster Paint mit warm/system/navigator, Config füllt danach uiDefaults; abgedeckt durch `website/test/theme.test.mjs` (Pre-Paint- und Flash-Tests) + Screenshot-Abnahme |
| R114 (Die Extraktion muss auch indirekt referenzierte CSS-Variablen und abgeleitete Tokens berücksichtigen) | **behoben** (Task 17.1): abgeleitete Radien (`--radius-sm`..`--radius-4xl`, `--radius-bubble`, `--radius-panel`) und Schatten-Mappings (`--shadow-surface/raised/overlay`, `--shadow-2xs`..`--shadow-2xl`) werden wortgetreu aus dem HyoAI-`@theme inline`-Block extrahiert und unter `:root` neu ausgegeben; abgeleitete Radien folgen damit Skin-Overrides von `--radius`, Schatten-Mappings folgen `--elevation-*`; Validierung bricht bei fehlenden abgeleiteten Tokens ab; abgedeckt durch `website/test/test_build.py` |
| R115 (Die Zuordnung gehashter Font-Dateien darf nicht auf Dateinamen oder Reihenfolge beruhen) | **behoben** (Task 17.2): `website/build.py` parst die `@font-face`-Deklarationen der kompilierten HyoAI-Chunks und leitet aus ihnen (Familie, Stil, Gewicht, Unicode-Range) stabil sortierte lokale Dateinamen ab; die 15 referenzierten woff2-Dateien werden kopiert, keine externen Requests, License-Datei (OFL 1.1 mit Copyright-Hinweisen) ausgeliefert; fehlender Export/Datei → BuildError; Regressionstests in `website/test/test_build.py` |
| R116 (Die Dokumentation widerspricht sich hinsichtlich der Seed-Injektion auf Website-Seiten; die Website darf HyoAI-Einstellungen nicht versehentlich über das Seed-Skript verändern) | **zurückgestellt** (Task 17.8): beide Server seeden derzeit jede `.html`-Antwort (einschließlich künftiger Website-Unterpfade); die pfad-scoped Injektion bzw. der Ausschluss der Website-Pfade ist Aufgabe von 17.8; das Website-Theme-Modul selbst löst keinen Seed aus und schreibt nie (testgestützt) |
| R117 (Die Landingpage verlinkt auf `/`, das Gate würde einen Besucher ohne Key jedoch wieder zurückleiten) | **zurückgestellt** (Task 17.7): die Einstiegslogik von 17.7 muss den Landing→Chat-Link für Erstbesucher so behandeln, dass kein Redirect-Loop entsteht |
| R118 (Das dokumentierte Logo soll aus HyoAI stammen; wir wollen stattdessen unser eigenes SVG) | **behoben** (Task 17.2): das vom Betreiber gelieferte `aibuddy-icon.svg` ist committete Quelle (`website/src/assets/`); der Build überträgt die Geometrie wortgetreu als Inline-SVG mit token-abgeleiteten Farben (siehe `docs/design/website.md` Abschnitt 9.5) inkl. statischer Favicon-Varianten aus derselben Geometrie; keine HyoAI-Logo-Extraktion |
| R119 (Informationsseiten sollen laut Entwurf in neuen Tabs geöffnet werden; das entspricht nicht ganz unserem ursprünglichen Overlay-Konzept) | **zurückgestellt** (Task 17.6): die finale Overlay-Entscheidung (neuer Tab vs. Overlay-Panel ohne Generierungs-Unterbrechung) fällt in Task 17.6 |
| R120 (Der Build kopiert config/config.json vollständig nach website/dist/config.json) | **behoben** (Task 17.2): die lokale Demo-Config ist eine minimale Allowlist-Kopie mit ausschließlich `uiDefaults.skin/theme/lang` (validiert gegen SKIN_IDS/LOCALES/light-dark-system, sonst BuildError); `theme.js` fetcht die originweite `/config.json`, damit ein späteres Deployment ausschließlich die vorhandene originweite Config nutzt — keine zweite produktive Config-Quelle; Regressionstest in `website/test/test_build.py` |
| R121 (Auskommentierte CSS-Deklarationen zählten bei der Token-Validierung als vorhandene Definitionen) | **behoben** (Task 17.2): `_block_names` entfernt Kommentare vor der Namensextraktion; Regressionstest (auskommentierter Pflicht-Token → BuildError) in `website/test/test_build.py`; keine allgemeine CSS-Parser-Bibliothek |
| R122 (Storage-Events lösten die Theme-Auflösung bei jedem LocalStorage-Key aus) | **behoben** (Task 17.2): `theme.js` reagiert nur auf `lc:skin`, `theme`, `lc:locale`, `lc:motion` sowie auf `event.key === null` (localStorage.clear()); sessionStorage-Änderungen und irrelevante Keys werden ignoriert; drei Regressionstests in `website/test/theme.test.mjs` |
| R123 (Asset-Pfade originrelativ und kollisionsfrei gegenüber HyoAI) | **behoben** (Task 17.3): alle Assets unter `/website-assets/`, Seiten referenzieren originabsolute Pfade, Root und verschachtelte Seitenpfade funktionieren identisch; Regressionstests in `website/test/test_build.py` |
| R124 (Konsistenter Sprach-Fallback, keine gemischtsprachigen Seiten) | **behoben** (Task 17.3): vollständige Katalog-Validierung vor Anwendung, Fallback-Kette Locale→Englisch→ausgeliefertes DOM mit korrektem `html lang`, Request-Sequenz-Guard gegen verspätete Antworten; Regressionstests in `website/test/i18n.test.mjs` |
| R125 (Bereinigung veralteter Build-Artefakte) | **zurückgestellt** (Task 17.8): Repository-seitige Bereinigung generierter/veralteter Artefakte bleibt Task 17.8 vorgemerkt |

## 7. Weiterhin offene Backlog-Punkte (bewusst nicht umgesetzt)

- **B02:** Slot-Metadaten (vom Gateway/Adapter gemeldete Slot-Belegung).
- **R57:** Konsolidierung der Konfigurationsinjektion — **erledigt in Task 15d.6**:
  `config/config.json` ist die einzige manuell gepflegte Basis, Umgebungsspezifika
  liegen in `config/<env>.overrides.json`, Generierung/Deployment/Rollback laufen
  über `scripts/config-deploy.py` (Details: `docs/deployment/config-management.md`).
- **P01:** Prefill-/Decode-Interferenz bei parallelen Anfragen.
- **SSH-Tunnel-Härtung:** siehe `ssh-tunnel-hardening.md` (Dokumentation
  nur, autossh-Tunnel unverändert; Deprecation mit Task 16b).
- **CPU-Notfall-LLM:** siehe `cpu-emergency-llm.md`.
- **Statistik-Infrastruktur:** Monitor-Events (`events.jsonl`/`state.json`)
  sind formatstabil; die Statistikseite selbst ist offen.
- **Spätere Benutzerregistrierung und Cross-Key-IP-Limits:** offen; hängt mit
  Abschnitt 3 (Vertrauen in Client-IPs) zusammen.

## 8. Release 0.1.0 — Ablösung der Produktionsinstanz (umgesetzt 2026-12-20; Rest: 0.1.0-9 und Deprecation nach Freigabe)

Ziel: `https://ai.kombrink.page` läuft auf der Staging-Architektur
(diphda-Proxy → wireproxy → Flint-2-Gateway → Adapter → gewell/Parakeet),
die Alt-Instanz (gpu25 `hyoai-serve.py` + autossh-Tunnel) wird danach
abgelöst. Arbeitsweise: jedes Teil bekommt einen eigenen, freigegebenen
Plan; begonnen wird mit der Feature-Parität — ohne 1:1-Portierung, sondern
mit erneuter Prüfung jedes Features auf Bugs und Sinnhaftigkeit (2026-12-19).

| Teil | Inhalt | Status |
| --- | --- | --- |
| 0.1.0-1 | Feature-Parität Alt- vs. Neu-Chain prüfen (Review je Feature, kein 1:1-Port) | Review und Umsetzung erledigt 2026-12-19 (siehe 8.1/8.2); Rest nur noch die Cutover-Teile 0.1.0-2 bis 0.1.0-9 |
| 0.1.0-2 | Gateway-Topologie für zwei Instanzen (Staging/Produkt) inkl. Adapter-Vertrauen und Secret-Handhabung | **erledigt 2026-12-20**: zweite Instanz auf `10.77.0.2:8888` über den bestehenden Tunnel 18888, Secrets pro Instanz (Adapter prüft Secret-Liste), Pools 2/1, Staging-Pool auf 1 gesenkt; Doku `docs/deployment/release-0.1.0-gateway-topology.md` |
| 0.1.0-3 | Neue Produktions-Proxy-Instanz auf diphda (eigener Port, Verzeichnis, Key-Store, Watchdog) | **erledigt 2026-12-20**: `~/ai-buddy-prod/` auf Port 8885 (temporär, ab Cutover 8888), eigener Key-Store und Watchdog; Verifikation grün |
| 0.1.0-4 | Produktions-Keys und Privilege-Profile in den Gateway-Key-Store übernehmen (Kopie, keine Rotation) | **erledigt 2026-12-20**: `keys-prod.json` mit den acht alten Produktions-Digesten im Profil `llm-user` plus `llm-only`-Test-Key für den 403-Pfad (nach der Abnahme-Matrix wieder entfernt) |
| 0.1.0-5 | Produktions-Config-Werte für 0.1.0 (skin, Breite, sampling, tool policies, seedVersion) | **erledigt 2026-12-20**: Werte wie Bestand (skin warm, seedVersion 4), Audio aus, kein MCP-Server, keine Bild-/Audio-Suggestions; Änderungen erst beim Cutover per Seed-Bump |
| 0.1.0-6 | Backend-Switch `ai.kombrink.page` (Blue-Green), danach Tunnel- und Alt-Instanz-Deprecation | **Switch erledigt 2026-12-20** (siehe `docs/deployment/release-0.1.0-gateway-topology.md`, Canary bis 2026-12-22); Deprecation der Alt-Instanz offen bis nach Canary und Freigabe |
| 0.1.0-7 | Monitoring, Backups und Produktionsbaseline-Doku für die neue Chain | **erledigt 2026-12-20**: Monitor um Gate-/ASR-Checks und passive Log-Auswertung erweitert, hostbezogene Backups mit MANIFEST und Restore-Schritten (`docs/deployment/backup-restore.md`), aktuelle Baseline in `docs/deployment/production-baseline.md` |
| 0.1.0-8 | Abnahme-Matrix (Streaming, STT, Auth, Nebenläufigkeit, 12 Skin/Mode, Mobil) und Rollback-Übung | **erledigt 2026-12-20**: Matrix grün (Keys, Privilegien, props, Chat, Stream, long, cancel, STT, Bild-Input, Zeit-Tool, Config, Overlays, Rendering, Theme/Locale); Concurrency-Verifikation grün; Rollback-Übung als isolierte Verifikation (Archive + Runbook geprüft), echte Übung erst mit separater Freigabe |
| 0.1.0-9 | Release-Versionierung 0.1.0 (Tag, Changelog, Doku-Abschlüsse) | offen bis nach Canary-Ende und Betreiberfreigabe |
| 0.1.0-RC1 | Irreführende Modell-Fehlermeldungen bei ungültiger oder fehlender Konfiguration (RC1-Untersuchung) | **erledigt 2026-12-20**: `modalities.audio` als Boolean, Validator lehnt nicht-Boolean-Werte vor dem Fernschreiben ab, Regressionstests gegen das HyoAI-Schema; Ausrollung Staging und Produktion (semantische Gleichheit nachgewiesen); Upstream-Issue-Entwurf zurückgestellt (8.7) |
| 0.1.0-BOOT | Boot-Garantie für gpu25 und Flint 2 ohne echten Reboot | **erledigt 2026-12-20**: Boot-Pfade inventarisiert und simuliert (gpu25-Units und Flint-2-Gateways gestoppt und boot-gemäß gestartet, Chain grün); `strata.service` für den Boot deaktiviert (`qwen4-35b.service` trägt 8890); Wireproxy-Cron-Guard auf diphda; Details in `docs/deployment/release-0.1.0-gateway-topology.md` |
| 0.1.0-LOG | Lückenloses Logging: BeaverNet-Request-Id-Throughput, Statuscodes im Proxy-Log, Log-Dauerhaftigkeit (In-Place-Kürzen, Gateway-Log-Datei) | **offen** — nach dem nächsten Analysetask; Befund und Vorschläge in 8.8 |
| IMG-02 | Bildgenerierung als Toolcall: Teveration 2 (CPU, gpu25) statt FLUX, Route /images, /img-Persistenz mit Retention, Frontend-Tool als asynchrones Hintergrund-Job | **geschlossen (2026-12-23)** — Staging und Produktion live; Kapitel in `docs/deployment/release-0.1.0-gateway-topology.md`; Isolation-Regeln für 8188 warten auf den Operator-Schritt |
| R120 | Model-Discovery-Isolation: Route `/llm/v1/models` auf eigenem leichtgewichtigem Pool, damit Healthcheck-Probes nicht mehr hinter gesättigten Inferenz-Pools in der Queue landen | **deployed (2026-12-27)** — Staging 20:42:18Z, Produktion 20:44:52.852Z; Regressionstests inkl. Unterpfad- und Privileg-Prüfung; Details in `docs/deployment/release-0.1.0-gateway-topology.md`; 48-h-Canary läuft |
| R121 | Adapter-Refusal-Handling: `RefusalResponse` ersetzt die inline-`Refusal`-Klasse ohne `headers`/`read(size)`; Refusals erreichen den Client mit Status, Struktur und R110-Logzeile | **deployed (2026-12-27)** — geteilter Adapter-Neustart 20:44:04.292Z (freigegeben), R100 unverändert (kv-Budget-md5 gleich); Adapter-Suite grün (210) |
| R130 | Reserved-Growth-Shadow-Evaluation: native Reservierungsformel (`base − reserved_growth_tokens`, aufgerundet) parallel zur R100-Formel, nur geloggt, nicht angewendet; fehlende/ungültige Metrik unterschieden, `reserved_growth_bytes`/`reserved_tokens`/`shadow_raw_cap`/`shadow_effective_cap`/`admitted`/`shadow_admitted` in der Budget-Zeile | **deployed (2026-12-28)** — geteilter Adapter-Neustart 2026-12-28T09:42:28.775Z (freigegeben, Backup `kv_budget.py.pre-r130-20261228-094219`), Shadow-Logging verifiziert (`shadow=same` bei `reserved_growth_bytes=0` im Leerlauf); Adapter-Suite grün (227); 24–48-h-Datenerhebung unter realer BeaverNet-Last läuft; alternative Formel nicht aktiviert |
| R132 | Unified Request Telemetry (P3): tatsächliche `prompt_tokens`/`cached_tokens`/`completion_tokens` passiv aus der nativen API-Usage in den Adapter-Abschlusszeilen erfassen (R131-Evidenz: heute nur Gewell-Journal-Quelle), Request-/BeaverNet-ID gemäß R110, fehlende Usage explizit markiert, Antwort- und Streaming-Semantik unverändert, Persistenz nur auf gpu25, Telemetriefehler blockieren Requests nicht; Grundlage für die künftige AI-Buddy-Statistikseite | **geplant** — Umsetzung nach Abschluss des R130-Canarys (24–48 h); nur Backlog-Eintrag, keine Implementierung |

### 8.6 Zurückgestellte Funktionen für Release 0.1.0 (bewusst nicht umgesetzt)

- **Bildgenerierung und Backend-Auswahl:** MCP-Server `images`, `/img`,
  `/imgview` und die Bild-/Audio-Suggestions fehlen in der neuen Chain;
  Reaktivierung nur per expliziter Basis-Config-Änderung (`mcp`-Server,
  Suggestions) und Freigabe des flux/strata-Backends.
- **Website-Redesign:** offen (`docs/design/website.md` bleibt die Planung).
- **Öffentliche Statistikseite und Hardware-Monitoring:** Monitor-Events sind
  formatstabil; Seite und Langzeitaggregation offen (siehe 8.5).
- **E-Mail-basierte Registrierung:** offen (private Launch mit Keys).
- **Kapazitätsbegrenzung der öffentlichen Beta:** offen; die Pools begrenzen
  derzeit pro Instanz.
- **Key-Lifecycle, Ablauf und Renewal:** offen; Keys sind unverändert gültig,
  keine Rotation.
- **Cross-Key-IP-Limits:** offen; heute nur Per-IP-Fair-Share pro Pool.
- **Android-App/PWA:** offen.
- **Orchestrator-Integration:** offen.
- **Agentische Websuche und Deep Research:** offen.
- **CPU-Notfall-LLM:** offen (`cpu-emergency-llm.md`).
- **Verbleibende technische Review-Punkte:** soweit nicht migrationskritisch
  offen (z. B. B02 Slot-Metadaten, P01 Prefill/Decode-Interferenz).
- **Gewell-Cache-Langzeitbeobachtung:** offen; Issue-Entwurf für Upstream aus
  Task 17.Y bleibt unveröffentlicht.

### 8.7 Upstream-Issue-Entwurf RC1 (zurückgestellt, 2026-12-20)

Die RC1-Untersuchung zu den irreführenden Modell-Fehlermeldungen („Dieses
Modell ist nicht mehr in der Konfiguration. Wähle ein anderes.“ und „Kein
Modell verfügbar: config.json-Datei prüfen …“) ergab einen lokalen
Config-Fehler — der String `"off"` in `modalities.audio` gegen das
Boolean-Schema von HyoAI — und Upstream-Schwächen bei der Fehlerdarstellung.
Der lokale Teil ist am 2026-12-20 behoben (`config/config.json`, Validator
lehnt nicht-Boolean-Werte vor dem Fernschreiben ab, Regressionstests prüfen
die generierten Configs gegen das HyoAI-Schema). Der Issue-Entwurf für den
upstream-Anteil wird hier dokumentiert; Veröffentlichung und Upstream-PR
bleiben per Betreiberentscheid zurückgestellt.

> **Title:** Config validation failure is reported as "model no longer in
> configuration" and hides the offending field
>
> **What happens:** `normalizeConfig` validates the whole config with a
> single `safeParse`. One malformed field — e.g. `"modalities": {"audio":
> "off"}` (string instead of boolean) — fails the entire config, `entries`
> stays empty, and the UI shows "Kein Modell verfügbar: config.json-Datei
> prüfen…" (fair) plus, in the composer, "Dieses Modell ist nicht mehr in
> der Konfiguration. Wähle ein anderes." — which is misleading: the model
> **is** in the config; the config failed validation. The stored
> `configError` is only visible in the settings dialog, and the settings
> form silently misreads non-boolean capability values as "auto" and drops
> them when any override is saved.
>
> **Expected:** a config validation failure should surface as a config
> problem at the place it hurts (empty state and composer), naming or at
> least distinguishing it from a missing model; ideally one malformed model
> entry should not invalidate the remaining config (per-entry handling,
> like `mcpServers`).
>
> **Proposal:** when `configStatus` is `error` or `missing`, render the
> config health detail (`selectConfigHealth`) instead of
> `availability.reasonMissing`; optionally validate each model entry with
> its own `safeParse` and flag only the bad entry.

### 8.1 Feature-Parität: Review-Befund (2026-12-19)

Festgestellt gegen `proxy/hyoai-serve.py` (Alt) und `staging/serve-staging.py`
sowie den Frontend-Verbrauch (`lib/api/`, `lib/tools/support.ts`):

| Feature | Alt-Chain | Neu-Chain | Befund |
| --- | --- | --- | --- |
| `/llm`-Weiterleitung, SSE | Proxy, zeilenweises Chunking | Gateway + Adapter, Pufferung behoben (B04) | parity, Bug-frei |
| Auth für `/llm`, `/asr` | Proxy-Key-Gate (401) | Gateway als einzige Authz-Instanz (401/403), Adapter-Privilege | parity, neues Modell sinnvoll |
| `/props`-Synthese (ctx, slots, toolCalls) | synthetisiert, no-store, TTL | **der Adapter synthetisiert es bereits** (Blockade vor der Weiterleitung, R74: `min(--ctx, physikalische Horizon)` aus gewell-`/metrics`, TTL-Cache, Alias aus `/v1/models`) | keine Lücke; der erste Befund (nur Gewell geprüft, nicht der Adapter) war irrtehrend; ein kurzfristiger Proxy-egenstand wurde als redundante Doppellogik wieder zurückgebaut |
| max-tokens-Injektion + Budget-Retry | injiziert Cap, Retry mit Cap/4 und 256 bei Budget-400 | Adapter-Budget-Modus (cap/ceiling/fallback) und eigene streng fallende Cap-Leiter bei Budget-Ablehnung | Alt-Proxy-Retry ist durch die Adapter-Leiter ersetzt; kein Code-Change, der Alt-Proxy behält seine Schleife bis zum Cutover |
| System-Prompt serverseitig | injiziert in jeden Chat-Completion | entfällt; Seed schreibt Prompt clientseitig in `lc:settings` | bewusst weglassen (Browser besitzt den Prompt) |
| Stream-Pacing | optional, Produktion läuft mit 0 | fehlt | entfällt (SSE-Zeilenlesen ersetzt den Bedarf) |
| `/asr` + Upload-Limit + Gate | ja | ja (Gateway-Gate) | parity |
| `/mic` + mic.js | ja | ja | parity |
| Audio-Transkription im Chat (`input_audio`) | transkribiert vor Weiterleitung | fehlt; Parts gehen ungeprüft an das Textmodell | **Lücke** oder bewusster Scope-Entschluss |
| `/mcp` + Bildgenerierung (Flux) + imgview | ja, inkl. Rate-Limit 6/h/IP und exempt-IPs | ja (Teveration-Toolcall, IMG-02, 2026-12-23); Rate-Limit 6/h/IP fehlt weiterhin | **geschlossen durch IMG-02**; FLUX/fluxctl zurückgestellt, Alt-Chain bleibt Rollback-Pfad |
| Static, `/config.json`, Seed-Injektion | no-store überall | immutable für gehashte Assets, Seed-Merge-Fix 2026-12-19 | Neu-Chain verbessert Cache-Verhalten |

### 8.2 Umsetzung der Feature-Parität (2026-12-19)

- **P1 `/props`:** keine Code-Änderung nötig — die Kette liefert echte Werte
  über den Adapter (siehe 8.1). Die im Review zuerst vorgesehene Synthese im
  neuen Proxy wurde implementiert, als redundant erkannt und wieder
  zurückgebaut; `staging/serve-staging.py` und seine Suite stehen damit auf
  dem Stand vor dem Versuch (36 Tests grün).
- **P2 Audio:** die Staging-Config setzt für die Modell-Einträge
  `modalities.audio: "off"` (Backup `hyoai-config.json.pre-audio-off-*`,
  0600); das Attach-Menü deaktiviert den Audio-Eintrag damit über die
  bestehende Frontend-Logik (`fromCapability` → `audioBlocked`). Die
  Audio-Suggestions fehlen in der Staging-Config ohnehin.
- **P3 Bildgenerierung:** zurückgestellt für 0.1.0. Die Staging-Config trägt
  weder den MCP-Server `images` noch Bild-/Audio-Suggestions; die
  Produktions-Config behält sie bis zum Cutover (Teil 0.1.0-5/6), wo sie
  dieselbe Bereinigung erhält.
- **P4 Retry-Verifikation:** der Adapter führt bei Budget-Ablehnung eine
  streng fallende Cap-Leiter; die Alt-Proxy-Schleife (Cap/4, 256) ist damit
  konzeptionell ersetzt und wird beim Cutover stillgelegt, nicht portiert.

### 8.3 Entscheidungen zur Gateway-Topologie (2026-12-20, Teil 0.1.0-2)

- **Zwei Gateway-Instanzen auf Flint 2:** die bestehende Instanz auf 9100
  (Staging) und eine Produktions-Instanz (vorgesehener Port 9101) mit
  eigener Config, eigenem Key-Store und eigenen Pools. Da beide Instanzen
  dieselbe Host-IP 10.78.0.1 gegenüber dem Adapter haben, bleibt das
  Adapter-Vertrauen (`--trusted-gateway`, eine Secret-Datei) unverändert.
- **Gateway-Secrets pro Instanz:** getrennte Secret-Dateien je Instanz;
  explizites Teilen einzelner Secrets bleibt als Option offen.
- **Pools:** Produktions-Pool `max_concurrent` 2 (entspricht Gewell
  `--max-batch 2`), Staging-Pool `max_concurrent` 1 (llm-staging von 2 auf
  1 senken), damit Staging-Last die Produktions-Concurrency nicht frisst.
- **Wireproxy:** zwei TCP-Tunnels, einer je Umgebung — der bestehende
  18889 für Staging und ein neuer Forward für die Produktions-Instanz.
  Der autossh-Reverse-Tunnel gpu25→diphda wird erst beim Cutover entfernt,
  nicht vorher (er ist bis dahin der Produktions-Eintritt und der
  Rollback-Pfad). Der bestehende Tunnel 18888→Flint 2:8888 ist im Plan
  zweckmäßig zu klären.
- **Asr-Route:** entschieden (2026-12-20): Option A — Gateway-Route mit
  `required_privilege: service.asr` und `max_body_bytes` 16 MiB (konsistent
  zu Staging); die Alt-Proxy-Headroom von 64 MiB wird nicht mitgenommen,
  weil 0.1.0 Audio-Attachments ausschließt und `/asr` damit nur Mic-
  Aufnahmen trägt (60 s ⇒ wenige MiB). Unauthentifiziertes `/asr` bleibt
  am Gateway 401; `mic.js` holt den Browser-Key aus `lc:config` und
  verlangt sonst die Eingabe unter Settings → Models.

### 8.4 Asr-Route: Gateway-Route vs. Proxy-Gate

**Gateway-Route (`/asr` → 10.78.0.10:5092, `service.asr`):**

- Plus: ein Authz-Punkt (Gateway), ein Key-Pfad — der Browser-Key mit
  `service.asr` bedient `/llm` und `/asr`; keine Code-Änderung, nur Config;
  Staging-Muster bewährt; Body- und Timeout-Limits sowie der eigene
  Stt-Pool über die Gateway-Config.
- Minus: der Produktions-Key muss `service.asr` tragen; `max_body_bytes`
  muss bewusst gesetzt werden (Staging 16 MiB, Alt-Proxy erlaubte 64 MiB);
  ASR umgeht den Adapter (keine Adapter-Telemetrie für Audio, vernachlässigbar).

**Proxy-Gate (neuer Proxy gattet `/asr` mit `keys.json` und leitet zu
Parakeet, umwegig zum Gateway bzw. ohne Privileg-Prüfung):**

- Plus: folgt dem Alt-Proxy-Vorbild (413-Limit, Content-Type-Forwarding);
  die Gateway-Config bleibt minimal.
- Minus: zwei Authz-Punkte — derselbe Browser-Key müsste in beiden Stores
  hinterlegt oder das Gate auf einen der beiden Stores relaxed werden
  (Lektion `/props`: der Browser-Key ist der Gateway-Key, nicht der
  Proxy-Store-Key); ein Forward direkt zu Parakeet von diphda aus bräuchte
  einen dritten Wireproxy-Tunnel (diphda kennt nur Flint 2 als WG-Peer) und
  widerspricht der Zwei-Tunnel-Entscheidung; der Stt-Pool liefe leer; die
  alte `_asr`-Logik wäre Proxy-Code zu pflegen.

**Parakeet perspektivisch auf Uberspace:** unter Option A ist der Umzug eine
reine Config-Änderung — der Upstream der Route wird die WG-Adresse von
diphda (10.77.0.1) und der Parakeet-Port, erreichbar über den bestehenden
WireGuard-Tunnel; Gating, Pool und Limits bleiben unverändert. Option B
verliert dann zwar den Nachteil des dritten Tunnels (der Proxy erreicht
Parakeet lokal), behält aber die zwei Authz-Punkte und den Proxy-Code-Pfad,
also bleibt auch bei dieser Platzierung A die bessere Option.

### 8.5 Monitoring-Folge: Langzeitaggregation der Inferenz-Metriken (0.1.0-FINAL, Teil 5)

Der Produktionsmonitor prüft seit 2026-12-20 fünf Checks (WebUI, HTTPS,
authentifizierter LLM-Endpunkt, Gate ohne Key, authentifizierter ASR-Health)
und passive Log-Auswertung (`log_stats` je Sample-Event: Request-Anzahl,
4xx/5xx aus dem Proxy-Serverlog). Nicht auswertbar bleibt von diphda aus:
Queue-Wartezeit, Prefill-/Decode-Geschwindigkeit, tokengewichtete
Cache-Hit-Rate und Betriebsdauer der Inferenz-Engine — Gewells `/metrics`
ist auf gpu25 nur loopback erreichbar und die Gateway-Logs liegen im
logd von Flint 2. Eine Langzeitaggregation (z. B. ein kleiner Metrics-
Endpunkt am Adapter oder ein Export nach diphda) ist bewusst nicht
umgesetzt und bleibt offen; keine öffentliche Statistikseite, keine
Statistik-Datenbank.

### 8.8 Befund 502/503 und lückenloses Logging (2026-12-23, Fix offen)

Befund der Ursachenforschung zu den HTTP-502/503-Fehlern im produktiven
Pfad seit 22.12.2026 (BeaverNet routet `ai.kombrink.page/llm/v1` mit
eigenen Rate-Limits, >100 User):

- **503:** Adapter-KV-Budget-Gate (`adapter/inference_adapter.py:163`,
  `BUDGET_ERROR_STATUS` → 503): freies KV reicht zur Entscheidungszeit
  nicht für Prompt plus benötigtes Output-Budget. 160 Fehler seit 22.12.
  mit Burst-Fenstern 22.12. 20–23 h, 23.12. 0–1 h und 4–7 h; Beispiel
  23.12. 07:45:35: `prompt~=36657 free~=30247 horizon=105216 running=0
  eff=0 reason=kv-budget-insufficient` → 503. `free` stammt aus
  Gewell-`/metrics` (`adapter/kv_budget.py:66-68`); `running=` trat nur
  als 0/1 auf, Paralleltität ist also nicht die Ursache; Gewell selbst
  lehnte null Requests ab. Unmittelbare Ursache: `free` < Prompt +
  Output-Budget; zugrunde liegend: KV-Kapazität 105 216 Tokens (3,2 GB)
  für Long-Context-Last zu klein, Cache-Belegung schrumpft `free` auch
  im Idle-Zustand, Gate schlägt sofort fehl statt zu warten.
- **502:** Gateway-`bad_gateway` (`gateway/main.go:89`, :382) bei
  Upstream-Fehlern ohne Timeout — beobachtete Fenster sind die
  Adapter-Neustarts 23.12. 07:55:35 und 08:45:43; zusätzlich Proxy-502/504
  (`staging/serve-staging.py:913-915, :1050-1063`) bei Tunnel- oder
  Gateway-Ausfall (Flint-Reboot-Fenster 23.12. 09:34–09:36). 504/429 im
  verfügbaren Log-Fenster nicht beobachtet.
- **Scheduler-Umgehung:** die Legacy-Kette `hyoai-proxy` leitet
  `/chat/completions` direkt an den Adapter (`proxy/hyoai-serve.py:1169`)
  und umgeht Gateway-Pool und Fair-Share; direkte Adapter-Probes auf
  10.78.0.10:8886 ebenso; statische Routen haben kein Pool. Das
  KV-Budget-Gate umgeht die Scheduler-Admission orthogonal: admitted
  Requests können bei `running=0` sofort 503 bekommen.

Logging-Lücken, die die Beweislage selbst betreffen:

1. Der Proxy loggt nur Zeit, Methode und Pfad (`serve-staging.py:557-562`,
   R38) — keine Statuscodes, keine Header.
2. Gateway-Logs liegen nur im logd-Ringpuffer von Flint 2 (~20 min).
3. Der Watchdog kürzt `server.log` per `tail > tmp && mv`
   (`watchdog.sh:68-73`): der `mv` tauscht das Inode, der laufende Proxy
   schreibt in das alte Inode weiter — die sichtbare `server.log` friert
   beim letzten Kürzen ein (22.12. 20:04); das Live-Log liegt unter
   `/proc/<pid>/fd/1`.
4. `X-BeaverNet-Request-Id` wird in keiner Komponente gelesen oder
   geloggt — ID-Korrelation ist heute unmöglich, nur Zeitstempel.

Vorschläge in Priorität:

1. **P1** `X-BeaverNet-Request-Id` am Proxy durchreichen und im
   Gateway-Logfeld sowie in der Adapter-Budget-Zeile mitschreiben;
   Statuscodes im Proxy-Log opt-in ergänzen (R38-Privacy respektieren).
2. **P2** KV-Kopf für Long-Context: Kapazität/`n_ctx` erhöhen oder
   Eingriffsobergrenze pro Request; Cache-Trimming für idle Blöcke;
   Entscheidung, ob das 503-Gate begrenztes Warten bekommt statt
   sofortigem Fehlschlag (Semantik nach R73).
3. **P3** Rate-Limit pro Key/IP gegen BeaverNet-Bursts am Gateway.
4. **P4** Adapter-Neustarts health-/drain-gated ausrollen; keine
   Blind-Retries für POST im Gateway.
5. **P5** In-Place-Kürzen ohne Inode-Tausch; Gateway-Log zusätzlich als
   Datei persistieren.
6. **P6** Bedeutung von 429/503/504 und das fehlende `Retry-After` für
   BeaverNet-Betreiber dokumentieren.

Reihenfolge (Betreiber, 2026-12-23): zuerst ein weiterer Analysetask
(wird noch benannt), dann das lückenlose Logging (P1 + P5), danach
P2–P4 als Entscheidungen und P6 als Doku. Bis dahin keine Code- oder
Konfigurationsänderungen an diesem Paket.

Umsetzung P1+P5 (R110, 2026-12-23, offline abgeschlossen): die interne
Request-ID wird am Proxy erzeugt und über vertrauenswürdige Hops
weitergereicht; die externe BeaverNet-ID wird separat validiert
(Längen- und Zeichensatzlimit) und als `beavernet_request_id` geloggt;
ISO-8601-UTC-Millisekunden-Zeitstempel in Proxy-, Gateway- und
Adapter-Logs; Status und Gesamtlaufzeit nach Request-Abschluss inklusive
Streaming-Abbrüchen; rotierendes Request-Log mit konfigurierbaren Limits
(statt destruktiver Truncation); UDP-Syslog-Receiver auf gpu25 (nur
Backend-Adresse) plus OpenWrt-Remote-Syslog; Monitor-Parser erkennt altes,
übergehendes und neues Format. Alle Suiten grün; der Rollout (gemeinsame
Neustarts, uci-Log-Weiterleitung, Receiver-Start) steht hinter der
Befund-Freigabe des Betreibers. P3, P4 und P6 bleiben offen.

Umsetzung P2-Verfeinerung (R100, 2026-12-23): die Budgetbasis in
`adapter/kv_budget.py` ist jetzt `free + reclaimable`, begrenzt auf die
physikalische Kapazität in Tokens; fehlende oder ungültige Metriken
bleiben 0 und damit rückwärtskompatibel; Margins, Divisor
(`running + 1`) und HTTP-Semantik (400/503) unverändert; die Logzeile
zeigt `free~=`, `reclaim~=` und `base~=`. Neun Regressionstests
(Idle-Cache, Paralleltität, gleiche Momentaufnahme, fehlende/ungültige
Metriken, Clamp, Logzeile) grün (88 Tests); Staging deployed und verifiziert 2026-12-23 (Budgetzeile mit neuer
Basis, keine 503); Produktionsrollout erst nach Betreiberfreigabe.
