# LP-04h — Adjacent Header Icon Buttons

**Status:** PASS  
**Deployed:** 2027-01-02 17:40 CET (sofort nach Commit)  
**Deployment-Commit:** `959fbaf` (LP-04h) auf `develop`  
**Live-URL:** https://aibuddy4.me/

## 1. Backup und Rollback

- Backup: `~/backups-aibuddy4/aibuddy4.me-pre-lp04h-20270102-174040` (620 K, 39 Dateien, LP-04g-Stand)
- Prüfsummen-Manifest: `~/backups-aibuddy4/aibuddy4.me-pre-lp04h-20270102-174040.md5`
- Verdrängter Live-Stand (Swap): `~/html/aibuddy4.me.prev-20270102-174040`

**Rollback:** `~/html/aibuddy4.me` durch `~/html/aibuddy4.me.prev-20270102-174040` ersetzen.

## 2. Änderung

Sprach- und Theme-Button stehen jetzt direkt beieinander: Beide Switcher sind in einem gemeinsamen `.ab-nav__controls`-Container (`inline-flex`, `margin-left: auto`) gruppiert, statt durch den Nav-Container-Gap getrennt zu werden. Die JS-gesteuerte Sichtbarkeit (`--ready`) bleibt unverändert.

## 3. Verifikation

- Zwei isolierte Builds byte-identisch; `test_build.py` 43 Tests OK.
- CDP bei 320, 360 und 1440 px: Abstand zwischen den Buttons exakt 0 px, einzeilig, keine horizontalen Überläufe.
- Live: alle 39 Dateien hash-identisch zum Build; `x-robots-tag: noindex, nofollow` unverändert; Chat-App (`ai.kombrink.page/healthz`) → 200.

**Kein Push.**
