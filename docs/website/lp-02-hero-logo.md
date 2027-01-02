# LP-02 — Hero Logo & Visual Proportions

**Status:** PASS  
**Arbeitsdatum:** 2027-01-02  
**Basis:** LP-01a, Commit `9b0d551` auf `develop`  
**Umfang:** Nur Hero-Logo und Hero-Proportionen der Landingpage. Keine redaktionellen Änderungen, keine Seitenstruktur-/Navigationsänderung, keine neuen Farben/Schriftarten/Abhängigkeiten, keine HyoAI- oder Backend-Änderungen, kein Deployment.

## 1. Hero-Logo-Korrektur

| Vorher | Nachher |
|---|---|
| `<span class="ab-logo ab-logo--hero">{{LOGO:hero}}</span>` → SVG mit Klasse `ab-logo--md` (4 rem = 64 px) im `min(40vw, 14 rem)`-Container (max. 224 px) | `{{LOGO:hero:hero}}` → ein einziges SVG mit Klasse `ab-logo--hero`; verschachtelter Größencontainer entfernt |

Die Größenregel `min(40vw, 14 rem)` in `website/src/assets/site.css` wurde unverändert beibehalten. Seitenverhältnis und Logo-Geometrie sind unverändert (gleicher Logo-Generator, `viewBox="0 0 256 256"`).

## 2. Logo-Konsistenz / clipPath-Untersuchung

Die in LP-01a dokumentierte Abweichung (Live-Landingpage: `clipPath`-Quelle Bubble `b`, Generator: Bubble `a`) wurde untersucht:

- Original `website/src/assets/aibuddy-icon.svg`: `<clipPath id="overlap"><use href="#blue"/></clipPath>` (Bubble `a`).
- Chat-App `frontend/components/common/AIBuddyLogo.tsx`: `clipPath`-Überlagerung aus der großen Blase (`idLarge`, Bubble `a`).
- `website/build.py` (`logo_svg`, `build_favicon`): `clipPath` aus Bubble `a`.

**Entscheidung:** Der zentrale Logo-Generator ist korrekt und wurde **nicht** geändert. Die Live-Abweichung war eine manuelle Überlagerung; der konsolidierte Build erzeugt nun durchgängig die `a`-Variante (wie Nav, Footer, `/about/`, `/contacts/` und die Chat-App). Keine Generator-Änderung erforderlich.

## 3. Proportionen (nur `website/src/assets/landing.css`)

- Hero-Top-Padding: `4 rem` → `3 rem` (die leere Container-Fläche entfällt mit dem Größenfix).
- `.land-hero .ab-logo--hero { display: block; margin-inline: auto; }` (Zentrierung garantiert).
- Eyebrow: `margin: 0 0 1 rem` → `1 rem 0 0.75 rem`; `h1`: `0 0 1 rem` → `0 0 0.75 rem`; CTA-Actions: `margin-top: 1.5 rem` → `1.25 rem`.
- Nur bestehende HyoAI-Tokens/Layout-Werte verwendet; keine neuen Farben.

## 4. Screenshots

Aufgenommen aus lokaler HTTP-Serving des Builds (Warm Skin, Light/Dark über `config.json`-Theme-Override in `/tmp`-Kopien), Chromium headless, Viewports 360×800, 390×844, 768×1024, 1440×900 — je Vorher/Nachher:

- Vorher: `docs/website/screenshots/lp-02/before/hero-{light,dark}-{360x800,390x844,768x1024,1440x900}.png`
- Nachher: `docs/website/screenshots/lp-02/after/hero-{light,dark}-{360x800,390x844,768x1024,1440x900}.png`

## 5. Verifikation

| Prüfung | Ergebnis |
|---|---|
| Hero-Logo-Messung (CDP, `getBoundingClientRect`) | 360 px: 144×144 px; 390 px: 156×156 px; 768 px und 1440 px: 224×224 px; horizontal zentriert (x = (Viewport − Breite) / 2 bzw. Container-Mitte) |
| Horizontaler Überlauf | `scrollWidth == innerWidth` in allen 4 Viewports (`overflowX: false`) |
| Logo unverzerrt/abgeschnitten | quadratisch, `viewBox` unverändert; in allen Screenshots vollständig sichtbar |
| Nav-/Footer-Logos | weiterhin `64×64 px` (`ab-logo--md`); `/about/` und `/contacts/` byte-identisch zum LP-01a-Build |
| Skins | `browser_compare.py` OK (alle 6 Skins × Light/Dark, max. Farbdelta 0/255); `logo_contrast.py` OK (12 Kombinationen) |
| Tests | `test_build.py`: 38 OK; Node-Tests: 29 OK |
| Reproduzierbarkeit | Zwei isolierte Builds byte-identisch (`diff -rq` ohne Ausgabe) |

## 6. Gesamtstatus

**PASS.** Das Hero-Logo wird nun in der vorgesehenen Fläche (`min(40vw, 14 rem)`) zentriert dargestellt; keine Überläufe, keine Regressionen in Nav/Footer oder anderen Skins. Produktive Infrastruktur unverändert; kein Push, kein Deployment.

**STOP nach LP-02.**
