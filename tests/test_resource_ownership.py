"""Offline controls for the two PPA-10 scenarios. No board access."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.oracle import progress_bounds, resource_ownership as ownership
from conformance.runner import progressive as runner


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.case = runner.read_json(runner.RESOURCE_OWNERSHIP)

    def test_missing_evidence_never_completes_the_profile(self):
        rows = [r for r in runner.matrix() if r["requirement_id"] == "PPA-10"]
        for board, controls in progress_bounds.RETIREMENT.items():
            target = {"board": board, "extensions": [], "resource_ownership": ownership.domain(self.case, board)}
            ids = set().union(*runner.OWNERSHIP_CASES.values(), controls)
            observations = [{"id": name, "status": "PASS", "requirements": ("PPA-10",)} for name in sorted(ids)]

            def score(configuration):
                return runner.score_requirements(rows, observations, configuration)[0]

            result = score(target)
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(set(result["completed_by"]), {"PN-03", "PN-07"})
            self.assertEqual(result["ownership_domain"], target["resource_ownership"])
            self.assertEqual(score({"board": board, "extensions": []})["status"], "NOT RUN")
            other = ownership.CUBE if board == ownership.SENSOR else ownership.SENSOR
            self.assertEqual(score({**target, "board": other})["status"], "NOT RUN")
            for item in observations:
                with self.subTest(board=board, observation=item["id"]):
                    item["status"] = "NOT RUN"
                    self.assertEqual(score(target)["status"], "NOT RUN")
                    item["status"] = "FAIL"
                    self.assertEqual(score(target)["status"], "FAIL")
                    item["status"] = "PASS"

    def test_both_mixed_claim_paths_must_reject_before_the_first_write(self):
        # Equal final duty cycles alone cannot detect an off/restore round trip.
        pwm = "Q03PWMSNAP 20000 403000000 12695 7455 31 6" + " 403000000 20150 0 20 4" * 3
        owner = {"arm": "Q10ARM OK", "launch": "HKAPP OK", "close": "[SHELL] screen MENU item=BUTTONS",
                 "diagnostic": [pwm, pwm, "Q10LIGHT -6 -6 0 0 0 -7 -7 0 -8"],
                 "camera_conflict": "Q10CAM 0 1 0 0 1 0", "camera_retry": "Q10CAM 16 0 1 0 1 32"}
        event = {"native_light": {**owner, "result": "Q10NATIVE 1 2 0 0", "retry": "Q10RETRY 0 0"},
                 "script": {"hold": {**owner, "joint": "Q10NATIVE 4 2 -6 0"}}}
        ownership.check_exclusion(self.case, event, ownership.SENSOR)
        for text, key in (("Q10NATIVE 4 2 -6 12", "joint"), ("Q10NATIVE 4 2 0 0", "joint"),
                          ("Q10CAM 12 1 0 0 1 12", "camera_conflict"), ("Q10CAM 0 0 0 0 1 0", "camera_conflict")):
            changed = deepcopy(event)
            changed["script"]["hold"][key] = text
            with self.subTest(text=text), self.assertRaises(ValueError):
                ownership.check_exclusion(self.case, changed, ownership.SENSOR)
        changed = deepcopy(event)
        changed["native_light"]["diagnostic"][1] = pwm[:-1] + "5"
        with self.assertRaises(ValueError):
            ownership.check_exclusion(self.case, changed, ownership.SENSOR)

    def test_foreign_release_cannot_steal_the_new_generation(self):
        first = "Q10CHECK 1 614400 0 0 0 0 0 0 19 238 75205097 470449037"
        second = "Q10CHECK 2 614400 0 0 0 0 0 0 203 166 447799804 470449037"
        phases = ("before", "native_live", "native_stop", "hold", "fault", "expire")
        event = {"take": ["Q10TAKE 19 1 1 614400", "Q10AUX 1"],
                 "next": ["Q10TAKE 203 1 2 614400", "Q10NEXT 1 0 0 0"], "free": "Q10FREE 1 1 2 0 1 1 1",
                 "checks": {**dict.fromkeys(phases, first), "new_owner": second},
                 "script": {"hold": {"live": first}}}
        ownership.check_workspace(self.case, event, False)
        with self.assertRaises(ownership.IncompleteOwnershipTrace):
            ownership.check_workspace(self.case, event, True)
        for stage in event["checks"]:
            changed = deepcopy(event)
            changed["checks"][stage] = changed["checks"][stage][:-1] + "9"
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                ownership.check_workspace(self.case, changed, False)
        event["next"][1] = "Q10NEXT 1 1 0 0"
        with self.assertRaises(ValueError):
            ownership.check_workspace(self.case, event, False)

    def test_busy_result_alone_cannot_establish_dma_safety(self):
        labels = {"arm": "Q10ARM OK", "launch": "HKAPP OK"}
        runs = {"native_first": {**labels, "native": "Q10NATIVE 2 2 1 0",
                                 "audio": "Q10AUDIO 1 4 3 4 1 1 -6 -10 0 -6 3365392325 3365392325 0 0 0"},
                "script_first": {**labels, "native": "Q10NATIVE 3 2 -6 0",
                                 "audio": "Q10AUDIO 2 3 4 3 1 1 -6 -10 0 -6 3365392325 3365392325 0 0 0"}}
        ownership.check_audio(self.case, runs)
        for phase, trial in runs.items():
            tokens = trial["audio"].split()
            for index in range(1, len(tokens)):
                edited = deepcopy(runs)
                fields = tokens.copy()
                fields[index] = str(int(fields[index]) ^ 1)
                edited[phase]["audio"] = " ".join(fields)
                with self.subTest(phase=phase, index=index), self.assertRaises(ValueError):
                    ownership.check_audio(self.case, edited)


if __name__ == "__main__":
    unittest.main()
