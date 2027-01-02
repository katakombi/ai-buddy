# LP-04b — Deployment (aibuddy4.me)

**Status:** PASS  
**Deployed:** 2027-01-02 16:37 CET (nach ausdrücklicher Freigabe)  
**Deployment-Commit:** `cdfdc72` (LP-04b) auf `develop`  
**Live-URL:** https://aibuddy4.me/

## 1. Backup und Rollback

- Backup: `~/backups-aibuddy4/aibuddy4.me-pre-lp04b-20270102-163709` (564 K, 36 Dateien, LP-04a-Stand)
- Prüfsummen-Manifest: `~/backups-aibuddy4/aibuddy4.me-pre-lp04b-20270102-163709.md5`
- Verdrängter Live-Stand (Swap): `~/html/aibuddy4.me.prev-20270102-163709`

**Rollback:** `~/html/aibuddy4.me` durch `~/html/aibuddy4.me.prev-20270102-163709` ersetzen (oder aus `~/backups-aibuddy4/` zurückspielen).

## 2. Verfahren

Wie in `docs/website/lp-04a-deployment.md`: sauberer `develop`-HEAD geprüft, Backup erstellt, zwei isolierte Builds byte-identisch (`test_build.py` 41 Tests OK, Node-Tests 32 OK), Build per `tar` nach `~/html/aibuddy4.me.new` übertragen, Prüfsummen im Staging gegen den lokalen Build abgeglichen (39 Dateien), Directory-Swap. Keine manuellen Änderungen an generierten Dateien. Der per-Domain gesetzte Header `X-Robots-Tag: noindex, nofollow` blieb unverändert bestehen.

## 3. Prüfergebnisse

- **Live-Abgleich:** Alle 39 Dateien in `~/html/aibuddy4.me` mit identischen MD5-Prüfsummen wie der lokale Build (`index.html` `b23e231558115c24d8d51dd57eda6d3d`).
- **HTTP/HTTPS:** `/`, `/about/`, `/contacts/`, `/privacy/`, `/licenses/`, `/dev/`, `/start/`, `/config.json`, `theme.css`, `theme.js`, `theme-switcher.js`, `landing.css`, `site.css`, `icons/LICENSE.txt`, i18n `de/en/fr` → alle 200; HTTP → 301 auf HTTPS; unbekannte Pfade → 404.
- **Inhalt:** Hero-H1 unverändert; Theme-Button und drei Menüeinträge im gerenderten HTML; `id="impressum"` auf der Kontaktseite; `x-robots-tag: noindex, nofollow` auf `aibuddy4.me`.
- **Chat-App:** `https://ai.kombrink.page/` → 200, `/healthz` → 200, unverändert.

**Kein Push. Auf visuelle und redaktionelle Abnahme durch den Operator warten.**
