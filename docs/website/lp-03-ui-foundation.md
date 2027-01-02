# LP-03 — Website UI Foundation Audit

**Status:** PASS (Bestandsaufnahme vollständig; Schwachstellen dokumentiert, keine Korrekturen in diesem Task)  
**Arbeitsdatum:** 2027-01-02  
**Basis:** LP-02, Commit `119ff43` auf `develop`  
**Umfang:** Ausschließlich Bestandsaufnahme und Empfehlungen. Keine redaktionellen Änderungen, keine Neugestaltung, keine neuen Abhängigkeiten, keine HyoAI-/Backend-Änderungen, kein Deployment.

## 1. Theme und Mehrsprachigkeit

### 1.1 Auflösung (Website, `website/src/assets/theme.js` + `i18n.js`)

Pro Dimension (Skin, Mode, Locale, Motion) gilt die Priorität: **gespeicherter Wert → `uiDefaults` aus `/config.json` → Fallback**. Der Pre-Paint-`apply()` läuft synchron im `<head>`; der `config.json`-Fetch ist asynchron und füllt nur Lücken.

| Dimension | Gespeicherter Schlüssel | `config.json`-Fallback | Letzter Fallback |
|---|---|---|---|
| Skin | `lc:skin` | `uiDefaults.skin` (live: `warm`) | `warm` |
| Mode | `theme` (`light`/`dark`/`system`) | `uiDefaults.theme` (live: `system`) | `system` |
| Sprache | `lc:locale` | `uiDefaults.lang` (live: `de`) | `navigator.language` (Prefix), sonst `en` |
| Motion | `lc:motion` | — | `prefers-reduced-motion`, sonst an |

Die Website **schreibt nie** in `localStorage` (read-only, inkl. `storage`-Event-Sync zwischen Tabs derselben Origin). `i18n.js` validiert jeden Katalog gegen alle benötigten Schlüssel und fällt bei Unvollständigkeit auf `en` zurück; die ausgelieferte DOM-Sprache ist `de` (bis der Katalog lädt).

### 1.2 Erstbesuch vs. vorhandene Einstellungen

- **Erstbesuch (leeres `localStorage`):** Synchron `warm`/`system`/`en` (navigator-Prefix, wenn `de`/`en`/`fr`), danach async `config.json` → `warm`/`system`/`de`. Ohne `prefers-color-scheme`-Angabe gilt `system` → Light.
- **Vorhandene Einstellungen:** Werden synchron vor dem ersten Paint angewendet (kein Flash); ungültige Werte werden ignoriert und durch die nächste Prioritätsstufe ersetzt.

### 1.3 Unterschiede zur produktiven Chat-App

- **Origin-Grenze (entscheidend):** `aibuddy4.me` und `ai.kombrink.page` sind verschiedene Origins; `localStorage` wird **nicht** geteilt. Einstellungen, die in der Chat-App gesetzt werden, sind auf der Landingpage unsichtbar und umgekehrt. Die Website kann die Chat-App-Präferenzen daher nicht „mitschleppen“.
- Chat-App-Standard-Skin ist `soft` (`DEFAULT_SETTINGS`), Website-Fallback ist `warm`.
- Chat-App-Sprach-Fallback: `LOCALES[0]` (`fr`), dann `navigator`, dann `en`. Website-Fallback: `config.json`-`lang` (`de`), dann `navigator`, dann `en`.
- Chat-App schreibt (`setSkin`, `setLocale`, next-themes `setTheme`); die Website nur liest.
- HyoAI-Bedienelemente existieren bereits: Header `SkinSwitcher`, `ThemeToggle` (Light/Dark/System), `LanguageSwitcher` (Dropdowns, `lucide`-Icons), plus `AppearanceTab` im Settings-Dialog (Selects).

### 1.4 Empfehlung (später, kein Menü in LP-03)

Ein **kleines, in der Navigation eingebettetes Steuerelement** (Sprache + Theme, Skin optional), das dieselben Schlüssel wie HyoAI schreibt (`lc:skin`, `theme`, `lc:locale`) und danach `__aiBuddyTheme.apply()` bzw. einen i18n-Neuladevorgang auslöst. Wichtig: Die Website muss ab diesem Zeitpunkt **schreiben** dürfen (bewusste Ausnahme vom bisherigen Read-only-Prinzip, nur für diese drei Schlüssel). Da die Origins getrennt sind, bleibt die Wirkung originlokal — das ist zu dokumentieren, nicht „synchronisieren“.

## 2. Responsivität und Accessibility

Geprüft: `/`, `/about/`, `/contacts/` bei 360/390/768/1440 px, Warm Light/Dark (CDP-Messung, frischer Build).

| Prüfung | Ergebnis |
|---|---|
| Horizontaler Überlauf | **Keiner** — `scrollWidth == innerWidth` in allen 24 Kombinationen |
| Navigation | Einzeilig ab 768 px (89 px hoch); bei 360/390 px umbrecht sie auf 168 px (Brand + 3 Links gestapelt) — funktional, aber raubt ca. 21 % der Höhe bei 360×800 |
| Touch-Ziele | Buttons 48 px hoch (gut); **Nav-Links nur 34 px hoch** (unter 44 px) |
| Kontrast (Warm) | Body 14,2:1 (Light) / 15,1:1 (Dark); Lead/`--muted-foreground` 5,44:1 / 7,32:1; Primär-Button 4,84:1 / 6,15:1 — alle ≥ WCAG AA (4,5:1) |
| Semantik | Genau ein `h1` pro Seite; Landmarks `nav`/`main`/`footer`; `lang` gesetzt; Schritt-Nummern `aria-hidden` |
| Tastatur/Fokus | Globaler `:focus-visible` (2 px `var(--ring)`, Offset 2 px); CTA-Fokus gesondert; `prefers-reduced-motion` wird respektiert |
| Textbreiten | `.ab-lead` max. 60 ch; Hero-Lead 20 px, About-Lead 18 px |

**Schwachstellen (Priorität niedrig bis mittel):**

1. Nav-Links 34 px hoch (Touch-Ziel) — später auf ≥ 44 px ausrichten.
2. Mobile-Nav 168 px hoch — bei der Neugestaltung (LP-04) durch kompaktere Nav oder nur die drei Links neu bewerten; kein Hamburger nötig, solange die drei Links Platz finden.
3. Kein Skip-Link; kein `<header>`-Landmark (die `nav` trägt `aria-label`).
4. Keine sichtbare Sprach-/Theme-Umschaltung auf der Website (siehe 1.4).
5. Ausgelieferte DOM-Sprache `de` bis zum Katalog-Load (kurzer Sprachwechsel-Effekt bei nicht-deutschen Besuchern).

## 3. Piktogramme (Vorbereitung, kein Einbau)

- **Familie:** HyoAI nutzt **Lucide** (`lucide-react ^1.17.0`, ISC-Lizenz, Outline-Stil, `stroke="currentColor"`, `stroke-width="2"`, `viewBox="0 0 24 24"`). 99 Importstellen in der Chat-App.
- **Empfohlener Integrationsweg (wartungsarm, ohne Runtime-Abhängigkeit):** `website/build.py` erhält einen `icon_svg()`-Generator wie `logo_svg()`: Eine Allowlist von Icon-Pfaddaten (aus den `lucide-react`-Icon-Modulen kopiert, ISC-Lizenz als `website-assets/icons/LICENSE.txt` ausliefern) wird über ein `{{ICON:name}}`-Placeholder inline ins HTML gerendert — `aria-hidden="true"`, `class="ab-icon"`, `currentColor` erbt die Textfarbe (Theme-Tokens). Größe über CSS (`width: 1.25em` bzw. Kontextklasse). Keine CDNs, keine Fonts, keine neuen Dependencies; fehlende/unerwartete Icon-Namen → `BuildError`.
- **Alternative (nicht empfohlen):** Statische `website-assets/icons/*.svg`-Dateien — mehr Requests, kein Vorteil gegenüber Inline-Rendering im bestehenden Build.

## 4. Wiederverwendbare Layout-Komponenten

| Bereich | Klassen | Wiederverwendbar für LP-04+? |
|---|---|---|
| Container | `.ab-container` (46 rem), `.ab-container--wide` (72 rem) | Ja, direkt |
| Abschnitte/Typografie | `.ab-section`, `.ab-lead`, `h1`–`h3` (Display-Font Outfit) | Ja, direkt |
| Buttons/Links | `.ab-btn--primary/--secondary`, `.ab-link`, `.ab-hint` | Ja, direkt |
| Karten | `.ab-card`, `.ab-card--flat` | Ja, aber gemäß LP-04-Entscheidung sparsam einsetzen |
| Grids | `.land-grid`, `.land-steps` (3 Spalten → 1 Spalte ≤ 48 rem) | Ja, als Muster für Inhalts-Grids |
| Nav/Footer | `partials/nav.html`, `partials/footer.html` | Ja, unverändert weiterverwenden |
| Demo-only (nicht für öffentliche Seiten) | `.ab-metric`, `.ab-table`, `.ab-tabs`, `.ab-msg`, `.ab-input`, `.ab-field` | Nein — nur in `layout-test.html` |

Keine neue Komponentenbibliothek erforderlich.

## 5. Bekannte Designentscheidung (für LP-04, nicht implementiert)

- Zentrales Hero-Logo entfernen; Logo in Navigation und Footer bleibt.
- Hero primär typografisch gestalten.
- Inhaltsbezogene Piktogramme (Lucide, s. Abschnitt 3) gezielt einsetzen.
- Übermäßige Verwendung von Karten, Rahmen und dekorativen Elementen vermeiden.

## 6. Vorgaben für die nachfolgenden LP-Tasks

1. **LP-04:** Hero typografisch neu aufsetzen, `landing.css`/`landing.html` als Ausgangspunkt; Logo nur noch in Nav/Footer. Keine neuen Farben/Schriftarten.
2. **LP-05 (Icons):** `icon_svg()`-Generator + Allowlist einführen, ISC-Lizenz ausliefern, `{{ICON:...}}`-Platzhalter in Tests abdecken.
3. **Sprach-/Theme-Umschaltung:** Erst nach Freigabe als kleines Nav-Steuerelement (Abschnitt 1.4); dann gezielt das Read-only-Verhalten von `theme.js`/`i18n.js` öffnen (nur `lc:skin`, `theme`, `lc:locale`).
4. **Accessibility-Fixes (mit LP-04):** Nav-Touch-Ziele ≥ 44 px, Skip-Link ergänzen.
5. Alle Änderungen über `website/build.py` verifizieren (zwei isolierte Builds, `test_build.py`, Node-Tests, `browser_compare.py`, `logo_contrast.py`).

## 7. Gesamtstatus

**PASS.** Die Grundlage ist dokumentiert und gemessen: Theme-/Sprach-Auflösung vollständig nachvollzogen, Responsivität und Kontrast verifiziert, Icon- und Komponentenwege festgelegt. Schwachstellen sind dokumentiert und als spätere Korrekturmaßnahmen eingeordnet — keine funktionalen Änderungen vorgenommen, produktive Infrastruktur unverändert.

**STOP nach LP-03.**
