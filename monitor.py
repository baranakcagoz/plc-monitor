import argparse
import json
import logging
import math
import re
import signal
import sqlite3
import struct
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit


# All times are in seconds. Match the polling interval to your machine cycle.
POLL_INTERVAL = 2
RECONNECT_DELAY = 5
HEARTBEAT_INTERVAL = 300
# Local storage limit (48 MiB). Leave enough space for the SQLite journal as well.
BUFFER_LIMIT = 48 * 1024 * 1024

logger = logging.getLogger("plc-monitor")
running = True


def parse_args():
    parser = argparse.ArgumentParser(description="Read resistance measurements from a Siemens S7 PLC.")
    # Use the PLC IP, rack and slot from its hardware configuration.
    parser.add_argument("--plc-host", required=True, help="IP address of your PLC")
    parser.add_argument("--rack", type=int, required=True, help="PLC rack number")
    parser.add_argument("--slot", type=int, required=True, help="PLC CPU slot number")

    # Look up the DB number and byte offsets in your PLC project (e.g. TIA Portal).
    parser.add_argument("--db-number", type=int, required=True, help="Data block number")
    parser.add_argument("--resistance-offset", type=int, required=True, help="Byte offset of the resistance REAL")
    parser.add_argument("--counter-offset", type=int, required=True, help="Byte offset of the production counter INT")

    # Fill in your own endpoint and use the parameter names expected by its API.
    parser.add_argument("--server-url", help="HTTP endpoint that receives the measurements")
    parser.add_argument("--product-id", help="Product or device identifier expected by the endpoint")
    parser.add_argument("--product-param", default="product_id", help="API parameter for the product ID")
    parser.add_argument("--value-param", default="resistance", help="API parameter for the resistance value")

    parser.add_argument("--send", action="store_true", help="Enable uploads to the configured server")
    parser.add_argument("--buffer", type=Path, default=Path(__file__).parent / "buffer.db",
                        help="Path to a writable local SQLite database")
    args = parser.parse_args()

    if min(args.rack, args.slot, args.db_number, args.resistance_offset, args.counter_offset) < 0:
        parser.error("PLC addressing values must not be negative")

    if args.send:
        if not args.server_url or not args.product_id:
            parser.error("--send requires --server-url and --product-id")
        url = urlsplit(args.server_url)
        if url.scheme not in ("http", "https") or not url.netloc:
            parser.error("--server-url must use HTTP or HTTPS")

    return args


def stop_program(signum, frame):
    global running
    running = False


def wait(seconds):
    # Short sleeps let the service stop promptly when it receives SIGTERM.
    end = time.monotonic() + seconds
    while running and time.monotonic() < end:
        time.sleep(0.1)


def open_buffer(path):
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("PRAGMA synchronous=FULL")
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    db.execute(f"PRAGMA max_page_count={BUFFER_LIMIT // page_size}")

    with db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS pending_measurements (
                id INTEGER PRIMARY KEY,
                timestamp TEXT NOT NULL,
                counter INTEGER NOT NULL,
                resistance REAL NOT NULL
            )
        """)

    return db


def buffer_measurement(db, counter, resistance):
    timestamp = datetime.now().astimezone().isoformat()
    with db:
        cursor = db.execute("""
            INSERT INTO pending_measurements (timestamp, counter, resistance)
            VALUES (?, ?, ?)
        """, (timestamp, counter, resistance))
    return cursor.lastrowid


def remove_measurement(db, record_id):
    with db:
        db.execute("DELETE FROM pending_measurements WHERE id = ?", (record_id,))


def pending_count(db):
    return db.execute("SELECT COUNT(*) FROM pending_measurements").fetchone()[0]


def buffer_size(db):
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    return pages * page_size


def read_measurement(plc, args):
    length = max(args.resistance_offset + 4, args.counter_offset + 2)
    plc_bytes = plc.db_read(args.db_number, 0, length)

    # S7 REAL (4 bytes) and INT (2 bytes) use big-endian byte order.
    resistance = struct.unpack_from(">f", plc_bytes, args.resistance_offset)[0]
    counter = struct.unpack_from(">h", plc_bytes, args.counter_offset)[0]
    return counter, resistance


def send_measurement(args, resistance):
    # Adapt this function if your endpoint expects POST instead of GET.
    upload = subprocess.run(
        [
            "curl", "-sS", "--fail", "--max-time", "3", "--get",
            "--data-urlencode", f"{args.product_param}={args.product_id}",
            "--data-urlencode", f"{args.value_param}={resistance}",
            args.server_url,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )

    # The endpoint can include text or HTML around its JSON response.
    match = re.search(r'\{\s*"success"\s*:[^{}]*\}', upload.stdout)
    if match and json.loads(match.group()).get("success") is True:
        return

    raise RuntimeError("Storage not confirmed")


def process_measurement(db, args, stats, counter, resistance):
    stats["measurements"] += 1

    # Reject NaN and infinity. A plausible value range depends on your sensor.
    if not math.isfinite(resistance):
        stats["invalid"] += 1
        logger.warning("Counter: %s | Invalid value: %s", counter, resistance)
        return

    if not args.send:
        logger.info("Counter: %s | %.2f Ohm | TEST MODE", counter, resistance)
        return

    resistance = round(resistance, 2)

    # Store before sending so a failed upload leaves the measurement in SQLite.
    try:
        record_id = buffer_measurement(db, counter, resistance)
    except sqlite3.Error as error:
        logger.critical("Counter: %s | BUFFER ERROR | %s", counter, error)
        return

    try:
        send_measurement(args, resistance)
    except (subprocess.SubprocessError, OSError, ValueError, RuntimeError) as error:
        # Leave this row in the buffer; old rows are not retried automatically.
        stats["failed"] += 1
        logger.warning("Counter: %s | %.2f Ohm | BUFFERED | %s", counter, resistance, type(error).__name__)
        return

    stats["uploaded"] += 1
    try:
        remove_measurement(db, record_id)
    except sqlite3.Error:
        logger.error("Counter: %s | SAVED | Buffer cleanup failed", counter)
    else:
        logger.info("Counter: %s | %.2f Ohm | SAVED", counter, resistance)


def show_status(db, stats, last_counter):
    used = buffer_size(db)
    usage = used / BUFFER_LIMIT * 100

    logger.info(
        "STATUS | Counter: %s | Measurements: %s | Uploaded: %s | "
        "Failed: %s | Invalid: %s | Pending: %s | Buffer: %.2f MB",
        last_counter, stats["measurements"], stats["uploaded"],
        stats["failed"], stats["invalid"], pending_count(db), used / 1024 / 1024,
    )

    if usage >= 80:
        logger.warning("Buffer allocation reached %.1f%%", usage)


def monitor(db, args, client_factory):
    # Keep the counter outside the reconnect loop to avoid sending it twice.
    last_counter = None
    last_heartbeat = time.monotonic()
    stats = {"measurements": 0, "uploaded": 0, "failed": 0, "invalid": 0}

    logger.info("Mode: %s", "UPLOAD" if args.send else "TEST")
    logger.info("Pending measurements: %s", pending_count(db))

    while running:
        plc = None
        try:
            plc = client_factory()
            plc.connect(args.plc_host, args.rack, args.slot)
            logger.info("PLC connected")

            while running:
                counter, resistance = read_measurement(plc, args)

                # Use the first count as a baseline to avoid uploading an old measurement.
                if last_counter is None:
                    last_counter = counter
                    logger.info("Initial counter: %s", counter)
                elif counter != last_counter:
                    if counter != last_counter + 1:
                        logger.warning("Counter jump: %s -> %s", last_counter, counter)

                    last_counter = counter
                    process_measurement(db, args, stats, counter, resistance)

                if time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL:
                    show_status(db, stats, last_counter)
                    last_heartbeat = time.monotonic()

                wait(POLL_INTERVAL)

        except Exception as error:
            # Snap7 communication and connection errors must not stop monitoring.
            if running:
                logger.error("Monitoring error: %s", error)
                logger.info("Reconnecting in %s seconds", RECONNECT_DELAY)
        finally:
            if plc is not None:
                try:
                    plc.disconnect()
                except Exception:
                    logger.warning("PLC disconnect failed")

        if running:
            wait(RECONNECT_DELAY)

    show_status(db, stats, last_counter)


def main():
    args = parse_args()
    from snap7.client import Client

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("snap7").setLevel(logging.WARNING)
    signal.signal(signal.SIGTERM, stop_program)
    signal.signal(signal.SIGINT, stop_program)

    db = open_buffer(args.buffer)
    logger.info("PLC monitoring started")
    try:
        monitor(db, args, Client)
    finally:
        db.close()
        logger.info("PLC monitoring stopped")


if __name__ == "__main__":
    main()
