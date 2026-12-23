# Teveration-CPU-Benchmark auf gpu25 (2026-12-23)

Messungen für IMG-01a/b: Teveration 1 (balanced, 2.79 GB) und Teveration 2
(full, 1.83 GB) auf gpu25, nur CPU-Inferenz, separates Benutzerverzeichnis
`~/teveration-eval`, API nur lokal. Hardware: Intel Xeon W-2245 @ 3.90 GHz,
10 Kerne (AVX-512 f/bw/cd/dq/vl/vnni vorhanden), 128 GB RAM. Alle Läufe mit
`nice -n 10`, 512 px, Seed 0, Engine-Archive 1.0.1 bzw. 2.0.0 (linux-x64-cpu),
Modelldateien mit exakter README-Bytegröße verifiziert.

## Generierungszeit und RAM (3 Bilder pro Lauf, Mittelwerte)

| Threads | T1 s/Bild | T2 s/Bild | T1 idle/peak RSS | T2 idle/peak RSS |
|--------:|----------:|----------:|-----------------:|-----------------:|
| 2       | 40.4      | 40.4      | 2.67/3.03 GB     | 1.90/2.26 GB     |
| 4       | 20.3      | 20.5      | 2.67/3.03 GB     | 1.90/2.26 GB     |
| 6       | 13.8      | 13.8      | 2.67/3.03 GB     | 1.90/2.26 GB     |
| 8       | 11.3      | 11.3      | 2.67/3.03 GB     | 1.90/2.26 GB     |

Ladezeit: T1 1.3 s, T2 0.9 s. idle = RSS nach dem Laden (1.6 s), peak =
Höchststand während der Generierung (0.4-s-Sampling des Engine-Prozesses).

## Stabilität (20 aufeinanderfolgende Requests, 8 Threads)

- T1: 11.0–14.9 s/Bild; die letzten sechs Bilder drifteten auf 13.1–14.9 s
  (ca. +25 % gegenüber dem Run-Start).
- T2: 11.0–11.7 s/Bild über alle 20 Bilder, keine Drift.
- Beide: 20 von 20 Bildern, keine Fehlerabbrüche.

## Einfluss auf den laufenden Gewell-Betrieb

Canary (direkter Loopback-Chat, max_tokens 4, je zwei Warm-Probes vor den
Messwerten): Basis 41.0/41.1/41.7 ms, unter 8-Thread-CPU-Last
44.0/40.4/40.4 ms, danach 41.9/41.5/41.6 ms. Der Einfluss bleibt innerhalb
der Rauschangrenze (max. +3 ms). Der Produktionsmonitor hatte während des
gesamten Benchmark-Fensters keinen fail-Sample.

## Bildqualität (sichtprobe, gleiche Prompts und Seeds)

Beide Modelle liefern bei 512 px brauchbare Bilder. T2 wirkt bei Szenen
(clairer Motivlichtführung, hellere Gesamtbilder), T1 bei Stillleben
sättigter; die Unterschiede sind moderat und konsistent mit den
veröffentlichten Scores (CLIP text 0.3223 T1 gegen 0.3206 T2; T2 näher am
Original in KL und Ähnlichkeit, HPSv2.1 leicht niedriger).

## API

`teveration serve` bindet standardmäßig nur `127.0.0.1:8188` (verifiziert
via `ss -ltn`), spricht die OpenAI-Images-API
(`POST /v1/images/generations`, `/v1/images/edits`) und den
AUTOMATIC1111-txt2img-Aufruf; ein lokaler Request lieferte 200 mit
`b64_json` in 11.4 s (8 Threads).

## Lizenz und Abhängigkeiten

Code Apache-2.0, Modelldateien CC BY 4.0, Credit und NOTICE Pflicht;
drittseitig Apache-2.0 (Jeveration, Qwen3.5-4B, TA-TiTok, CLIP) und
llama.cpp/PrismML-Fork (MIT). Die CPU-Archive brauchen nur Systembibliotheken
(libgomp, OpenSSL 3, libstdc++, libc); AVX-512-Kernel sind kompiliert und
werden zur Laufzeit gewählt (ggml-Dispatch).

## Ableitung für IMG-01c

- Teveration 2 ist auf dieser Hardware schneller nicht, aber mit 30 %
  weniger RAM, kleinerer Datei, flacher Stabilität und höherer Originaltreue
  der Vorzug zu geben.
- 6 Threads kosten 2.5 s je Bild gegenüber 8 Threads und lassen Reserve für
  den laufenden Betrieb; 8 Threads sind zum Ausliefern von Serien tragbar.
- Eine separate VM ist nicht notwendig: Last und RAM passen auf gpu25, der
  Einfluss auf Gewell ist nachgewiesen vernachlässigbar.
- Ergänzung statt Ablösung: FLUX.2 klein bleibt der Qualitätspfad von Asset
  Furnace (15.7 s, 3.3 GB für Light/512 px/8 Steps), Teveration der schnelle
  CPU-Pfad für Entwürfe und als Fallback.