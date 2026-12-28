"""Negative controls for paired display observations and HMPY stream collection."""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.adapters.k210 import run_output
from conformance.oracle import sky_glide, sky_glide_semantics
from conformance.runner import progressive
from conformance.runner.run import read_json
from hmpy_client import HmpyEvent
from hmpy_protocol import MessageType


class SkyGlideTests(unittest.TestCase):
    case = read_json(progressive.SKY_GLIDE)

    def test_closed_form_covers_scoring_collision_hold_and_restart(self):
        for index, values in self.case["checks"].items():
            self.assertEqual(sky_glide.expected(self.case, int(index)), tuple(values))
        for frame in range(1, 223):
            self.assertEqual(sky_glide.expected(self.case, frame), sky_glide.expected(self.case, frame + 128))

    def make_run(self):
        lines = []
        for i in range(self.case["frames"]):
            y, gate, score, phase = sky_glide.expected(self.case, i + 1)
            bar = "f9cb" if phase == "crashed" else "4fff"
            digit = "112b" if score else "f7ff"
            lines.append(f"Q03F {i} 1 {min(77, i % 128):08x} {y} {gate} {digit} {bar}")
        return {"route": "native", "frames": lines, "end": "Q03SKY END 350 0 0 240 240"}

    def test_detects_a_single_bad_lcd_sample_failed_transfer_or_missing_page(self):
        run = self.make_run()
        self.assertEqual(len(sky_glide.frames(self.case, run, "sipeed-maix-cube")), 350)
        for field, replacement in [(1, "2"), (2, "12345678"), (3, "0"), (4, "1"),
                                   (5, "f7ff"), (6, "4fff")]:
            changed = deepcopy(run)
            fields = changed["frames"][77].split()
            fields[field + 1] = replacement
            changed["frames"][77] = " ".join(fields)
            with self.subTest(field=field), self.assertRaises(ValueError):
                sky_glide.frames(self.case, changed, "sipeed-maix-cube")
        for end in ("349 0 0 240 240", "350 0 1 240 240", "350 1 0 240 240", "350 0 0 320 240"):
            with self.assertRaises(ValueError):
                sky_glide.frames(self.case, {**run, "end": "Q03SKY END " + end}, "sipeed-maix-cube")
        run["frames"].pop(0)
        with self.assertRaises(sky_glide.IncompleteSkyTrace):
            sky_glide.frames(self.case, run, "sipeed-maix-cube")

    def test_declared_screen_bytes_and_time_have_independent_expectations(self):
        # Golden samples from completed LCD transfers at the score, wrap and crash.
        anchors = {240: ("cbeb4cd1", "d335004c", "1f8de983", "702ee2c9", "70d78ae5"),
                   320: ("cf5356a6", "50f540e2", "446e7b6c", "769b0d91", "5a2c0d93")}
        for width, samples in anchors.items():
            for frame, crc in zip((1, 52, 65, 66, 78), samples, strict=True):
                with self.subTest(width=width, frame=frame):
                    self.assertEqual(sky_glide_semantics.panel_crc(self.case, width, frame), crc)
        stream = self.make_run()["frames"]
        cycle = [sky_glide_semantics.panel_crc(self.case, 240, i + 1) for i in range(128)]
        runs = []
        for index, route in enumerate(self.case["routes"]):
            lines = []
            for i, line in enumerate(stream):
                words = line.split()
                words[2] = "1" if route == "native" else "2"
                words[3] = cycle[i % 128]
                lines.append(" ".join(words))
            t = 1000 * (index + 1)
            runs.append({"route": route, "frames": lines, "result": f"SG BURST {t} {t + 500} 300",
                         "terminal": {"started_us": t - 1, "heartbeat_us": t + 501, "deadline_us": t + 600}})
        sky_glide_semantics.check_effects(self.case, runs, 240)
        for test in ("same wrong bytes", "late finish", "clock regression"):
            changed = deepcopy(runs)
            if test == "same wrong bytes":
                for run in changed:
                    for i in range(0, 350, 128):
                        run["frames"][i] = run["frames"][i].replace(cycle[0], "00000000")
            elif test == "late finish":
                changed[1]["terminal"]["heartbeat_us"] = 2499
            else:
                changed[-1]["result"] = runs[0]["result"]
            with self.subTest(test=test), self.assertRaises(ValueError):
                sky_glide_semantics.check_effects(self.case, changed, 240)

    def test_pn02_semantics_requires_every_physical_and_declaration_check(self):
        required = progressive.COMPLETION_CASES["PPA-03", "PN-02"]
        checks = [{"id": key, "status": "PASS", "requirements": ["PPA-03"]} for key in required]
        def verdict(evidence, target):
            rows = progressive.score_requirements(progressive.matrix(), evidence, target)
            return next(row for row in rows if row["id"] == "PPA-03")
        target = {"extensions": []}
        self.assertEqual(verdict(checks, None)["status"], "NOT RUN")
        domain = verdict(checks, target)["matched_service_domain"]
        self.assertEqual(domain["shared_operations"], read_json(progressive.SKY_DECLARATION)["shared_operations"])
        for missing in required:
            with self.subTest(missing=missing):
                partial = [item for item in checks if item["id"] != missing]
                self.assertEqual(verdict(partial, target)["status"], "NOT RUN")
        checks[0]["status"] = "FAIL"
        self.assertEqual(verdict(checks, target)["status"], "FAIL")

    def test_incomplete_routes_or_host_observations_cannot_complete_a_pair(self):
        rows = progressive.matrix()

        def score(ids, target=None, failed=()):
            evidence = [{"id": case, "status": "FAIL" if case in failed else "PASS",
                         "requirements": ["PPA-05", "PPA-06"]} for case in ids]
            return {r["id"]: r["status"] for r in progressive.score_requirements(rows, evidence, target)}

        target = {"extensions": []}
        pair = ["sky-glide-on-target"]
        self.assertEqual(score(pair)["PPA-06"], "NOT RUN")
        self.assertEqual(score(pair, target)["PPA-06"], "PASS")
        for key in ("PPA-02", "PPA-03", "PPA-08", "PPA-14"):
            self.assertEqual(score(pair, target)[key], "NOT RUN")
        self.assertEqual(score(["object-gate-on-target"], target)["PPA-06"], "NOT RUN")
        self.assertEqual(score(pair + ["object-gate-on-target"], target,
                               ["object-gate-on-target"])["PPA-06"], "FAIL")
        self.assertEqual(score(pair + ["sky-glide-k210-portability"], target)["PPA-08"], "PASS")

    def test_traceback_can_arrive_after_terminal_state(self):
        status = SimpleNamespace(run_id=8, runtime_state=5, output_pending=6, output_dropped=0)
        client = SimpleNamespace(events=[HmpyEvent(MessageType.STDOUT, 7, data=b"unrelated"),
                                         HmpyEvent(MessageType.STDOUT, 8, data=b"abc"),
                                         HmpyEvent(MessageType.STDERR, 8, data=b"system log")])
        client.poll = lambda duration: client.events.append(HmpyEvent(MessageType.STDOUT, 8, 3, b"def"))
        with patch.object(run_output, "observe", return_value=status):
            self.assertEqual(run_output.terminal_output(client, 8, 1), (status, "abcdef"))
            status.output_dropped = 1
            with self.assertRaises(RuntimeError):
                run_output.terminal_output(client, 8, 1)


if __name__ == "__main__":
    unittest.main()
