# LP-04a — Landingpage Deployment for Visual Review

**Status:** PASS  
**Deployed:** 2027-01-02 16:16 CET  
**Deployment-Commit:** `7ea468d41a19510a1b78f67434ce5a2aa64afeeb` (LP-04) auf `develop`  
**Live-URL:** https://aibuddy4.me/

## 1. Backup und Rollback

Vor dem Deployment wurde der vorherige Live-Stand vollständig gesichert:

- Backup: `~/backups-aibuddy4/aibuddy4.me-pre-lp04a-20270102-161631` (548 K, 33 Dateien)
- Prüfsummen-Manifest: `~/backups-aibuddy4/aibuddy4.me-pre-lp04a-20270102-161631.md5`
- Verdrängter Live-Stand (Swap): `~/html/aibuddy4.me.prev-20270102-161631`

**Rollback:** `~/html/aibuddy4.me` durch `~/html/aibuddy4.me.prev-20270102-161631` ersetzen (oder aus `~/backups-aibuddy4/` zurückspielen), danach `uberspace web header del aibuddy4.me/ X-Robots-Tag` nur, wenn der Indexierungsschutz nicht mehr gewünscht ist.

## 2. Build- und Deployment-Verfahren (für weitere LP-Tasks)

1. `develop`-HEAD und sauberen Working Tree prüfen (`git status`, `git log -1`).
2. Vorherigen Live-Stand sichern: `cp -a ~/html/aibuddy4.me ~/backups-aibuddy4/aibuddy4.me-pre-<task>-<timestamp>` + `md5sum`-Manifest.
3. Reproduzierbaren Build erstellen: `python3 website/build.py --out /tmp/<task>-build` (zweimal, `diff -rq` auf Byte-Identität); Tests ausführen (`python3 website/test/test_build.py`, Node-Tests, `browser_compare.py`, `logo_contrast.py`).
4. Build per `tar` nach `~/html/aibuddy4.me.new` übertragen und dort Prüfsummen gegen den lokalen Build abgleichen.
5. Directory-Swap: altes Verzeichnis nach `~/html/aibuddy4.me.prev-<timestamp>` verschieben, Staging nach `~/html/aibuddy4.me` umbenennen. Keine manuellen Änderungen an generierten Dateien.
6. Indexierungsschutz (Pre-Launch): `uberspace web header set aibuddy4.me/ X-Robots-Tag "noindex, nofollow"` (per Domain, nicht `.htaccess`).
7. Verifizieren: Live-Prüfsummen gegen Build, HTTP/HTTPS-Probes aller Seiten/Assets/i18n-Kataloge, CTA-Ziele, Chat-App (`ai.kombrink.page/`, `/healthz`) unverändert.

## 3. Prüfergebnisse (2027-01-02 16:16–16:17 CET)

- **Build:** Zwei isolierte Builds byte-identisch; `test_build.py` 40 Tests OK.
- **Live-Abgleich:** Alle 36 Dateien in `~/html/aibuddy4.me` mit identischen MD5-Prüfsummen wie der lokale Build (z. B. `index.html` `afef62cdc7191707aebd11b7f50f82e3`).
- **HTTP/HTTPS:** `/`, `/about/`, `/contacts/`, `/dev/`, `/start/` (Redirect auf `/`), `/layout-test.html`, `/theme-test.html`, `/config.json`, `theme.css`, `landing.css`, `site.css`, `icons/LICENSE.txt`, i18n `de/en/fr`, Fonts → alle 200; HTTP → 301 auf HTTPS; unbekannte Pfade → 404.
- **Indexierungsschutz:** `x-robots-tag: noindex, nofollow` auf `aibuddy4.me` (HTTP/2 200); `fun.kombrink.page` ohne den Header (korrekt).
- **CTA/Nav:** „Verwenden“ → `https://ai.kombrink.page/`; „Registrieren“ deaktiviert; Nav auf `/`, `/about/`, `/contacts/`; Icons und Sprachkataloge (120 Schlüssel je Sprache) ausgeliefert.
- **Chat-App:** `https://ai.kombrink.page/` → 200, `/healthz` → 200, unverändert.

**STOP nach erfolgreichem Deployment. Auf visuelle und redaktionelle Abnahme durch den Operator warten.**
