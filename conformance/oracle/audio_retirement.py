"""Check the native and MicroPython deadlines at Cube's physical DMA3 stop."""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path

from conformance.runner.run import read_json


class IncompleteAudioTrace(ValueError):
    """The Audio trace cannot identify its physical target and stimulus."""


def check(event: dict, identity: dict, *, maximum_dma_stop_us: int = 3000) -> dict:
    if (event["board"] != "sipeed-maix-cube" or event["hello"]["board"] != event["board"]
            or any(event[key] != identity[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or not event["hello"]["firmware_version"].endswith("-q03-audio-retirement")):
        raise IncompleteAudioTrace("the DMA3 trace does not identify the claimed Cube image")
    if event["userfs_restored"] is not True:
        raise ValueError("USERFS changed during the Audio retirement trial")

    script = event["script"]
    for phase, expected_state, reason in (("warm", 4, 1), ("stop", 0, 2), ("expiry", 0, 3), ("retry", 4, 1)):
        trial = script[phase]
        terminal = trial["terminal"]
        if (trial["source_sha256"] != trial["uploaded_sha256"] or terminal["run_id"] != trial["run_id"]
                or terminal["runtime_state"] != expected_state or terminal["exit_reason"] != reason
                or terminal["output_dropped"] or "Q03AUDIO BEGIN" not in trial["stdout"]
                or ("Q03AUDIO COMPLETE" in trial["stdout"]) != (reason == 1)):
            raise ValueError(f"{phase}: incorrect script stimulus, terminal outcome or reported audio completion")

    native = event["native"]
    prefix, state, native_deadline = native["stop"].split()
    if prefix != "Q03AUDIONATIVE" or int(state) != 3:
        raise ValueError("the native callback did not request close while DMA3 was active")
    stop_deadline = script["stop"]["terminal"]["deadline_us"]
    stop = script["stop"]
    if (stop["before_stop"]["run_id"] != stop["run_id"] or stop["stop_status"]["run_id"] != stop["run_id"]
            or stop["before_stop"]["deadline_us"] != stop_deadline or stop["stop_status"]["deadline_us"] != stop_deadline):
        raise ValueError("the STOP acknowledgement changed the original script deadline")
    observations = {}
    for phase, reading, expected_deadline, expected_count in (
            ("native", native["dma"], int(native_deadline), 1),
            ("stop", stop["dma"], stop_deadline, 2),
            ("expiry", script["expiry"]["dma"], script["expiry"]["terminal"]["deadline_us"], 3)):
        prefix, *fields = reading.split()
        count, deadline, before, after, result, idle = map(int, fields)
        expected_result = -11 if phase == "expiry" else 0
        if (prefix != "Q03AUDIODMA" or count != expected_count or (result, idle) != (expected_result, 1)
                or not 0 < before <= after <= before + maximum_dma_stop_us):
            raise ValueError(f"{phase}: DMA3 did not retire synchronously from an active transfer")
        if deadline != expected_deadline or not deadline:
            raise ValueError(f"{phase}: DMA3 retirement used {deadline} instead of the original deadline {expected_deadline}")
        if (before >= deadline) != (phase == "expiry"):
            raise ValueError(f"{phase}: cancellation occurred on the wrong side of the original deadline")
        observations[phase] = {"deadline_us": deadline, "stop_started_us": before, "idle_observed_us": after}
    if not script["warm"]["dma"].startswith("Q03AUDIODMA 0 ") or script["retry"]["dma"] != script["expiry"]["dma"]:
        raise ValueError("ordinary playback unexpectedly retired a still-active DMA3 transfer")
    return observations


def check_trace(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if len(events) != 1 or events[0]["event"] != "audio_retirement":
        raise IncompleteAudioTrace("expected one physical Audio retirement trial")
    event = events[0]
    provenance = target["audio_retirement"]
    if (event["board"] != case["board"] or event["fixture_sha256"] != fixture_sha
            or event["hello"]["firmware_version"] != provenance["firmware_version"]
            or any(event[key] != value for key, value in provenance.items() if key != "firmware_version")):
        raise IncompleteAudioTrace("Audio trial does not match the physical diagnostic and fixture")
    check(event, target, maximum_dma_stop_us=case["maximum_dma_stop_us"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    args = parser.parse_args()
    record = read_json(args.records / "audio-retirement-hardware.json")
    try:
        identity = read_json(args.records / "image.json")
        build = read_json(args.records / "audio-retirement-build.json")
        images = ((Path(identity["image"]), identity["image_sha256"]),
                  (Path(identity["elf"]), build["release_elf_sha256"]),
                  (args.records / "audio-retirement.bin", build["diagnostic_sha256"]))
        if (any(record[key] != value for key, value in build.items())
                or any(sha256(path.read_bytes()).hexdigest() != expected for path, expected in images)):
            raise ValueError("the trace, candidate and diagnostic fingerprints differ")
        result = check(record, identity)
    except (KeyError, ValueError) as error:
        parser.exit(1, f"Audio retirement: {error}\n")
    for phase, reading in result.items():
        print(f"PASS {phase}: DMA3 idle in {reading['idle_observed_us'] - reading['stop_started_us']} us")


if __name__ == "__main__":
    main()
