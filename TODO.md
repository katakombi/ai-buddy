# TODO — Release 0.1.0, Teil 0.1.0-2 und 0.1.0-3

Stand 2026-12-20. Ersetzt den abgeschlossenen Flux-Plan (Historie in
`git log` und im Backlog `docs/backlog/staging-followups.md` Abschnitt 8).

## Ziel

Die Produktions-Chain von der Alt-Infrastruktur (autossh-Tunnel + Alt-Proxy
auf gpu25) auf die Gateway-Architektur heben: zweite Gateway-Instanz auf
Flint 2, eigener Key-Store und eigenes Secret, Pools und Tunnels, plus die
neue Produktions-Proxy-Instanz auf diphda — ohne Cutover und ohne
Umbenennung bestehender Ports.

## Festgelegte Entscheidungen (2026-12-20)

- **Zwei Gateway-Instanzen auf Flint 2:** Staging bleibt `10.77.0.2:9100`
  (Tunnel 18889); die Produktions-Instanz lauscht auf `10.77.0.2:8888` über
  den bestehenden, derzeit toten wireproxy-Tunnel `18888 → 10.77.0.2:8888`
  (keine Netzwerkänderung, Regel 5 ohne Freigabe).
- **Secrets pro Instanz:** die Produktions-Instanz bekommt ein eigenes
  Secret; der Adapter prüft stattdessen jedes Secret in seiner
  Secret-Datei (additiver Code-Change, rückwärtskompatibel).
- **Pools:** Produktions-Pool `max_concurrent` 2, Stt-Pool 1;
  Staging-LLM-Pool von 2 auf 1 senken (Stt-Pool unverändert 1).
- **Asr-Route:** gated über `required_privilege: service.asr`,
  `max_body_bytes` 16 MiB; ohne Key 401 am Gateway.
- **Keys:** die alten Produktions-Keys (alle acht Digeste aus
  `~/ai-buddy/auth/keys.json` auf gpu25) bleiben gültig und kommen mit
  `service.llm` und `service.asr` in den Produktions-Key-Store.
- **Ports:** ursprüngliche Produktionsports bleiben: diphda:8888 als
  Produktionseintritt (erst beim Cutover, da bis dahin autossh bindet),
  gpu25 8889/5092/8890 unverändert, Adapter 8886 unverändert. Vor dem
  Cutover läuft die neue Proxy-Instanz auf dem temporären Port 8885.
- **Umfang:** 0.1.0-2 plus 0.1.0-3. Der Cutover samt autossh-Abbau bleibt
  Teil 0.1.0-6 (eigener Plan, eigene Freigabe); Flux und MCP bleiben
  zurückgestellt und werden dokumentiert.

## Tasks

### 1. Adapter akzeptiert Secret-Liste (Repo-Code)

- [ ] `adapter/inference_adapter.py`: `evaluate_trust` vergleicht das
  übergebene Gateway-Secret mit JEDEM Eintrag der Secret-Datei
  (konstanter Zeitvergleich pro Eintrag); Verhalten bei einem Eintrag
  bleibt unverändert.
- [ ] `adapter/test_inference_adapter.py`: Test mit zwei Secrets in der
  Datei (zweites gültig, erstes fremd) plus Regressionstest, dass ein
  unbekanntes Secret weiterhin abgelehnt wird.
- [ ] Adapter-Tests grün; Commit und Push ausschließlich nach develop.

### 2. Adapter-Rollout auf gpu25 (Wirkung nur Staging)

- [ ] Neues Secret-Wert-Paar für die Produktions-Instanz erzeugen und auf
  Flint 2 als `gateway-auth-prod.txt` ablegen (0600/640, nie ausgeben).
- [ ] Das Produktions-Secret als zweite Zeile an die Adapter-Secret-Datei
  auf gpu25 anhängen (0600).
- [ ] `adapter/inference_adapter.py` auf gpu25 ausrollen und die Adapter-
  User-Unit neu starten; Verifikation: Staging-Chat 200, `/asr/health` mit
  Key 200 und ohne Key 401.

### 3. Produktions-Gateway-Instanz auf Flint 2

- [ ] `/etc/ai-buddy-gateway/config-prod.json` anlegen: Listen
  `10.77.0.2:8888`; Route `/llm` → `http://10.78.0.10:8886`
  (`service.llm`, Pool `llm-prod`, `upstream_secret_file`
  `gateway-auth-prod.txt`); Route `/asr` → `http://10.78.0.10:5092`
  (`service.asr`, `max_body_bytes` 16777216, Pool `stt-prod`); Pools
  `llm-prod` mit `max_concurrent` 2 und `stt-prod` mit `max_concurrent` 1
  (übrige Felder gespiegelt zum Staging-Beispiel).
- [ ] `keys-prod.json` anlegen: Digeste aller acht alten
  Produktions-Keys, Privilegien `service.llm` und `service.asr`.
- [ ] Init-Skript `/etc/init.d/ai-buddy-gateway-prod` und Autostart-Eintrag
  gespiegelt zum Staging-Artefakt; Instanz starten.
- [ ] Verifikation über den bestehenden Tunnel (diphda `127.0.0.1:18888`):
  `/llm/v1/models` mit altem Produktions-Key 200, ohne Key 401;
  `/asr/health` mit Key 200, ohne Key 401; Key ohne `service.asr` 403.

### 4. Staging-Pool senken

- [ ] `llm-staging` in der Staging-Gateway-Config auf `max_concurrent` 1
  setzen; Staging-Gateway neu starten (Config hat kein Hot-Reload);
  Verifikation: Staging-Chat 200 und parallele Anfragen werden gequeueet.

### 5. Neue Produktions-Proxy-Instanz auf diphda (0.1.0-3)

- [ ] Verzeichnis `~/ai-buddy-prod/` (0700) anlegen: Site-Kopie von
  gpu25 `~/hyoai/out`, Produktions-Config (Audio aus, kein MCP-Server
  `images`, keine Bild-/Audio-Suggestions, Skin warm, Seed-Stand
  unverändert), Mic-Verzeichnis, Keys-Datei (0600, alte Produktions-Keys).
- [ ] Supervision nach dem Staging-Muster (Watchdog bzw. No-Hup mit Log-
  Verzeichnis); Start auf dem temporären Port 8885 mit
  `--llm-upstream 127.0.0.1:18888`.
- [ ] Verifikation: `/` 200 mit Seed-Skript und Mic-Tag; `/config.json`
  mit `modalities.audio: "off"`; `/llm/v1/models` mit altem Key 200 und
  ohne Key 401; `/asr/health` mit Key 200; `/mic/mic.js` 200;
  `/img/*` 404 (Flux zurückgestellt); `/_status` mit Key 200.

### 6. Doku, Backlog und Cutover-Runbook

- [ ] Doku (`docs/deployment/`): Topologie-Tabelle mit allen Ports
  (8888 Flint-2-Prod-Gateway, 9100 Staging-Gateway, 18888/18889
  wireproxy-Tunnels, 8885 temporärer Proxy-Port, 8888 diphda-Produktionsein-
  tritt ab Cutover, 8886 Adapter, 8889/5092/8890 unverändert), Artefakt-
  Pfade und Rollback-Pfade je Baustein.
- [ ] Cutover-Runbook als Abschnitt: autossh `-R 0.0.0.0:8888` stoppen,
  Proxy-Instanz von 8885 auf 8888 umziehen, Verifikation, Rollback =
  Proxy stoppen und autossh mit `-R 0.0.0.0:8888` neu starten; Hinweis,
  dass ein Adapter-Neustart ab dem Cutover Produktion berührt und daher
  Freigabe braucht.
- [ ] Backlog `docs/backlog/staging-followups.md`: 0.1.0-2 und 0.1.0-3 als
  erledigt markieren, 0.1.0-6 als offen stehen lassen, Flux/MCP-Rückstellung
  dokumentieren.
- [ ] Commit und Push ausschließlich nach develop; deutscher Abschluss-
  bericht.

## Notes

- Die Alt-Chain (autossh-Tunnel + Alt-Proxy auf gpu25:8888) läuft bis zum
  Cutover unverändert weiter und ist der Rollback-Pfad; kein
  Produktionsdienst wird in diesem Plan neu gestartet.
- Der Adapter ist bis zum Cutover nur Staging-lastig; ein Adapter-Neustart
  in Task 2 wirkt daher nur auf Staging. Ab dem Cutover nutzen beide
  Gateways denselben Adapter, dann braucht jeder Neustart Freigabe.
- Beide Gateway-Instanzen teilen denselben Adapter und damit dieselbe
  Engine; Budget-Cache und Telemetrie sind geteilt, das ist beabsichtigt.
- Das Gateway hat kein Hot-Reload: Config-Änderungen brauchen einen Neustart
  nur der jeweiligen Instanz.
- Secrets und Keys werden nie in Outputs, Logs oder Berichte geschrieben;
  Backups mit vertraulichen Inhalten liegen hostlokal mit 0700/0600.
- Monitoring und aibuddy4.me bleiben bis zum Cutover unverändert.