"""Judge hardware clock, wait and fault observations from both app routes."""

from __future__ import annotations

import re


class IncompleteTimeTrace(ValueError):
    """A hardware Time stimulus or its provenance was not established."""


def trial(events: list[dict], target: dict, fixture_sha: str) -> dict:
    if len(events) != 1 or events[0]["event"] != "time_correspondence":
        raise IncompleteTimeTrace("expected one K210 Time trace")
    event = events[0]
    provenance = target["time_correspondence"]
    hello = event["hello"]
    if (any(event[key] != target[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or event["fixture_sha256"] != fixture_sha or hello["board"] != target["board"]
            or hello["firmware_version"] != provenance["firmware_version"]
            or any(event[key] != value for key, value in provenance.items() if key != "firmware_version")):
        raise IncompleteTimeTrace("Time trace does not identify the exact firmware and script inputs")
    if event["userfs_restored"] is not True:
        raise ValueError("USERFS changed during the Time trial")
    return event


def values(line: str, label: str, count: int) -> tuple[int, ...]:
    pattern = rf"Q03TIME {label}" + r" (-?\d+)" * count
    match = re.fullmatch(pattern, line)
    if match is None:
        raise IncompleteTimeTrace(f"malformed Time observation for {label}")
    return tuple(map(int, match.groups()))


def stdout_values(lines: list[str], label: str, count: int) -> tuple[int, ...]:
    matching = [line for line in lines if line.startswith(f"Q03TIME {label} ")]
    if len(matching) != 1:
        raise ValueError(f"expected one Time marker for {label}")
    return values(matching[0], label, count)


def script_terminal(run: dict, state: int, reason: int, phase: str) -> dict:
    terminal = run["terminal"]
    if (terminal["run_id"] != run["run_id"] or terminal["runtime_state"] != state
            or terminal["exit_reason"] != reason or terminal["output_dropped"] != 0):
        raise ValueError(f"{phase}: wrong MicroPython terminal state, exit reason or output loss")
    return terminal


def milliseconds_bracket(lines: list[str], label: str, lo: int, hi: int) -> tuple[int, int]:
    before, ms, after = stdout_values(lines, label, 3)
    if not (0 < lo <= before <= after <= hi and before // 1000 <= ms <= after // 1000):
        raise ValueError(f"{label}: ticks_ms is outside the shared monotonic ticks_us bracket")
    return before, after


def clock_bracket(event: dict) -> tuple[int, int]:
    pre_result, pre = values(event["pre_script"], "CLOCK", 2)
    post_result, post = values(event["post_script"], "CLOCK", 2)
    if pre_result or post_result or not 0 < pre <= post:
        raise ValueError("native clock could not bracket the script runs monotonically")
    return pre, post


def check_correspondence(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    event = trial(events, target, fixture_sha)
    native = event["native"]
    first, max_result, invalid, last, before, target_at, rejected, after = values(native["1"], "LIMIT", 8)
    limit = case["maximum_sleep_ms"] * 1000
    if (first, max_result, invalid, last, rejected) != (0, 0, -14, 0, 0) or not 0 < before <= target_at - limit <= after:
        raise ValueError("native Time did not establish the inclusive maximum duration and reject the next value")

    step, start, result, finish, now, wake, deadline, cancel, ended = values(native["2"], "WAIT", 9)
    interval = case["normal_sleep_ms"] * 1000
    if ((step, start, result, finish, cancel) != (2, 0, 0, 0, 0) or wake != deadline
            or not 0 < now < wake <= ended or wake - now != interval):
        raise ValueError("native finite wait did not reach its absolute wake target")
    lo, hi = clock_bracket(event)
    for phase in ("ordinary", "recovered"):
        run = event["script"][phase]
        script_terminal(run, 4, 1, phase)
        lines = run["output"]
        if any(line not in lines for line in ("Q03TIME zero success", "Q03TIME negative ValueError",
                                              "Q03TIME over-limit ValueError")):
            raise ValueError(f"{phase}: wrong zero or out-of-range MicroPython wait outcome")
        _, initial_after = milliseconds_bracket(lines, "before", lo, hi)
        final_before, _ = milliseconds_bracket(lines, "after", lo, hi)
        if final_before - initial_after < interval:
            raise ValueError(f"{phase}: MicroPython wait resumed before its stated interval")


def check_terminal_waits(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    event = trial(events, target, fixture_sha)
    cutoff, far = case["native_interrupt_us"], case["native_far_target_us"]
    expected = ((3, -11, far, cutoff, None), (4, -12, far, far, cutoff),
                (5, -12, far, 0, 0), (6, 0, 0, 0, 0))
    for index, outcome, wake_delta, deadline_delta, cancel_delta in expected:
        step, start, result, finish, before, wake, deadline, cancel, after = values(event["native"][str(index)], "WAIT", 9)
        lower_bound = before + (cutoff if index in (3, 4) else 0)
        cancel_at = 0 if cancel_delta is None else before + cancel_delta
        if ((step, start, result, finish, wake - before, deadline - before, cancel) !=
                (index, 0, outcome, 0, wake_delta, deadline_delta, cancel_at)
                or not 0 < lower_bound <= after or (index != 6 and after >= wake)):
            raise ValueError(f"native wait {index} did not honor wake, deadline and cancellation ordering")

    lo, hi = clock_bracket(event)
    stop, expiry = event["script"]["stop"], event["script"]["deadline"]
    for run, reason, limit in ((stop, 2, case["script_stop_run_ms"]), (expiry, 3, case["script_deadline_ms"])):
        state = script_terminal(run, 0, reason, "interruptible wait")
        lines = run["output"]
        _, enter = milliseconds_bracket(lines, "enter", lo, hi)
        start_result, first_clock, started, wake = stdout_values(lines, "BEGIN", 4)
        end_result, last_clock, returned, returned_wake = stdout_values(lines, "RETURN", 4)
        if ((start_result, first_clock, end_result, last_clock) != (0, 0, -12, 0) or returned_wake != wake
                or "Q03TIME unexpected-return" in lines or not enter <= started < returned <= state["heartbeat_us"] <= hi
                or not 0 < state["deadline_us"] - state["started_us"] <= limit * 1000
                or not started < state["deadline_us"] < wake
                or not enter + case["maximum_sleep_ms"] * 1000 <= wake <= started + case["maximum_sleep_ms"] * 1000):
            raise ValueError("the maximum-length MicroPython sleep was not interrupted with its original wake target")
        if (returned < state["deadline_us"]) != (reason == 2):
            raise ValueError("STOP and expiry were reported on the wrong side of the original run deadline")
    before_stop, after_ack = stop["before_stop"], stop["after_ack"]
    if (before_stop["run_id"] != stop["run_id"] or before_stop["runtime_state"] != 2
            or after_ack["run_id"] != stop["run_id"] or stop["stop_ack_ns"] <= 0
            or before_stop["deadline_us"] != after_ack["deadline_us"]
            or after_ack["deadline_us"] != stop["terminal"]["deadline_us"]):
        raise ValueError("HMPY did not acknowledge STOP for the active wait with its original run deadline")
    run_ids = [event["script"][phase]["run_id"] for phase in ("ordinary", "stop", "deadline", "recovered")]
    if run_ids != sorted(set(run_ids)):
        raise ValueError("terminal waits were not followed by distinct runs")
    script_terminal(event["script"]["recovered"], 4, 1, "post-cancellation recovery")


def check_frozen_clock(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    event = trial(events, target, fixture_sha)
    start, sleep, latched, reads, untouched, observer_before, observer_after = values(event["freeze"], "FAULT", 7)
    if ((start, sleep, latched, untouched) != (0, -16, -10, 99)
            or reads != case["clock_stall_poll_limit"] + 1
            or not 0 < observer_before < observer_after):
        raise ValueError("stalled-clock guard did not finish after the declared count and latch the Time fault")
