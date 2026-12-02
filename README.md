<!-- pi-language: de -->
# ai-buddy

Eigener Chat-Assistent auf lokaler GPU: **Gemma 4 31B** (G32-Format) läuft auf
**gewell**, das Browser-Interface ist **HyoAI**, dazwischen ein selbstgeschriebener
Proxy, der beide verheiratet. Kein Cloud-Dienst, kein API-Key, alles auf einer
RTX 3090.

```
Browser ── :4118 ── hyoai-serve.py ──┬── statisch: HyoAI (Next.js-Export)
                                     └── /llm/* ── :8889 ── gewell (Gemma 4 31B G32, 24 GB)
```

Der Proxy ist nötig, weil gewell **kein CORS** kann: ohne gleiche Origin redet
eine statische UI nicht mit ihm. Er erledigt gleich noch vier Dinge, die sonst
kaputt wären (Ausgabe-Limit, KV-Nachverlegung, `/props`-Capabilities,
UI-Voreinstellungen) — Details in `gewell-setup/README.md`.

## Was hier liegt

| Ordner | Inhalt |
|---|---|
| `gewell-setup/` | Betrieb: Start-/Stopp-/Messskripte, `hyoai-serve.py` (der Proxy), Übersetzungswerkzeug für UI-Kataloge, `README.md` als ausführliche Betriebsdoku, `TODO.md` als Entstehungsgeschichte |
| `hyoai/` | unsere HyoAI-Seite: produktive `config.json`, der **deutsche UI-Katalog** (`messages/de.json`, 876 Schlüssel), der Quelltext-Patch dafür und der Übersetzungs-Cache |
| `handoff/` | Build- und Migrationsanleitung für eine neue Maschine (`HANDOFF.md`, `restore.sh`), echte Beispielausgaben (`samples/`) und die vollständige Fallstudie eines CUDA-Defekts (`upstream-issue/`) |

## Schnellstart

```bash
cd gewell-setup
./start-gewell.sh            # Modellserver, abgetrennt mit Neustartschleife
./start-hyoai.sh             # UI + Proxy auf :4118
xdg-open http://127.0.0.1:4118
./stop-hyoai.sh; ./stop-gewell.sh
```

Voraussetzungen und alle Stellschrauben: `gewell-setup/README.md`. Eine neue
Maschine (andere GPU-Karte, anderer Host) richtet sich nach
`handoff/HANDOFF.md` ein — dort stehen Build-Fallen, Modell-IDs, die
KV-Bedarfsformel und eine Verifikationscheckliste mit erwarteten Werten.

Pfade gehen auf diesem Rechner von `/home/<user>/…` aus; fast alles ist über
`GEWELL_*` und `HYOA_*` verschiebbar (`GEWELL_GPU`, `GEWELL_KV_GPU_MIB`,
`GEWELL_MODE`, `HYOA_PORT`, …).

## gemessene Werte (RTX 3090, 24 GB)

| | |
|---|---|
| Antworten (Einzelanfrage, MTP-Tiefe 5) | 48–54 Token/s |
| ohne spekulatives Decoding | 31–32 Token/s |
| Prefill kalter Text | ~1.100 Token/s bis ~20k, danach ~680 Token/s |
| Vorlaufzeit bei Prefix-Cache-Treffer | 0,014 s |
| Kontextlänge pro Anfrage (KV-Pool 3072 MiB) | 105.472 Token |
| Bildanfrage (283 Prompt-Token) | 0,8–1,7 s |
| GPU-Belegung gesamt | ~22,9 GiB |

## Deutsche Oberfläche

Der Katalog unter `hyoai/messages/de.json` wurde **von dem Modell selbst
übersetzt** (Gemma 4 31B über `gewell-setup/translate-catalog.py`), mit
Terminologieliste und harten Prüfungen: identische `{platzhalter}`, identische
ICU-Plurale, gleiche `#`-Zahl, kein leerer Wert. Was fehlschlug, bleibt
englisch statt kaputt. Der zugehörige Quelltext-Patch (5 Dateien, 7 Zeilen)
liegt in `hyoai/patches/german-locale.patch` und ist upstream als
[Pull Request #7](https://github.com/zenetys/hyoai/pull/7) gestellt. Neue
Schlüssel nach einem HyoAI-Update übersetzt das Werkzeug nach (Resume-Cache in
`hyoai/i18n/de-cache.json`).

## Bekannter Defekt (behoben, aber wissenswert)

Auf sm_86 (RTX 3090) starb MTP + nicht-gieriges Sampling mit
`guard batch MTP proposal: no kernel image is available`. Ursache war eine als
ODR-Verstoß doppelte Kernel-Definition, die ein Fatbin-Symbol ohne sm_86-Bild
erzeugte. Upstream behoben in `305b28ca`; die komplette Untersuchung (Fatbin-
Audits, Wiederholungsmatrix) liegt in `handoff/upstream-issue/`.

## Sicherheit

Die Web-Oberflaeche auf Port 8888 ist oeffentlich — bewusst, denn ohne Schluessel
kann, wer die Seite laden kann, das Modell nicht benutzen. Der Proxy verlangt fuer
jede `/llm`-Anfrage einen API-Key (`Authorization: Bearer abk_…` oder
`x-api-key:`), sonst `401`. gewell selbst bindet auf `127.0.0.1` und hat keine
eigene Authentifizierung, ist ohne den Proxy also nicht erreichbar.

Keys verwaltet `gewell-setup/buddy-keys.py`; der Store liegt in `auth/keys.json`
ausserhalb des Repos (Modus 0600, gitignoret, Vorlage `auth/keys.example.json`).
Der Key wird **nicht** mit der Seite ausgeliefert, sondern pro Geraet einmal in
HyoAI unter Einstellungen -> Modelle -> API key eingetragen und wandert von dort
mit. Ohne diese Eintraegung zeigt die UI 401 — das ist der beabsichtigte Zustand
fremder Besucher.

## Lizenz

Eigene Skripte und Konfiguration in diesem Repo: **MIT** (siehe `LICENSE`).
Modellgewichte stehen unter der Gemma-Lizenz, `gewell` und `HyoAI` haben ihre
eigenen Lizenzen und sind hier nicht enthalten — nur unsere Patches, Konfiguration
und Übersetzungen.

## Selbsttest

```bash
cd gewell-setup && ./smoke-test.py     # 20 Pruefungen, ~18 s, Exit-Code 0 wenn alles gruen ist
```

Der Test prueft beide Dienste, Streaming durch den Proxy, die beiden Injektionen
(Ausgabe-Limit und System-Prompt), `/llm/props` samt Abgleich der Kontextlaenge
mit den KV-Metriken, Reasoning-Stufen, Tool-Aufrufe, eine Bildanfrage und ein
langes Prefill.

## Anmerkungen

Pfade und Ports sind auf meinen Rechner zugeschnitten, aber ueber
`GEWELL_*` und `HYOA_*` verschiebbar. Ohne Modellgewichte und ohne die
Upstream-Projekte `gewell` und `HyoAI` laeuft nichts — Aufbauanleitung in
`handoff/HANDOFF.md`.
