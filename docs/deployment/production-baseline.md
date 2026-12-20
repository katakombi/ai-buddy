<!-- pi-language: de -->
# Produktionsbaseline AI-Buddy

## Baseline 2026-12-20 (aktuell, Release 0.1.0)

Stand nach dem Cutover (Teil 0.1.0-6) am 2026-12-20; Methode: lesende
Inventur per SSH plus Abnahme-Matrix aus Task 0.1.0-FINAL (Abschnitt 7).
Die nachfolgenden Abschnitte beschreiben die **frühere** Architektur
(Python-Monolith plus autossh) und sind als historische Baseline
gekennzeichnet. Secrets bleiben hostlokal und erscheinen hier nie im Klartext.

| Komponente | Installierter Stand | Identifier |
|---|---|---|
| Frontend (Produktion) | `diphda:~/ai-buddy-prod/hyoai`, index md5 `d49f669ac3e8fb9d1a20b86653a17331` | Build aus develop (HyoAI v1.10.1 + vier Overlays) |
| Frontend (Staging) | `diphda:~/ai-buddy-staging/hyoai`, index md5 `370a1e68cbea609ae966dd90c37589cf` | gleicher Content-Stand; nur die Next.js-Build-Id unterscheidet sich (Chunk-Hashes identisch) |
| Config Produktion | `diphda:~/ai-buddy-prod/hyoai-config.json`, md5 `01fd936c42845a59c58ca762a6aaab06` | generiert aus `config/config.json` ohne Overrides |
| Config Staging | `diphda:~/ai-buddy-staging/hyoai-config.json`, md5 `d2b70b1240189795a2b9131c9cb6a9fb` | Basis plus `staging.overrides.json` |
| Gateway (beide Instanzen) | `/usr/bin/ai-buddy-gateway` (2026-12-12 18:41, 7143584 Bytes) | Code-Stand `140d548` (2026-12-12); Produktion `config-prod.json` auf 10.77.0.2:8888, Staging `config.json` auf 10.77.0.2:9100 |
| Inferenz-Adapter | `gpu25:~/ai-buddy-staging/app/inference_adapter.py`, Unit `ai-buddy-adapter.service` | Repo-Stand `0b620c5` (2026-12-20); lauscht 10.78.0.10:8886 |
| gewell | `gpu25:~/gewell-main`, Unit `gewell.service` | Commit `305b28c`, Port 8889 |
| Parakeet | Unit `parakeet.service`, Port 5092 | ONNX int8, Modell `parakeet-primeline-de` |
| Strata | llama-server auf Port 8890 | Träger `qwen4-35b.service` (active); `strata.service` für den Boot deaktiviert (Entscheid 2026-12-20, siehe Reboot-Simulation) |
| Proxies (diphda) | Produktion `:8888` (`~/ai-buddy-prod`), Staging `:8887` (`~/ai-buddy-staging`) | `staging/serve-staging.py`, Cron-Watchdogs |
| Alt-Kette | `hyoai-proxy.service` active (Rollback-Pfad), `autossh-tunnel` disabled/failed | gpu25 |
| Key-Stores | Produktion 10 Keys (acht alte plus `pat`, `monitor`), Staging 11 Keys (acht alte plus `staging-llm`, `staging-bare`, `pat`) | Digeste in `keys-prod.json`/`keys-staging.json` |
| Abnahme | 2026-12-20: Keys/Privilegien/props/Chat/Stream/long/cancel/STT/Bild-Input/Zeit-Tool/Config/Overlays/Rendering (Desktop+Mobile)/Theme/Locale grün; Concurrency-Verifikation grün | Task 0.1.0-FINAL Abschnitte 6 und 7 |
| RC1-Nachtrag | 2026-12-20: `modalities.audio` als Boolean (Schema-konform) in beiden Umgebungen deployed; Deploy-Validator lehnt nicht-Boolean-Werte vor dem Fernschreiben ab; Regressionstests prüfen die generierten Configs gegen das HyoAI-Schema; frische Browser-Kontexte zeigen keine irreführenden Modellmeldungen mehr | Task 0.1.0-RC1 |

Der finale Release-Commit wird beim Tagging (`v0.1.0`) festgeschrieben; die
Baseline verweist dann auf diesen Commit.

---

## Historische Baseline 2026-12-12 (Tag `prod-baseline-20261212`)

Stand: 2026-12-12 · Repo-Stand bei Aufnahme: `main` = `e95690e` (Referenzcommit
Task 14.0) · Methode: reine Lese-Inventur per SSH plus öffentlicher Smoke-Test —
keine Änderungen, keine Neustarts, keine Konfigurator-Eingriffe.

Zweck: dokumentierter Soll-Zustand, gegen den Task 14.0 (Produktionsschutz &
Staging-Vorbereitung) und spätere Migrationsaufgaben (Blue-Green) verifiziert
werden. Secrets (API-Keys, private Schlüssel) sind bewusst **nicht** Inhalt
dieses Dokuments — nur Pfade, Rechte und Metadaten.

---

## 1. Topologie (Produktion)

```
Browser ── https://ai.kombrink.page ──► diphda.uberspace.de (Uberspace-VM, User "kombrink")
                                            │  Web-Backend:  /  → 127.0.0.1:8888
                                            ▲  autossh -R 0.0.0.0:8888:localhost:8888
gpu25 („KI-VM", 192.168.0.37, Ubuntu, 2× RTX 3090, 122 GiB RAM):
  hyoai-serve.py (Proxy :8888, 0.0.0.0)
    ├──► statisch:  ~/hyoai/out          (HyoAI-UI, statischer Next.js-Export)
    ├──► /llm/*  → gewell   127.0.0.1:8889  (Gemma-4 31B G32, GPU 1, MTP, KV 3072 MiB)
    ├──► /asr/*  → parakeet 0.0.0.0:5092   (CPU/ONNX int8, systemd-User-Service)
    ├──► /mcp + /img/* → Bild-Tool (flux3-klein on-demand, strata GPU 0 :8890)
    └──► Key-Gate: ~/ai-buddy/auth/keys.json (0600, 8 Keys laut /healthz)

Flint 2 (GL-MT6000, OpenWrt 21.02-SNAPSHOT, 192.168.8.1):
  keine AI-Buddy-Dienste (Go-Gateway in Task 13 validiert, danach entfernt)
  WireGuard-Interface „uberspace" 10.77.0.2/32 → Peer diphda (10.77.0.1), AKTIV
```

Transport Produktion: **autossh** (gpu25 → diphda). Ein paralleles
WireGuard-Tunnel-Setup (Flint 2 ↔ diphda via wireproxy) existiert bereits und
läuft (siehe §4.3/§5.2), ist aber **nicht** Teil des Produktions-Request-Pfads.

---

## 2. System „Uberspace" — diphda.uberspace.de

Zugang: `ssh kombrink@diphda.uberspace.de` (Key-Authentifizierung funktioniert).
Betriebssystem: CentOS-basierte Uberspace-VM; IPv6 `2a00:d0c0:200:0:c015:8aff:fe90:1aaf`,
IPv4 `185.26.156.31`.

### 2.1 Web-Backend-Routing (`uberspace web backend list`)

| Domain | Backend | Zustand |
|---|---|---|
| `ai.kombrink.page/` | `http:8888` | **Produktion** (autossh-Tunnel); Seite antwortet 200 |
| `code.kombrink.page/` | `http:3000` | OK (gitea) |
| `ai-test.kombrink.page/` | `http:8988` | toter Eintrag (kein Dienst) |
| `comfyui.kombrink.page/` | `http:8188` | toter Eintrag |
| `guac.kombrink.page/` | `http:8080` | toter Eintrag |
| `/` | apache (default) | — |

Konfigurierte Domains (`uberspace web domain list`): u. a. `ai.kombrink.page`,
`ai-test`, `ai-buddy`, `code`, `comfyui`, `fun`, `guac`, `kombrink.page`,
`www`. **`ai-dev.kombrink.page` ist nicht als Domain konfiguriert** (DNS beim
Registrar zeigt bereits auf diphda; Zertifikat fehlt daher — Name-Mismatch beim
TLS-Handshake). Anlegen in Task 14.0 via `uberspace web domain add`.

Beobachtung: `uberspace web backend list` meldet für `ai.kombrink.page http:8888`
„NOT OK, no service", obwohl die Produktion funktioniert — die Backend-Health-Prüfung
sieht den Tunnel-Listener offenbar nicht. Nicht korrigiert (Bestandsaufnahme).

### 2.2 Laufende Prozesse (User kombrink)

| Prozess | seit | Rolle |
|---|---|---|
| `php-fpm` (Master, `/opt/uberspace/etc/kombrink/php-fpm.conf`) | 10+ Tage | Uberspace-Standard |
| `supervisord` (`/etc/supervisord.conf`, Python-2.7-Venv) | 10+ Tage | Prozess-Supervision |
| `gitea web` | 10+ Tage | `code.kombrink.page` |
| `wireproxy -c ~/etc/wireproxy/wireproxy.conf` | seit 2026-12-10 | WireGuard-Client (siehe 4.3) |

Supervision via `~/etc/services.d/*.ini` (von `/etc/supervisord.conf` eingebunden):
`gitea.ini` (autorestart) und `wireproxy.ini` (`autostart=true`, `autorestart=true`,
`startsecs=5`, `stopwaitsecs=10`). **Kein crontab-Eintrag** für kombrink.

### 2.3 wireproxy-/WireGuard-Konfiguration (diphda-Seite)

- Binär: `~/bin/wireproxy`; Config: `~/etc/wireproxy/wireproxy.conf` (+ `.bak`),
  Schlüsselpaare `wg.key`/`wg.pub` (jeweils 45 Bytes).
- `[Interface]`: `Address = 10.77.0.1/32`.
- `[Peer]`: Public Key des Routers (`aF0Xk8…FDI=`, identisch mit
  `wg show` auf Flint 2), Endpoint = Public-Endpoint des Routers.
- `[TCPClientTunnel]`: `BindAddress = 127.0.0.1:18888` → `Target = 10.77.0.2:8888`
  (auf dem Router lauscht auf 8888 aktuell nichts — vorbereitetes Fundament für
  das künftige Gateway, ungenutzt).
- Beobachtung (nicht geändert): `wg.key` hat Mode `0664` (gruppelesbar).
  Hardenung nur nach ausdrücklicher Freigabe.

### 2.4 Zertifikate, Tools, Speicher

- `~/etc/certificates/`: pro Domain `.crt`/`.key` (von Uberspace verwaltet,
  Let's Encrypt); für `ai-dev.kombrink.page` existiert (noch) kein Eintrag.
- Python: Default `python3` = 3.6.8; zusätzlich 3.7–3.14 verfügbar
  (verifiziert: 3.12.16, 3.14.10 lauffähig).
- Disk (Host-Sicht): 600 G, 237 G belegt, 364 G frei.
- Alt-Artefakte: `~/ai-control-backups-20261110-get_status.php` (92 Bytes, April),
  diverse alte Seiten in `~/html/` (fun, palermo, …), `~/logs/supervisord.log*`.
- Wiederanlauf-Mechanismen: supervisord `autorestart` (wireproxy, gitea),
  Uberspace-Plattform für php-fpm/apache; keine benutzerdefinierten Cron-Jobs.

---

## 3. System „KI-VM" — gpu25 (192.168.0.37)

Zugang: `ssh holu@192.168.0.37`. Ubuntu, 2× NVIDIA RTX 3090, 122 GiB RAM
(bei Aufnahme: 70 GiB used), Disk `/` 84 % (33 G frei), `/home` 89 % (62 G frei).
Uptime bei Aufnahme: ~1 h (Reboot am 2026-12-12 ~14:00 — alle Dienste kamen
automatisch hoch, siehe 3.4).

### 3.1 Laufende Prozesse und Ports

| Port | Bind | Prozess | Rolle |
|---|---|---|---|
| 22 | 0.0.0.0 | sshd | — |
| 5092 | **0.0.0.0** | `~/venvs/parakeet/bin/python server.py` | Parakeet-ASR |
| 8777 | **0.0.0.0** | `~/assetfurnace/.venv/bin/python viewer/serve.py` | **fremdes Projekt** (assetfurnace, User-Unit) |
| 8888 | **0.0.0.0** | `hyoai-serve.py` | AI-Buddy-Proxy (Produktion) |
| 8890 | **0.0.0.0** | strata `serve.server` (qwen4-35b-a3b, GPU 0) | Bild-/LLM-Backend (flux-Orchestrierung) |
| 8889 | 127.0.0.1 | `gewell serve-http` (gemma-4-31b-g32, GPU 1) | Inferenz (nur loopback) |
| 39001/39002 | 127.0.0.1 | Zusatz-`ssh`-Tunnel (`-L 39001:…:39001 -R 39001:…:39002`) | aux., nicht AI-Buddy-Kern |

Proxy-Kommandozeile (laufend, gekürzt): `hyoai-serve.py --listen-host 0.0.0.0
--listen-port 8888 --site ~/hyoai/out --config ~/hyoai/public/config.json
--upstream 127.0.0.1:8889 --max-tokens 4096 --props --audio --mic
--asr-url http://127.0.0.1:5092 --image-gen --image-backend flux --mcp-rate 6
--mcp-exempt <Maintainer-IP> --keys-file ~/ai-buddy/auth/keys.json`.

gewell-Parameter: `--mtp-depth 5 --max-batch 2 --kv-cache-gpu-mib 3072
--kv-cache-cpu-mib 8192 --kv-local/global-format fp8 --image-max-soft-tokens
1120 --host 127.0.0.1 --port 8889`.

### 3.2 Versionen und Git-Referenzen

| Komponente | Stand auf gpu25 | Anmerkung |
|---|---|---|
| gewell | `~/gewell-main` @ `305b28c` [main]; `--version` meldet `0.3.0` | gepatchter Stand (sm_86-Fix); Repo-Spiegel `engine/` identisch |
| Proxy | `~/ai-buddy/gewell-setup/` | **Abweichung, siehe 3.5** |
| HyoAI-UI (deployed) | `~/hyoai/out` — 198 Dateien, alle am 2026-12-12 14:27 deployed | entspricht laut Task-Description + Repo-Subtree `frontend/` (v1.9.0); `out/` enthält selbst keinen Versionsmarker |
| HyoAI-Quellbaum (ungebraucht) | `~/hyoai` @ `1e28348` [add-german-locale], `package.json` = 1.7.3 | **veralteter** Klon aus alter Arbeitsweise; Deployment erfolgt per Build+rsync aus dem Repo, nicht aus diesem Baum |
| parakeet | `~/parakeet/parakeet-tdt-0.6b-v3-fastapi-openai` (kein Git) | venv `~/venvs/parakeet`, Python 3.14.4 |
| strata | CLI `0.2.29` (build `0.1.78`), Profil „Qwen4 35B MoE Unbound-IQ4_XS 256K" | Runtime unter `~/.local/share/strata`, State unter `~/.local/state/strata` |
| flux3-klein-studio | `~/flux3-klein/flux3-klein-studio` @ `a5395ca` [main] | on-demand per fluxctl, keine feste Unit |
| assetfurnace | `~/assetfurnace` (User-Unit `assetfurnace.service`) | fremdes Projekt, Port 8777 |
| System-Python | 3.14.4 | parakeet-venv ebenfalls 3.14.4 |

### 3.3 Konfigurations- und Key-Dateien (Pfade + Rechte, keine Inhalte)

| Datei | Rechte | Zweck |
|---|---|---|
| `~/hyoai/public/config.json` | `holu:holu 0664`, 5656 B | HyoAI-Live-Config (vom Proxy gelesen, mtime-Cache) |
| `~/hyoai/public/config.json.pre-repo` | — | Backup vor Repo-Umzug (Rollback) |
| `~/ai-buddy/auth/keys.json` | `holu:holu 0600`, 1133 B | **Produktiver Key-Store** (8 Keys laut `/healthz`); per `.gitignore` ausgeschlossen |
| `~/ai-buddy/gewell-setup/start-hyoai.sh` / `start-gewell.sh` | — | Start/Supervision |
| `~/.config/systemd/user/*.service` | — | 4 User-Units (3.4) |
| `/etc/systemd/system/autossh-tunnel.service` | System-Level | Tunnel-Persistenz (3.4) |

### 3.4 Start-, Stop- und Wiederherstellungsmechanismen

**systemd-User-Units** (`~/.config/systemd/user/`, alle `enabled`, Linger=yes —
starten vor Login nach Reboot; am 2026-12-12 nach Reboot alle automatisch alive):

| Unit | ExecStart | Restart |
|---|---|---|
| `gewell.service` | `~/ai-buddy/gewell-setup/start-gewell.sh --supervise` | always (5 s) |
| `hyoai-proxy.service` | `~/ai-buddy/gewell-setup/start-hyoai.sh --supervise` | always (5 s) |
| `parakeet.service` | `~/venvs/parakeet/bin/python server.py` (WD: Service-Verzeichnis) | always (5 s) |
| `strata.service` | `strata launch --preset "Qwen4 35B MoE Unbound-IQ4_XS 256K"` (+`ExecStop=… --stop`, `RemainAfterExit=yes`) | on-failure (10 s) |

**System-Unit** `autossh-tunnel.service` (User=holu, `enabled`):
`autossh -N -o ServerAliveInterval=60 -o ServerAliveCountMax=3 -R 0.0.0.0:8888:localhost:8888 kombrink@diphda.uberspace.de`,
`Restart=always` (5 s), `KillMode=process`.

**Stop/Rollback:** `proxy/stop-hyoai.sh`, `proxy/stop-gewell.sh` (PID-Files
`/tmp/hyoai-server*.pid`); Feature-Rollbacks per Env (`HYOA_MIC=0`,
`HYOA_IMAGE_BACKEND=stub`, `HYOA_IMAGE_GEN=0`). **HyoAI-UI-Rollback:**
`~/hyoai/out.bak-v182-20261212` (Backup des v1.8.2-Exports vom 2026-12-12) und
`~/hyoai/public/config.json.pre-repo` — beide **erhalten und nicht anfassen**.
Zusätzlich `docs/handoff/restore.sh` (Migrationsskript der alten Maschine).

### 3.5 Divergenz Deploy ↔ Repository (dokumentiert, nicht korrigiert)

- `~/ai-buddy` auf gpu25 ist ein Checkout bei `c4272a8` („Advertise audio input
  in /props…") — dieser Commit liegt **nicht** in der Historie des aktuellen
  `main` (History-Rewrite bei Task 01; `main` ist 60 Commits weiter) und trägt
  **uncommitted Änderungen** (`M hyoai-serve.py`, `M smoke-test.py`,
  `M start-gewell.sh`, `M start-hyoai.sh`, `M hyoai/config.json`,
  `?? fluxctl.py`, `?? img/`, `?? imgview/`, `?? mic/`).
- Dateiabgleich (SHA-256, angefangen): das **laufende** `hyoai-serve.py`
  (`bd741cf1…`) ist **anders** als `proxy/hyoai-serve.py` auf Repo-`main`
  (`4152873a…`). `start-hyoai.sh`, `start-gewell.sh` und `fluxctl.py` sind
  identisch.
- Konsequenz: Ein künftiges `sync-to-gpu25.sh` würde die laufende Proxy-Variante
  ersetzen müssen; die Differenz ist vor jedem Sync manuell zu sichten.
  **Keine eigenmächtige Korrektur** (Pflicht aus Task 14.0 §3).
- Remote der gpu25-Kopie: `origin` = `github.com/katakombi/ai-buddy` (wie repo).

---

## 4. System „Flint 2" — Router (192.168.8.1)

GL.iNet GL-MT6000 (mediatek/mt7986), OpenWrt 21.02-SNAPSHOT, Kernel 5.4.238,
4× Cortex-A53, ~1 GB RAM, overlay ~6,7 GB frei. Zugang: `ssh root@192.168.8.1`.
**Keine AI-Buddy-Dienste installiert** (Task-13-Testinstanz am 2026-12-12 wieder
entfernt; Deployment-Dateien liegen im Repo unter `gateway/deploy/openwrt/`).

### 4.1 Ports (LISTEN bei Aufnahme)

22 (dropbear), 53 (dnsmasq), 80/443 (nginx), 8080/8443 (uhttpd).
**Frei für Staging-Planung: 9100 (Gateway), 8886 wird nicht auf diesem Host
benötigt** (Inference-Adapter läuft auf gpu25).

### 4.2 Firewall (fw3, 21.02)

Zonen: `lan` (input ACCEPT), `wan`/`wan6`, `guest` (forward REJECT),
`uberspace` (input DROP, output ACCEPT). Keine AI-Buddy-spezifischen Regeln.

### 4.3 WireGuard (bestehend, aktiv — inventory only)

- Interface `uberspace`: `10.77.0.2/32`, listen port 40127, state UP.
- Peer diphda: Public Key `u/+0qK…3csAnQ=` (= wireproxy auf diphda),
  Endpoint `185.26.156.31:45600`, AllowedIPs `10.77.0.1/32`,
  PersistentKeepalive 25 s.
- **Tunnel aktiv**: letzter Handshake 17 s her, Transfer 3,22 GiB received /
  906 MiB sent (bei Aufnahme). Dieses Tunnel-Fundament ist **nicht** Teil des
  Produktions-Request-Pfads (der läuft über autossh) und wird in Task 14.0
  **nicht verändert**.

---

## 5. Transport-Lage (gesamt)

| Strecke | Mechanismus | Status |
|---|---|---|
| gpu25 → diphda (Produktion, `:8888`) | `autossh-tunnel.service` (systemd, Restart=always) | aktiv |
| gpu25 → diphda (aux., 39001/39002) | manuelles/anderes `ssh -L/-R` | aktiv, nicht AI-Buddy-Kern |
| Flint 2 ↔ diphda (10.77.0.0/24 ptp) | Kernel-WireGuard (Router) ↔ wireproxy (diphda, supervisord) | aktiv, vorbereitet für künftiges Gateway; TCP-Tunnel-Ziel `10.77.0.2:8888` aktuell ohne Listener |

---

## 6. Initialer Produktions-Smoke-Test (2026-12-12, vor allen Arbeiten)

| Prüfung | Ergebnis |
|---|---|
| `GET https://ai.kombrink.page/healthz` | **200**, `{"status":"ok", …}` — site `~/hyoai/out`, upstream `127.0.0.1:8889`, `api_keys: 8`, asr aktiv, image_backend `flux`, mcp_rate 6; Latenz ~0,16 s |
| `GET https://ai.kombrink.page/` | **200**, 47 KB, `<title>HYOAI - Host Your Own AI</title>`; ~0,29 s |
| `GET /llm/v1/models` ohne Key | **401** (Key-Gate wirkt) |
| TLS | Let's Encrypt (`CN=ai.kombrink.page`), gültig 2026-11-06 → **2027-02-04**, Verifikation OK |
| dns `ai.kombrink.page` / `ai-dev.kombrink.page` | beide → `2a00:d0c0:200:0:c015:8aff:fe90:1aaf` (diphda) ✓ |

Produktion war zum Arbeitsbeginn voll funktionsfähig. Dieser Smoke-Test wurde
wiederholt nach jeder Infrastrukturaufgabe (Pflicht aus Task 14.0 §7).

---

## 7. Repo-seitige Aufnahme (für Git-Isolation, Task 14.0 §3)

- Remotes: `github` = `git@github.com:katakombi/ai-buddy.git` (Push),
  `hyoai-upstream` = `zenetys/hyoai`. **Es gibt keinen Remote `origin`.**
- Lokales `main` (`e95690e`) ist **5 Commits vor `github/main`**
  (`0e27603`…`e95690e`: HyoAI-v1.9.0-Subtree-Merge + README-Update — lokal,
  noch nicht gepusht). Der Produktionsbaseline-Tag zeigt auf diesen lokalen Stand.
- Bestehende Tags: `v1.0.0`–`v1.1.1` (hyoai-alter Lauf) — nicht überschreiben.
- Untracked in `main`: `gateway/ai-buddy-gateway` (ARM64-Build-Artefakt, gehört
  nicht ins Repo; nicht committen).