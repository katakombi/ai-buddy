# LP-04c — Deployment (aibuddy4.me)

**Status:** PASS  
**Deployed:** 2027-01-02 16:55 CET (sofort nach Commit, auf Wunsch des Operators)  
**Deployment-Commit:** `7b8d794` (LP-04c) auf `develop`  
**Live-URL:** https://aibuddy4.me/

## 1. Backup und Rollback

- Backup: `~/backups-aibuddy4/aibuddy4.me-pre-lp04c-20270102-165534` (592 K, 39 Dateien, LP-04b-Stand)
- Prüfsummen-Manifest: `~/backups-aibuddy4/aibuddy4.me-pre-lp04c-20270102-165534.md5`
- Verdrängter Live-Stand (Swap): `~/html/aibuddy4.me.prev-20270102-165534`

**Rollback:** `~/html/aibuddy4.me` durch `~/html/aibuddy4.me.prev-20270102-165534` ersetzen.

## 2. Verfahren

Wie üblich: `develop`-HEAD geprüft, Backup erstellt, zwei isolierte Builds byte-identisch (`test_build.py` 42 Tests OK), Build per `tar` nach `~/html/aibuddy4.me.new` übertragen, Prüfsummen im Staging und live gegen den lokalen Build abgeglichen (39 Dateien), Directory-Swap. Keine manuellen Änderungen an generierten Dateien. `X-Robots-Tag: noindex, nofollow` unverändert.

## 3. Prüfergebnisse

- **Live-Abgleich:** Alle 39 Dateien identisch zum lokalen Build.
- **Probes:** `/`, `/privacy/`, `/licenses/`, `theme-switcher.js`, `site.css`, `i18n/de.json` → 200; `x-robots-tag: noindex, nofollow` gesetzt; SVG-Icons tragen jetzt `width="24" height="24"`.
- **Chat-App:** `ai.kombrink.page/` und `/healthz` → 200, unverändert.

**Kein Push. Bitte am Android-Standardbrowser testen — der Geräte-Nachweis für LP-04c steht noch aus.**
