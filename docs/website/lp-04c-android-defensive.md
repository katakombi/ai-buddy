# LP-04c — Android-Standardbrowser: defensive Härtung

**Status:** PASS (Defensive Maßnahmen verifiziert; Android-Geräte-Test ausstehend)  
**Arbeitsdatum:** 2027-01-02  
**Basis:** LP-04b-Deployment (`cdfdc72` live auf `aibuddy4.me`)  
**Umfang:** Nur robustes initiales Rendering und Kompatibilitätshärtung. Keine Gestaltungs- oder Inhaltsänderungen, kein Deployment, kein Push.

## Befund

Die Landingpage rendert in Firefox Desktop und Firefox Android korrekt; nur der Android-Standardbrowser (Chromium/WebView) zeigt Darstellungsfehler, auch im Inkognito-Modus. Daraus folgt: Das responsive Layout selbst ist weitgehend korrekt; vermutet werden ältere WebView-Versionen und/oder JS-/CSS-Initialisierungsabhängigkeiten. Die konkrete Fehlerbeschreibung lag diesem Task nicht vor — die Maßnahmen wurden daher aus einem Audit der ausgelieferten Artefakte abgeleitet.

## Audit-Ergebnisse (ausgelieferter Build)

- **Keine intrinsischen SVG-Größen:** Weder `.ab-icon` noch `.ab-logo` trugen `width`/`height`-Attribute. Ohne passende Kontext-CSS-Regel fällt ein SVG auf das 300×150-px-Defaultmaß eines Replaced Elements zurück — klassische Überdimensionierung.
- **`color-mix()` in Logo-Fills:** Die beiden Bubble-Tönungen (55 %/22 %) standen als reine Präsentationseigenschaften im HTML. `color-mix` benötigt Chromium 111+/Firefox 113+/Safari 16.2+; ältere WebViews verwerfen die Eigenschaft → schwarze/verlorene Blasen.
- **Theme-Steuerung ohne JS:** Der Button wurde immer gerendert; bei deaktiviertem oder fehlgeschlagenem Script war er funktionslos. Das Menü war korrekt per `hidden` + `[hidden] { display: none }` geschlossen, nicht aktive Theme-Icons per `display: none` — das wurde beibehalten und geprüft.
- **Weitere Konstrukte:** `gap` in Flexbox (Chromium 84+), `clamp()` (79+), `:focus-visible` (61+), `calc(100% + …)`, `clip-path: inset(50%)` (51+) — alles ohne harte Abhängigkeit; kein `:has()`, keine Verschachtelung, keine Container Queries, kein `dvh`. `theme.css` liefert `:root`-Tokens ohne JS; ohne JS rendert die Seite hell/warm mit deutschem Quelltext.
- **`color-mix()` in `components.css`:** Hover-/Active-Tönungen und Message-Hintergründe — ohne Fallback verloren, wenn nicht unterstützt.

## Umgesetzte defensive Maßnahmen

1. **Intrinsische Größen:** `icon_svg()` emittiert `width="24" height="24"`, `logo_svg()` `width="256" height="256"`; zusätzlich Basisklassen `svg.ab-icon` (1.25 rem) und `svg.ab-logo` (4 rem) in `site.css`, die Kontextregeln verfeinern.
2. **`color-mix`-Fallbacks:** Logo-Tönungen als `fill="var(--primary)"` + `style="fill: color-mix(...)"` (Style gewinnt, wo unterstützt; wird sonst verworfen und der Attribut-Fallback greift). `components.css`: Fallback-Deklaration vor jeder `color-mix`-Deklaration.
3. **Theme-Steuerung JS-gesteuert:** `.ab-theme { display: none }`; nur `theme-switcher.js` setzt `ab-theme--ready` beim Initialisieren. Ohne JS (oder bei fehlgeschlagenem Script) erscheint kein funktionsloses Element; Menü bleibt initial geschlossen, nicht aktive Icons bleiben verborgen.
4. Keine browser- oder versionspezifischen Hacks, keine Polyfills, keine neuen Abhängigkeiten.

## Verifikation

| Prüfung | Ergebnis |
|---|---|
| Zwei isolierte Builds | byte-identisch |
| `python3 website/test/test_build.py` | 42 Tests OK |
| Node-Tests (`theme`/`i18n`) | 32 OK |
| `browser_compare.py`, `logo_contrast.py` | OK |
| JS blockiert (CDP `Network.setBlockedURLs`, 360×800) | Theme-Steuerung `display: none` (0 px), Menü geschlossen, Info-Icon 48 px, Button-Icon 18 px, Logo 40 px, Nav 55 px, kein horizontaler Überlauf, H1 sichtbar |

**Ehrlichkeitshinweis:** Headless-Chromium-Nachweise beweisen die JS-unabhängige Robustheit, aber **nicht** die Behebung des konkreten Android-Standardbrowser-Fehlers. Für den Nachweis ist ein Test auf einem physischen Android-Gerät mit dem Standardbrowser erforderlich (inkl. älterer WebView-Version).

## Gesamtstatus

**PASS** für die defensive Härtung im Repository; **Geräte-Test auf Android ausstehend**. Live-Deployment unverändert; kein Push, kein Deployment.

**STOP. Auf Freigabe für Deployment und Geräte-Test warten.**
