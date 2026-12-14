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
   bleibt unangetastet). Die Validierung ist umgebungsaware (R86): absolute
   Modell- und Service-Endpunkte müssen den Host der Zielumgebung tragen
   (exakter Hostname-Vergleich, keine Substring-Prüfung); relative Endpunkte
   wie `/llm` und `/mcp` sind same-origin und damit umgebungsneutral.
2. **Explizite Zielumgebung** — `--env staging|production`; ungültige Umgebungen
   werden abgelehnt.
3. **Backup** der bisherigen Zieldatei (`<pfad>.bak-<zeitstempel>-<Suffix>`,
   Dateirechte bleiben via `cp -p` erhalten); das Backup muss vor jedem Tausch
   erfolgreich abgeschlossen sein (R87). Der Suffix stellt die Eindeutigkeit bei
   schnellen aufeinanderfolgenden Deployments sicher (R90).
4. **Atomarer Austausch** — Upload in eine temporäre Datei im selben Verzeichnis
   (gleiche Dateisystem); `chmod --reference` übernimmt die bisherige
   Dateirechte und ist zwingende Voraussetzung für den Tausch — bei jedem
   Fehler bleibt die Zieldatei unverändert und die temporäre Datei wird
   entfernt (R87). Die Zieldatei muss vorher existieren: ein fehlendes Ziel
   ist ein kontrollierter Abbruch, kein blindes Anlegen (R87).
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
`validate` prüft dabei auch die Endpunkte gegen die Zielumgebung (R86).

## 8. Rollback (konkrete Befehle)

```bash
# Stellt die neueste gültige Sicherung der Zieldatei wieder her
python3 scripts/config-deploy.py rollback --env staging

# Produktion — ebenfalls nur mit ausdrücklicher Bestätigung (R90)
python3 scripts/config-deploy.py rollback --env production --yes
```

Auswahl und Wiederherstellung (R90):

- Die Sicherungsauswahl erfolgt anhand des im Namen eingebetteten
  **Erstellungszeitstempels**, nie anhand der Datei-mtime (`cp -p` erhält den
  mtime der Originaldatei und wäre damit irreführend). Bestehende Backups im
  historischen Format `<pfad>.bak-<zeitstempel>` bleiben auswählbar.
- Kandidaten werden vor der Wiederherstellung **validiert** (strikt parsebares
  JSON-Objekt mit App-Name und Modellliste); temporäre (`*.new-*`, `*.tmp-*`)
  und unvollständige Backups werden nicht ausgewählt.
- Die aktuelle Konfiguration wird vor dem Rollback als eigenes Backup
  gesichert, sodass sie nie unwiederbringlich verloren geht.
- Die Wiederherstellung ist atomar (temporäre Datei + `mv`); die Dateirechte
  bleiben via `cp -p` erhalten.
- Backups werden nicht automatisch gelöscht; bei Bedarf ältere Stände manuell
  prüfen oder entfernen.

## 9. Tests

`scripts/test_config_deploy.py` (**71 Tests**, isoliert) deckt ab:
Generierung für beide Umgebungen, semantische Übereinstimmung mit der
ausgelieferten Staging-Konfiguration (Fixtur
`scripts/test_fixtures/staging-effective-expected.json`), Reproduzierbarkeit,
Unversehrtheit der Basis, Override-Wirkung, Ablehnung ungültiger JSON-Dateien
und ungültiger Umgebungen, Validierungsfehler (fehlender App-Name, leere
Modellliste, falscher `defaultModel`, Secret-Feld mit Wert) sowie die
Deployment-Sicherheitsgates (kein Fernschreiben bei Validierungsfehler,
Produktion erfordert `--yes`) und das Rollback-Verhalten.

Zusätzlich deckt die Suite die Härtung aus Task 15d.6a ab (R86–R90):
umgebungsaware Endpunktvalidierung (vertauschte und irreführende Hostnamen,
gemeinsam genutzte externe Endpunkte, Service-Endpunkte), striktes JSON
(doppelte Schlüssel, `NaN`/`Infinity`, nicht endliche Zahlen, Objekt-Checks,
`_remove`-Validierung), gequotete Fernpfad-Argumente (Leerzeichen,
Apostrophen, Metazeichen, führende Bindestriche) sowie Backup-Auswahl per
Zeitstempel, eindeutige Backup-Namen, Kandidaten-Validierung, Pre-Save und
atomares Rollback. Die Deploy-/Rollback-Tests laufen in einer isolierten
Sandbox mit echtem bash und einem Fake-SCP, sodass das tatsächliche
Fehlerverhalten von `cp`/`chmod`/`mv` geprüft wird — nicht nur generierte
Kommandostrings.

## 10. Härtung des Deployment-Werkzeugs (Task 15d.6a, R86–R90)

Das unabhängige Review nach Task 15d.6 ergab fünf Restbefunde am
Deployment-Werkzeug — alle gegen den Code verifiziert und behoben:

- **R86 — Umgebungsspezifische Endpunktvalidierung:** Die effektive
  Konfiguration wird gegen die explizit gewählte Zielumgebung validiert.
  Erlaubte Hosts leiten sich vom Deployment-Konzept ab: Staging
  `ai-dev.kombrink.page`, Produktion `ai.kombrink.page` — exakter
  Hostname-Vergleich, keine Substring-Prüfung (irreführende Host wie
  `ai.kombrink.page.evil.example` werden abgelehnt). Relative Endpunkte
  (`/llm`, `/mcp`) sind same-origin und umgebungsneutral; bewusst gemeinsam
  genutzte externe Endpunkte bleiben über `SHARED_ENDPOINT_HOSTS` erlaubt.
  Auch Service-Endpunkte (`mcp.servers[].url`) werden geprüft. Verteilte
  Endpunkte (z. B. der Produktions-Host in der Staging-Konfiguration) werden
  abgelehnt — die Validierung läuft vor jedem Fernschreibvorgang.
- **R87 — Garantierter Erhalt der Dateirechte:** `chmod --reference` muss vor
  dem atomaren Tausch erfolgreich sein (Fehlermeldungen werden nicht
  unterdrückt); bei jedem Fehler bleibt die Zieldatei unverändert und die
  temporäre Datei wird entfernt. Das Backup schließt vor dem Tausch ab. Ein
  fehlendes Ziel ist ein kontrollierter Abbruch (kein blindes Anlegen).
  Eigentümer und Gruppe ändern sich nicht (Upload und Tausch laufen als
  derselbe Remote-Benutzer).
- **R88 — Strikte JSON- und Override-Validierung:** Doppelte Objektschlüssel
  (auf allen Verschachtelungsebenen), `NaN`/`Infinity`/`-Infinity` und nicht
  endliche Zahlenwerte (z. B. `1e400`, das zu Infinity parst) werden
  abgelehnt; Basis- und Override-Datei müssen JSON-Objekte sein; `_remove`
  muss eine Liste nichtleerer, dot-separierter Pfad-Zeichenketten sein und ist
  nur an der dokumentierten Top-Level-Position erlaubt; nicht existierende
  Remove-Pfade bleiben ein dokumentierter No-op; `_remove`-Metadaten erscheinen
  nie in der effektiven Konfiguration; die JSON-Ausgabe nutzt
  `allow_nan=False`. Die Merge-Semantik (Objekte rekursiv, Arrays/Skalare
  vollständig ersetzen, Remove nach dem Merge) bleibt unverändert.
- **R89 — Sichere Remote-Pfadbehandlung:** Alle dynamischen Argumente in
  Remote-Shell-Kommandos werden mit `shlex.quote` gequotet. Remote-Pfade mit
  führendem Bindestrich (Options-Injection), `:` (SCP-Ambiguität) oder einem
  Newline werden ausdrücklich abgelehnt; Leerzeichen, Apostrophen und
  Shell-Metazeichen werden korrekt behandelt. Bestehende Standardpfade
  bleiben unverändert.
- **R90 — Zuverlässiger und abgesicherter Rollback:** Backups tragen den Namen
  `<pfad>.bak-<zeitstempel>-<Suffix>`; der Suffix verhindert Kollisionen bei
  schnellen aufeinanderfolgenden Deployments, das historische Format
  `<pfad>.bak-<zeitstempel>` bleibt auswählbar. Die Auswahl erfolgt anhand des
  im Namen eingebetteten Erstellungszeitstempels (nie per Datei-mtime, da
  `cp -p` den mtime der Originaldatei erhält). Kandidaten werden vor der
  Wiederherstellung validiert; die aktuelle Konfiguration wird vor dem Rollback
  als eigenes Backup gesichert; die Wiederherstellung ist atomar und erhält die
  Dateirechte. Der Produktions-Rollback erfordert wie das Produktions-Deployment
  ein explizites `--yes`.
