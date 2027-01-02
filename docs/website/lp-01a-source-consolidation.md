# LP-01a — Landingpage Source Consolidation

**Status:** PASS  
**Audit-/Arbeitsdatum:** 2027-01-02  
**Basis:** LP-01-Abschlussbericht, Commit `0072460` (Git-Stand `ba004f2`)  
**Umfang:** Nur Konsolidierung der bereits live sichtbaren Landingpage in den versionierten Build. Keine redaktionellen Änderungen, keine Neugestaltung, keine visuellen Korrekturen (Hero-Logo bewusst unverändert), keine Änderungen an HyoAI/Gateway/Adapter, kein Deployment, keine Änderungen auf diphda.

## 1. Live-Referenz (gesichert, read-only)

Vor jeder Änderung wurde die ausgelieferte Website read-only in `/tmp/lp01a-live/` erfasst (Prüfsummen MD5):

| Datei | MD5 |
|---|---|
| `index.html` | `b83b7fa75d83c070a76109789f86ed84` (11180 Byte) |
| `about/index.html` | `a2a3b6c7e9eb89b9b2c0ff22648e848e` |
| `contacts/index.html` | `4c49aa41cbb624040e11ec9cc39c0a54` |
| `website-assets/landing.css` | `0ddbc18840c15ca9b5521b4220e80426` (2613 Byte) |
| `website-assets/i18n/de.json` | `50c6002a2ae042ab51f859c1d24653d3` (117 Schlüssel) |
| `website-assets/i18n/en.json` | `d1cef40d5a01c94b433df6edc4e24f9b` (117 Schlüssel) |
| `website-assets/i18n/fr.json` | `f7c35c43535426ba8371e2189092b3e6` (117 Schlüssel) |

Vorhandene Server-Backups wurden unverändert gelassen.

## 2. Rückport (ohne redaktionelle Änderungen)

| Live-Artefakt | Versionierte Integration |
|---|---|
| `index.html` (Landingpage) | `website/src/pages/landing.html` (Template mit `{{HEAD}}`, `{{NAV}}`, `{{FOOTER}}`, `{{LOGO:hero}}`; Hero-Logo bleibt `--hero`-Container + `--md`-SVG wie live) |
| `website-assets/landing.css` | `website/src/assets/landing.css` (byte-identisch übernommen), von `website/build.py` nach `website-assets/` kopiert |
| `land.*`-Schlüssel (33 pro Sprache) | An die `website/src/i18n/{de,en,fr}.json` angehängt (84 → 117 Schlüssel je Sprache, identische Schlüsselmenge) |
| Meta-Description, `landing.css`-Einbindung | Über `extra_head`/`extra_css` in `render_page()` nur für die Landingpage (Text byte-identisch zur Live-Referenz) |

Generierte HTML-Dateien wurden nicht als Source of Truth etabliert; Theme-Bridge und Logo-Generator sind unverändert.

## 3. Routing-Konsolidierung

| Pfad | Vorher (Git) | Nachher |
|---|---|---|
| `/` | Testseiten-Hub | Reguläre öffentliche Landingpage |
| `/dev/` | — | Ehemaliger Testseiten-Hub (`website/src/pages/dev-hub.html`) |
| `/start/` | Eigene Startseite | Weiterleitung auf `/` (Build-generierter Stub: `meta refresh` + `canonical`; keine doppelte redaktionelle Quelle) |
| `/about/`, `/contacts/` | — | Unverändert; Navigation zeigt jetzt auf `/` statt `/start/` |

Geänderte Dateien: `website/build.py`, `website/src/partials/{head,nav}.html`, `website/src/pages/{landing,dev-hub}.html` (neu), `website/src/assets/landing.css` (neu), `website/src/i18n/{de,en,fr}.json`, `website/test/test_build.py`. Entfernt: `website/src/pages/{index,start}.html`.

## 4. Verifikation

| Prüfung | Ergebnis |
|---|---|
| `python3 website/build.py --out /tmp/lp01a-build1` und `.../lp01a-build2` | beide erfolgreich; `diff -rq` meldet **byte-identisch** |
| `python3 website/test/test_build.py` | 38 Tests OK (inkl. neuer Tests: Landing, `landing.css`, `/start/`-Redirect) |
| `node --test website/test/theme.test.mjs website/test/i18n.test.mjs` | 29 Tests OK |
| `python3 website/test/browser_compare.py` | OK (max. Farbdelta 0/255) |
| `python3 website/test/logo_contrast.py --dist /tmp/lp01a-build1` | OK (12 Kombinationen) |
| Build vs. Live-Referenz | `about/`, `contacts/`, `landing.css`, alle drei i18n-Kataloge **byte-identisch**; `index.html` nur in 3 Punkten abweichend (siehe unten) |

**Verbleibende Abweichungen gegenüber der Live-Referenz (bewusst, nicht editorial):**

1. Vierzeiliger Template-Kommentar am Dateianfang (LP-01a-Port-Hinweis).
2. Head-Kommentar: Live-Referenz ohne `(R113)`, Build nutzt den Partials-Text mit `(R113)`.
3. Logo-`clipPath`-Quelle: Live-Landingpage referenziert Bubble `b`, der Logo-Generator erzeugt (wie bei `/about/` und `/contacts/`) Bubble `a`. Die visuelle Wirkung wurde nicht angefasst (LP-02).

Bekannte Fehler wurden unverändert übernommen: Hero-Logo-Größenwiderspruch, `mailto:` mit Leerzeichen, Bildgenerierung als „verfügbar“ auf der Startseite vs. „geplant“ auf `/about/`.

## 5. Gesamtstatus

**PASS.** Die öffentlich sichtbare Landingpage ist jetzt vollständig aus dem Repository reproduzierbar (zwei isolierte Builds byte-identisch, alle Website-Tests grün). Kein manuelles Deployment-Overlay ist mehr erforderlich. Produktive Infrastruktur wurde nicht berührt; kein Push, kein Deployment.

**STOP nach LP-01a.** LP-02 wird nicht eigenständig begonnen.
