"""PN-03 negative controls. No board or archived traces are needed."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.oracle import plane_claims
from conformance.runner import progressive


class PlaneClaimsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = {"routes": {"caller": ["open"]}, "image_base": 0x80000000,
                        "bindings": {"provider": ["state", "open", 50]}}
        self.image = bytearray(64)
        # AUIPC x1,0 followed by JALR x1,-8(x1). The target precedes the call.
        struct.pack_into("<II", self.image, 12, 0x97, 0xff8080e7)
        struct.pack_into("<QQQ", self.image, 32, 0x80001000, 0x80000004, 50)
        self.event = {
            "symbols": {"open": [[0x80000004, 8, "T"]], "caller": [[0x8000000c, 12, "T"]],
                        "provider": [[0x80000020, 24, "R"]], "state": [[0x80001000, 24, "b"]]},
            "sites": {"caller": {"open": [0x80000010]}},
            "image_sha256": sha256(self.image).hexdigest(),
        }

    def test_wrong_entry_point_or_state_fails_even_with_updated_fingerprint(self):
        plane_claims.check_release(self.fixture, self.event, self.image)
        for offset in (18, 32, 40, 48):
            altered = self.image.copy()
            altered[offset] ^= 0x20
            trace = {**self.event, "image_sha256": sha256(altered).hexdigest()}
            with self.subTest(offset=offset), self.assertRaises(ValueError) as error:
                plane_claims.check_release(self.fixture, trace, altered)
            self.assertIs(type(error.exception), ValueError)

    def test_rejects_unbound_evidence(self):
        for error in ("hash", "no reference", "wrong caller", "duplicate", "short table"):
            trace = deepcopy(self.event)
            if error == "hash":
                trace["image_sha256"] = "0" * 64
            elif error == "no reference":
                trace["sites"]["caller"]["open"] = []
            elif error == "wrong caller":
                trace["symbols"]["caller"][0][0] += 4
            elif error == "duplicate":
                trace["symbols"]["open"].append([0x80000022, 4, "T"])
            else:
                trace["symbols"]["provider"][0][1] = 16
            with self.subTest(error=error), self.assertRaises(plane_claims.IncompletePlaneTrace):
                plane_claims.check_release(self.fixture, trace, self.image)

    def test_authority_needs_both_physical_evidence_and_provider_observations(self):
        cases = progressive.COMPLETION_CASES["PPA-04", "PN-03"]
        rows = progressive.matrix()

        def score(missing=None, failed=None, physical=True):
            evidence = [{"id": k, "requirements": ["PPA-04"], "status": "FAIL" if k == failed else "PASS"}
                        for k in cases if k != missing]
            results = progressive.score_requirements(rows, evidence, {"extensions": []} if physical else None)
            return next(row for row in results if row["id"] == "PPA-04")

        self.assertEqual(score()["matched_service_domain"]["workload"], "sky-glide")
        self.assertEqual(score(physical=False)["status"], "NOT RUN")
        self.assertEqual(score(failed="k210-display-time-authority")["status"], "FAIL")
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(score(missing=case)["status"], "NOT RUN")
