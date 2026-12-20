#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/../scripts/monitor-commands.sh"

sudo() {
    if [[ "$*" == *'-o cat'* ]]; then
        printf '%s\n' '[12:00:00] INFO | Connected' '[12:00:01] ERROR | Connection failed'
    else
        printf '%s\n' "$*"
    fi
}

[[ "$(monitor-live)" == 'journalctl -u plc-monitor.service -f' ]]
[[ "$(monitor-status)" == 'systemctl status plc-monitor.service --no-pager -l' ]]
[[ "$(monitor-logs)" == 'journalctl -u plc-monitor.service -n 100 --no-pager' ]]
[[ "$(monitor-errors)" == '[12:00:01] ERROR | Connection failed' ]]
[[ "$(monitor-buffer)" == 'sqlite3 -readonly -header -column /var/lib/plc-monitor/buffer.db '* ]]
[[ "$(monitor-start)" == 'systemctl start plc-monitor.service' ]]
[[ "$(monitor-stop)" == 'systemctl stop plc-monitor.service' ]]
[[ "$(monitor-restart)" == 'systemctl restart plc-monitor.service' ]]

echo 'All 8 command checks passed.'
