# LP-04 — Landingpage Hero & Entry Experience

**Status:** PASS  
**Arbeitsdatum:** 2027-01-02  
**Basis:** LP-03, Commit `62c2a53` auf `develop`  
**Umfang:** Nur Hero und Piktogramm-Bereich der Landingpage. Keine Registrierungsfunktion, keine Einstellungsmenüs, keine About-/Kontakt-Neugestaltung, kein Deployment, keine HyoAI-/Backend-Änderungen.

## 1. Hero

- Zentrales Hero-Logo und Eyebrow-Zeile entfernt; Logo bleibt in Navigation und Footer.
- Neue Reihenfolge: zentrierte `h1`, Beschreibung, zwei gleich große Zugangseinheiten (Button + Erläuterung), dezenter Registrierungs-Hinweis.
- Texte exakt wie vorgegeben (DE), mit verbindlichen EN/FR-Übersetzungen (120 Schlüssel je Katalog, identische Schlüsselmenge).
- „Verwenden“ (Secondary, Lucide `messages-square`) → `https://ai.kombrink.page/`; „Registrieren“ (Primary, Lucide `user-plus`) als deaktiviertes, zugängliches Element (`aria-disabled="true"`), ohne Registrierungssimulation. Die E-Mail-Kontaktaufnahme bleibt als `mailto:`-Erläuterungslink erhalten; der Leerzeichenfehler im `mailto:`-Link ist behoben (auch im CTA-Band).
- Die übrigen Inhaltsabschnitte (Verfügbare Funktionen, So funktioniert’s, Datenschutz, Offene Technologien, CTA-Band) sind unverändert geblieben.

## 2. Piktogramm-Bereich

Drei freistehende, nicht umrahmte Informationsblöcke (kein `ab-card`, keine Schatten/Icon-Boxen, keine Abschnittsüberschrift): `smartphone` „Überall dabei“, `shield-check` „Deine Privatsphäre“, `server` „Unabhängig betrieben“ — je mit verbindlichem DE/EN/FR-Text. Desktop: drei Spalten; ≤ 40 rem: eine Spalte. Die Privatsphäre-Aussage beschreibt ausdrücklich nur die clientseitige Speicherung des Chatverlaufs.

## 3. Piktogramm-Integration

- `icon_svg()`-Generator in `website/build.py` mit statischer Allowlist der fünf benötigten Lucide-Geometrien (`messages-square`, `user-plus`, `smartphone`, `shield-check`, `server`), Quelle: `lucide-react`-Icon-Module (ISC-Lizenz). ISC-Lizenzhinweis wird als `website-assets/icons/LICENSE.txt` ausgeliefert (`website/src/assets/icons-license.txt`).
- Integration über `{{ICON:name}}` (inline, `currentColor`, `aria-hidden="true"`); unbekannte Namen → `BuildError`. Keine Icon-Bibliothek kopiert, keine neuen Dependencies/CDNs/Fonts.
- Größen: Button-Icons 18 px, Informations-Icons 36 px (CSS-Kontextklassen).

## 4. Layout und Zugänglichkeit

- Hero-Abstände harmonisiert, Lesebreite begrenzt (h1 max. 22 ch, Lead max. 60 ch), keine festen Textcontainer-Höhen; auf 360×800 sind h1 und beide Zugangsoptionen ohne Scrollen sichtbar.
- Skip-Link (`a11y.skip`, DE/EN/FR) auf allen gerenderten Seiten; `<main id="main-content">`.
- Nav-Ziele: Links jetzt 46 px hoch (≥ 44 px), kompaktere Nav-Innenabstände; Mobile-Nav 180 px hoch (zuvor 168 px — bewusstes Ergebnis der 44-px-Ziele; Hero bleibt ohne Scrollen erreichbar).
- Fokus-Indikatoren unverändert global vorhanden; `prefers-reduced-motion` weiterhin respektiert.

## 5. Screenshots

Warm Light/Dark, 360×800, 390×844, 768×1024, 1440×900 (lokale HTTP-Serving des Builds):

- `docs/website/screenshots/lp-04/hero-{light,dark}-{360x800,390x844,768x1024,1440x900}.png`

## 6. Verifikation

| Prüfung | Ergebnis |
|---|---|
| Zwei isolierte Builds | byte-identisch |
| `python3 website/test/test_build.py` | 40 Tests OK (inkl. neuer Icon- und Entry-Experience-Tests) |
| Node-Tests (`theme`/`i18n`) | 29 OK |
| `browser_compare.py`, `logo_contrast.py` | OK (alle Skins × Light/Dark) |
| Sprachen (CDP, `lc:locale`) | DE/EN/FR: `h1`, Buttons, Info-Blöcke korrekt; kein horizontaler Überlauf bei 360 und 1440 px |
| Skins (CDP, `lc:skin`) | Alle 6 Skins angewendet, kein Überlauf, 5 Icons je Hero |
| CTA-Zustände | Verwenden → `https://ai.kombrink.page/`; Registrieren deaktiviert (`aria-disabled`), kein Link; `mailto:` ohne Leerzeichen; kein Hero-Logo |

## 7. Gesamtstatus

**PASS.** Der neue Einstiegsbereich ist vollständig aus dem Repository reproduzierbar, mehrsprachig und ohne Überläufe in allen geprüften Viewports/Skins. Die Registrierung bleibt bewusst eine deaktivierte Übergangslösung. Produktive Infrastruktur unverändert; kein Push, kein Deployment.

**STOP nach LP-04. Auf visuelle und redaktionelle Abnahme durch den Operator warten.**
