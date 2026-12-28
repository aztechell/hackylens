"""Record admission, cancellation and delayed acknowledgements over UART."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import time

from conformance.adapters.k210 import admission_probe as probe
from conformance.adapters.k210.diagnostic import binary_digest, load_ram
from conformance.adapters.k210.launcher_probe import ACTIVE, files, restore, session, write_json
from conformance.runner.run import digest, read_json

import hkflash
from sky_glide_bench import command


def inventory(client):
    data = files(client)
    return {"count": len(data), "sha256": hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()}


def ready(phase: str, lines: list[str]) -> bool:
    def fields(key):
        row, = [line.split()[2:] for line in lines if line.startswith("Q13 " + key + " ")]
        return row
    state = int(fields("S")[2])
    ticket, _, _, held, _ = map(int, fields("V"))
    if phase == "running":
        return state == 2 and b"Q13live" in bytes.fromhex(fields("OUT")[1].removesuffix("."))
    if phase == "blocked":
        return b"Q03LIGHT queued" in bytes.fromhex(fields("OUT")[1].removesuffix("."))
    if phase == "held":
        return state not in ACTIVE and held and not int(fields("V")[1])
    return state not in ACTIVE and not ticket


def exercise(link, fixture, report):
    for phase, verb in fixture["events"]:
        step = {"phase": phase, "command": verb, "samples": []}
        report["steps"].append(step)
        until = time.monotonic() + 3.0
        while True:
            lines = command(link, "Q13 " + verb, "Q13 END " + verb)
            step["samples"].append([line for line in lines if line.startswith(("Q13 ", "Q03DISPATCH OBS "))])
            if verb != "STATE" or ready(phase, lines):
                break
            if time.monotonic() >= until:
                raise TimeoutError(f"{phase} did not reach the requested observation point")
            time.sleep(0.02)
        print(phase, next(x for x in lines if x.startswith("Q13 S ")), flush=True)


def collect(records: Path, bundle: Path, port: str, attempt: str) -> None:
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    identity = read_json(records / "image.json")
    board = identity["board"]
    fixture = read_json(probe.FIXTURE)
    build = read_json(records / "admission-build.json")
    image = Path(identity["image"])
    version = read_json(image.with_suffix(".attestation.json"))["firmware_version"]
    declared = read_json(bundle / "traces/k210-sky-glide-configuration.jsonl")["build"]["registry"]
    if (board != target["board"] or build["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(image) != target["image_sha256"] or build["image_sha256"] != target["image_sha256"]
            or binary_digest(Path(identity["elf"])) != build["release_elf_sha256"]
            or declared["elf_sha256"] != build["release_elf_sha256"]
            or binary_digest(records / probe.IMAGE) != build["diagnostic_sha256"]
            or any(digest(probe.HERE / f) != build["inputs"][f] for f in probe.INPUTS)
            or hashlib.sha256(probe.dispatch.SOURCE).hexdigest() != fixture["dispatch_script_sha256"]):
        raise ValueError("incorrect board, image, ELF, source, script or diagnostic")
    trace = bundle / "traces" / (fixture["id"] + ".jsonl")
    path = records / ("run-" + attempt + ".json")
    if path.exists() or trace.exists():
        raise FileExistsError("collect only into a fresh attempt")
    event = {"event": "admission_stop", "board": board, "build": build, "steps": [],
             "fixture_sha256": digest(probe.FIXTURE), "collector_sha256": digest(Path(__file__))}
    with session(port, board, version) as (client, event["before"]):
        if client.status().runtime_state in ACTIVE:
            raise RuntimeError("a program is active")
        event["files_before"] = inventory(client)
    print(board, "original inventory", event["files_before"], flush=True)
    try:
        load_ram(port, board, records / probe.IMAGE, records / ("ram-" + attempt + ".log"))
        with session(port, board, version + probe.SUFFIX) as (_, event["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            exercise(link, fixture, event)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, event["after"]):
                event["files_after"] = inventory(client)
                event["restored_state"] = client.status().runtime_state
            print(board, "restored inventory", event["files_after"], flush=True)
        finally:
            write_json(path, event)
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(event) + "\n")
    target["admission_stop"] = {**build, "collector_sha256": event["collector_sha256"]}
    manifest["fixtures_sha256"][probe.FIXTURE.stem] = digest(probe.FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    if event["files_after"] != event["files_before"]:
        raise RuntimeError("files changed during the diagnostic")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("port")
    parser.add_argument("attempt")
    args = parser.parse_args()
    collect(args.records, args.bundle, args.port, args.attempt)
