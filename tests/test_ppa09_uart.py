"""PPA-09 log presentation without a serial device or a qualification bundle."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import ppa09_uart as uart


ERROR = b'Traceback (most recent call last):\n  File "<stdin>", in <module>\nRuntimeError: binding busy\n'
WIRE = "Q9 TEXT " + ERROR.hex() + "."
STATUS = "Q9 STATUS 6 5 4 92 0 200 1 47863947 47885792 54863727 0"
DISPLAY = WIRE + " 'RuntimeError: binding busy'"


def run_cli(*paths, stdin=""):
    return subprocess.run([sys.executable, "-I", "-B", str(ROOT / "tools/ppa09_uart.py"), *paths],
                          input=stdin, text=True, capture_output=True, timeout=10)


class UartTests(unittest.TestCase):
    def test_live_output_preserves_other_fields_and_lines(self):
        before = "OPEN HKAPP OK\nREAD " + STATUS + " Q9 OUT 92 92 0 3817186573 92 3817186573 0 "
        after = " Q9 RPC 6 24576 131072\n"
        result = run_cli(stdin=before + WIRE + after)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, before + DISPLAY + after)

    def test_invalid_or_unrelated_data_passes_through(self):
        for raw in ("Q9 TEXT 0.", "Q9 TEXT ff", "Q9 TEXT 0z.", "Q9 TEXT .", "Q9 TEXT 12.34",
                    "Q9 TEXT " + "ff" * 256 + ".", "Q9 RPC 6 24576", "XQ9 TEXT 61."):
            with self.subTest(raw=raw):
                self.assertEqual(uart.annotate(raw), raw)

    def test_utf8_and_control_characters_stay_on_one_line(self):
        msg = "занято\n\x1b[31m"
        row = "Q9 TEXT " + msg.encode().hex() + "."
        self.assertEqual(uart.annotate(row), row + r" 'занято\n\x1b[31m'")
        self.assertTrue(uart.annotate("Q9 TEXT ff.").startswith("Q9 TEXT ff. "))

    def test_saved_logs_and_records_are_read_only(self):
        record = {"board": "sen", "event": "resource_budgets", "steps": [
            {"command": "READ", "rows": [STATUS, "Q9 END READ"]},
            {"command": "READ", "rows": [STATUS, WIRE, "Q9 END READ"]}]}
        with tempfile.TemporaryDirectory() as tmp:
            files = {Path(tmp) / "capture.log": WIRE + "\n",
                     Path(tmp) / "capture.json": json.dumps(record, indent=2),
                     Path(tmp) / "trace.jsonl": json.dumps(record) + "\n\n" + json.dumps({**record, "board": "cube"})}
            for path, data in files.items():
                path.write_bytes(data.encode())
            result = run_cli(*files)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), [DISPLAY, "sen run=6 " + DISPLAY,
                                                         "sen run=6 " + DISPLAY, "cube run=6 " + DISPLAY])
            for path, data in files.items():
                self.assertEqual(path.read_bytes(), data.encode())

    def test_unrelated_trace_is_reported(self):
        with self.assertRaisesRegex(ValueError, "resource_budgets"):
            list(uart.trace_rows({"event": "safe_reuse"}))
