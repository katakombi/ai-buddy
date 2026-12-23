# Plan: IMG-02 — Teveration als Toolcall (Ablösung von FLUX)

Ziel: Die Bildgenerierung hängt sich an die neue Chain und läuft über
Teveration 2 (CPU, gpu25) als Toolcall: Modell ruft `generate_image` auf,
das Tool erzeugt das Bild über Teverations OpenAI-Images-API, persistiert es
auf diphda unter `/img/<id>.png` und gibt den Markdown-Link ans Modell und in
den Trace zurück. FLUX/fluxctl und das alte MCP-Binding in der Alt-Chain
bleiben liegen (Alt-Chain ist Rollback-Pfad); Asset Furnace (3D-Tool) und
Gewell, Gateway-Logik und Adapter bleiben unverändert.

Entschieden (2026-12-23): Teveration 2, gpu25 mit 6 Threads als Default,
Ablösung von FLUX, persistente /img-Links, kein neues Privilege,
Isolation-Tabelle schützt 8188, Tool-Schema prompt + optionales image.

Verifizierte Fakten (2026-12-23, siehe
`docs/benchmarks/teveration-cpu-20261223.md`):

- Teveration 2 CPU: 11.3 s/Bild bei 8 Threads, 13.8 s bei 6, peak RSS
  2.26 GB; `serve` bindet standardmäßig 127.0.0.1:8188 und spricht
  `POST /v1/images/generations` und `/v1/images/edits` (b64_json).
- Gateway-Routen sind rein config-getrieben (`prefix`, `upstream`,
  `strip_prefix`, `required_privilege`, `max_body_bytes`); Config-Änderung
  erfordert immer einen Restart der Instance.
- Isolation-Tabelle hat kein default-deny, schützt nur 8886/5092;
  `aibuddy-isolation-apply` verifiziert installierte Regeln gegen
  Signatur-Liste, also muss eine neue Regel auch in die Signatur.
- Tool-Result-Text läuft durch `capResult` (Default 20000 Zeichen) und wird
  im Trace per MarkdownRenderer gerendert; ein rohes Data-URL passt nicht
  durch — daher persistente /img-Links.
- Die Frontend-Tool-Systeme kennt statische Provider (`clockProvider`) und
  Runtime-Provider (MCP); ein neues statisches Provider-Modul folgt dem
  clock-Muster.

## Tasks

### 1. Bild-Endpunkt auf gpu25

- [x] 1a. Bind-Flag von `teveration serve` verifizieren (`--host`/`--address`
  vs. nur `--port`); manueller Lauf auf 10.78.0.10:8188 mit T2 und 6
  Threads; falls es kein Host-Flag gibt, Fallback dokumentieren (Loopback
  plus Entscheidung), bevor die Unit entsteht.
- [ ] 1b. `adapter/deploy/isolation/aibuddy-isolation.nft` um die 8188-Regeln
  (iifname != aibuddy_backend drop; saddr != 10.78.0.1 drop) und die
  Signatur-Liste in `aibuddy-isolation-apply` ergänzen; beide Dateien auf
  gpu25 ausrollen, `aibuddy-isolation-apply` erneut ausführen; Marker,
  installierte Regeln und laufender Adapter verifizieren.
- [x] 1c. User-Unit `teveration-serve.service` (T2-GGUF, `--cpu --threads 6`,
  10.78.0.10:8188, Restart=always), enable; active und Bind verifizieren;
  ein lokaler Generierungs-Request gegen die Unit.

### 2. Bild-Persistenz auf diphda (geteilte Komponenten, Freigabe-Gate)

- [x] 2a. `staging/serve-staging.py`: `POST /img/store` (Key-gated, JSON mit
  b64-PNG schreibt `~/images/<id>.png`, Retention-Cap gegen das Verzeichnis)
  und `GET /img/<id>.png` (öffentlich lesbar, nicht ratbare Id); beide
  Endpunkte im gleichen Stil wie die bestehenden Routen.
- [x] 2b. Tests für Store, Serve, Retention und 401-Pfad in
  `staging/test_serve_staging.py`; Suite offline grün.

### 3. Frontend-Tool `generate_image`

- [x] 3a. Neues statisches Tool-Provider-Modul (Muster `clock.ts`): Id
  `image`, Tool `generate_image` mit `prompt`, optionalem `image`
  ({data|url} für Edits) und `size`; `callTool` ruft die Gateway-Route
  `/images/v1/images/generations` bzw. `/edits`, lädt das b64, speichert es
  über `/img/store` und gibt den Markdown-Link `/img/<id>.png` plus
  Promptzeile zurück; Fehlerpfade als isError-Text.
- [x] 3b. Registrierung im statischen Provider-Verzeichnis und i18n-Labels
  für de/en/fr; Policy/Annotations wie bei clock behandeln.
- [x] 3c. Vitest-Tests für das Provider-Modul (generations vs. edits,
  Store-Aufruf, Fehlerpfade); Suite offline grün.

### 4. Gateway-Route und Staging-Verifikation

- [x] 4a. Route `prefix "/images/"`, `upstream http://10.78.0.10:8188`,
  `strip_prefix true`, ohne `required_privilege`, `max_body_bytes` für
  Edit-Uploads in der Staging-Config; Staging-Instance neu starten;
  Passthrough-Verifikation (200 mit Key, 401 ohne) über die Staging-Chain.
- [x] 4b. Frontend-Build auf Staging ausrollen; Ende-zu-Ende auf Staging:
  Chat-Toolcall erzeugt Bild, Trace zeigt das Markdown-Bild,
  `/img/<id>.png` liefert 200, Edits-Pfad mit Eingabebild funktioniert.

### 5. Produktion (erst nach Befund und Freigabe)

- [x] 5a. Befund mit Staging-Ergebnissen; Freigabe für die geteilten
  Schritte: beide Proxys neu starten (2. war geteilt), Frontend nach
  Produktion, Produktions-Gateway-Config plus Restart.
- [x] 5b. Produktions-Verifikation: Toolcall über
  `https://ai.kombrink.page`, Bild-Link 200, Monitor 5/5, keine 5xx-Welle.

### 6. Doku und Abschluss

- [x] 6a. Kapitel in `docs/deployment/release-0.1.0-gateway-topology.md`
  (Route, /img-Persistenz, Unit, Isolation), Backlog-Zeile und CHANGELOG;
  TODO-Checkboxen; Commit und Push ausschließlich nach develop; deutscher
  Abschlussbericht.

## Notes

- Adapter, Gewell, Gateway-Code und Key-Stores ändern sich nicht; die
  Bilder-Route trägt kein Privilege, damit keine Key-Store-Änderung nötig
  ist.
- `serve-staging.py` und der Adapter sind geteilte Komponenten: jeder
  Restart ist eine Produktions-Auslieferung und braucht vorher Befund und
  Freigabe; die Gateway-Config-Änderung braucht immer einen Restart der
  jeweiligen Instance.
- `aibuddy-isolation-apply` entfernt den Marker vor der Verifikation: nach
  1b kurz kein Marker; der Adapter läuft weiter (er wartet nur beim Start).
- Alt-Chain (hyoai-serve.py mit MCP-Binding und fluxctl) bleibt unangetastet
  und ist der Rollback-Pfad; FLUX-Gewichte und Asset Furnace bleiben.
- Retention: `/img`-Verzeichnis auf diphda bekommt einen Cap (Dateien und
  Gesamtgröße); älteste Dateien werden beim Store verworfen.