"""Check the two K210 execution routes at admission, STOP and executor handoff."""
from __future__ import annotations

import hashlib
import re
from collections import namedtuple

from conformance.runner.run import ROOT, digest, read_json


ADMISSION = "k210-run-admission-and-reuse"
STOP = "k210-stop-and-handoff"
BUDGET = "k210-run-request-budget"
FAULTS = {
    "PN-06": {
        "lifecycle_dispatch": ("reject-competing-runtime-before-scope-prepare",),
        "lifecycle_faults": ("timer-overrun-unwinds", "timer-start-clock-failure-precedes-cleanup"),
        "lifecycle_callback": ("render-excess-budget-precedes-app-close",),
        "shared_script": ("second-script-request-cannot-overwrite-in-flight-request",),
        "script_runtime": ("stop-acknowledgement-does-not-retire-live-worker",),
    },
    "PN-07": {
        "lifecycle_scope": ("scope-partial-prepare-retires-without-start-or-stop",
                            "scope-local-light-failure-leaves-display-and-link-reusable"),
        "lifecycle_faults": ("close-error-survives-stop-and-retirement-errors",
                             "render-error-precedes-close-and-stop-errors", "present-error-precedes-close-and-stop-errors"),
        "lifecycle_callback": ("pending-start-retires-without-running", "pending-stop-still-retires"),
        "script_runtime": ("terminal-script-failure-survives-rejected-run-before-executor-ack",
                           "finite-script-expiry-retires-after-worker-returns"),
        "shared_script": ("script-stop-waits-for-consumer-before-unwind", "script-expiry-acknowledged-before-slot-reuse"),
    },
}
SUPPORT = {scenario: tuple(name for cases in groups.values() for name in cases)
           for scenario, groups in FAULTS.items()}
INPUTS = ("admission_probe.py", "admission_probe.c", "admission_worker.c",
          "micropython_dispatch_probe.py", "micropython_dispatch_probe.c", "diagnostic.py")
PROBES = ROOT / "conformance/adapters/k210"
Script = namedtuple("Script", "result rival state reason run size lost start heartbeat deadline cancelled idle")
Native = namedtuple("Native", "active prepares starts stops cleanups generation prep cleanup "
                               "render token nested limit saved epoch operation wakes")
Worker = namedtuple("Worker", "ticket pending gate held timeout")
Bridge = namedtuple("Bridge", "prepares cleanups overlays owned active cleanup run request complete ack")
Dispatch = namedtuple("Dispatch", "mode ticket state accepted result ack writes failed complete gate observed published")
Sample = namedtuple("Sample", "script native worker bridge dispatch output")


class IncompleteAdmissionTrace(ValueError):
    """Evidence not attributable to the fixture or missing its observation point."""


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def evidence(condition, reason):
    if not condition:
        raise IncompleteAdmissionTrace(reason)


def decode(lines, verb):
    evidence(isinstance(lines, list) and len(lines) == 7 and all(isinstance(line, str) for line in lines)
             and lines[-1] == "Q13 END " + verb, f"incomplete UART response to {verb}")
    groups = []
    for line, prefix, record in zip(lines[:5], ("Q13 S", "Q13 N", "Q13 V", "Q13 B", "Q03DISPATCH OBS"),
                                    (Script, Native, Worker, Bridge, Dispatch), strict=True):
        evidence(re.fullmatch(prefix + r"( -?[0-9]+){" + str(len(record._fields)) + "}", line),
                 f"invalid {prefix} fields")
        groups.append(record(*map(int, line.split()[2:])))
    match = re.fullmatch(r"Q13 OUT ([0-9]+) ((?:[0-9a-f]{2})*)\.", lines[5])
    evidence(match and match[1] == "0" and not groups[0].lost, "partial output observation")
    return Sample(*groups, bytes.fromhex(match[2]).decode("utf-8"))


def read_steps(case, events, target, fixture_sha, bundle, traces):
    evidence(len(events) == 1 and events[0]["event"] == "admission_stop", "expected a single admission trial")
    event = events[0]
    build = event["build"]
    board = target["board"]
    declared = target["admission_stop"]
    config = bundle / "traces/k210-sky-glide-configuration.jsonl"
    evidence(config.is_file() and digest(config) == traces.get(config.stem), "unverified target declaration")
    actual = read_json(config)
    registry = actual["build"]["registry"]
    image = target["image_sha256"]
    evidence(event["fixture_sha256"] == fixture_sha and board == event["board"] == actual["board"]
             and target["environment"] == "physical-device" and build["image_sha256"] == image == actual["image_sha256"]
             and registry["firmware_image_sha256"] == image and registry["elf_sha256"] == build["release_elf_sha256"]
             and target["firmware_source_diff_sha256"] == build["firmware_source_diff_sha256"]
             and declared == {**build, "collector_sha256": event["collector_sha256"]},
             "different target, release, fixture or instrumentation")
    binary = bundle / "traces/k210-admission-stop.bin"
    evidence(binary.is_file() and hashlib.sha256(binary.read_bytes()).hexdigest() == build["diagnostic_sha256"]
             and build["inputs"] == {name: digest(PROBES / name) for name in INPUTS}
             and event["collector_sha256"] == digest(PROBES / "admission_collect.py"),
             "missing or changed diagnostic, collector or test source")
    dispatch = read_json(ROOT / "conformance/fixtures/micropython_dispatch.json")
    evidence(case["dispatch_script_sha256"] == dispatch["script_sha256"], "different script")
    entries = {entry["id"]: entry for entry in registry["entries"]}
    evidence(entries["buttons"]["entry"] == "buttons_v2_entry" and "micropython" in entries,
             "the release registry does not contain both entry points")
    for key, suffix in (("before", ""), ("hello", "-q13"), ("after", "")):
        hello = event[key]
        evidence(hello["board"] == board and hello["firmware_version"] == actual["build"]["attestation"]["firmware_version"] + suffix
                 and hello["protocol_version"] == 1 and hello["filesystem_state"] == 5,
                 f"unidentified device or unavailable filesystem at {key}")
    files = event["files_before"]
    evidence(type(files["count"]) is int and files["count"] >= 0 and re.fullmatch("[0-9a-f]{64}", files["sha256"]),
             "missing pre-run inventory")
    require(event["files_after"] == files and event["restored_state"] == 0, "device state changed after RAM trial")
    steps = event["steps"]
    evidence(isinstance(steps, list) and len(steps) == len(case["events"]), "missing or extra test phase")
    result = {}
    for step, (phase, verb) in zip(steps, case["events"], strict=True):
        samples = step["samples"]
        evidence((step["phase"], step["command"]) == (phase, verb) and isinstance(samples, list) and samples
                 and (verb == "STATE" or len(samples) == 1), f"missing or duplicate action at {phase}")
        for lines in samples:
            point = decode(lines, verb)
            require(not point.worker.timeout and "Q13rival" not in point.output, f"gate timed out or rival ran at {phase}")
            require(point.script.run == point.bridge.run and not point.bridge.cleanup,
                    f"wrong scope or failed overlay retirement at {phase}")
            if phase in ("cancelled", "expired", "rejected"):
                require(not point.dispatch.writes and not point.dispatch.accepted and not point.dispatch.failed
                        and "Q03LIGHT written" not in point.output,
                        f"unexpected work during polling at {phase}")
            if phase in ("cancelled", "expired", "rejected", "held", "retired", "complete"):
                previous = result.get(phase)
                if previous:
                    require(previous.script.run == point.script.run and previous.script.deadline == point.script.deadline
                            and previous.native == point.native and point.output.startswith(previous.output),
                            f"changed run, output or native peer during polling at {phase}")
            result[phase] = point
    return result, actual["build"]


def check_admission(case, points, build):
    limits = build["limits"]
    buttons = next(app for app in build["registry"]["entries"] if app["id"] == "buttons")
    require(limits["native_slots"] == 1 and 0 < limits["native_teardown_us"] < 2**63 and
            all(0 < buttons["limits"][field] < 2**63 for field in
                ("tick_budget_us", "tick_interval_us", "render_budget_us")) and
            0 < limits["script_default_limit_ms"] <= limits["script_max_limit_ms"] < 2**32 - 1 and
            all(0 < limits[key] < 2**63 for key in ("stop_watchdog_grace_us", "expiry_watchdog_grace_us",
                                                   "watchdog_requested_timeout_ms")),
            "the declared run or recovery limits are not finite")
    initial, empty, submission = (points[k] for k in ("initial", "empty", "submission"))
    require(initial.script.state == initial.script.run == initial.script.reason == 0 and
            initial.native == Native(*([0] * 16)) and initial.bridge == Bridge(*([0] * 10)) and
            initial.worker == Worker(0, 0, 0, 0, 0), "a run or claim was already present")
    require(empty.script.result == empty.script.run == empty.worker.ticket == 0 and
            empty.bridge == initial.bridge and not empty.output, "invalid source was admitted")
    require(submission.script.result == submission.worker.ticket == submission.worker.pending == 0
            and submission.script.idle == 1 and not submission.output
            and submission.bridge == Bridge(1, 1, 1, 0, 0, 0, 1, 0, 0, 0),
            "the refused executor submission did not release its acquired overlay")
    for key in ("empty", "submission"):
        require(list(points[key].script[2:4]) == case["script_terminal"][key], f"wrong admission error at {key}")
    require(points["invalid"].native == initial.native and points["invalid"].script.result == -1,
            "invalid descriptor changed a native scope")
    occupied = points["occupied"].native
    require(occupied[:8] == (0, 1, 0, 0, 1, 0, -6, 0) and points["occupied"].script.result == -6,
            "conflicting BASE claim did not unwind before start")
    # One fresh overlay preparation per admitted run, including the first
    # executor submission failure. Each completed run retires exactly once.
    runs = (("peer", "stopped", 15000, 38), ("queue", "cancelled", 7000, 173),
            ("expiry", "expired", 350, 173), ("timeout", "rejected", 7000, 173),
            ("exception", "retired", 7000, 31), ("retry", "complete", 7000, 173))
    for run, (start, finish, limit, size) in enumerate(runs, 2):
        a, z = points[start], points[finish]
        require(a.script.run == z.script.run == run and a.script.result == 1 and a.script.state in (1, 2)
                and a.script.size == z.script.size == size and a.script.reason == 0
                and 0 < a.script.start <= z.script.start <= z.script.heartbeat
                and a.script.deadline == z.script.deadline
                and 0 < a.script.deadline - a.script.start <= limit * 1000
                and (a.script.state != 1 or a.script.deadline - a.script.start == limit * 1000)
                and (finish == "expired" or z.script.heartbeat < z.script.deadline),
                f"run identity, finite admission or timeline at {start}")
        require(a.bridge[:7] == (run, run-1, run, 1, 1, 0, run) and a.worker.ticket > 0 and a.worker.pending == 1
                and z.bridge[:7] == (run, run, run, 0, 0, 0, run) and z.script.idle == 1
                and z.worker == Worker(0, 0, 0, 0, 0) and z.script.cancelled == 1
                and list(z.script[2:4]) == case["script_terminal"][finish],
                f"allocation, release or terminal outcome at {finish}")
    require(points["open"].native.active == points["reopen"].native.active == points["base"].native.active == 1
            and points["close"].native.active == points["end"].native.active == 0,
            "native slot not returned or not reusable")
    require(points["ack"].script.rival == 0 and points["denied"].script.rival == 0,
            "executor slot reused before acknowledgement")


def check_native(case, points):
    for phase, expected in case["native_results"].items():
        require(points[phase].script.result == expected, f"native result at {phase} differs from {expected}")
    # Fail after acquiring BASE, succeed, fail the event and then the stop
    # callback, restart, stop normally and open again with a second peer.
    starts = stops = wakes = generation = deadline = 0
    for phase, p in points.items():
        n = p.native
        if phase in ("initial", "empty", "submission", "peer", "running", "invalid", "occupied"):
            continue
        if phase in ("partial", "open", "reopen", "base"):
            starts += 1
            require(n.generation > generation, f"reused native identity at {phase}")
            generation = n.generation
        if phase in ("partial", "operation", "close", "end"):
            stops += 1
            reject = case["stop_rejections"]
            require(n.limit > deadline and (n.render, n.token, n.nested) ==
                    (reject["render"], reject["token"], reject["open"]),
                    f"ordinary work or nested admission allowed during {phase}")
            deadline = n.limit
        wakes += int(phase in ("current", "peer_wake"))
        require(n[:8] == (starts-stops, starts+1, starts, stops, stops+1, generation, 0, 0)
                and n.wakes == wakes and n.limit == deadline,
                f"missing retirement, unexpected dispatch or lost native peer at {phase}")
    for issued, through in (("save", "stale"), ("fresh", "close"), ("before", "peer_wake")):
        source = points[issued].native
        require(source.saved == source.generation and min(source.saved, source.epoch, source.operation) > 0,
                f"no deferred token at {issued}")
        for name in list(points)[list(points).index(issued):list(points).index(through)+1]:
            require(points[name].native[12:15] == source[12:15], f"saved wakeup changed during {name}")
    peer = points["running"]
    require(peer.output.splitlines() == ["Q13live"] and points["close"].script.heartbeat > peer.script.heartbeat,
            "script peer was not running through native failures")
    for key in list(points)[list(points).index("running"):list(points).index("peer_stop")]:
        p = points[key]
        require(p.script[2:6] == (2, 0, 2, 38) and not p.script.cancelled and p.script.deadline == peer.script.deadline
                and p.bridge == peer.bridge and p.worker == peer.worker, f"script peer disturbed at {key}")


def check_stop(case, points):
    check_native(case, points)
    for phase in ("stopped", "cancelled", "expired", "rejected", "held", "denied", "retired", "complete"):
        require(list(points[phase].script[2:4]) == case["script_terminal"][phase],
                f"terminal reason missing or overwritten at {phase}")
    require(points["peer_stop"].script[:2] == (1, 0) and points["stopped"].output.splitlines() == ["Q13live"],
            "cooperative STOP not accepted or rival ran")
    waiting, ack = points["blocked"], points["ack"]
    require(waiting.script.state == 2 and waiting.script.cancelled == 0 and waiting.script.idle == 0 and
            waiting.script.run == ack.script.run == 3 and ack.script[:4] == (1, 0, 3, 0) and
            ack.script.cancelled == 1 and ack.script.idle == 0 and
            waiting.worker == ack.worker and ack.worker.ticket > 0 and ack.worker.pending == 1 and
            waiting.bridge == ack.bridge and ack.bridge.active == ack.bridge.owned == 1 and
            ack.bridge.request > 0 and ack.bridge.complete == ack.bridge.ack == 0 and
            waiting.output == ack.output and "Q03LIGHT queued" in ack.output.splitlines(),
            "STOP acknowledgement was not separated from worker completion and pending ownership")
    for mode, phase in enumerate(("cancelled", "expired", "rejected"), 1):
        p = points[phase]
        d = p.dispatch
        ticket = d.ticket
        require(ticket > 0 and d[:9] == (mode, ticket, 3 if mode == 1 else 2, 0, 4, ticket, 0, 0, ticket)
                and p.bridge[7:] == (ticket, ticket, ticket) and 0 < p.script.start <= d.observed <= p.script.heartbeat
                and d.published > 0 and p.output.splitlines()[:2] == ["Q03LIGHT ready", "Q03LIGHT queued"]
                and "Q03LIGHT written" not in p.output, f"ordinary binding work dispatched or not retired at {phase}")
        if mode == 1:
            require(d.gate == 0 and ticket == ack.bridge.request and d.observed < p.script.deadline,
                    "pending STOP did not cancel the queued ticket")
        elif mode == 2:
            require(d.gate == p.script.deadline and 0 < d.gate <= d.observed,
                    "run expiry did not block the queued ticket")
        else:
            require(0 < d.gate == d.published <= d.observed < p.script.deadline and
                    "Q03LIGHT error binding timeout" in p.output.splitlines(),
                    "request timeout did not reach the interpreter before its deadline")
    held, denied, retired = (points[k] for k in ("held", "denied", "retired"))
    require(held.worker.ticket > 0 and held.worker[1:] == (0, 1, 1, 0) and held.script.idle == 0
            and held.script.run == 6 and held.bridge[:7] == (6, 6, 6, 0, 0, 0, 6)
            and "ValueError: q13-worker" in held.output.splitlines() and denied.script.rival == 0
            and denied.worker == held.worker and denied.script[2:] == held.script[2:]
            and held.output == denied.output == retired.output and held.bridge == denied.bridge == retired.bridge
            and retired.script.idle == 1 and retired.worker == Worker(0, 0, 0, 0, 0),
            "terminal exception, deferred executor acknowledgement or reuse barrier lost")
    ok = points["complete"]
    require(ok.output.splitlines() == ["Q03LIGHT ready", "Q03LIGHT written"] and
            ok.bridge.request == ok.bridge.complete > 0 and ok.bridge.ack == ok.dispatch.mode == 0,
            "a fresh run could not acquire and use Lights after retirement")


def check_budget(points):
    # Publication is a separate assertion. The dispatcher can cancel in
    # time even if the producer incorrectly published a later deadline.
    p = points["expired"]
    evidence(p.dispatch.mode == 2 and p.dispatch.ticket > 0 and p.dispatch.gate == p.script.deadline
             and 0 < p.dispatch.gate <= p.dispatch.observed and p.dispatch.published > 0,
             "the run limit and the published request deadline were not both observed")
    require(p.dispatch.published == p.script.deadline,
            f"published deadline {p.dispatch.published} us differs from the run limit {p.script.deadline} us")
