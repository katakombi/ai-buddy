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
sudo systemctl daemon-reload
sudo systemctl reload-or-restart aibuddy-isolation.service
```

`ExecReload` runs the apply script, which installs the rules as ONE atomic nft
transaction (it concatenates `delete table` and the table definition into a
single `nft -f` call). The transaction is all-or-nothing: a FAILED reload
leaves the previous valid rules in place and only removes the marker
(fail-closed signal), it never leaves the table half-updated. `restart` is
equally safe since task 15f.1a (R101): `ExecStop` no longer deletes the table,
so the stop phase of a restart cannot open an unprotected window either.

The marker `/run/aibuddy-isolation.active` is removed before the change and
only set after the active rules are verified (task 15f.1a R102: table/chain,
hook/priority/policy line, and the exact rule order, count and absence of
extra rules), so a failed installation leaves no stale marker (fail-closed
adapter start gate).

## Rollback

```sh
# Stopping the unit removes ONLY the marker; the protection rules stay
# active (task 15f.1a, R101), so a rollback never exposes the ports.
sudo systemctl stop aibuddy-isolation.service
# Restore the previous artifacts from the backup directory, then:
sudo systemctl daemon-reload
sudo systemctl reload-or-restart aibuddy-isolation.service
```

With the marker absent the adapter unit fails its start gate (it never starts
unprotected) and keeps retrying; the rules keep protecting the ports meanwhile.

## Uninstall (explicit administrative step, NOT part of the unit lifecycle)

Removing the isolation deliberately is a separate administrative action and
is never triggered by stopping or restarting the unit (task 15f.1a, R101):

```sh
sudo systemctl disable --now aibuddy-isolation.service   # marker removed, rules stay
sudo nft delete table inet aibuddy_isolation             # explicit rule removal
sudo rm /etc/systemd/system/aibuddy-isolation.service /usr/local/sbin/aibuddy-isolation-apply /etc/aibuddy-isolation.nft
sudo systemctl daemon-reload
```

## Boot ordering (task 15f.1a, R104)

The unit is `WantedBy=multi-user.target` and ordered `Before=user@1000.service`
— the lingering user manager that hosts both protected services
(`parakeet.service` and `ai-buddy-adapter.service`). The earlier
`After=network-pre.target` + `Wants=network-pre.target` combination provided
no ordering guarantee relative to those services and has been replaced. No
broader claim is made: a manual `nft delete table` while the unit stays active
is still not detected (no polling daemon by design).

## Known limits (task 15f.1, R84)

- Fail-closed protection covers installation failures and the service
  lifecycle. If the table is removed MANUALLY (`nft delete table ...`) while
  the unit stays active, nothing detects it — there is deliberately no
  polling daemon. Re-applying the unit restores the rules.
- The marker file is a lifecycle signal, not a live proof of the ruleset
  after the fact; the apply script's verification step (R102) is what
  guarantees the marker reflects verified rules at installation time.
- Boot ordering is verified statically and by empirical boot timing, not by
  a reboot test (reboots are out of scope for the task).