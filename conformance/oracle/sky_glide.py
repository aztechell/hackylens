"""Independent, closed-form expectations for the physical Sky Glide replay."""

from __future__ import annotations

import hashlib
import json
import re


class IncompleteSkyTrace(ValueError):
    """The source, device, diagnostic or recorded display stream is incomplete."""


def expected(case: dict, frame: int) -> tuple[int, int, int, str]:
    """One-based frame. Integrate each impulse analytically, not via game code."""
    step = 1 + (frame * case["steps_per_frame"] - 1) % case["cycle_steps"]
    elapsed = min(step, case["impact_step"])
    height = 112 * 256
    for start, end in zip(case["impulses"], case["impulses"][1:] + [case["impact_step"]]):
        n = max(0, min(elapsed, end) - start)
        # The downward speed caps at 1280 after the 28th uncapped step.
        k = min(n, 28)
        height += -1024 * k + 40 * k * (k + 1) + 1280 * (n - k)
    gate = 240 - 2 * elapsed + (132 if elapsed >= case["first_gate_wrap_step"] else 0)
    return (height // 256, max(0, gate), int(elapsed >= case["first_point_step"]),
            "crashed" if elapsed == case["impact_step"] else "playing")


def frames(case: dict, run: dict, board: str) -> list[str]:
    route = run["route"]
    n = case["frames"]
    width, height = case["dimensions"][board]
    end = re.fullmatch(r"Q03SKY END (\d+) (\d+) (\d+) (\d+) (\d+)", run["end"])
    if not end:
        raise IncompleteSkyTrace("missing LCD capture counters")
    if tuple(map(int, end.groups())) != (n, 0, 0, width, height):
        raise ValueError(f"{route}: missing, unfinished or failed LCD presentation: {run['end']}")
    if len(run["frames"]) != n:
        raise IncompleteSkyTrace(f"{route}: expected the full LCD stream, including warm-up")
    crcs = []
    for i, line in enumerate(run["frames"]):
        m = re.fullmatch(r"Q03F (\d+) (\d+) ([0-9a-f]{8}) (\d+) (\d+) ([0-9a-f]{4}) ([0-9a-f]{4})", line)
        if not m or int(m[1]) != i:
            raise IncompleteSkyTrace(f"{route}: malformed or out-of-order LCD record {i}")
        if int(m[2]) != (1 if route == "native" else 2):
            raise ValueError(f"{route}: wrong render path at frame {i + 1}")
        y, gate, score, phase = expected(case, i + 1)
        pixels = (y, gate, "112b" if score else "f7ff", "f9cb" if phase == "crashed" else "4fff")
        actual = int(m[4]), int(m[5]), m[6], m[7]
        if actual != pixels:
            raise ValueError(f"{route}: frame {i + 1} LCD pixels {actual} differ from {pixels}")
        crcs.append(m[3])
    # The replay input repeats every 256 simulation steps, including the score reset.
    period = case["cycle_steps"] // case["steps_per_frame"]
    if crcs[period:] != crcs[:-period] or len(set(crcs)) < 2:
        raise ValueError(f"{route}: the repeated flight did not restore the same observable scenes")
    return crcs


def check(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if len(events) != 1 or events[0]["event"] != "sky_glide_replay":
        raise IncompleteSkyTrace("one paired replay is required")
    event = events[0]
    board, proof = target["board"], target["sky_glide"]
    linked = target["dual_execution"]
    if (proof != event["proof"] or proof["fixture_sha256"] != fixture_sha
            or proof["image_sha256"] != target["image_sha256"] or proof["image_sha256"] != linked["image_sha256"]
            or proof["release_elf_sha256"] != linked["elf_sha256"]
            or event["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or not {case["workload"], "micropython"} <= set(linked["native_registry_ids"])
            or set(proof["native_sources"]) != set(case["native"])
            or event["readback_sha256"] != proof["uploaded_sha256"]
            or proof["diagnostic_sha256"] == proof["image_sha256"]
            or not proof["changes"]
            or any(not re.fullmatch("[0-9a-f]{64}", value) for value in [
                proof["diagnostic_sha256"], proof["prototype_sha256"], proof["uploaded_sha256"],
                proof["adapter_sha256"], proof["transfer_sha256"], *proof["native_sources"].values()])):
        raise IncompleteSkyTrace("the target, registry, changed diagnostic or source hashes differ")
    version = event["installed"]["firmware_version"]
    if (board not in case["dimensions"] or event["board"] != board
            or any(event[k]["board"] != board or event[k]["filesystem_state"] != 5
                   for k in ("installed", "hello", "restored"))
            or event["hello"]["firmware_version"] != version + "-q03-sky"
            or event["restored"]["firmware_version"] != version):
        raise IncompleteSkyTrace("wrong board, diagnostic or return to installed image")
    if event["userfs_restored"] is not True:
        raise ValueError("Sky Glide did not restore USERFS")
    if [r["route"] for r in event["runs"]] != case["routes"]:
        raise IncompleteSkyTrace("both execution orders must be recorded")
    for i, values in case["checks"].items():
        if list(expected(case, int(i))) != values:
            raise IncompleteSkyTrace("the reference trajectory disagrees with the fixture checkpoints")
    reference = None
    ids = set()
    for run in event["runs"]:
        if run["route"] == "native":
            if (run["launch"], run["armed"]) != ("HKAPP OK", "SG ARMED"):
                raise ValueError("native app did not launch and reset the replay")
        else:
            terminal = run["terminal"]
            if (run["run_id"] in ids or run["run_id"] <= 0 or terminal["run_id"] != run["run_id"]
                    or terminal["exit_reason"] != 1 or terminal["runtime_state"] != 4 or terminal["output_dropped"]):
                raise ValueError("the prototype did not complete a fresh replay")
            ids.add(run["run_id"])
        result = re.fullmatch(r"SG BURST (\d+) (\d+) 300", run["result"])
        if not result or int(result[2]) <= int(result[1]):
            raise ValueError("the measured 300-frame burst did not finish")
        stream = frames(case, run, board)
        if reference is not None and stream != reference:
            mismatch = next(i for i, (x, y) in enumerate(zip(reference, stream)) if x != y)
            raise ValueError(f"RGB565 contents differ at frame {mismatch + 1}")
        reference = stream


def check_portability(case: dict, events: list[dict], manifest: dict, fixture_sha: str) -> None:
    """Qualify the same K210 source on two boards, without claiming another platform."""
    if ([e["target"]["board"] for e in events] != sorted(case["dimensions"])
            or any(e["event"] != "sky_glide_board" for e in events)):
        raise IncompleteSkyTrace("both named K210 boards are required")
    local = manifest["target"]
    reference = None
    for e in events:
        target, raw = e["target"], e["trace_jsonl"]
        sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        if (e["revision"] != manifest["implementation_revision"] or sha != e["trace_sha256"]
                or target["environment"] != "physical-device"
                or target["firmware_source_diff_sha256"] != local["firmware_source_diff_sha256"]
                or (target["board"] == local["board"] and (
                    sha != manifest["traces_sha256"][case["id"]] or any(local[k] != v for k, v in target.items())))):
            raise IncompleteSkyTrace("portability record differs from the local target or loaded trace")
        check(case, [json.loads(row) for row in raw.splitlines()], target, fixture_sha)
        proof = target["sky_glide"]
        variant = (proof["native_sources"], proof["prototype_sha256"], proof["uploaded_sha256"],
                   proof["transfer_sha256"], proof["adapter_sha256"])
        if reference is not None and variant != reference:
            raise ValueError("Sky Glide source or instrumentation changed between boards")
        reference = variant
