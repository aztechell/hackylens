"""No COM port is required. Check actual providers and incomplete or contradictory evidence."""

import base64
import shutil
import struct
import sys
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.adapters.k210 import progress_bounds as collector
from conformance.oracle import display_dual_execution as display, progress_bounds as bounds
from conformance.runner import progressive as runner


class ProgressBoundsTests(unittest.TestCase):
    def test_coverage_requires_both_scenarios_and_matching_peripherals(self):
        case = runner.read_json(runner.PROGRESS_BOUNDS)
        rows = [r for r in runner.matrix() if r["requirement_id"] == "PPA-12"]
        for board, required in bounds.RETIREMENT.items():
            target = {"board": board, "extensions": [],
                      "progress_bounds": {"workload": case["workload"], "operations": case["operations"]}}
            ids = set().union(*runner.PROGRESS_CASES.values(), required)
            observations = [{"id": name, "requirements": ("PPA-12",), "status": "PASS"} for name in sorted(ids)]
            report = runner.score_requirements(rows, observations, target)[0]
            self.assertEqual(report["status"], "PASS")
            self.assertEqual(report["progress_domain"], target["progress_bounds"])
            self.assertEqual(set(report["completed_by"]), {"PN-06", "PN-07"})
            for observation in observations:
                with self.subTest(board=board, missing=observation["id"]):
                    observation["status"] = "NOT RUN"
                    self.assertEqual(runner.score_requirements(rows, observations, target)[0]["status"], "NOT RUN")
                    observation["status"] = "PASS"
            self.assertEqual(runner.score_requirements(rows, observations, {"board": board})[0]["status"], "NOT RUN")
            self.assertEqual(runner.score_requirements(rows, observations, dict(target, board="unknown"))[0]["status"],
                             "NOT RUN")
            observations.append({"id": "other-terminal-failure", "requirements": ("PPA-12",), "status": "FAIL"})
            self.assertEqual(runner.score_requirements(rows, observations, target)[0]["status"], "FAIL")

    @unittest.skipUnless(shutil.which("gcc"), "host compiler unavailable")
    def test_time_and_binding_faults_are_observable(self):
        case = runner.read_json(runner.PROGRESS_BOUNDS)
        payload = collector.capture(ROOT, case)
        self.assertEqual(payload["constants"], case["constants"])
        values = {}
        for line in payload["lines"]:
            kind, name, *items = line.split()
            self.assertNotIn((kind, name), values)
            values[kind, name] = list(map(int, items))
        bounds.check_clock(case, values)
        bounds.check_handoff(case, values)
        changes = [
            ("clock", "frozen", 10, 0), ("clock", "backward", 4, 0), ("clock", "cancel", 6, 2),
            ("clock", "earlier", 7, 12000), ("request", "short", 3, 501200),
            ("request", "at-limit", 6, 1), ("request", "expired", 7, 1),
            ("request", "stop", 9, 0), ("request", "invalid", 5, 4),
            ("request", "display", 4, 650000), ("request", "i2c-wire", 4, 350000),
            ("request", "uart", 4, 809534), ("partial", "invalid", 2, 1),
            ("partial", "expired", 4, 2), ("partial", "expired", 8, ord("B")),
            ("retire", "failures", 4, -15), ("retire", "failures", 7, 510000),
            ("retire", "failures", 10, 0),
        ]
        for kind, name, field, replacement in changes:
            bad = values[kind, name].copy()
            bad[field] = replacement
            check = bounds.check_clock if kind == "clock" else bounds.check_handoff
            with self.subTest(kind=kind, name=name, field=field), self.assertRaises(ValueError):
                check(case, {**values, (kind, name): bad})


class DisplayRouteTests(unittest.TestCase):
    def test_fixture_does_not_change_the_shared_sky_glide_operations(self):
        camera = runner.read_json(runner.SKY_DECLARATION)
        alternative = runner.read_json(runner.DISPLAY_DECLARATION)
        self.assertEqual(camera["required_traces"][0], "camera-dual-execution")
        camera["required_traces"][0] = display.OBSERVATION
        self.assertEqual(camera, alternative)
        groups = runner.DISPLAY_ROUTES
        self.assertEqual(set(groups), {(name, "PN-01") for name in ("PPA-01", "PPA-02", "PPA-14")})
        for group in groups.values():
            self.assertTrue({display.OBSERVATION, "sky-glide-on-target", "k210-display-correspondence",
                             "k210-time-correspondence", "k210-sky-glide-configuration"} <= set(group))

    def test_native_lcd_frame_needs_both_data_integrity_and_the_scene(self):
        case = runner.read_json(runner.DISPLAY_DUAL)
        for board, (width, height) in case["dimensions"].items():
            size = 54 + 3 * width * height
            bmp = bytearray(size)
            struct.pack_into("<2sI4xIIiiHHI", bmp, 0, b"BM", size, 54, 40, width, height, 1, 24, 0)
            for x, y, value in case["scene_rgb565"]:
                pixel = int(value, 16)
                offset = 54 + 3 * ((height - y - 1) * width + x + (width - 240) // 2)
                bmp[offset:offset + 3] = bytes([(pixel & 31) << 3, ((pixel >> 5) & 63) << 2, (pixel >> 11) << 3])
            event = {"app": "sky-glide", "image_sha256": "f"*64, "launch": "HKAPP OK",
                     "stopped": "[SHELL] screen MENU item=SKY GLIDE",
                     "header": f"HKSHOT BEGIN BMP24 {width} {height} {size}",
                     "footer": f"HKSHOT END {zlib.crc32(bmp):08X}",
                     "bmp_zlib": base64.b64encode(zlib.compress(bmp)).decode()}
            display.check_frame(event, case, board, "f"*64)
            bmp[offset] ^= 8
            event["bmp_zlib"] = base64.b64encode(zlib.compress(bmp)).decode()
            with self.assertRaises(display.Incomplete):
                display.check_frame(event, case, board, "f"*64)
            event["footer"] = f"HKSHOT END {zlib.crc32(bmp):08X}"
            with self.assertRaisesRegex(ValueError, "scene"):
                display.check_frame(event, case, board, "f"*64)
