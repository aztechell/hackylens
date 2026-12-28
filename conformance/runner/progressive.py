"""Score 0.3.0 observations and qualification without executing the implementation."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

from conformance.oracle import (
    admission_stop, display_dual_execution, lifecycle, resource_budgets, resource_ownership, safe_reuse,
    audio_retirement, camera_authority, configuration, display_correspondence, display_limits, dual_execution, dvp_retirement,
    external_link_authority, kpu_retirement, launcher_persistence, lights_correspondence,
    micropython_dispatch, micropython_pressure, micropython_source_limits, native_wakeups, object_gate,
    plane_claims, portability, progress_bounds, public_boundary, shared_script, sky_glide, sky_glide_semantics,
    time_correspondence, watchdog,
)
from conformance.runner.run import ROOT, digest, read_json
from tools.check_docs import heading_anchors


SPEC = ROOT / "docs/spec/v0.3"
FIXTURES = ROOT / "conformance/fixtures"
LIGHTS = FIXTURES / "shared_script.json"
MIGRATION = FIXTURES / "uart_logger_migration.json"
LAUNCHER = FIXTURES / "launcher_persistence.json"
OBJECT_GATE = FIXTURES / "object_gate_migration.json"
OBJECT_GATE_BOUNDARIES = FIXTURES / "object_gate_boundaries.json"
WATCHDOG = FIXTURES / "watchdog_recovery.json"
DUAL_EXECUTION = FIXTURES / "dual_execution.json"
DISPLAY_DUAL = FIXTURES / "display_dual_execution.json"
DISPLAY_DECLARATION = FIXTURES / "sky_glide_display_configuration.json"
CONFIGURATION = FIXTURES / "configuration_admission.json"
DECLARATION = FIXTURES / "versioned_configuration.json"
PORTABILITY = FIXTURES / "k210_portability.json"
MICROPYTHON_PRESSURE = FIXTURES / "micropython_pressure.json"
MICROPYTHON_DISPATCH = FIXTURES / "micropython_dispatch.json"
MICROPYTHON_SOURCE_LIMITS = FIXTURES / "micropython_source_limits.json"
NATIVE_WAKEUPS = FIXTURES / "native_wakeups.json"
EXTERNAL_LINK_AUTHORITY = FIXTURES / "external_link_authority.json"
DVP_RETIREMENT = FIXTURES / "dvp_retirement.json"
KPU_RETIREMENT = FIXTURES / "kpu_retirement.json"
KPU_RETIREMENT_USERFS = FIXTURES / "kpu_retirement_userfs.json"
AUDIO_RETIREMENT = FIXTURES / "audio_retirement.json"
CAMERA_AUTHORITY = FIXTURES / "camera_authority.json"
DISPLAY_CORRESPONDENCE = FIXTURES / "display_correspondence.json"
DISPLAY_LIMITS = FIXTURES / "display_limits.json"
LIGHTS_CORRESPONDENCE = FIXTURES / "lights_correspondence.json"
TIME_CORRESPONDENCE = FIXTURES / "time_correspondence.json"
SKY_GLIDE = FIXTURES / "sky_glide_migration.json"
SKY_DECLARATION = FIXTURES / "sky_glide_configuration.json"
BOUNDARY = FIXTURES / "public_boundary.json"
PLANE_CLAIMS = FIXTURES / "plane_claims.json"
ADMISSION_STOP = FIXTURES / "admission_stop.json"
RESOURCE_BUDGETS = FIXTURES / "resource_budgets.json"
PROGRESS_BOUNDS = FIXTURES / "progress_bounds.json"
RESOURCE_OWNERSHIP = FIXTURES / "resource_ownership.json"
SAFE_REUSE = FIXTURES / "safe_reuse.json"
RUN_HANDOFF = (admission_stop.STOP, "k210-native-wakeup-slots", "k210-time-terminal-waits",
               "k210-display-overlay-exception-retirement", *admission_stop.SUPPORT["PN-07"])
LIGHT_CASES = {
    "native-and-script-lights-normalize-units-and-results": ("PN-02", ("PPA-03",)),
    "native-and-script-share-exclusive-light-authority": ("PN-03", ("PPA-04", "PPA-10")),
}
# Only these independently scored cases can supply complete coverage for a
# requirement in a scenario. Passing a narrower observation never completes one.
COMPLETION_CASES = {
    ("PPA-01", "PN-01"): ("camera-dual-execution",),
    ("PPA-02", "PN-01"): ("camera-dual-execution",),
    # The burst replay uses Display and Time. The common domain and the
    # operation limits are narrower than a claim about all SDK operations.
    ("PPA-02", "PN-02"): ("sky-glide-on-target", "k210-display-correspondence",
                          "k210-display-limits", "k210-display-overlay-exception-retirement",
                          "k210-time-correspondence", "k210-sky-glide-configuration"),
    # This group is limited to the matched_service_domain recorded before
    # the replay. A successful game run alone cannot establish semantics.
    ("PPA-03", "PN-02"): (sky_glide_semantics.OBSERVATION, "k210-sky-glide-configuration",
                          "k210-public-service-boundary", "sky-glide-on-target",
                          "k210-display-correspondence", "k210-display-limits",
                          "k210-display-overlay-exception-retirement", "k210-time-correspondence",
                          "k210-time-terminal-waits", "k210-time-stalled-clock"),
    ("PPA-04", "PN-03"): ("k210-display-time-authority", "k210-public-service-boundary",
                          "k210-sky-glide-configuration", "sky-glide-on-target",
                          sky_glide_semantics.OBSERVATION, "k210-display-correspondence",
                          "k210-display-overlay-exception-retirement", "k210-time-correspondence",
                          "k210-time-stalled-clock"),
    ("PPA-05", "PN-04"): ("object-gate-on-target",),
    ("PPA-06", "PN-04"): ("object-gate-on-target", "object-gate-decoded-boundaries"),
    ("PPA-07", "PN-05"): ("k210-public-service-boundary", "sky-glide-on-target", "k210-sky-glide-configuration"),
    ("PPA-08", "PN-05"): ("object-gate-k210-portability",),
    # A declared constant is not evidence of admission, retained contents
    # or reuse. Require both pressure cycles and the original fault trials.
    ("PPA-09", "PN-06"): (resource_budgets.DEVICE, resource_budgets.HOST,
                          "k210-sky-glide-configuration", "k210-configuration-admission",
                          "k210-micropython-pressure", "k210-micropython-source-limits",
                          "k210-native-wakeup-slots", "k210-display-limits", "k210-display-time-authority",
                          "k210-time-correspondence", "k210-time-terminal-waits", "k210-time-stalled-clock",
                          "persisted-launcher-boundary", "wdt1-pinned-script-recovery", "wdt1-deadline-recovery",
                          admission_stop.ADMISSION, admission_stop.STOP, *admission_stop.SUPPORT["PN-06"]),
    ("PPA-13", "PN-06"): (admission_stop.ADMISSION, "k210-configuration-admission",
                          "k210-sky-glide-configuration", "k210-micropython-pressure",
                          "k210-micropython-source-limits", "k210-native-wakeup-slots",
                          "k210-time-stalled-clock", "wdt1-pinned-script-recovery", "wdt1-deadline-recovery",
                          *admission_stop.SUPPORT["PN-06"]),
    ("PPA-13", "PN-07"): (*RUN_HANDOFF, "k210-kpu-dma5-quarantine", "k210-native-camera-startup-cleanup"),
    ("PPA-14", "PN-01"): ("camera-dual-execution", "k210-versioned-configuration"),
    ("PPA-14", "PN-10"): ("k210-configuration-admission", "k210-versioned-configuration"),
    ("PPA-15", "PN-08"): ("wdt1-pinned-script-recovery", "wdt1-deadline-recovery"),
    ("PPA-16", "PN-09"): ("persisted-launcher-boundary",),
}

# PN-04 requires one complete pair, including a boundary. Never assemble
# fragments of two different applications into a single migration result.
ALTERNATIVE_CASES = {
    ("PPA-05", "PN-04"): ("sky-glide-on-target",),
    ("PPA-06", "PN-04"): ("sky-glide-on-target",),
    ("PPA-08", "PN-05"): ("sky-glide-on-target", "sky-glide-k210-portability"),
    ("PPA-13", "PN-07"): (*RUN_HANDOFF, "k210-cube-audio-dma-retirement"),
    ("PPA-14", "PN-01"): ("camera-dual-execution", "k210-sky-glide-configuration", "sky-glide-on-target"),
    ("PPA-14", "PN-10"): ("k210-configuration-admission", "k210-sky-glide-configuration", "sky-glide-on-target"),
}


# The Display route additionally requires the paired workload and its
# observed effects. It cannot substitute for any Camera observation.
DISPLAY_ROUTES = {
    (requirement, "PN-01"): (display_dual_execution.OBSERVATION, "k210-sky-glide-configuration",
                             "sky-glide-on-target", "k210-display-correspondence", "k210-time-correspondence")
    for requirement in ("PPA-01", "PPA-02", "PPA-14")
}

# The board-specific retirement controls are added in score_requirements.
# Keep the original PPA-09 pressure suite and all independent fault trials.
PROGRESS_CASES = {
    "PN-06": (progress_bounds.BOUNDS, *COMPLETION_CASES["PPA-09", "PN-06"],
              "k210-public-service-boundary", "sky-glide-on-target", "k210-display-correspondence"),
    "PN-07": (progress_bounds.HANDOFF, *RUN_HANDOFF, admission_stop.BUDGET,
              "k210-micropython-published-deadline", "k210-micropython-dispatch-boundaries",
              "k210-external-link-authority", "k210-lights-pwm-correspondence", "k210-lights-pwm-shared-authority"),
}


# The two branches require their own exclusion and lifetime observations.
# The selected device controls must also come from this same release.
OWNERSHIP_CASES = {
    "PN-03": (resource_ownership.EXCLUSION, *COMPLETION_CASES["PPA-04", "PN-03"],
              "native-and-script-share-exclusive-light-authority", "k210-lights-pwm-correspondence",
              "k210-lights-pwm-shared-authority", "k210-external-link-authority",
              display_dual_execution.OBSERVATION),
    "PN-07": (resource_ownership.LIFETIME, *PROGRESS_CASES["PN-07"], progress_bounds.BOUNDS,
              admission_stop.ADMISSION, *admission_stop.SUPPORT["PN-06"],
              "k210-resource-budgets", "k210-budget-host", "wdt1-pinned-script-recovery",
              "wdt1-deadline-recovery"),
}


# A retry cannot establish safe completion without prior ownership, stop,
# failure, deferred dispatch and the selected board's physical retirement.
REUSE_CASES = tuple(dict.fromkeys((safe_reuse.OBSERVATION, *OWNERSHIP_CASES["PN-07"],
                                 *OWNERSHIP_CASES["PN-03"], "k210-display-correspondence")))


class MissingEvidence(ValueError):
    """An observation cannot support a verdict at the stated scope."""


def matrix() -> list[dict]:
    specification = (SPEC / "README.md").read_text(encoding="utf-8")
    identities = re.findall(r"^### (PPA-\d\d)\. ", specification, re.M)
    anchors = heading_anchors(specification)
    plan = (SPEC / "CONFORMANCE.md").read_text(encoding="utf-8")
    scenarios = re.findall(r"^\| (PN-\d\d) \| ([^|]+) \|", plan, re.M)
    with (SPEC / "requirements.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if (not identities or len(set(identities)) != len(identities)
            or identities != [row["requirement_id"] for row in rows]):
        raise ValueError("matrix does not match the normative requirements in order")
    if not scenarios or len(set(dict(scenarios))) != len(scenarios):
        raise ValueError("scenario IDs must be present and unique")
    coverage = {identity: [] for identity in identities}
    for name, scope in scenarios:
        for identity in scope.strip().split(", "):
            if identity not in coverage:
                raise ValueError(f"{name} names unknown requirement {identity}")
            coverage[identity].append(name)
    for row in rows:
        identity = row["requirement_id"]
        source, _, anchor = row["normative_source"].partition("#")
        if source != "README.md" or anchor not in anchors or not anchor.startswith(identity.lower() + "-"):
            raise ValueError(f"incorrect normative source for {identity}")
        if not coverage[identity] or row["scenario_ids"].split() != coverage[identity]:
            raise ValueError(f"incorrect scenario coverage for {identity}")
    rationale = (SPEC / "SPEC_RATIONALE.md").read_text(encoding="utf-8")
    if re.findall(r"^\| (PPA-\d\d) \|", rationale, re.M) != identities:
        raise ValueError("rationale does not cover each requirement in order")
    prior_audit = rationale.split("## v0.1 architecture clauses", 1)[1].split("## v0.2 amended clauses", 1)[0]
    with (SPEC.parent / "v0.1/requirements.csv").open(encoding="utf-8", newline="") as stream:
        legacy_ids = [row["requirement_id"] for row in csv.DictReader(stream)]
    if re.findall(r"^\| ((?:[A-Z]+-)+\d\d) \|", prior_audit, re.M) != legacy_ids:
        raise ValueError("the clause audit does not cover every v0.1 matrix entry")
    return rows


def check_uart_logger(case: dict, events: list[dict]) -> None:
    wire_digest = hashlib.sha256(bytes.fromhex(case["wire_hex"])).hexdigest()
    by_route = {event.get("route"): event for event in events}
    if len(events) != 2 or set(by_route) != {"prototype", "native"}:
        raise MissingEvidence("one observation for each workload route is required")
    expected = case["expect"]
    for route, event in by_route.items():
        if event["event"] != "migration" or event["input_sha256"] != wire_digest:
            raise MissingEvidence(f"{route} did not identify the paired fixture input")
        rows, counters = event["rows"], event["counters"]
        if (not isinstance(rows, list) or any(not isinstance(row, str) for row in rows)
                or not isinstance(counters, dict) or counters.keys() != expected["counters"].keys()
                or any(type(value) is not int for value in counters.values())):
            raise MissingEvidence(f"{route} has invalid row or counter observations")
        if rows != expected["rows"]:
            raise ValueError(f"{route} produced unexpected accepted CSV rows")
        if counters != expected["counters"]:
            raise ValueError(f"{route} produced unexpected parser counters")


def check_lights(case: dict, events: list[dict]) -> None:
    if len(events) != len(case["actions"]):
        raise MissingEvidence("the trace does not contain all requested binding observations")
    shared_script.check(case, events, {})


def score_observation(bundle: Path, declared_hashes: dict, case: dict, check,
                      scenario: str, requirements: tuple[str, ...], scope: str, *, trace_id: str | None = None) -> dict:
    case_id = case["id"]
    source_id = trace_id or case_id
    evidence = bundle / "traces" / f"{source_id}.jsonl"
    record = {"id": case_id, "scenario": scenario, "requirements": requirements, "scope": scope}
    try:
        if not evidence.is_file() or digest(evidence) != declared_hashes.get(source_id):
            raise MissingEvidence("trace is missing or its fingerprint differs from the manifest")
        record["evidence"] = {"path": evidence.relative_to(bundle).as_posix(),
                              "sha256": declared_hashes[source_id]}
        events = [json.loads(line) for line in evidence.read_text(encoding="utf-8").splitlines()]
        if not events or any(not isinstance(event, dict) or not isinstance(event.get("event"), str)
                             for event in events):
            raise MissingEvidence("trace does not carry JSONL events")
        check(case, events)
    except (MissingEvidence, admission_stop.IncompleteAdmissionTrace, resource_budgets.IncompleteBudgetTrace,
            launcher_persistence.IncompleteLauncherTrace, object_gate.IncompleteObjectGateTrace,
            watchdog.IncompleteWatchdogTrace, dual_execution.IncompleteDualExecutionTrace,
            configuration.IncompleteConfigurationTrace, portability.IncompletePortabilityTrace,
            micropython_dispatch.IncompleteDispatchTrace, micropython_pressure.IncompletePressureTrace,
            micropython_source_limits.IncompleteSourceLimitTrace, native_wakeups.IncompleteWakeupTrace,
            external_link_authority.IncompleteExternalLinkTrace, dvp_retirement.IncompleteDvpTrace,
            kpu_retirement.IncompleteKpuTrace, audio_retirement.IncompleteAudioTrace,
            camera_authority.IncompleteCameraTrace, progress_bounds.IncompleteProgressTrace,
            resource_ownership.IncompleteOwnershipTrace, safe_reuse.IncompleteReuseTrace,
            display_correspondence.IncompleteDisplayTrace, lights_correspondence.IncompleteLightsTrace,
            time_correspondence.IncompleteTimeTrace, sky_glide.IncompleteSkyTrace,
            public_boundary.IncompleteBoundaryTrace, plane_claims.IncompletePlaneTrace,
            json.JSONDecodeError, UnicodeError, KeyError, TypeError) as error:
        return {**record, "status": "NOT RUN", "reason": str(error)}
    except ValueError as error:
        return {**record, "status": "FAIL", "reason": str(error)}
    return {**record, "status": "PASS"}


def target_configuration(manifest: dict, rows: list[dict]) -> dict | None:
    if "target" not in manifest:
        return None
    target = manifest["target"]
    if (not isinstance(target, dict) or not isinstance(target.get("board"), str)
            or not target["board"] or target.get("environment") != "physical-device"
            or not re.fullmatch(r"[0-9a-f]{64}", target.get("image_sha256", ""))):
        raise ValueError("target must identify a physical board and its installed image")
    extensions = target.get("extensions")
    known = {row["scope"] for row in rows} - {"Progressive"}
    if (not isinstance(extensions, list) or any(item not in known for item in extensions)
            or len(set(extensions)) != len(extensions)):
        raise ValueError("target must declare its enabled extensions")
    if "Launcher pinning" in extensions and "launcher" in target:
        launcher = target["launcher"]
        builtin_ids = launcher["builtin_ids"]
        if (not re.fullmatch(r"[0-9a-f]{64}", launcher.get("diagnostic_sha256", ""))
                or not isinstance(builtin_ids, list) or any(not isinstance(item, str) or not item for item in builtin_ids)
                or len(set(builtin_ids)) != len(builtin_ids)
                or type(launcher["pin_capacity"]) is not int or not 1 <= launcher["pin_capacity"] <= 255
                or type(launcher["presentation_capacity"]) is not int
                or not len(builtin_ids) < launcher["presentation_capacity"] <= 255):
            raise ValueError("target must declare valid launcher capacities and built-in IDs")
    return target


def score_requirements(rows: list[dict], observations: list[dict], target: dict | None) -> list[dict]:
    statuses = {check["id"]: check["status"] for check in observations}
    if len(statuses) != len(observations):
        raise ValueError("duplicate observation IDs in requirement scoring")
    requirements = []
    for row in rows:
        identity = row["requirement_id"]
        evidence = [check for check in observations if identity in check["requirements"]]
        missing = []
        completed_by = {}
        gaps = {}
        if target is not None and row["scope"] != "Progressive" and row["scope"] not in target["extensions"]:
            status, reason = "NOT APPLICABLE", "The target declaration excludes this extension."
        elif any(check["status"] == "FAIL" for check in evidence):
            status, reason = "FAIL", "A scoped observation contradicts the requirement."
        else:
            for scenario in row["scenario_ids"].split():
                groups = [mapping.get((identity, scenario), ()) for mapping in (COMPLETION_CASES, ALTERNATIVE_CASES)]
                if target and target.get("dual_execution", {}).get("workload") == "sky-glide" and scenario == "PN-01":
                    groups = [DISPLAY_ROUTES.get((identity, scenario), ())]
                if target and identity == "PPA-12" and "progress_bounds" in target:
                    retirement = progress_bounds.RETIREMENT.get(target.get("board"))
                    groups = [PROGRESS_CASES[scenario] + (retirement if scenario == "PN-07" else ())] if retirement else []
                if target and identity == "PPA-10" and "resource_ownership" in target:
                    retirement = progress_bounds.RETIREMENT.get(target.get("board"))
                    groups = [OWNERSHIP_CASES[scenario] + retirement] if retirement else []
                if target and identity == "PPA-11" and "safe_reuse" in target:
                    retirement = progress_bounds.RETIREMENT.get(target.get("board"))
                    groups = [REUSE_CASES + retirement] if retirement and scenario == "PN-07" else []
                    if any(statuses.get(key) == "FAIL" for group in groups for key in group):
                        status, reason = "FAIL", "A required safe completion observation failed."
                        break
                complete = next((group for group in groups if group and
                                 all(statuses.get(case) == "PASS" for case in group)), None)
                if target is None or not complete:
                    missing.append(scenario)
                    gaps[scenario] = [[case for case in group if statuses.get(case) != "PASS"]
                                      for group in groups if group]
                else:
                    completed_by[scenario] = list(complete)
            else:
                status = "NOT RUN" if missing else "PASS"
                reason = "Required scenario evidence is incomplete." if missing else "All required scenario evidence passed."
                if any(not groups for groups in gaps.values()):
                    reason = "No complete scoring rule for " + ", ".join(k for k, v in gaps.items() if not v) + "."
        requirements.append({"id": identity, "status": status, "missing_scenarios": missing,
                             "completed_by": completed_by, "missing_case_groups": gaps,
                             "observations": [check["id"] for check in evidence], "reason": reason})
        if any(sky_glide_semantics.OBSERVATION in group for group in completed_by.values()):
            requirements[-1]["matched_service_domain"] = {
                "workload": "sky-glide", "shared_operations": sky_glide_semantics.OPERATIONS,
            }
            requirements[-1]["reason"] = sky_glide_semantics.SCOPE + "."
        if identity == "PPA-12" and target and "progress_bounds" in target:
            requirements[-1]["progress_domain"] = target["progress_bounds"]
            if status == "PASS":
                requirements[-1]["reason"] = progress_bounds.SCOPE + "."
        if identity == "PPA-10" and target and "resource_ownership" in target:
            requirements[-1]["ownership_domain"] = target["resource_ownership"]
            requirements[-1]["reason"] = ("Both routes preserved exclusive claims and independent leases "
                                           "in the declared resource domain." if status == "PASS" else reason)
        if identity == "PPA-11" and target and "safe_reuse" in target:
            requirements[-1]["reuse_domain"] = target["safe_reuse"]
    return requirements


def score(bundle: Path) -> dict:
    rows = matrix()
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    if manifest["schema_version"] != 1 or manifest["specification"] != "0.3.0":
        raise ValueError("manifest must declare version 1 for specification 0.3.0")
    for field in ("implementation", "implementation_revision", "configuration", "environment"):
        if not manifest[field]:
            raise ValueError(f"manifest lacks {field}")
    target = target_configuration(manifest, rows)
    fixtures = [LIGHTS, MIGRATION]
    if target is not None and "Launcher pinning" in target["extensions"]:
        fixtures.append(LAUNCHER)
    if target is not None and "object_gate" in target:
        fixtures.append(OBJECT_GATE)
    if target is not None and "watchdog" in target and "Recovery" in target["extensions"]:
        fixtures.append(WATCHDOG)
    sky_declaration = SKY_DECLARATION
    if target is not None and "dual_execution" in target:
        if target["dual_execution"].get("workload") == "sky-glide":
            if DUAL_EXECUTION.stem in manifest["fixtures_sha256"] or "camera-dual-execution" in manifest["traces_sha256"]:
                raise ValueError("ambiguous PN-01 evidence from two different routes")
            fixtures.append(DISPLAY_DUAL)
            sky_declaration = DISPLAY_DECLARATION
        else:
            fixtures.append(DUAL_EXECUTION)
    if target is not None and "configuration_admission" in target:
        fixtures.append(CONFIGURATION)
    if target is not None and DECLARATION.stem in manifest["fixtures_sha256"]:
        fixtures.append(DECLARATION)
    if target is not None and "sky_glide" in target:
        fixtures.append(SKY_GLIDE)
        if sky_declaration.stem in manifest["fixtures_sha256"]:
            fixtures.append(sky_declaration)
        if BOUNDARY.stem in manifest["fixtures_sha256"]:
            fixtures.append(BOUNDARY)
        if PLANE_CLAIMS.stem in manifest["fixtures_sha256"]:
            fixtures.append(PLANE_CLAIMS)
    if target is not None and PORTABILITY.stem in manifest["fixtures_sha256"]:
        fixtures.append(PORTABILITY)
    if target is not None and MICROPYTHON_PRESSURE.stem in manifest["fixtures_sha256"]:
        fixtures.append(MICROPYTHON_PRESSURE)
    if target is not None and "micropython_dispatch" in target:
        fixtures.append(MICROPYTHON_DISPATCH)
    if target is not None and "admission_stop" in target:
        fixtures.append(ADMISSION_STOP)
    if target is not None and "resource_budgets" in target:
        fixtures.append(RESOURCE_BUDGETS)
    if target is not None and "progress_bounds" in target:
        fixtures.append(PROGRESS_BOUNDS)
    if target is not None and "resource_ownership" in target:
        fixtures.extend((RESOURCE_OWNERSHIP, resource_ownership.ROUTES))
    if target is not None and "safe_reuse" in target:
        fixtures.append(SAFE_REUSE)
    if target is not None and MICROPYTHON_SOURCE_LIMITS.stem in manifest["fixtures_sha256"]:
        fixtures.append(MICROPYTHON_SOURCE_LIMITS)
    if target is not None and "native_wakeups" in target:
        fixtures.append(NATIVE_WAKEUPS)
    if target is not None and "external_link_authority" in target:
        fixtures.append(EXTERNAL_LINK_AUTHORITY)
    if target is not None and "dvp_retirement" in target:
        fixtures.append(DVP_RETIREMENT)
    if target is not None and ("kpu_retirement" in target or "kpu_retirement_userfs" in target):
        fixtures.append(KPU_RETIREMENT)
    if target is not None and "kpu_retirement_userfs" in target:
        fixtures.append(KPU_RETIREMENT_USERFS)
    if target is not None and "audio_retirement" in target:
        fixtures.append(AUDIO_RETIREMENT)
    if target is not None and "camera_authority" in target:
        fixtures.append(CAMERA_AUTHORITY)
    if target is not None and "display_correspondence" in target:
        fixtures.append(DISPLAY_CORRESPONDENCE)
    if target is not None and "display_limits" in target:
        fixtures.append(DISPLAY_LIMITS)
    if target is not None and "lights_correspondence" in target:
        fixtures.append(LIGHTS_CORRESPONDENCE)
    if target is not None and "time_correspondence" in target:
        fixtures.append(TIME_CORRESPONDENCE)
    if OBJECT_GATE_BOUNDARIES.stem in manifest["fixtures_sha256"]:
        fixtures.append(OBJECT_GATE_BOUNDARIES)
    for fixture in fixtures:
        if manifest["fixtures_sha256"].get(fixture.stem) != digest(fixture):
            raise ValueError(f"fixture fingerprint mismatch for {fixture.name}")
    if manifest.get("legacy_manifest_sha256"):
        legacy_path = bundle / "manifest.json"
        if digest(legacy_path) != manifest["legacy_manifest_sha256"]:
            raise ValueError("underlying implementation manifest fingerprint mismatch")
        legacy = read_json(legacy_path)
        if (legacy["implementation_revision"] != manifest["implementation_revision"]
                or legacy["fixtures_sha256"].get(LIGHTS.stem) != digest(LIGHTS)):
            raise ValueError("underlying binding observations have different provenance")

    traces = manifest["traces_sha256"]
    lights = [score_observation(
        bundle, traces, case, check_lights, *LIGHT_CASES[case["id"]],
        "Lights binding and provider effects with controlled scheduling and peripheral hooks",
    ) for case in read_json(LIGHTS) if case["id"] in LIGHT_CASES]
    migration = score_observation(
        bundle, traces, read_json(MIGRATION), check_uart_logger, "PN-04", ("PPA-06",),
        "UART Logger parser cores on host, coverage limited to accepted CSV rows and counters",
    )
    observations = [*lights, migration]
    if LAUNCHER in fixtures:
        observations.append(score_observation(
            bundle, traces, read_json(LAUNCHER),
            lambda case, events: launcher_persistence.check(case, events, target),
            "PN-09", ("PPA-16",), "Persisted pins, full menu and selected launches on the target device",
        ))
    if OBJECT_GATE in fixtures:
        scope = "Object Gate applications, physical model, frame leases and preview effects"
        if target["object_gate"].get("model_userfs"):
            scope += " with the declared model supplied from temporary USERFS files"
        observations.append(score_observation(
            bundle, traces, read_json(OBJECT_GATE),
            lambda case, events: object_gate.check(case, events, target, digest(OBJECT_GATE)),
            "PN-04", ("PPA-05", "PPA-06"), scope,
        ))
    if OBJECT_GATE_BOUNDARIES in fixtures:
        observations.append(score_observation(
            bundle, traces, read_json(OBJECT_GATE_BOUNDARIES),
            lambda case, events: object_gate.check_boundaries(case, events, manifest, digest(OBJECT_GATE_BOUNDARIES)),
            "PN-04", ("PPA-06",), "Object Gate equivalent decoded inputs at task boundaries on host",
        ))
    if WATCHDOG in fixtures:
        watchdog_cases = read_json(WATCHDOG)
        for mode, case_id in (("stop", watchdog_cases["id"]), ("deadline", watchdog_cases["deadline_id"])):
            observations.append(score_observation(
                bundle, traces, {**watchdog_cases, "mode": mode, "id": case_id},
                lambda case, events: watchdog.check(case, events, target, digest(WATCHDOG)),
                "PN-08", ("PPA-15",), "WDT1 full device reset, pinned script suppression and USERFS survival",
            ))
    if DUAL_EXECUTION in fixtures:
        observations.append(score_observation(
            bundle, traces, read_json(DUAL_EXECUTION),
            lambda case, events: dual_execution.check(case, events, target, digest(DUAL_EXECUTION)),
            "PN-01", ("PPA-01", "PPA-02", "PPA-14"), "Edited MicroPython and native Camera on the installed image",
        ))
    if DISPLAY_DUAL in fixtures:
        observations.append(score_observation(
            bundle, traces, read_json(DISPLAY_DUAL),
            lambda case, events: display_dual_execution.check(case, events, target, digest(DISPLAY_DUAL)),
            "PN-01", ("PPA-01", "PPA-02", "PPA-14"), "Edited MicroPython and native Sky Glide on Display and Time",
        ))
    configuration_sources = []
    if CONFIGURATION in fixtures:
        admission = read_json(CONFIGURATION)
        if "preview_input" in target["configuration_admission"].get("reduced", {}):
            adapter = ROOT / "conformance/adapters/k210/configuration_probe.py"
            field = adapter.with_name("configuration_frame.c")
            configuration_sources.extend((adapter, field))
            admission["field_sources"] = {"instrument_sha256": digest(adapter), "field_sha256": digest(field)}
        observations.append(score_observation(
            bundle, traces, admission,
            lambda case, events: configuration.check_admission(case, events, target, manifest["implementation_revision"],
                                                               digest(CONFIGURATION)),
            "PN-10", ("PPA-14",), "Required admission, retained program IDs and AprilTag fallback across build profiles",
        ))
    if DECLARATION in fixtures:
        observations.append(score_observation(
            bundle, traces, read_json(DECLARATION),
            lambda case, events: configuration.check_declaration(case, events, manifest, digest(DECLARATION)),
            "PN-10", ("PPA-14",), "Installed image, versioned bindings, finite limits and workload evidence",
        ))
    if PORTABILITY in fixtures:
        observations.append(score_observation(
            bundle, traces, read_json(PORTABILITY),
            lambda case, events: portability.check(case, events, manifest, digest(PORTABILITY),
                                                  read_json(OBJECT_GATE), digest(OBJECT_GATE)),
            "PN-05", ("PPA-08",), "Object Gate task behavior and unchanged source across two K210 boards",
        ))
    extra_sources = configuration_sources
    if DISPLAY_DUAL in fixtures:
        extra_sources.append(Path(display_dual_execution.__file__))
    if SKY_GLIDE in fixtures:
        extra_sources.append(Path(sky_glide.__file__))
        case = read_json(SKY_GLIDE)
        fingerprint = digest(SKY_GLIDE)
        observations.append(score_observation(
            bundle, traces, case,
            lambda c, events: sky_glide.check(c, events, target, fingerprint),
            "PN-04", ("PPA-02", "PPA-05", "PPA-06", "PPA-07"),
            "Sky Glide C and MicroPython, LCD bytes, point, collision, frozen state and restart",
        ))
        if "sky-glide-k210-portability" in traces:
            observations.append(score_observation(
                bundle, traces, {"id": "sky-glide-k210-portability"},
                lambda _, events: sky_glide.check_portability(case, events, manifest, fingerprint),
                "PN-05", ("PPA-08",), "Same Sky Glide sources and presentation contract on two K210 boards",
            ))
        if BOUNDARY in fixtures:
            checker = ROOT / "tools/check_arch.py"
            policy = ROOT / "tools/architecture_layers.toml"
            extra_sources.extend((Path(public_boundary.__file__), checker, policy))
            hashes = {"fixture_sha256": digest(BOUNDARY), "checker_sha256": digest(checker),
                      "policy_sha256": digest(policy)}
            observations.append(score_observation(
                bundle, traces, read_json(BOUNDARY),
                lambda c, events: public_boundary.check(c, events, manifest, hashes),
                "PN-05", ("PPA-07",), "Paired Display and Time routes, build dependencies and provider objects",
            ))
        if sky_declaration in fixtures:
            sky_config = {**read_json(DECLARATION), **read_json(sky_declaration)}
            study = ROOT / sky_config["study"]
            sky_config.update(base_fixture_sha256=digest(DECLARATION), study_sha256=digest(study))
            extra_sources.extend((DECLARATION, study))
            observations.append(score_observation(
                bundle, traces, sky_config,
                lambda c, events: configuration.check_declaration(c, events, manifest, digest(sky_declaration)),
                "PN-10", ("PPA-02", "PPA-14"), "Versioned configuration and matched Sky Glide service subset",
            ))
            extra_sources.append(Path(sky_glide_semantics.__file__))
            observations.append(score_observation(
                bundle, traces, {**case, "id": sky_glide_semantics.OBSERVATION},
                lambda c, events: sky_glide_semantics.check(c, events, target, fingerprint, sky_config),
                "PN-02", ("PPA-03",), sky_glide_semantics.SCOPE, trace_id=case["id"],
            ))
        if PLANE_CLAIMS in fixtures and BOUNDARY in fixtures and sky_declaration in fixtures:
            collector = ROOT / "conformance/adapters/k210/plane_claims.py"
            harness = collector.with_suffix(".c")
            claims = read_json(PLANE_CLAIMS)
            inputs = [*claims["host_sources"], *claims["host_support"]]
            extra_sources.extend((Path(plane_claims.__file__), collector, harness))
            extra_sources.extend(ROOT / path for path in inputs)

            def check_claims(c, events):
                raw_image = bundle / "traces/k210-plane-image.bin"
                public = bundle / "traces/k210-public-service-boundary.jsonl"
                if not raw_image.is_file() or not public.is_file():
                    raise MissingEvidence("release image or public route evidence missing")
                hashes = {"fixture_sha256": digest(PLANE_CLAIMS), "boundary_sha256": digest(public),
                          "adapter_sha256": digest(collector), "harness_sha256": digest(harness)}
                plane_claims.check(c, events, target, hashes, raw_image.read_bytes(), read_json(public),
                                   {path: digest(ROOT / path) for path in inputs})

            observations.append(score_observation(
                bundle, traces, claims, check_claims, "PN-03", ("PPA-04",),
                "Release Display and Time bindings, host K210 arbitration with simulated LCD and clock",
            ))
    if MICROPYTHON_PRESSURE in fixtures:
        template = MICROPYTHON_PRESSURE.with_suffix(".py")
        source = template.read_text(encoding="ascii")
        template_sha = digest(template)
        extra_sources.extend((Path(micropython_pressure.__file__), template))
        observations.append(score_observation(
            bundle, traces, read_json(MICROPYTHON_PRESSURE),
            lambda case, events: micropython_pressure.check(case, source, events, target,
                                                            digest(MICROPYTHON_PRESSURE), template_sha),
            "PN-06", ("PPA-09", "PPA-12", "PPA-13"),
            "Physical K210 interpreter heap exhaustion, competing admission, stop and expiry",
        ))
    if MICROPYTHON_DISPATCH in fixtures:
        extra_sources.append(Path(micropython_dispatch.__file__))
        dispatch = read_json(MICROPYTHON_DISPATCH)
        observations.append(score_observation(
            bundle, traces, {**dispatch, "id": "k210-micropython-published-deadline"},
            lambda case, events: micropython_dispatch.check_publication(
                case, events, target, digest(MICROPYTHON_DISPATCH)),
            "PN-07", ("PPA-12",), "Script deadline propagated to the queued Lights request",
            trace_id=dispatch["id"],
        ))
        observations.append(score_observation(
            bundle, traces, read_json(MICROPYTHON_DISPATCH),
            lambda case, events: micropython_dispatch.check(case, events, target, digest(MICROPYTHON_DISPATCH)),
            "PN-07", ("PPA-11", "PPA-12", "PPA-13"),
            "Physical K210 queued MicroPython light request after STOP, run expiry and request expiry",
        ))
    if MICROPYTHON_SOURCE_LIMITS in fixtures:
        extra_sources.append(Path(micropython_source_limits.__file__))
        observations.append(score_observation(
            bundle, traces, read_json(MICROPYTHON_SOURCE_LIMITS),
            lambda case, events: micropython_source_limits.check(case, events, target, digest(MICROPYTHON_SOURCE_LIMITS)),
            "PN-06", ("PPA-09", "PPA-12", "PPA-13"),
            "Installed K210 source and duration limits, rejected admission and repeated maximum-length run",
        ))
    if NATIVE_WAKEUPS in fixtures:
        extra_sources.append(Path(native_wakeups.__file__))
        observations.append(score_observation(
            bundle, traces, read_json(NATIVE_WAKEUPS),
            lambda case, events: native_wakeups.check(case, events, target, digest(NATIVE_WAKEUPS)),
            "PN-06", ("PPA-09", "PPA-11", "PPA-13"),
            "Physical K210 native wakeup-slot exhaustion, explicit cancellation, reuse and restart",
        ))
    if EXTERNAL_LINK_AUTHORITY in fixtures:
        extra_sources.append(Path(external_link_authority.__file__))
        observations.append(score_observation(
            bundle, traces, read_json(EXTERNAL_LINK_AUTHORITY),
            lambda case, events: external_link_authority.check(case, events, target, digest(EXTERNAL_LINK_AUTHORITY)),
            "PN-03", ("PPA-04", "PPA-10"),
            "Physical K210 native UART and script I2C ownership, diagnostic conflicts and restored settings",
        ))
    if DVP_RETIREMENT in fixtures:
        extra_sources.append(Path(dvp_retirement.__file__))
        observations.append(score_observation(
            bundle, traces, read_json(DVP_RETIREMENT),
            lambda case, events: dvp_retirement.check(case, events, target, digest(DVP_RETIREMENT)),
            "PN-07", ("PPA-10", "PPA-11", "PPA-12"),
            "Physical K210 camera DVP transfer, retirement after FRAME_FINISH and buffer reuse",
        ))
    if target is not None and "kpu_retirement" in target:
        extra_sources.append(Path(kpu_retirement.__file__))
        observations.append(score_observation(
            bundle, traces, read_json(KPU_RETIREMENT),
            lambda case, events: kpu_retirement.check(case, events, target, digest(KPU_RETIREMENT)),
            "PN-07", ("PPA-10", "PPA-11", "PPA-12", "PPA-13"),
            "Physical active DMA5 stopped, KPU model retained after reset rejection and Camera lease usable",
        ))
    if KPU_RETIREMENT_USERFS in fixtures:
        extra_sources.append(Path(kpu_retirement.__file__))
        retirement_case = read_json(KPU_RETIREMENT)
        retirement_sha = digest(KPU_RETIREMENT)
        userfs_sha = digest(KPU_RETIREMENT_USERFS)
        observations.append(score_observation(
            bundle, traces, read_json(KPU_RETIREMENT_USERFS),
            lambda case, events: kpu_retirement.check_userfs(case, events, target, userfs_sha,
                                                            retirement_case, retirement_sha),
            "PN-07", ("PPA-10", "PPA-11", "PPA-12", "PPA-13"),
            "Physical DMA5 stop and KPU quarantine on Maix Cube with the test package read from USERFS",
        ))
    if AUDIO_RETIREMENT in fixtures:
        extra_sources.append(Path(audio_retirement.__file__))
        observations.append(score_observation(
            bundle, traces, read_json(AUDIO_RETIREMENT),
            lambda case, events: audio_retirement.check_trace(case, events, target, digest(AUDIO_RETIREMENT)),
            "PN-07", ("PPA-11", "PPA-12", "PPA-13"),
            "Cube DMA3 idleness and original budgets after native close, HMPY STOP and script expiry",
        ))
    if CAMERA_AUTHORITY in fixtures:
        extra_sources.append(Path(camera_authority.__file__))
        camera_case = read_json(CAMERA_AUTHORITY)
        camera_sha = digest(CAMERA_AUTHORITY)
        observations.append(score_observation(
            bundle, traces, camera_case,
            lambda case, events: camera_authority.check_authority(case, events, target, camera_sha),
            "PN-03", ("PPA-04", "PPA-10"),
            "Physical Camera claim conflicts, compatible previews and unchanged held frame bytes",
        ))
        observations.append(score_observation(
            bundle, traces, {**camera_case, "id": "k210-native-camera-startup-cleanup"},
            lambda case, events: camera_authority.check_partial_start(case, events, target, camera_sha),
            "PN-07", ("PPA-10", "PPA-11", "PPA-13"),
            "Failed native startup after claiming Camera, preserved origin error and successful retry",
            trace_id=camera_case["id"],
        ))
    if DISPLAY_CORRESPONDENCE in fixtures:
        extra_sources.append(Path(display_correspondence.__file__))
        display_case = read_json(DISPLAY_CORRESPONDENCE)
        display_sha = digest(DISPLAY_CORRESPONDENCE)
        observations.append(score_observation(
            bundle, traces, display_case,
            lambda case, events: display_correspondence.check_correspondence(case, events, target, display_sha),
            "PN-02", ("PPA-02", "PPA-03"),
            "Physical Display RGB565 geometry, draw order, clipping and invalid batch atomicity",
        ))
        observations.append(score_observation(
            bundle, traces, {**display_case, "id": "k210-display-overlay-exception-retirement"},
            lambda case, events: display_correspondence.check_exception(case, events, target, display_sha),
            "PN-07", ("PPA-10", "PPA-11", "PPA-13"),
            "Physical Display overlay retired after an uncaught script exception, independent BASE recovered",
            trace_id=display_case["id"],
        ))
    if DISPLAY_LIMITS in fixtures:
        extra_sources.extend((Path(display_limits.__file__), Path(display_correspondence.__file__),
                              DISPLAY_CORRESPONDENCE))
        display_panel = read_json(DISPLAY_CORRESPONDENCE)
        display_panel_sha = digest(DISPLAY_CORRESPONDENCE)
        display_limits_sha = digest(DISPLAY_LIMITS)
        observations.append(score_observation(
            bundle, traces, read_json(DISPLAY_LIMITS),
            lambda case, events: display_limits.check(case, events, target, display_limits_sha,
                                                      display_panel, display_panel_sha),
            "PN-06", ("PPA-09",),
            "Physical Display command and text capacity, atomic overflow, presentation and reuse",
        ))
    if LIGHTS_CORRESPONDENCE in fixtures:
        extra_sources.append(Path(lights_correspondence.__file__))
        lights_case = read_json(LIGHTS_CORRESPONDENCE)
        lights_sha = digest(LIGHTS_CORRESPONDENCE)
        observations.append(score_observation(
            bundle, traces, lights_case,
            lambda case, events: lights_correspondence.check_levels(case, events, target, lights_sha),
            "PN-02", ("PPA-02", "PPA-03"),
            "Illumination and RGB endpoints, rounding and rejected writes at physical PWM timers",
        ))
        observations.append(score_observation(
            bundle, traces, {**lights_case, "id": "k210-lights-pwm-shared-authority"},
            lambda case, events: lights_correspondence.check_authority(case, events, target, lights_sha),
            "PN-03", ("PPA-04", "PPA-10"),
            "Native and script Lights conflicts, unchanged PWM registers and restored settings after release",
            trace_id=lights_case["id"],
        ))
    if TIME_CORRESPONDENCE in fixtures:
        extra_sources.append(Path(time_correspondence.__file__))
        time_case = read_json(TIME_CORRESPONDENCE)
        time_sha = digest(TIME_CORRESPONDENCE)
        observations.append(score_observation(
            bundle, traces, time_case,
            lambda case, events: time_correspondence.check_correspondence(case, events, target, time_sha),
            "PN-02", ("PPA-02", "PPA-03"),
            "Cross-core monotonic clock, milliseconds conversion and physical Time wait limits",
        ))
        observations.append(score_observation(
            bundle, traces, {**time_case, "id": "k210-time-terminal-waits"},
            lambda case, events: time_correspondence.check_terminal_waits(case, events, target, time_sha),
            "PN-07", ("PPA-12", "PPA-13"),
            "Native wake ordering and distinct MicroPython STOP and expiry during a physical wait",
            trace_id=time_case["id"],
        ))
        observations.append(score_observation(
            bundle, traces, {**time_case, "id": "k210-time-stalled-clock"},
            lambda case, events: time_correspondence.check_frozen_clock(case, events, target, time_sha),
            "PN-06", ("PPA-12",),
            "Bounded stall polling and a retained Time fault on the physical target",
            trace_id=time_case["id"],
        ))
    if ADMISSION_STOP in fixtures:
        extra_sources.extend([Path(admission_stop.__file__), Path(lifecycle.__file__),
                              *(admission_stop.PROBES / name for name in (*admission_stop.INPUTS, "admission_collect.py"))])
        case = read_json(ADMISSION_STOP)

        def admission_check(item, events):
            points, build = admission_stop.read_steps(case, events, target, digest(ADMISSION_STOP), bundle, traces)
            if item["id"] == admission_stop.ADMISSION:
                admission_stop.check_admission(case, points, build)
            elif item["id"] == admission_stop.STOP:
                admission_stop.check_stop(case, points)
            else:
                admission_stop.check_budget(points)

        for identifier, scenario, requirement, scope in (
            (admission_stop.ADMISSION, "PN-06", "PPA-13", "Native admission and executor refusal after overlay acquisition"),
            (admission_stop.STOP, "PN-07", "PPA-13", "Native and script stop, withheld completion, failure and cross-scope reuse"),
            (admission_stop.BUDGET, "PN-07", "PPA-12", "Published Lights deadline during the independent admission trial"),
        ):
            observations.append(score_observation(
                bundle, traces, {**case, "id": identifier}, admission_check, scenario, (requirement,), scope,
                trace_id=case["id"]))
        # Replay original fault inputs with their original host oracles. These
        # controlled callbacks cannot substitute for the physical cases above.
        if manifest.get("legacy_manifest_sha256"):
            for scenario, groups in admission_stop.FAULTS.items():
                for group, names in groups.items():
                    path = FIXTURES / (group + ".json")
                    if legacy["fixtures_sha256"].get(group) != digest(path):
                        continue
                    extra_sources.append(path)
                    cases = {item["id"]: item for item in read_json(path)}
                    native = group.startswith("lifecycle")
                    oracle = lifecycle.check if native else shared_script.check
                    limits = legacy["limits"]["Lifecycle" if native else "Time"]
                    for name in names:
                        observations.append(score_observation(
                            bundle, traces, cases[name], lambda c, ev: oracle(c, ev, limits),
                            scenario, ("PPA-13",), "Controlled host fault replay of " + group))
    if RESOURCE_BUDGETS in fixtures:
        extra_sources.extend([Path(resource_budgets.__file__), *resource_budgets.EXTRA])
        budgets = read_json(RESOURCE_BUDGETS)
        for identifier, check, scope in (
            (resource_budgets.DEVICE, resource_budgets.check_device,
             "K210 native state, stack, output, HMPY, input, RPC and shared frame/media pressure and reuse"),
            (resource_budgets.HOST, resource_budgets.check_host,
             "Staged USERFS on RAM-backed LittleFS and K210 display dirty-list and view limits on a host LCD"),
        ):
            observations.append(score_observation(
                bundle, traces, {**budgets, "id": identifier},
                lambda item, events: check(item, events, target, digest(RESOURCE_BUDGETS), bundle, traces),
                "PN-06", ("PPA-09",), scope))
    if PROGRESS_BOUNDS in fixtures:
        extra_sources.extend([Path(progress_bounds.__file__), *progress_bounds.EXTRA])
        profile = read_json(PROGRESS_BOUNDS)
        for identifier, scenario, verify, description in (
            (progress_bounds.BOUNDS, "PN-06", progress_bounds.check_clock,
             "Configured limits, wait slices, cancellation, frozen and regressing clocks"),
            (progress_bounds.HANDOFF, "PN-07", progress_bounds.check_handoff,
             "Finite handoff, rejected late work, partial effects and multi-provider retirement"),
        ):
            observations.append(score_observation(
                bundle, traces, {**profile, "id": identifier},
                lambda item, events: verify(item, progress_bounds.observe(
                    item, events, manifest, digest(PROGRESS_BOUNDS), bundle)),
                scenario, ("PPA-12",), description, trace_id=profile["id"]))
    if RESOURCE_OWNERSHIP in fixtures:
        extra_sources.extend([Path(resource_ownership.__file__), *resource_ownership.EXTRA])
        profile = read_json(RESOURCE_OWNERSHIP)

        def check_ownership(item, events, *, lifetime):
            event = resource_ownership.observe(item, events, manifest, digest(RESOURCE_OWNERSHIP), bundle)
            board = target["board"]
            if lifetime:
                resource_ownership.check_lifetime(item, event, board)
            else:
                resource_ownership.check_routes(event, board, (bundle / "traces/k210-plane-image.bin").read_bytes())
                resource_ownership.check_exclusion(item, event, board)

        for identifier, scenario, description in (
            (profile["id"], "PN-03", "Release routes and physical exclusion before peripheral effects"),
            (profile["lifetime_id"], "PN-07", "Borrow preservation, stale returns and reuse after stop or fault"),
        ):
            observations.append(score_observation(
                bundle, traces, {**profile, "id": identifier},
                lambda item, events, lifetime=scenario == "PN-07": check_ownership(item, events, lifetime=lifetime),
                scenario, ("PPA-10",), description, trace_id=profile["id"]))
    if SAFE_REUSE in fixtures:
        extra_sources.extend([Path(safe_reuse.__file__), *safe_reuse.EXTRA])
        observations.append(score_observation(
            bundle, traces, read_json(SAFE_REUSE),
            lambda item, events: safe_reuse.check(item, events, manifest, digest(SAFE_REUSE), bundle),
            "PN-07", ("PPA-11",), "DMA abort, protected retry, quarantine and mailbox reuse after cancellation"))
    requirements = score_requirements(rows, observations, target)
    statuses = {row["status"] for row in requirements}
    qualification = "FAIL" if "FAIL" in statuses else "NOT RUN" if "NOT RUN" in statuses else "PASS"
    sources = (Path(__file__), Path(shared_script.__file__), Path(launcher_persistence.__file__),
               Path(object_gate.__file__), Path(watchdog.__file__), Path(dual_execution.__file__),
               Path(configuration.__file__), Path(portability.__file__), *fixtures, *extra_sources,
               SPEC / "README.md", SPEC / "CONFORMANCE.md", SPEC / "requirements.csv")
    return {
        "specification": "0.3.0",
        "configuration": manifest["configuration"],
        "manifest_sha256": digest(manifest_path),
        "suite_sha256": hashlib.sha256("".join(map(digest, sources)).encode("ascii")).hexdigest(),
        "qualification": qualification,
        "target": target,
        "observations": observations,
        "requirements": requirements,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, nargs="?")
    parser.add_argument("--check-matrix", action="store_true")
    args = parser.parse_args()
    try:
        if args.check_matrix:
            print(f"Verified {len(matrix())} progressive requirements and the prior-clause crosswalk.")
        if args.bundle is None:
            if args.check_matrix:
                return 0
            parser.error("provide a bundle or --check-matrix")
        report = score(args.bundle)
        (args.bundle / "progressive-report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n",
        )
    except (KeyError, IndexError, OSError, TypeError, ValueError) as error:
        parser.exit(2, f"Cannot score progressive evidence: {error}\n")
    for result in report["observations"]:
        print(f"{result['status']} {result['id']}")
    print(f"{report['qualification']} Progressive qualification")
    return {"PASS": 0, "FAIL": 1, "NOT RUN": 2}[report["qualification"]]


if __name__ == "__main__":
    raise SystemExit(main())
