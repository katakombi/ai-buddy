<!-- pi-language: de -->
# R214 — Bildgenerierung: Shimmer statt Fallback-Link

<!--
Dieser Bericht dokumentiert die Korrektur der /img/-Retry-Logik im
Frontend: Shimmer-Pill während der Generierung und ein Retry, der
das Bild automatisch inline anzeigt. Er ist secretfrei.
-->

## 0. Zusammenfassung

**Status: ABGESCHLOSSEN.** Der Retry in `BlockedImage` gab bei
`attempt=3` vorzeitig in den Fallback-Link auf („Bild nicht geladen:
`/img/…`"), obwohl die Datei schon gespeichert war. Neu ist eine
`PendingImage`-Komponente mit Shimmer-Pill und großzügigem Backoff
(20 Versuche, letzter Delay wiederholt). Deployed nach PROD und Staging.

## 1. Befund (Bild `747168ee…`, 2027-01-01 10:44–10:45 UTC)

- `GET /img/747168ee….png` → 404 um 10:44:51, 10:44:56 (+5 s),
  10:45:11 (+15 s). Die Datei wurde um 10:45:22 gespeichert.
- Der vierte Load wurde nie versucht: `exhausted = attempt >=
  IMG_RETRY_DELAYS_MS.length` wertete `attempt=3` bereits als
  erschöpft und rendete den Fallback-Link. Der 200er um 10:45:47 war
  der manuelle Klick auf diesen Link.
- Zusätzlich zeigte der `<img>` während der Wartezeit das
  kaputte-Bild-Symbol statt eines Ladezustands.

## 2. Fix (`frontend/`)

- `components/markdown/MarkdownRenderer.tsx`: neue `PendingImage`-
  Komponente für `/img/`-URLs. Bei `onError` wird das Bild versteckt
  und eine Shimmer-Pill (`imagePending`) gezeigt; der Retry nutzt
  `[3000, 5000, 10000, 20000, 30000]` ms mit wiederholtem letztem
  Delay, bis zu 20 Versuche (≈ 8,6 min), dann Fallback-Link.
  `onLoad` zeigt das Bild inline an, ohne sichtbaren Link.
- `app/globals.css`: `.aib-img-pending` / `.aib-img-pending-pill`
  mit `aib-shimmer`-Gradient-Animation.
- `messages/{de,en,fr}.json`: neuer Key `imagePending`
  („Bild wird generiert…", „Generating image…",
  „Génération de l'image…").

## 3. Verifikation

| Prüfung | Ergebnis |
| --- | --- |
| `npm test` | PASS (956/956) |
| `tsc --noEmit` / `eslint` (Renderer) | PASS |
| Build enthält `aib-img-pending`, `aib-shimmer`, `imagePending` | PASS |
| PROD-Deploy (Backup `hyoai.pre-r214-*.tar.gz`) | PASS, HTTP 200 |
| Staging-Deploy (Backup `hyoai.pre-r214-*.tar.gz`) | PASS, HTTP 200 |

## 3b. Nachfix (R214b): Retries erreichten den Server nicht

Der Shimmer erschien, das Bild kam aber erst nach manuellem Reload.
Ursache: `loading="lazy"` auf einem `display:none`-Image wird vom
Browser nie geladen — die Retries wurden gar nicht ausgeführt.
Fix in `PendingImage`:

- Eager-Load (kein `loading="lazy"`): das Bild wird pro Versuch
  sofort angefragt.
- `opacity-0` statt `hidden` (`display:none`), damit das Element
  gerendert bleibt.
- Cache-Buster `?v=<attempt>` ab dem zweiten Versuch, damit kein
  gecachter 404 den Retry unterdrücken kann (`_img_serve` strippt
  den Query-String und validiert die ID).

Verifiziert: Tests/tsc/eslint OK, Build mit `aib-img-pending`
deployed nach PROD und Staging (Backups `hyoai.pre-r214b-*.tar.gz`),
beide HTTP 200.

## 4. Hinweise

- Die UX erfordert einen neuen Bildgenerierungs-Test in der WebUI,
  um Shimmer und automatisches Erscheinen zu bestätigen.
- Rollback: `tar -xzf ~/ai-buddy-prod/hyoai.pre-r214-*.tar.gz
  -C ~/ai-buddy-prod` bzw. analog für Staging.
