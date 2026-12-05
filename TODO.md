# Plan: Bildgenerierung als asynchroner Tool-Call (Stub) — MCP im Proxy

Stand 2026-12-05. Ersetzt den Abschluss-Plan des Mic-Buttons (deren Historie
liegt in `git log` und im README; alle Mic-Arbeiten sind abgeschlossen und live).

## Ziel

Ein Bild-Tool, das der Modell-Antworten per Tool-Call auslöst. Vor der echten
Anbindung liefert jeder Tool-Call ein **Stub-Bild** aus. Das Tool nimmt eine
normale Chatanfrage an — inklusive Bild-Input — damit die spätere echte
Anbindung (Chat-Request mit `image_url`-Parts) nur den Stub ersetzt.

## Festgelegte Entscheidungen (2026-12-05)

- **Route:** Minimal-MCP-Server im Proxy unter `/mcp` (same-origin, relativer Pfad
  im HyoAI-Config-Block `mcp.servers`). HyoAI-Quelltext bleibt unangetastet;
  der eingebauten MCP-Client (`lib/mcp`, `@modelcontextprotocol/sdk`) listet
  und ruft das Tool über die eigene Tool-UI auf (Approval nach Policy).
- **Bild-Ansicht:** injiziertes Skript wie `mic.js`: Klicks auf Links zu
  `/img/*` öffnen eine Lightbox mit dem Bild **und Download-Button**.
- **Async-Muster:** blockierender MCP-Call mit Live-Tool-UI (Runner-Limit 60 s);
  im Proxy liegt die Job-Struktur schon vor, damit später ein echter Generator
  nur den Stub ersetzt.
- **Sprachregel:** Proxy-Code, Logs, Fehlermeldungen englisch; UI-Texte des
  Viewers über Locale-Katalog `strings.de.json` (deutsche Oberfläche).
- **Rollen:** nur Kopien und additions; nichts löschen, HyoAI nicht anfassen;
  Rollback über Flag und Config-Eintrag.

## Phase 1 — MCP-Server im Proxy

- [x] Handgeschriebener Streamable-HTTP-JSON-RPC-Endpunkt `POST /mcp` im
      Proxy (stdlib-only, wie der Rest): `initialize` (Protocol-Version des
      Clients spiegeln, wenn supported, sonst `2025-03-26`), `notifications/initialized`,
      `tools/list`, `tools/call`; `Mcp-Session-Id` vergeben und prüfen;
      `GET /mcp` antwortet 405 (kein Server-Stream, spec-konform),
      `DELETE /mcp` beendet die Session.
- [x] Tool `generate_image`: `inputSchema` mit `prompt` (string, required) und
      optionalem Bild-Input (`image`: `{data}` Base64/Data-URL oder `{url}`),
      damit die Anfrage-Form einer Chatanfrage entspricht; Description englisch.
- [x] Job-Struktur: pro Call ein Job-Record (`id`, `prompt`, `image`, `created`,
      `status`, `url`); Stub-Handler schließt Jobs sofort ab; Tool-Result-Text
      enthält Markdown-Bildlink auf `/img/<id>.png` (damit Modell und UI den
      Pfad sehen) plus Kurzbeschreibung.
- [x] `/mcp` bleibt ohne Key-Gate: MCP-Header würden im Browser ausgeliefert
      und könnten keinen geheimen Key tragen; der Stub ist harmlos. Für einen
      echten Generator später Rate-Limit oder Session-Token — dokumentiert.

## Phase 2 — Stub-Bild und `/img`-Route

- [x] Statisches Stub-PNG im Repo (`proxy/img/stub.png`, reiner-Python-PNG-Writer
      erzeugt, ~512×512 Muster), damit keine Binärquelle nachziehen muss.
- [x] Route `GET /img/<id>.png` im Proxy: liefert das Stub-PNG inline;
      `?download=1` setzt `Content-Disposition: attachment` (Download).
- [x] Bekannte-ID-Prüfung gegen die Job-Liste (fremde IDs: 404).

## Phase 3 — Injizierter Bild-Viewer

- [x] `proxy/imgview/imgview.js` (dependency-frei, wie `mic.js`): delegierter
      Klick-Listener für `a[href*="/img/"]`, `preventDefault`, Lightbox aus
      eigenem DOM (Overlay `z-60+` über Radix-Dialogen, `<img>` + Download-Link
      + Schließen-Button, ESC und Backdrop-Klick schließen).
- [x] `proxy/imgview/strings.de.json` als Locale-Katalog (Viewer-Texte deutsch,
      englische Fallbacks im Skript), geladen relativ zur eigenen `script.src`.
- [x] Injection über `inject_defaults` hinter neuem Flag `--image-gen`
      (`<script src="/imgview/imgview.js" defer ...>`), Whitelist für
      `/imgview/*` analog `/mic/*`.

## Phase 4 — Flags, Config, Deploy

- [x] Proxy-Flags: `--image-gen` (Default an), `--image-dir` (Stub-Quelle);
      `start-hyoai.sh`: `HYOA_IMAGE_GEN` (Rollback `=0`).
- [x] Lokaler `config/config.json`-Spiegel bekommt den Operator-Eintrag
      `{"mcp": {"servers": [{"id": "images", "label": "Image generation", "url": "/mcp", "enabled": true}]}}`
      (Data, kein Code); Push nach gpu25 per `sync-to-gpu25.sh --with-live-config`.
- [x] Deploy: `proxy/` (inkl. `img/`, `imgview/`) + Config nach gpu25, Proxy-Neustart.

## Phase 5 — Tests, Doku, Commit

- [x] `smoke-test.py`: `/mcp` initialize → tools/list (Tool `generate_image`)
      → tools/call (Stub-Link im Result), `GET /img/<id>.png` 200 mit Bild-Typ,
      Download-Variante mit `Content-Disposition`, Injection-Tag sichtbar.
- [x] Headless-E2E auf gpu25: Policy des Tools auf `allow` (localStorage),
      Chat-Anfrage mit Bild-Bit → Modell ruft Tool → Tool-UI zeigt Call →
      Lightbox zeigt Stub-Bild mit Download-Button (Screenshot).
- [x] README-Abschnitt „Bildgenerierung (Stub)" inkl. Rollback und Hinweis
      „/mcp öffentlich, später absichern".
- [x] Commit auf `main`; offene Punkte (echter Generator, Key-Absicherung,
      Job-Polling bei langsamen Generierungen) als TODO-Notizen.

## Hinweise

- Tool-Timeouts im Frontend: 60 s pro Call (Runner), 5 min MCP-Call, 10 s Listing.
- Approval-Default ist `ask`: jeder Call fragt nach; per Settings auf `allow`
      setzbar (Data, kein Code).
- MCP-Bild-Content-Blöcke würden von HyoAI nur als `[image: …]`-Platzhalter an
      das Modell gehen; der Bildlink läuft deshalb als Text-Block mit.
- Nichts auf gpu25 löschen; alte Pfade unangetastet.