# LP-04f — Header Simplification

**Status:** PASS  
**Deployed:** 2027-01-02 17:20 CET (sofort nach Commit)  
**Deployment-Commit:** `2396fd8` (LP-04f) auf `develop`  
**Live-URL:** https://aibuddy4.me/

## 1. Backup und Rollback

- Backup: `~/backups-aibuddy4/aibuddy4.me-pre-lp04f-20270102-172050` (620 K, 39 Dateien, LP-04e-Stand)
- Prüfsummen-Manifest: `~/backups-aibuddy4/aibuddy4.me-pre-lp04f-20270102-172050.md5`
- Verdrängter Live-Stand (Swap): `~/html/aibuddy4.me.prev-20270102-172050`

**Rollback:** `~/html/aibuddy4.me` durch `~/html/aibuddy4.me.prev-20270102-172050` ersetzen.

## 2. Änderungen

- Separater Navigationslink „Start“ auf allen Viewportgrößen entfernt.
- Verbindliche Reihenfolge: Logo + AI-Buddy | Über | Kontakt | Sprachbutton | Theme-Button.
- Logo und Schriftzug bilden gemeinsam den Link zur Startseite (`/`); auf der Startseite trägt die Brand `aria-current="page"`; Screenreader-Beschriftung über `data-i18n="nav.start"` (Start / Home / Accueil). Keine CSS-Änderungen nötig — die einzeilige Darstellung blieb erhalten.

## 3. Verifikation

- Zwei isolierte Builds byte-identisch; `test_build.py` 43 Tests OK.
- CDP bei 320, 360, 390 und 1440 px, jeweils DE/EN/FR: einzeilig (55 px Header bei 320–390 px), keine horizontalen Überläufe (`scrollWidth` = Viewportbreite), Touch-Ziele 46 px, beide Einstellungsmenüs vollständig innerhalb des Viewports erreichbar. Der Schriftzug wurde nicht ausgeblendet.
- Live: alle 39 Dateien hash-identisch zum Build; Brand mit `aria-current="page"` auf `/`; kein `data-nav="start"` mehr; `x-robots-tag: noindex, nofollow` unverändert; Chat-App (`ai.kombrink.page/`, `/healthz`) → 200.

**Kein Push. STOP — auf manuelle visuelle Abnahme warten.**
