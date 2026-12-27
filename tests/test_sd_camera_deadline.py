"""Regression tests for the SD camera deadline evidence checker."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.adapters.k210.sd_camera_deadline import (
    FIELDS, FULL_BYTES, FULL_MS, FULL_SUFFIX, LEGACY_SUFFIX, PROFILE_MS, SUFFIX,
    check, check_cold, check_profile, instrument, show,
)


class SdCameraDeadlineTests(unittest.TestCase):
    def setUp(self):
        def row(index, counters):
            ok = index == 3
            return {
                "observation": "Q03SD OBS " + counters,
                "stdout": "Q03SD FRAME 320 240\n" + ("Q03SD SAVED\n" if ok else ""),
                "status": {"runtime_state": 4 if ok else 0, "exit_reason": 1 if ok else 3,
                           "deadline_us": 1000 * index},
            }
        self.report = {"userfs_restored": True, "trials": [
            row(1, "1 1000 1000 1000 0 1000 1 1 1 0 1 0 0 1 1"),
            row(2, "2 2000 2000 2000 2000 2003 1 2 1 0 1 0 0 1 1"),
            row(3, "3 2500 2600 2500 2600 0 1 2 1 1 0 1 1 1 1"),
        ]}

    def test_requires_both_expiries_and_verified_retry(self):
        check(self.report)
        for trial, key, value in ((0, "payloads", 2), (0, "stops", 0), (0, "fired", 999),
                                  (0, "run", 1001), (1, "publish", 2500), (1, "committed", 1),
                                  (1, "freed", 0), (2, "pattern", 0), (2, "removed", 0)):
            event = deepcopy(self.report)
            row = event["trials"][trial]
            fields = row["observation"].split()
            fields[2 + FIELDS.index(key)] = str(value)
            row["observation"] = " ".join(fields)
            with self.subTest(trial=trial, key=key), self.assertRaises(ValueError):
                check(event)

    def timed_report(self):
        report = deepcopy(self.report)
        report["hello"] = {"firmware_version": "1.0.0" + SUFFIX}
        report["cold"] = [{
            "limit_ms": 1800,
            "stdout": "Q03SD FRAME 320 240\nQ03SD SAVED\nQ03SD CLOSE_US 1700\n",
            "status": {"runtime_state": 4, "exit_reason": 1, "started_us": 100, "deadline_us": 1800100},
            "observation": ("Q03SD OBS 3 1800100 1800100 1800100 1800100 0 1 2 1 1 0 1 1 1 1 "
                            "SCAN 2 32256 253 0 32334 32333 2 GROUPS 12 22 40100 TIMES_US 508025 3100 800 1333"),
        }]
        for row, times in zip(report["trials"], ("200 725 0 12", "220 120 780 14", "250 90 810 15"), strict=True):
            row["status"]["started_us"] = 10
            row["observation"] += " SCAN 32334 32334 1 0 32335 32334 2 GROUPS 1 1 200 TIMES_US " + times
        report["trials"][2]["stdout"] += "Q03SD CLOSE_US 200\n"
        return report

    def test_phase_values_are_reconstructed_from_the_device(self):
        report = self.timed_report()
        report["cold"][0]["timings"] = {"search_us": 1}
        out = StringIO()
        with redirect_stdout(out):
            show(report)
        self.assertEqual(report["cold"][0]["timings"],
                         {"search_us": 508025, "write_us": 3100, "publish_us": 800,
                          "client_us": 1333, "close_us": 1700})
        self.assertEqual(report["trials"][0]["timings"]["publish_us"], 0)
        self.assertIn("DATA (forced)", out.getvalue())
        self.assertIn("PUBLISH (forced)", out.getvalue())
        self.assertIn("508025", out.getvalue())
        self.assertIn("retry", out.getvalue())

    def profile(self):
        report = self.timed_report()
        report['measurements'] = [report['cold'][0], report['trials'][2]]
        report['cold'], report['trials'] = [], []
        report['passed'] = False
        for row in report['measurements']:
            row['limit_ms'] = PROFILE_MS
            row['status']['deadline_us'] = row['status']['started_us'] + PROFILE_MS * 1000
        return report

    def test_profile_comparison_cannot_qualify_deadlines(self):
        report = self.profile()
        out = StringIO()
        with redirect_stdout(out):
            show(report)
        self.assertIn("Profile only", out.getvalue())
        self.assertIn("warm", out.getvalue())
        self.assertNotIn("forced", out.getvalue())
        self.assertFalse(report['passed'])
        with self.assertRaises(ValueError):
            check(report)
        for bad in ({"passed": True}, {"userfs_restored": False},
                    {"measurements": report["measurements"][:1]}):
            with self.assertRaises(ValueError):
                check_profile({**report, **bad})

    def full_report(self, sectors=8):
        report = self.profile()
        report.update(full_frame=True, hello={"firmware_version": "1.0.0" + FULL_SUFFIX})
        for row, reads in zip(report["measurements"], (253, 1), strict=True):
            row.update(arm=f"Q03SD ARMED 3 {sectors}", limit_ms=FULL_MS)
            row['status']['deadline_us'] = row['status']['started_us'] + FULL_MS * 1000
            row["stdout"] += "Q03SD SAVE_US 10000000\n"
            fields = row["observation"].split()
            for key, value in (("commands", 225 if sectors == 2 else 113), ("payloads", 451),
                               ("stops", 225 if sectors == 2 else 113)):
                fields[2 + FIELDS.index(key)] = str(value)
            clusters = (451 + sectors - 1) // sectors
            row["observation"] = (" ".join(fields) +
                                  f" CHAIN 230454 {clusters} {clusters} {reads + clusters - 1}")
        return report

    def test_full_bmp_uses_cluster_geometry_and_all_payload_sectors(self):
        self.assertEqual(FULL_BYTES, 230454)
        for sectors in (2, 4, 8, 16, 32, 64, 128):
            report = self.full_report(sectors)
            out = StringIO()
            with self.subTest(sectors=sectors), redirect_stdout(out):
                show(report)
                self.assertIn("320x240 BMP", out.getvalue())
                self.assertIn("22.5 KiB/s", out.getvalue())
                with self.assertRaises(ValueError):
                    check(report)

    def test_full_bmp_rejects_missing_blocks_bad_time_and_partial_cleanup(self):
        for old, new in (("113 451 113", "113 450 113"), ("113 451 113", "113 451 112"),
                         ("230454", "230453"), ("57 57 309", "57 56 309"),
                         ("57 57 309", "56 56 309"), ("57 57 309", "57 57 308")):
            report = self.full_report()
            row = report["measurements"][0]
            self.assertIn(old, row['observation'])
            row['observation'] = row['observation'].replace(old, new)
            with self.subTest(replacement=new), self.assertRaises(ValueError):
                check_profile(report)
        for replacement in ("", "Q03SD SAVE_US 510000", "Q03SD SAVE_US 45000000",
                            "Q03SD SAVE_US 900000\nQ03SD SAVE_US 900001"):
            report = self.full_report()
            row = report["measurements"][0]
            row["stdout"] = row["stdout"].replace("Q03SD SAVE_US 10000000", replacement)
            with self.subTest(time=replacement), self.assertRaises(ValueError):
                check_profile(report)

    def test_scan_limits_are_checked_before_editing_staged_sources(self):
        for ms, sectors in ((0, 32), (81, 32), (40, 0), (40, 33)):
            with self.subTest(ms=ms, sectors=sectors), self.assertRaisesRegex(ValueError, "scan|search"):
                instrument(ROOT / "no-staging", scan_ms=ms, scan_sectors=sectors)

    def test_long_profile_may_renew_requests_only_within_the_run_budget(self):
        report = self.profile()
        row = report["measurements"][0]
        original = row["observation"]
        limits = "1800100 1800100 1800100 1800100"
        row["observation"] = original.replace(limits, "3000000 4200000 4100000 4200000")
        check_profile(report)
        for invalid in ("3000000 4200000 2999999 4200000", "3000000 4200000 4200001 4200000",
                        "3000000 7000101 4100000 7000101"):
            row["observation"] = original.replace(limits, invalid)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                check_profile(report)

    def test_profile_requires_the_same_mount_a_verified_bmp_and_real_timings(self):
        for marker, replacement in [("SCAN 32334", "SCAN 32335"), ("32334 2 GROUPS", "32334 3 GROUPS"),
                                    ("1 1 1 1 SCAN", "1 0 1 1 SCAN"), (" TIMES_US ", " ")]:
            with self.subTest(marker=marker):
                report = self.profile()
                row = report['measurements'][1]
                self.assertIn(marker, row['observation'])
                row['observation'] = row['observation'].replace(marker, replacement)
                with self.assertRaises(ValueError):
                    check_profile(report)
        for name, value in (('limit_ms', 1800), ('stdout', 'Q03SD SAVED\n')):
            report = self.profile()
            report['measurements'][1][name] = value
            with self.assertRaises(ValueError):
                check_profile(report)

    def test_script_close_includes_client_time_once(self):
        report = self.timed_report()
        row = report["trials"][2]
        row["status"]["started_us"] = 1650  # budget exactly equals 250 + 90 + 810 + 200
        check(report)
        for value in ("", "Q03SD CLOSE_US 5", "Q03SD CLOSE_US 201", "Q03SD CLOSE_US abc",
                      "Q03SD CLOSE_US 180\nQ03SD CLOSE_US 200"):
            case = deepcopy(report)
            trial = case["trials"][2]
            trial["stdout"] = trial["stdout"].replace("Q03SD CLOSE_US 200", value)
            with self.subTest(close=value), self.assertRaises(ValueError):
                check(case)

    def test_pre_command_timeout_is_not_a_successful_or_resumable_save(self):
        row = {
            "limit_ms": 1800, "stdout": "Q03SD FRAME 320 240\n",
            "status": {"runtime_state": 0, "exit_reason": 3, "deadline_us": 1800100},
            "observation": ("Q03SD OBS 3 1800100 1800100 0 0 0 0 0 0 0 1 0 0 1 1 "
                            "SCAN 2 32256 253 0 32334 32333 1 GROUPS 13 21 40521 TIMES_US 484103 6 0 7"),
        }
        with self.assertRaisesRegex(ValueError, "before CMD25"):
            check_cold([row], require_success=False)
        self.assertEqual(row["timings"]["write_us"], 6)
        self.assertEqual(row["observed"]["payloads"], 0)

    def test_new_reports_cannot_drop_or_fabricate_phase_times(self):
        for phase_times in (None, "", "12 15 16", "12 15 16 17 18", "12 x 16 17", "12 -1 16 17",
                            "0 15 16 17", "12 0 16 17", "12 15 0 17", "12 15 16 0", "2000 900 100 50"):
            with self.subTest(times=phase_times):
                report = self.timed_report()
                check(report)
                row = report["trials"][2]
                row["observation"] = row["observation"].split(" TIMES_US ")[0]
                if phase_times is not None:
                    row["observation"] += " TIMES_US " + phase_times
                with self.assertRaises(ValueError):
                    check(report)
        report = self.timed_report()
        row = report["trials"][0]
        row["observation"] = row["observation"].replace("725 0 12", "725 1 12")
        with self.assertRaisesRegex(ValueError, "executed operations"):
            check(report)

    def test_incomplete_or_wrong_terminal_state_fails(self):
        for field, value in (("userfs_restored", False), ("trials", self.report["trials"][:2])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                check({**self.report, field: value})
        self.report["trials"][1]["status"]["exit_reason"] = 4
        with self.assertRaises(ValueError):
            check(self.report)

    def test_same_budget_retry_must_resume_at_first_unread_sector(self):
        interrupted = {
            "limit_ms": 1800, "stdout": "Q03SD FRAME 320 240\n",
            "status": {"runtime_state": 0, "exit_reason": 3, "deadline_us": 1800100},
            "observation": "Q03SD OBS 3 1800100 1800100 0 0 0 0 0 0 0 0 0 0 1 0 SCAN 2 128 2 0 256 0 8",
        }
        saved = {
            "limit_ms": 1800, "stdout": "Q03SD FRAME 320 240\nQ03SD SAVED\n",
            "status": {"runtime_state": 4, "exit_reason": 1, "deadline_us": 4000000},
            "observation": "Q03SD OBS 3 4000000 4000000 4000000 4000000 0 1 2 1 1 0 1 1 1 1 SCAN 256 384 2 0 391 390 8",
        }
        self.assertFalse(check_cold([interrupted], require_success=False))
        with self.assertRaises(ValueError):
            check_cold([interrupted])
        self.assertTrue(check_cold([interrupted, saved]))
        for index, old, new in (
            (0, "128 2 0 256", "128 2 0 128"), (0, "1 0 SCAN", "0 0 SCAN"),
            (0, "256 0 8", "256 41 8"), (1, "256 384", "2 128"),
            (1, "384 2 0", "384 2 1"), (1, "390 8", "390 9"),
            (1, "1 1 SCAN", "1 0 SCAN"), (1, "1 2 1", "1 1 1"),
        ):
            rows = deepcopy([interrupted, saved])
            self.assertIn(old, rows[index]["observation"])
            rows[index]["observation"] = rows[index]["observation"].replace(old, new)
            with self.subTest(index=index, value=new), self.assertRaises(ValueError):
                check_cold(rows)
        with self.assertRaises(ValueError):
            check_cold([interrupted, {**saved, "limit_ms": 7000}])

    def test_first_save_profile_and_completion_are_required(self):
        report = self.report
        report["hello"] = {"firmware_version": "1.0.0" + LEGACY_SUFFIX}
        with self.assertRaises(ValueError):
            check(report)
        report["cold"] = [{
            "limit_ms": 1800, "stdout": "Q03SD FRAME 320 240\nQ03SD SAVED\n",
            "status": {"runtime_state": 4, "exit_reason": 1, "deadline_us": 1800100},
            "observation": ("Q03SD OBS 3 1800100 1800100 1800100 1800100 0 1 2 1 1 0 1 1 1 1 "
                            "SCAN 2 32256 253 0 32334 32333 2 GROUPS 12 22 40100"),
        }]
        for row in report["trials"]:
            row["observation"] += " SCAN 32334 32334 1 0 32335 32334 2 GROUPS 1 1 2000"
        check(report)
        self.assertFalse(report["resume_verified"])
        for profile in ("", " GROUPS 7 32 19000", " GROUPS 10 33 8000",
                        " GROUPS 253 25 10", " GROUPS 12 22 0", " GROUPS 2 ? ?"):
            event = deepcopy(report)
            row = event["cold"][0]
            row["observation"] = row["observation"].split(" GROUPS ")[0] + profile
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                check(event)
        report["cold"][0]["status"].update(runtime_state=0, exit_reason=3)
        with self.assertRaises(ValueError):
            check(report)
