# LP-04e — Language Switcher

**Status:** PASS  
**Deployed:** 2027-01-02 17:10 CET (sofort nach Commit)  
**Deployment-Commit:** `e73b024` (LP-04e) auf `develop`  
**Live-URL:** https://aibuddy4.me/

## 1. Backup und Rollback

- Backup: `~/backups-aibuddy4/aibuddy4.me-pre-lp04e-20270102-171019` (596 K, 39 Dateien, LP-04d-Stand)
- Prüfsummen-Manifest: `~/backups-aibuddy4/aibuddy4.me-pre-lp04e-20270102-171019.md5`
- Verdrängter Live-Stand (Swap): `~/html/aibuddy4.me.prev-20270102-171019`

**Rollback:** `~/html/aibuddy4.me` durch `~/html/aibuddy4.me.prev-20270102-171019` ersetzen.

## 2. Änderungen

- Sprachbutton (Lucide `languages`) direkt links neben dem Theme-Button; Optionen in Muttersprache (Deutsch / English / Français), `check` auf der aktiven Sprache. Keine Länderflaggen.
- Neue `setLocale()`-Methode der Theme-Bridge: schreibt ausschließlich `lc:locale` (nur `de`/`en`/`fr`), löst sofort `ab-theme-change` aus, sodass `i18n.js` ohne Reload neu rendert; Storage-Fehler → In-Memory-Fallback (analog `setMode`). Neue `language-switcher.js` (Vanilla, keine Abhängigkeiten), Tastatur-/Escape-/Pfeiltastenbedienung wie beim Theme-Switcher, defensive Initialisierung (versteckt bis `ab-lang--ready`, Menü initial geschlossen, intrinsische SVG-Größen).
- Die Landingpage erhielt `data-page="landing"` und `page.landing.title`-Schlüssel, damit auch der Dokumenttitel je Sprache aktualisiert wird (vorher blieb er deutsch).

## 3. Verifikation

- Zwei isolierte Builds byte-identisch; `test_build.py` 43 Tests OK; Node-Tests 35 OK; `browser_compare.py`, `logo_contrast.py` OK.
- CDP: Sprachwechsel DE→EN→FR→DE sofort wirksam (`html lang`, H1, Nav, Dokumenttitel, `check`, `localStorage.lc:locale`); Persistenz nach Reload und Seitenwechsel (`/`, `/about/`, `/contacts/`); Kombination Dark + EN geprüft.
- Header: einzeilig bei 360/390 px (55 px hoch, Touch-Ziele 44 px, kein horizontaler Überlauf), 73 px bei 1440 px; Sprachbutton links vom Theme-Button.
- Live: alle 39 Dateien hash-identisch zum Build; `/`, `/about/`, `/contacts/`, `/privacy/`, `/licenses/`, `language-switcher.js` (versioniert `?v=4522b9c4`) → 200; `x-robots-tag: noindex, nofollow` unverändert; Chat-App (`ai.kombrink.page/`, `/healthz`) → 200.

**Kein Push. STOP — auf manuelle visuelle Abnahme warten.**
