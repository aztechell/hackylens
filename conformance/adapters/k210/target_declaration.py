"""Collect a versioned declaration from the exact linked and running K210 build."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path

from conformance.adapters.k210.describe_build import DECLARED_LIMITS, compiler_metadata, integer_define, match
from conformance.adapters.k210.diagnostic import binary_digest
from conformance.adapters.k210.launcher_probe import write_json
from conformance.adapters.k210.registry_elf import inspect
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware, firmware_attestation


FIXTURE = ROOT / "conformance/fixtures/versioned_configuration.json"
SKY_DECLARATION = FIXTURE.with_name("sky_glide_configuration.json")
DISPLAY_DECLARATION = FIXTURE.with_name("sky_glide_display_configuration.json")
LIMITS = {
    **DECLARED_LIMITS,
    "native_slots": ("firmware/src/app_runtime/runtime_private.h", "HK_APP_RUNTIME_SLOT"),
    "frame_slots": ("firmware/src/services/frame_pool.h", "FRAME_POOL_CAMERA_SLOT_COUNT"),
    "launcher_pin_slots": ("firmware/src/storage/userfs.h", "USERFS_PIN_MAX"),
    "launcher_presentation_slots": ("firmware/src/core/hk_menu_order.h", "HK_MENU_ORDER_CAPACITY"),
    "userfs_file_bytes": ("firmware/src/storage/userfs.h", "USERFS_FILE_MAX"),
    "hmpy_payload_bytes": ("firmware/src/services/hmpy_codec.h", "HMPY_MAX_PAYLOAD_SIZE"),
}


def contract(name: str) -> dict:
    path = ROOT / name
    text = path.read_text(encoding="utf-8")
    return {"path": name, "sha256": digest(path),
            "contract_id": match(r"^contract-id:\s+([^\s]+)", text, name),
            "version": match(r"^version:\s+([^\s]+)", text, name)}


def inspect_build(records: Path, identity: dict, fixture: dict, *, registry_path: Path | None = None) -> dict:
    image = Path(identity["image"])
    elf = Path(identity["elf"])
    board = build_firmware.load_board(identity["board"])
    board = replace(board, data={**board.data, "releaseable": False})
    stage = build_firmware.find_sdk() / "src" / elf.name
    attestation_path = image.with_suffix(".attestation.json")
    attestation = firmware_attestation.read_and_validate(attestation_path, image, board, expected_target="full")
    capabilities_path = records / "capabilities.json"
    if (attestation["image"]["sha256"] != identity["image_sha256"]
            or binary_digest(capabilities_path) != attestation["composition"]["capabilities_sha256"]
            or binary_digest(elf.with_suffix(".bin")) != attestation["image"]["sha256"]):
        raise ValueError("capability record or linked executable does not identify the installed raw image")
    capabilities = read_json(capabilities_path)
    providers = {provider: contract("docs/spec/capabilities/" + Path(provider).stem.removesuffix("_adapter").upper() + ".md")
                 for provider in capabilities["bindings"]}
    apps = build_firmware.app_composition.load_model()["apps"]
    enabled = set(attestation["composition"]["enabled_apps"])
    limits = {entry["id"]: entry["limits"] for entry in apps if entry["id"] in enabled}
    record = records / "configuration-declared-build.json"
    declaration = {"implementation_revision": identity["revision"], "boards": [
        {"board_id": board.id, "attestation": attestation, "native_descriptor_limits": limits},
    ]}
    if registry_path is None:
        write_json(record, declaration)
        toolchain = build_firmware.find_toolchain_bin()
        objdump = next(toolchain.glob("riscv64-unknown-elf-objdump*"))
        registry = inspect(elf, attestation_path, str(objdump), build_record=record,
                           app_manifests=ROOT / "firmware/src/apps")
    else:
        registry = read_json(registry_path)
        expected = {"board": board.id, "elf_sha256": binary_digest(elf),
                    "attestation_sha256": binary_digest(attestation_path),
                    "firmware_image_sha256": attestation["image"]["sha256"],
                    "implementation_revision": identity["revision"], "build_record_sha256": binary_digest(record)}
        if (any(registry.get(key) != value for key, value in expected.items())
                or read_json(record) != declaration):
            raise ValueError("recorded registry inspection does not match the target ELF and build declaration")
    declared_limits = {name: integer_define(stage, path, macro) for name, (path, macro) in LIMITS.items()}
    return {"attestation": attestation, "registry": registry, "compiler": compiler_metadata(elf.parent),
            "capabilities": capabilities, "providers": providers, "limits": declared_limits,
            "contracts": [contract(name) for name in fixture["contracts"]],
            "binding_map": {"path": "docs/PYTHON_TO_C.md", "sha256": digest(ROOT / "docs/PYTHON_TO_C.md")},
            "board_description": {"path": f"boards/{board.id}/board.toml",
                                  "sha256": digest(board.directory / "board.toml")}}


def collect(records: Path, bundle: Path, *, registry_path: Path | None = None,
            workload: str = "object-gate") -> None:
    fixture = read_json(FIXTURE)
    selected = FIXTURE
    identity = read_json(records / "image.json")
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    if workload == "sky-glide":
        display = target["dual_execution"].get("workload") == workload
        selected = DISPLAY_DECLARATION if display else SKY_DECLARATION
        fixture.update(read_json(selected))
    if (target["image_sha256"], target["board"], target["firmware_source_diff_sha256"],
            manifest["implementation_revision"]) != (
        identity["image_sha256"], identity["board"], identity["firmware_source_diff_sha256"], identity["revision"],
    ):
        raise ValueError("target and build declarations differ")
    traces = bundle / "traces"
    paired = {name: digest(traces / f"{name}.jsonl") for name in fixture["required_traces"]}
    if any(manifest["traces_sha256"].get(name) != sha for name, sha in paired.items()):
        raise ValueError("paired evidence differs from the target bundle")
    route = "k210-display-dual-execution" if selected == DISPLAY_DECLARATION else "camera-dual-execution"
    dual = json.loads((traces / f"{route}.jsonl").read_text(encoding="utf-8").splitlines()[0])
    build = inspect_build(records, identity, fixture, registry_path=registry_path)
    event = {"event": "configuration_declaration", "board": identity["board"], "specification": manifest["specification"],
             "revision": identity["revision"], "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"],
             "image_sha256": identity["image_sha256"], "extensions": target["extensions"], "build": build,
             "fixture_sha256": digest(selected), "runtime_hello": dual["hello"], "binding_versions_observed": {
                 "app_sdk": dual["app_sdk_version"], "hmpy": dual["hello"]["protocol_version"]},
             "execution": {"foreground_native_slots": build["limits"]["native_slots"], "script_request_slots": 1,
                           "core1_executor_slots": 1, "services_core": 0, "script_core": 1},
             "failure_policy": {"native_stop": "retire-scoped-resources-with-deadline",
                                "script_stop": "cooperative-then-wdt1", "script_deadline": "cooperative-then-wdt1",
                                "recovery_scope": "whole-device", "watchdog_autostart": "suppress-for-recovery-boot"},
             "paired_traces_sha256": paired}
    if selected in (SKY_DECLARATION, DISPLAY_DECLARATION):
        event["base_fixture_sha256"] = digest(FIXTURE)
        event["matched_service_domain"] = {
            "workload": fixture["workload"], "shared_operations": fixture["shared_operations"],
            "study": fixture["study"], "study_sha256": digest(ROOT / fixture["study"]),
        }
    trace = traces / f"{fixture['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    manifest["fixtures_sha256"][selected.stem] = digest(selected)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{identity['board']}: declared {len(build['registry']['entries'])} linked app descriptors", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--workload", choices=("object-gate", "sky-glide"), default="object-gate")
    parser.add_argument("--registry", type=Path, help="reuse an inspection of the exact target ELF and build record")
    args = parser.parse_args()
    collect(args.records, args.bundle, registry_path=args.registry, workload=args.workload)


if __name__ == "__main__":
    main()
