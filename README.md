# PLC Monitor

Python application for collecting resistance measurements from a Siemens S7 PLC using a Raspberry Pi.

A change in the PLC counter triggers a new measurement. The value is stored locally in SQLite before it is sent to an HTTP endpoint. Once the server confirms the upload, the corresponding database entry is removed.

## Features

- Read Siemens S7 data blocks and decode `REAL` and `INT` values
- Track the production counter and detect new measurements
- Validate and round resistance measurements
- Buffer failed transmissions in SQLite
- Reconnect automatically after PLC communication errors
- Periodic status logging and controlled shutdown

## Architecture

```text
Siemens S7 PLC --> Raspberry Pi --> HTTP endpoint
                        |
                   SQLite buffer
```

## Installation

The application requires Python 3, `python-snap7` and `curl` for HTTP uploads.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Configuration

Use the PLC address, rack, slot, data block and byte offsets from your PLC configuration.

```bash
python monitor.py --plc-host 192.0.2.10 --rack 0 --slot 1 \
    --db-number 1 --resistance-offset 2 --counter-offset 8
```

Replace the example address and PLC settings before running the application. By default, new measurements are logged without being uploaded or stored.

Enable uploads with `--send`, `--server-url` and `--product-id`. The endpoint accepts HTTP GET requests with configurable query parameters and must return a JSON confirmation, such as `{"success": true}`. Use HTTPS where supported.

```bash
python monitor.py --help
```

## Linux service

On Raspberry Pi OS or another Debian-based system, run the following from the repository directory for the initial installation:

```bash
sudo apt install python3-venv curl sqlite3
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin plc-monitor
sudo install -d /opt/plc-monitor
sudo install -m 0644 monitor.py requirements.txt scripts/monitor-commands.sh /opt/plc-monitor/
sudo python3 -m venv /opt/plc-monitor/.venv
sudo /opt/plc-monitor/.venv/bin/pip install -r /opt/plc-monitor/requirements.txt
sudo install -m 0644 config/plc-monitor.service /etc/systemd/system/
sudo install -m 0600 config/plc-monitor.env.example /etc/plc-monitor.env
```

Set your PLC connection and data-block values in the environment file before starting the service:

```bash
sudoedit /etc/plc-monitor.env
```

Add the upload arguments to `MONITOR_ARGS` only when the server configuration is ready. The service runs under a dedicated Linux account and stores its database at `/var/lib/plc-monitor/buffer.db`.

Enable the service to start automatically at boot:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now plc-monitor.service
```

### Monitoring commands

Load the commands in your current Bash session:

```bash
source /opt/plc-monitor/monitor-commands.sh
```

To make them available in new terminals, add that line to your `~/.bashrc`.

| Command | Description |
| --- | --- |
| `monitor-live` | Follow live service logs |
| `monitor-status` | Check the service status |
| `monitor-logs` | Show the last 100 log entries |
| `monitor-errors` | Show warnings and errors from recent logs |
| `monitor-buffer` | Show the pending count and up to 20 buffered measurements |
| `monitor-start` | Start the service |
| `monitor-stop` | Stop the service |
| `monitor-restart` | Restart the service |

These commands require sudo access. Press Ctrl+C to exit the live log view; the service keeps running.

## Tests

```bash
python -m unittest discover -s tests -v
```

The test suite covers S7 decoding, database persistence, counter changes, reconnection and server responses using simulated connections.

Check the Bash monitoring commands:

```bash
bash tests/test_monitor_commands.sh
```

## Operation

- The first counter reading establishes a baseline.
- The application reads PLC data without modifying it.
- SQLite page allocation is limited to 48 MiB, with a warning at 80%.
- Failed uploads remain in the database; automatic retransmission is not enabled.
- Counter jumps may indicate missed measurements. Verify the PLC configuration and server interface before enabling uploads.
