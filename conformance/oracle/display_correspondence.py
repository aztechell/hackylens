"""Score native and MicroPython RGB565 effects and the overlay exception boundary."""

from __future__ import annotations

import re
import struct
import zlib


class IncompleteDisplayTrace(ValueError):
    """The display trace cannot establish the target, stimulus or presentation phase."""


def trial(events: list[dict], target: dict, fixture_sha: str) -> tuple[dict, dict]:
    if len(events) != 1 or events[0]["event"] != "display_correspondence":
        raise IncompleteDisplayTrace("expected one paired Display trial")
    event = events[0]
    provenance = target["display_correspondence"]
    hello = event["hello"]
    if ("transfer_sha256" not in provenance
            or any(event[key] != target[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or event["fixture_sha256"] != fixture_sha or hello["board"] != target["board"]
            or hello["firmware_version"] != provenance["firmware_version"]
            or any(event[key] != value for key, value in provenance.items() if key != "firmware_version")
            or event["script"]["source_sha256"] != event["script_sha256"]):
        raise IncompleteDisplayTrace("Display trial does not identify the exact target, scene and script")
    if event["userfs_restored"] is not True:
        raise ValueError("USERFS changed during the Display trial")
    return event["native"], event["script"]


def anchored(coordinate: int, limit: int) -> int:
    return coordinate + limit if coordinate < 0 else coordinate


def expected_frame(case: dict, board: str, *, base: bool) -> tuple[int, ...]:
    width, height = case["dimensions"][board]
    pixels = [case["base"] if base else case["background"]] * (width * height)
    if not base:
        for shape in case["shapes"]:
            x, y, rect_width, rect_height = shape["rect"]
            left, top = anchored(x, width), anchored(y, height)
            right, bottom = min(left + rect_width, width), min(top + rect_height, height)
            for row in range(top, bottom):
                for column in range(left, right):
                    if shape["filled"] or row in (top, bottom - 1) or column in (left, right - 1):
                        pixels[row * width + column] = shape["color"]
    samples = [pixels[anchored(y, height) * width + anchored(x, width)] for x, y in case["sample_points"]]
    payload = struct.pack(f">{width * height}H", *pixels)
    return width, height, zlib.crc32(payload), *samples


def check_frame(reading: str, expected: tuple[int, ...], phase: str) -> int:
    match = re.fullmatch(r"Q03DSPCRC (\d+) (\d+) ([0-9a-fA-F]{8})((?: [0-9a-fA-F]{4})+)"
                         r" transfers=(\d+) pending=([01])", reading)
    if not match:
        raise IncompleteDisplayTrace(f"malformed Display transfer observation for {phase}")
    if match[6] != "0" or int(match[5]) < 1:
        raise IncompleteDisplayTrace(f"the last Display transfer for {phase} was partial or did not finish")
    actual = int(match[1]), int(match[2]), int(match[3], 16), *[int(value, 16) for value in match[4].split()]
    if actual != expected:
        raise ValueError(f"{phase}: transferred Display frame {actual} differs from expected {expected}")
    return int(match[5])


def check_correspondence(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    native, script = trial(events, target, fixture_sha)
    board = target["board"]
    base = expected_frame(case, board, base=True)
    scene = expected_frame(case, board, base=False)
    width, height = case["dimensions"][board]
    for key, mode, expected in (("base", 1, base), ("scene", 2, scene)):
        if f"Q03DSPDRAW {mode} {width} {height} 0" not in native[key]["log"]:
            raise ValueError(f"native {key} did not draw on the expected Display geometry")
        check_frame(native[key]["frame"], expected, f"native {key}")
    if "Q03DSPNATIVE 0 0 -1" not in native["scene"]["log"]:
        raise ValueError("native Display did not preserve its documented empty, outside and missing-rectangle outcomes")
    stdout = script["output"]
    if f"Q03DSP size {width} {height}" not in stdout:
        raise ValueError("MicroPython and native Display geometry differ")
    for invalid in ("outside", "zero", "batch", "atomic-batch"):
        if f"Q03DSP {invalid} ValueError" not in stdout:
            raise ValueError(f"MicroPython Display did not reject {invalid}")
    base_transfers = check_frame(native["base"]["frame"], base, "native base before script")
    staged = check_frame(script["staged"], base, "script before present")
    presented, atomic, rejected, replayed = (check_frame(script[phase], scene, f"script {phase}")
                                             for phase in ("presented", "atomic", "rejected", "replayed"))
    # The native app may redraw the same base while the script stages its overlay.
    if not base_transfers <= staged < presented <= atomic == rejected <= replayed:
        raise ValueError("Display writes occurred during batch rejection, or presentation did not send a frame")


def check_exception(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    native, script = trial(events, target, fixture_sha)
    board = target["board"]
    base = expected_frame(case, board, base=True)
    scene = expected_frame(case, board, base=False)
    check_frame(native["base"]["frame"], base, "base before the script")
    replayed = check_frame(script["replayed"], scene, "overlay before the exception")
    terminal = script["terminal"]
    if (terminal["run_id"] != script["run_id"] or terminal["runtime_state"] != 5
            or terminal["exit_reason"] != case["terminal_exception"]):
        raise ValueError("the runtime did not report the originating uncaught exception for the overlay run")
    if check_frame(script["retired"], base, "base after overlay exception cleanup") <= replayed:
        raise ValueError("overlay exception cleanup sent no replacement frame")
    if "RuntimeError: Q03 display probe terminal exception" not in script["output"]:
        if terminal.get("output_pending", 0) > script.get("stdout_bytes", 0) or terminal.get("output_dropped"):
            raise IncompleteDisplayTrace("the exception output was not fully collected")
        raise ValueError("the overlay run did not report its original exception text")
