"""Score production Camera access from two execution routes and an edited script."""

from __future__ import annotations

import hashlib
import re


class IncompleteDualExecutionTrace(ValueError):
    """A route or its exact build identity is missing."""


def check_native(event: dict, dimensions: list[int], label: str) -> None:
    if event["launch"] != "HKAPP OK" or event["stopped"] != "HKCOLORINFO active=0":
        raise ValueError(f"{label}: native Camera application did not launch and stop")
    samples = event["samples"]
    if len(samples) != 2:
        raise IncompleteDualExecutionTrace(f"{label}: two native frame samples are required")
    first, last = samples
    if (not 0 < first["displayed"] < last["displayed"]
            or not 0 < (last["sequence"] - first["sequence"]) % (2**32) < 2**31
            or any(sample["dimensions"] != dimensions for sample in samples)):
        raise ValueError(f"{label}: native Camera displayed incorrect or non-advancing frames")


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if [item["event"] for item in events] != ["dual_execution_context", "camera_script_run", "camera_script_run",
                                              "camera_native_run", "dual_execution_restored"]:
        raise IncompleteDualExecutionTrace("the original program, edited program, native app and restoration are required")
    context, first, edit, native, restored = events
    build = target["dual_execution"]
    hello = context["hello"]
    board = target["board"]
    if (context["board"] != board or hello["board"] != board or hello["filesystem_state"] != 5
            or context["fixture_sha256"] != fixture_sha or build["image_sha256"] != target["image_sha256"]
            or any(context.get(key) != value for key, value in build.items())):
        raise IncompleteDualExecutionTrace("the observations do not identify the installed K210 image and declared fixture")
    if hello["protocol_version"] != fixture["hmpy_version"] or not hello["capabilities"] & fixture["hmpy_camera_bit"]:
        raise ValueError("the installed image does not advertise the documented HMPY Camera binding")
    if (build["app_sdk_version"] != fixture["app_sdk_version"]
            or not set(fixture["native_symbols"] + fixture["script_symbols"]) <= set(build["symbols"])
            or not {fixture["native_app"], "micropython"} <= set(build["native_registry_ids"])):
        raise ValueError("the exact linked build lacks the documented native SDK or interpreter entry points")

    independent = build["native_only_camera"]
    if (independent["board"] != board or independent["full_image_sha256"] != target["image_sha256"]
            or independent["native_image_sha256"] != build["native_only_sha256"]
            or build["native_only_sha256"] == target["image_sha256"]):
        raise IncompleteDualExecutionTrace("the native-only control is missing or comes from a different target")
    groups = build["native_only_symbols"]
    if groups != {"micropython-core": [], "runtime": [], "protocol": [], "storage": []}:
        raise ValueError("the native-only control retained an interpreter component")
    dimensions = fixture["dimensions"][board]
    check_native(independent, dimensions, "native-only image")
    if independent["userfs_restored"] is not True:
        raise ValueError("running the native-only image changed USERFS")

    if native["app"] != fixture["native_app"]:
        raise IncompleteDualExecutionTrace("the documented native Camera application was not launched")
    check_native(native, dimensions, "installed full image")
    if first["script"] != edit["script"] or not 0 < first["run_id"] < edit["run_id"]:
        raise IncompleteDualExecutionTrace("the same program was not observed before and after editing")
    for route, side in zip((first, edit), fixture["roi_sides"], strict=True):
        script = fixture["source_template"].replace("@SIDE@", str(side)).encode("ascii")
        if route["roi_side"] != side or route["source_sha256"] != hashlib.sha256(script).hexdigest():
            raise IncompleteDualExecutionTrace("the uploaded and edited sources do not match the prescribed programs")
        status = route["status"]
        if (status["run_id"], status["runtime_state"], status["exit_reason"], status["source_bytes"]) != (
            route["run_id"], 4, 1, len(script),
        ):
            raise ValueError(f"the Camera program with a {side}×{side} ROI did not complete")
        matches = [line for line in route["stdout"].splitlines() if re.fullmatch(r"PPA CAMERA(?: \d+){12}", line)]
        if len(matches) != 1:
            raise IncompleteDualExecutionTrace("expected one Camera and MicroPython version observation per program")
        measured_side, width, height, seq, x, y, w, h, pixels, *mp = map(int, matches[0].split()[2:])
        if ([width, height] != dimensions or seq <= 0 or measured_side != side
                or (x, y, w, h, pixels) != (0, 0, side, side, side * side)):
            raise ValueError(f"the Camera program did not observe the expected {side}×{side} color region")
        if mp != fixture["micropython_version"]:
            raise ValueError("the running interpreter version differs from the documented build")

    if (restored["hello"]["board"] != board or restored["hello"]["firmware_version"] != hello["firmware_version"]
            or restored["userfs_restored"] is not True):
        raise ValueError("the installed image or original USERFS contents were not restored")
    original_status, final_status = context["status"], restored["status"]
    active = {1, 2, 3}
    if ((original_status["runtime_state"] in active) != (final_status["runtime_state"] in active)
            or original_status["runtime_state"] in active and original_status["source_bytes"] != final_status["source_bytes"]):
        raise ValueError("normal autostart behavior was not restored")
