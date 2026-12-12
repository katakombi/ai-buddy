<!-- pi-language: de -->
# Backlog: CPU-basiertes Notfall-LLM (dokumentiert, NICHT implementiert)

Status: reine Idee-Skizze aus Task 14b. **Keine Implementierung, keine
Abstraktion, keine Aktivierung** — diese Datei dokumentiert nur die Idee für
eine spätere, bedarfsgesteuerte Bewertung.

## Idee

Ein CPU-basiertes, sehr kleines LLM als **Notfall-/Fallback-Inferenz-Backend**,
das nur eingeschaltet wird, wenn das reguläre GPU-Backend (Gewell auf gpu25)
ausfällt oder überlastet ist. Ziel: minimale Dienstfähigkeit statt komplettem
Ausfall — keine Parallel- oder Dauerbetriebs-Annahme.

## Mögliche Standorte

| Standort | Ressourcen | Anmerkungen |
|---|---|---|
| **Uberspace (diphda)** | 1.536 MiB Account-RAM, CPU-Quota von drei Kernen, glibc 2.17 | Sehr speicherarm; altes glibc kann moderne Vorab Packages ausschließen (eigene/statische Builds nötig). Python 3.7–3.14 als explizite Binaries verfügbar. |
| **Flint 2 (Router)** | Cortex-A53 (4 Kerne), 1 GiB RAM, cgroup v2 | Bereits laufende Dienste; cgroup v2 erlaubt saubere Ressourcen-Budgets. ARM64-Builds nötig. Weniger RAM als die GPU-Maschine, dafür immer erreichbar. |

## Kandidaten-Modelle

- **Gemma 3 270M** — sehr klein, für einfache Antworten/Bestätigungen.
- **Qwen3 0.6B** — etwas besser bei Anweisungen, weiterhin CPU-tauglich
  (quantisierte GGUF-Varianten, llama.cpp-Style-Serving).

Beide ließen sich mit einem schlanken llama.cpp-Server betreiben; die
bestehenden OpenAI-kompatiblen Endpunkte (Gateway-Route bzw. Adapter)
müssten dafür nur auf einen zweiten Upstream umleitbar sein.

## Spätere Aktivierung und Fallback-Routing (Konzept, nicht realisiert)

- **Bedarfsgesteuert:** Der Notfall-Backends wird nur aktiviert, wenn der
  Primär-Health-Check (Produktionsmonitor bzw. Gateway-Gesundheit) über einen
  Schwellwert ausfällt — kein Dauerlauf, kein Warm-Standby.
- **Fallback-Routing:** Zwei sinnvolle Varianten, später zu entscheiden:
  1. **Gateway-seitig:** zweite Route/Resource-Pool mit umgestelltem Upstream
     (manuell oder über Gateway-Config-Hot-Reload), oder
  2. **Adapter-seitig:** der Inferenzadapter erhält einen Fallback-Upstream und
     schaltet bei Upstream-Fehlern um (erfordert neue Adapter-Logik — bewusst
     **nicht** in Task 14b geschehen).
- **Ressourcen-Schutz:** cgroup-Limits (Flint 2) bzw. Account-Quota (Uberspace)
  erzwingen die Obergrenze; das Notfall-LLM darf nie auf Kosten der übrigen
  Dienste gehen.

## Bewusst nicht in Task 14b

- Keine Implementierung, kein Prototyp, keine zusätzliche Abstraktion.
- Keine Aktivierung auf Uberspace oder Flint 2.
- Keine Änderungen an Firewall, Routing, Tunneln oder Gateway-Konfiguration.
- Keine Tests gegen die Notfall-Modelle.