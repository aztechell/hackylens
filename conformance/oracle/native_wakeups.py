"""Check physical native wakeup admission, reuse and epoch enforcement."""

from __future__ import annotations

import re


class IncompleteWakeupTrace(ValueError):
    """One or more required target observations are missing."""


def tokens(lines: list[str], label: str) -> list[tuple[int, ...]]:
    pattern = rf"Q03WAKE {label} (\d+ -?\d+(?: \d+){{4}})"
    return [tuple(map(int, match[1].split())) for line in lines if (match := re.fullmatch(pattern, line))]


def single_token(lines: list[str], label: str) -> tuple[int, ...]:
    records = tokens(lines, label)
    if len(records) != 1:
        raise IncompleteWakeupTrace(f"expected one {label} token observation")
    return records[0]


def check_capacity(fixture: dict, lines: list[str]) -> list[tuple[int, ...]]:
    observed = tokens(lines, "FILL")
    if len(observed) != fixture["slots"]:
        raise IncompleteWakeupTrace("the probe did not observe every pending slot")
    if (any((index, result, value) != (slot, 0, 100 + slot) or not operation or not generation or not epoch
            for slot, (index, result, value, operation, generation, epoch) in enumerate(observed))
            or len({entry[3] for entry in observed}) != fixture["slots"]
            or len({entry[4:] for entry in observed}) != 1):
        raise ValueError("the native app did not acquire the full set of distinct wakeup tokens")
    check_rejection(fixture, lines)
    return observed


def check_rejection(fixture: dict, lines: list[str]) -> None:
    if single_token(lines, "REJECT") != (fixture["slots"], fixture["busy"], fixture["sentinel"], 0, 0, 0):
        raise ValueError("one extra wakeup changed the destination token or did not report BUSY")


def check_delivery(lines: list[str], label: str, result: int, delivered: int, expected: tuple[int, ...] | None) -> None:
    if f"Q03WAKE COMPLETE {label} {result} {delivered}" not in lines:
        raise ValueError(f"{label}: the runtime did not return the expected result or callback count")
    wanted = [] if expected is None else [(delivered, 0, *expected[2:])]
    if tokens(lines, "EVENT") != wanted:
        raise ValueError(f"{label}: the callback observed a stale or incorrect token")


def check_operations(fixture: dict, phases: dict) -> None:
    original = check_capacity(fixture, phases["fill"])
    check_delivery(phases["complete"], "two", 0, 1, original[2])
    check_delivery(phases["duplicate"], "two", fixture["stale"], 1, None)
    replacement = single_token(phases["refill"], "REFILL")
    if (replacement[:3] != original[2][:3] or replacement[3] <= max(entry[3] for entry in original)
            or replacement[4:] != original[2][4:]):
        raise ValueError("a freed slot was not reused with a fresh token in the same scope")
    check_rejection(fixture, phases["refill"])
    if single_token(phases["cancel"], "CANCEL") != original[0]:
        raise ValueError("explicit cancellation failed or referred to a different token")
    check_delivery(phases["cancelled"], "zero", fixture["stale"], 1, None)
    check_delivery(phases["reused"], "replacement", 0, 2, replacement)
    if single_token(phases["saved"], "OLD") != original[3]:
        raise ValueError("the saved token is not the pending token from the earlier app run")
    reopened = check_capacity(fixture, phases["reopened"])
    if reopened[3][5] == original[3][5]:
        raise ValueError("a restarted app reused the previous wakeup epoch")
    check_delivery(phases["old"], "previous", fixture["stale"], 2, None)
    check_delivery(phases["current"], "three", 0, 3, reopened[3])


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if len(events) != 1 or events[0]["event"] != "native_wakeup_slots":
        raise IncompleteWakeupTrace("expected one scoped native wakeup observation")
    evidence = events[0]
    if (evidence["board"] != target["board"] or evidence["image_sha256"] != target["image_sha256"]
            or evidence["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or evidence["hello"]["board"] != target["board"] or evidence["fixture_sha256"] != fixture_sha
            or any(evidence.get(key) != value for key, value in target["native_wakeups"].items())):
        raise IncompleteWakeupTrace("the wakeup trace is not tied to the declared target and diagnostic")
    if evidence["app"] != fixture["app"] or evidence["userfs_restored"] is not True:
        raise ValueError("the expected native app or restored USERFS was not observed")
    check_operations(fixture, evidence["phases"])
