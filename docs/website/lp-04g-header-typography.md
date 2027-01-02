# LP-04g — Header Typography Alignment

**Status:** PASS  
**Deployed:** 2027-01-02 17:28 CET (sofort nach Commit)  
**Deployment-Commit:** `014dc4b` (LP-04g) auf `develop`  
**Live-URL:** https://aibuddy4.me/

## 1. Backup und Rollback

- Backup: `~/backups-aibuddy4/aibuddy4.me-pre-lp04g-20270102-172849` (620 K, 39 Dateien, LP-04f-Stand)
- Prüfsummen-Manifest: `~/backups-aibuddy4/aibuddy4.me-pre-lp04g-20270102-172849.md5`
- Verdrängter Live-Stand (Swap): `~/html/aibuddy4.me.prev-20270102-172849`

**Rollback:** `~/html/aibuddy4.me` durch `~/html/aibuddy4.me.prev-20270102-172849` ersetzen.

## 2. Änderungen

- Schriftzug und Navigationslinks teilen eine Typografie: Outfit (`--ab-font-display`), `1rem`, `line-height: 1.2`, `font-weight: 700` — bei allen Viewportgrößen (die abweichenden mobilen Schriftgrößen 0,9375rem/0,875rem wurden entfernt).
- Links und Brand haben `min-height: 2.75rem` mit Flex-Zentrierung: Schriftzug, Logo und die beiden Icon-Buttons liegen auf einer gemeinsamen vertikalen Mittelachse.
- Aktive Seite ausschließlich über die HyoAI-Primärfarbe (`--primary`) markiert — weder bei Nav-Links noch beim Schriftzug weicht das Gewicht ab.
- Keine absoluten Positionierungen, keine Pixel-Offsets; Header-Struktur, Logo-Geometrie und Touch-Ziele (44 px) unverändert.

## 3. Verifikation

- Zwei isolierte Builds byte-identisch; `test_build.py` 43 Tests OK; Node-Tests 35 OK; `browser_compare.py`, `logo_contrast.py` OK.
- CDP Desktop: Schriftzug und Link identisch (Outfit, 16 px, 19,2 px Zeilenhöhe, Gewicht 700); vertikale Zentren aller Header-Elemente exakt gleich (36 px). Aktiver Link/Brand: Primärfarbe bei unverändertem Gewicht 700.
- CDP 320/360/390 px × DE/EN/FR: einzeilig (53 px), keine horizontalen Überläufe, Touch-Ziele 44 px, identische Gewichte/Zeilenhöhen.
- Live: alle 39 Dateien hash-identisch zum Build; `x-robots-tag: noindex, nofollow` unverändert; Chat-App (`ai.kombrink.page/`, `/healthz`) → 200.

**Kein Push. STOP — auf manuelle visuelle Abnahme warten.**
