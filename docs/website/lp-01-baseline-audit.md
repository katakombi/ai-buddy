# LP-01 — Landingpage Source & Deployment Audit

**Status:** PARTIAL (Begründung siehe Abschnitt 7)  
**Audit-Datum:** 2027-01-02  
**Umfang:** Ausschließlich Bestandsaufnahme und Analyse. Keine funktionalen Änderungen, kein Deployment, keine produktiven Konfigurationsänderungen.

## 1. Identifizierter Git- und Deployment-Stand

| Ebene | Stand |
|---|---|
| Repository | `github` Remote: `git@github.com:katakombi/ai-buddy.git` |
| Branch `main` | `ba004f2` (R217), synchron mit `github/main` |
| Branch `develop` | `ba004f2` (R217), synchron mit `github/develop` |
| Working Tree `develop` | sauber (keine uncommitteten Änderungen) |
| Working Tree `main` | nur untracked Build-Artefakt `gateway/ai-buddy-gateway` (ARM64-ELF, Dez 12); keine geänderten Quellen |
| Letzte Website-Commits | `5775639` (Landing/About/Contacts + i18n), `ec29695` (Logo-Regressionstest), `fcabc58` (Testseiten-Hub), `ff7294c` (Layout/Logo), `cf06c6d` (Theme-Bridge) |
| Live-Deployment | `kombrink@kombrink.page` (diphda, Uberspace), `~/html/aibuddy4.me/`, Uberspace-Backend `aibuddy4.me/` auf `apache`, `~/html/.htaccess`-Regel: Host `aibuddy4.me` → `/aibuddy4.me/$1` |
| Live-Stand | Manuell über einen Repo-Build gelegtes Overlay; **nicht** aus `ba004f2` reproduzierbar (siehe Abschnitt 3) |

## 2. Relevante Dateien und Verantwortlichkeiten

| Datei / Pfad | Verantwortlichkeit |
|---|---|
| `website/build.py` | Deterministischer Build: Theme-Bridge aus HyoAI-Quellen, Fonts, Logo, i18n-Kopien, Seiten-Rendering, `website/dist/` |
| `website/src/pages/index.html` | Testseiten-Hub (`/`) — **nicht** die öffentliche Landingpage |
| `website/src/pages/start.html` | Startseite `/start/` (Hero-Logo, deaktivierter CTA) |
| `website/src/pages/about.html` | About-Seite `/about/` |
| `website/src/pages/contacts.html` | Kontakt/Impressum `/contacts/` |
| `website/src/pages/layout-test.html`, `theme-test.html` | Demo-/Testseiten (wird von `build.py` gerendert bzw. kopiert) |
| `website/src/partials/head.html` | `<head>`: Pre-Paint `theme.js`, CSS-Reihenfolge, `i18n.js` (defer) |
| `website/src/partials/nav.html` | Navigation; Links auf `/start/`, `/about/`, `/contacts/` |
| `website/src/partials/footer.html` | Footer mit Logo-Instanz |
| `website/src/assets/site.css` | Layout, Container, Logo-Größen (`--sm` 2rem, `--md` 4rem, `--lg` 8rem, `--hero` `min(40vw, 14rem)`) |
| `website/src/assets/components.css` | Karten, Buttons, Hinweise |
| `website/src/assets/theme.js` | Theme/Skin/Locale-Auflösung (Pre-Paint, read-only, `localStorage` nur gelesen) |
| `website/src/assets/i18n.js` | Client-i18n: Katalogvalidierung, Fallback-Kette, DOM-Textersetzung |
| `website/src/assets/aibuddy-icon.svg` | Logo-Quellgeometrie (Single Source of Truth) |
| `website/src/i18n/{de,en,fr}.json` | Sprachkataloge (je 84 Schlüssel, gleiche Schlüsselmenge) |
| `frontend/app/globals.css`, `frontend/app/appearance/*.css`, `frontend/types/settings.ts`, `frontend/out/` | HyoAI-Theme-/Skin-/Locale-Definitionen und statischer Export für Fonts |
| `config/config.json` | Quelle für die allowlistete Demo-`uiDefaults`-Config (`skin`/`theme`/`lang`) |
| `website/test/test_build.py` | Build-Tests (37 Tests) |
| `website/test/theme.test.mjs`, `i18n.test.mjs` | Node-Tests für Theme- und i18n-Module (29 Tests) |
| `website/test/logo_contrast.py`, `browser_compare.py` | Chromium-Checks (Logo-Kontrast, Theme-Vergleich gegen HyoAI-Export) |
| `website/dist/` (gitignored) | Generierte Artefakte; lokal vorhanden (Dez 15, 22:31) und identisch zum frischen Build |
| `~/html/aibuddy4.me/` (Live) | Ausgelieferte Dateien; enthält manuelle Änderungen, die es im Repo nicht gibt |
| `~/html/.htaccess` (Live) | Host-Routing für `aibuddy4.me` (und `fun.kombrink.page`, `ai.kombrink.page`) |
| `~/aibuddy4.me.backup-20270102-142308.tgz` (Live) | Backup vom 2. Jan 14:23 mit alter Struktur inkl. `start/`; nicht autoritativ |

## 3. Ergebnis des Source-/Deployment-Abgleichs

**Verfahren:** Frischer, isolierter Build in `/tmp/lp01-build` (`python3 website/build.py --out /tmp/lp01-build`) gegen vorhandenes `website/dist/` und gegen über HTTP abgerufene Live-Dateien verglichen (`diff -rq`, MD5).

### 3.1 Reproduzierbar aus Git (Commit `ba004f2`)

Der frische Build ist **byte-identisch** mit dem vorhandenen lokalen `website/dist/`. Gleiches gilt für die meisten Assets (z. B. `theme.css` MD5 `a8861ae1…`, `fonts.css` `2427c083…`, `config.json` `14cefb52…`, `layout-test.html` `9aeee034…`, `theme-test.html` `3a9f8507…`). Die Theme-Bridge, Fonts, Logo-Generierung und die Seiten `/about/`, `/contacts/`, `/layout-test.html`, `/theme-test.html` sind also reproduzierbar.

### 3.2 Abweichungen Live ↔ Git (manuelles Overlay auf diphda)

| Datei / Pfad | Git-Build (`ba004f2`) | Live |
|---|---|---|
| `index.html` (`/`) | Testseiten-Hub, 5003 Byte, MD5 `2ff0e637…` | Landingpage, 11180 Byte, MD5 `b83b7fa7…`, inkl. `landing.css`-Einbindung |
| `website-assets/landing.css` | existiert nicht | vorhanden (2613 Byte, `0ddbc188…`) — nur auf dem Server |
| `website-assets/i18n/{de,en,fr}.json` | 84 Schlüssel | 117 Schlüssel (+33 `land.*`-Schlüssel) — nur auf dem Server |
| `about/index.html`, `contacts/index.html` | Nav-Links auf `/start/` | Nav-Links auf `/` (je 2 geänderte Zeilen); sonst identisch |
| `start/index.html` (`/start/`) | vorhanden (6756 Byte) | **fehlt** → HTTP 404 |
| `website-assets/*` (CSS/JS, Fonts) | — | identisch (geprüft: `site.css`, `theme.js`, `i18n.js`, `components.css`, `favicon.svg`, Fonts) |

**Fazit:** Die live sichtbare Landingpage ist eine unversionierte, manuell auf einen alten Build gelegte Ebene. Sie ist im aktuellen Git-Stand nicht enthalten und kann aus keinem Commit reproduziert werden.

## 4. Ergebnis der Reproduzierbarkeitsprüfung

| Prüfung | Ergebnis |
|---|---|
| `python3 website/build.py --out /tmp/lp01-build` | erfolgreich (19692 Byte `theme.css`, 10267 Byte `theme.js`, 15 Font-Dateien, Skins `flat,soft,contrast,warm,forest,dim`, Locales `fr,en,de`) |
| Frischer Build vs. vorhandenes `website/dist/` | byte-identisch (keine Differenzen) |
| `python3 website/test/test_build.py` | 37 Tests OK |
| `node --test website/test/theme.test.mjs website/test/i18n.test.mjs` | 29 Tests OK |
| `python3 website/test/browser_compare.py` | OK (12 Kombinationen, max. Farbdelta 0/255) |
| `python3 website/test/logo_contrast.py --dist /tmp/lp01-build` | OK (12 Kombinationen) |
| Live-Stand aus Git reproduzierbar? | **Nein** — `index.html`, `landing.css`, erweiterte i18n-Kataloge und Nav-Änderungen existieren nur auf diphda |

## 5. Bestätigte Abweichungen und Auffälligkeiten

### 5.1 Hero-Logo: 224 × 224 px Container, 64 × 64 px sichtbares SVG — **bestätigt**

In der Live-Startseite steht `<span class="ab-logo ab-logo--hero"><svg class="ab-logo ab-logo--md" …>`. `.ab-logo--hero` ist `min(40vw, 14rem)` (max. 224 px), `.ab-logo--md` ist `4rem` (64 px). Das Muster existiert auch im Git-Build (`website/src/pages/start.html` nutzt `{{LOGO:start-hero}}` ohne Größenangabe → Default `md`; gerenderte `/start/` zeigt denselben Widerspruch). Die Nav- und Footer-Logos sind konsistent `md`.

### 5.2 Unterschiedlicher Entwicklungsstatus der Bildgenerierung — **bestätigt**

Live-Startseite listet „Bildgenerierung“ unter **Verfügbare Funktionen** („Bilder direkt im Chat generieren …“). Die Live-About-Seite (identisch zum Git-Build) führt Bildgenerierung ausdrücklich unter **Geplante Funktionen** („… sind geplant und noch nicht verfügbar“). Der Git-Stand hat diese Inkonsistenz nicht, weil die Startseite dort noch die alte, nicht-öffentliche Fassung ist.

### 5.3 Leerzeichen im `mailto:`-Link — **bestätigt**

In der Live-Startseite zweimal: `href="mailto: Langley@mailbox.org"` (Leerzeichen nach dem Doppelpunkt), Ankertext ohne Leerzeichen. Im Git-Stand kommt `mailto:` gar nicht vor (Kontaktseite nennt die E-Mail als „Noch nicht bereitgestellt“).

### 5.4 `website/src/pages/index.html` vs. ausgelieferte Startseite — **bestätigt**

Die Quelldatei im `main`-Branch ist ein interner Testseiten-Hub; die ausgelieferte Startseite ist eine eigenständige Landingpage mit Hero, Sektionen und eigenen `land.*`-Schlüsseln. Die Abweichung ist vollständig durch das manuelle Overlay erklärbar.

### 5.5 Weitere Inventur (Technik)

- **Seiten/URL-Pfade:** `/` (Live: Landingpage; Git: Hub), `/start/` (Git: vorhanden; Live: 404), `/about/`, `/contacts/`, `/layout-test.html`, `/theme-test.html`, `/config.json`.
- **Theme-Auflösung:** `theme.js` (synchron im `<head>`) liest read-only `lc:skin` / `theme` / `lc:locale` / `lc:motion` aus `localStorage`, fällt auf `uiDefaults` aus `/config.json` zurück, dann auf `navigator.language`, dann auf `en`. Setzt `data-skin`, `.dark`-Klasse, `lang`. Skins: `flat, soft, contrast, warm, forest, dim`; Locales: `fr, en, de`.
- **Sprachauflösung:** `i18n.js` (defer) validiert den Katalog gegen alle benötigten Schlüssel, Fallback-Kette über die Locales; shipped DOM-Sprache ist `de`. Live-Kataloge enthalten die `land.*`-Schlüssel nur auf dem Server.
- **Logo-Integration:** Geometrie aus `website/src/assets/aibuddy-icon.svg`; `build.py` erzeugt Instanzen mit eindeutigen IDs und Token-Farben (`--primary`, `--foreground`, Tönungen); `favicon.svg` wird aus derselben Geometrie gebaut.
- **CTA-Ziele (Live):** Primär-CTA `https://ai.kombrink.page/` (extern), Sekundär-CTA `/about/`, zusätzlich `mailto:` (s. 5.3). Im Git-Build ist der Start-CTA deaktiviert (`ab-btn--disabled`, „Testbereich ist noch nicht verfügbar“).
- **JavaScript:** Nur `theme.js` (Pre-Paint) und `i18n.js` (defer); keine weiteren Skripte, keine externen Requests.
- **Tests:** s. Abschnitt 4 — alle lokal ausgeführten Tests bestanden.

## 6. Empfehlung für den verbindlichen Ausgangsstand

**Verbindlicher Ausgangsstand für LP-02 ff.: Git-Commit `ba004f2` (main = develop), `website/src/` + `website/build.py`.** Das ist der einzige reproduzierbare, versionierte Stand.

Die live sichtbare Landingpage ist **Referenz, nicht Ausgangsstand**: Vor einem Redeploy muss das manuelle Overlay (Startseite, `landing.css`, `land.*`-i18n-Schlüssel, Nav-Umstellung auf `/`) in `website/src/` zurückgeholt und über `build.py` generiert werden. Bis dahin darf die Live-Version nicht als Source of Truth behandelt werden. Der vorhandene Server-Backup `aibuddy4.me.backup-20270102-142308.tgz` ist nur eine Momentaufnahme, kein Ersatz für das Repo.

## 7. Gesamtstatus und Blocker

**Gesamtstatus: PARTIAL.**

Begründung: Der Git-Stand ist eindeutig identifiziert und reproduzierbar; die Live-Abweichungen sind vollständig dokumentiert. Der aktuelle öffentliche Website-Stand ist jedoch **nicht** aus Git reproduzierbar, weil die Landingpage-Ebene ausschließlich auf diphda existiert.

**Separater Blocker / Korrekturmaßnahmen (nicht Teil von LP-01):**

1. Landingpage-Overlay aus `~/html/aibuddy4.me/` in `website/src/` zurückportieren (inkl. `landing.css`, `land.*`-Schlüssel, `/`-Routing) und über `build.py` bauen — eigener LP-Task.
2. Hero-Logo-Größenwiderspruch (`--hero`-Container vs. `--md`-SVG) — Entscheidung im LP-Task, gilt auch für den Git-`start`.
3. Bildgenerierungs-Statusangleichung Start vs. About — Redaktion.
4. `mailto:`-Leerzeichen entfernen — erst nach Rückport, nicht direkt auf dem Server.
5. `/start/`-Fehler auf Live (404) — Folge aus 1.
