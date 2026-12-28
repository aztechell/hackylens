"""PN-06 must prove both bounds and reuse. No device or private trace needed."""
from pathlib import Path
import sys
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.oracle import resource_budgets as budgets
from conformance.runner import progressive as runner


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.case = runner.read_json(runner.RESOURCE_BUDGETS)

    def test_limits_and_offsets(self):
        extra = self.case["additional"]
        scratch, model, camera = (budgets.contents(i, extra) for i in (1, 2, 3))
        self.assertEqual(scratch[1:3], (zlib.crc32(b"Q"*614400), zlib.crc32(b"b"*655360)))
        self.assertEqual(model[-1], zlib.crc32(b"\x85"*1518080))
        self.assertNotEqual(model[3], camera[3])
        self.assertEqual(camera[-1], 0)

    def test_overflow_requires_reported_drop_and_retained_bytes(self):
        data = b"0123456789abcdef"*273+b"\n"
        crc = zlib.crc32(data[-4096:])
        rows = ["Q9 STATUS 4 4 1 4096 273 30 1 1 20 7000001 0",
                f"Q9 OUT 4096 4369 273 {crc} 4096 {crc} 0",
                "Q9 RPC 4 24576 131072 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 2560", "native"]
        budgets.check_output(rows, "WRAP", True, 4, 30, 2560)
        for source, old, new in [(0," 273 "," 0 "),(1,str(crc),"42"),(2,"24576","8192"),(2,"2560","16000")]:
            bad = list(rows)
            bad[source] = bad[source].replace(old,new)
            with self.subTest(new=new), self.assertRaises(ValueError):
                budgets.check_output(bad, "WRAP", True, 4, 30, 2560)

    def test_busy_is_only_valid_during_a_conflict(self):
        self.assertTrue(budgets.expected_output("PANEL", True, b"").endswith(b"binding busy\n"))
        self.assertEqual(budgets.expected_output("PANEL", False, b""), b"full\npresented\n")
        with self.assertRaises(ValueError):
            budgets.expected_output("STACK", True, b"depth 192 maximum recursion depth exceeded\nrecovered 3\n")

    def test_each_prerequisite_is_required(self):
        row = next(r for r in runner.matrix() if r["requirement_id"] == "PPA-09")
        names = runner.COMPLETION_CASES[("PPA-09","PN-06")]
        self.assertTrue({budgets.DEVICE, budgets.HOST, "persisted-launcher-boundary",
                         "k210-display-limits", "k210-micropython-pressure"} <= set(names))
        self.assertEqual(len(set(names)), len(names))
        checks = [{"id": name, "status":"PASS", "requirements":("PPA-09",)} for name in names]
        def status(items):
            return runner.score_requirements([row], items, {"extensions":[]})[0]["status"]
        self.assertEqual(status(checks), "PASS")
        for index,name in enumerate(names):
            with self.subTest(name=name):
                self.assertEqual(status(checks[:index] + checks[index+1:]), "NOT RUN")
                self.assertEqual(status([{**c, "status":"FAIL"} if c["id"]==name else c for c in checks]), "FAIL")
