"""Observe an actual K210 binding queued across STOP and both deadline kinds."""

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe, output
from conformance.oracle.micropython_dispatch import check_trial
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from sky_glide_bench import command


BRIDGE = "firmware/src/adapters/micropython/micropython_capability_bridge.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
SUFFIX = "-q03-dispatch"
IMAGE = "dispatch-probe.bin"
FIXTURE = ROOT / "conformance/fixtures/micropython_dispatch.json"
SOURCE = b'''import hackylens as hl
print("Q03LIGHT ready")
try:
    hl.led(21)
except RuntimeError as error:
    print("Q03LIGHT error", str(error))
else:
    print("Q03LIGHT written")
'''


def instrument(stage):
    bridge = stage / BRIDGE
    marker = "\nstatic uint8_t binding_display_cancelled(const void *context)"
    patch_text(bridge, marker, "\n" + Path(__file__).with_suffix(".c").read_text(encoding="utf-8") + marker)
    marker = "    control->complete_ticket = ticket;"
    patch_text(bridge, marker, marker + "\n    dispatch_probe_completion(control, ticket);")
    marker = "    control->request_ticket = ticket;"
    patch_text(bridge, marker, marker + "\n    dispatch_probe_hold_worker(operation);")
    marker = "    if(!control->run_active)\n        return;"
    patch_text(bridge, marker, marker + "\n    if(dispatch_probe_wait_on_core0(control))\n        return;")
    marker = "    case MICROPYTHON_BINDING_OP_LED:\n    {"
    patch_text(bridge, marker, marker + "\n        if(dispatch_probe()->mode)\n            dispatch_probe()->led_dispatches++;")
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, "extern void q03_dispatch_arm(unsigned mode);\n"
               "extern void q03_dispatch_observe(void);\n\n" + marker + r'''
    if(strcmp(cmd, "Q03DISPATCH STOP") == 0 || strcmp(cmd, "Q03DISPATCH DEADLINE") == 0 ||
       strcmp(cmd, "Q03DISPATCH REQUEST") == 0 || strcmp(cmd, "Q03DISPATCH CLEAR") == 0)
    {
        q03_dispatch_arm(cmd[12] == 'S' ? 1U : cmd[12] == 'D' ? 2U : cmd[12] == 'R' ? 3U : 0U);
        return;
    }
    if(strcmp(cmd, "Q03DISPATCH OBS") == 0)
    {
        q03_dispatch_observe();
        return;
    }
''')


def build(records):
    provenance = build_diagnostic(records, IMAGE, (BRIDGE, DEBUG), instrument, SUFFIX)
    write_json(records / "dispatch-build.json", {**provenance, "probe_sha256": binary_digest(Path(__file__)),
               "instrumentation_sha256": binary_digest(Path(__file__).with_suffix(".c"))})


def trial(link, board, version, name, mode, event):
    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(name, time_limit_ms=350 if mode == 2 else 7000)
        if mode == 1:
            observe(client, lambda status: status.run_id == run_id and "Q03LIGHT queued" in output(client, run_id))
            client.stop()
            event["stop_acknowledged"] = True
        result = observe(client, lambda status: status.run_id == run_id and status.runtime_state not in ACTIVE)
        client.poll(0.1)
        event.update(mode=mode, status=asdict(result), stdout=output(client, run_id))
    finally:
        client.close()


def collect(records, port):
    fixture = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    board = identity["board"]
    version = read_json(Path(identity["image"]).with_suffix(".attestation.json"))["firmware_version"]
    provenance = read_json(records / "dispatch-build.json")
    if (binary_digest(Path(identity["image"])) != provenance["image_sha256"]
            or binary_digest(records / IMAGE) != provenance["diagnostic_sha256"]):
        raise ValueError("the full image or diagnostic hash changed")
    report = {"board": board, **provenance, "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"],
              "script_sha256": hashlib.sha256(SOURCE).hexdigest(), "runs": []}
    name = f"q03dispatch_{secrets.token_hex(3)}.py"
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us):
            raise RuntimeError("a manually started program is active")
    if name in original:
        raise ValueError("temporary script name already exists")
    try:
        load_ram(port, board, records / IMAGE, records / "dispatch-ram.log")
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            client, report["hello"] = open_device(link, board, version + SUFFIX)
            try:
                client.upload(name, SOURCE)
                if client.read_file(name) != SOURCE:
                    raise ValueError("installed script differs from the fixture source")
            finally:
                client.close()
            for expected, verb in zip(fixture["runs"], ("STOP", "DEADLINE", "REQUEST"), strict=True):
                mode = expected["mode"]
                command(link, f"Q03DISPATCH {verb}", f"Q03DISPATCH ARM {mode}")
                event = {}
                report["runs"].append(event)
                trial(link, board, version + SUFFIX, name, mode, event)
                event["observation"] = command(link, "Q03DISPATCH OBS", r"Q03DISPATCH OBS(?: \d+){12}\s*$")[-1]
                check_trial(fixture, expected, event)
            command(link, "Q03DISPATCH CLEAR", "Q03DISPATCH ARM 0")
            report["retry"] = {}
            trial(link, board, version + SUFFIX, name, 0, report["retry"])
            if report["retry"]["status"]["exit_reason"] != 1 or "Q03LIGHT written" not in report["retry"]["stdout"]:
                raise ValueError("retry could not use the released light")
            report["passed"] = True
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                report["userfs_restored"] = files(client) == original
        finally:
            write_json(records / "dispatch-observations.json", report)
    if not report["userfs_restored"]:
        raise RuntimeError("USERFS did not match its initial contents")
    print(f"{board}: queued light dispatch rejected after STOP and both expiry cases, retry completed", flush=True)


def attach(records: Path, bundle: Path) -> None:
    fixture = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    built = read_json(records / "dispatch-build.json")
    evidence = read_json(records / "dispatch-observations.json")
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    target_fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    if (any(target[field] != identity[field] or evidence[field] != identity[field] for field in target_fields)
            or any(evidence.get(field) != value for field, value in built.items())
            or binary_digest(Path(identity["image"])) != built["image_sha256"]
            or binary_digest(Path(identity["elf"])) != built["release_elf_sha256"]
            or binary_digest(records / IMAGE) != built["diagnostic_sha256"]):
        raise ValueError("the raw dispatch observation differs from the target and diagnostic build records")
    fixture_sha = digest(FIXTURE)
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps({"event": "micropython_dispatch", "fixture_sha256": fixture_sha, **evidence}) + "\n")
    target["micropython_dispatch"] = built
    manifest["fixtures_sha256"][FIXTURE.stem] = fixture_sha
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", help="collect observations from a physical target")
    mode.add_argument("--bundle", type=Path, help="attach recorded observations to the exact target bundle")
    args = parser.parse_args()
    if args.port:
        collect(args.records, args.port)
    elif args.bundle:
        attach(args.records, args.bundle)
    else:
        build(args.records)


if __name__ == "__main__":
    main()
