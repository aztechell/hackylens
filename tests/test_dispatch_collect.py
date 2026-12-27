"""Exercise the real dispatch assertions with a local HMPY/serial fixture."""
from contextlib import nullcontext, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.adapters.k210 import dispatch_collect as series

probe = series.probe


class DispatchCollectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / series.REPORT
        board = "huskylens-sen0305"
        image = self.root / "full.bin"
        elf = self.root / "release.elf"
        diag = self.root / probe.IMAGE
        for file in (image, elf, diag):
            file.write_bytes(file.name.encode())
        image_hash = probe.binary_digest(image)
        probe.write_json(image.with_suffix(".attestation.json"), {
            "board_id": board, "firmware_version": "1", "image": {"sha256": image_hash}})
        probe.write_json(self.root / "image.json", {
            "board": board, "image": str(image), "elf": str(elf), "image_sha256": image_hash,
            "firmware_source_diff_sha256": "change"})
        probe.write_json(self.root / "dispatch-build.json", {
            "image_sha256": image_hash, "diagnostic_sha256": probe.binary_digest(diag),
            "release_elf_sha256": probe.binary_digest(elf)})

        self.client = Mock()
        self.client.status.return_value.runtime_state = 0
        self.client.read_file.return_value = probe.SOURCE
        self.client.list_files.side_effect = lambda: [SimpleNamespace(name=self.client.upload.call_args.args[0])]
        self.after = {}
        self.mode = None
        self.order = []
        self.snapshots = {}
        self.fail_retry = False
        self.disconnect = None
        self.obs = {1: "1 1 3 0 4 1 0 0 1 0 100 200",
                    2: "2 1 2 0 4 1 0 0 1 350 360 350",
                    3: "3 1 2 0 4 1 0 0 1 500 510 500"}
        self.restore = Mock()
        serial = Mock()
        serial.open_runtime_serial.return_value = nullcontext(object())
        self.mocks = patch.multiple(
            probe, session=lambda *_: nullcontext((self.client, {})), files=Mock(side_effect=[{}, self.after]),
            load_ram=Mock(), hkflash=serial, open_device=lambda *_: (self.client, {"board": board}),
            trial=self.trial, command=self.command, restore=self.restore)
        self.mocks.start()
        self.addCleanup(self.mocks.stop)

    def command(self, link, text, pattern):
        if text.endswith(" OBS"):
            return ["Q03DISPATCH OBS " + self.obs[self.mode]]
        phase = text.split()[-1]
        self.snapshots[phase] = json.loads(self.path.read_text())
        if phase == self.disconnect:
            raise TimeoutError("no ARM response")
        return [pattern]

    def trial(self, link, board, version, name, mode, event):
        self.mode = mode
        self.order.append(mode)
        state, reason = [(4, 1), (0, 2), (0, 3), (4, 1)][mode]
        event["status"] = {"runtime_state": state, "exit_reason": reason, "deadline_us": 350 if mode == 2 else 7000}
        event["stdout"] = "Q03LIGHT queued\n"
        if mode == 1:
            event["stop_acknowledged"] = True
        if mode == 3:
            event["stdout"] += "Q03LIGHT error binding timeout\n"
        if mode == 0:
            event["stdout"] = "Q03LIGHT missing\n" if self.fail_retry else "Q03LIGHT written\n"

    def collect(self, error=None):
        with self.assertRaises(error) if error else nullcontext(), redirect_stdout(io.StringIO()):
            series.collect(self.root, "fixture")
        self.restore.assert_called_once()
        self.client.delete.assert_called_once_with(self.client.upload.call_args.args[0])
        return json.loads(self.path.read_text())

    def test_success_and_no_overwrite(self):
        report = self.collect()
        self.assertEqual(self.order, [1, 2, 3, 0])
        self.assertEqual(report["results"], dict.fromkeys((*series.VERBS, "RETRY"), "PASS"))
        self.assertTrue(report["passed"] and report["userfs_restored"])
        self.assertNotIn("first_failure", report)
        with self.assertRaises(FileExistsError):
            series.collect(self.root, "fixture")
        self.assertEqual(json.loads(self.path.read_text()), report)

    def test_late_publication_survives_successful_request_and_retry(self):
        self.obs[2] = self.obs[2][:-3] + "501"
        report = self.collect(ValueError)
        self.assertEqual(self.order, [1, 2, 3, 0])
        self.assertEqual(report["results"], {"STOP": "PASS", "DEADLINE": "FAIL", "REQUEST": "PASS", "RETRY": "PASS"})
        self.assertEqual(report["first_failure"], self.snapshots["REQUEST"]["first_failure"])
        self.assertIn("earliest deadline", report["first_failure"]["reason"])
        self.assertTrue(report["runs"][1]["observation"].endswith(" 501"))
        self.assertFalse(report["passed"])

    def test_multiple_assertions_preserve_the_earliest_one(self):
        self.obs[1] = self.obs[1].replace("1 3 0", "1 2 0")
        self.obs[2] = self.obs[2][:-3] + "501"
        self.fail_retry = True
        report = self.collect(ValueError)
        self.assertEqual([v["phase"] for v in report["failures"]], ["STOP", "DEADLINE", "RETRY"])
        self.assertEqual(report["first_failure"], report["failures"][0])
        self.assertEqual(report["results"]["REQUEST"], "PASS")

    def test_transport_failure_cannot_mask_prior_assertion(self):
        self.obs[2] = self.obs[2][:-3] + "501"
        self.disconnect = "REQUEST"
        report = self.collect(TimeoutError)
        self.assertEqual(self.order, [1, 2])
        self.assertEqual(report["first_failure"]["phase"], "DEADLINE")
        self.assertEqual(report["collector_error"], "no ARM response")
        self.assertNotIn("retry", report)
        self.assertFalse(report["passed"])

    def test_no_rearm_without_retirement(self):
        self.obs[1] = "1 1 3 0 4 0 0 0 0 0 100 200"
        report = self.collect(RuntimeError)
        self.assertEqual(self.order, [1])
        self.assertEqual(report["results"], {"STOP": "FAIL"})
        self.assertTrue(report["userfs_restored"])

    def test_restore_mismatch_cannot_pass(self):
        self.after["changed"] = 1
        report = self.collect(RuntimeError)
        self.assertFalse(report["userfs_restored"])
        self.assertFalse(report["passed"])
