# LP-04b — Header, Footer & Visual Refinement

**Status:** PASS  
**Arbeitsdatum:** 2027-01-02  
**Basis:** LP-04a, `develop` HEAD `7fb2ab6`  
**Umfang:** Header-Navigation und Theme-Umschaltung, Piktogramme, Skip-Link, Footer-Reduktion mit Privacy-/Licenses-Seiten, Bereinigung der Landingpage. Kein Deployment, kein Push.

## 1. Header

- Reihenfolge: Logo + Schriftzug | Start | Über | Kontakt | Theme-Button (immer rechts). Kurze Labels in DE/EN/FR (`nav.about`/`nav.contacts` umbenannt; Zielpfade unverändert).
- Mobile: einzeilige, nicht umbrechende Navigation; Schriftgrößen, Abstände und Nav-Logo reduziert (2.5 rem); Touch-Ziele 46 px (Links) bzw. 44 px (Theme-Button).
- **Mobile Header-Höhe: 180 px (LP-04) → 55 px (LP-04b)** bei 360×800 (gemessen per CDP); Desktop 73 px. Kein Hamburger-Menü, kein horizontaler Überlauf.

## 2. Theme-Umschaltung

- Nur Piktogramm-Button (Lucide `sun`/`moon`/`monitor`), Menü mit `check`-Markierung der gewählten Option; Button-Icon folgt der Einstellung. Allowlist um `sun`, `moon`, `monitor`, `check` erweitert.
- Neue `setMode()`-Methode der Theme-Bridge: schreibt ausschließlich den Schlüssel `theme` (nur `light`/`dark`/`system`), wendet sofort an, fällt bei Storage-Fehlern auf einen In-Memory-Modus zurück. `theme-switcher.js` (Vanilla, keine Abhängigkeiten): `aria-expanded`, Escape schließt und fokussiert den Button, Pfeiltasten/Home/End navigieren, Klick außerhalb schließt, `ab-theme-change`-Synchronisation zwischen Tabs.
- Read-only-Policy nur für `theme` aufgehoben; Skin-Auflösung unverändert, Warm bleibt Default. Systemmodus folgt `prefers-color-scheme` (CDP-geprüft).

## 3. Piktogramme und Skip-Link

- Informationspiktogramme: 36 px → 48 px, Farbe `var(--primary)`, Geometrie unverändert; Button-Piktogramme unverändert.
- Skip-Link: visuell versteckt (1 px, `clip-path`), bei Fokus sichtbar und lesbar (CDP: erstes Tab → 186 px breit, top 16 px).

## 4. Footer

- Nur drei zentrierte Textlinks: Impressum → `/contacts/#impressum` (Anchor-ID gesetzt), Datenschutz → `/privacy/`, Lizenzen → `/licenses/`. Kein Logo, keine Texte, keine weiteren Links.
- Neue minimale Seiten-Templates `privacy.html`/`licenses.html` mit Platzhaltertexten (DE/EN/FR, keine erfundenen Rechtsangaben); bestehende Lizenzdateien weiter vollständig ausgeliefert.
- Footer steht durch `main { flex: 1 0 auto; }` am unteren Seitenende (bei 1440×900: `footerBottom = documentHeight = 900`).

## 5. Landingpage-Bereinigung

Entfernt aus `landing.html`: Verfügbare Funktionen, So funktioniert’s, Datenschutz und Dezentralisierung, Offene Technologien, CTA-Band. Entsprechende i18n-Schlüssel und tote Landing-CSS entfernt (in Git-Historie nachvollziehbar). Sichtbare Hauptseite: Header, Hero, drei Informationsblöcke, minimaler Footer.

## 6. Screenshots

Vollseiten, Warm Light/Dark, 360×800, 390×844, 768×1024, 1440×900:

- `docs/website/screenshots/lp-04b/landing-{light,dark}-{360x800,390x844,768x1024,1440x900}.png`

## 7. Verifikation

| Prüfung | Ergebnis |
|---|---|
| Zwei isolierte Builds | byte-identisch |
| `python3 website/test/test_build.py` | 41 Tests OK |
| Node-Tests (`theme`/`i18n`) | 32 OK (inkl. neuer `setMode`-Tests) |
| `browser_compare.py`, `logo_contrast.py` | OK (alle Skins × Light/Dark, 12 Kombinationen) |
| Theme-Umschaltung (CDP) | Menü öffnet, `dark` persistiert (`theme=dark`, Reload behält `.dark`), System folgt OS-Wechsel, Check folgt Auswahl |
| Header (CDP) | 360 px: Nav 55 px, Links 46 px, Theme-Button 44 px, kein Überlauf; 1440 px: Nav 73 px |
| Piktogramme (CDP) | 48 px, Farbe `var(--primary)` |
| Footer (CDP) | drei Links mit korrekten Zielen, am Seitenende bei 1440×900 |
| Skip-Link (CDP) | im Normalzustand 1 px, nach erstem Tab sichtbar |
| Kataloge | DE/EN/FR je 106 Schlüssel, identische Schlüsselmenge |

## 8. Gesamtstatus

**PASS.** Header, Theme-Umschaltung, Footer und bereinigte Landingpage sind aus dem Repository reproduzierbar und in allen geprüften Viewports/Skins verifiziert. Live-Deployment unverändert; kein Push, kein Deployment.

**STOP. Auf Freigabe für Deployment und visuelle Abnahme warten.**
