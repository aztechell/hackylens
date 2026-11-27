"""Capture paired runs with controlled contention for the K210 Lights mailbox."""

from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import random
import re
from statistics import median
import subprocess
import time

from hmpy_client import open_serial_transport
from lights_ablation import collect_script, installed_fixture, text_command
from repeat_cube_wdt1 import reset_normal, session, snapshot
from uart_logger_fixture import load_cube


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "conformance/benchmarks/lights_pressure_fixture.py"
BOARD = "sipeed-maix-cube"
REQUESTS = 32
PROBES = {"control": 0, "full": 8}
ROW = re.compile(r"HKLP R " + " ".join([r"(\d+)"] * 10))
HEADER = re.compile(r"HKLP TRACE (\d+) (\d+)")
ARM = re.compile(r"HKLP ARMED (\d+) (\d+)")
SCRIPT = re.compile(r"HKLP SCRIPT (\d+) (\d+)")


def parse_round(record: dict) -> dict:
    mode = record["mode"]
    if mode not in PROBES or record["run"] < 1:
        raise ValueError("invalid trial identity")
    probes = PROBES[mode]
    if record["arm"] != f"HKLP ARMED {REQUESTS} {probes}":
        raise ValueError("firmware armed unexpected instrumentation parameters")
    script_lines = record["script"]
    script = SCRIPT.fullmatch(script_lines[0]) if len(script_lines) == 1 else None
    if not script or int(script[1]) != REQUESTS or int(script[2]) <= 0 or record["script_run_id"] <= 0:
        raise ValueError("missing or incomplete script batch")
    lines = record["dispatcher"]
    if len(lines) != REQUESTS + 2 or lines[0] != f"HKLP TRACE {REQUESTS} 0" or lines[-1] != "HKLP END":
        raise ValueError("incomplete dispatcher trace or dropped records")

    rejection = []
    dispatch = []
    for index, line in enumerate(lines[1:-1], start=1):
        if not (match := ROW.fullmatch(line)):
            raise ValueError(f"invalid dispatcher row: {line}")
        run_id, ticket, complete_before, level, competitor, busy, unchanged, result, rejected_us, served_us = (
            map(int, match.groups())
        )
        expected_level = 10 if index & 1 else 0
        if (run_id != record["script_run_id"] or ticket != index or complete_before != index - 1
                or level != expected_level or competitor != 10 - level
                or busy != probes or unchanged != 1 or result != 0):
            raise ValueError(f"queued request or rejection did not match the probe: {line}")
        if (probes == 0 and rejected_us != 0) or served_us <= 0:
            raise ValueError(f"invalid timing observation: {line}")
        rejection.append(rejected_us)
        dispatch.append(served_us)
    return {
        "script_us_per_request": int(script[2]) / REQUESTS,
        "dispatch_median_us": median(dispatch),
        "rejection_us_per_call": sum(rejection) / (REQUESTS * probes) if probes else None,
    }


def stats(values: list[float]) -> dict:
    middle = median(values)
    return {"median": middle, "mad": median(abs(item - middle) for item in values),
            "min": min(values), "max": max(values)}


def summarize(trials: Path) -> dict:
    rounds = defaultdict(dict)
    run_ids = set()
    for line in trials.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        group = rounds[row["run"]]
        name = row["mode"]
        if name in group or row["script_run_id"] in run_ids:
            raise ValueError("repeated trial or script run identity")
        group[name] = parse_round(row)
        run_ids.add(row["script_run_id"])
    if not rounds or any(group.keys() != PROBES.keys() for group in rounds.values()):
        raise ValueError("expected both control and full observations for each trial")

    summary = {"paired_rounds": len(rounds), "requests_per_run": REQUESTS,
               "completed_original_requests": len(rounds) * 2 * REQUESTS,
               "busy_second_calls": len(rounds) * REQUESTS * PROBES["full"],
               "max_observed_pending_requests": 1, "modes": {}}
    for name in PROBES:
        observations = [group[name] for group in rounds.values()]
        summary["modes"][name] = {
            key: stats([observation[key] for observation in observations])
            for key in observations[0] if observations[0][key] is not None
        }
    summary["paired_script_delta_us_per_request"] = stats([
        group["full"]["script_us_per_request"] - group["control"]["script_us_per_request"]
        for group in rounds.values()
    ])
    return summary


def read_dispatcher(link) -> list[str]:
    header, _ = text_command(link, "HKLP READ", HEADER)
    lines = [header]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        line = link.readline().decode("ascii", "replace").strip()
        if line.startswith("HKLP R "):
            lines.append(line)
        elif line == "HKLP END":
            return [*lines, line]
    raise TimeoutError("dispatcher trace did not terminate")


def digest(file: Path, *, text: bool = False) -> str:
    data = file.read_bytes()
    return hashlib.sha256(data.replace(b"\r\n", b"\n") if text else data).hexdigest()


def record(args) -> None:
    import serial

    if args.rounds < 5:
        raise ValueError("use at least five independent paired trials")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    source = SOURCE.read_bytes().replace(b"\r\n", b"\n")
    script_hash = hashlib.sha256(source).hexdigest()
    name = f"lp_{script_hash[:12]}.py"
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip() + "-lightsablation"
    source_inputs = (
        "firmware/src/adapters/micropython/micropython_capability_bridge.c",
        "firmware/src/adapters/micropython/micropython_capability_pressure.h",
        "firmware/src/controllers/debug_controller.c",
        "firmware/src/diagnostics/lights_pressure.c",
        "firmware/src/diagnostics/lights_pressure.h",
    )
    manifest = {
        "board": BOARD, "loading": "K210 BootROM SRAM image", "diagnostic_version": version,
        "diagnostic_image_sha256": digest(args.image), "firmware_base_revision": revision,
        "pressure_source_sha256": {name: digest(ROOT / name, text=True) for name in source_inputs},
        "script_sha256": script_hash, "collector_sha256": digest(Path(__file__), text=True),
        "seed": args.seed, "rounds": args.rounds, "requests_per_script": REQUESTS, "probes_per_request": PROBES,
    }
    args.output.mkdir(parents=True)
    with session(args.port) as client:
        original_version = client.hello().firmware_version
        before = snapshot(client, original_version)
        if before["status"]["runtime_state"] in {1, 2, 3}:
            raise RuntimeError("expected an idle Cube before running the diagnostic image")
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                                encoding="utf-8", newline="\n")

    order = random.Random(args.seed)
    trace = args.output / "trials.jsonl"
    try:
        load_cube(args.port, args.image)
        with open_serial_transport(serial, args.port, 115200, timeout=0.08, write_timeout=3) as link, \
                installed_fixture(link, BOARD, version, name, source), \
                trace.open("x", encoding="utf-8", newline="\n") as stream:
            for number in range(1, args.rounds + 1):
                modes = list(PROBES)
                order.shuffle(modes)
                for mode in modes:
                    armed, _ = text_command(link, f"HKLP ARM {mode.upper()}", ARM)
                    script_lines, run_id = collect_script(link, name)
                    row = {"run": number, "mode": mode, "arm": armed, "script": script_lines,
                           "script_run_id": run_id, "dispatcher": read_dispatcher(link)}
                    stream.write(json.dumps(row) + "\n")
                    stream.flush()
                    parse_round(row)
    finally:
        reset_normal(args.port)
        with session(args.port) as client:
            after = snapshot(client, original_version)
        if before["files"] != after["files"] or before["hello"]["boot_flags"] != after["hello"]["boot_flags"]:
            raise RuntimeError("files, startup selection or boot cause differed after original firmware resumed")
        restored = {"firmware_version": original_version, "files_verified": len(before["files"]),
                    "same_file_digests_and_startup": True}
        (args.output / "restoration.json").write_text(json.dumps(restored, indent=2) + "\n",
                                                       encoding="utf-8", newline="\n")
    summary = summarize(trace)
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n",
                                              encoding="utf-8", newline="\n")
    print(f"{summary['completed_original_requests']} requests completed, "
          f"{summary['busy_second_calls']} excess calls rejected as busy.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True)
    capture = modes.add_parser("record")
    capture.add_argument("--port", required=True)
    capture.add_argument("--image", type=Path, required=True)
    capture.add_argument("--output", type=Path, required=True)
    capture.add_argument("--rounds", type=int, default=12)
    capture.add_argument("--seed", type=int, default=417)
    capture.set_defaults(action=record)
    replay = modes.add_parser("summarize")
    replay.add_argument("trials", type=Path)
    replay.set_defaults(action=lambda args: print(json.dumps(summarize(args.trials), indent=2)))
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
