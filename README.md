# AIBuddy

Zentralisierte Quelle aller AIBuddy-Komponenten: ein Web-Chat mit lokaler KI
(Gemma 4 31B auf gewell), Browser-Interface HyoAI, ein Go-Gateway als
einzige Autorisierungs- und Admission-Schicht, ein Inferenz-Adapter als
Brücke zur Engine — plus Parakeet-Spracherkennung (ASR) für Sprach-Eingabe.

Release-Charakter: **private Launch mit bestehenden API-Keys**, keine
öffentliche Selbstregistrierung. Dieses Repo hält **nur Quelltexte, Configs
und Doku** — keine Modelle, keine Build-Artefakte, keine Secrets.

## Architektur (Produktion, Stand Release 0.1.0)

```
Browser ── https://ai.kombrink.page ──► Uberspace-Web-Layer ──► diphda:8888
                                                                 (Produktions-Proxy)
Browser ── https://ai-dev.kombrink.page ─► Uberspace-Web-Layer ─► diphda:8887
                                                                 (Staging-Proxy)
diphda ── wireproxy-Tunnel 18888 ──► Flint 2 Gateway Produktion :8888 (10.77.0.2)
diphda ── wireproxy-Tunnel 18889 ──► Flint 2 Gateway Staging    :9100 (10.77.0.2)
Gateway ── /llm ──► gpu25 Inferenz-Adapter :8886 ──► gewell :8889 (Gemma-4 31B G32)
Gateway ── /asr ──► gpu25 Parakeet :5092 (CPU int8)
```

Beide Proxies auf diphda sind Instanzen desselben Serverskripts
(`staging/serve-staging.py`): sie liefern den statischen Frontend-Build aus,
injizieren Seed- und Mic-Skripte, lesen `hyoai-config.json` pro Request und
leiten `/llm/*` und `/asr/*` an das jeweils eigene Gateway weiter. Das
Gateway ist die einzige Autorisierungsinstanz (API-Keys, Privilegien,
Ressourcenpools); der Adapter auf gpu25 liefert `/props`, wendet das
KV-Budget an und vertraut nur dem Gateway-Secret.

Die alte Kette — Python-Monolith `proxy/hyoai-serve.py` auf gpu25 plus
`autossh -R 8888`-Tunnel nach diphda — ist **abgelöst**: der Tunnel ist
deaktiviert, der Monolith läuft ungenutzt auf gpu25 als Rollback-Pfad weiter
(Freigabe für die endgültige Stilllegung offen, siehe
`docs/deployment/release-0.1.0-gateway-topology.md`).

## Komponenten und Verantwortlichkeiten

| Komponente | Ort | Aufgabe |
|---|---|---|
| `frontend/` | Repo + diphda `~/ai-buddy-prod/hyoai` bzw. `~/ai-buddy-staging/hyoai` | HyoAI-Oberfläche (Subtree von `zenetys/hyoai`, v1.10.1) plus AI-Buddy-Overlays |
| `staging/serve-staging.py` | diphda (beide Instanzen) | Statische Auslieferung, Config-Auslieferung, Seed/Mic-Injektion, Forwarding an das Gateway |
| `gateway/` | Flint 2 (zwei Instanzen) | AuthN/AuthZ, Routing, Ressourcenpools, Body-Limits, Gateway-Secret-Vertrauen |
| `adapter/inference_adapter.py` | gpu25 `:8886` | `/props`, KV-Budget-Cap, Gewell-Fowarding, Gateway-Vertrauen |
| `engine/` (gewell) | gpu25 `:8889` | Inferenz-Engine (C++/CUDA), Prefix-Cache |
| `asr/` (Parakeet) | gpu25 `:5092` | Spracherkennung (ONNX int8, CPU) |
| `strata` | gpu25 `:8890` | VRAM-Orchestrierung für die zurückgestellte Bildgenerierung (jetzt idle) |
| `monitoring/` | diphda | Produktions- und Staging-Monitor (Beobachtung only) |
| `scripts/config-deploy.py` | Repo/diphda | Validiertes Config-Generate/Deploy/Rollback |
| `proxy/` | gpu25 (legacy) | Python-Monolith der alten Kette; historische Doku, keine aktuelle Rolle |

## Topologie: Produktion und Staging

| | Produktion | Staging |
|---|---|---|
| öffentliche URL | `https://ai.kombrink.page` | `https://ai-dev.kombrink.page` |
| Proxy auf diphda | Port 8888, `~/ai-buddy-prod/` | Port 8887, `~/ai-buddy-staging/` |
| wireproxy-Tunnel | `127.0.0.1:18888 → 10.77.0.2:8888` | `127.0.0.1:18889 → 10.77.0.2:9100` |
| Gateway-Instanz | `config-prod.json`, Key-Store `keys-prod.json`, Secret `gateway-auth-prod.txt` | `config.json`, Key-Store `keys-staging.json`, Secret `gateway-auth.txt` |
| Pools | `llm-prod` max_concurrent 2, `stt-prod` 1 | `llm-staging` 1, `stt-staging` 1 |
| Adapter / Engine / ASR | gemeinsam: gpu25 Adapter `:8886`, gewell `:8889`, Parakeet `:5092` | dieselben Instanzen |
| Supervision | Cron-Watchdog `~/ai-buddy-prod/watchdog.sh` | Cron-Watchdog `~/ai-buddy-staging/watchdog.sh` |

Die Überprovisionierung ist bewusst: zwei Admissions in Produktion und eine
in Staging bei zwei parallelen Gewell-Slots; wartende Requests sind
akzeptabel, Kapazitätsablehnungen (429/503) bei erschöpfter Kapazität
dokumentiert. Details und Runbooks: `docs/deployment/release-0.1.0-gateway-topology.md`.

## HyoAI-Version, Build und Deployment

Aktuelle Upstream-Version: **v1.10.1** (Subtree-Squash `09f71b7`, Merge
`cc37668`). AI-Buddy-Overlays laufen als Patch-Dateien in
`config/patches/` (Titel, deutscher Locale, Auto-Scroll, Logo-Backport);
der komplette, nachvollziehbare Build-Weg steht in
`docs/design/website.md` («Reproduzierbarer HyoAI-Build»): Subtree-Pull,
Patch-Reihenfolge mit `git apply --check`, `npm test && npm run build`,
Deploy per tar-Pipe nach diphda ohne Service-Neustarts.

Reproduzierbarkeit: der Build ist ab demselben Commit deterministisch;
allein der von Next.js zufällig generierte Build-Id-String in `index.html`
unterscheidet sich zwischen Builds — die content-addressed Chunk-Hashes sind
identisch (verifiziert 2026-12-20 gegen den Produktions-Build).

## Config-Management

`config/config.json` ist die einzige manuell gepflegte Basis; Umgebung-
Abweichungen liegen in `config/<env>.overrides.json`. `scripts/config-deploy.py`
generiert, validiert und deployed die effektive Konfiguration atomar mit
Backup und Rollback; Produktions-Deploy und -Rollback verlangen `--yes`.
Ziele: Produktion `diphda:~/ai-buddy-prod/hyoai-config.json`, Staging
`diphda:~/ai-buddy-staging/hyoai-config.json`. Details und die
Konsolidierungsregeln: `docs/deployment/config-management.md`.

## Key-Verwaltung

- **Gateway ist die einzige Authz-Stelle:** Key-Stores pro Instanz
  (`keys-prod.json`, `keys-staging.json`, nur SHA-256-Digeste) auf Flint 2;
  die acht alten Produktions-Keys bleiben gültig (keine Rotation), Profil
  `llm-user` trägt `service.llm`, `tool.time`, `service.asr`.
- Kanonische Plaintext-Liste: `~/ai-buddy/auth/keys.json` auf gpu25 (0600).
- Der Monitor-Key `monitor` dient den authentifizierten Monitoring-Checks.
- Der Proxy-Key-Store (`keys.json` je Instanz, 0600) gate nur die
  Proxy-eigenen Pfade (z. B. `/_status`); die Browser-Keys sind Gateway-Keys.
- `mic.js` findet den Key im Config-Draft (`lc:config`) oder in anderen
  `lc:*`-Werten; ohne Key zeigt der Mic-Button einen Hinweis statt zu scheitern.

## Monitoring

Der Produktionsmonitor (`monitoring/prod-monitor.py`, diphda) prüft ohne
Inferenz-Last: öffentliche WebUI, HTTPS-Erreichbarkeit, authentifizierten
LLM-Modell-Endpunkt, das Gate ohne Key (401) und den authentifizierten
ASR-Health-Endpunkt; jedes Sample-Event trägt zusätzlich `log_stats`
(request count, 4xx/5xx) aus dem Proxy-Serverlog. Supervision über
Cron-Watchdogs. Queue-Wartezeit, Prefill/Decode, Cache-Hit-Rate und
Engine-Uptime sind von diphda aus nicht erreichbar und liegen als
Langzeitaggregation im Backlog (`docs/backlog/staging-followups.md` 8.5).
Details: `monitoring/README.md`.

## Backup und Rollback

Backups je Host mit restriktiven Rechten (0700/0600), niemals in Git;
Restore-Schritte dokumentiert in `docs/deployment/backup-restore.md`.
Rollback-Pfade: alte Kette per `autossh-tunnel` enable+start und
`hyoai-proxy.service` (gpu25); neue Kette per Watchdog-Neustart und
Config-Rollback (`config-deploy.py rollback`). Der Cutover-Runbook und die
Komponenten-Rollbacks stehen in
`docs/deployment/release-0.1.0-gateway-topology.md`.

## Gemeinsame Backend-Abhängigkeiten

gewell (`305b28c`), Parakeet, Strata und der Inferenz-Adapter werden von
Produktion und Staging **geteilt**: ein Adapter-Neustart oder eine
Konfigänderung an diesen Diensten wirkt sich auch auf die Produktion aus und
braucht Abstimmung. Die beiden Gateway-Instanzen sind dagegen instanzbezogen
getrennt (eigene Configs, Key-Stores, Secrets, Pools); Änderungen an einem
Gateway betreffen nur dieses.

## Bekannte Einschränkungen

- Keine Langzeitaggregation der Inferenz-Metriken (Backlog 8.5), keine
  öffentliche Statistikseite.
- Bildgenerierung und MCP sind für diesen Release zurückgestellt (Config
  trägt keinen `mcp`-Server; Reaktivierung nur per expliziter Basis-Änderung).
- Audio-Anhänge im Chat sind deaktiviert (`modalities.audio: off`); die
  Mikrofon-Eingabe (Push-to-Talk/Diktat) bleibt aktiv.
- Ein Adapter-Instanz dient beiden Gateways; kein Hot Reload der
  Gateway-Config (nur des Key-Stores, alle 5 s).
- Die Alt-Infrastruktur (Monolith, autossh) läuft bis zur freigegebenen
  Deprecation als Rollback mit.

## Sprach-Eingabe (Mic-Button)

Der Mic-Button kommt aus `proxy/mic/mic.js` (Vanilla JS) und wird von beiden
Proxies zur Laufzeit ins servierte HTML injiziert (`/mic/mic.js`,
Strings `strings.de.json`). Klick startet/stoppt die Aufnahme, Gedrückthalten
(<400 ms Schwelle) ist Push-to-Talk mit Auto-Send; Esc bricht ab, Auto-Stop
nach 60 s. Die Transkription läuft über `/asr/v1/audio/transcriptions`:
Proxy → Gateway-Route `/asr` (Privileg `service.asr`, Body-Limit 16 MiB) →
Parakeet. Ohne Key zeigt der Button einen Hinweis; `getUserMedia` verlangt
einen Secure Context (`https://ai.kombrink.page`). Der Parakeet-Service läuft
auf gpu25 als systemd-User-Unit `parakeet.service` (siehe
`docs/deployment/production-baseline.md` und `asr/README.md`).

## gpu25-Dienste

User-S systemd-Units (Linger=yes): `gewell.service` (Engine),
`parakeet.service` (ASR), `ai-buddy-adapter.service` (Adapter),
`qwen4-35b.service` (LLM-Server Port 8890; `strata.service` seit 2026-12-20
für den Boot deaktiviert), `hyoai-proxy.service` (legacy
Monolith, Rollback-Pfad) und `autossh-tunnel.service` (deaktiviert).
Templates: `scripts/*.service`, `adapter/deploy/`,
`gateway/deploy/openwrt/`. Die Boot-Persistenz-Lehre aus dem
`apt autoremove`-Incident vom 2026-12-10/12 (venvs auf Python 3.14) steht in
`docs/deployment/production-baseline.md` (historischer Abschnitt).

## Historische Dokumentation

- `proxy/README.md`, `proxy/TODO.md`, `docs/gateway/proxy-inventory.md`:
  die alte Python-Monolith-Kette (Proxy-Routen, Flags, Inventory) —
  beschreibt die legacy Kette, nicht die aktuelle Produktionsarchitektur.
- `docs/deployment/production-baseline.md`: die Baseline vom 2026-12-12
  (Tag `prod-baseline-20261212`) ist als historisch markiert; die aktuelle
  Baseline steht dort vorne.
- `docs/handoff/`: Machine-Migration, Samples, CUDA-Defekt-Fallstudie.
- Bildgenerierung/Flux: zurückgestellt; Konzept und Messwerte stehen im
  Backlog und in `docs/deployment/production-baseline.md` (historisch).