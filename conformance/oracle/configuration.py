"""Score K210 composition, persisted identity and build declarations."""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath
import re


class IncompleteConfigurationTrace(ValueError):
    """The evidence does not identify or exercise the declared configuration."""


def canonical_sha256(document: dict) -> str:
    wire = json.dumps(document, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n"
    return hashlib.sha256(wire.encode("utf-8")).hexdigest()


def check_admission(fixture: dict, events: list[dict], target: dict, revision: str, fixture_sha: str) -> None:
    if [event["event"] for event in events] != ["configuration_context", "configuration_required",
            "configuration_loaded", "configuration_loaded", "configuration_optical", "configuration_restored"]:
        raise IncompleteConfigurationTrace("expected required admission, both configured menu runs and optional fallback")
    context, required, full, reduced, optical, restored = events
    board = target["board"]
    provenance = target["configuration_admission"]
    image = target["image_sha256"]
    if ((context["board"], context["full_image_sha256"], provenance["full"]["image_sha256"], provenance["revision"],
            provenance["fixture_sha256"]) != (board, image, image, revision, fixture_sha)
            or context["full_probe_sha256"] != provenance["full"]["diagnostic_sha256"]
            or context["reduced_probe_sha256"] != provenance["reduced"]["diagnostic_sha256"]
            or context["full_probe_sha256"] == context["reduced_probe_sha256"]):
        raise IncompleteConfigurationTrace("full and reduced probes do not match the build record")
    version = context["hello"]["firmware_version"]
    for hello, expected_version in ((context["hello"], version), (context["diagnostic_hello"], version + "-q03-composition"),
                                    (reduced["hello"], version + "-q03-reduced"), (restored["hello"], version)):
        if (hello["board"], hello["firmware_version"], hello["filesystem_state"]) != (board, expected_version, 5):
            raise IncompleteConfigurationTrace("runtime did not identify the expected board, build, and mounted USERFS")

    app, service = fixture["required_app"], fixture["required_service"]
    if required["arguments"] != ["full", "--board", board, "--require-app", app,
                                 "--disable-capability", "hackylens.cap." + service]:
        raise IncompleteConfigurationTrace("required-service rejection used different build inputs")
    if required["effects"] or required["result"] != f"required app {app!r} is unavailable on {board}: {[service]}":
        raise ValueError("required-app admission failed to reject before dependent work")

    disabled_app, retained_app = fixture["disabled_app"], fixture["retained_app"]
    optional = fixture["optional_service"]
    original = context["original_menu"]
    first_two = [[1, disabled_app], [1, retained_app]]
    if (full["phase"], reduced["phase"]) != ("full", "reduced") or any(item not in original for item in first_two):
        raise IncompleteConfigurationTrace("both persistent application identities are required in the starting menu")
    reordered = first_two + [entry for entry in original if entry not in first_two]
    if reordered == original:
        raise IncompleteConfigurationTrace("the test settings did not change the starting order")
    if (context["save"] != "Q03CSAVE 0" or context["payload_sha256"] != reduced["payload_sha256"]
            or not re.fullmatch(r"[0-9a-f]{64}", context["payload_sha256"])):
        raise ValueError("the stored settings payload did not survive the configuration change")
    for observation, expected in ((full, disabled_app), (reduced, "-")):
        if (observation["autostart_id"], observation["persistable"], observation["resolved"], observation["peer"],
                observation["load"], observation["payload_bytes"]) != (
            fixture["disabled_autostart_id"], 1, expected, retained_app, 0, fixture["payload_bytes"],
        ):
            raise ValueError(f"{observation['phase']}: a persisted ID changed meaning or became non-persistable")
    if full["menu"] != reordered or reduced["menu"] != [item for item in reordered if item not in [[1, disabled_app], [1, optional]]]:
        raise ValueError("the stored menu order mapped to different program identities")
    if reduced["disabled_launch"] != "HKAPP ERROR":
        raise ValueError("the disabled application remained launchable")

    declared = provenance["reduced"]
    registry = declared["registry"]
    if registry["board"] != board or registry["firmware_image_sha256"] != declared["image_sha256"]:
        raise IncompleteConfigurationTrace("the reduced registry does not identify the reduced image")
    expected_apps = set(target["dual_execution"]["native_registry_ids"]) - {disabled_app, optional}
    if {entry["id"] for entry in registry["entries"]} != expected_apps:
        raise ValueError("the reduced linked registry differs from the declared exclusions")
    if ({"consumer": retained_app, "id": optional, "fallback": fixture["fallback"]} not in declared["fallbacks"]
            or not any(item["id"] == optional for item in declared["capabilities"]["absences"])):
        raise ValueError("the absent accelerometer or optical fallback was not declared")
    trial = fixture["optical_trial"]
    if "preview_input" in declared or "preview_input" in optical or "field" in optical:
        if (declared.get("preview_input") != "synthetic-rgb565"
                or optical.get("preview_input") != declared["preview_input"]
                or any(declared.get(key) != value for key, value in fixture["field_sources"].items())
                or not re.fullmatch(r"Q03CFIELD(?: \d+){5}", optical.get("field", ""))):
            raise IncompleteConfigurationTrace("missing calibration field producer or observed frame input")
        active, delivered, released, first, last = map(int, optical["field"].split()[1:])
        if (active, first, last) != (1, 0, (31 << 11) | 29) or not 0 < optical["previews"] <= delivered == released:
            raise ValueError("the calibration field was not presented and returned")
    if ((optical["launch"], optical["sensor"], optical["range_mm"], optical["horizontal_mm"]) !=
            ("HKAPP OK", 0, trial["range_mm"], trial["horizontal_mm"]) or optical["previews"] <= 0):
        raise ValueError("AprilTag did not retain its optical measurement with the accelerometer absent")
    if restored["userfs_restored"] is not True:
        raise ValueError("the original USERFS contents were not restored")


def check_declaration(fixture: dict, events: list[dict], manifest: dict, fixture_sha: str) -> None:
    if len(events) != 1 or events[0]["event"] != "configuration_declaration":
        raise IncompleteConfigurationTrace("one exact-build declaration is required")
    declaration = events[0]
    target = manifest["target"]
    board, image = target["board"], target["image_sha256"]
    if ((declaration["fixture_sha256"], declaration["specification"], declaration["revision"],
         declaration["firmware_source_diff_sha256"], declaration["board"], declaration["image_sha256"],
         declaration["extensions"]) != (fixture_sha, fixture["specification"], manifest["implementation_revision"],
         target["firmware_source_diff_sha256"], board, image, target["extensions"])):
        raise IncompleteConfigurationTrace("the declaration is for a different target image or specification")
    paired = declaration["paired_traces_sha256"]
    if fixture.get("workload") == "sky-glide":
        domain = declaration["matched_service_domain"]
        if (declaration["base_fixture_sha256"] != fixture["base_fixture_sha256"]
                or any(domain[k] != fixture[k] for k in ("workload", "study", "shared_operations"))
                or domain["study_sha256"] != fixture["study_sha256"]):
            raise IncompleteConfigurationTrace("the declared Sky Glide binding domain or study differs")
    if (set(paired) != set(fixture["required_traces"])
            or any(not re.fullmatch(r"[0-9a-f]{64}", sha) or manifest["traces_sha256"].get(name) != sha
                   for name, sha in paired.items())):
        raise IncompleteConfigurationTrace("the declaration does not point to the required paired evidence")

    build = declaration["build"]
    attestation, registry, capabilities = build["attestation"], build["registry"], build["capabilities"]
    hello = declaration["runtime_hello"]
    if ((attestation["board_id"], registry["board"], capabilities["board"], hello["board"]) != (board,) * 4
            or (attestation["image"]["sha256"], registry["firmware_image_sha256"]) != (image, image)
            or hello["firmware_version"] != attestation["firmware_version"]
            or registry["elf_sha256"] != target["dual_execution"]["elf_sha256"]
            or canonical_sha256(attestation) != registry["attestation_sha256"]
            or canonical_sha256(capabilities) != attestation["composition"]["capabilities_sha256"]):
        raise IncompleteConfigurationTrace("running image, linked registry, and build attestations disagree")
    if (attestation["wdt_fault_injection"] is not False
            or {entry["id"] for entry in registry["entries"]} != set(attestation["composition"]["enabled_apps"]) or any(
                entry["state_capacity_bytes"] < entry["limits"]["state_bytes"] for entry in registry["entries"])):
        raise ValueError("linked app identities or declared state limits disagree with the full build")
    native_version = ".".join(map(str, declaration["binding_versions_observed"]["app_sdk"]))
    if (native_version != fixture["contracts"]["docs/spec/APP_SDK.md"]
            or hello["protocol_version"] != fixture["protocol_version"]
            or declaration["binding_versions_observed"]["hmpy"] != hello["protocol_version"]):
        raise ValueError("the observed language binding versions disagree with the declared contracts")
    contracts = {document["path"]: document["version"] for document in build["contracts"]}
    providers = build["providers"]
    if contracts != fixture["contracts"] or set(providers) != set(capabilities["bindings"]):
        raise IncompleteConfigurationTrace("enabled service contracts and their versions are incomplete")
    for provider, info in providers.items():
        name = PurePosixPath(provider).stem.removesuffix("_adapter")
        if info["version"] != fixture["providers"].get(name):
            raise ValueError(f"{provider}: enabled provider has a different contract version")
    if build["binding_map"]["path"] != "docs/PYTHON_TO_C.md" or not re.fullmatch(r"[0-9a-f]{64}", build["binding_map"]["sha256"]):
        raise IncompleteConfigurationTrace("the native and script public binding mapping is missing")
    limits = build["limits"]
    if ((limits["script_heap_bytes"], limits["script_source_bytes"], limits["script_max_limit_ms"]) !=
            (fixture["heap_bytes"], fixture["source_bytes"], fixture["maximum_run_ms"])
            or (hello["source_max"], hello["file_max"], hello["max_payload"], target["launcher"]["pin_capacity"],
                target["launcher"]["presentation_capacity"]) != (limits["script_source_bytes"], limits["userfs_file_bytes"],
                limits["hmpy_payload_bytes"], limits["launcher_pin_slots"], limits["launcher_presentation_slots"])):
        raise ValueError("the declared finite limits disagree with the running configuration")
    if ({name: declaration["execution"].get(name) for name in fixture["runtime_slots"]} != fixture["runtime_slots"]
            or declaration["failure_policy"] != {"native_stop": "retire-scoped-resources-with-deadline",
            "script_stop": "cooperative-then-wdt1", "script_deadline": "cooperative-then-wdt1",
            "recovery_scope": "whole-device", "watchdog_autostart": "suppress-for-recovery-boot"}):
        raise ValueError("execution admission or failure policy differs from the declared K210 configuration")
