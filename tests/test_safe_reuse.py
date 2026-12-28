"""Offline PN-07 controls. These stimuli are never contributed to device reports."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.oracle import progress_bounds, safe_reuse
from conformance.runner import progressive as runner


class SafeReuseTests(unittest.TestCase):
    def setUp(self):
        self.case = runner.read_json(runner.SAFE_REUSE)

    def test_board_specific_requirements(self):
        rows = [r for r in runner.matrix() if r["requirement_id"] == "PPA-11"]
        for board, controls in progress_bounds.RETIREMENT.items():
            target = {"board": board, "extensions": [], "safe_reuse": safe_reuse.domain(self.case, board)}
            ids = set(runner.REUSE_CASES).union(controls)
            observations = [{"id": name, "status": "PASS", "requirements": ()} for name in sorted(ids)]

            def score(config):
                return runner.score_requirements(rows, observations, config)[0]["status"]

            self.assertEqual(score(target), "PASS")
            self.assertEqual(score({"board": board, "extensions": []}), "NOT RUN")
            other = next(b for b in progress_bounds.RETIREMENT if b != board)
            self.assertEqual(score({**target, "board": other}), "NOT RUN")
            for item in observations:
                with self.subTest(board=board, name=item["id"]):
                    item["status"] = "NOT RUN"
                    self.assertEqual(score(target), "NOT RUN")
                    item["status"] = "FAIL"
                    self.assertEqual(score(target), "FAIL")
                    item["status"] = "PASS"

    def test_dma_registers_peer_and_release(self):
        for board, config in self.case["boards"].items():
            for mode, rx in self.case["modes"].items():
                for phase in ("forced", "retry"):
                    verb = ("Q11U" if mode == "uart" else "Q11I") + ("F" if phase == "forced" else "R")
                    header = f"Q11RX {rx['channel']} {rx['bank_words']} 0 0 7 -11 55 "
                    failure, result = ("2 -16 -8 7 0", "1 1 -16 0 4 -8 4 0 1") if phase == "forced" else (
                        "1 -6 -6 7 0", "0 1 0 0 7 -8 7 0 1")
                    rows = [header + failure, "Q11PEER 1 0 4096 1 1 1 7", "Q11END " + result,
                            verb + (" 3 2 3" if config["display_dma"] else " 0 0 0")]
                    args = self.case, board, mode, phase
                    safe_reuse.check_phase(*args, rows)
                    with self.assertRaises(safe_reuse.IncompleteReuseTrace):
                        safe_reuse.check_phase(*args, rows[:-1])
                    for line, row in enumerate(rows):
                        for index in range(1, len(row.split())):
                            with self.subTest(board=board, verb=verb, line=line, index=index):
                                bad = rows.copy()
                                fields = row.split()
                                fields[index] = "-999"
                                bad[line] = " ".join(fields)
                                with self.assertRaises(ValueError):
                                    safe_reuse.check_phase(*args, bad)

    def test_no_late_bytes_after_the_same_ticket_is_reissued(self):
        rows = ["held 1 1 1 0 1 1 3 0", "retire 0 0 1 1 1 2 1 0",
                "reenter 1 1 0 0 0 1 0", "fresh 0 1 1 1 0 3 65 88 89 0 2"]
        safe_reuse.check_mailbox(rows)
        rows[-1] = rows[-1].replace("65 88 89", "65 66 67")
        with self.assertRaises(ValueError):
            safe_reuse.check_mailbox(rows)
