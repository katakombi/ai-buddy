# Task 17.Xb: AI-Buddy-Logo-Backport in die Produktion

Stand: 2026-12-15, Branch `develop`. Dieses Dokument hält den produktiven
Backport des AI-Buddy-Logos in die Begrüßungsansicht von HyoAI nachvollziehbar
fest: ermittelten Codestand, Backport-Patch, Deployment- und Rollback-Pfad
sowie die Smoke-Testergebnisse. Die Produktionsmigration auf die neue
Gateway-Architektur bleibt ausdrücklich zurückgestellt.

## 1. Ermittelter produktiver Codestand

- Die Produktions-Artefakte unter `~/hyoai/out` auf gpu25 wurden als Build
  aus Repo-Commit `3cb472e` („Brand frontend page title as AI-Buddy",
  2026-12-14 21:00) ermittelt: die Chunk-Mengen von `out/_next/static/chunks`
  sind identisch zu einem lokalen Build aus `3cb472e`, und `index.html`
  unterscheidet sich byte-identisch bis auf die zufällige Next-Build-ID im
  Runtime-Skript (`"b":"…"`).
- Der Git-Checkout unter `~/hyoai` auf gpu25 (Branch `add-german-locale`,
  HEAD `1e28348`) ist eine alte, für die aktuellen Artefakte nicht genutzte
  Upstream-Lineage und wurde nicht verändert.
- `frontend/` ist zwischen `3cb472e` und `5775639` unverändert; der
  Frontend-Diff von `725f867` gegenüber `3cb472e` umfasst ausschließlich die
  drei Logo-Dateien (+160 Zeilen).

## 2. Backport-Patch

- `config/patches/ai-buddy-logo-17xb.patch` (192 Zeilen) ist der
  Frontend-Diff `3cb472e..725f867` und folgt der Präzedenz von
  `config/patches/ai-buddy-title.patch`.
- Verifiziert: auf einem temporären Worktree bei `3cb472e` appliziert ergibt
  der Patch einen Frontend-Baum, der identisch zum Frontend-Baum von
  `725f867` ist (Abweichung nur um die in `frontend/.gitattributes` als
  `export-ignore` geführten Metadateien). Damit ist der Patch äquivalent zum
  Cherry-Pick von `725f867` auf den Produktions-Codestand.
- Übernommen wurden ausschließlich Logo-Komponente, ihre Tests und die
  Zwei-Zeilen-Einbindung in `ChatEmptyState.tsx`; keine weiteren Änderungen
  aus `develop`.

## 3. Build und Tests

- Build aus dem `725f867`-Baum (identisch zu Produktions-Codestand plus
  Patch) mit `npm run build`; bestehende Testsuite `npx vitest run`:
  929 Tests in 80 Dateien grün.
- Zwölf Skin-/Modus-Kombinationen erneut per Headless-Chromium verifiziert
  (Logo mit drei gemalten `use`-Elementen, eindeutige/auflösbare IDs,
  rasterisierte Fills paarweise unterscheidbar, korrekte `data-skin`/`dark`-
  Attribute): 12/12 ok.
- Conversations-Gegenprobe: mit gesiteter Unterhaltung (`lc:convs` plus
  lz-string-komprimiertes `lc:conv:*`) rendert die Antwort ohne Logo
  (`logoAbsent=true`).

## 4. Produktions-Deployment (ausdrücklich genehmigt)

- Sicherung vor dem Austausch: `tar -czf ~/out.pre-17xb-20261215-233852.tar.gz
  out` auf gpu25, Rechte 0600 (3.588.904 Bytes).
- Austausch nur der statischen Artefakte: neues `out/` per tar **über** das
  bestehende `~/hyoai/out` entpackt, ohne Löschungen — offene Sitzungen behalten
  ihre alten (hash-benannten) Chunks, die weiterhin ausgeliefert werden
  (Gegenprobe 200 auf einen alten Chunk).
- Keine Änderungen an Runtime-Konfiguration, Seed-Injection, Systemprompt,
  Tool-Konfiguration oder Benutzereinstellungen; keine Neustarts und keine
  Eingriffe an Gateway, Proxy oder Inferenz-Engines (`hyoai-serve.py` liest
  die statischen Dateien pro Request mit `no-store`).
- Prüfwerte nach dem Deployment: `index.html` auf gpu25 mit MD5
  `61061d8369117af97c48256132ac71e6` (lokaler Backport-Build);
  `https://ai.kombrink.page/` liefert das Logo-`aria-label` aus; Staging
  (48.772 Bytes) und aibuddy4.me (5.003 Bytes) unverändert.

## 5. Rollback-Pfad

Auf gpu25, ohne Dienst-Neustart:

```
tar -xzf ~/out.pre-17xb-20261215-233852.tar.gz -C ~/hyoai
```

Das tar-archiv enthält den Pfad `out/…` und überschreibt damit die neuen
Artefakte wieder mit den vorherigen. Bereits ausgelieferte, neue
hash-benannte Chunks bleiben als verwaiste Dateien liegen und werden von der
altsituation nicht referenziert; sie können später entfernt werden. Danach
`https://ai.kombrink.page/` erneut prüfen (Logo fehlt wieder, alte Chunks 200).

## 6. Smoke-Testergebnisse (2026-12-15)

- Produktions-UI erreichbar (200), Logo ausschließlich zentral oberhalb der
  Begrüßung (Screenshot geprüft, Warm/Light).
- Chat und SSE über gpu25-Loopback mit produktivem Schlüssel (Schlüssel nur in
  einer 0600-curl-config, nie in argv oder Outputs): Streaming mit 4 `data:`-
  Ereignissen, Nicht-Streaming 200 mit Antwort „ok".
- STT: mit lokal mit `espeak-ng` synthetisiertem Deutsch-Wav über
  `/asr/v1/audio/transcriptions` Transkription „Guten Tag, dies ist ein
  Smoketest.“ — Kette Parakeet-Serving und Gateway-Proxy funktionieren.
- Authentifizierung unverändert: `/llm/v1/models` ohne Schlüssel 401.
- Bildgenerierungs-Integration unverändert: injizierte Tags `mic.js` (mit
  `data-asr`), `imgview.js` und die Seed-Skripte im ausgelieferten HTML;
  bestehende Einschränkungen der Bildgenerierung wurden nicht angefasst.
- Produktionsmonitor (diphda, `prod-monitor.py`) nach dem Deployment grün:
  `api` ok (401 als erwarteter Gate-Test), `https` ok, `ui` ok.
- Laufende Unterhaltungen bleiben client-seitig in `localStorage` unberührt;
  alte Chunks bleiben ausgeliefert (siehe Abschnitt 4).
- Temporäre Testdateien (`smoke-17xb.*`) auf gpu25 gelöscht.

## 7. Verbleibende Einschränkungen

- Task 17.3a (öffentliche Website) und die Produktionsmigration auf die neue
  Gateway-Architektur bleiben pausiert.
- Der alte Git-Checkout unter `~/hyoai` auf gpu25 ist weiterhin veraltet und
  wird für Backports nicht mehr als Quelle verwendet; Backports laufen über
  Patch-Dateien aus dem Repo.