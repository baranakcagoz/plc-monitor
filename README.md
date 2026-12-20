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

## Tests

```bash
python -m unittest discover -s tests -v
```

The test suite covers S7 decoding, database persistence, counter changes, reconnection and server responses using simulated connections.

## Operation

- The first counter reading establishes a baseline.
- The application reads PLC data without modifying it.
- SQLite page allocation is limited to 48 MiB, with a warning at 80%.
- Failed uploads remain in the database; automatic retransmission is not enabled.
- Counter jumps may indicate missed measurements. Verify the PLC configuration and server interface before enabling uploads.
