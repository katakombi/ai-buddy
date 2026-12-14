# Config-Management und Config-Deployment (Task 15d.6)

Dieses Dokument beschreibt die konsolidierte Verwaltung der HyoAI-Frontend-
Konfiguration für AI-Buddy: eine einzige verbindliche Quelle, kleine
Umgebungs-Overrides und ein schlankes Deployment, das keinen
neuen Next.js-Build und keinen Dienstneustart erfordert.

## 1. Verbindliche Konfigurationsquelle

**`config/config.json`** ist die einzige manuell gepflegte Basiskonfiguration
(Single Source of Truth). Sie enthält App-Name, Modellliste, MCP-Server,
Vorschläge, UI-Defaults und den globalen Systemprompt.

Alle weiteren Konfigurationsstellen leiten sich von dieser Basis ab oder sind
reine Deploy-Artefakte. Es gibt keine zweite manuell gepflegte Vollkonfiguration
mehr — die frühere Staging-Volldatei `staging/hyoai-config.json` wurde entfernt
und durch Overrides plus Generierung ersetzt (Task 15d.6).

> Hinweis: `frontend/public/config.example.json` ist ein generisches
> Upstream-Template der HyoAI-Origin (App-Name „HYOAI", Platzhalter-`apiKey`-
> Felder) und **keine** AI-Buddy-Konfiguration. Es wird bewusst nicht
> konsolidiert und dient nur als Vorlage.

## 2. Generierte Dateien und ihr Lebenszyklus

| Datei | Charakter | In Git? | Lebenszyklus |
|---|---|---|---|
| `config/config.json` | Basis, manuell gepflegt | ja | verbindliche Quelle |
| `config/staging.overrides.json` | Override, manuell gepflegt, klein | ja | Abweichungen für Staging |
| effektive Konfiguration | zur Deploymentzeit erzeugt | nein | wird pro Zielumgebung generiert |
| `~/hyoai/public/config.json` (gpu25) | Deploy-Artefakt (Produktion) | nein | wird per Deployment gesetzt |
| `~/ai-buddy-staging/hyoai-config.json` (diphda) | Deploy-Artefakt (Staging) | nein | wird per Deployment gesetzt |

Die effektive Konfiguration ist ein **Deployment-Artefakt**, das im Repo nicht
versioniert wird. `out/config.json` existiert bewusst nicht: Der Next.js-Build
erzeugt keine `config.json` (siehe Abschnitt 4), und `/config.json` wird zur
Laufzeit vom Server aus der Deploy-Datei ausgeliefert.

## 3. Umgebungsspezifische Overrides

Umgebungsspezifische Abweichungen liegen in kleinen, expliziten
Override-Dateien `config/<env>.overrides.json` (derzeit nur
`config/staging.overrides.json`; Produktion nutzt die Basis unverändert).

Merge-Regeln (deterministisch, keine Mehrdeutigkeit):

- **Verschachtelte Objekte** werden rekursiv zusammengeführt (Deep Merge).
- **Listen und Skalarwerte** werden vollständig ersetzt (kein Listen-Merge).
- Der Sonder-Key **`_remove`** ist eine Liste von Pfaden (dot-separiert), die
  nach dem Merge aus der Ergebnis-Konfiguration entfernt werden. Ein nicht
  existierender Pfad ist wirkungsfrei (No-op).

Beispiel `config/staging.overrides.json`: Staging hat keinen Bildgenerierungs-
MCP-Server (daher `_remove: ["mcp"]`), reduzierte Vorschlagslisten und
`uiDefaults.sampling.maxTokens: -1`. Basis-Werte wie `systemPrompt`,
`seedVersion`, `enforce` und die Modellliste bleiben unverändert erhalten.

Die Generierung erfolgt über `scripts/config-deploy.py` (Python-Standard-
bibliothek, keine neuen Abhängigkeiten, keine neue Konfigurationsengine).

## 4. Konfigurationsfluss beim Build

`config.json` ist eine **Laufzeit-Konfiguration, kein Build-Input**:

- Der Next.js-Build (`npm run build` → statischer Export nach `out/`) bettet
  `config.json` **nicht** ein. `frontend/public/` enthält nur die Vorlage
  `config.example.json`; ein echtes `public/config.json` existiert im Repo
  nicht, daher erzeugt der Build auch kein `out/config.json`.
- Das Frontend holt `/config.json` zur Laufzeit (Modellliste, `baseUrl`,
  Vorschläge, MCP-Server).
- Der Server (`proxy/hyoai-serve.py` in Produktion, `staging/serve-staging.py`
  in Staging) liest `systemPrompt`, `uiDefaults` und `seedVersion` aus der
  Konfigurationsdatei und seedet sie bei jeder Seitenanfrage in das HTML
  (Inline-Skript, das `localStorage` schreibt).

Folge: **Ein Config-Update erfordert niemals einen neuen Next.js-Build.**

## 5. Konfigurationsfluss beim Deployment

`scripts/config-deploy.py` deckt beide Umgebungen ab und wendet die Sicherheits-
anforderungen von Task 15d.6 an:

1. **Generieren + validieren lokal** — bei ungültigem JSON oder fehlgeschlagener
   Validierung wird **vor** jedem Fernschreiben abgebrochen (die Zieldatei
   bleibt unangetastet).
2. **Explizite Zielumgebung** — `--env staging|production`; ungültige Umgebungen
   werden abgelehnt.
3. **Backup** der bisherigen Zieldatei (`<pfad>.bak-<zeitstempel>`, Dateirechte
   bleiben via `cp -p` erhalten).
4. **Atomarer Austausch** — Upload in eine temporäre Datei im selben Verzeichnis
   (gleiche Dateisystem), `chmod --reference` übernimmt die bisherige Dateirechte,
   `mv` tauscht atomar.
5. **Kein Neustart** — Gateway, Adapter, Gewell und Webserver bleiben laufen;
   die Server lesen die Konfiguration über einen mtime-Cache bei der nächsten
   Anfrage erneut ein.
6. **Keine anderen Frontend-Artefakte** — es wird ausschließlich die
   Konfigurationsdatei geschrieben.
7. **Keine automatische Produktionsausrollung** — ein Production-Deployment
   verlangt zusätzlich `--yes`.

Ziele (nur nicht-geheim; per `--ssh`/`--remote-path` übersteuerbar):

| Umgebung | Ziel | Pfad (relativ zum Home) |
|---|---|---|
| staging | `kombrink@diphda.uberspace.de` | `ai-buddy-staging/hyoai-config.json` |
| production | `holu@192.168.0.37` | `hyoai/public/config.json` |

Das vorhandene `scripts/sync-to-gpu25.sh --with-live-config` bleibt für
breitere Repo-Synchronisierungen bestehen; `config-deploy.py` ist der
schlanke, validierte Weg für ausschließlich die Konfiguration.

## 6. Verhalten bei bestehenden Browser-Konfigurationen

- **Ladezeitpunkt:** `/config.json` wird bei jedem Seitenaufruf frisch geladen.
  Beide Server senden `Cache-Control: no-store`, ein Service Worker existiert
  nicht — es gibt also kein Config-Caching im Browser.
- **LocalStorage-Schlüssel:** `lc:settings` (skin, lang, theme, systemPrompt,
  `tools.policies`, Sampling), dazu Marker `lc:buddy-version`,
  `lc:buddy-prompt`, `lc:buddy-tools`, `lc:buddy-settings` sowie `lc:skin`,
  `lc:locale`, `theme`.
- **Normaler Reload:** Änderungen an Modellliste, `baseUrl`, Vorschlägen und
  MCP-Server wirken sofort (no-store, erneuter Fetch). `systemPrompt` und
  `uiDefaults` werden per Seed-Skript eingespiert.
- **Existierende Nutzerkonfiguration:** Mit `uiDefaults.enforce: false` bleiben
  vom Nutzer gewählte Werte erhalten — Server-Defaults werden nur gesetzt, wenn
  der Browser den Wert noch nicht hat. Manuell angepasste Prompts/Settings
  bleiben (erkannte Marker `manual` bzw. abweichender Wert) erhalten.
- **`seedVersion`-Bump:** Eine neue `seedVersion` löst `FORCE` aus und
  überschreibt `enforce: false` **einmalig**: alle relevanten Defaults
  (skin, lang, theme, Prompt-Seed, Tool-Policies, Sampling) werden erneut
  eingespielt, danach wird `lc:buddy-version` aktualisiert, sodass der
  Zwangs-Seed nur einmal pro Bump greift. **Chatverläufe bleiben unberührt** —
  es werden ausschließlich Einstellungs-Defaults neu geschrieben, nie Historien
  gelöscht.
- **Neue Benutzer/Chats:** Nutzen unmittelbar die aktuelle Konfiguration;
  bestehende, individuell angepasste Browser folgen nur den nicht manuell
  gesperrten Werten (bzw. einem `seedVersion`-Bump).

## 7. Konfiguration aktualisieren (konkrete Befehle)

Das Skript findet den Repo-Pfad selbst und kann aus jedem Verzeichnis gestartet
werden (Python-Standardbibliothek, keine Abhängigkeiten):

```bash
# Effektive Konfiguration lokal erzeugen und ansehen (ohne Deployment)
python3 scripts/config-deploy.py generate --env staging
python3 scripts/config-deploy.py generate --env production --out /tmp/prod.json

# Nur validieren (Basis + Override), nichts wird ausgeliefert
python3 scripts/config-deploy.py validate --env staging

# Nach Staging ausrollen (Backup + atomarer Tausch, kein Neustart)
python3 scripts/config-deploy.py deploy --env staging

# Produktion — nur mit ausdrücklicher Bestätigung (nie automatisch)
python3 scripts/config-deploy.py deploy --env production --yes
```

Ablauf vor jedem Deployment: Änderung an `config/config.json` (Basis) oder
`config/<env>.overrides.json` vornehmen, dann `validate`, dann `deploy`.

## 8. Rollback (konkrete Befehle)

```bash
# Stellt die neueste Sicherung der Zieldatei wieder her
python3 scripts/config-deploy.py rollback --env staging
python3 scripts/config-deploy.py rollback --env production
```

Das Rollback wählt die neueste `<pfad>.bak-<zeitstempel>`-Datei auf dem Ziel
und spielt sie atomar ein. Backups werden nicht automatisch gelöscht; bei
Bedarf ältere Stände manuell prüfen oder entfernen.

## 9. Tests

`scripts/test_config_deploy.py` (22 Tests, isoliert, mit Mocks für Fernaufrufe)
deckt ab: Generierung für beide Umgebungen, semantische Übereinstimmung mit der
ausgelieferten Staging-Konfiguration (Fixtur
`scripts/test_fixtures/staging-effective-expected.json`), Reproduzierbarkeit,
Unversehrtheit der Basis, Override-Wirkung, Ablehnung ungültiger JSON-Dateien
und ungültiger Umgebungen, Validierungsfehler (fehlender App-Name, leere
Modellliste, falscher `defaultModel`, Secret-Feld mit Wert) sowie die
Deployment-Sicherheitsgates (kein Fernschreiben bei Validierungsfehler,
Produktion erfordert `--yes`) und das Rollback-Verhalten.