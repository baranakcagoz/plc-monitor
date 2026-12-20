# Source this file in Bash to use the service commands.

monitor-live() {
    sudo journalctl -u plc-monitor.service -f
}

monitor-status() {
    sudo systemctl status plc-monitor.service --no-pager -l
}

monitor-logs() {
    sudo journalctl -u plc-monitor.service -n 100 --no-pager
}

monitor-errors() {
    # Python log levels are part of the message, not the journal priority.
    sudo journalctl -u plc-monitor.service -n 500 --no-pager -o cat |
        grep -E ' (WARNING|ERROR|CRITICAL) \|'
}

monitor-buffer() {
    sudo sqlite3 -readonly -header -column /var/lib/plc-monitor/buffer.db \
        'SELECT COUNT(*) AS pending FROM pending_measurements;
         SELECT id, timestamp, counter, resistance FROM pending_measurements ORDER BY id LIMIT 20;'
}

monitor-start() {
    sudo systemctl start plc-monitor.service
}

monitor-stop() {
    sudo systemctl stop plc-monitor.service
}

monitor-restart() {
    sudo systemctl restart plc-monitor.service
}
