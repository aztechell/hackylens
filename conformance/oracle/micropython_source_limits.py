"""Check HMPY admission at the physical interpreter's source and time limits."""

from __future__ import annotations

import hashlib
import json


class IncompleteSourceLimitTrace(ValueError):
    """Some required target or admission observations were not recorded."""


RUNTIME_FIELDS = ("runtime_state", "exit_reason", "run_id", "source_bytes", "started_us", "heartbeat_us",
                  "deadline_us", "output_dropped")


def fixture_programs(fixture: dict) -> dict[str, bytes]:
    def directive(marker: str) -> bytes:
        return f"print({json.dumps(marker)})\n".encode("ascii")

    def comments(size: int) -> bytes:
        lines, remainder = divmod(size, 128)
        return (b"#" + b"-" * 126 + b"\n") * lines + (b"#" * (remainder - 1) + b"\n" if remainder else b"")

    tail, prefix = directive(fixture["completion_marker"]), directive(fixture["oversize_marker"])
    maximum = fixture["source_bytes"]
    return {"maximum": comments(maximum - len(tail)) + tail,
            "oversize": prefix + comments(maximum + 1 - len(prefix)), "empty": b""}


def check_completed(fixture: dict, event: dict) -> None:
    if "reply" in event:
        raise ValueError("the target rejected the maximum-length source or maximum runtime limit")
    status = event["terminal"]
    if (status["run_id"], status["runtime_state"], status["exit_reason"], status["source_bytes"]) != (
        event["run_id"], 4, 1, fixture["source_bytes"],
    ) or event["run_id"] <= event["before"]["run_id"]:
        raise ValueError("maximum-length program did not complete as a new run with the complete source")
    remaining = status["deadline_us"] - status["started_us"]
    budget = fixture["maximum_run_ms"] * 1000
    if not budget - fixture["maximum_start_delay_ms"] * 1000 <= remaining <= budget:
        raise ValueError("the accepted maximum runtime limit was changed")
    if status["output_dropped"] or event["stdout"].splitlines() != [fixture["completion_marker"]]:
        raise ValueError("the last line of the maximum-length program did not execute exactly once")


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if [event["event"] for event in events] != [
        "source_limit_context", "source_limit_programs", "source_limit_run", "source_limit_rejection",
        "source_limit_rejection", "source_limit_rejection", "source_limit_run", "source_limit_restored",
    ]:
        raise IncompleteSourceLimitTrace("both maximum-length runs, all three rejections and restoration are required")
    context, uploaded, first_run, large, empty, long_run, repeated, restored = events
    hello = context["hello"]
    if (context["board"] != target["board"] or hello["board"] != target["board"]
            or context["image_sha256"] != target["image_sha256"]
            or context["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or context["fixture_sha256"] != fixture_sha):
        raise IncompleteSourceLimitTrace("the observations do not identify the full K210 target")
    if (hello["protocol_version"], hello["source_max"], hello["file_max"], hello["filesystem_state"]) != (
        fixture["protocol_version"], fixture["source_bytes"], fixture["userfs_file_bytes"], 5,
    ):
        raise ValueError("the device advertised different source or filesystem limits")
    programs = fixture_programs(fixture)
    files = uploaded["files"]
    if (files.keys() != programs.keys() or len({entry["name"] for entry in files.values()}) != len(programs)
            or any(files[key]["size"] != len(source) or files[key]["startup"] is not False
                   or files[key]["sha256"] != hashlib.sha256(source).hexdigest() for key, source in programs.items())):
        raise IncompleteSourceLimitTrace("the observed files do not match the exact source fixtures")
    maximum = fixture["maximum_run_ms"]
    for event in (first_run, repeated):
        if event["name"] != files["maximum"]["name"] or event["requested_ms"] != maximum:
            raise IncompleteSourceLimitTrace("the maximum source and maximum duration must be requested together")
        check_completed(fixture, event)
    if repeated["run_id"] <= first_run["run_id"]:
        raise ValueError("the maximum-length source could not be run again after rejection")
    for event, key, duration, detail in ((large, "oversize", maximum, "too-large"), (empty, "empty", maximum, "too-large"),
                                         (long_run, "maximum", maximum + 1, "run time limit")):
        if event["name"] != files[key]["name"] or event["requested_ms"] != duration:
            raise IncompleteSourceLimitTrace(f"the {key} rejection does not identify the required boundary stimulus")
        if event.get("reply") != {"error": fixture["limit_error"], "detail": detail}:
            raise ValueError(f"{key}: expected an explicit size or duration rejection")
        if any(event[stage][field] != first_run["terminal"][field]
               for stage in ("before", "after") for field in RUNTIME_FIELDS) or event["stdout"]:
            raise ValueError(f"{key}: rejected request changed the previous run or produced output")
    if (restored["hello"]["board"] != target["board"]
            or restored["hello"]["firmware_version"] != hello["firmware_version"]
            or restored["userfs_restored"] is not True):
        raise ValueError("the target or USERFS did not return to its original state")
