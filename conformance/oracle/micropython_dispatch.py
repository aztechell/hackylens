"""Score queued binding work after an observed stop or deadline."""

from __future__ import annotations

import re


class IncompleteDispatchTrace(ValueError):
    """The observation is missing its dispatch, image or restoration evidence."""


def check_trial(fixture: dict, expected: dict, event: dict) -> None:
    observation = re.fullmatch(r"Q03DISPATCH OBS((?: \d+){11,12})", event["observation"])
    if not observation:
        raise IncompleteDispatchTrace("missing the target's dispatcher observation")
    actual = tuple(map(int, observation[1].split()))
    mode, ticket = expected["mode"], actual[1]
    fields = (mode, ticket, expected["state_at_dispatch"], 0, fixture["binding_timeout_result"], ticket, 0, 0, ticket)
    if event["mode"] != mode or not ticket or actual[:9] != fields:
        raise ValueError(f"mode {mode}: pending work was dispatched or its retirement was not acknowledged")
    deadline, observed = actual[9:11]
    stdout, status = event["stdout"].splitlines(), event["status"]
    if len(actual) == 12:
        request_deadline = actual[11]
        if not 0 < request_deadline <= status["deadline_us"] or (mode in (2, 3) and request_deadline != deadline):
            raise ValueError(f"mode {mode}: published request did not use the earliest deadline")
    if "Q03LIGHT queued" not in stdout:
        raise IncompleteDispatchTrace("the worker did not report publishing the tested request")
    if (mode == 1 and (deadline or event.get("stop_acknowledged") is not True)
            or mode != 1 and not 0 < deadline <= observed or not observed):
        raise ValueError(f"mode {mode}: the dispatcher did not observe the expected stop or expiry boundary")
    if (status["runtime_state"], status["exit_reason"]) != (expected["terminal_state"], expected["exit_reason"]):
        raise ValueError(f"mode {mode}: the interpreter reported the wrong terminal outcome")
    if "Q03LIGHT written" in stdout or (mode == 2 and deadline != status["deadline_us"]):
        raise ValueError(f"mode {mode}: unexpected light write or run deadline")
    if mode == 3 and ("Q03LIGHT error binding timeout" not in stdout or observed >= status["deadline_us"]):
        raise ValueError("an individual request timeout must occur before the run deadline and allow the run to finish")


def evidence_for(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> dict:
    if len(events) != 1 or events[0]["event"] != "micropython_dispatch":
        raise IncompleteDispatchTrace("expected one target dispatch record")
    evidence = events[0]
    prospective = target["micropython_dispatch"]
    if (evidence["fixture_sha256"] != fixture_sha or evidence["script_sha256"] != fixture["script_sha256"]
            or evidence["board"] != target["board"] or evidence["hello"]["board"] != target["board"]
            or evidence["image_sha256"] != target["image_sha256"]
            or evidence["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or any(evidence.get(key) != value for key, value in prospective.items())):
        raise IncompleteDispatchTrace("dispatch evidence does not identify the declared full image, probe and script")
    if evidence["hello"]["protocol_version"] != fixture["protocol_version"] or evidence["hello"]["filesystem_state"] != 5:
        raise ValueError("the target did not expose the specified HMPY and USERFS state")
    return evidence


def check_publication(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    """An observed budget violation remains evidence if collection stops before retry."""
    evidence = evidence_for(fixture, events, target, fixture_sha)
    trials = [trial for trial in evidence["runs"] if trial["mode"] == 2]
    if len(trials) != 1:
        raise IncompleteDispatchTrace("expected one run-expiry observation")
    trial = trials[0]
    row = re.fullmatch(r"Q03DISPATCH OBS((?: \d+){12})", trial["observation"])
    if not row or "Q03LIGHT queued" not in trial["stdout"].splitlines():
        raise IncompleteDispatchTrace("the queued request or its published deadline was not observed")
    fields = list(map(int, row[1].split()))
    deadline = trial["status"]["deadline_us"]
    if (fields[0] != 2 or not fields[1] or fields[9] != deadline or not 0 < deadline <= fields[10]):
        raise IncompleteDispatchTrace("the observation does not identify the run deadline")
    if fields[11] != deadline:
        raise ValueError(f"published deadline {fields[11]} us differs from the run limit {deadline} us")


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    evidence = evidence_for(fixture, events, target, fixture_sha)
    if len(evidence["runs"]) != len(fixture["runs"]):
        raise IncompleteDispatchTrace("all three dispatch boundaries are required")
    for expected, event in zip(fixture["runs"], evidence["runs"], strict=True):
        check_trial(fixture, expected, event)
    retry = evidence["retry"]
    if (retry["status"]["runtime_state"], retry["status"]["exit_reason"]) != (4, 1) or "Q03LIGHT written" not in retry["stdout"].splitlines():
        raise ValueError("the new run did not acquire and use the light")
    if evidence["userfs_restored"] is not True:
        raise ValueError("the original USERFS contents were not retained")
