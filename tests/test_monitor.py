import struct
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import monitor


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "test.db"
        self.db = monitor.open_buffer(self.path)
        self.args = SimpleNamespace(
            send=True,
            plc_host="192.0.2.10",
            rack=0,
            slot=1,
            db_number=1,
            resistance_offset=2,
            counter_offset=8,
            server_url="https://example.com/measurements",
            product_id="demo",
            product_param="product_id",
            value_param="resistance",
        )
        self.stats = {"measurements": 0, "uploaded": 0, "failed": 0, "invalid": 0}

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_reads_s7_values(self):
        plc_bytes = bytearray(10)
        struct.pack_into(">f", plc_bytes, 2, 123.5)
        struct.pack_into(">h", plc_bytes, 8, 42)
        plc = Mock()
        plc.db_read.return_value = plc_bytes

        self.assertEqual(monitor.read_measurement(plc, self.args), (42, 123.5))
        plc.db_read.assert_called_once_with(1, 0, 10)

    def test_buffer_survives_reopen(self):
        record_id = monitor.buffer_measurement(self.db, 1, 123.45)
        self.db.close()
        self.db = monitor.open_buffer(self.path)
        row = self.db.execute("SELECT counter, resistance FROM pending_measurements WHERE id = ?", (record_id,)).fetchone()
        self.assertEqual(row, (1, 123.45))
        self.assertEqual(monitor.pending_count(self.db), 1)

    def test_buffer_limit_is_configured(self):
        pages = self.db.execute("PRAGMA max_page_count").fetchone()[0]
        page_size = self.db.execute("PRAGMA page_size").fetchone()[0]
        self.assertLessEqual(pages * page_size, monitor.BUFFER_LIMIT)
        self.assertGreater(monitor.buffer_size(self.db), 0)

    @patch("monitor.send_measurement")
    def test_successful_upload_removes_buffered_measurement(self, send):
        def check_stored_before_sending(args, resistance):
            self.assertEqual(monitor.pending_count(self.db), 1)
            self.assertEqual(resistance, 123.46)

        send.side_effect = check_stored_before_sending
        monitor.process_measurement(self.db, self.args, self.stats, 7, 123.456)
        self.assertEqual(monitor.pending_count(self.db), 0)
        self.assertEqual(self.stats["uploaded"], 1)
        self.assertEqual(self.stats["measurements"], 1)

    @patch("monitor.send_measurement")
    def test_failed_upload_keeps_measurement(self, send):
        send.side_effect = subprocess.TimeoutExpired("curl", 5)
        monitor.process_measurement(self.db, self.args, self.stats, 9, 123.456)
        self.assertEqual(monitor.pending_count(self.db), 1)
        self.assertEqual(self.stats["failed"], 1)
        row = self.db.execute("SELECT counter, resistance FROM pending_measurements").fetchone()
        self.assertEqual(row, (9, 123.46))

    @patch("monitor.send_measurement")
    def test_invalid_measurement_is_not_uploaded(self, send):
        for value in (float("nan"), float("inf"), -float("inf")):
            monitor.process_measurement(self.db, self.args, self.stats, 2, value)
        send.assert_not_called()
        self.assertEqual(monitor.pending_count(self.db), 0)
        self.assertEqual(self.stats["invalid"], 3)

    @patch("monitor.send_measurement")
    def test_test_mode_does_not_send_or_store(self, send):
        self.args.send = False
        monitor.process_measurement(self.db, self.args, self.stats, 3, 123.45)
        send.assert_not_called()
        self.assertEqual(monitor.pending_count(self.db), 0)
        self.assertEqual(self.stats["measurements"], 1)

    @patch("monitor.subprocess.run")
    def test_server_confirmation_with_html(self, curl):
        curl.return_value = SimpleNamespace(stdout='<html>saved</html>{"success":true}')
        monitor.send_measurement(self.args, 123.45)
        command = curl.call_args.args[0]
        self.assertIn("product_id=demo", command)
        self.assertIn("resistance=123.45", command)
        self.assertIn(self.args.server_url, command)

    @patch("monitor.subprocess.run")
    def test_missing_or_negative_confirmation(self, curl):
        for response in ('<html>no result</html>', '{"success":false}'):
            curl.return_value = SimpleNamespace(stdout=response)
            with self.assertRaises(RuntimeError):
                monitor.send_measurement(self.args, 123.45)

    @patch("monitor.send_measurement")
    def test_prior_failed_measurement_is_not_replayed(self, send):
        send.side_effect = [RuntimeError("not confirmed"), None]
        monitor.process_measurement(self.db, self.args, self.stats, 3, 10.0)
        monitor.process_measurement(self.db, self.args, self.stats, 4, 10.0)
        rows = self.db.execute("SELECT counter FROM pending_measurements").fetchall()
        self.assertEqual(rows, [(3,)])
        self.assertEqual(send.call_count, 2)

    def test_uploads_disabled_by_default(self):
        cli = ["monitor.py", "--plc-host", "192.0.2.10", "--rack", "0", "--slot", "1",
               "--db-number", "1", "--resistance-offset", "2", "--counter-offset", "8"]
        with patch.object(sys, "argv", cli):
            args = monitor.parse_args()
        self.assertFalse(args.send)
        self.assertIsNone(args.server_url)
        self.assertIsNone(args.product_id)

    @patch("monitor.read_measurement")
    @patch("monitor.wait")
    @patch("monitor.process_measurement")
    def test_counter_change_and_reconnection(self, process, wait, read):
        monitor.running = True
        first_plc, second_plc = Mock(), Mock()
        factory = Mock(side_effect=[first_plc, second_plc])
        read.side_effect = [(20, 1.0), (20, 1.0), OSError("offline"), (20, 1.0), (21, 2.0)]

        def stop_after_change(seconds):
            if read.call_count >= 5:
                monitor.running = False

        wait.side_effect = stop_after_change
        try:
            monitor.monitor(self.db, self.args, factory)
        finally:
            monitor.running = True

        self.assertEqual(factory.call_count, 2)
        first_plc.disconnect.assert_called_once()
        second_plc.disconnect.assert_called_once()
        process.assert_called_once()
        self.assertEqual(process.call_args.args[-2:], (21, 2.0))
        self.assertIn(unittest.mock.call(monitor.RECONNECT_DELAY), wait.call_args_list)


if __name__ == "__main__":
    unittest.main()
