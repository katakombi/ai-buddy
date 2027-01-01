<!-- pi-language: de -->
# R213 — Frontend-Nachzügler auf main + Autoscroll wiederhergestellt

<!--
Dieser Bericht dokumentiert, warum der Produktions-Build den Retry-Link
für generierte Bilder und das Autoscroll-Feature nicht enthielt, sowie
deren Wiederherstellung. Er ist secretfrei.
-->

## 0. Zusammenfassung

**Status: ABGESCHLOSSEN.** Die ausstehenden Commits von `develop` wurden
per Fast-Forward auf `main` übernommen (84 Commits, `main` war ein direkter
Vorfahre). Das Frontend wurde aus `develop` neu gebaut — mit dem
Retry-Link für `/img/`-Bilder (`c1ad57f`) und dem wiederhergestellten
Autoscroll-Patch — und nach `diphda:~/ai-buddy-prod/hyoai/` deployed
(Backup: `hyoai.pre-r213-20270101-113024.tar.gz`).

## 1. Befund: Warum die Lösung in der Produktion fehlte

- Der Retry-Link (Commit `c1ad57f`, 23.12.2026, `BlockedImage` mit
  Retry-Verzögerungen `[5000, 15000, 30000]` ms) lag nur auf `develop`
  und wurde nie nach `main` gemerged.
- Der diphda-Build (23.12. 22:50) enthielt den Background-Job-Tool
  (`8f362c2`) und die Upstream-SVG-Unterstützung, aber keine der
  Retry-Delays in den Chunks. Generierte Bilder zeigten daher einen
  404, bis der Nutzer manuell neu lud.
- Das AI-Buddy-Logo ist auf der Live-Seite sichtbar — der Build ist ein
  develop-Zustand nach `725f867`, aber vor `c1ad57f`.

## 2. Autoscroll: nicht verloren, nur nicht angewendet

Das Autoscroll-Feature liegt als Patch-File vor:
`config/patches/ai-buddy-autoscroll.patch` (Commit `5e8face`, 19.12.2026).
Es fügt ein `autoScroll`-Flag in `types/settings.ts`, einen Schalter in
`components/settings/tabs/BehaviorTab.tsx` und die Scroll-Logik in
`components/chat/message/MessageList.tsx` hinzu. Der Patch wurde bei der
Produktions-Build-Erzeugung nicht eingespielt (kein `autoScroll` in den
Live-Chunks; ein „autoscroll"-Treffer war ein Minifier-Artefakt).

## 3. Wiederherstellung

1. `main` per `git merge --ff-only develop` auf `a4f738b` (R212)
   vorgezogen. Verlauf und Subtree-Struktur bleiben erhalten; Upstream-
   Syncs (`git subtree pull --prefix=frontend`) funktionieren weiterhin.
2. Autoscroll-Patch angewendet:
   `git apply -p1 --directory=frontend config/patches/ai-buddy-autoscroll.patch`
   (sauber angewendet, `git apply --check` zuvor positiv).
3. `npm test`: 956 Tests bestanden. `tsc --noEmit` und `eslint` ohne
   Fehler (eine `exhaustive-deps`-Warnung in `MessageList.tsx` aus dem
   Patch selbst; Prettier-Mängel in 3 unberührten Dateien vorbestehend).
4. `npm run build` (statischer Export nach `frontend/out/`).
5. Deploy per tar-Pipe nach `diphda:~/ai-buddy-prod/hyoai/`, ohne
   Service-Neustart (Proxies lesen Dateien pro Request).
6. Arbeitsbaum danach wieder bereinigt (`git checkout -- frontend/`) —
   der Patch bleibt die Quelle der Wahrheit für künftige Upstream-
   Upgrades.

## 4. Verifikation

| Prüfung | Ergebnis |
| --- | --- |
| Retry-Array `[5e3,15e3,3e4]` in Live-Chunks | PASS (7 Chunks) |
| `autoScroll` / `display.autoScroll` in Live-Chunks | PASS (2 Chunks) |
| `https://ai.kombrink.page/` (lokal 127.0.0.1:8888) | PASS (HTTP 200) |
| Frontend-Tests | PASS (956/956) |
| tsc / eslint | PASS (0 Fehler) |

## 5. Hinweise

- Staging wurde nachgezogen: dasselbe Build nach
  `diphda:~/ai-buddy-staging/hyoai/` (Backup
  `hyoai.pre-r213-20270101-113636.tar.gz`, Retry-Array und `autoScroll`
  in den Live-Chunks verifiziert, Seite HTTP 200).
- Rollback: `tar -xzf ~/ai-buddy-prod/hyoai.pre-r213-20270101-113024.tar.gz
  -C ~/ai-buddy-prod` bzw. `tar -xzf ~/ai-buddy-staging/hyoai.pre-r213-20270101-113636.tar.gz
  -C ~/ai-buddy-staging` (oder tar-Pipe-Deploy des alten Inhalts).
