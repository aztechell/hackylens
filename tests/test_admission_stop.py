"""Admission/STOP checks must distinguish incomplete evidence and actual failures."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.oracle import admission_stop as oracle
from conformance.runner import progressive


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.lines = [
            "Q13 S 1 0 3 0 3 173 0 100 110 7000000 1 0",
            "Q13 N 1 5 4 3 4 5 0 0 -10 -10 -6 500 5 5 1 1",
            "Q13 V 2 1 0 0 0", "Q13 B 3 2 3 1 1 0 3 1 0 0",
            "Q03DISPATCH OBS 1 0 0 0 0 0 0 0 0 0 0 0", "Q13 OUT 0 68690a.", "Q13 END HALT",
        ]

    def test_queued_work_is_still_live_after_stop(self):
        point = oracle.decode(self.lines, "HALT")
        self.assertEqual((point.script.state, point.script.cancelled, point.script.idle), (3, 1, 0))
        self.assertEqual((point.bridge.request, point.bridge.complete, point.worker.pending), (1, 0, 1))
        self.assertEqual(point.output, "hi\n")

    def test_incomplete_uart_responses_are_not_valid_samples(self):
        for index in range(len(self.lines)):
            with self.subTest(index=index), self.assertRaises(oracle.IncompleteAdmissionTrace):
                oracle.decode(self.lines[:index] + self.lines[index+1:], "HALT")
        for invalid in ("Q13 OUT 1 61.", "Q13 OUT 0 f.", "Q13 OUT 0 00"):
            with self.subTest(invalid=invalid), self.assertRaises(oracle.IncompleteAdmissionTrace):
                oracle.decode(self.lines[:5] + [invalid, self.lines[-1]], "HALT")

    def test_cancellation_does_not_excuse_a_late_published_deadline(self):
        p = oracle.decode(self.lines, "HALT")
        d = oracle.Dispatch(2, 1, 2, 0, 4, 1, 0, 0, 1, 7000000, 7000005, 7000000)
        oracle.check_budget({"expired": p._replace(dispatch=d)})
        with self.assertRaisesRegex(ValueError, "published deadline"):
            oracle.check_budget({"expired": p._replace(dispatch=d._replace(published=7000001))})
        with self.assertRaises(oracle.IncompleteAdmissionTrace):
            oracle.check_budget({"expired": p._replace(dispatch=d._replace(ticket=0))})

    def test_both_physical_and_controlled_faults_are_mandatory(self):
        row = next(r for r in progressive.matrix() if r["requirement_id"] == "PPA-13")
        base = progressive.COMPLETION_CASES[("PPA-13", "PN-06")]
        for group in (progressive.COMPLETION_CASES, progressive.ALTERNATIVE_CASES):
            cases = set(base + group[("PPA-13", "PN-07")])
            self.assertTrue({oracle.ADMISSION, oracle.STOP, "wdt1-pinned-script-recovery",
                             "timer-overrun-unwinds", "script-stop-waits-for-consumer-before-unwind"} <= cases)

            def result(missing=None, bad=None):
                checks = [{"id": name, "status": "FAIL" if name == bad else "PASS",
                           "requirements": ("PPA-13",)} for name in cases if name != missing]
                return progressive.score_requirements([row], checks, {"extensions": ["Recovery"]})[0]["status"]

            self.assertEqual(result(), "PASS")
            for case in cases:
                with self.subTest(case=case):
                    self.assertEqual(result(missing=case), "NOT RUN")
                    self.assertEqual(result(bad=case), "FAIL")
