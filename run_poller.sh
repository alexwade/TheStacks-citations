#!/bin/bash
# Cron entry point. Keeps cron's minimal environment from being the thing that
# breaks the run: cron has no PATH to speak of and no working directory.
#
# Appends to poller.log and keeps it from growing without bound. Exit status is
# the poller's, so a cron MAILTO still reports failures.
cd "$(dirname "$0")" || exit 1
LOG="poller.log"
[ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 2000000 ] && mv "$LOG" "$LOG.1"
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z') ==="
  /usr/bin/env python3 poller.py "$@"
  echo
} >> "$LOG" 2>&1
