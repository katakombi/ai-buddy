# AI-Buddy-Webfrontend — Analyse und Architekturplanung (Task 17.0)

Stand: 2026-12-15 · Branch: `develop` · Referenz-Commit: `6c010c9`
Auftrag: reine Analyse und Dokumentation (Meilenstein 17), keine Implementierung.

**Legende für Erkenntnisstatus:**

- **[V]** — am Quellcode, an den Deployment-Skripten oder live (read-only) verifiziert
- **[A]** — Annahme, noch nicht verifiziert (in den Folgetasks zu prüfen)
- **[E]** — Empfehlung/Entwurfsentscheidung dieser Analyse

Zielbild: ein eigenständiger, statischer AI-Buddy-Webauftritt (Landingpage, About,
Testen, Statistik, Registrierungs-Stub), der sich visuell und funktional nahtlos in
HyoAI einfügt. Registrierung und Statistik sind in Meilenstein 17 reine Stubs mit
lokalen Mock-Daten. Das Gateway bleibt die einzige Instanz für Authentifizierung
und Autorisierung; die Zugangserkennung dieser Website dient ausschließlich der
Navigation.

---

## 1. Zusammenfassung der Entscheidungen

| Entscheidung | Wert | Status |
|---|---|---|
| Verwendete HyoAI-Version | v1.9.1 (Repo und Auslieferung identisch, md5-gleich) | [V] |
| Build-Prozess | `npm run build` → statischer Export `frontend/out/`, nie committet | [V] |
| Routing-Variante | **A**: HyoAI bleibt unter `/`, Landingpage unter `/start/`, Einstieg per clientseitigem Gate-Skript (injiziert) | [E] |
| Theme-Integration | automatisierte Extraktion der Token-Blöcke aus `frontend/app/globals.css` + `app/appearance/*.css` beim Website-Build, keine manuelle Farbpalette | [E] |
| Font-Integration | woff2-Dateien des HyoAI-Builds werden beim Website-Build kopiert (OFL-lizenziert), `@font-face` mit stabilen Namen; die Zuordnung darf nicht über Dateinamen/Reihenfolge laufen (R115, Task 17.2) | [E] |
| LocalStorage-Zugriff | strikt lesend, validiert, mit Fallback-Kette; nie schreiben, nie Werte ausgeben | [E] |
| Navigationsoverlay | Web Component mit Shadow DOM, über das bestehende Injektionsmuster ausgeliefert | [E] |
| Website-Stack | HTML + CSS + Vanilla-JS, Build-Skript in Python-3-Standardsbibliothek (Repo-Konvention) | [E] |
| Deployment (17.8) | nur Staging (diphda), additive Dateien unter reserved Subpfaden + ein Gate-Injektion; Produktion erst in späterem Meilenstein mit Betreiber-Freigabe | [E] |

---

## 2. Ist-Zustand (verifiziert)

### 2.1 HyoAI-Version und Build-Prozess

**Versionen [V]:**

- `frontend/package.json`: `"name": "hyoai"`, `"version": "1.9.1"`.
- Git-Historie: `6ecccb4` "Squash-merge hyoai v1.9.1", davor `6ba7b43` v1.9.0,
  Subtree-Import `e7dc492` aus `hyoai-upstream` (https://github.com/zenetys/hyoai.git).
- Changelog (`frontend/CHANGELOG.md`, generiert von `scripts/changelog.mjs`):
  1.9.1 (2026-12-12) ist ein Patch für die Sprachauswahl bei nicht
  fr/en-Browsern (Fallback Englisch statt Französisch).
- **Live-Verifikation (read-only, 2026-12-15):** `md5sum index.html` ist auf
  localhost (`frontend/out/`), gpu25 (`~/hyoai/out`, Produktion) und diphda
  (`~/ai-buddy-staging/hyoai`, Staging) identisch
  (`4a6571cfe28271d428afa16615034cda`, alle mit mtime 2026-12-14 21:00:37 +0100).
  Produktion und Staging laufen damit auf demselben v1.9.1-Export.
- **Divergenz zur Dokumentation [V]:** `docs/deployment/production-baseline.md`
  (Stand 2026-12-12, Tag `prod-baseline-20261212`) vermerkt für das ausgelieferte
  `~/hyoai/out` noch v1.9.0 ("entspricht laut Task-Description … v1.9.0"). Das ist
  durch den 15c-Updatestand superseded (`docs/deployment/staging.md`: "HyoAI-Frontend
  … v1.9.1 (Produktion + Staging, gemeinsamer statischer Build, Blue-Green-Swap mit
  Rollback)"). Die Baseline wird nicht stillschweigend korrigiert (Regel 12); diese
  Stelle ist als veralteter Hinweis zu lesen.

**Build-Prozess [V]:**

- `frontend/package.json`-Skripte:
  - `prebuild`: `node scripts/changelog.mjs --from CHANGELOG.md`
    (schreibt `data/changelog.json`, gitignored)
  - `build`: `next build` → bei `NODE_ENV=production` statischer Export nach `out/`
    (`next.config.ts`: `output: "export"`, `trailingSlash: true`,
    `images.unoptimized: true`, `basePath: process.env.BASE_PATH`)
  - `start`: `npx serve out -p 4118` (lokaler Test-Server)
  - `dev`: `next dev -H 127.0.0.1 -p 4117`; `proxy`: `node scripts/proxy.mjs`
    (lokaler CORS-Forwarding-Proxy für die Entwicklung, loopback, streamt chunkweise)
  - `check`: `tsc --noEmit && eslint . && prettier --check .`; `test`: `vitest run`
- `frontend/out/` ist **gitignored** (`frontend/.gitignore`: `/out/`, `.next/`,
  `node_modules/`) — der Export wird nie committet, Deployment erfolgt per
  Build + rsync aus dem Repo.
- `config/config.json` ist **kein Build-Input** (`docs/deployment/config-management.md`
  Abschnitt 4, [V]): `frontend/public/` enthält nur die Vorlage
  `config.example.json`; der Build erzeugt kein `out/config.json`. Das Frontend holt
  `config.json` zur Laufzeit, Server seeden bei jeder Seitenanfrage. Ein
  Config-Update erfordert niemals einen neuen Build.

**Deployment-Skripte [V]:**

- `scripts/sync-to-gpu25.sh`: rsync `proxy/` → gpu25`~/ai-buddy/gewell-setup/` und
  `config/` → gpu25`~/ai-buddy/hyoai/`; optional `--with-live-config` rsync
  `config/config.json` → gpu25`~/hyoai/public/config.json` (wirkt mit der nächsten
  Anfrage, kein Proxy-Neustart). Das Frontend wird **nicht** von diesem Skript
  deployed — Release = Subtree-Pull + lokaler `next build` + rsync von
  `frontend/out` nach gpu25`~/hyoai/out` (ohne `--delete`).
- `scripts/config-deploy.py`: `generate`/`validate`/`deploy`/`rollback` für die
  effektive Konfiguration (`config/config.json` + `config/<env>.overrides.json` →
  `deep_merge` + `_remove`), atomarer Swap, Backups, Produktions-`--yes`-Gate
  (Details: `docs/deployment/config-management.md`, 96 Tests in
  `scripts/test_config_deploy.py`).
- Staging-HyoAI-Verzeichnis: diphda`~/ai-buddy-staging/hyoai` (statischer Export,
  von `serve-staging.py` über `--hyoai-dir` ausgeliefert [V]). Der Übertragungsweg
  ist in `docs/deployment/staging.md` nicht als Skript dokumentiert (manuell per
  scp/rsync im Rahmen von Task 15c/17.x) — [A] für künftige Automatedierung relevant.

### 2.2 Auslieferungsarchitektur (Produktion und Staging)

**Produktion [V]** (`docs/deployment/production-baseline.md`, `proxy/hyoai-serve.py`):

```
Browser → https://ai.kombrink.page (Uberspace-Edge)
        → diphda Web-Backend (8888) → autossh-Reverse-Tunnel
        → gpu25 hyoai-serve.py (8888):
            /              → statischer Export ~/hyoai/out
            /config.json   → ~/hyoai/public/config.json (no-store, Credentials nie Inhalt)
            /llm/*         → gewell 127.0.0.1:8889 (SSE chunkweise, Key-Gate via --keys-file)
            /asr/*         → Parakeet (Key-Gate wie /llm)
            /img, /mcp     → Bildgenerierung (flux), nur Produktion
            jede .html     → Seed-Skript + Mic-Tag + ImgGen-Tag injiziert
```

- `hyoai-serve.py`-Doku (Modul-Docstring, [V]): HyoAI ist eine reine Browser-App,
  gewell sendet keine CORS-Header, daher werden UI und Inferenz auf eine Origin
  gelegt. Keys werden per `buddy-keys.py` erzeugt und mean nothing to gewell
  (loopback, unauthentifiziert). Die Site bleibt öffentlich; niemand kann ohne Key
  fragen. Keys landen nie in `config.json` — jeder Owner gibt seinen Key einmal im
  UI ein (Settings → Models → API key), HyoAI bewahrt ihn im localStorage des
  Browsers auf und sendet `Authorization: Bearer`.
- Statische Auslieferung (`_static`, Zeilen ~1281–1320, [V]): `/` → `/index.html`,
  Verzeichnisse → `index.html`, trailingSlash-Fallback `<route>/index.html`,
  Pfadescape-Prüfung (`_resolve`), bei `.html`-Antworten:
  `inject_defaults(html, ui_defaults(config) + mic_tag + imggen_tag)`.

**Staging [V]** (`staging/serve-staging.py`, `docs/deployment/staging.md`):

```
Browser → https://ai-dev.kombrink.page (Uberspace-Edge)
        → diphda serve-staging.py (8887):
            /              → statischer Export ~/ai-buddy-staging/hyoai (öffentlich)
            /config.json   → ~/ai-buddy-staging/hyoai-config.json (effektive Staging-Config, öffentlich)
            /llm/*, /asr/* → Streaming-Proxy (R98) → wireproxy 127.0.0.1:18889
                             → Flint-2-Gateway (10.77.0.2:9100) → gpu25-Backends (WireGuard)
            /mic/*         → ~/ai-buddy-staging/mic (mic.js, strings.de.json)
            /_status       → Statusseite hinter Bearer-Gate
            /healthz       → öffentlich
            jede .html     → Seed-Skript + Mic-Tag injiziert (_seed_html)
```

- `_send_static` (Zeilen 703–738, [V]): liefert Dateien unter `hyoai_dir` aus
  (Containment-Prüfung), Verzeichnisse → `index.html`, trailingSlash-Fallback,
  `/_next/static/` → `cache-control: public, max-age=31536000, immutable`,
  HTML und config.json → `no-store`; **jede** `.html`-Antwort durchläuft
  `_seed_html` (Seed-Skript + Mic-Tag). `404.html` wird ebenfalls gesedet.
- `inject_defaults` (Zeile 401 ff., portiert aus `hyoai-serve.py`, [V]): setzt das
  Seed-Skript ganz nach vorne in `<head>`, vor das Pre-Paint-Skript der App.
- Verbindungslimit (`StagingServer.max_connections = 32`, `_shed` → 503) und
  Request-Framing-Härtung (R98/R79, `_validate_proxy_framing`) bleiben unverändert.

**Effektive Konfiguration [V]:**

- `config/config.json` (Basis, 5990 Zeichen, secret-scan clean): `seedVersion: 3`,
  `appName: "AIBuddy"`, `defaultModel: "gemma4"`, MCP-Bildserver (`/mcp`), ein
  Modell `gemma4` (`baseUrl: "/llm"`, `model: "gemma-4-31b-g32"`, Streaming, Tools,
  Reasoning-Effort-Stufen mit deutschen Labels), `tools.enabledByDefault: true`,
  Vorschläge (de/en), `uiDefaults` (`skin: "warm"`, `lang: "de"`, `theme: "system"`,
  `enforce: false`, `chatWidth: "xlarge"`, Tool-Policy `clock/current_time: allow`,
  Sampling `temperature 0.6 / topP 0.95 / topK 40 / minP 0`, Penalties alle 0/1),
  deutscher `systemPrompt` (AI-Buddy-Persona, Mermaid/Tabellen, Datums-Tool,
  Bildgenerierungs-Tool mit `/img/...`-Links).
- `config/staging.overrides.json`: `_remove: ["mcp"]`, reduzierte Vorschläge
  (kein Multimedia-Block), `uiDefaults.sampling.maxTokens: -1`.
- Die effektive Staging-Config (3895 Bytes) wird per `config-deploy.py deploy
  --env staging` auf diphda`~/ai-buddy-staging/hyoai-config.json` gebracht; die
  effektive Produktions-Config per `deploy --env production --yes` nach
  gpu25`~/hyoai/public/config.json`. Die Live-Produktions-Config war beim Baseline-Stand
  5656 B; die Repo-`config.json` (5990 B) ist neuer (letzte Änderung 2026-12-14) —
  [V] Divergenz, die ein zukünftiger `--with-live-config`-/deploy-Lauf auflöst
  (nicht Aufgabe dieses Auftrags).

### 2.3 Theme-System

**Speicherort und Format [V]:**

- Skins: `frontend/app/appearance/{soft,contrast,warm,forest,dim}.css` — je eine
  Datei mit `html[data-skin="<id>"]`-Block (Light) und
  `html[data-skin="<id>"].dark`-Block (Dark). Format: reine CSS-Variablen-Deltas in
  `oklch(...)`. Beispiel (`warm.css`): `--radius: 0.875rem`, `--background:
  oklch(0.972 0.012 75)`, `--primary: oklch(0.55 0.13 45)` usw.
- Basis ("flat"): `:root`-Block in `frontend/app/globals.css` (shadcn-new-york-Stock-
  werte, oklch) — "A missing or unknown data-skin attribute renders flat, which
  makes the pre-paint skin script failure-safe" (Kommentar in globals.css).
- Dark-Basis: `.dark`-Block in `globals.css` (flat-Dark-Werte).
- Skin-Liste: `frontend/types/settings.ts`: `SKIN_IDS = ["flat", "soft",
  "contrast", "warm", "forest", "dim"]`; `DEFAULT_SETTINGS.skin = "soft"`.
- Token-Wiring (`globals.css`, `@theme inline`, [V]): Tailwind-Utilities resolveen
  zur Laufzeit auf CSS-Variablen (`--color-background: var(--background)` usw.),
  "so skin (html[data-skin]) and theme (.dark) swaps restyle everything".
  Dark-Variante: `@custom-variant dark (&:is(.dark *))`.

**CSS-Variablen (Vollstand, aus `globals.css` `:root`/`.dark` + Skin-Dateien, [V]):**

| Gruppe | Variablen |
|---|---|
| Hintergründe/Oberflächen | `--background`, `--foreground`, `--card`, `--card-foreground`, `--popover`, `--popover-foreground`, `--muted`, `--muted-foreground`, `--secondary`, `--secondary-foreground`, `--accent`, `--accent-foreground` |
| Text/Akzente | `--foreground`, `--muted-foreground`, `--primary`, `--primary-foreground`, `--accent-foreground`, `--destructive`, `--success`, `--ring`, `--chart-1`…`--chart-5` |
| Rahmen/Eingaben | `--border`, `--input`, `--ring`, `--sidebar-border`, `--sidebar-ring` |
| Buttons/Komponenten | `--primary`/`--primary-foreground` (Primary-Buttons), `--secondary`/`--secondary-foreground`, `--accent`/`--accent-foreground`, `--destructive`, `--radius` (+ abgeleitete `--radius-sm/md/lg/xl/2xl/3xl/4xl`), `--bubble-radius`, `--panel-radius` |
| Typografie | `--font-sans: var(--font-inter)`, `--font-display`/`--font-heading: var(--font-outfit)`, `--font-mono: var(--font-jetbrains-mono)`; Größen/Zeilenhöhen in `.chat-markdown` (h1–h4 mit `--font-outfit`, `line-height 1.65`) |
| Elevationen | `--elevation-surface`, `--elevation-raised`, `--elevation-overlay` (+ Shadow-Skalen-Remapping auf `--shadow-2xs`…`--shadow-2xl`) |
| Sidebar | `--sidebar`, `--sidebar-foreground`, `--sidebar-primary(-foreground)`, `--sidebar-accent(-foreground)`, `--sidebar-border`, `--sidebar-ring` |
| Code-Highlighting | `--hl-comment`, `--hl-keyword`, `--hl-string`, `--hl-number`, `--hl-title`, `--hl-attr`, `--hl-literal`, `--hl-meta` (`.hljs-*`-Klassen gemappt) |
| Scrollbars | `--scrollbar-size`, `--scrollbar-thumb`, `--scrollbar-thumb-hover` |

**HTML-Attribute und CSS-Klassen [V]:**

- `<html data-skin="<id>">` — Skin (gesezt vom Pre-Paint-Boot-Skript in
  `app/layout.tsx` und zur Laufzeit von `setSkin()`).
- `<html class="dark">` — Dark-Modus (next-themes, `attribute="class"`).
- `<html data-motion="off|on">` — Animations-Schalter (Spiegel von
  `settings.display.animations`, Mirror-Key `lc:motion`; `globals.css`-Varianten
  `motion-reduce`/`motion-safe` respektieren `:root[data-motion="off"]` und
  `prefers-reduced-motion`).
- `<html lang="…">` — Locale (Startwert `fr`, hydratisiert von `hydrateLocale`).
- `<html data-embed="1">`, `data-dragging` — Embed-/Drag-Zustände (for this project
  irrelevant, existiert).
- Fehlerhaftes/fehlendes `data-skin` rendert flat (failure-safe).

**Zusammenspiel Skin × Theme [V]:** Skin steuert die helle Token-Basis und die
`html[data-skin]`-Deltas; `.dark` auf derselben Wurzel liefert die Dark-Basis
(`.dark`-Block in globals.css) bzw. die skin-spezifischen Dark-Deltas
(`html[data-skin="warm"].dark` usw.). Beide Achsen sind unabhängig: 6 Skins ×
(hell/dark) + `system` (next-themes resolved über `prefers-color-scheme`).

**Laufzeit-Wechsel [V]:** `setSkin(skin)` (`lib/stores/settings.ts:93`):
`updateSettings({skin})` + `document.documentElement.dataset.skin = skin` +
Persistenz in `lc:skin` — sofortiger reinattributbasierter Restyle, kein Reload.
Theme-Wechsel: next-themes toggelt die `.dark`-Klasse (`disableTransitionOnChange`;
`::view-transition-group(root)` mit 200 ms in globals.css). Motion-Wechsel:
`MotionPreference` (providers.tsx) setzt `data-motion` + `lc:motion`.

**Schriften und Lizenzen [V] (Lizenz-Fakten aus Paket-Bekanntchaft markiert [A]):**

- `app/layout.tsx` lädt über `next/font/google`: **Inter** (`--font-inter`),
  **Outfit** (`--font-outfit`), **JetBrains Mono** (`--font-jetbrains-mono`),
  subsets latin. next/font self-hostet die Fonts zur Build-Zeit (keine Runtime-
  Abhängigkeit von Google-Servern); die woff2-Dateien liegen im Export unter
  `out/_next/static/media/*.woff2` (8+ Dateien, gehashte Namen).
- Lizenzen (allgemein bekannt, nicht im Repo verifiziert) [A]: Inter, Outfit und
  JetBrains Mono stehen unter der SIL Open Font License 1.1 — Weitergabe und
  Selbsthosting sind erlaubt; die HyoAI-Gesamtlizenz ist Apache-2.0 (`frontend/LICENSE`,
  `NOTICE`).
- Es gibt keine weiteren Font-Dateien im Repo (`frontend/public/` enthält nur
  `config.example.json`).

**Direkte Wiederverwendung / Extraktion [V]:**

- Die Token-Blöcke (`:root`, `.dark`, `html[data-skin=*]`) sind in
  `globals.css` und `app/appearance/*.css` **reines CSS** (ohne Tailwind-Syntax in
  diesen Blöcken) und können beim Website-Build maschinell extrahiert werden.
- Der kompilierte CSS-Output liegt im Export unter
  `out/_next/static/chunks/*.css` (2 Dateien, gehashte Namen) — enthalten samt
  Tailwind-Utilities; für eine Vanilla-Websitezu groß und build-fragil (Hashes).
- **Empfehlung [E]:** Extraktion der Token-Blöcke aus den Quelldateien
  (stabile Selektoren, keine Hashes) + Kopieren der woff2-Fonts mit stabilen
  Zielnamen + Kopieren des Logos (`frontend/app/icon.svg`, wird als `out/icon.svg`
  exportiert). Automatisiert im Website-Build (Task 17.1), damit bei HyoAI-Releases
  nichts manuell nachgezogen werden muss. Keine manuell gepflegte Farbpalette,
  keine neuen Runtime-Abhängigkeiten.

### 2.4 Browser-Einstellungen: LocalStorage und Seed-Logik

**Key-Layout [V]** (`frontend/types/storage.ts`, zentral, alle Präfix `lc:`):

| Key | Inhalt |writer |
|---|---|---|
| `lc:meta` | `{schemaVersion}` (Migrationen) | App |
| `lc:locale` | Locale-String (`en`/`fr`/`de`) | App, Seed |
| `lc:skin` | Skin-ID | App (`setSkin`), Seed |
| `lc:motion` | `"on"`/`"off"` (Animations-Mirror) | App (`MotionPreference`) |
| `lc:settings` | `AppSettings`-Objekt (systemPrompt, sendOnEnter, thinking, effort, skin, sampling, penalties, display{chatWidth, animations, …}, chunking, compaction, availability, tools.policies …) | App, Seed |
| `lc:models` | `{activeEntryId, chosenModels}` | App |
| `lc:config` | **differenzielle Override-Config** gegen die ausgelieferte `config.json` — hier landet u. a. der vom Owner im UI eingetragene **API-Key** (`models[].apiKey`) | App (`saveConfigOverride`/`pruneStaleOverride`) |
| `lc:compare` | Side-by-Side-Layout | App |
| `lc:notice` | Notice-Dismissals | App |
| `lc:convs`, `lc:conv:<id>` | Conversations-Index und -Daten (localStorage only) | App |
| `lc:projects` | Projekte | App |
| `theme` | next-themes-Wert (`light`/`dark`/`system`) — Key ohne `lc:`-Präfix (next-themes-Default) | App (ThemeProvider), Seed |
| `lc:buddy-version` | Seed-Generierung (`seedVersion` der letzten Deployment-Seed) | Seed-Skript |
| `lc:buddy-prompt` | Marker: deployter systemPrompt oder `"manual"` | Seed-Skript |
| `lc:buddy-tools` | Marker: deployte Tool-Policies (JSON) | Seed-Skript |
| `lc:buddy-settings` | Marker: deployte Sampling-/Penalty-Werte (JSON) | Seed-Skript |

**Seed-Logik [V]** (`proxy/hyoai-serve.py` Zeilen ~513–710, portiert nach
`staging/serve-staging.py` Zeilen ~100–400; Doku in
`docs/deployment/config-management.md` Abschnitt 4):

- Der Server liest `systemPrompt`, `uiDefaults` und `seedVersion` aus der
  Konfigurationsdatei (mtime-Cache) und injiziert bei **jeder** `.html`-Antwort ein
  Inline-Skript ganz in `<head>` (vor dem Pre-Paint-Skript der App).
- Payload: `skin`, `lang`, `theme`, `prompt`, `toolPolicies`, `seedSettings`
  (Sampling/Penalties), `version` (seedVersion), `settings`-Patch
  (`display.chatWidth`), `enforce`.
- `enforce`: `"enforce": raw.get("enforce") is not False` — **Default true**, nur
  explizites `"enforce": false` in `uiDefaults` schaltet es ab. Die aktive Konfiguration
  (Basis + Staging-Overrides) setzt `enforce: false`.
- **FORCE-Mechanismus:** `vnow` = config-`seedVersion`, `vwas` = gespeicherte
  `lc:buddy-version`; `FORCE = (vnow !== null && vwas !== null && vwas !== vnow)`.
  Ein Seed-Version-Bump ist ein explizites Deployment und überstimmt auch
  `enforce: false`. Am Ende wird `lc:buddy-version := vnow` geschrieben (wenn
  `vnow !== null`).
- Seed-Verhalten bei `enforce: false` (ohne FORCE): es werden nur **fehlende** Werte
  gesetzt (`lc:skin`, `lc:locale`, `theme` nur wenn Key abwesend); vorhandene
  Nutzer-Werte bleiben. `lc:settings`-Merge analog (nur fehlende Felder).
- systemPrompt-Seed mit Marker `lc:buddy-prompt`: wird der Prompt im UI von Hand
  geändert (`"manual"`), behält der Browser ihn; einFORCE überschreibt alles;
  sonst wird nur geseet, was nie angefasst wurde oder dem letzten deployten Wert
  entspricht. Tool-Policies (`lc:buddy-tools`) und Sampling/Penalties
  (`lc:buddy-settings`) folgen demselben Marker-Muster (deployter Wert vs.
  manuell geändert).
- Das Seed-Skript ist try/catch-gekapselt (Storage deaktiviert → No-op) und
  schreibt keine Keys, die es nicht selbst definiert.

**Prioritätsordnung effektiver Einstellungen [V] (Ableitung aus Boot + Hydratation):**

1. Pre-Paint (`app/layout.tsx` bootScript): `lc:skin` → `data-skin` (validiert gegen
   `SKIN_IDS`, sonst Default `soft`); `lc:motion === "off"` → `data-motion="off"`;
   Embed-Modus (`?embed&skin=&lang=&theme=`) setzt Attribute aus der URL.
2. Mount: `hydrateLocale` → `resolveLocale(gespeichertes lc:locale, navigator.language)`
   (`lib/stores/locale.ts:37`): gespeichert > Browser-Präfix > `"en"`
   (`UNSUPPORTED_BROWSER_LOCALE`, Zeile 10). Da das Seed-Skript vor der Hydratation
   `lc:locale` setzt (wenn abwesend), gewinnt auf geseadeten Deployments
   `uiDefaults.lang` ("de") gegen den Browser.
3. Theme: next-themes (`defaultTheme="system"`, `enableSystem`, Key `theme`);
   Seed setzt `theme` nur wenn abwesend.
4. Settings (`lc:settings`): App-Hydration (`hydrateSettings`) liest das Objekt;
   Seeds füllen nur Fehlendes (ohne FORCE).

**API-Keys [V]:** Keys stecken **nicht** in `config.json` (hyoai-serve-Doku: "never
hands out a key, not even inside config.json") und nicht in `lc:models`
(`PersistedModelSelection` führt nur `activeEntryId`/`chosenModels`). Der vom Owner
eingegebene Key wird als Differenz-Override in `lc:config` persistiert
(`saveConfigOverride` → `diffConfig` → `setConfigOverride`; `pruneStaleOverride`
räumt weg, was die Datei jetzt ebenfalls sagt) und von `lib/api/request.ts:42` als
`Authorization: Bearer` verwendet. **Folge für die Zugangserkennung:** ein
"eingerichteter Zugang" ist per Browser an `lc:config` mit nicht-leerm
`models[].apiKey` erkennbar — rein lokal, ohne Netzwerk. Diese Erkennung darf nur
als Existenz-/Nichtleer-Test erfolgen; der Wert selbst wird nie gelesen, geloggt
oder ausgegeben.

**Verfügbarkeit bei inferenz-erreichbaren Problemen [V]:** Keys und Einstellungen
leben im localStorage; eine nicht erreichbare Inferenz-API löscht sie nicht.
`initModels` setzt bei Config-Fehler nur `configStatus: "error"` — persistierte
Werte bleiben. (Für die Einstieglogik relevant: Zugangserkennung darf nie an einen
erfolgreichen Netzwerk-Call gekoppelt sein.)

### 2.5 Routing und Einstieg

**Tatsächliches Routing [V]:**

- HyoAI ist eine Single-Page-App: `app/page.tsx` (+ `layout.tsx`, `not-found.tsx`,
  `providers.tsx`). Interne Tiefebenen laufen über **Query-Parameter**, nicht über
  Pfade (`lib/url.ts`: `CHAT_PARAM`, `COMPARE_PARAM`, `SETTINGS_PARAM`;
  `openSettingsFromUrl`, `getChatIdFromUrl`, `getCompareFromUrl`). Ein Reload ist
  daher serverseitig nur als Auslieferung von `index.html` definiert.
- `trailingSlash: true` im Export: jede Route liegt als `<route>/index.html` vor
  (`out/index.html`, `out/404/index.html` + `out/404.html`). Beide Server haben den
  entsprechenden Fallback (`serve-staging._send_static`, `hyoai-serve._resolve`).
- **Konfiguration wird relativ geladen** (`frontend/lib/config/config.ts:431`:
  `fetch("config.json", { cache: "no-store" })`): von `https://host/` → `/config.json`;
  von `https://host/chat/` → `/chat/config.json`. Das ist die zentrale Randbedingung
  für jede Routing-Variante mit Unterpfad.
- LocalStorage ist origin-gebunden: Unterpfade ändern nichts an `lc:*`-Inhalten
  (bestehende Chats, Keys, Einstellungen bleiben bei jedem Pfadschema erhalten).
- Mikrofon-Integration: das Mic-Tag wird serverseitig in **jede** `.html` injiziert
  (`_seed_html`/`_static`); `mic.js` verankert sich am Chat-Composer
  (`proxy/mic/mic.js`, "Anchored to the LEFT of the composer"). Auf Seiten ohne
  Composer wird es erwartungsgemäß ein No-op sein [A] — in 17.3/17.8 zu verifizieren.
- Monitoring: `monitoring/staging-monitor.py`-Check `webui` (alle 60 s):
  `GET /`, erwartet 200 + stabilen `<title>AI-Buddy</title>` [V]. Der Produktionsmonitor
  prüft `https://ai.kombrink.page/` mit den Checks `api`/`https`/`ui` analogous
  [A] (die genauen Expectations des Produktionsmonitors wurden nicht einzeln
  verifiziert; für 17.8 nachzusehen). `healthz` ist ein servereigener
  Endpoint (unabhängig vom Site-Inhalt).

**Zielverhalten (Auftrag):** Erstbesucher → Landingpage; Browser mit eingerichtetem
Zugang → direkt HyoAI; About/Testen/Statistik unabhängig direkt aufrufbar;
nicht erreichbare Inferenz-API darf keinen lokal eingerichteten Zugang kosten.

### 2.6 Vorhandene Injektionsmechanismen (Wiederverwendungsbasis)

[V] Es gibt ein etabliertes, dreifach genutztes Muster "Server injiziert Skripte in
`<head>` derAntwort-HTML":

1. **Seed-Skript** (`ui_defaults` + `inject_defaults`, beide Server) — schreibt
   Browser-Defaults in localStorage, vor dem App-Pre-Paint-Skript.
2. **Mic-Tag** (`<script src="/mic/mic.js" defer data-asr="…" data-max-seconds="N">`)
   — `mic.js` besitzt sein eigenes DOM und berührt den React-Baum nur über den
   nativen Value-Setter + input event ("React-safe").
3. **ImgGen-/ImgView-Tag** (`proxy/imgview/imgview.js`, Produktion) — Lightbox für
   `/img/...`-Links; Kommentar im Quellcode: "proxy-injected, no hyoai changes …
   The script owns its own DOM only and never touches the React tree." Locale-Strings
   aus `strings.de.json` neben dem Skript, Englisch als Fallback.

Alle drei sind additiv, reversibel (Flag/Tag entfernen) und berühren den HyoAI-Build
nie. Dieses Muster ist die naive Extendierbarkeit für Gate-Skript (Einstieg) und
Navigationsoverlay.

---

## 3. Zielarchitektur (Empfehlung)

### 3.1 Routing-Entscheidung

**Variantenvergleich** (Auswirkungen gemäß Auftragsliste; [V] = am Quellcode belegt):

| Kriterium | A: HyoAI unter `/`, Gate + Landing unter `/start/` | B: Landing unter `/`, HyoAI unter `/chat/` | C: HyoAI unter `/`, nur Links (ohne Gate) |
|---|---|---|---|
| HyoAI-Build | unverändert (kein `BASE_PATH`) [V] | **pro Release** `BASE_PATH=/chat`-Build nötig (next.config unterstützt es via env) [V] | unverändert |
| Asset-Pfade | unverändert (`/_next/…`) [V] | unter `/chat/_next/…` via BASE_PATH [V] | unverändert |
| `config.json` | eine Quelle: `/config.json` (Spezialroute) [V] | **Doppelquelle:** `/chat/` holt relativ `/chat/config.json` [V] — Symlink/Kopie nötig (Drift-Risiko) oder Trailing-Slash-Kopf (fragil) | eine Quelle |
| Reloads/Deep-Links | `/` + Query-Params wie bisher [V] | `/chat/` + Query-Params; `/chat` ohne Slash funktioniert (Verzeichnis-Fallback), aber inkonsistente Config-Auflösung [V/A] | wie bisher |
| Browser-Historie | `/` ↔ `/start/` volle Seitenladungen, Back/Forward normal [E] | wie A, plus Migration `/`→`/chat/` (Bookmarks) [E] | nur Website-Unterpfade |
| LocalStorage/existing Chats | origin-identisch, unverändert [V] | origin-identisch, unverändert [V] | unverändert |
| Mic-/Seed-Injektion | Seed+Mic-Tag auf `/` (HyoAI) und auf `/start/*.html` (Website) — auf Website-Seiten erwartungsgemäß No-op [A] | wie A (Landing unter `/` gesedet, HyoAI unter `/chat/`) | wie A |
| Monitoring `webui` | `GET /` bleibt HyoAI (`<title>AI-Buddy</title>`) ✓ unverändert [V] | `GET /` = Landing → Titel muss "AI-Buddy" sein (machbar) oder Monitor-Config in 17.8 anpassen [V/A] | unverändert |
| Server-Code-Änderung | **kleine Gate-Injektion** in `serve-staging.py` + `hyoai-serve.py` (path-gescoped auf `/`, wie mic-Tag) [E] | **keine** Server-Code-Änderung (generische Static-Serving deckt es ab) [V] | keine |
| Erstbesucher-Verhalten | erfüllt (Gate redirected nach `/start/`) [E] | erfüllt (Landing ist `/`) [E] | **erfüllt nur teilweise** (kein automatischer Einstieg) |
| Einstieg-Logik (17.7) | eigenständiges Gate-Skript (lokal-only-Check) [E] | in der Landing selbst (kein Gate nötig) [E] | entfällt |
| Produktions-Risiko | HyoAI-Byte-identisch, Gate fail-open [E] | URL-Migration + Build-Pfad-Änderung [E] | minimal |

**Empfehlung: Variante A** [E]. Begründung:

1. Der HyoAI-Build/Deployment-Pfad bleibt **byte-identisch** (kein `BASE_PATH` pro
   Release, keine Konfig-Duplizierung, keine URL-Migration) — das ist der größte
   Pflege- und Risikofaktor über die Lebensdauer des Prototyps.
2. `config.json` bleibt eine Quelle (`/config.json`); keine Drift zwischen
   Spezialroute und Statikkopie.
3. Das Gate ist eine kleine, fail-open skriptgestützte Erweiterung des **bewährten**
   Injektionsmusters (Seed/Mic/ImgView) — beidseitig (Staging und später Produktion)
   reversibel per Flag.
4. Monitoring (`webui`-Check auf `/`, `healthz`) und bestehende Bookmarks/Chats
   bleiben unverändert.
5. Die Zielvorgaben "Erstbesucher → Landingpage" und "Zugang eingerichtet → direkt
   HyoAI" werden exakt erfüllt (C nur teilweise).

**Variante B** bleibt als dokumentierte Alternative zulässig, wenn serverseitige
Injektion komplett vermieden werden soll; dann sind Pflichtauflagen:
`BASE_PATH=/chat`-Build pro Release, `config.json` per Symlink unter
`hyoai_dir/chat/config.json` (oder konsistente No-Trailing-Slash-Nutzung),
Landing-Titel "AI-Buddy" für den Monitor, Verifikation der Mic-/Seed-Injektion auf
der Landing.

**Variante C** (HyoAI unangetastet, Website nur per Link/Overlay erreichbar) ist der
minimal-invasive Fallback, erfüllt die Erstbesucher-Vorgabe aber nur indirekt; sie
wird nur empfohlen, falls das Gate-Skript aus Datenschutz-/Trägheitsgründen
abgelehnt wird.

**Gate-Design (Variante A, Entwurf [E]):**

- Ort: Injektion ganz vorne in `<head>` der `/`-Antwort (vor dem Seed-Skript),
  gescoped auf `path == "/"` (nicht 404, nicht Unterpfade).
- Logik (Vanilla-JS, fail-open):
  1. `localStorage`-Zugriff in try/catch (Storage deaktiviert → **kein** Redirect,
     HyoAI erscheint; Zugangserkennung ist Navigationslogic, nie Sicherheitsgrenze).
  2. Zugangssignal = `lc:config` existiert und enthält für mindestens ein
     Modell-Entry einen nicht-leeren `apiKey` (Existenz-Test, **keine** Wertausgabe,
     **kein** Logging, **kein** Schreiben).
  3. Signal vorhanden → nichts tun (direkt in HyoAI).
  4. Kein Signal → `location.replace("/start/")` (einmalig, kein Back-Loop;
     `/start/` redirected nie zurück).
  5. Netzwerk ist für die Entscheidung irrelevant (inferenz-erreichbarkeit ändert
     nichts am Zugang; keine Fetch-Kopplung).
- Skript wird vom Website-Build erzeugt (`website/dist/assets/gate.js`) und über
  den bestehenden Injektionsweg ausgeliefert (neues optionales Flag/Tag, analog zum
  Mic-Tag; Implementierung in 17.7).

### 3.2 Verzeichnisstruktur (Website)

[V]-Konventionen des Repos (Python-Stdlib-Skripte unter `scripts/`, Diffs unter
`docs/`, gitignored Build-Artefakte) werden fortgeschrieben:

```
website/
  build.py                  # Python-3-Standardsbibliothek: Theme-Extraktion,
                            # Font- und Logo-Kopie, Seitenassemblage, Validierung
  src/
    pages/                  # quellen: index.html (Landing), about.html,
                            # testen.html, statistik.html, registrierung.html
    partials/               # gemeinsames Chrome: header.html, footer.html, nav.html
    assets/
      site.css              # seitenspezifisches CSS, ausschließlich über Theme-Tokens
      boot.js               # Theme-/Locale-Übernahme (read-only localStorage)
      nav.js                # Navigationsoverlay (Web Component, Shadow DOM)
      gate.js               # Einstiegsgate (von build.py aus Template erzeugt)
      i18n/de.json          # Übersulationskataloge (deprimär, en Fallback)
      i18n/en.json
    data/
      stats.json            # Mock: Nutzung / Inferenz / Infrastruktur
      registration.json     # Mock für den Registrierungs-Stub
  dist/                     # erzeugt, gitignored (analog frontend/out)
```

- Deployment (17.8, nur Staging): `dist/`-Inhalte unter
  diphda`~/ai-buddy-staging/hyoai/` in reservierte Subpfade
  (`start/`, `about/`, `testen/`, `statistik/`, `registrierung/`, `assets/`) —
  generisches Static-Serving deckt das ab (keine Server-Route nötig); das Gate-Tag
  ist die einzige Server-Code-Änderung (17.7).
- Slugs: `/start/` (Landing/Einstieg), `/about/`, `/testen/`, `/statistik/`,
  `/registrierung/` — deutsche Pfadnamen passend zur Produkt-Sprache [E];
  endgültige Slug-Vereinbarung ist eine offene Frage (Abschnitt 5).

### 3.3 Build-Konzept

- **Keine neuen Abhängigkeiten** [E]: `website/build.py` nutzt ausschließlich
  Python-3-Standardsbibliothek (json, re, pathlib, shutil, hashlib) — Repo-Konvention
  (`scripts/config-deploy.py`, `scripts/make-stub-png.py`).
- Schritte (Reihenfolge [E]):
  1. **Theme-Extraktion:** `:root`-, `.dark `-Block aus `frontend/app/globals.css`
     und alle `html[data-skin="…"]`-/`html[data-skin="…"].dark`-Blöcke aus
     `frontend/app/appearance/*.css` nach `website/dist/assets/theme.css`
     (kommentarerhaltend, Reihenfolge wie in globals.css: Basis → Skins).
     Validierung: alle 6 Skin-IDs vorhanden, `--background` in jedem Block.
  2. **Fonts:** woff2-Dateien aus dem aktuellen HyoAI-Export
     (`frontend/out/_next/static/media/`) nach `dist/assets/fonts/` mit stabilen
     Namen (`inter-latin-*.woff2`, `outfit-latin-*.woff2`,
     `jetbrains-mono-latin-*.woff2`) + generierte `fonts.css` mit `@font-face`
     (`font-display: swap`). Wenn kein frischer Export vorhanden: Build bricht ab
     (keine veralteten Fonts) [E]. **R115 (Task 17.2):** die Zuordnung der
     gehashten Font-Dateien darf nicht auf Dateinamen oder Reihenfolge beruhen;
     17.2 muss inhaltsbasiert (Hash/Inhalt) zuordnen.
  3. **Logo:** **von R118 überarbeitet (Task 17.2):** statt einer Extraktion aus
     `frontend/app/icon.svg` entsteht ein eigenes AI-Buddy-SVG; HyoAI-Logo-Assets
     werden nicht übernommen.
  4. **Assemblage:** je Seite `partials/` (header/footer/nav) in `pages/`-Template
     einsetzen, `site.css` + `theme.css` + `fonts.css` verlinken, `boot.js` (vor
     Paint) und `nav.js` (defer) einbinden, Mock-Daten nach `dist/data/` kopieren.
  5. **Validierung:** keine Secret-Patterns (gleiche Scans wie bei den Config-Files),
     alle internen Links auflösbar, `theme.css`-Vollständigkeit, HTML-Grundstruktur.
- `dist/` ist gitignored (analog `frontend/out`); Deployment per rsync (17.8).
- BeiHyoAI-Release: `npm run build` (frontend) + `python3 website/build.py` —
  beidemale deterministisch, keine manuellen Palette-Kopien.

### 3.4 Theme-Bridge (Task 17.1)

- `theme.css` (extrahiert) definiert dieselben Token auf denselben Selektoren wie
  in HyoAI: Website-HTML bekommt **dasselbe** Attribut-Muster
  (`data-skin`, `.dark`, `data-motion`, `lang`) via `boot.js` [E]:
  1. `lc:skin` lesen, gegen die aus `theme.css`/Build bekannten Skin-IDs validieren
     (Liste beim Build aus `types/settings.ts`/`globals.css` ableiten, nicht
     hardcoden pflegen — Extraktion erzeugt sie mit), sonst Fallback.
  2. `theme`-Key lesen (`light`/`dark`/`system`); `system` → `matchMedia` auflösen;
     `.dark`-Klasse setzen.
  3. `lc:locale` → `lang`; `lc:motion === "off"` → `data-motion="off"`.
  4. Alles in try/catch; bei Storage-Deaktivierung oder fehlenden/Wert-Constraints →
     Fallback-Kette aus 3.5.
- Cross-Tab-Sync (optional, [E]): `window.addEventListener("storage", …)` — wenn ein
  anderer Tab den Skin in HyoAI wechselt, übernimmt die Website das neue Attribut
  ohne Reload. Nur lesen, nie schreiben.
- Die Website **bindet kein Seed-Skript ein**; das Theme-Modul selbst löst keinen
  Seed aus und schreibt nie (testgestützt, Abschnitt 8.8). **R116 (Task 17.8, noch
  offen):** die Server seeden derzeit *jede* `.html`-Antwort — einschließlich
  künftiger Website-Unterpfade unter `/start/` usw. Die gewünschte Trennung
  (pfad-scoped Injektion bzw. Ausschluss der Website-Pfade, damit die Website
  HyoAI-Einstellungen nicht versehentlich über das Seed-Skript verändert) ist
  **nicht** implementiert und Aufgabe von Task 17.8. Die lokale Testseite läuft
  ohne Server-Injektion (reiner statischer Aufruf).
- Akzente für die Website aus den Tokens: `--primary` (Links/Buttons),
  `--muted-foreground` (Sekundärtext), `--border`, `--card`/`--popover` (Flächen),
  `--elevation-*` (Schatten), Radien über `--radius-*` [E].

### 3.5 LocalStorage-Integrationskonzept (read-only)

**Effektive-Wert-Kette je Einstellung [E]** (Spiegel der in 2.4 verifizierten
HyoAI-Prioritäten, damit Website und Chat visuell/sprachlich konsistent sind):

| Einstellung | Priorität 1 | Priorität 2 | Priorität 3 | Priorität 4 |
|---|---|---|---|---|
| Skin | `lc:skin` (validiert ∈ Skin-IDs) | `uiDefaults.skin` aus `/config.json` (absoluter Fetch) | `"soft"` (HyoAI-Default) | — |
| Locale | `lc:locale` (validiert ∈ {en,fr,de}) | `uiDefaults.lang` | `navigator.language`-Präfix | `"en"` |
| Theme | `theme`-Key (light/dark/system) | `uiDefaults.theme` | `"system"` | — |
| Motion | `lc:motion` | — | `"on"` | — |

**Regeln [E]:**

- **Nie schreiben:** kein `lc:*`-, kein `theme`-Key wird von der Website geschrieben
  (sonst würden HyoAI-Hydration und Seed-Logik verändert; insbesondere
  `lc:buddy-version` nie schreiben — das würde künftige FORCE-Seeds unterdrücken).
- **Validierung:** jeder Wert gegen bekannte ID-Mengen; ungültig → nächste Stufe.
- **Fehlende/veraltete Werte:** fehlender Key → Fallback-Kette; `lc:buddy-version`
  ist informationsgelöst (zeigt nur, ob ein Seed aktuell ist) und wird nie gedeutet
  als "Zugang eingerichtet".
- **Storage deaktiviert:** jeder Zugriff in try/catch; bei Exception → Fallback-Kette
  ohne localStorage (entspricht dem try/catch des Seed-Skripts).
- **Config nicht erreichbar:** `uiDefaults`-Stufe entfällt → navigator- bzw. Web-Native-
  Fallbacks; die Seite bleibt funktionsfähig. **Nie** annehmen "kein Zugang" aus
  einem Netzwerkfehler (nur aus dem lokalen Zugangssignal nach 3.1).
- **Datenschutz:** `lc:config` (enthält API-Keys) wird **nur** im Gate als
  Existenz-/Nichtleer-Test geprüft; Werte werden nicht extrahiert, geloggt,
  ausgegeben oder in Git committet. Keine vollständigen localStorage-Inhalte in
  Ausgaben (Auftragsvorgabe).
- `lc:settings` wird von der Website nicht ausgewertet (Prompt/Sampling sind für die
  Website ohne Bedeutung); falls visuelle Details gebraucht werden, nur
  `display.chatWidth`-artige Anzeigeprioritäten — nicht Teil des Stubs [E].

### 3.6 Navigationsoverlay (Task 17.6)

**Form [E]:** eigenständige Web Component `<aibuddy-nav>` mit **Shadow DOM**:

- Shadow DOM isoliert vom HyoAI-Tailwind (keine Klassenkollisionen) und vom
  Seiten-CSS der Website; CSS-Custom-Properties **vererben** durch die Shadow-Grenze
  (`var(--background)` etc. funktionieren im Shadow-Root, sobald `theme.css` im
  Dokument definiert ist) → volle Theme-Übernahme ohne Dopplung.
- Auslieferung: auf Website-Seiten direkt eingebunden; in HyoAI-Seiten über das
  bestehende Injektionsmuster (Script-Tag wie mic/imgview) — "Wiederverwendung
  vorhandener HTML-Injektionsmechanismen" [V-Basis].

**Verhalten [E]:**

- Position: dezente Leiste am rechten Bildschirmrand, vertikal mittigt (vermeidet
  Composer unten-mitte, Sonner-Toasts unten-rechts, Sidebar links — Positionen in
  2.3/2.6 verifiziert).
- Sichtbarkeit: Ruhezustand = 8–12 px-Tab am Rand; reveal bei Mausbewegung nahe dem
  Rand, Hover/Focus, oder Scroll-Richtung zum Rand; Auto-Hide nach ~2,5 s Inaktivität.
- Touch: Tap-Zone am Rand + Swipe-from-edge; Tastatur: Tab-focusbarer Button,
  Enter/Space öffnet, Escape schließt, Pfeiltasten innerhalb des Panels.
- Keine Überlagerung wichtiger Bedienelemente: Panel kragt max. ~40 px ein, hat
  `pointer-events` nur auf sich selbst, und **verbirgt sich automatisch, wenn ein
  modaler Dialog offen ist** (Erkennung über `[role="dialog"]`, `[aria-modal="true"]`
  oder radix-Overlay-Attribute `[data-slot$="-overlay"]` — in HyoAI sind es die
  z-50-Overlays von SettingsDialog, ModelInfoDialog, SystemMessageDialog,
  alert-dialog, sheet, select, tooltip [V]).
- Keine Unterbrechung laufender Generierungen: Informationsansichten werden **in HyoAI
  im neuen Tab** geöffnet (`target="_blank"`, `rel="noopener"`) — ein voller
  Seitenwechsel würde laufende SSE-Ströme kappen; auf Website-Seiten (keine
  Generierungen) normale Navigation [E]. **R119 (Task 17.6, offen):** das Öffnen
  im neuen Tab entspricht nicht ganz dem ursprünglichen Overlay-Konzept; die
  finale Entscheidung (neuer Tab vs. Overlay-Panel) fällt in Task 17.6.
- Bewegung: respektiert `data-motion="off"` und `prefers-reduced-motion`
  (kein Slide/Fade, nur Sichtbarkeitswechsel) — Muster aus globals.css.
- Inhalt: Links auf Landing (`/start/`), About (`/about/`), Testen (`/testen/`),
  Statistik (`/statistik/`), Registrierung (`/registrierung/`) + "Zu AI-Buddy"
  (auf Website-Seiten: `/` bzw. `/chat/` je nach Routing-Entscheidung).

### 3.7 Seiten, Mock-Daten, Übersetzungen

**Seiten [E]** (Stand 17.0, Inhalt in 17.3–17.5):

- `/start/` **Landingpage:** Produkt-Kurzbeschreibung (AI-Buddy = HyoAI-Chat auf
  eigener Inferenz-Infrastruktur), Haupt-CTAs "Chat öffnen" (`/`) und "AI-Buddy
  testen" (`/testen/`), dezente Feature-Liste, Footer mit About/Statistik/Registrierung.
- `/about/` **About:** was AI-Buddy ist, Architektur-Kurzfassung (ohne sensible
  Details — keine Hostnamen/Keys/Topology-Geheimnisse; dokumentierte
  Deployment-Pfade bleiben in `docs/`), Lizenzhinweise (HyoAI Apache-2.0, Fonts OFL).
- `/testen/` **Teste AI-Buddy:** Kurzanleitung (Key erhalten, Chat öffnen, Mic
  nutzen), Link in den Chat; kein eigener API-Zugriff.
- `/statistik/` **Statistik-Stub:** drei Bereiche **Nutzung**, **Inferenz**,
  **Infrastruktur** — ausschließlich lokale Mock-Daten (`data/stats.json`), klar als
  Mock gekennzeichnet; **keine** Metrik-Erfassung, kein Tracking, keine
  Netzwerk-Endpoints (Auftragsvorgabe).
- `/registrierung/` **Registrierungs-Stub:** Formular-UI (Feld-Validierung rein
  clientseitig), Submit zeigt nur Mock-Bestätigung; **keine** E-Mail-Übertragung,
  keine Datenbank, kein echter Versand (Auftragsvorgabe).

**Gemeinsame Layouts/CSS/Logo/Übersetzungen [E]:**

- Chrome (Header/Nav/Footer) als `partials/`, beim Build in jede Seite eingesetzt
  (ein Pflegeort, kein manueller Duplikats-Drift).
- `site.css` nutzt ausschließlich Theme-Tokens (keine eigenen Hex-Werte) — visuelle
  Nahtlosigkeit zur HyoAI-Optik ist die Kern-Anforderung.
- Logo: **eigenes AI-Buddy-SVG (R118, Task 17.2)** — keine Extraktion aus
  `frontend/app/icon.svg`, keine Kopie von HyoAI-Favicon/Varianten.
- Übersetzungen: `assets/i18n/{de,en}.json`; de primär (Produkt-Sprache,
  `uiDefaults.lang: "de"`), en als Fallback-Katalog; Beim Build in die Seiten
  gerendert (statische Seiten, kein i18n-Runtime-Framework — "keine zusätzlichen
  Frameworks ohne zwingenden technischen Grund").

---

## 4. Roadmap (Tasks 17.0–17.8)

Reihenfolge wie im Auftrag vorgesehen; **keine Umstellung nötig**. Technische
Abhängigkeiten [E]:

| Task | Inhalt | hängt an | Abnahmekriterien (Kurzfassung) |
|---|---|---|---|
| 17.0 | Analyse + Architekturplanung (dieses Dokument) | — | Dokument committed auf develop; Ist-Zustand verifiziert; Routing-Entscheidung begründet |
| 17.1 | Theme-Bridge: `website/build.py` extrahiert `theme.css` + Fonts + Logo | 17.0 | `theme.css` enthält `:root`, `.dark`, alle 6 Skin-Blöcke (Light+Dark); Fonts mit stabilen Namen ladend; visuelle Stichprobe gegen HyoAI-Seite identische Token |
| 17.2 | Gemeinsames Seitenlayout + Logo (partials, site.css, boot.js) | 17.1 | alle Seiten teilen dasselbe Chrome; Theme-Attribute via boot.js gesetzt; responsiv; keine eigenen Hex-Farben in site.css |
| 17.3 | Landingpage + About | 17.2 | Inhalte vollständig (de, en-Fallback); Theme-adaktiv; Mic-/Seed-Injektions-No-Op-Verifikation auf Website-Seiten dokumentiert |
| 17.4 | Registrierungs-Stub | 17.2 | Formular rein clientseitig; Mock-Bestätigung; kein Network-Call, keine Persistenz; Stub-Kennzeichnung sichtbar |
| 17.5 | Statistik-Stub (Nutzung/Inferenz/Infrastruktur) | 17.2 | alle drei Bereiche aus `stats.json` gerendert; Mock-Kennzeichnung; keine Erfassung/Endpoints |
| 17.6 | Navigationsoverlay (`nav.js`, Web Component) | 17.1 (parallel zu 17.3–17.5 möglich) | Reveal/Auto-Hide, Touch+Keyboard, verbirgt sich unter modalen Dialogen, öffnet Infoseiten im neuen Tab (Generierung läuft weiter), Theme-Übernahme via Shadow-Var-Vererbung |
| 17.7 | Einstieglogik: `gate.js` + Injektion in `serve-staging.py` (Staging) | 17.3 (Landing muss existieren), Routing-Entscheidung A | Erstbesucher → `/start/`; Zugang eingerichtet → `/`; kein Redirect-Loop; fail-open bei Storage-/Config-Fehlern; keine Writes auf HyoAI-Keys; Gateway-Autorisierung unverändert |
| 17.8 | Staging-Deployment + Gesamtabnahme | alle | Backup + Watchdog-Muster (wie 15f.4); Smoke: alle Seiten, Overlay, Gate, HyoAI-Chat+SSE+STT unverändert, beide Monitore grün, Produktion unverändert; Rollback-Pfad dokumentiert |

Hinweise:

- 17.6 hat keine Seiten-Inhalte zur Voraussetzung und kann parallel zu 17.3–17.5
  laufen, sobald 17.1 steht (Reihenfolge im Auftrag bleibt trotzdem gültig).
- Produktions-Gate-Injektion (`hyoai-serve.py`) ist **nicht** Teil von 17.8 — sie
  erfolgt erst in einem späteren Meilenstein mit expliziter Betreiber-Freigabe
  (AGENTS-Regeln 1/2/7/12); 17.7/17.8 ändern nur Staging.
- 17.4/17.5 erfassen keine echten Daten (Mock only) — daher keine
  Datenschutz-/DSGVO-Auflagen über den Stub hinaus [E].

---

## 5. Risiken, offene Fragen, Upstream-Kompatibilität

**Risiken [E]:**

1. **Injektion auf Website-Seiten:** Seed-/Mic-/ImgGen-Tags werden von beiden Servern
   auf **jede** `.html` injiziert — auch auf `/start/*.html` etc. Erwartung: No-op
   (mic.js/imgview finden ihr Ziel-DOM nicht); in 17.3 zu verifizieren [A]. Falls
   störend: Injektion pfad-scopen (kleine Server-Änderung wie das Gate).
2. **Gate-Redirect-Schleife:** nur `/` wird gated, `/start/` redirected nie zurück;
   `location.replace` verhindert Back-Fallen [E].
3. **Theme-Drift bei HyoAI-Releases:** Token-Namen sind shadcn-Konvention, aber ein
   Upstream-Release könnte Variablen umbenennen/entfernen → Extraktions-Validierung
   in `build.py` bricht laut ab (keine stille Drift) [E].
4. **oklch-Browser Support:** HyoAI nutzt oklch bereits produktiv; die Website erbt
   dasselbe Anforderungsprofil ( moderne Browser) [V/A].
5. **Monitor-Semantik:** unter Variante A unverändert; bei Wechsel zu B musste der
   `webui`-Check (Titel/Pfad) in 17.8 angepasst werden [V].
6. **Performance:** extrahierte `theme.css` ist klein (Token-Blöcke, keine
   Tailwind-Utilities); Fonts mit `font-display: swap` [E].

**Offene Fragen (für den Betreiber / 17.x) [E]:**

1. Slug-Vereinbarung: `/start/` vs. `/landing/` vs. deutsch/englisch konsistent?
2. Website-Locale-Strategie: de primär + en Fallback (Empfehlung) oder nur de?
3. Zugangssignal endgültig bestätigen: `lc:config` mit nicht-leerm `models[].apiKey`
   (Empfehlung) — oder breiter (z. B. `lc:models`-activeEntryId als approximativer
   "hat die UI benutzt"-Signal)?
4. Gate-Verhalten bei gemischten Signalen (z. B. `lc:config` vorhanden, Key leer
   gelöscht): Redirect oder Ruhen lassen? (Empfehlung: Redirect, da kein gültiger
   Zugang eingerichtet ist.)
5. Soll die Landing den Chat per Embed-Modus (`?embed`, in HyoAI vorhanden [V])
   einbetten oder nur verlinken? (Empfehlung Stubs: nur verlinken.)
6. Mock-Daten-Gestalt der Statistik (Zahlenraum, Zeitraum, Einheiten) — für 17.5 zu
   bestätigen.
7. Produktions-Timing der Gate-Injektion (eigener Meilenstein nach 17.8-Abnahme).

**Upstream-Kompatibilität [E]:**

- `frontend/` ist ein Git-Subtree von `zenetys/hyoai` (Remote `hyoai-upstream`);
  Releases = Subtree-Pull + Build. Die Website darf den HyoAI-Quellbaum **nie**
  ändern (Auftragsgrenze); alle Integrationen laufen über Extraktion + Injektion.
- Stabile Verträge, auf die die Website aufsetzt (bei Upstream-Updates zu
  überwachen): `types/storage.ts` (Key-Layout), `types/settings.ts` (`SKIN_IDS`,
  `DEFAULT_SETTINGS`), `app/globals.css` + `app/appearance/*.css` (Token-Blöcke),
  `app/layout.tsx` (Pre-Paint-Muster), relative `fetch("config.json")`.
- Lokale HyoAI-Mods bleiben über `config/patches/` nachvollziehbar; der
  komplette Build-Weg ist unten dokumentiert («Reproduzierbarer HyoAI-Build»).
  Die Theme-Extraktion ist von diesen Patches unabhängig (sie arbeitet auf den
  extrahierten Token-Blöcken).

**Reproduzierbarer HyoAI-Build (Stand v1.10.1, Aufnahmereihenfolge nach jedem
Subtree-Pull):**

1. Upstream-Stand: `git subtree pull --prefix=frontend --squash hyoai-upstream <tag>`
   (zuletzt v1.10.1); vorher darf der Arbeitsbaum nicht schmutzig sein
   (Subtree-Pull verweigert das), Feature-Änderungen laufen deshalb als
   Patch-Dateien, nicht als Commits auf develop.
2. Patches in dieser Reihenfolge vom Repository-Root einspielen (jeder Patch
   zuerst mit `git apply --check` prüfen; schlägt er fehl, weil Upstream ihn
   inzwischen selbst integriert hat, überspringen und im Changelog notieren —
   doppelte Anwendung ist der zu vermeidende Fehler):
   1. `git apply -p1 --directory=frontend config/patches/ai-buddy-title.patch`
   2. `git apply -p1 --directory=frontend config/patches/german-locale.patch`
   3. `git apply -p1 --directory=frontend config/patches/ai-buddy-autoscroll.patch`
   4. `git apply -p1 config/patches/ai-buddy-logo-17xb.patch` (dieser Patch
      trägt repository-relative Pfade und wird daher ohne `--directory`
      angewendet)
3. Prüfung: `cd frontend && npm test && npm run build` (statischer Export nach
   `frontend/out/`; `out/index.html` ist das Deploy-Artefakt).
4. Deploy-Pfade: Produktion `diphda:~/ai-buddy-prod/hyoai/` (Inhalt direkt in
   das Verzeichnis, kein `out/`-Unterbau) und Staging
   `diphda:~/ai-buddy-staging/hyoai/`; Auslieferung per tar-Pipe ohne Löschungen
   (`tar -C frontend/out -cf - . | ssh <host> 'tar -C <ziel> -xf -'`), keine
   Service-Neustarts (beide Proxies lesen Dateien pro Request). Der frühere
   Pfad `gpu25:~/hyoai/out` gehört zur legacy Monolith-Kette.
5. Konfiguration ist vom Build unabhängig: `scripts/config-deploy.py deploy
   --env <staging|production>` schreibt `hyoai-config.json` getrennt vom
   Frontend-Build.

---

## 6. Sicherheits- und Rollback-Konzept

**Sicherheit [E]:**

- **Keine Secrets** in Website, Dokumenten oder Git: Mock-Daten uniquement; das
  Gate prüft `lc:config` nur auf Existenz/Nichtleerheit (kein Wertevergleich gegen
  echte Keys, keine Digest-Bildung, keine Ausgaben); alle Existing-Secret-Scans
  (64-hex, sk-Pattern, `abk_`, PRIVATE KEY) laufen als Validierungsschritt in
  `website/build.py`.
- **Gateway bleibt einzige Autorisierungsinstanz:** Einstiegserkennung ist reine
  Navigationslogik; sie schützt nichts und gewährt nichts (AuthN/AuthZ unverändert
  am Go-Gateway bzw. hyoai-serve Key-Gate) [V-Basis].
- **Keine neuen Daemons/Polling/Adapter**, keine Netzwerkänderungen, keine
  Firewall-/WireGuard-Berührung (Auftragsgrenzen + AGENTS-Regeln 5/6/10).
- **Fail-open:** jede Gate-/boot.js-Ausnahme führt dazu, dass HyoAI bzw. die Website
  ohne Redirect oder Overlay erscheint — nie in einen Aussperr-Zustand.
- Website-Seiten werden wie HTML sonst auch mit `no-store` ausgeliefert (bestehende
  Server-Logik), Assets unter `/_next/static/` bleiben immutable-gecacht [V].

**Rollback [E]:**

- Deployment ist **additiv**: Website-Dateien unter reservierte Subpfade + ein
  optionales Gate-Tag. Rollback = Subpfade entfernen + Gate-Tag/Flag entfernen
  (Server-Datei-Backup vor der Änderung, analog zum Watchdog-Muster aus Task 15f.4:
  geschützte 0600-Backups, md5-Verifikation, Neustart nur des Staging-Prozesses über
  das bestehende Watchdog-Skript).
- HyoAI bleibt byte-identisch → Chat, SSE, STT, Monitoring sind von jedem Website-
  Rollback unabhängig unverändert funktionsfähig.
- `config.json` wird von der Website **nicht** verändert (nur gelesen); ein
  Rollback berührt keine Key-Stores, kein Gateway, keine Firewall.
- Staging-first (17.8); Produktion erst nach Abnahme + expliziter Betreiber-Freigabe
  in einem eigenen Meilenstein (Blue-Green, wie bei vorherigen Infrastruktur-
  änderungen dokumentiert).

---

## 7. Untersuchte Quellen (Task 17.0)

**Quellcode (verifiziert, Auszug mit relevanten Stellen):**

- `frontend/package.json`, `frontend/next.config.ts`, `frontend/app/layout.tsx`
  (Pre-Paint-Boot, Fonts), `frontend/app/providers.tsx` (next-themes, i18n, motion),
  `frontend/app/globals.css` (Token-Wiring, `:root`/`.dark`, Motion-Varianten,
  Typography, Scrollbars), `frontend/app/appearance/warm.css` (Skin-Format; übrige
  Skins analog), `frontend/types/storage.ts` (Key-Layout), `frontend/types/settings.ts`
  (`SKIN_IDS`, `DEFAULT_SETTINGS`), `frontend/lib/stores/models.ts` (initModels,
  `lc:config`-Override, `saveConfigOverride`/`pruneStaleOverride`),
  `frontend/lib/config/config.ts` (relativer `fetch("config.json")`, Zod-Schema mit
  `apiKey`), `frontend/lib/api/request.ts` (Bearer aus `endpoint.apiKey`),
  `frontend/lib/stores/locale.ts` (`resolveLocale`, `UNSUPPORTED_BROWSER_LOCALE = "en"`),
  `frontend/lib/stores/settings.ts` (`setSkin`), `frontend/lib/url.ts` (Query-Params),
  `frontend/lib/boot.ts` (Boot-Sequenz), `frontend/components/ui/*` (z-50-Overlays),
  `frontend/components/chat/dialogs/*`, `frontend/components/settings/*` (Dialog-Inventar).
- `config/config.json`, `config/staging.overrides.json` (secret-scan clean),
  `config/patches/`, `config/messages/de.json`, `config/i18n/de-cache.json`.
- `staging/serve-staging.py` (`_send_static`, `_send_config`, `_seed_html`,
  `inject_defaults`, `ui_defaults`, `system_prompt`, `read_generation`, Konstanten,
  `_route`), `proxy/hyoai-serve.py` (Modul-Doku, `_static`, `_resolve`,
  Seed-Skript-Generierung Zeilen ~590–710, `inject_defaults`, argparse),
  `proxy/mic/mic.js`, `proxy/imgview/imgview.js`, `proxy/buddy-keys.py`,
  `scripts/sync-to-gpu25.sh`, `scripts/config-deploy.py` (Doku/Flow),
  `monitoring/staging-monitor.py` (webui-Check).
- `docs/deployment/production-baseline.md`, `docs/deployment/staging.md`,
  `docs/deployment/config-management.md`, `docs/deployment/staging-gateway-adapter.md`,
  `docs/backlog/staging-followups.md`, `AGENTS.md`, `proxy/README.md`, `proxy/TODO.md`
  (historisch), `frontend/README.md`, `frontend/CHANGELOG.md`.

**Live-Verifikationen (read-only, keine Änderung):**

- md5-Vergleich `index.html` (lokal/gpu25/diphda) — v1.9.1-Export identisch.
- Verzeichnis-Inventur `~/hyoai/out` (gpu25) und `~/ai-buddy-staging/hyoai` (diphda).

**Nicht untersucht (Außerhalb des Auftrags):** Gateway-Internas jenseits der
Dokumentation, HyoAI-Upstream-Quellbaum auf gpu25 (`~/hyoai` @ 1.7.3, veraltet/
ungebraucht laut Baseline), Bildgenerierungs-Backend, Proxmox/WoL/Gewell-Details.

---

## 8. Task 17.1: Theme-Bridge (Implementierungsstand)

Stand: 2026-12-15, Branch `develop`, auf Commit `caf38e9` (Task 17.0). Umfang
laut Task 17.1: Theme-Extraktion, clientseitige Theme-Auflösung, Pre-Paint-
Initialisierung (R113), lokale Theme-Testseite, automatisierte Tests. Keine
Font-Integration, kein Logo, keine Navigation, kein Deployment (Task 17.2 ff.).

### 8.1 Dateilayout

```
website/
  build.py                  Build: Theme-Extraktion + Modul-Injektion + Seiten-Assembly
                            (Python-3-Standardsbibliothek, deterministisch)
  .gitignore                dist/
  src/
    assets/theme.js         Client-Modul (Template mit Build-Platzhaltern)
    pages/theme-test.html   lokale Theme-Testseite
  test/
    test_build.py           Build-Tests (unittest, 18)
    theme.test.mjs          Auflösungs-Tests (node:test + node:vm, 15)
    browser_compare.py      Chromium-Rechnwert-Vergleich (12 Kombinationen)
  dist/                     erzeugt, gitignored (theme.css, theme.js,
                            theme-test.html, config.json)
```

### 8.2 Build-Aufruf und lokaler Aufruf der Testseite

```sh
python3 website/build.py
python3 -m http.server --directory website/dist 8080
#  → http://127.0.0.1:8080/theme-test.html
```

Tests:

```sh
python3 -m unittest discover -s website/test -v
node --test website/test/theme.test.mjs
python3 website/test/browser_compare.py
```

Hinweis zur Abnahme: die Testseiten-Origin (`127.0.0.1:8080`) besitzt ein
eigenes localStorage, unabhängig von den HyoAI-Origins
(`ai-dev.kombrink.page`/`ai.kombrink.page`). Um die Übernahme echter HyoAI-
Einstellungen zu prüfen, die Keys `lc:skin`, `theme`, `lc:locale`, `lc:motion`
einmalig per DevTools auf der Test-Origin setzen. Die Selector-Schaltflächen
sind Preview-Overrides (nur Speicher, kein Reload nötig) und verändern
gespeicherte Werte nie.

### 8.3 Extraktionsverfahren (R114)

- `website/build.py` extrahiert gezielt und **wortgetreu** (kein universeller
  CSS-Parser): die `:root`- und `.dark`-Blöcke aus `frontend/app/globals.css`
  (flache Token-Blöcke, geschweift gematcht mit Comment-Überspringung;
  verschachtelte Klammern oder At-Rules → Abbruch), die
  `html[data-skin="X"]`- und `html[data-skin="X"].dark`-Blöcke aus
  `frontend/app/appearance/*.css` sowie die abgeleiteten Radius-/Schatten-
  Tokens aus dem `@theme inline`-Block (kontinuierlicher Bereich
  `--radius-sm` … `--shadow-2xl`, wortgetreu inklusive Kommentare), erneut
  unter `:root` ausgegeben — die Plain-CSS-Entsprechung des HyoAI-`@theme`
  -Blocks. Damit sind indirekte Referenzen berücksichtigt: abgeleitete Radien
  folgen Skin-Overrides von `--radius`, Schatten-Mappings folgen `--elevation-*`
  (R114).
- Reihenfolge der Ausgabe = HyoAI-Kaskade: Skin-Blöcke in Importreihenfolge von
  `globals.css` (soft, contrast, warm, forest, dim), dann `:root`, dann `.dark`,
  dann die abgeleiteten Tokens. Spezifität bleibt über die originalen Selektoren
  erhalten (`html[data-skin=X]` 0,1,1 > `:root` 0,1,0;
  `html[data-skin=X].dark` 0,2,1 > `.dark` 0,1,0).
- Skin-IDs werden aus `frontend/types/settings.ts` (`SKIN_IDS`, `LOCALES`)
  abgeleitet und gegen das Verzeichnis `appearance/` sowie die Importliste in
  `globals.css` gegengeprüft; Abweichung → Abbruch mit verständlicher Meldung.
- Validierung: Pflicht-Token-Sätze je Block (semantische Farben, Radien,
  Elevationen, Sidebar, abgeleitete Tokens); fehlende oder umbenannte Tokens
  führen zum Abbruch ("upstream structure changed") statt unvollständiges CSS
  auszugeben. Ergänzungen (neue Tokens) gehen wortgetreu durch.
- Determinismus: keine Zeitstempel, stabile Reihenfolge; zwei Builds sind
  byte-identisch (Test).
- Bewusst **nicht** extrahiert: Tailwind-`--color-*`-Aliasse und `--font-*`-
  Mappings (die Website nutzt die semantischen Tokens direkt; Fonts folgen in
  Task 17.2), `@layer`-/`@utility`-Blöcke, Keyframes.
- Erzeugte Dateien (gitignored): `website/dist/assets/theme.css` (19.692 Bytes),
  `website/dist/assets/theme.js` (9.477 Bytes nach ID-Injektion),
  `website/dist/theme-test.html`, `website/dist/config.json` (Kopie von
  `config/config.json` für die lokale uiDefaults-Demo; unverändert).

### 8.4 Unterstützte Skins und Modi

- 6 Skins × 2 Modi = 12 Kombinationen: `flat` (über `:root`/`.dark`), `soft`,
  `contrast`, `warm`, `forest`, `dim` (je mit Light- und Dark-Block).
- Token-Gruppen: semantische Farben (background/foreground/card/popover/
  secondary/muted/accent/destructive/success/border/input/ring, chart-1..5),
  Radien (Basis + abgeleitet sm..4xl, bubble, panel), Elevationen (+ Schatten-
  Mappings), Sidebar-Tokens, Syntax-Highlight-Tokens, Scrollbar-Tokens (flat-
  Basis). Skins überschreiben nur Deltas (`--destructive`/`--success`/
  `--chart-*` bleiben flat-Werte); die uniformen 31/28-Token-Sätze aller fünf
  Skin-Dateien sind verifiziert.

### 8.5 Priorität der Browsereinstellungen (implementiert in theme.js)

| Dimension | Priorität 1 | Priorität 2 | Priorität 3 | Priorität 4 |
|---|---|---|---|---|
| Skin | `lc:skin` (validiert gegen SKIN_IDS) | `uiDefaults.skin` | **warm** (AI-Buddy-Standard laut Task-17.1-Mandat) | — |
| Modus | `theme` (light/dark/system) | `uiDefaults.theme` | `system` (matchMedia `prefers-color-scheme`, Change-Listener) | — |
| Locale | `lc:locale` (validiert gegen LOCALES) | `uiDefaults.lang` | `navigator.language`-Präfix | `en` (HyoAI `UNSUPPORTED_BROWSER_LOCALE`) |
| Motion | `lc:motion === "off"` → `data-motion="off"` | zusätzlich `prefers-reduced-motion: reduce` → `data-motion="off"` | — | — |

- HyoAI-Modelle auf dem HTML-Wurzelelement: `data-skin`, `.dark`-Klasse, `lang`,
  `data-motion` — identisch zu HyoAI.
- Abweichung dokumentiert: HyoAI's eigenes `DEFAULT_SETTINGS.skin` ist `soft`;
  die Website fällt bewusst auf `warm` zurück (Mandat Task 17.1).
- **enforce/FORCE-Semantik:** das Website-Modul implementiert keinerlei Seed-Logik.
  enforce/FORCE (seedVersion-Bump überschreibt nutzerdefinierte Werte) bleibt
  vollständig beim serverseitigen Seed-Skript von `hyoai-serve.py`/
  `serve-staging.py` (`docs/deployment/config-management.md` Abschnitt 4). Die
  Website liest ausschließlich die vier Keys `lc:skin`, `theme`, `lc:locale`,
  `lc:motion`; sie schreibt nie, greift nie auf `lc:config` oder API-Keys zu und
  schreibt nie Seed-Marker (`lc:buddy-version/-prompt/-tools/-settings`). Keine
  zweite Seed-Implementierung.

### 8.6 Fallback-Verhalten (R113)

- **Pre-Paint:** `theme.js` wird synchron in `<head>` geladen (kein defer/async);
  gültige gespeicherte Werte werden während des Head-Parsens angewendet — vor dem
  ersten Paint. Der optionale `config.json`-Fetch ist asynchron und blockiert
  nicht; er füllt nur Lücken (fehlende/ungültige gespeicherte Werte) und
  überschreibt gültige gespeicherte Werte nie → wiederkehrende Besucher sehen
  keinen Light→Dark- oder Skin-Flash.
- **Erstbesucher:** erster Paint mit warm + system + navigator-Locale; bei
  Eintreffen der Config füllt `uiDefaults` die Lücken. In der aktiven Konfiguration
  (skin warm, theme system, lang de) ändern sich Skin/Modus sichtbar nicht; nur
  die Locale kann nach dem Fetch von navigator auf de umschalten (dokumentiert und
  akzeptiert — ein blockierender Paint dafür würde R113 verletzen).
- **Storage deaktiviert:** alle Zugriffe in try/catch; bei Exception → Fallback-
  Kette ohne localStorage.
- **Ungültige gespeicherte Werte:** Validierung gegen die ID-Mengen; Fehlschlag →
  nächste Prioritätsstufe.
- **Config nicht erreichbar:** lokale Fallbacks bleiben bestehen.
- **Cross-Tab:** `storage`-Events lösen erneutes Auflösen aus; System-Theme- und
  reduced-motion-Wechsel werden unmittelbar übernommen.

### 8.7 Verhalten bei HyoAI-Upstream-Updates

- Der Build validiert Struktur und Token-Vollständigkeit bei jedem Lauf; bei
  Umbenennen/Fehlen (auch abgeleiteter Tokens) bricht er mit verständlicher
  Meldung ab, statt unvollständiges CSS zu erzeugen (getestet: fehlende
  globals.css, fehlende Skin-Datei, SKIN_IDS-Abweichung, verschachtelte Klammern,
  entfernte abgeleitete und Kerntokens).
- Ergänzende Upstream-Änderungen (neue Tokens) gehen wortgetreu durch.
- Nach einem freigegebenen HyoAI-Release: `python3 website/build.py` erneut
  ausführen; keine manuelle Palette-Pflege (einzige Quelle = HyoAI).

### 8.8 Tests und Ergebnisse (2026-12-15)

- `website/test/test_build.py`: **18 Tests grün** — Vollständigkeit (6 Skins ×
  light/dark), Kaskadenreihenfolge, wortgetreue oklch-Werte, abgeleitete Tokens
  (R114), keine Tailwind-Runtime/React, Determinismus, ID-Injektion, sechs
  Fehlerfälle, Token-Auflösbarkeit von theme.css und Testseite, Demo-Abdeckung.
- `website/test/theme.test.mjs`: **15 Tests grün** (node:test + node:vm, keine
  neuen Dependencies) — synchrone Pre-Paint-Anwendung, kein Flash für
  wiederkehrende Besucher, ungültige/fehlende gespeicherte Werte, Storage-
  Fehler, Config-Fallback und nicht erreichbare Config, System-Theme-Wechsel,
  Cross-Tab-Sync, Motion, Preview, **keine Schreibzugriffe** auf localStorage,
  Lesezugriffe beschränkt auf die vier erlaubten Keys.
- `website/test/browser_compare.py`: Headless-Chromium (`--dump-dom`) vergleicht
  berechnete CSS-Werte gegen das reale HyoAI-kompilierte Stylesheet
  (`frontend/out`) für alle 12 Skin×light/dark-Kombinationen: 34 Farbsonden
  canvas-rasterisiert — **maximaler Delta 0/255**; 4 Radien-Sonden exakt
  gleich; `--radius-xl`, `--radius-bubble`, `--radius-panel` und `--shadow-md`
  sind ausdrücklich **nicht vergleichbar** (Tailwind tree-shakt sie aus dem
  kompilierten CSS; quellenverifiziert in den Build-Tests); Schatten-Strings nur
  informativ (0/36 string-gleich: Geometrie identisch, nur die Farbnserialisierung
  unterscheidet sich, oklch vs hex — stichprobenweise verifiziert).
- Visuelle Abnahme: Light-Ansicht (warm light, Auflösungs-Panel mit Config-Quellen
  `config`) und erzwungene Dark-Ansicht (warm dark) per Chromium-Screenshot
  gerendert und gesichtet.

### 8.9 Review-Befunde R113–R119

| ID | Befund | Behandlung |
|---|---|---|
| R113 | Theme-Initialisierung vor dem ersten Paint kollidiert möglicherweise mit dem asynchronen Config-Fetch | **behoben** (Task 17.1): synchrone Pre-Paint-Anwendung gespeicherter Werte; asynchroner Config-Fetch füllt nur Lücken; Tests + Screenshot-Abnahme (8.6, 8.8) |
| R114 | Die Extraktion muss auch indirekt referenzierte CSS-Variablen und abgeleitete Tokens berücksichtigen | **behoben** (Task 17.1): abgeleitete Radius-/Schatten-Tokens wortgetreu aus `@theme inline` extrahiert und unter `:root` neu ausgegeben; Validierung + Tests (8.3, 8.8) |
| R115 | Die Zuordnung gehashter Font-Dateien darf nicht auf Dateinamen oder Reihenfolge beruhen | **zurückgestellt** (Task 17.2): 17.2 muss inhaltsbasiert (Hash/Inhalt) zuordnen |
| R116 | Die Dokumentation widerspricht sich hinsichtlich der Seed-Injektion auf Website-Seiten; die Website darf HyoAI-Einstellungen nicht versehentlich über das Seed-Skript verändern | **zurückgestellt** (Task 17.8): Server seeden derzeit jede `.html`-Antwort (inkl. künftiger Website-Unterpfade); pfad-scoped Injektion bzw. Ausschluss ist 17.8-Aufgabe; das Theme-Modul selbst löst keinen Seed aus und schreibt nie (testgestützt) |
| R117 | Die Landingpage verlinkt auf `/`, das Gate würde einen Besucher ohne Key jedoch wieder zurückleiten | **zurückgestellt** (Task 17.7): Einstiegslogik muss den Landing→Chat-Link für Erstbesucher ohne Redirect-Loop behandeln |
| R118 | Das dokumentierte Logo soll aus HyoAI stammen; wir wollen stattdessen unser eigenes SVG | **zurückgestellt** (Task 17.2): eigenes AI-Buddy-SVG; 3.3/3.7 berichtigt |
| R119 | Informationsseiten sollen laut Entwurf in neuen Tabs geöffnet werden; das entspricht nicht ganz dem ursprünglichen Overlay-Konzept | **zurückgestellt** (Task 17.6): finale Overlay-Entscheidung fällt in 17.6 |

### 8.10 Verbleibende Einschränkungen

- Keine Font-Integration und kein Logo (Task 17.2); die Testseite nutzt den
  System-Font-Stack.
- Der Config-Fetch nutzt eine relative URL (`config.json` neben der Seite); ein
  Deployment (Task 17.8) muss `__CONFIG_URL__` auf die servierte Origin
  zeigen bzw. die Config bereitstellen.
- Seed-Injektion in Website-`.html`-Antworten ist weiterhin Server-Verhalten
  (R116 → Task 17.8); die lokale Testseite läuft ohne Server-Injektion.
- `--font-*`-Mappings und Tailwind-`--color-*`-Aliasse sind bewusst nicht in
  theme.css (die Plain-CSS-Website nutzt semantische Tokens).
- Schatten-Token-Vergleich nur informativ (Serialisierungsunterschiede); die
  tree-shaketen Radien-/Schatten-Tokens sind im Browser-Vergleich ausdrücklich
  nicht vergleichbar (quellenverifiziert).
- Kein Deployment, keine Produktions-/Staging-Änderung (Umfang Task 17.1).

---

## 9. Task 17.2: Gemeinsames Seitenlayout, Typografie und AI-Buddy-Logo

Stand: 2026-12-15, Branch `develop`, auf Commit `cf06c6d` (Task 17.1).
Umfang: Font-Extraktion (R115), gemeinsames Layout und Template-Mechanismus,
`components.css`, Logo-Integration (R118) inkl. Favicon, Sprachgrundlage de/en
und die Review-Korrekturen R120–R122. Keine Navigation, keine Landingpage,
keine Registrierung/Statistik, kein Deployment (Tasks 17.3–17.8).

### 9.1 Dateilayout (Ergänungen zu 8.1)

```
website/
  src/
    assets/aibuddy-icon.svg     vom Betreiber gelieferte Logo-Geometrie (committete Quelle)
    assets/fonts-LICENSE.txt    OFL-1.1-Texte mit Copyright-Hinweisen (committet)
    assets/site.css             Layout-Primitive (Container, Breiten, Typografie, Footer)
    assets/components.css       gemeinsame UI-Komponenten (token-basiert)
    assets/i18n.js              Sprachmodul (read-only, ohne Übersetzungsbibliothek)
    i18n/de.json, en.json       Übersetzungskataloge (nur Layout-/Demo-Texte)
    partials/head.html          Head-Grundstruktur inkl. Pre-Paint-Init (R113)
    partials/footer.html        gemeinsamer Footer inkl. Logo-Instanz
    pages/layout-test.html      Layout-/Komponentendemo (nicht öffentlich)
  test/
    i18n.test.mjs               Sprachtests (node:test + vm)
    logo_contrast.py            Logo-Kontrast über alle 12 Kombinationen (headless chromium)
```

Generiert (gitignored): `dist/assets/fonts.css`, `dist/assets/fonts/` (15 woff2 +
LICENSE.txt), `dist/assets/favicon.svg`, `dist/assets/site.css`,
`dist/assets/components.css`, `dist/assets/i18n.js` + `dist/assets/i18n/`,
`dist/layout-test.html`.

### 9.2 Font-Extraktion (R115)

- `build.py` parst alle `@font-face`-Regeln der kompilierten HyoAI-Chunks
  (`frontend/out/_next/static/chunks/*.css`) und filtert die Familien Inter,
  Outfit und JetBrains Mono (inkl. ihrer `local()`-Fallback-Regeln für die
  Metrik-Adjustierung).
- Die Zuordnung Familie/Gewicht/Stil/Unicode-Range → lokale Dateinamen entsteht
  aus den Deklarationen (sortiert nach Familie, Stil, Gewicht, Range), nie aus
  den gehashten Export-Dateinamen oder ihrer Reihenfolge; Namen wie
  `inter-normal-100-900-00.woff2`.
- Nur die tatsächlich referenzierten 15 woff2-Dateien werden kopiert
  (351 KB); KaTeX-Fonts und Icons bleiben außen vor. `fonts.css` übernimmt
  `font-display: swap` und `unicode-range` wortgetreu und verweist nur auf
  lokale Dateien.
- Lizenz: `fonts-LICENSE.txt` (committet) enthält die vollständigen SIL-OFL-1.1-
  Texte mit den Copyright-Hinweisen der drei Projekte (Inter 2016, Outfit 2021,
  JetBrains Mono 2020) plus Apache-2.0-Hinweis auf HyoAI; der Build kopiert sie
  nach `dist/assets/fonts/LICENSE.txt`.
- Build-Abhängigkeit: der HyoAI-Static-Export (`frontend/out`) ist Voraussetzung;
  fehlt er oder eine referenzierte Datei, bricht der Build mit verständlicher
  Meldung ab (getestet).

### 9.3 Gemeinsames Layout und Template-Mechanismus

- Minimaler statischer Mechanismus (stdlib): einfache Platzhalter `{{HEAD}}`,
  `{{FOOTER}}` und `{{LOGO:instanz[:größe]}}`; keine Template-Engine, kein
  Framework. Unaufgelöste Platzhalter führen zum Build-Abbruch.
- `partials/head.html`: Charset/Viewport, Titel, Favicon-Link, synchrones
  `theme.js` (Pre-Paint, R113), Stylesheets in der Reihenfolge theme → fonts →
  site → components, `i18n.js` defer.
- `site.css`: Seitencontainer (`--ab-width-narrow` 46rem, `--ab-width-wide`
  72rem) für schmale Formular- und breite Statistikseiten, Überschriften
  (Outfit), Fließtext (Inter), Code (JetBrains Mono), Header/Footer, Logo-
  Größen (`--sm/--md/--lg/--hero`), Fokus- und Reduced-Motion-Grundlagen;
  Klassen namespacen mit `ab-`.

### 9.4 Gemeinsame UI-Komponenten (components.css)

Primäre/sekundäre Buttons, Textlinks, Eingabefelder mit Labels und Hinweisen,
Karten/Oberflächen, Info-/Erfolgs-/Fehlermeldungen, Tabs/segmentierte Auswahl,
Tabellen und Kennzahlen-Grid; Hover-/Active-Tints über `color-mix()` aus
vorhandenen Tokens abgeleitet (keine eigene Palette, keine fest codierten
UI-Farben); Fokus-/Hover-/Active-/Disabled-Zustände, sichtbare Fokusindikatoren,
Reduced-Motion; responsive ohne horizontales Scrollen (Tabellen scrollsen nur
innerhalb ihres Wrappers).

### 9.5 Logo-Integration (R118) und Favicon

- Geometrie: das vom Betreiber gelieferte SVG (zwei überlappende Sprechblasen,
  leicht geneigtes Gesicht in der Schnittfläche) ist committete Quelle; der
  Build überträgt die Pfad- und Kreis-Daten wortgetreu (keine Neugestaltung,
  keine Rastergrafik, transparenter Hintergrund).
- Farben dynamisch aus den aktiven HyoAI-Tokens: große Blase `--primary`,
  kleine Blase `color-mix(in oklab, var(--primary) 55%, var(--background))`,
  Schnittfläche 22%-Mix, Gesicht `--foreground`. Keine separate Logo-Palette.
- Mehrfachverwendung: pro Instanz eindeutige SVG-IDs (`ab-logo-a/b/c-<instanz>`),
  damit mehrere Logos auf einer Seite nicht kollidieren (6 Instanzen auf der
  Demo-Seite, testgestützt).
- Favicon: statisches `favicon.svg` aus derselben Geometrie; die Farben werden
  automatisch aus den Warm-Light-Tokens (`appearance/warm.css`) abgeleitet und
  als native `oklch()`-/`color-mix()`-Werte eingebettet — nach Chromium-Verifikation
  genügt das, eine eigene Farbkonvertierung war nicht nötig. Auch bei 16 px
  erkennbar (Screenshot-Abnahme).
- Kontrast/Unterscheidbarkeit in allen zwölf Skin-/Modus-Kombinationen
  (`test/logo_contrast.py`, headless chromium, Canvas-Rasterisierung):
  Gesicht/Schnittfläche 8,95–13,80 (Schwelle 4,5), große Blase/Hintergrund
  4,69–20,22 (3,0), kleine Blase/Hintergrund 2,18–5,25 (1,5),
  große/kleine Blase 2,15–4,07 und Schnittfläche/kleine Blase 1,63–3,39
  (je 1,25) — alle Kombinationen bestehen.

### 9.6 Sprachstrategie

- Kataloge `de.json`/`en.json` (nur Layout-/Komponentendemo-Texte); gleiche
  Key-Mengen werden im Build erzwungen.
- `i18n.js` nutzt die von der Theme-Bridge aufgelöste Locale; Sprachen ohne
  Website-Katalog (z. B. fr) fallen konsistent auf Englisch zurück und setzen
  `html lang` auf die tatsächlich dargestellte Sprache.
- Sprachwechsel zwischen Tabs werden über das `ab-theme-change`-Event übernommen;
  die Sprachvorschau der Demo-Seite ist reine In-memory-Preview (kein Speichern,
  keine separate Website-Spracheinstellung, keine Schreibzugriffe, testgestützt).

### 9.7 Review-Korrekturen R120–R122

- **R120:** Die lokale Demo-Config ist eine minimale Allowlist-Kopie
  (ausschließlich `uiDefaults.skin/theme/lang`, validiert); `theme.js` fetcht die
  originweite `/config.json`, damit spätere Deployments ausschließlich die
  vorhandene originweite Config verwenden — keine zweite produktive Config-Quelle.
- **R121:** Auskommentierte CSS-Deklarationen zählen bei der Pflicht-Token-
  Validierung nicht mehr als Definitionen (Kommentat-Bereinigung vor der
  Extraktion); Regressionstest vorhanden.
- **R122:** Storage-Events lösen die Theme-Auflösung nur bei Änderungen von
  `lc:skin`, `theme`, `lc:locale`, `lc:motion` und bei `event.key === null`
  (localStorage.clear()) aus; sessionStorage und irrelevante Keys werden
  ignoriert; drei Regressionstests vorhanden.

### 9.8 Tests und Abnahme (2026-12-15)

- `website/test/test_build.py`: 28 Tests grün (u. a. Font-Zuordnung/stabile
  Namen/keine fehlenden Dateien, keine externen Ressourcen, minimale Config,
  keine Secrets in Artefakten, Logo-ID-Eindeutigkeit und wortgetreue Geometrie,
  Favicon mit nativem oklch/color-mix, R121, i18n-Key-Abgleich, Komponenten-
  abdeckung der Demo-Seite).
- `node --test website/test/theme.test.mjs website/test/i18n.test.mjs`: 25 Tests
  grün (inkl. R122-Regressionen und Sprach-Fallbacks/Preview/keine
  Schreibzugriffe).
- `python3 website/test/logo_contrast.py`: alle 12 Kombinationen bestehen (9.5).
- Visuelle Abnahme (Screenshots lokal, nicht committet): Warm/Light Desktop,
  Warm/Dark Desktop, Forest/Light Desktop, Warm/Light Mobile — Skin-/Modus-
  Übernahme aus gespeicherten Werten wirkt, Mobile ohne horizontales Scrollen.

### 9.9 Verbleibende Einschränkungen

- Keine Navigation und keine Einstiegserkennung (Task 17.6/17.7); die Demo-Seite
  verlinkt nur auf die Theme-Testseite.
- KaTeX-Fonts und weitere HyoAI-Export-Assets werden bewusst nicht übernommen
  (die Website rendert keine Formeln).
- Favicon nur als SVG (keine PNG/ICO-Varianten); Browser ohne SVG-Favicon-
  Support zeigen das Standard-Favicon.
- Die Layout-Testseite ist interne Demo, keine öffentliche Produktseite;
  Landingpage/About/Registrierung/Statistik folgen in 17.3–17.5.
- Font-Auslieferung setzt den HyoAI-Static-Export voraus (9.2); ohne Export kein
  Build.
- Kein Deployment, keine Staging-/Produktionsänderung (Umfang Task 17.2).

### 9.10 Hosting der Testseite auf aibuddy4.me (2026-12-15)

Auf Betreiber-Wunsch wird die gebaute Testseite statisch auf Uberspace
(diphda) gehostet und über den Uberspace-Web-Backend-Mechanismus unter
`https://aibuddy4.me` erreichbar gemacht:

- Inhalt: `website/dist/` (Build-Artefakt, gitignored) wird per tar nach
  `~/aibuddy4-site/` auf diphda kopiert (Verzeichnisse 0755, Dateien 0644);
  Inhalts-Updates benötigen keinen Dienst-Neustart.
- Server: `python3.12 -m http.server 8891 --bind 0.0.0.0 --directory
  ~/aibuddy4-site` (0.0.0.0, weil der Uberspace-Plattform-Proxy Loopback
  nicht erreicht — gleiche Präzedenz wie serve-staging.py); PID-Datei
  `~/aibuddy4-site.pid`, Log `~/logs/aibuddy4-site.log`.
- Backend-Schaltung: `uberspace web backend set aibuddy4.me --http --port
  8891`. Zuvor zeigte der Web-Backend-Eintrag von `aibuddy4.me` auf
  `http:8888` (Produktions-Tunnel); diese Alias-Bereitstellung wird durch
  das statische Test-Backend ersetzt.
- Seiten: `/` (Hub mit Links zu beiden Demoseiten), `/layout-test.html`,
  `/theme-test.html`; Assets unter `/assets/` (inkl. Fonts und i18n-Katalogen).
  Keine Seed-Injektion (reiner Static-Server), damit die Testseite niemals
  HyoAI-Einstellungen ändern kann (R116).
- Rollback: `uberspace web backend set aibuddy4.me --http --port 8888`
  (früherer Zustand) sowie Stoppen des Servers über die PID-Datei.
- Verifikation (2026-12-15): alle Seiten und Assets 200; `ai.kombrink.page`
  und `ai-dev.kombrink.page` unverändert (identische Content-Length wie vor
  der Umschaltung).
- Hinweis: der Hub (`website/src/pages/index.html`) wurde im Build als
  `dist/index.html` ergänzt, damit die Domain eine Root-Seite hat.
---

## 10. Task 17.3: Landingpage, About und Contacts

Stand: 2026-12-15, Branch `develop`. Umfang: erste öffentlichen Seiten des
statischen Webauftritts (`/start/`, `/about/`, `/contacts/`), gemeinsame
Seitennavigation, vollständige Sprachunterstützung Deutsch/Englisch/
Französisch und die Review-Korrekturen R123/R124. Keine Navigationsoverlay-
(17.6) und keine Einstiegserkennung (17.7); Task 17.4 nicht begonnen.

### 10.1 Seitenstruktur

| URL | Quelle | Inhalt |
|---|---|---|
| `/start/` | `website/src/pages/start.html` | Logo, Produktname, Lead-Text, drei Schwerpunkte (Interaktion, Datenschutz, unabhängige Infrastruktur), CTA „AI-Buddy testen" (erkennbar deaktiviert, perspektivisch `/try/`), dezenter About-Verweis |
| `/about/` | `website/src/pages/about.html` | Motivation, Self-Hosting, Datenschutz, offene Technologien, Weiterentwicklung; verfügbare vs. geplante Funktionen strikt getrennt (Bildgenerierung nur als geplant); keine Infrastrukturdetails |
| `/contacts/` | `website/src/pages/contacts.html` | Struktur für Kontakt und Impressum; Betreiberangaben ausdrücklich „noch nicht bereitgestellt"; finale rechtlichen Inhalte folgen separat durch den Betreiber |
| `/` | `website/src/pages/index.html` | Bleibt der interne Hub; ergänzt um Links auf die drei neuen Seiten und die Demos |

Der CTA ist ein `span` mit `ab-btn--disabled` und `aria-disabled="true"` —
erkennbar deaktiviert und nicht fokussierbar, bis `/try/` existiert.

### 10.2 Gemeinsame Navigation und Footer-Link

- Neues Partial `website/src/partials/nav.html`: Logo-Marke (`/start/`) plus
  die Links Start, Über AI-Buddy und Kontakt & Impressum; originabsolute
  hrefs, damit die Navigation von allen (auch verschachtelten) Pfaden
  funktioniert;
  `aria-current="page"` wird beim Rendern der jeweiligen Seite gesetzt.
- Der Footer enthält dauerhaft den Link „Kontakt & Impressum" (`/contacts/`)
  und erscheint damit auf allen Seiten, auch auf den Demoseiten.
- Keine zusätzlichen Einstellungen, keine LocalStorage-Schreibzugriffe durch
  die Navigation.

### 10.3 Asset-Pfade (R123)

- Alle generierten Assets liegen unter `dist/website-assets/` (CSS, JS,
  Fonts, Favicon, i18n-Kataloge); Seiten referenzieren sie originabsolut
  (`/website-assets/...`), CSS/JS/Favicon/i18n inklusive.
- `fonts.css` behält relative `url(fonts/…)`-Verweise (relativ zur
  CSS-Datei, damit beide Standorte korrekt auflösen).
- Damit funktionieren Root-Ebene und verschachtelte Seitenpfade
  (`/start/`, `/about/`, `/contacts/`) identisch; die Demoseiten bleiben am
  Root erreichbar und verwenden denselben Präfix.

### 10.4 Sprachen (de/en/fr) und R124

- Drei Kataloge mit identischer Key-Menge (Build-Validierung erzwingt
  Gleichstand und nichtleere Strings); Französisch durchgängig unterstützt —
  Locale-Auflösung der Theme-Bridge, Demo-Config-Validierung, Sprachvorschau
  (neuer `fr`-Button auf der Layout-Demo), Navigation und Footer.
- `i18n.js` validiert vor jeder Anwendung den vollständigen, von der Seite
  benötigten Katalog (`data-i18n`, `data-i18n-placeholder`, Seitentitel);
  fehlende oder unvollständige Kataloge fallen auf Englisch zurück.
- Schlägt jeder Fallback-Katalog fehl, bleibt die letzte vollständig
  dargestellte Sprache inklusive `html lang` erhalten; beim initialen Laden
  gilt das ausgelieferte DOM (Deutsch) als Ausgangszustand.
- Ein Request-Sequenz-Zähler verhindert, dass verspätete Fetch-Antworten eine
  neuere Sprachwahl überschreiben (Regressionstest).
- Der Nest-Zustand der Theme-Bridge (`state().resolved.locale`) wird korrekt
  gelesen; ein Regressionstest deckt die verschachtelte Form ab.
- Alle sichtbaren Seitentexte tragen Keys (auch `h1`-Zeilen), damit keine
  gemischtsprachige Seite entsteht; `html lang` entspricht der tatsächlich
  dargestellten Sprache.

### 10.5 Tests und Abnahme (2026-12-15)

- Build-Suite: 37 Tests grün (u. a. verschachtelte Seiten mit
  `aria-current`, originabsolute Asset-Präfixe ohne relative
  `assets/`-Referenzen, drei identische Kataloge, Hub-Links, deaktivierter
  CTA, Kontakt-Platzhalter, Footer-Link überall, keine Infrastrukturdetails
  auf öffentlichen Seiten).
- Node-Suites: 29 Tests grün (Theme + i18n inkl. R124-Fallback, Race-Guard,
  verschachtelter Theme-State, drei Sprachen, Preview ohne Speicherung).
- Bestehende Suiten (staging, monitoring, scripts) unverändert grün.
- Abnahme: zwölf Skin-/Modus-Kombinationen per Headless-Chromium verifiziert
  (data-skin, dark-Klasse, `html lang` und das berechnete
  `--background`-Token gegen `theme.css`), Konsolen sauber auf allen neuen
  Seiten, Tastatur-/ARIA-Struktur geprüft (fokussierbare Navigationslinks,
  deaktivierter CTA ohne Link-Rolle, keine tabindex-Fallen), Mobile ohne
  horizontales Überlaufen (scrollWidth 375 < 390), Screenshots Deutsch/
  Englisch/Französisch/Mobile/local lokal gesichtet (nicht committet).

### 10.6 Deployment und verbleibende Einschränkungen

- Deployment ausschließlich auf `aibuddy4.me` über den dokumentierten Weg
  (tar nach `~/aibuddy4-site`, kein Dienst-Neustart); das veraltete
  `assets/`-Verzeichnis auf dem Server wurde dabei entfernt. Produktion und
  Staging blieben unverändert (identische Content-Length, `/asr/health`
  weiterhin 401 ohne Key).
- `/try/` existiert noch nicht: der CTA bleibt bewusst deaktiviert.
- `/privacy/` ist als perspektivische Seite vorgemerkt (rechtliche Inhalte
  liefert der Betreiber separat); ebenso die finalen Kontakt-/Impressums-
  Angaben auf `/contacts/`.
- Navigationsoverlay (17.6) und Einstiegserkennung (17.7) fehlen weiterhin;
  die schlichte Seitennavigation ersetzt sie vorläufig nur auf dem statischen
  Webauftritt.
- R125 (Bereinigung veralteter Build-Artefakte im Repository) bleibt für
  Task 17.8 vorgemerkt.
