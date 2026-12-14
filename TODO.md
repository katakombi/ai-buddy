# Plan: Flux-3-Klein anbinden — echter Bildgenerator mit VRAM-Orchestrierung

Stand 2026-12-05. Ersetzt den Stub-Plan (Zeilen aller Stub-Arbeiten sind
abgeschlossen; Historie in `git log` und README).

## Ziel

`generate_image` liefert echte Bilder statt des Stubs: Anbindung des
flux3-klein-Servers auf gpu25 (`/home/holu/flux3-klein/flux3-klein-studio`),
mit VRAM-Orchestrierung über stratas elastic-VRAM-Mechanismus. Vor der
Generierung wird stratas VRAM-Bedarf gesenkt, damit ≥ 10 GB frei sind; nach
der Generierung stoppt der Dienst und strata bekommt sein VRAM zurück.

## Findings (2026-12-05, gpu25)

- **strata:** läuft mit `--vram-elastic` (Profile
  `launch-qwen4-35b-moe-ud-iq4_xs-256k`, Port 8890). Engine-Hilfe: der Befehl
  `VRAM <reserve_mib>` (`POST /v1/vram`) gibt VRAM zwischen Requests an andere
  Programme zurück und nimmt es später wieder zurück. Ist-Zustand via
  `GET /metrics`: `engine.vram.reserve_mib=512`, `expert_cache_mib≈15872`,
  `vram_free_mib≈1013`; `live.state` zeigt ob gerade generiert wird.
  API-Key liegt in `~/.local/state/strata/launch/<profile>.json` (`api_key`)
  und wird zur Laufzeit gelesen, nie hardcodiert.
- **flux3-klein-studio:** `run.sh` startet uvicorn (`app:app`) auf
  `KLEIN_PORT` (Default 7864, `KLEIN_HOST` Default 127.0.0.1). Asynchrone
  Job-API: `POST /api/generate` (multipart: `prompt`, optional `image` ×8,
  `width`/`height` Default 768 — über 1024×1024 greift ein 10-GiB-Limit,
  `seed`, `upsample` Default true, `steps`), `GET /api/jobs/<id>` mit
  `queued/upsampling/switching/loading/encoding/generating/done/error/cancelled`
  und `image_url` bei Done; dazu `POST /api/unload`, `GET /api/health`.
- **VRAM-Bedarf:** Peak ~7,8 GiB bei 1024×1024 (8-GiB-Allocator-Limit),
  ~8,2 GiB bei 2K (10-GiB-Limit) — passt zum geforderten ≥-10-GB-Fenster.
  Prompt-Upsampler standardmäßig an (`auto`: externer LLM-Server via
  `KLEIN_PROMPT_LLM_URLS` oder lokales gemma-4-E4B via llama.cpp, GPU nur bei
  ausreichend freiem VRAM, sonst CPU).
- **HyoAI-Limit:** Tool-Runner 60 s pro Call — ein echtes Bild (Studio-Cold-Start
  + Upsampler + Generierung + strata-Restore) dauert länger; der Call kann also
  nicht mehr blockieren. Neues Muster: Job sofort zurückgeben, Hintergrund-
  Orchestrierung, Viewer pollt den Job-Status.

## Geplante Architektur

1. **Orchestrierung im Proxy** (stdlib-only, wie der Rest): ein Orchestrator-
   Modul (`proxy/fluxctl.py`) mit den Schritten strata-idle-warten → strata
   verkleinern (`POST /v1/vram`, Ziel ≥ 10 GB frei, Readback-Verifikation) →
   Studio als Subprocess starten (`run.sh`, eigenes `KLEIN_PORT`,
   `CUDA_VISIBLE_DEVICES=0`) → Health-Poll → `POST /api/generate` →
   Job-Poll → Bildbytes aus `image_url` in den Proxy-Bildordner kopieren →
   Studio stoppen → strata-Reserve wiederherstellen (immer, auch bei Fehlern).
2. **Backend-Umschaltung:** Flag `--image-backend stub|flux` (flux als Ziel,
   stub als Fallback/Rollback; `HYOA_IMAGE_BACKEND` in `start-hyoai.sh`).
   Tool-Result-Text bei flux: Job-ID + Link + Hinweis „wird gerade erzeugt".
3. **Job-Status-Route:** `GET /img/<id>.json` liefert Status/Phase/Fehler für
   Poller; `GET /img/<id>.png` liefert solange 404/Platzhalter bis Done.
4. **Viewer-Polling:** `imgview.js` pollt beim Öffnen einespending Jobs
   `/img/<id>.json` und zeigt Fortschritt (deutsche Texte über
   `strings.de.json`), nach Done Bild + Download.
5. **Sicherheit:** genau ein Bild-Job zur Zeit (Lock); strata nur zwischen
   Requests verkleinern (`live.state`-Gate mit Timeout); Reserve nie unter das
   Arbeitsminimum von strata; `finally`-Restore; Timeouts für alle Warte-
   schleifen; nichts auf gpu25 löschen.

## Phasen

### Phase 1 — Orchestrierungs-Modul
- [x] `proxy/fluxctl.py`: strata-Metrics-Client (Key aus Launch-JSON), Idle-
      Gate, `vram set/restore` mit Verifikation, Studio-Start/-Stop als
      Subprocess, Generate/Job-Poll, Bild-Kopie; englische Logs/Fehler.
- [x] Unit-Test-artige Checks gegen die Live-Dienste im Idle-Fenster
      (Metrics lesen; Reserve setzen/zuücksetzen — bewusst und dokumentiert).

### Phase 2 — MCP-Tool-Backend flux
- [x] `generate_image`-Job-Record um Backend-Felder erweitern (`backend`,
      `phase`, `studio_job`, `seed`, `error`); Tool-Call startet Orchestrator-
      Thread und antwortet sofort mit Link + Status-JSON-Pfad.
- [x] Bild-Input aus dem Tool-Schema (`image.data`/`image.url`) als
      Multipart-Dateieingabe an `/api/generate` durchreichen.

### Phase 3 — Status-Route und Viewer-Polling
- [x] `GET /img/<id>.json` (Status/Phase/seed/error/finished).
- [x] `imgview.js`: Poll-Schleife mit Fortschritts-Text, Download erst bei
      Done; `strings.de.json`-Schlüssel ergänzen (deutsche UI-Texte).

### Phase 4 — Flags, Deploy
- [x] `--image-backend` (Default flux nach Freigabe), `HYOA_IMAGE_BACKEND`
      Rollback in `start-hyoai.sh`; Studio-Port/Verzeichnis als Flags.
- [x] Deploy nach gpu25 (rsync, Proxy-Neustart), Smoke-Test-Erweiterung.

### Phase 5 — Tests, Doku, Commit
- [x] Smoke-Test: Backend-Flag, Job-JSON, Stub-Fallback weiterhin grün.
- [x] E2E: echte Generierung im Chat (Tool-Call → Link → Lightbox zeigt
      Fortschritt → fertiges Bild + Download); Screenshot.
- [x] README-Abschnitt „Flux-3-Klein (echte Generierung)" inkl. VRAM-
      Orchestrierung, Rollback und Hinweis auf strata-Verhalten im Fenster.
- [x] Commit auf `main`.

## Festgelegte Entscheidungen (2026-12-05, Chat)

- **strata im Fenster:** Expert-Cache verkleinern (`POST /v1/vram`), Chat
  bleibt nutzbar; danach Reserve zurücksetzen. Kein kompletter strata-Stop.
- **Default-Auflösung:** 1024×1024 (16 Steps, Studio-Default-Upsampler an).
- **Orchestrierung:** Proxy-Thread (stdlib-only Modul), kein eigener Daemon.

## Hinweise

- „Leeres Frame" beim Stub-Link (Meldung 2026-12-05): veraltete Job-ID aus
  einer proxiesitzung davor → 404; Live-Probe zeigt 200 image/png für frische
  IDs. Kein Fehler.
- HyoAI-Quelltext bleibt unangetastet; Sprachregel: Proxy-Code englisch,
  UI-Texte des Viewers über Locale-Katalog.
## Nachtrag: Absicherung und Aufräumen (2026-12-05)

- [x] Rate-Limit pro IP auf /mcp: 6 tools/call pro Stunde (Fenster 3600 s),
      danach HTTP 429 + JSON-RPC -32029; nur tools/call zählt, IP aus
      X-Forwarded-For (von Uberspace gesetzt, live verifiziert).
- [x] Inaktive flux-studio-Instanz auf gpu25 Port 12345 (Start 13:28,
      360 MiB CUDA-Kontext) auf Anweisung des Nutzers gestoppt.

## Nachtrag: Inline-Bild und Lightbox-Fix (2026-12-05)

- [x] Der Link zum fertigen Bild wird durch ein echtes Inline-Bild ersetzt
      (MutationObserver + Job-Polling), mit Self-Healing bei React-Re-Render.
- [x] Lightbox-reopen-Bug behoben: die overlay-Variable wurde beim Schließen
      nicht geleert, dadurch blieb der nächste Öffnungsversuch unsichtbar.
- [x] Swap überspringt den Download-Link der Lightbox (er matchte vorher das
      Link-Muster und wurde selbst ersetzt, dadurch verschwand der
      Download-Button).
- [x] Headless-Tests: swap.js (Stub-Job pending→done, Reopen-Regression) und
      fluge2e.js (echte flux-Generierung, Inline-Swap, Lightbox, Reopen).

## Nachtrag: Rate-Limit-Schalter und IP-Exempt (2026-12-05)

- [x] /mcp-Rate-Limit um Allowlist ergänzt (--mcp-exempt bzw. HYOA_MCP_EXEMPT,
      Default: Egress-IP des Nutzers zum Testen) und HYOA_MCP_RATE=0 als
      kompletter Kill-Switch im Start-Skript verdrahtet.
- [x] Lokal verifiziert (exempt-IP 3x200 bei Limit 2, fremde IP ab 3. Call
      429) und live bestätigt (Public-Probe loggt "exempt from rate limit").

## Nachtrag: Doppelbild in der Lightbox (2026-12-05)

- [x] Ursache: der Overlay-Hintergrund war nur 65 % deckend, das Inline-Bild
      dahinter blieb klar erkennbar und wirkte als zweites, versetztes Exemplar
      (Pixelprobe: Helligkeit 70 vs. 202 ohne Overlay).
- [x] Fix: Inline-Kopie per body-Klasse ausgeblendet, solange die Lightbox
      offen ist; Hintergrund auf 85 % deckend; Pixelprobe danach 37 vs. 245.
- [x] Hinweis für offene Tabs: imgview.js wird mit no-store ausgeliefert, aber
      ein bereits offener Tab hält das alte Skript im Speicher — einmal neu
      laden.

## Entscheidung 2026-12-05: hyoai bleibt ungeforkt

- [x] Anhänge-basierte Photo-Edits (z. B. Hintergrund entfernen) bleiben
      unverbessert: hyoai schickt Anhänge als data-URI ins Modell, und ein
      MB-großer base64-Echo im Tool-Argument ist weder im 4096-Token-Output-
      Limit noch reproduzierbar zuverlässig. Der Proxy kann das Modell-Argument
      nicht ersetzen, ohne mit dem Frontend-Quelltext zu kollidieren.
- [x] Grundentscheidung: kein Fork der hyoai-Web-UI; alle proxy-injizierten
      Features (Mic, imgview, /mcp-Bildtool) bleiben additiv neben dem
      stock-Frontend. Falls irgendwann geforkt wird, bewusst anders aufsetzen.

## Offen: Bild-Link fehlt manchmal in der finalen Antwort (Analyse, noch nicht umgesetzt)

- [x] Tool-Result-Text im Proxy um eine explizite Anweisung ergänzen, den
      /img/-Link als Markdown-Bild in die finale Antwort zu aufnehmen
      (größter Hebel, proxy-only).
- [x] Optional ein Satz im systemPrompt (config.json): nach einem
      generate_image-Aufruf den zurückgegebenen Link immer einbinden
      (beides umgesetzt: Echo-Zeile im Tool-Result-Text, systemPrompt-Satz
      mit seedVersion-Bump auf 2, damit Bestandsnutzer neu seeden).
- [ ] finish_reason im Proxy mitloggen, um Kürzung (4096-Token-Cap,
      v. a. bei thinking) von wirklichem Weglassen zu unterscheiden.
- Befund: hyoai rendert Tool-Results im Transcript nie (MessageRow gibt bei
      role === "tool" null), der Link ist also nur über die finale Antwort
      sichtbar; in langen Conversations mit Bild-Uploads verdrängt das
      Beschreibungs-Muster den Link-Echo, thinking verkürzt die Antwort
      zusätzlich (geteilter 4096-Token-Budget).

## Frontend als Git-Subtree (umgesetzt 2026-12-09)

- [x] `frontend/` ist keine statische Kopie mehr, sondern ein Git-Subtree von
      `zenetys/hyoai` bei Tag `v1.8.2` (squash-importiert), plus deutscher
      Locale als Overlay-Commit `dbb37b7` (`messages/de.json` mit 881 Schlüsseln,
      inklusive der fünf in 1.8.x neuen mixed-content/learn-more-Keys, und das
      Locale-Plumbing in `types/settings.ts`, `lib/i18n.ts`, `types/plugin.ts`,
      `lib/url.ts`, `app/layout.tsx`).
- [x] Upstream-Remote `hyoai-upstream` -> `github.com/zenetys/hyoai` im Repo;
      Release-Merges laufen künftig über
      `git subtree pull --prefix=frontend hyoai-upstream <tag> --squash`,
      danach Locale-Overlay neu anwenden (klein: 1 JSON + 5 kleine Edits),
      `npm run build` und rsync von `frontend/out` nach `gpu25:~/hyoai/out`.
- [x] Voll-Build verifiziert (statischer Export enthält deutschen Katalog).
- Hinweis: `frontend/public/config.json` ist im Repo ein Build-Artefakt
      (gitignored); der Bind nach `gpu25:~/hyoai/public/config.json` läuft über
      `scripts/sync-to-gpu25.sh --with-live-config`.
- Der historische Fork `katakombi/hyoai` (v1.7.3 + `add-german-locale`) bleibt
      als Archiv bestehen und wird nicht weitergeführt.

## Standardroutine bei einem hyoai-Versionsanstieg (verbindlich)

- [ ] 1. `git fetch hyoai-upstream --tags` und neuen Tag prüfen
      (`git ls-remote --tags hyoai-upstream`).
- [ ] 2. `git subtree pull --prefix=frontend hyoai-upstream <tag> --squash`;
      Konflikte im Locale-Overlay auflösen (Overlay ist klein: `messages/de.json`
      plus fünf kleine Edits in `types/settings.ts`, `lib/i18n.ts`,
      `types/plugin.ts`, `lib/url.ts`, `app/layout.tsx`), danach den Title-Patch
      `config/patches/ai-buddy-title.patch` erneut anwenden (aus `frontend/` mit
      `git apply -p1 ../config/patches/ai-buddy-title.patch`; er ändert den
      Metadata-Block in `app/layout.tsx`, einen anderen Bereich als die
      Locale-Overlay-Edits).
- [ ] 3. **Locale-Audit (Pflichtschritt, kein Weglassen):**
      a. Key-Parität prüfen: jede neue Upstream-Key muss in
         `frontend/messages/de.json` vorhanden sein (Skript: flache Keys von
         `de.json` vs. `en.json` vergleichen).
      b. Neue Einträge **mit gewells gemma auf gpu25 übersetzen**
         (`http://127.0.0.1:8889/v1/chat/completions`, Modell
         `gemma-4-31b-g32`, Prompt: natürliche, knappe German-Ui-Form,
         Umlaute, Platzhalter {x} unverändert, nur JSON zurückgeben) —
         gemma hat nachweislich gute Übersetzungsfähigkeiten; eigene
         Übersetzungen sind nur Fallback, wenn gemma nicht erreichbar ist.
      c. Umlaut-Audit: keine ae/oe/ue-Transliterationen
         (Loeschen -> Löschen, Laedt -> Lädt, Kuerzlich -> Kürzlich, ...);
         korrekte German-Wörter (eventuell, Quellen, neuesten, muss, ...)
         nicht anfassen.
- [ ] 4. `cd frontend && npm ci && npm run build`; Build muss clean durchlaufen.
- [ ] 5. Deploy: `rsync` von `frontend/out` nach `gpu25:~/hyoai/out`
      (ohne `--delete`), kein Proxy-Restart nötig (statischer Export wird
      pro Request von der Platte gelesen); public site stichprobenartig prüfen.
- [ ] 6. Commit + Push auf `github.com/katakombi/ai-buddy`.

## Durchlaufen am 2026-12-09 (v1.7.3 -> v1.8.2)

- [x] Subtree auf v1.8.2, Locale-Overlay neu applied (Commit dbb37b7).
- [x] Audit: keine fehlenden Keys (881/881 Parität), keine
      englisch-only-Einträge; 7 ae/oe/ue-Transliterationen aus dem alten
      1.7.3-Katalog auf Umlaute korrigiert (Löschen, Lädt, Kürzlich,
      Geändert, löschen, gelöscht, ausgeführt).
- [x] Die fünf in 1.8.x neuen Keys (mixed-content/learn-more) mit gemma
      (gemma-4-31b-g32 auf gpu25) übersetzen lassen und übernommen.
- [x] Build clean; Deploy auf gpu25:~/hyoai/out; Push auf GitHub.

## Durchlaufen am 2026-12-12 (v1.9.0 -> v1.9.1, Task 15c)

- [x] Subtree-Pull auf v1.9.1 (Tag `b73b48f`, `--squash`, ohne Re-Initialisierung):
      Commit `a8cafcd` plus Merge `6ecccb4` — genau die 5 erwarteten Dateien.
- [x] Locale-Audit: keine neuen Upstream-Keys (`de.json` bleibt bei 911 Schlüsseln,
      Parität zu en/fr), daher keine Übersetzung, kein Umlaut-Fehler. Einziger
      Verhaltenswechsel (933897e): `resolveLocale()` plus
      `UNSUPPORTED_BROWSER_LOCALE 'en'`; der Upstream-Test `locale.test.ts` (nimmt
      an, `de` sei ungültig) wurde in einem separaten Overlay-Commit `370cbd9` an
      das Overlay angepasst.
- [x] Verifikation: Vitest 925/925, `tsc --noEmit` und ESLint grün; `prettier
      --check` meldet nur die vendored `headless.test.ts` (vorbestehend, nicht
      umformatiert); kein `package-lock.json` ergänzt (bewusste Entscheidung).
- [x] Ein gemeinsamer statischer Build (Next.js 16.4.6 Turbopack, 6 Seiten,
      197 Dateien, Version 1.9.1 eingebettet) für Produktion und Staging.
- [x] Deploy Produktion: Blue-Green-Swap auf gpu25 (kein Proxy-Neustart, Rollback
      bereit), Validierung bestanden, Monitor stabil. Deploy Staging: statische
      Auslieferung über Backend 8887 (WebUI-Auslieferung plus `/llm`-Weiterleitung),
      siehe `docs/deployment/staging-gateway-adapter.md` § 11.
- [x] Commit + Push ausschließlich auf `develop`.
