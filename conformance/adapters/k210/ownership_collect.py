"""Observe live borrows through independent app activity, without flashing firmware."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import secrets
import time

from conformance.adapters.k210 import ownership_build as build
from conformance.adapters.k210.admission_collect import inventory
from conformance.adapters.k210.diagnostic import binary_digest, load_ram
from conformance.adapters.k210.launcher_probe import ACTIVE, open_device, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe, output
from conformance.runner.run import digest, read_json
import hkflash
from sky_glide_bench import command


def request(link, verb):
    return command(link, verb, verb + r"(?: -?\d+)+")[-1]


def native(link, trial, mode):
    trial["arm"] = command(link, "Q10ARM" + str(mode), "Q10ARM OK")[-1]
    trial["launch"] = command(link, "HKAPP buttons", "HKAPP (OK|ERROR)")[-1]


def finished(link):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        state = request(link, "Q10NATIVE")
        if state.split()[2] == "2":
            return state
        time.sleep(0.04)
    return state


def test_lights(link):
    lines = command(link, "Q10LIGHT", r"Q10LIGHT(?: -?\d+){9}")
    return [line for line in lines if line.startswith(("Q03PWMSNAP ", "Q10LIGHT "))]


def trial(link, board, version, name, case, phase, report):
    source = case["scripts"][phase].encode("ascii")
    limit = case["limits_ms"].get(phase, case["audio_trial_ms"])
    client, _ = open_device(link, board, version)
    try:
        client.upload(name, source)
        report["uploaded"] = sha256(client.read_file(name)).hexdigest()
        run = client.run(name, time_limit_ms=limit)
        report.update(run_id=run, limit_ms=limit)
        if phase == "hold":
            running = observe(client, lambda s: s.run_id == run and "Q10 HELD" in output(client, run))
            report.update(active=asdict(running), started=output(client, run).splitlines())
            client.close()
            report["diagnostic"] = test_lights(link)
            report["camera_conflict"] = request(link, "Q10CAM")
            native(link, report, 4)
            report["joint"] = finished(link)
            report["close"] = command(link, "HKMENU", r"\[SHELL\] screen MENU .*")[-1]
            print(board, "native mixed claim", report["joint"], flush=True)
            report["live"] = request(link, "Q10CHECK")
            client, _ = open_device(link, board, version)
            report["before_stop"] = asdict(client.status())
            client.stop()
        terminal = observe(client, lambda s: s.run_id == run and s.runtime_state not in ACTIVE, timeout=9)
        client.poll(0.15)
        report.update(terminal=asdict(terminal), output=output(client, run).splitlines())
        client.delete(name)
    finally:
        client.close()
    print(board, phase, run, terminal.runtime_state, terminal.exit_reason, flush=True)


def exercise(link, board, version, name, case, event):
    event["take"] = [s for s in command(link, "Q10TAKE", r"Q10AUX \d+") if s.startswith(("Q10TAKE ", "Q10AUX "))]
    checks = event["checks"] = {}
    checks["before"] = request(link, "Q10CHECK")
    owner = event["native_light"] = {}
    native(link, owner, 1)
    owner["result"] = finished(link)
    owner["diagnostic"] = test_lights(link)
    owner["camera_conflict"] = request(link, "Q10CAM")
    checks["native_live"] = request(link, "Q10CHECK")
    owner["close"] = command(link, "HKMENU", r"\[SHELL\] screen MENU .*")[-1]
    owner["retry"] = request(link, "Q10RETRY")
    owner["camera_retry"] = request(link, "Q10CAM")
    print(board, "camera Lights", owner["camera_conflict"], owner["camera_retry"], flush=True)
    checks["native_stop"] = request(link, "Q10CHECK")
    runs = event["script"] = {}
    for phase in ("hold", "fault", "expire"):
        runs[phase] = {}
        trial(link, board, version, name, case, phase, runs[phase])
        runs[phase]["retry"] = request(link, "Q10RETRY")
        runs[phase]["camera_retry"] = request(link, "Q10CAM")
        checks[phase] = request(link, "Q10CHECK")
    event["next"] = [s for s in command(link, "Q10NEXT", r"Q10NEXT(?: \d+){4}")
                     if s.startswith(("Q10TAKE ", "Q10NEXT "))]
    checks["new_owner"] = request(link, "Q10CHECK")
    if case["boards"][board]["audio"]:
        runs["warm"] = {}
        trial(link, board, version, name, case, "warm", runs["warm"])
        for mode, phase in ((2, "native_first"), (3, "script_first")):
            current = runs[phase] = {}
            native(link, current, mode)
            trial(link, board, version, name, case, phase, current)
            current["native"] = finished(link)
            current["audio"] = request(link, "Q10AUDIO")
            print(current["native"], current["audio"], flush=True)
            checks[phase] = request(link, "Q10CHECK")
    event["free"] = request(link, "Q10FREE")


def collect(records: Path, port: str, attempt: str) -> None:
    if not attempt.isalnum():
        raise ValueError("use a fresh alphanumeric attempt name")
    path = records / ("ownership-" + attempt + ".json")
    if path.exists():
        raise FileExistsError(path)
    case = read_json(build.FIXTURE)
    identity = read_json(records / "image.json")
    board = identity["board"]
    proof = read_json(records / build.BUILD)
    image = Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    version = attestation["firmware_version"]
    if (board != proof["board"] or attestation["board_id"] != board
            or not proof["image_sha256"] == identity["image_sha256"] == binary_digest(image) == attestation["image"]["sha256"]
            or proof["release_elf_sha256"] != binary_digest(Path(identity["elf"]))
            or proof["diagnostic_sha256"] != binary_digest(records / build.IMAGE)
            or proof["fixture_sha256"] != digest(build.FIXTURE)
            or proof["inputs"] != {f: digest(build.HERE / f) for f in build.INPUTS}):
        raise ValueError("wrong target or diagnostic inputs")
    name = f"q10_{secrets.token_hex(4)}.py"
    event = {"event": "resource_ownership", "build": proof, "collector_sha256": digest(Path(__file__))}
    with session(port, board, version) as (client, event["before"]):
        if client.status().runtime_state in ACTIVE or any(e.name == name for e in client.list_files()):
            raise RuntimeError("device occupied")
        event["original"] = inventory(client)
    if event["original"] != read_json(records / "after.json")["files"]:
        raise RuntimeError("USERFS differs from the preceding qualification")
    print(board, "inventory", event["original"], flush=True)
    try:
        load_ram(port, board, records / build.IMAGE, records / ("ownership-" + attempt + ".log"))
        with session(port, board, version + build.SUFFIX) as (_, event["diagnostic"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            exercise(link, board, version + build.SUFFIX, name, case, event)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, event["after"]):
                if any(e.name == name for e in client.list_files()):
                    client.delete(name)
                event["final"] = inventory(client)
                event["idle"] = client.status().runtime_state
        finally:
            write_json(path, event)
    if event["final"] != event["original"] or event["idle"] != 0:
        raise RuntimeError("unexpected final files or startup state")
    print(board, "restored", event["final"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("port")
    parser.add_argument("attempt")
    args = parser.parse_args()
    collect(args.records, args.port, args.attempt)
