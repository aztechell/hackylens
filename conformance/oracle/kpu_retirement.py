"""Check active DMA5 quiescence and preservation of a camera lease during KPU quarantine."""

from __future__ import annotations

import re


class IncompleteKpuTrace(ValueError):
    """The required hardware stimulus or provenance was not observed."""


RESET = re.compile(r"Q03RESET mask=([a-fA-F\d]+) fifo=([a-fA-F\d]+) status=([a-fA-F\d]+)")


def check(case: dict, events: list[dict], target: dict, fixture_sha: str, *,
          provenance_key: str = "kpu_retirement") -> None:
    if len(events) != 1 or events[0]["event"] != "kpu_retirement":
        raise IncompleteKpuTrace("expected one KPU retirement observation")
    event = events[0]
    hello = event["hello"]
    provenance = target[provenance_key]
    if (any(event[key] != target[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or event["fixture_sha256"] != fixture_sha or hello["board"] != target["board"]
            or hello["firmware_version"] != provenance["firmware_version"]
            or any(event[key] != value for key, value in provenance.items() if key != "firmware_version")):
        raise IncompleteKpuTrace("the KPU observation does not identify the exact target and probe")
    if event["userfs_restored"] is not True:
        raise ValueError("USERFS changed during the KPU trial")
    lines = event["lines"]
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        raise IncompleteKpuTrace("the raw serial observations are missing or malformed")
    results = case["results"]
    if "Q03DMA arm-active" not in lines:
        if any(line.endswith(f"object20/model.kmodel storage={results['no_sd']}") for line in lines):
            raise IncompleteKpuTrace("the board could not access the SD model package")
        raise IncompleteKpuTrace("DMA5 was never observed active under the fault stimulus")
    checks = [line for line in lines if line.startswith(("Q03RESET", "Q03CLOCK"))]
    if len(checks) != 1:
        raise ValueError("expected one hardware retirement observation after active DMA5")
    retirement = checks[0]
    policy = provenance.get("reset_policy")
    if event.get("reset_policy") != policy or policy not in (None, "clock-gate"):
        raise IncompleteKpuTrace("unknown or mismatched KPU reset policy")
    if policy == "clock-gate":
        if retirement != "Q03CLOCK ai=0":
            raise ValueError("SYSCTL did not confirm that the AI clock was stopped")
    else:
        match = RESET.fullmatch(retirement)
        if not match:
            raise ValueError("expected a reset register readback for the pulse diagnostic")
        mask, fifo, status = (int(value, 16) for value in match.groups())
        expected_mask = case["interrupt_mask"]
        if mask & expected_mask == expected_mask and fifo & 0xFF == case["fifo_threshold"] and not status & expected_mask:
            raise IncompleteKpuTrace("hardware accepted reset, so reset rejection and quarantine were not exercised")
    sequence = (
        "Q03CAM model_open 0", "Q03CAM detect_begin 0", f"Q03CAM detect_release_busy {results['busy']}",
        "Q03DMA arm-active", f"Q03CAM detect_timeout {results['deadline_exceeded']}",
        f"Q03CAM model_reopen_busy {results['busy']}", "Q03DMA stop-active", "Q03DMA quiesced-before-retirement",
        retirement, "Q03QUARANTINE model=1 slot_busy=1", f"Q03CAM model_reopen {results['io']}",
        "Q03CAM quarantine_camera_probe 0", "Q03CAM quarantine_frame_release 0",
    )
    if [line for line in lines if line.startswith(("Q03DMA ", "Q03QUARANTINE "))] != [
            item for item in sequence if item.startswith(("Q03DMA ", "Q03QUARANTINE "))]:
        raise ValueError("inconsistent DMA5 or quarantine observations")
    previous = -1
    for expected in sequence:
        try:
            previous = lines.index(expected, previous + 1)
        except ValueError:
            raise ValueError(f"missing or out-of-order KPU retirement observation: {expected}") from None


def check_userfs(case: dict, events: list[dict], target: dict, fixture_sha: str,
                 retirement_case: dict, retirement_sha: str) -> None:
    check(retirement_case, events, target, fixture_sha, provenance_key="kpu_retirement_userfs")
    event = events[0]
    if (event["retirement_fixture_sha256"] != retirement_sha
            or any(event[key] != case[key] for key in ("board", "model_bytes", "model_sha256"))):
        raise IncompleteKpuTrace("the USERFS package does not match the model fixture")
    lines = event["lines"]
    reads = [index for index, line in enumerate(lines) if line == f"Q03MODELUSERFS {case['model_bytes']}"]
    rejected = f"Q03CAM model_incompatible {case['manifest_incompatible']}"
    if (len(reads) != 2 or rejected not in lines
            or not reads[0] < lines.index(rejected) < reads[1] < lines.index("Q03CAM model_open 0")):
        raise ValueError("both Camera model loads must read the named USERFS fixture before their outcomes")
