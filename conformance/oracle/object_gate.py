"""Score Object Gate decisions and device effects independently of either application."""

from __future__ import annotations

import re


class IncompleteObjectGateTrace(ValueError):
    """Evidence is missing or cannot be interpreted at the declared scope."""


def check_boundaries(fixture: dict, events: list[dict], manifest: dict, fixture_sha: str) -> None:
    if len(events) != 3 or events[0]["event"] != "object_gate_boundaries_context":
        raise IncompleteObjectGateTrace("decoded boundaries require one context and two route observations")
    context, *runs = events
    target = manifest.get("target", {})
    if (context["fixture_sha256"] != fixture_sha or context["revision"] != manifest["implementation_revision"]
            or target and context["firmware_source_diff_sha256"] != target.get("firmware_source_diff_sha256")
            or "object_gate" in target and context["script_source_sha256"] != target["object_gate"]["script_source_sha256"]):
        raise IncompleteObjectGateTrace("decoded boundary sources or fixture do not match the target build")
    if [(run["event"], run["route"]) for run in runs] != [("object_gate_boundaries", "prototype"),
                                                        ("object_gate_boundaries", "native")]:
        raise IncompleteObjectGateTrace("expected both decoded boundary routes")
    for run in runs:
        if len(run["rows"]) != len(fixture["frames"]):
            raise IncompleteObjectGateTrace("decoded boundary results are missing")
        for frame, result in zip(fixture["frames"], run["rows"], strict=True):
            if (len(result) != len(fixture["fields"]) or any(type(value) is not int for value in result)):
                raise IncompleteObjectGateTrace("decoded boundary result does not contain the expected fields")
            if result != frame["expect"]:
                raise ValueError(f"{run['route']}: {frame['label']} produced {result}, expected {frame['expect']}")


def frames_from(lines: list[str]) -> list[tuple]:
    frames = []
    for line in lines:
        if not line.startswith("Q03OG FRAME "):
            continue
        try:
            values = tuple(map(int, line.split()[2:]))
        except ValueError as error:
            raise IncompleteObjectGateTrace("invalid Object Gate frame record") from error
        if len(values) < 15 or not 0 <= values[14] <= 8 or len(values) != 15 + 8 * values[14]:
            raise IncompleteObjectGateTrace("frame record does not contain every decoded detection")
        detections = [values[start:start + 8] for start in range(15, len(values), 8)]
        frames.append((values[:14], detections))
    return frames


def expected_overlay(detections: list[tuple], width: int, height: int, minimum: int = 500) -> tuple:
    left, top = width // 4, height // 4
    right, bottom = width - left, height - top
    qualified = []
    for kind, _, label, x0, y0, x1, y1, confidence in detections:
        center_x = (x0 + x1) // 2
        center_y = (y0 + y1) // 2
        if (kind == 1 and label == 14 and 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
                and left <= center_x < right and top <= center_y < bottom and confidence >= minimum):
            qualified.append((confidence, (x0, y0, x1 - x0, y1 - y0)))
    if qualified:
        return True, max(qualified, key=lambda detection: detection[0])[1]
    return False, (left, top, right - left, bottom - top)


def check_run(fixture: dict, event: dict, board: str) -> list[tuple]:
    label = f"pair {event['pair']} {event['route']}"
    frames = frames_from(event["lines"])
    if len(frames) != fixture["total_frames"] or [frame[0][0] for frame in frames] != list(range(len(frames))):
        raise IncompleteObjectGateTrace(f"{label}: missing or out-of-order frames")
    close = [line for line in event["lines"] if line.startswith("Q03OG CLOSED ")]
    result = event["result"]
    if len(close) != 1 or not re.fullmatch(r"OG RESULT(?: \d+){9}", result):
        raise IncompleteObjectGateTrace(f"{label}: missing camera close or run result")
    if close != ["Q03OG CLOSED 1"]:
        raise ValueError(f"{label}: closing the camera failed")
    if event["model_crc32"] != fixture["model_crc32"] or event["kpu_count"] != len(frames):
        raise ValueError(f"{label}: model or number of physical inferences differs from the fixture")

    decoded_digest = 0
    normalized = []
    previous_sequence = None
    expected_size = tuple(fixture["logical_dimensions"][board])
    for fields, detections in frames:
        index, sequence, detector_sequence, width, height, color, entries, occupied, present, release, *box = fields
        prefix = f"{label} frame {index}"
        if (width, height) != expected_size or sequence != detector_sequence:
            raise ValueError(f"{prefix}: detector result did not identify the acquired logical frame")
        if previous_sequence is not None and not 0 < (sequence - previous_sequence) % (2**32) < 2**31:
            raise ValueError(f"{prefix}: captured frame sequence did not advance")
        previous_sequence = sequence
        if (present, release) != (1, 1):
            raise ValueError(f"{prefix}: presentation or frame release failed")
        person, expected_box = expected_overlay(detections, width, height)
        stimulus = any(first <= index <= last for first, last in fixture["person_input_ranges"])
        expected_entries = sum(i <= index for i in fixture["confirm_frames"])
        expected_occupied = expected_entries > sum(i <= index for i in fixture["rearm_frames"])
        mode = ("confirmed" if expected_occupied else "candidate") if stimulus else "guide"
        if person != stimulus:
            raise ValueError(f"{prefix}: decoded result does not match the fixed person/dark input")
        if ((color, entries, occupied) != (fixture["colors"][mode], expected_entries, int(expected_occupied))
                or tuple(box) != expected_box):
            raise ValueError(f"{prefix}: overlay, occupancy or entries differ from the gate contract")
        if index >= fixture["warmup_frames"]:
            for value in (width, height, len(detections), *(value for item in detections for value in item)):
                decoded_digest = (33 * decoded_digest + value) % (2**32)
        normalized.append((detections, color, entries, occupied, box, present, release))

    measured = len(frames) - fixture["warmup_frames"]
    summary = tuple(map(int, result.split()[2:6]))
    if summary != (measured, measured, len(fixture["confirm_frames"]), decoded_digest):
        raise ValueError(f"{label}: final run summary does not match the recorded frames")
    return normalized


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if (len(events) != 6 or events[0]["event"] != "object_gate_context"
            or events[-1]["event"] != "object_gate_restoration"):
        raise IncompleteObjectGateTrace("expected target context, four runs, and restoration")
    context, *runs, restoration = events
    provenance = target["object_gate"]
    board = target["board"]
    package = provenance.get("model_userfs")
    suffix = "-q03-object-gate-userfs" if package is not None else "-q03-object-gate"
    if (context["board"] != board or context["hello"]["board"] != board
            or context["hello"]["filesystem_state"] != 5
            or not context["hello"]["firmware_version"].endswith(suffix)
            or provenance["image_sha256"] != target["image_sha256"]
            or provenance["fixture_sha256"] != fixture_sha
            or provenance["rgb_sha256"] != fixture["fixture_rgb_sha256"]
            or any(context.get(key) != value for key, value in provenance.items())):
        raise IncompleteObjectGateTrace("Object Gate observations do not match the declared build and inputs")
    version = context["hello"]["firmware_version"].removesuffix(suffix)
    hello = restoration["hello"]
    if (hello["board"], hello["firmware_version"], hello["filesystem_state"]) != (board, version, 5):
        raise IncompleteObjectGateTrace("target did not identify the restored firmware and USERFS")
    if restoration["preserved"] is not True:
        raise ValueError("the test did not preserve USERFS")

    if [(run["event"], run["pair"], run["route"]) for run in runs] != [
        ("object_gate_run", 1, "native"), ("object_gate_run", 1, "prototype"),
        ("object_gate_run", 2, "prototype"), ("object_gate_run", 2, "native"),
    ]:
        raise IncompleteObjectGateTrace("two pairs in alternating route order are required")
    if package is not None:
        if (board != "sipeed-maix-cube" or package["name"] != fixture["model"]
                or package["model_crc32"] != fixture["model_crc32"]):
            raise IncompleteObjectGateTrace("the USERFS package does not identify the declared model")
        if any(run.get("model_userfs_reads") != index for index, run in enumerate(runs, 1)):
            raise ValueError("each route must load the fixture model from USERFS once per run")
    first = check_run(fixture, runs[0], board)
    for run in runs[1:]:
        actual = check_run(fixture, run, board)
        for index, (expected, observed) in enumerate(zip(first, actual, strict=True)):
            if expected != observed:
                raise ValueError(f"pair {run['pair']} {run['route']} frame {index}: paired normalized effects differ")
