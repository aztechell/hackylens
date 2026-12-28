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

from conformance.adapters.k210.micropython_source_limits import separate_streams
from conformance.runner import progressive
from hmpy_client import HmpyEvent
from hmpy_protocol import MessageType


class ProgressiveConformanceTests(unittest.TestCase):
    def test_matrix_and_legacy_crosswalk_cover_the_normative_ids(self):
        result = progressive.matrix()
        self.assertEqual(len(result), 16)
        self.assertEqual({row["scope"] for row in result},
                         {"Progressive", "Recovery", "Launcher pinning"})

    def test_dispatch_oracle_rejects_ordinary_work_after_expiry(self):
        fixture = progressive.read_json(progressive.MICROPYTHON_DISPATCH)
        case = fixture["runs"][2]
        event = {"mode": 3, "observation": "Q03DISPATCH OBS 3 1 2 0 4 1 0 0 1 500000 500100",
                 "stdout": "Q03LIGHT queued\nQ03LIGHT error binding timeout\n",
                 "status": {"runtime_state": 4, "exit_reason": 1, "deadline_us": 7000000}}
        progressive.micropython_dispatch.check_trial(fixture, case, event)
        event["observation"] = "Q03DISPATCH OBS 3 1 2 1 4 1 1 0 1 500000 500100"
        with self.assertRaisesRegex(ValueError, "work was dispatched"):
            progressive.micropython_dispatch.check_trial(fixture, case, event)

    def test_dispatch_oracle_rejects_a_late_published_deadline(self):
        fixture = progressive.read_json(progressive.MICROPYTHON_DISPATCH)
        case = fixture["runs"][1]
        prefix = "Q03DISPATCH OBS 2 1 2 0 4 1 0 0 1 350000 350100"
        event = {"mode": 2, "observation": prefix + " 350000", "stdout": "Q03LIGHT queued\n",
                 "status": {"runtime_state": 0, "exit_reason": 3, "deadline_us": 350000}}
        progressive.micropython_dispatch.check_trial(fixture, case, event)
        event["observation"] = prefix + " 500000"
        with self.assertRaisesRegex(ValueError, "earliest deadline"):
            progressive.micropython_dispatch.check_trial(fixture, case, event)

    def test_dispatch_publication_is_checked_even_when_collection_stops_before_retry(self):
        fixture = progressive.read_json(progressive.MICROPYTHON_DISPATCH)
        identity = {"board": "test", "image_sha256": "image", "firmware_source_diff_sha256": "diff"}
        target = {**identity, "micropython_dispatch": {"probe_sha256": "probe"}}
        trial = {"mode": 2, "stdout": "Q03LIGHT queued\n", "status": {"deadline_us": 350000},
                 "observation": "Q03DISPATCH OBS 2 1 2 0 4 1 0 0 1 350000 350100 500000"}
        event = {**identity, "event": "micropython_dispatch", "probe_sha256": "probe",
                 "fixture_sha256": "fixture", "script_sha256": fixture["script_sha256"],
                 "hello": {"board": "test", "protocol_version": fixture["protocol_version"],
                           "filesystem_state": 5}, "runs": [trial]}
        oracle = progressive.micropython_dispatch
        with self.assertRaisesRegex(ValueError, "published deadline"):
            oracle.check_publication(fixture, [event], target, "fixture")
        trial["observation"] = trial["observation"].rsplit(" ", 1)[0]
        with self.assertRaises(oracle.IncompleteDispatchTrace):
            oracle.check_publication(fixture, [event], target, "fixture")
        trial["observation"] += " 350000"
        oracle.check_publication(fixture, [event], target, "fixture")

    def test_dma5_reset_evidence_must_match_the_compiled_policy(self):
        case = progressive.read_json(progressive.KPU_RETIREMENT)
        identity = {"board": "test", "image_sha256": "image", "firmware_source_diff_sha256": "diff"}
        provenance = {"firmware_version": "test", "reset_policy": "clock-gate"}
        target = {**identity, "kpu_retirement": provenance}
        lines = ["Q03CAM model_open 0", "Q03CAM detect_begin 0", "Q03CAM detect_release_busy -6",
                 "Q03DMA arm-active", "Q03CAM detect_timeout -11", "Q03CAM model_reopen_busy -6",
                 "Q03DMA stop-active", "Q03DMA quiesced-before-retirement", "Q03CLOCK ai=0",
                 "Q03QUARANTINE model=1 slot_busy=1", "Q03CAM model_reopen -15",
                 "Q03CAM quarantine_camera_probe 0", "Q03CAM quarantine_frame_release 0"]
        event = {**identity, "event": "kpu_retirement", "fixture_sha256": "fixture",
                 "hello": {"board": "test", "firmware_version": "test"}, "userfs_restored": True,
                 "reset_policy": "clock-gate", "lines": lines}
        check = progressive.kpu_retirement.check
        check(case, [event], target, "fixture")
        pulse = "Q03RESET mask=7 fifo=7 status=0"
        for bad in ("Q03CLOCK ai=1", pulse, ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check(case, [{**event, "lines": lines[:8] + [bad] + lines[9:]}], target, "fixture")
        for bad in (lines[:8] + lines[7:], lines[:7] + lines[8:10] + lines[7:8] + lines[10:],
                    lines[:8] + [pulse] + lines[8:], lines[:-1]):
            with self.assertRaises(ValueError):
                check(case, [{**event, "lines": bad}], target, "fixture")
        del provenance["reset_policy"], event["reset_policy"]
        with self.assertRaises(ValueError):
            check(case, [event], target, "fixture")
        lines[8] = pulse
        check(case, [event], target, "fixture")

    def test_camera_clock_quarantine_requires_each_lease_and_clock_observation(self):
        from conformance.adapters.k210 import camera_correspondence as camera

        fixture = progressive.read_json(camera.FIXTURE)
        board = "huskylens-sen0305"
        results = {**fixture["results"], **fixture["retirement"]["clock_quarantined"]["results"],
                   **fixture["closing_results"]}

        def trace(route):
            lines = [f"Q03CAM {key} {pair[route]}" for key, pair in results.items() if pair[route] is not None]
            return lines + ["Q03CAM FRAME 320 240 1 1", "Q03CAM FRAME 320 240 2 2",
                            "Q03CAM BLOB 319 239 1 1 1", "Q03CAM SNAPSHOT 2 4 320 240 0", "Q03CAM PENDING 1"]

        native = trace(0) + ["Q03CAM MODEL_PENDING 1", "Q03CAM INFERENCE_PENDING 1"]
        script = trace(1)
        counters = dict.fromkeys(("native", "script"), "Q03CAMFAULTS 1 1 0 0 0 0 1")
        observed = camera.assess(fixture, board, native, script, counters)
        self.assertEqual(observed["retirement"], dict.fromkeys(counters, "clock_quarantined"))
        for bad in ("1 1 0 0 0 0 0", "1 1 0 0 1 0 1", "1 1 1 0 0 0 1"):
            with self.subTest(counters=bad), self.assertRaisesRegex(ValueError, "retirement counters"):
                camera.assess(fixture, board, native, script, {**counters, "script": "Q03CAMFAULTS " + bad})
        for missing in ("quarantine_camera", "release_retry", "closed_after", "PENDING"):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                camera.assess(fixture, board, native, [line for line in script if missing not in line], counters)

    def test_source_limit_requires_execution_of_the_last_byte_range(self):
        fixture = progressive.read_json(progressive.MICROPYTHON_SOURCE_LIMITS)
        programs = progressive.micropython_source_limits.fixture_programs(fixture)
        self.assertEqual([len(program) for program in programs.values()], [65535, 65536, 0])
        self.assertIn(fixture["completion_marker"].encode(), programs["maximum"].splitlines()[-1])
        event = {"run_id": 2, "before": {"run_id": 1}, "stdout": fixture["completion_marker"] + "\n",
                 "terminal": {"run_id": 2, "runtime_state": 4, "exit_reason": 1, "source_bytes": 65535,
                              "deadline_us": 300010000, "started_us": 10000, "output_dropped": 0}}
        progressive.micropython_source_limits.check_completed(fixture, event)
        event["terminal"]["source_bytes"] -= 1
        with self.assertRaisesRegex(ValueError, "complete source"):
            progressive.micropython_source_limits.check_completed(fixture, event)

    def test_source_limit_preserves_diagnostics_separately_from_script_output(self):
        events = [HmpyEvent(MessageType.STDOUT, run_id=3, data=b"PPA SOURCE reached the last line\n"),
                  HmpyEvent(MessageType.STDERR, run_id=3, data=b"[SLEEP] wake\r\n"),
                  HmpyEvent(MessageType.STDOUT, run_id=2, data=b"earlier run\n")]
        self.assertEqual(separate_streams(events, 3), {
            "stdout": "PPA SOURCE reached the last line\n", "diagnostics": "[SLEEP] wake\r\n",
        })

    def test_native_wakeup_limit_keeps_the_rejected_token_untouched(self):
        fixture = progressive.read_json(progressive.NATIVE_WAKEUPS)
        lines = [f"Q03WAKE FILL {i} 0 {100 + i} {i + 1} 1 1" for i in range(fixture["slots"])]
        bound = f"Q03WAKE REJECT {fixture['slots']} {fixture['busy']} {fixture['sentinel']}"
        progressive.native_wakeups.check_capacity(fixture, [*lines, bound + " 0 0 0"])
        with self.assertRaisesRegex(ValueError, "changed the destination token"):
            progressive.native_wakeups.check_capacity(fixture, [*lines, bound + " 9 1 1"])

    def test_declared_launcher_without_evidence_remains_unqualified(self):
        rows = progressive.matrix()
        target = {"board": "sipeed-maix-cube", "environment": "physical-device", "image_sha256": "1" * 64,
                  "extensions": ["Recovery", "Launcher pinning"]}
        validated = progressive.target_configuration({"target": target}, rows)
        scored = {row["id"]: row["status"] for row in progressive.score_requirements(rows, [], validated)}
        self.assertEqual(scored["PPA-15"], "NOT RUN")
        self.assertEqual(scored["PPA-16"], "NOT RUN")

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

    def test_heap_pressure_checks_active_owner_and_preserved_capacity(self):
        path = progressive.MICROPYTHON_PRESSURE
        fixture = progressive.read_json(path)
        template = path.with_suffix(".py").read_text(encoding="ascii")
        oracle = progressive.micropython_pressure
        source = oracle.render(fixture, template, "stop")
        active = {"run_id": 4, "runtime_state": 2, "exit_reason": 0, "source_bytes": len(source),
                  "started_us": 1000, "deadline_us": 5001000, "heartbeat_us": 20000, "output_dropped": 0}
        event = {"phase": "stop", "run_id": 4, "time_limit_ms": 5000,
                 "source_sha256": hashlib.sha256(source).hexdigest(), "before_interrupt": active,
                 "after_concurrent_run": dict(active), "concurrent_run": {"error": 7},
                 "stop": {"acknowledged": True},
                 "terminal": {**active, "runtime_state": 0, "exit_reason": 2, "heartbeat_us": 30000},
                 "output": "PPA HEAP before 2048 126976\nPPA HEAP full 60 125000 4024 15360\nPPA HEAP holding\n"}
        self.assertEqual(oracle.check_run(fixture, template, "stop", event, 3), (4, 129024, 2048, 60))
        rejected_but_overwritten = deepcopy(event)
        rejected_but_overwritten["after_concurrent_run"]["exit_reason"] = 5
        with self.assertRaisesRegex(ValueError, "changed the active job"):
            oracle.check_run(fixture, template, "stop", rejected_but_overwritten, 3)
        absent_pressure = {**event, "output": "PPA HEAP before 2048 126976\nPPA HEAP holding\n"}
        with self.assertRaises(oracle.IncompletePressureTrace):
            oracle.check_run(fixture, template, "stop", absent_pressure, 3)

    def test_object_gate_checks_agreement_against_a_fixed_expected_result(self):
        path = progressive.OBJECT_GATE_BOUNDARIES
        fixture = progressive.read_json(path)
        context = {"event": "object_gate_boundaries_context", "fixture_sha256": progressive.digest(path),
                   "revision": "fixture-v1"}
        runs = [{"event": "object_gate_boundaries", "route": route,
                 "rows": [frame["expect"].copy() for frame in fixture["frames"]]}
                for route in ("prototype", "native")]
        manifest = {"implementation_revision": context["revision"]}
        check = progressive.object_gate.check_boundaries
        check(fixture, [context, *runs], manifest, progressive.digest(path))
        for run in runs:
            run["rows"][1] = [170, 90, 20, 140, 64800, 0, 0]
        with self.assertRaisesRegex(ValueError, "exclusive right edge"):
            check(fixture, [context, *runs], manifest, progressive.digest(path))
        with self.assertRaises(progressive.object_gate.IncompleteObjectGateTrace):
            check(fixture, [context, runs[0]], manifest, progressive.digest(path))

    def test_recovery_qualification_requires_both_declared_triggers(self):
        stop = {"id": "wdt1-pinned-script-recovery", "status": "PASS", "requirements": ["PPA-15"]}
        deadline = {"id": "wdt1-deadline-recovery", "status": "PASS", "requirements": ["PPA-15"]}
        rows = progressive.matrix()
        target = {"extensions": ["Recovery"]}

        def result(observations):
            return next(row["status"] for row in progressive.score_requirements(rows, observations, target)
                        if row["id"] == "PPA-15")

        self.assertEqual(result([stop]), "NOT RUN")
        self.assertEqual(result([deadline]), "NOT RUN")
        self.assertEqual(result([stop, deadline]), "PASS")

    def test_launcher_requires_persisted_reachability_and_target_provenance(self):
        fixture = progressive.read_json(progressive.LAUNCHER)
        target = {
            "board": "launcher-test", "image_sha256": "a" * 64, "environment": "physical-device",
            "extensions": ["Launcher pinning", "Recovery"],
            "launcher": {"builtin_ids": ["settings"], "pin_capacity": 2, "presentation_capacity": 3,
                         "diagnostic_sha256": "b" * 64},
        }
        context = {"event": "launcher_context", "board": target["board"], "image_sha256": "a" * 64,
                   "diagnostic_sha256": "b" * 64}

        def inventory(phase, names):
            return {"event": "launcher_inventory", "phase": phase, "native": ["settings"],
                    "stored": names, "visible": names.copy(), "total": 1 + len(names),
                    "pin_capacity": 2, "presentation_capacity": 3}

        run = [
            context,
            inventory("initial", ["old.py"]),
            {"event": "launcher_pin", "name": "test.py", "result": "ok"},
            {"event": "launcher_pin", "name": "extra.py", "result": "capacity"},
            inventory("full", ["old.py", "test.py"]),
            {"event": "launcher_reload", "unmount": 0, "mount": 0},
            inventory("reloaded", ["old.py", "test.py"]),
            {"event": "launcher_run", "name": "test.py", "opened": 1,
             "exit_reason": "complete", "stdout": "PPA-LAUNCHER test.py\n"},
            inventory("cleaned", ["old.py"]),
        ]

        with TemporaryDirectory(prefix="ppa-launcher-test-") as directory:
            bundle = Path(directory)
            (bundle / "traces").mkdir()
            trace = bundle / "traces" / f"{fixture['id']}.jsonl"
            manifest = {
                "schema_version": 1, "specification": "0.3.0", "implementation": "test fixture",
                "implementation_revision": "fixture", "configuration": "test fixture",
                "environment": {"kind": "synthetic"}, "target": target,
                "fixtures_sha256": {path.stem: progressive.digest(path)
                                    for path in (progressive.LIGHTS, progressive.MIGRATION, progressive.LAUNCHER)},
            }

            def score(events):
                trace.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
                manifest["traces_sha256"] = {fixture["id"]: progressive.digest(trace)}
                (bundle / "progressive-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                report = progressive.score(bundle)
                rows = {row["id"]: row for row in report["requirements"]}
                self.assertEqual(rows["PPA-15"]["status"], "NOT RUN")
                self.assertEqual(rows["PPA-01"]["missing_scenarios"], ["PN-01"])
                return rows["PPA-16"]["status"], report["qualification"]

            self.assertEqual(score(run), ("PASS", "NOT RUN"))
            hidden_pin = deepcopy(run)
            hidden_pin[6]["visible"].remove("test.py")
            self.assertEqual(score(hidden_pin), ("FAIL", "FAIL"))
            wrong_image = deepcopy(run)
            wrong_image[0]["diagnostic_sha256"] = "c" * 64
            self.assertEqual(score(wrong_image), ("NOT RUN", "NOT RUN"))
            self.assertEqual(score([event for event in run if event["event"] != "launcher_run"]),
                             ("NOT RUN", "NOT RUN"))
