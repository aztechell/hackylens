"""Run the focused draft tests without rescoring published v0.1 bundles."""

from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.adapters.k210.collect import (LIFECYCLE_LINKER_FLAGS, LIFECYCLE_SOURCES,
                                               compile_trace)
from conformance.oracle.revision_v02 import (completed_stop_repeat, conflicting_operation, launcher_pins,
                                              retirement)


RUNTIME = "firmware/src/app_runtime/runtime.c"


class RetirementV02Tests(unittest.TestCase):
    def test_live_retirement_and_negative_controls(self):
        cc = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc")
        self.assertIsNotNone(cc, "A host C compiler is required")
        includes = tuple(ROOT / name for name in ("firmware/include", "firmware/src/capabilities",
                                                   "firmware/src/app_runtime", "sdk/include", "tests"))
        sources = [ROOT / "conformance/adapters/k210/retirement_v02_trace.c",
                   *(ROOT / name for name in LIFECYCLE_SOURCES[1:])]
        flags = ["-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", *LIFECYCLE_LINKER_FLAGS]
        with TemporaryDirectory(prefix="hackylens-v02-retirement-") as directory:
            scratch = Path(directory)
            executable = scratch / ("probe.exe" if os.name == "nt" else "probe")
            compile_trace(cc, flags, executable, includes, sources)

            def capture(case):
                output = subprocess.check_output([str(executable), case], text=True, timeout=10)
                return [json.loads(line) for line in output.splitlines()]

            stock = capture("fault")
            retirement(stock, fault=True)
            retirement(capture("success"), fault=False)

            # Move only private registration clearing. Both implementations must
            # have the same observable closing behavior under the draft rule.
            source = (ROOT / RUNTIME).read_text(encoding="utf-8")
            clear = "    runtime->active_epoch = 0U;\n    memset(runtime->pending_wakeups, 0, sizeof(runtime->pending_wakeups));\n"
            boundary = "    result = runtime->first_error;\n    invalidate_instance(runtime);"
            self.assertEqual((source.count(clear), source.count(boundary)), (1, 1))
            relocated = scratch / "runtime.c"
            relocated.write_text(source.replace(clear, "").replace(boundary, clear + boundary), encoding="utf-8")
            compile_trace(cc, flags, executable, includes,
                          [relocated if item == ROOT / RUNTIME else item for item in sources])
            self.assertEqual(capture("fault"), stock)

        late = deepcopy(stock)
        delivered = next(event for event in late if event["event"] == "delivery" and event["phase"] == "stop")
        delivered.update(outcome="success", callbacks=1, state_changed=True)
        with self.assertRaisesRegex(ValueError, "old completion"):
            retirement(late, fault=True)
        omitted = [event for event in stock if not (event["event"] == "provider_retire" and event["capability"] == "link")]
        with self.assertRaisesRegex(ValueError, "each held resource"):
            retirement(omitted, fault=True)
        premature = deepcopy(stock)
        claim = next(event for event in premature if event["event"] == "scope_claim"
                     and event["phase"] == "reuse" and event["capability"] == "light-base")
        claim.update(outcome="success", granted=True)
        with self.assertRaisesRegex(ValueError, "Unsafe reuse"):
            retirement(premature, fault=True)


class AmendmentOracleTests(unittest.TestCase):
    def test_repeat_stop_checks_observable_effects(self):
        sample = {"repeat_jobs": 0, "repeat_releases": 0, "repeat_effects": 0,
                  "old_result_after_repeat": False, "old_result_after_reopen": False,
                  "fresh_result_after_reopen": True, "epoch_changed": True}
        self.assertEqual(completed_stop_repeat(sample), "PASS")
        self.assertEqual(completed_stop_repeat({**sample, "repeat_releases": 1}), "FAIL")
        self.assertEqual(completed_stop_repeat({**sample, "old_result_after_reopen": True}), "FAIL")
        self.assertEqual(completed_stop_repeat({**sample, "fresh_result_after_reopen": False}), "FAIL")
        sample.pop("repeat_effects")
        self.assertEqual(completed_stop_repeat(sample), "NOT RUN")

    def test_launcher_eligibility_and_reachability(self):
        self.assertEqual(launcher_pins(promised=False, stored=None, reachable=None), "NOT APPLICABLE")
        self.assertEqual(launcher_pins(promised=True, stored=8, reachable=6), "FAIL")
        self.assertEqual(launcher_pins(promised=True, stored=8, reachable=8), "PASS")
        self.assertEqual(launcher_pins(promised=True, stored=8, reachable=None), "NOT RUN")

    def test_claims_require_a_binding_rule_and_observe_effects(self):
        self.assertEqual(conflicting_operation(rule=None, outcome="success", changed=True), "NOT RUN")
        self.assertEqual(conflicting_operation(rule="conflict", outcome="busy", changed=False), "PASS")
        self.assertEqual(conflicting_operation(rule="conflict", outcome="busy", changed=True), "FAIL")
        self.assertEqual(conflicting_operation(rule="conflict", outcome="busy", changed=False, partial_claim=True), "FAIL")
        self.assertEqual(conflicting_operation(rule="conflict", outcome="busy", changed=None), "NOT RUN")
        self.assertEqual(conflicting_operation(rule="conflict", outcome="io", changed=False), "FAIL")
        self.assertEqual(conflicting_operation(rule="conflict", outcome="invalid_state", changed=False,
                                               rejection="invalid_state"), "PASS")
        compatible = {"rule": "compatible", "outcome": "success", "changed": True}
        self.assertEqual(conflicting_operation(**compatible), "NOT RUN")
        self.assertEqual(conflicting_operation(**compatible, held_frame_preserved=False), "FAIL")
        self.assertEqual(conflicting_operation(**compatible, held_frame_preserved=True), "PASS")


if __name__ == "__main__":
    unittest.main()
