"""Exercise the Cube read-only benchmark without opening a serial port."""

from contextlib import ExitStack, nullcontext, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.adapters.k210 import cube_read_bench as bench


def header(data, address=0):
    return struct.pack("<IIII", 0x52444C48, address, len(data), zlib.crc32(data))


class CubeReadTests(unittest.TestCase):
    def setUp(self):
        self.isp = Mock()
        self.isp.ser.baudrate = 500000

    def test_wire_image_matches_installer_including_padding(self):
        raw = b"cube"
        body = b"\x02" + struct.pack("<I", len(raw)) + raw
        self.assertEqual(bench.boot_region(raw), (body + hashlib.sha256(body).digest()).ljust(4096, b"\0"))
        with self.assertRaises(ValueError):
            bench.boot_region(b"")

    def test_short_final_block_and_verified_digest(self):
        self.isp.ser.read.side_effect = [header(b"abcd"), b"abcd", header(b"ef", 4), b"ef"]
        result = bench.measure(self.isp, b"abcdef", 4, 1)
        self.assertIsNone(result["error"])
        self.assertEqual(result["verified_bytes"], 6)
        self.assertEqual(result["sha256"], hashlib.sha256(b"abcdef").hexdigest())
        self.assertEqual(result["failures"], [])
        self.assertEqual(self.isp.write_packet.call_args_list,
                         [call(bench.hkflash.request(0xDA, struct.pack("<II", *pair)))
                          for pair in [(0, 4), (4, 2)]])

    def test_invalid_frames_do_not_count_as_verified(self):
        for reply, error in [
            ([b""], "short header"),
            ([header(b"abcd", 4), b"abcd"], "unexpected block header"),
            ([header(b"abc"), b"abc"], "unexpected block header"),
            ([header(b"abcd"), b"abc"], "short data"),
            ([header(b"abcd"), b"abce"], "CRC mismatch"),
        ]:
            with self.subTest(error=error):
                self.isp.ser.read.side_effect = reply
                result = bench.measure(self.isp, b"abcd", 4, 1)
                self.assertEqual(result["verified_bytes"], 0)
                self.assertEqual(result["error"], "attempts exhausted")
                self.assertIn(error, result["failures"][0]["reason"])
                self.assertNotIn("sha256", result)
                self.assertNotIn("kib_s", result)
        self.isp.ser.reset_input_buffer.assert_not_called()

    @patch.object(bench.time, "sleep")
    def test_invalid_header_does_not_leave_payload_in_front_of_retry(self, sleep):
        block = b"x" * 8192
        self.isp.ser.read.side_effect = [header(b"x"), block, header(block), block]
        result = bench.measure(self.isp, block, 8192, 4)
        self.assertIsNone(result["error"])
        self.assertEqual(result["failures"], [{"offset": 0, "attempt": 1, "reason": "unexpected block header"}])
        self.assertEqual(self.isp.ser.read.call_args_list, [call(16), call(8192)] * 2)
        self.isp.ser.reset_input_buffer.assert_called_once()

    @patch.object(bench.time, "sleep")
    def test_lost_packet_retries_only_the_failed_block(self, sleep):
        data = b"x" * 4096
        h = header(data, 4096)
        self.isp.ser.read.side_effect = [header(data), data, h, data[:-62], h, data]
        result = bench.measure(self.isp, data * 2, 4096, 4)
        self.assertIsNone(result["error"])
        self.assertEqual(result["failures"], [{"offset": 4096, "attempt": 1, "reason": "short data (4034/4096)"}])
        self.assertEqual(result["sha256"], hashlib.sha256(data * 2).hexdigest())
        self.assertEqual(self.isp.write_packet.call_count, 3)
        self.assertEqual(self.isp.write_packet.call_args_list[1], self.isp.write_packet.call_args_list[2])
        self.isp.ser.reset_input_buffer.assert_called_once()
        sleep.assert_called_once()

    @patch.object(bench.time, "sleep")
    def test_retry_limit_and_wrong_image(self, sleep):
        self.isp.ser.read.side_effect = [header(b"abcd"), b"abcd"] + [b""] * 4
        result = bench.measure(self.isp, b"abcdefgh", 4, 4)
        self.assertEqual(result["verified_bytes"], 4)
        self.assertEqual(len(result["failures"]), 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertNotIn("sha256", result)
        self.isp.ser.read.side_effect = [header(b"wxyz"), b"wxyz"]
        result = bench.measure(self.isp, b"abcd", 4, 4)
        self.assertEqual(result["error"], "image mismatch")
        self.assertEqual(result["failures"], [])
        self.assertNotIn("sha256", result)


class SeriesTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "results.jsonl"
        self.client = Mock()
        self.client.status.return_value.runtime_state = 0
        self.client.list_files.return_value = []
        self.link = Mock()
        self.rom = Mock()
        self.reader = b"test reader"
        self.image = b"installed"
        self.expected = bench.boot_region(self.image)
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(bench, "READER_SHA256", hashlib.sha256(self.reader).hexdigest()))
        stack.enter_context(patch.object(bench, "MODES", ((500000, 4096), (1000000, 8192))))
        stack.enter_context(patch.object(bench.time, "sleep"))
        stack.enter_context(patch.object(bench.hkflash, "require_serial"))
        stack.enter_context(patch.object(bench.hkflash, "connect_bootrom_sipeed_goe"))
        stack.enter_context(patch.object(bench.hkflash, "K210Isp", return_value=self.rom))
        self.flash_id = stack.enter_context(patch.object(bench.hkflash, "slip_read", return_value=bytes.fromhex("ef6018")))
        self.port = stack.enter_context(patch.object(bench.hkflash, "open_runtime_serial",
                                                     return_value=nullcontext(self.link)))
        self.session = stack.enter_context(patch.object(bench.probe, "session",
                                                        return_value=nullcontext((self.client, {}))))
        self.restore = stack.enter_context(patch.object(bench.probe, "restore"))

    def run_series(self, rounds=1):
        return bench.run("test", "1.0.0", self.reader, self.image, rounds, self.output, 1)

    def test_unverified_reader_and_existing_output_never_open_port(self):
        with self.assertRaises(ValueError):
            bench.run("test", "1.0.0", b"other", self.image, 1, self.output)
        for options in ({"mode": (2000000, 1)}, {"attempts": 0}, {"attempts": 5}):
            with self.assertRaises(ValueError):
                bench.run("test", "1.0.0", self.reader, self.image, 1, self.output, **options)
        self.output.write_text("previous", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            self.run_series()
        self.assertEqual(self.output.read_text(encoding="utf-8"), "previous")
        self.session.assert_not_called()
        self.port.assert_not_called()

    def test_busy_board_stays_in_runtime(self):
        self.client.status.return_value.runtime_state = 1
        with self.assertRaisesRegex(ValueError, "idle"):
            self.run_series()
        self.port.assert_not_called()
        self.restore.assert_not_called()

    def test_incomplete_read_preserved_and_next_modes_measured(self):
        self.rom.ser.read.side_effect = [b""] + [header(self.expected), self.expected] * 3
        self.assertFalse(self.run_series(rounds=2))
        records = [json.loads(s) for s in self.output.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(records[0]["files_before"], records[-1]["files_after"])
        self.assertEqual((records[-1]["verified"], records[-1]["planned"]), (3, 4))
        self.assertEqual([r["baud"] for r in records[1:-1]], [500000, 1000000, 1000000, 500000])
        self.assertEqual(records[1]["error"], "attempts exhausted")
        for record in records[2:-1]:
            self.assertEqual(record["sha256"], records[0]["expected_sha256"])
        self.assertEqual(self.rom.memory_write.call_args_list, [call(bench.hkflash.STUB_ADDRESS, self.reader)] * 4)
        self.assertEqual([args.args[0][0] for args in self.rom.write_packet.call_args_list], [0xD7, 0xDA] * 4)
        self.restore.assert_called_once_with("test", bench.BOARD)

    def test_select_one_mode(self):
        self.rom.ser.read.side_effect = [header(self.expected), self.expected] * 2
        self.assertTrue(bench.run("test", "1.0.0", self.reader, self.image, 2, self.output,
                                  mode=(1000000, 8192)))
        self.assertEqual(self.rom.change_baudrate.call_args_list, [call(1000000)] * 2)
        records = [json.loads(s) for s in self.output.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(records[0]["modes"], [[1000000, 8192]])
        self.assertEqual((records[-1]["verified"], records[-1]["planned"]), (2, 2))
        self.restore.assert_called_once()

    def test_serial_disconnect_stops_and_attempts_restore(self):
        self.rom.ser.read.side_effect = OSError("no link")
        with self.assertRaisesRegex(OSError, "no link"):
            self.run_series()
        self.assertEqual(self.port.call_count, 1)
        self.restore.assert_called_once()

    def test_wrong_flash_id_restores_runtime_without_reading(self):
        self.flash_id.return_value = b"bad"
        with self.assertRaisesRegex(ValueError, "flash ID"):
            self.run_series()
        self.rom.ser.read.assert_not_called()
        self.restore.assert_called_once()
        self.assertEqual(self.session.call_count, 2)

    def test_valid_mismatched_data_stops_series_and_restores(self):
        other = bytes(len(self.expected))
        self.rom.ser.read.side_effect = [header(other), other]
        with self.assertRaisesRegex(ValueError, "differs"):
            self.run_series()
        self.assertEqual(self.port.call_count, 1)
        self.restore.assert_called_once()

    def test_unexpected_inventory_change_fails_even_after_complete_reads(self):
        self.rom.ser.read.side_effect = [header(self.expected), self.expected] * 2
        with patch.object(bench.probe, "files", side_effect=[{}, {"new": {}}]):
            with self.assertRaisesRegex(ValueError, "USERFS changed"):
                self.run_series()
        self.restore.assert_called_once()


if __name__ == "__main__":
    unittest.main()
