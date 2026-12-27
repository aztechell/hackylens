"""Score observed GC exhaustion, executor admission and terminal outcomes."""

from __future__ import annotations

import hashlib
import re


class IncompletePressureTrace(ValueError):
    """The recorded run or its identity is incomplete."""


TERMINAL = {"normal": (4, 1), "exception": (5, 4), "stop": (0, 2), "deadline": (0, 3)}


def render(fixture: dict, template: str, phase: str) -> bytes:
    return (template.replace("@PHASE@", phase).replace("@BLOCK_BYTES@", str(fixture["block_bytes"]))
            .replace("@BLOCK_COUNT_LIMIT@", str(fixture["block_count_limit"])).encode("ascii"))


def sample(lines: list[str], marker: str, fields: int) -> tuple[int, ...]:
    matched = [line for line in lines if re.fullmatch(rf"PPA HEAP {marker}(?: \d+){{{fields}}}", line)]
    if len(matched) != 1:
        raise IncompletePressureTrace(f"expected one {marker} sample")
    return tuple(map(int, matched[0].split()[3:]))


def check_run(fixture: dict, template: str, phase: str, event: dict, previous_run: int) -> tuple[int, ...]:
    source = render(fixture, template, phase)
    limit = fixture["expiry_limit_ms"] if phase == "deadline" else fixture["normal_limit_ms"]
    if (event["source_sha256"] != hashlib.sha256(source).hexdigest() or event["phase"] != phase
            or event["time_limit_ms"] != limit):
        raise IncompletePressureTrace(f"{phase}: source or requested time limit differs from the fixture")
    terminal, run_id = event["terminal"], event["run_id"]
    if not previous_run < run_id or (terminal["run_id"], terminal["source_bytes"]) != (run_id, len(source)):
        raise ValueError(f"{phase}: the requested run did not retain its identity")
    if (terminal["runtime_state"], terminal["exit_reason"]) != TERMINAL[phase]:
        raise ValueError(f"{phase}: unexpected terminal state or exit reason")
    if not 0 < terminal["deadline_us"] - terminal["started_us"] <= limit * 1000:
        raise ValueError(f"{phase}: the active deadline differs from the requested limit")
    if terminal["output_dropped"]:
        raise IncompletePressureTrace(f"{phase}: interpreter output was dropped")

    lines = event["output"].splitlines()
    if "PPA HEAP overflow" in lines:
        raise ValueError(f"{phase}: allocations exceeded the declared heap")
    before, before_free = sample(lines, "before", 2)
    count, used, free, checksum = sample(lines, "full", 4)
    payload = count * fixture["block_bytes"]
    total = before + before_free
    if not (fixture["minimum_usable_heap_bytes"] <= total <= fixture["heap_bytes"]
            and used + free == total and fixture["minimum_payload_bytes"] <= payload <= used - before
            and 0 < count < fixture["block_count_limit"] and checksum == 256 * count):
        raise ValueError(f"{phase}: inconsistent heap size, pressure or retained buffer contents")

    if phase == "normal":
        released, released_free = sample(lines, "released", 2)
        if released + released_free != total or released > before + fixture["maximum_recovery_growth_bytes"]:
            raise ValueError("the GC did not reclaim the released blocks")
        return run_id, total, before, count

    if any(line.startswith("PPA HEAP released") for line in lines):
        raise ValueError(f"{phase}: interrupted code continued into the completion path")
    if phase == "exception" and not any(line.startswith("MemoryError") for line in lines):
        raise ValueError("the unhandled allocation failure did not report MemoryError")
    if phase in ("stop", "deadline"):
        active = event["before_interrupt"]
        if (lines.count("PPA HEAP holding") != 1 or active["run_id"] != run_id or active["runtime_state"] != 2
                or active["exit_reason"] != 0 or active["deadline_us"] != terminal["deadline_us"]):
            raise ValueError(f"{phase}: no running program held the saturated heap before interruption")
    if phase == "stop":
        after = event["after_concurrent_run"]
        if (event["concurrent_run"].get("error") != 7 or event["stop"] != {"acknowledged": True}
                or any(after[field] != active[field] for field in (
                    "run_id", "source_bytes", "started_us", "deadline_us", "runtime_state", "exit_reason",
                )) or terminal["heartbeat_us"] >= terminal["deadline_us"]):
            raise ValueError("executor admission or requested stop changed the active job's state")
    if phase == "deadline" and terminal["heartbeat_us"] < terminal["deadline_us"]:
        raise ValueError("the interpreter reported expiry before its effective deadline")
    return run_id, total, before, count


def check(fixture: dict, template: str, events: list[dict], target: dict,
          fixture_sha: str, template_sha: str) -> None:
    if [event["event"] for event in events] != [
        "pressure_context", *(["pressure_run"] * len(fixture["phases"])), "pressure_restored",
    ]:
        raise IncompletePressureTrace("all prescribed runs and restoration must be recorded")
    context, *runs, restored = events
    hello, installed = context["hello"], context["installed_hello"]
    board = target["board"]
    if (context["board"] != board or hello["board"] != board or installed["board"] != board
            or context["image_sha256"] != target["image_sha256"] or context["ram_boot"] is not True
            or context["source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or context["fixture_sha256"] != fixture_sha or context["template_sha256"] != template_sha):
        raise IncompletePressureTrace("heap observations are not bound to the declared firmware and fixture")
    if hello["protocol_version"] != fixture["protocol_version"] or hello["filesystem_state"] != 5:
        raise ValueError("the running image lacks the required HMPY and USERFS state")
    prior, capacity = 0, None
    normal = []
    for phase, event in zip(fixture["phases"], runs, strict=True):
        prior, size, before, count = check_run(fixture, template, phase, event, prior)
        if capacity is not None and size != capacity:
            raise ValueError("usable heap capacity changed between runs")
        capacity = size
        if phase == "normal":
            normal.append((before, count))
    baseline, repeat_capacity = normal[0]
    if any(used > baseline + fixture["maximum_recovery_growth_bytes"] or count < repeat_capacity
           for used, count in normal[1:]):
        raise ValueError("interpreter restarts retained memory or lost allocation capacity")

    returned = restored["hello"]
    if (restored["userfs_restored"] is not True or returned["board"] != board
            or returned["firmware_version"] != installed["firmware_version"]):
        raise ValueError("USERFS or the original installed firmware was not restored")
