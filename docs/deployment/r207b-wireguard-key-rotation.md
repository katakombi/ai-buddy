<!-- pi-language: de -->
# R207b — WireGuard-Schlüsselrotation (diphda)

<!--
Dieser Bericht dokumentiert die kontrollierte Rotation des potenziell
kompromittierten WireGuard-Private-Keys auf Uberspace (diphda). Er ist secretfrei:
der private Schlüssel wird nie ausgegeben; nur der öffentliche Schlüssel ist
hier referenziert.
-->

## 0. Status

**ABGESCHLOSSEN — Rotation produktiv ausgeführt und verifiziert** (Betreiberfreigabe
erteilt). Handshake mit dem neuen Schlüssel erfolgreich, Tunnel und externe API
funktionsfähig, alte kompromittierte Schlüssel entfernt.

## 1. Ist-Zustand (read-only)

- diphda `~/etc/wireproxy/wireproxy.conf`: `[Interface]` Address 10.77.0.1/32,
  **Inline-PrivateKey**, ListenPort 45600; `[Peer]` PublicKey = Flint-2-Hub
  (nZHB1ou…, AllowedIPs 10.77.0.2/32); Tunnels 18888→10.77.0.2:8888 und
  18889→10.77.0.2:9100.
- wireproxy läuft unter supervisord (`~/etc/services.d/wireproxy.ini`), Neustart:
  `supervisorctl restart wireproxy`.
- Aktueller (alter) Public Key = `wg.pub` = Flint-2-Peer[0]:
  `u/+0qK5RtfKxQwGcjlQppXramnxrNSj23csAnF3SAnQ=` (allowed_ips 10.77.0.1/32).
- Rechte bereits in R207a gehärtet: `wg.key`/`wireproxy.conf*` 0600, Verzeichnis
  0750.

## 2. Erzeugte Vorbereitung

- Neues X25519-KeyPair erzeugt (lokal, `cryptography`); privater Schlüssel per
  SSH-Pipe nach diphda `~/etc/wireproxy/r207b-staging/new_private.key` (**0600**)
  übertragen, lokales Temp entfernt; neuer öffentlicher Schlüssel in
  `r207b-staging/new_public.pub` (0644).
- **Neuer Public Key:** `VnJcS2p0qAqnkUTHDiYv6rqqFOIA+oqFGPrc4nz56no=`
- Staging-Verzeichnis `~/etc/wireproxy/r207b-staging` (0700).

## 3. Umschalt-Kommandos (erst nach Betreiberfreigabe)

Reihenfolge mit minimalem Unterbrechungsfenster (Sekunden):

**a) diphda — Backup + Key-Tausch + wireproxy-Restart:**

```
cd ~/etc/wireproxy
cp -p wireproxy.conf wireproxy.conf.pre-r207b-$(date +%Y%m%d-%H%M%S)   # 0600
python3 - <<'PY'
import base64, os, re
d=os.path.expanduser("~/etc/wireproxy")
new=base64.b64encode(open(d+"/r207b-staging/new_private.key","rb").read()).decode()
p=d+"/wireproxy.conf"; s=open(p).read()
s=re.sub(r"(?m)^PrivateKey\s*=.*$", "PrivateKey = "+new, s, count=1)
open(p,"w").write(s); os.chmod(p,0o600)
PY
cp r207b-staging/new_private.key wg.key && chmod 600 wg.key
cp r207b-staging/new_public.pub  wg.pub && chmod 644 wg.pub
supervisorctl restart wireproxy
```

**b) Flint 2 — Peer-Public-Key tauschen + Interface neu synchronisieren:**

```
uci set network.@wireguard_uberspace[0].public_key='VnJcS2p0qAqnkUTHDiYv6rqqFOIA+oqFGPrc4nz56no='
uci commit network
ifup uberspace        # oder: /etc/init.d/network reload
```

## 4. Rollback

**diphda:** `wireproxy.conf.pre-r207b-*` zurückspielen (0600), `wg.key`/`wg.pub`
auf den Alt-Key (`u/+0qK5RtfKx…`) zurücksetzen, `supervisorctl restart wireproxy`.

**Flint 2:** `uci set network.@wireguard_uberspace[0].public_key='u/+0qK5RtfKxQwGcjlQppXramnxrNSj23csAnF3SAnQ=';
uci commit network; ifup uberspace`.

## 5. Verifikation (nach Umschaltung)

- WireGuard-Handshake: Flint 2 `wg show uberspace` (endpoint/latest handshake/transfer).
- wireproxy: `supervisorctl status wireproxy` = RUNNING; Tunnels 18888/18889 lauschen.
- Gateway-Erreichbarkeit + Auth: `10.77.0.2:8888`/`9100` (401 ohne Key, 200 mit Key).
- Externe API: `https://ai.kombrink.page/` 200 und `/llm/v1/models`.

## 6. Bereinigung (nach Abnahme)

- Alte private Schlüssel und `wireproxy.conf.pre-r207b-*`/`.pre-*`-Backups nach
  erfolgreicher Verifikation hostlokal sicher entfernen (shred); keine Secrets in
  Git. Staging-Verzeichnis `r207b-staging` nach Abnahme entfernen.

## 7. Go/No-Go für R208 (aktualisiert)

| # | Kriterium | Status |
| --- | --- | --- |
| 1 | aibuddy-Dienste boot-persistent | PASS |
| 2 | Gateway-Config-Kandidat validiert, nicht aktiviert | PASS |
| 3 | UDP-5514-Isolation + Reboot-Test | PASS |
| 4 | Syslog-Forwarding auf aibuddy + E2E | PASS |
| 5 | diphda wg.key/wireproxy-Rechte gehärtet | PASS |
| 6 | WireGuard-Key-Rotation vorbereitet | PASS |
| 7 | WireGuard-Key-Rotation produktiv ausgeführt | PASS |
| 8 | VM-Backup aibuddy | PASS (Betreiber manuell erstellt) |
| 9 | gpu25-Rollback-Ziel LLM | OFFEN (gewell down) |
| 10 | `/images`-Migration | OFFEN (separater Task) |
| 11 | Produktiver LLM-/ASR-Routenwechsel (R208) | OFFEN (Freigabe) |

## 8. Ausführungsergebnis (2026-12-31)

- diphda: Inline-PrivateKey ersetzt, `wg.key`/`wg.pub` aktualisiert, wireproxy per
  `supervisorctl restart` neu gestartet (RUNNING).
- Flint 2: `network.@wireguard_uberspace[0].public_key` auf den neuen Key gesetzt,
  `uci commit network` + `ifup uberspace`.
- **Verifikation:** `wg show uberspace` — Peer `VnJcS2p0…`, latest handshake ~6 s,
  Transfer 2.98 KiB empfangen / 2.85 KiB gesendet; Gateway über Tunnel 18888 = 401
  (Auth erzwungen); `https://ai.kombrink.page/` = 200.
- **Bereinigung:** `wireproxy.conf.pre-r207b-*`, `.bak`, `.pre-15b`,
  `.pre-keyrotation-*` geshreddet; `r207b-staging` entfernt. Nur der neue Schlüssel
  verbleibt (`wg.key` 0600, `wg.pub` 0644, `wireproxy.conf` 0600).

## 9. Verbleibende Betreiberentscheidungen

1. gpu25-gewell-Neustart (Rollback-Ziel LLM) — Freigabe.
2. `/images`-Migrationsentscheidung.
3. Produktiver LLM-/ASR-Routenwechsel (R208) — Freigabe.