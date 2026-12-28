"""Verify shared camera authority and native startup cleanup from serial observations."""

from __future__ import annotations

import re
import zlib


class IncompleteCameraTrace(ValueError):
    """The required physical observations or their provenance are missing."""


OWNER = re.compile(r"Q03OWNER ([01]) (\d+) (\d+) (\d+) (\d+) ([a-fA-F\d]{8}) ([01])")


def trial(events: list[dict], target: dict, fixture_sha: str) -> dict:
    if len(events) != 1 or events[0]["event"] != "camera_authority":
        raise IncompleteCameraTrace("expected one Camera authority trial")
    event = events[0]
    hello = event["hello"]
    provenance = target["camera_authority"]
    if (any(event[key] != target[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or event["fixture_sha256"] != fixture_sha or hello["board"] != target["board"]
            or hello["firmware_version"] != provenance["firmware_version"]
            or any(event[key] != value for key, value in provenance.items() if key != "firmware_version")):
        raise IncompleteCameraTrace("the Camera trial does not identify the exact target and probe")
    if event["userfs_restored"] is not True:
        raise ValueError("USERFS was not restored after the Camera trial")
    return event


def owner(event: dict, phase: str) -> tuple[int, ...]:
    samples = [obs["line"] for obs in event["observations"] if obs["phase"] == phase and "line" in obs]
    if len(samples) != 1 or (match := OWNER.fullmatch(samples[0])) is None:
        raise IncompleteCameraTrace(f"missing Camera owner observation for {phase}")
    return tuple(int(value, 16 if i == 5 else 10) for i, value in enumerate(match.groups()))


def assert_held(sample: tuple[int, ...], expected_dims: tuple[int, int]) -> None:
    owned, lease, sequence, width, height, crc, control = sample
    if (owned != 1 or not lease or not sequence or (width, height) != expected_dims or control != 0
            or crc == zlib.crc32(bytes(width * height * 2))):
        raise ValueError("held Camera sample lacks a live lease and test image, or allows conflicting control")


def assert_released(event: dict, phase: str) -> None:
    observed = owner(event, phase)
    if observed[:2] != (0, 0) or observed[6] != 1:
        raise ValueError(f"Camera did not return to an unowned controllable state after {phase}")


def verify_diagnostics(case: dict, event: dict, phase: str) -> None:
    observations = [obs for obs in event["observations"] if obs["phase"] == phase and "command" in obs]
    if any(not obs["lines"] or not obs["lines"][-1].endswith("ERR BUSY") for obs in observations):
        raise ValueError(f"a diagnostic changed the Camera while it was occupied in {phase}")
    if [obs["command"] for obs in observations] != case["diagnostics"]:
        raise IncompleteCameraTrace(f"missing diagnostic outcomes for {phase}")


def verify_preview(event: dict, key: str, dimensions: list[int]) -> None:
    preview = event[key]
    if (preview["dimensions"] != dimensions or preview["pixels"] != dimensions[0] * dimensions[1]
            or not re.fullmatch(r"[0-9a-f]{64}", preview["sha256"])):
        raise ValueError(f"wrong layout for {key}")


def check_authority(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    event = trial(events, target, fixture_sha)
    first = owner(event, "native held before")
    second = owner(event, "script held before")
    for held in (first, second):
        assert_held(held, (320, 240))
    if " colorbar=1 " not in event["colorbar"]:
        raise IncompleteCameraTrace("the diagnostic did not capture the sensor's colorbar")
    for phase in ("native held", "script held", "script claim only"):
        verify_diagnostics(case, event, phase)
    for phase, original in (("native held after", first), ("script held after preview", second),
                            ("script held after", second)):
        if owner(event, phase) != original:
            raise ValueError(f"the Camera lease or the held frame changed during {phase}")
    if owner(event, "script claim only")[:2] != (1, 0):
        raise ValueError("dropping a frame also dropped the script's Camera claim")
    if "Q03TRY rejected binding busy" not in event["native_conflict_script"]:
        raise ValueError("script did not report BUSY while the native app owned Camera")
    native = event["script_conflict_native"]
    if native[-1:] != ["HKAPP ERROR"] or not any(line.endswith(f"result={case['busy']}") for line in native):
        raise ValueError("native app did not report BUSY while the script owned Camera")
    dimensions = case["preview_dimensions"][target["board"]]
    for key in ("native_compatible_preview", "script_compatible_preview"):
        verify_preview(event, key, dimensions)
    if event["compatible_open"][-1:] != ["HKAPP OK"]:
        raise ValueError("the compatible native app could not open alongside the script Camera")
    script = event["script_after_conflict"]
    if (not any(line.startswith("Q03HOLD read ") for line in script) or "Q03HOLD complete" not in script
            or not any(re.fullmatch(r"Q03TRY frame [1-9]\d* \d+ \d+ [1-9]\d*", line)
                       for line in event["script_retry"])):
        raise ValueError("the script could not use Camera after contention and release")
    for phase in ("native released", "script retry released", "script released"):
        assert_released(event, phase)
    if not event["diagnostic_after_release"][-1].endswith("ok=1"):
        raise ValueError("camera diagnostics still failed after lease release")
    last = owner(event, "native retry")
    assert_held(last, (320, 240))
    if last[1] in (first[1], second[1]):
        raise ValueError("native retry reused an old lease")


def check_partial_start(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    event = trial(events, target, fixture_sha)
    lines = event["partial_start"]
    acquired = "Q03PARTIAL camera acquired"
    stopped = "Q03PARTIAL stop leaving camera for runtime cleanup"
    if acquired not in lines:
        raise IncompleteCameraTrace("startup did not reach the injected failure after acquiring Camera")
    if (lines.count(acquired) != 1 or lines.count(stopped) != 1 or lines.index(stopped) <= lines.index(acquired)
            or lines[-1:] != ["HKAPP ERROR"]
            or not any(line.endswith(f"result={case['startup_error']}") for line in lines)):
        raise ValueError("failed startup did not stop once and preserve its initial error")
    assert_released(event, "failed startup released")
    assert_held(owner(event, "native retry"), (320, 240))
