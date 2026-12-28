"""Check the declared K210 portability claim against both complete workload traces."""

from __future__ import annotations

import hashlib
import json
import re

from conformance.oracle import object_gate


class IncompletePortabilityTrace(ValueError):
    """A claimed build, source variant or workload observation is missing."""


def check(fixture: dict, events: list[dict], manifest: dict, fixture_sha: str,
          gate_fixture: dict, gate_sha: str) -> None:
    if [item["event"] for item in events] != ["portability_claim", "portability_target", "portability_target"]:
        raise IncompletePortabilityTrace("a versioned claim and both board observations are required")
    claim, *boards = events
    if claim["fixture_sha256"] != fixture_sha or claim["claims"] != fixture["claims"]:
        raise IncompletePortabilityTrace("semantic, source and architecture claims were not declared separately")
    if [entry["target"]["board"] for entry in boards] != fixture["boards"]:
        raise IncompletePortabilityTrace("both declared board configurations are needed")
    own = manifest["target"]
    if len({entry["target"]["image_sha256"] for entry in boards}) != len(boards):
        raise IncompletePortabilityTrace("the two configurations require separate installed images")
    first_state = None
    for entry in boards:
        target = entry["target"]
        board = target["board"]
        if (entry["platform"] != "kendryte-k210" or target["environment"] != "physical-device"
                or entry["revision"] != manifest["implementation_revision"]
                or target["firmware_source_diff_sha256"] != own["firmware_source_diff_sha256"]
                or set(entry["native_sources"]) != set(fixture["native_sources"]) or any(
                    not re.fullmatch(r"[0-9a-f]{64}", value) for value in entry["native_sources"].values())):
            raise IncompletePortabilityTrace(f"{board}: wrong board, environment or build source")
        trace = entry["trace_jsonl"]
        trace_hash = hashlib.sha256(trace.encode("utf-8")).hexdigest()
        if trace_hash != entry["trace_sha256"]:
            raise IncompletePortabilityTrace(f"{board}: mismatched raw workload trace")
        if board == own["board"] and (any(own.get(key) != value for key, value in target.items())
                or trace_hash != manifest["traces_sha256"].get(gate_fixture["id"])):
            raise IncompletePortabilityTrace("the portability evidence does not include the bundle's own image and workload")
        if (fixture["workload"] not in entry["native_registry_ids"]
                or sorted(entry["requires"]) != sorted(fixture["required_services"])):
            raise ValueError(f"{board}: workload or its shared service declaration differs")
        gate = target["object_gate"]
        if (gate["native_source_sha256"] != entry["native_sources"][fixture["native_sources"][0]]
                or gate["script_source_sha256"] != entry["prototype_sha256"]):
            raise IncompletePortabilityTrace(f"{board}: source record and tested applications differ")
        runs = [json.loads(line) for line in trace.splitlines()]
        object_gate.check(gate_fixture, runs, target, gate_sha)
        frames = object_gate.frames_from(runs[1]["lines"])
        state = (entry["native_sources"], entry["prototype_sha256"], gate["script_probe_sha256"], gate["native_probe_sha256"],
                 [fields[5:8] for fields, _ in frames])
        if first_state is None:
            first_state = state
        elif state != first_state:
            raise ValueError("source fingerprints or board-independent task effects changed across K210 boards")
