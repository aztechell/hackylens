from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.runner import progressive


class ProgressiveConformanceTests(unittest.TestCase):
    def test_matrix_and_legacy_crosswalk_cover_the_normative_ids(self):
        result = progressive.matrix()
        self.assertEqual(len(result), 16)
        self.assertEqual({row["scope"] for row in result},
                         {"Progressive", "Recovery", "Launcher pinning"})

    def test_host_migration_case_and_qualification_have_different_scope(self):
        fixture = progressive.read_json(progressive.MIGRATION)
        input_hash = hashlib.sha256(bytes.fromhex(fixture["wire_hex"])).hexdigest()
        run = [{"event": "migration", "route": route, "input_sha256": input_hash,
                **deepcopy(fixture["expect"])} for route in ("prototype", "native")]
        with TemporaryDirectory(prefix="ppa-scorer-test-") as directory:
            bundle = Path(directory)
            (bundle / "traces").mkdir()
            trace = bundle / "traces" / f"{fixture['id']}.jsonl"
            manifest = {
                "schema_version": 1,
                "specification": "0.3.0",
                "implementation": "synthetic negative controls",
                "implementation_revision": "fixture-v1",
                "configuration": "test scorer",
                "environment": {"kind": "synthetic"},
                "fixtures_sha256": {path.stem: progressive.digest(path)
                                    for path in (progressive.LIGHTS, progressive.MIGRATION)},
            }

            def score_events(observations):
                trace.write_text("".join(json.dumps(event) + "\n" for event in observations),
                                 encoding="utf-8")
                manifest["traces_sha256"] = {fixture["id"]: progressive.digest(trace)}
                (bundle / "progressive-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                report = progressive.score(bundle)
                cases = {item["id"]: item["status"] for item in report["observations"]}
                requirements = {item["id"]: item["status"] for item in report["requirements"]}
                return cases[fixture["id"]], requirements["PPA-06"], report["qualification"]

            self.assertEqual(score_events(run), ("PASS", "NOT RUN", "NOT RUN"))
            self.assertEqual(score_events(run[:1]), ("NOT RUN", "NOT RUN", "NOT RUN"))
            wrong_input = deepcopy(run)
            wrong_input[0]["input_sha256"] = "0" * 64
            self.assertEqual(score_events(wrong_input), ("NOT RUN", "NOT RUN", "NOT RUN"))
            wrong_result = deepcopy(run)
            for event in wrong_result:
                event["rows"] = event["rows"][1:]
                event["counters"]["accepted"] -= 1
            self.assertEqual(score_events(wrong_result), ("FAIL", "FAIL", "FAIL"))

    def test_authority_oracle_detects_effect_from_denied_route(self):
        target = "native-and-script-share-exclusive-light-authority"
        case = next(case for case in progressive.read_json(progressive.LIGHTS)
                    if case["id"] == target)
        expected_run = 0
        observations = []
        for action, fields in zip(case["actions"], case["expect"], strict=True):
            if action == "script-prepare":
                expected_run += 1
            observations.append({"event": "shared_script", "action": action,
                                 "run": expected_run, **fields})
        progressive.check_lights(case, observations)
        first_conflict = next(event for event in observations if event["outcome"] == "conflict")
        first_conflict["effects"] = 1
        with self.assertRaisesRegex(ValueError, "expected effects=0"):
            progressive.check_lights(case, observations)
