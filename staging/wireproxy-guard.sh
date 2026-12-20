#!/bin/sh
# Wireproxy boot/crash guard (diphda). Silent by design: cron mails any
# output, and pgrep without a redirect would print the PID every minute.
# Restart wireproxy when it is not running; bound the log at 1 MiB.
# Installed on diphda as /home/kombrink/bin/wireproxy-guard.sh and called
# from cron as:
#   * * * * * /home/kombrink/bin/wireproxy-guard.sh >/dev/null 2>&1
#   @reboot  /home/kombrink/bin/wireproxy-guard.sh >/dev/null 2>&1
# The nested quotes of the former inline command were the source of the
# per-minute error mails on 2026-12-20; the script form rules that class
# of errors out.
LOG=/home/kombrink/logs/wireproxy.log
if [ -f "$LOG" ] && [ "$(stat -c%s "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then
  : > "$LOG"
fi
pgrep -x wireproxy >/dev/null || setsid /home/kombrink/bin/wireproxy -c /home/kombrink/etc/wireproxy/wireproxy.conf >>"$LOG" 2>&1 &