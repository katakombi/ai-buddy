<!-- pi-language: de -->
# Backlog: Produktions-SSH-Tunnel (autossh) — Härtung dokumentiert, Deprecation geplant

Status: reine Dokumentation (2026-12-13). Es wurde **nichts** umgesetzt — kein
systemd-Dienst, keine Änderung auf gpu25. Hintergrund: Der Betreiber hat
entschieden, den SSH-Tunnel zu **deprecaten**, sobald Staging mit WireGuard voll
funktionsfähig ist (siehe Abschnitt 3). Die Härtung bleibt nur als Notiz stehen,
für den Fall, dass sie zwischendurch doch nötig wird.

Referenz: `docs/deployment/production-baseline.md` §1 beschreibt den
Produktions-Request-Pfad (Browser → diphda → **autossh** → gpu25
`hyoai-serve.py`) sowie das bereits aktive, parallel laufende WireGuard-Setup
(Flint 2 ↔ diphda via wireproxy), das (noch) nicht Teil des Produktions-Pfads ist.

## 1. Ist-Zustand (gpu25, Stand 2026-12-13)

- **Prozess:** `autossh` (PID 61281), manuell daemonisiert (PPID 1), **kein
  Cron-Job, keine systemd-Unit**. Folge: Nach einem gpu25-Reboot bleibt der
  Produktions-Tunnel **down**, bis er manuell gestartet wird — die größte
  Schwachstelle.
- **Startkommando (sinngemäß):**
  ```text
  AUTOSSH_PORT=33080 autossh -N \
      -o ServerAliveInterval=60 -o ServerAliveCountMax=3 \
      -R 0.0.0.0:8888:localhost:8888 \
      kombrink@diphda.uberspace.de  # root@138.199.144.135
  ```
- `AUTOSSH_PORT=33080` ist **altes** autossh-Port-Monitoring. Die Listener auf
  `127.0.0.1:33080`/`33081` stammen aus dessen interner Echo-Schleife — kein
  Produktions-Forward. Einziger echter Forward: `-R 0.0.0.0:8888:localhost:8888`
  (diphda `:8888` → gpu25 `hyoai-serve.py`).
- **Fehlend:** `ExitOnForwardFailure` — die Wurzel des Zombie-Zustands am
  2026-12-12 (diphda `:8888` wurde zeitweise von einer halboffenen SSH-Session
  gehalten, ein frischer Tunnel-Child konnte nicht neu binden). Auch eine
  explizite Key-only-Absicherung fehlt.
- `ServerAliveInterval=60` / `ServerAliveCountMax=3` → ein toter Tunnel wird erst
  nach ~180 s erkannt.
- Stray-Argumente `# root@138.199.144.135` am Zeilenende (Ursprung unklar,
  vermutlich eine alte Notiz; mit `-N` harmlos, aber unsauber).
- **Authentifizierung:** `~/.ssh/id_rsa` (RSA 3072, Kommentar `holu@gpu25`);
  `diphda.uberspace.de` ist in `~/.ssh/known_hosts` gepinnt; keine Agent-Keys;
  kein `~/.ssh/config`.

## 2. Härtungsvorschlag (bewusst NICHT umgesetzt)

Vorgesehen war ein **systemd-User-Service** — konsistent zu den bestehenden
gpu25-Units (`ai-buddy-adapter`, `hyoai-proxy`, `gewell`; Lingering ist aktiv):

```ini
# ~/.config/systemd/user/uberspace-tunnel.service
[Unit]
Description=Autossh tunnel gpu25 -> Uberspace (production :8888)
After=network-online.target
Wants=network-online.target

[Service]
Restart=always
RestartSec=10
ExecStart=/usr/lib/autossh/autossh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o BatchMode=yes -o PasswordAuthentication=no -o PreferredAuthentications=publickey -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -i /home/holu/.ssh/id_rsa -R 0.0.0.0:8888:localhost:8888 kombrink@diphda.uberspace.de

[Install]
WantedBy=default.target
```

Wirkung der einzelnen Optionen:

| Option | Wirkung |
| --- | --- |
| `ExitOnForwardFailure=yes` | ssh beendet sich sofort, wenn `:8888` nicht bindbar ist — kein Zombie-Halb-open mehr. |
| `ServerAliveInterval=15` + `ServerAliveCountMax=3` | toter Tunnel wird in ~45 s erkannt (statt 180 s) → schneller, sauberer Reconnect. |
| `BatchMode=yes`, `PasswordAuthentication=no`, `PreferredAuthentications=publickey` | nur Key-Auth, kein Passwort-Fallback → keine versehentlichen Fehl-Logins (BAN-Risiko bei Uberspace). |
| `IdentitiesOnly=yes -i id_rsa` | bietet nur den richtigen Key → kein „Too many authentication failures". |
| `StrictHostKeyChecking=accept-new` | diphda ist gepinnt; robust, falls `known_hosts` verloren geht. |
| systemd `Restart=always` + `RestartSec=10` | genau eine beaufsichtigte Instanz, ruhiger Retry-Rhythmus (kein Reconnect-Sturm), **Autostart nach Reboot**. |
| `AUTOSSH_PORT=33080` entfallen | modernes ServerAlive-basiertes Monitoring; die 33080/33081-Listener entfallen. |
| Stray `# root@…` entfallen | saubere Kommandozeile. |

## 3. Entscheidung: Deprecation statt Härtung (2026-12-13)

Der Betreiber hat am 2026-12-13 entschieden: **Der SSH-Tunnel (autossh) wird
deprecatet, sobald Staging mit WireGuard voll funktionsfähig ist.** Die Härtung
wurde daher bewusst **nicht** umgesetzt — sie wäre nur eine behelfsmäßige
Zwischenlösung für einen Transport, der ohnehin durch WireGuard abgelöst werden
soll.

- **Denkfall (später):** Sollte vor der WireGuard-Umstellung dennoch eine
  Härtung fällig werden (etwa weil ein gpu25-Reboot ansteht), kann die obige
  systemd-Unit 1:1 übernommen werden.
- **Zielbild:** Der Produktions-Transport läuft dann entsprechend über WireGuard
  (analog zur Staging-Kette Flint 2 ↔ diphda ↔ gpu25, siehe
  `docs/deployment/staging-gateway-adapter.md` §11), sodass `autossh` entfällt.