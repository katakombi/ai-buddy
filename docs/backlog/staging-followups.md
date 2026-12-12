<!-- pi-language: de -->
# Backlog: Staging-/Infrastruktur-Follow-ups (dokumentiert, NICHT implementiert)

Status: reine Dokumentation aus Task 14b–15c. **Keine Implementierung, kein
Prototyp, keine Aktivierung** — diese Datei sammelt bewusst nicht umgesetzte
Härtungs- und Optimierungspunkte für eine spätere, bedarfsgesteuerte Bewertung.
Das CPU-Notfall-LLM ist separat dokumentiert (`cpu-emergency-llm.md`).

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

- **Ist-Zustand:** Die Strecke Flint-2-Gateway → gpu25-Adapter
  (`192.168.0.37:8886`) läuft als unverschlüsseltes HTTP über das LAN. Der
  Shared Secret (R45) authentifiziert die Anfrage, ist aber auf dem LAN mitlesbar.
  Aktuelle Gegenmaßnahmen: Shared Secret, Quell-IP-Prüfung
  (`--trusted-gateway 192.168.0.76`), LAN-only-Bind, keine WAN-Freigabe.
- **Möglich (später):** TLS am Adapter (selbstcontained, empfohlen), WireGuard für
  die Strecke (Betreiberfreigabe nötig, bewusst nicht in Task 15b), ufw-Isolation
  auf gpu25 (nur teilweise Härtung — über Flint 2 gerouteter Verkehr erscheint als
  `192.168.0.76`).
- **Warum nicht jetzt:** Die WAN-Masquerade entwertet das Quell-IP-Vertrauen
  (`staging-gateway-adapter.md` § 9.2), daher ist der Shared Secret die eigentliche
  Garantieleiste; siehe auch `adapter/README.md` (R52-Abschnitt) und
  `staging-gateway-adapter.md` § 10.9.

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

## 4. Gewell-SSE-Pufferung

- **Ist-Zustand:** Gewell puffert die gesamte SSE-Antwort bis zum Ende der
  Generierung (kein inkrementelles Token-Streaming). Folgen: eine
  Client-Cancellation mitten im Stream ist nicht beobachtbar (dokumentierte
  Einschränkung — die Abnahme stützt sich auf den Mock-`client_gone`-Beweis aus
  Task 15b), und die Streaming-Granularität wird von Gewell bestimmt.
- **Möglich (später):** Gewell auf inkrementelles Streaming umstellen
  (Upstream-Änderung, außerhalb der AI-Buddy-Komponenten); erst dann echte
  Mid-Stream-Cancellation und Token-Streaming.
- **Warum nicht jetzt:** Gewell ist eine fremde Upstream-Komponente; die
  Pufferung ist dokumentiert (`staging-gateway-adapter.md` § 5.1) und hat keine
  Funktionskorrektheit zur Folge, nur Latenz- und Observierbarkeits-Einschränkungen.