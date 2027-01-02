# LP-04d — Android Browser Root Cause Analysis

**Status:** PARTIAL  
**Arbeitsdatum:** 2027-01-02  
**Basis:** LP-04c-Deployment (`7b8d794`)  
**Live-Fix:** deterministische Asset-Versionierung (`9a2c82f`), sofort deployed (Backup `~/backups-aibuddy4/aibuddy4.me-pre-lp04d-20270102-170401`, Swap `~/html/aibuddy4.me.prev-20270102-170401`; alle 39 Dateien live hash-identisch zum Build).

## Befund am realen Android-Standardbrowser (Operator)

Logo/SVG kleiner als zuvor, dauerhaft weiße Darstellung, Theme-Umschaltung nicht funktionsfähig, blauer Skip-Link „Zum Inhalt springen“ weiterhin sichtbar. Firefox Desktop und Firefox Android korrekt.

## Server-seitige Untersuchung (alle Punkte geprüft)

1. **Live-Assets vs. Build:** Alle 17 geprüften Dateien (HTML, CSS, JS, i18n, Fonts, config) identisch zum LP-04c-Build (MD5).
2. **Header:** `Content-Type` korrekt (`text/css`, `application/javascript`, `text/html`), `Vary: Accept-Encoding`, `ETag` + `Last-Modified` vorhanden, **aber kein `Cache-Control`/`Expires`** — nur heuristisches Caching. Fonts ohne `Content-Type` (harmlos, Browser laden via `format("woff2")`).
3. **UA/Encoding:** Android-Chrome-, Firefox-Android- und Desktop-UA erhalten identische Assets (gleiche ETag/Größe); `Accept-Encoding: gzip` liefert `content-encoding: gzip`. Keine UA-spezifische Auslieferung.
4. **CSS-Regeln:** Skip-Link (LP-04b: 1 px + `clip-path`, bei `:focus` sichtbar), Theme-Steuerung (`.ab-theme` versteckt bis `ab-theme--ready`, Menü `hidden` + `[hidden]{display:none}`, nicht aktive Icons `display:none`), Logo (intrinsische `width`/`height`, `color-mix`-Fallbacks) — alle im Live-CSS vorhanden und im Audit korrekt.
5. **JS-Abhängigkeiten:** `theme.js` synchron im `<head>` (Pre-Paint), `theme-switcher.js` deferred. Der Switcher fällt bei fehlendem `theme.js` auf `localStorage`-Schreiben zurück (Anwendung dann erst nach Reload). `i18n.js` lädt mit `cache: "no-store"`.

## Abgeleitete Ursachen-Hypothesen

- **Cache-Schieflage (wahrscheinlichster Beitrag):** Ohne `Cache-Control` und ohne Asset-Versionierung kann der Android-Browser HTML einer Version mit CSS/JS einer älteren mischen — z. B. neue `site.css` (versteckt `.ab-theme` bis zum `ready`-Klassen) mit altem `theme-switcher.js` (setzt die Klasse nicht) → Theme-Steuerung dauerhaft unsichtbar. Genau diese Kombination wurde durch die **deterministische Content-Hash-Versionierung** (`?v=<sha256[:8]>` für Head-Assets und Font-URLs) geschlossen; Builds bleiben byte-identisch.
- **Engine ohne CSS-Variablen (`var()`):** Dauert weiße Darstellung + blauer (unstylter) Skip-Link + wirkungslose Theme-Klassen passen auch zu einer älteren WebKit-Engine ohne `var()`-Support (diese Website ist vollständig tokenbasiert). Das wäre server-seitig nicht behebbar und nur per Geräte-Info entscheidbar.

## Offene Diagnosepunkte (Operator)

1. Bitte im Android-Standardbrowser `https://aibuddy4.me/` neu laden (hartes Neuladen / Cache leeren) und prüfen, ob Theme-Button und Skip-Link-Verhalten jetzt korrekt sind.
2. Falls weiterhin weiß/unbrauchbar: exakte Browser-Info angeben — Hersteller/Modell, Android-Version, Browsername + Version (z. B. über `chrome://version` bzw. Einstellungen), und ob `about:blank`-Test zeigt, dass CSS/JS lädt (z. B. Entwicklertools, falls verfügbar).
3. Falls möglich: Screenshot der Seite im betroffenen Browser.

## Gesamtstatus

**PARTIAL.** Die einzige eindeutig behebbaren, server-seitigen Ursache (fehlende Asset-Versionierung bei heuristischem Caching) ist behoben und deployed. Die Symptome „dauerhaft weiß“/„blauer Skip-Link“ sind zusätzlich mit einer `var()`-nicht unterstützenden Engine vereinbar und ohne Geräte-Zugriff nicht eindeutig zu entscheiden. **Endgültiges PASS erst nach erfolgreichem Test durch den Operator im betroffenen Android-Browser.**
