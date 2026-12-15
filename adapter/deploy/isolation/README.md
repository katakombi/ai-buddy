# Interface isolation deployment artifacts (gpu25)

Versioned copies of the gpu25 firewall artifacts that isolate the staging
inference adapter (TCP 8886) and Parakeet (TCP 5092) to the WireGuard backend
network (task 15d.5c R81, extended task 15e.2, hardened and versioned task
15f.1 R83/R95/R84). These files are deployment artifacts only; the live
instances live at `/etc/aibuddy-isolation.nft`,
`/usr/local/sbin/aibuddy-isolation-apply` and
`/etc/systemd/system/aibuddy-isolation.service` on gpu25.

## What the rules do

- Table `inet aibuddy_isolation`, base chain `input` (priority `filter - 10`,
  policy `accept`): only the two protected ports are filtered, everything
  else keeps its existing behaviour (no default-deny, no foreign tables or
  global rules touched).
- `meta iifname "lo" accept` first: loopback stays trusted (local health
  checks, the production proxy's Parakeet access on 127.0.0.1:5092).
- TCP 8886 and TCP 5092: dropped unless they arrive over `aibuddy-backend`
  from the gateway hub `10.78.0.1`. The interface rules are inet-family, so
  IPv6 paths to the protected ports are dropped as well (the backend
  interface is IPv4-only).
- Parakeet is unauthenticated; this isolation is its only network-layer
  protection, hence the same rules for 5092 as for 8886.

## Install (fresh)

```sh
sudo cp aibuddy-isolation.nft /etc/
sudo install -m 0755 aibuddy-isolation-apply /usr/local/sbin/
sudo cp aibuddy-isolation.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aibuddy-isolation.service
```

## Update

```sh
# Back up the live artifacts first (host-local, 0600, dated directory).
sudo cp -p /etc/aibuddy-isolation.nft /root/backups-<date>/
sudo cp -p /usr/local/sbin/aibuddy-isolation-apply /root/backups-<date>/
sudo cp -p /etc/systemd/system/aibuddy-isolation.service /root/backups-<date>/
# Then install the new versions as above and:
sudo systemctl restart aibuddy-isolation.service
```

The restart reloads the rules as ONE atomic nft transaction (the apply script
concatenates `delete table` and the table definition into a single `nft -f`
call), so the protected ports are never briefly unprotected. The marker
`/run/aibuddy-isolation.active` is removed before the change and only set
after the active rules are verified, so a failed installation leaves no stale
marker (fail-closed adapter start gate).

## Rollback

```sh
sudo systemctl stop aibuddy-isolation.service   # drops table + marker
# Restore the previous artifacts from the backup directory, then restart.
```

Stopping the unit removes the table and the marker; the adapter unit then
fails its start gate (it never starts unprotected) and keeps retrying.

## Known limits (task 15f.1, R84)

- Fail-closed protection covers installation failures and the service
  lifecycle. If the table is removed MANUALLY (`nft delete table ...`) while
  the unit stays active, nothing detects it — there is deliberately no
  polling daemon. Re-applying the unit restores the rules.
- The marker file is a lifecycle signal, not a live proof of the ruleset
  after the fact; the apply script's verification step is what guarantees the
  marker reflects verified rules at installation time.