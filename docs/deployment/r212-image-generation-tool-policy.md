<!-- pi-language: de -->
# R212 — Bildgenerierung auf PROD: Root Cause und Fix

<!--
Dieser Bericht dokumentiert die Untersuchung und Behebung der nicht
funktionierenden Bildgenerierung auf https://ai.kombrink.page (PROD).
Er ist secretfrei. Es wurde kein ComfyUI verwendet — die Bildgenerierung
läuft seit R209 über Teveration auf aibuddy (10.78.0.11:8188).
-->

## 0. Zusammenfassung

**Status: BEHOBEN (Fix live auf diphda, ohne Neustart).** Die Backend-Kette
(Gateway -> Teveration -> `/img/store`) war gesund; das Modell ruft das
Tool korrekt auf. Die Ursache lag in der HyoAI-JS-Injection auf diphda:
Das `generate_image`-Tool wurde nicht in `uiDefaults.tools.policies`
gesedet, sodass es der Frontend-Standard `defaultPolicy: "ask"` galt —
jede Bildgenerierung verlangte eine manuelle Freigabe im Browser. Der Fix
sedet `"image/generate_image": "allow"` (analog `clock/current_time`).

## 1. Symptom

Bildgenerierung in der PROD-WebUI (https://ai.kombrink.page) erschien nicht
zu funktionieren; der Verdacht richtete sich auf Tool-Calling bzw. die
JS-Injection von HyoAI auf diphda.

## 2. Untersuchung

### 2.1 Backend-Kette: gesund

- `teveration-serve` (aibuddy, User-Unit): active + enabled, lauscht auf
  `10.78.0.11:8188`, Modell `Teveration-2.gguf` geladen.
- Gateway-Route `/images` -> `http://10.78.0.11:8188`, `strip_prefix: true`,
  `response_header_timeout_seconds: 180`. Prod-Gateway aktiv.
- Das Gateway-Syslog enthielt nur **zwei** echte `/images`-Aufrufe
  (beide `principal: ui`, HTTP 200, 31,6 s / 33,7 s, ~1 MB) — beide
  vollständig durchgelaufen bis zu `POST /img/store` (HTTP 200, Dateien in
  `~/images/` auf diphda). Keine Fehler in der Kette.
- diphda `serve-staging.py` leitet `/images/*` an das Gateway weiter und
  stellt den IMG-02-Bildspeicher (`/img/store`, `/img/<id>.png`) bereit.

### 2.2 Modell-Tool-Calling: funktioniert

Direkter Adapter-Test vom Hub aus (gewell, `gemma-4-31b-g32`) mit der
echten `generate_image`-Tool-Definition: Antwort mit
`finish_reason: "tool_calls"` und einem korrekt formulierten
`generate_image`-Aufruf (Prompt zum roten Kreis). Das Modell ruft das
Tool zuverlässig auf.

### 2.3 Frontend: Tool-Flow und Policy

- Das Frontend-Plugin `image` bietet das Tool `generate_image` an
  (`/images/v1/images/generations` -> `/img/store` -> Markdown-Link).
- Policy-Auswertung: `policies[key] ?? defaultPolicy`; nur `"deny"` verbirgt
  das Tool, `"ask"` verlangt eine Freigabe im UI, `"allow"` führt sofort aus.
- Der Frontend-Default ist `tools.defaultPolicy: "ask"`.
- `~/ai-buddy-prod/hyoai-config.json` seedete in
  `uiDefaults.tools.policies` nur `"clock/current_time": "allow"` — das
  Bild-Tool fehlte. Die Injection (`inject_defaults` in
  `serve-staging.py`) setzt die Policies nur für Browser, die sie nicht
  selbst verändert haben.

## 3. Root Cause

Das `generate_image`-Tool war in der JS-Injection nicht auf `"allow"`
gesetzt. Dadurch galt der Default `"ask"`: Jede Bildgenerierung erforderte
eine manuelle Freigabe im Browser. In der Praxis wurde das Tool fast nie
erfolgreich aufgerufen (nur 2 `/images`-Aufrufe in der gesamten Log-
Historie) — der Nutzer erlebte das als „Bildgenerierung funktioniert
nicht" / „Tool-Calling funktioniert nicht richtig". LLM-, ASR- und
Teveration-Backend waren fehlerfrei.

## 4. Fix

`~/ai-buddy-prod/hyoai-config.json` auf diphda:

```json
"uiDefaults": {
  "tools": {
    "policies": {
      "clock/current_time": "allow",
      "image/generate_image": "allow"
    }
  }
}
```

- Backup vorher: `hyoai-config.json.pre-r212-20270101-015532`.
- Kein Neustart nötig: `serve-staging.py` liest die Config bei mtime-
  Änderung neu (`ui_defaults()`-Cache). Verifiziert: Die servierte Seite
  enthält jetzt den Injection-Eintrag `image/generate_image`.
- Keine Änderung an LLM-/ASR-Konfiguration, keinem Gateway, keiner
  Inferenz-Unit. Staging (ai-dev) wurde nicht geändert.

## 5. Testergebnisse

| Prüfung | Ergebnis |
| --- | --- |
| Injection serviert `image/generate_image` | PASS (curl 127.0.0.1:8888) |
| Modell-Tool-Call (`generate_image`) | PASS (finish_reason tool_calls) |
| `/images` -> Teveration (2 echte UI-Aufrufe) | PASS (200, 31–34 s) |
| `/img/store` + Datei in `~/images/` | PASS (200) |
| Alle 6 User-Units aibuddy active | PASS |
| LLM `/v1/models` (Hub, autorisiert) | PASS (200) |
| ASR `/health` | PASS (healthy, parakeet-primeline-de geladen) |

## 6. Verbleibende Einschränkungen

- Das Frontend-Tool gibt den `/img/<id>.png`-Link sofort zurück, während
  die Hintergrund-Generierung ~31 s dauert (Teveration, 4 Threads, niedrige
  Priorität). Das gerenderte Bild zeigt bis zum Ablaufen der Generierung
  einen 404; nach einem Reload ist es sichtbar. Ein sauberer Fix erfordert
  einen HyoAI-Frontend-Rebuild (Tool wartet auf den Store) — nicht in
  diesem Schritt umgesetzt.
- Die Staging-Config (`~/ai-buddy-staging/hyoai-config.json`) hat dieselbe
  Lücke; für ai-dev analog zu ergänzen, falls dort Bilder genutzt werden.
- Browser, die eine Policy für `image/generate_image` manuell gesetzt
  haben, behalten ihre Wahl (`enforce: false`).
