"""PPA-12 checks for the declared K210 workloads and service operations."""

from __future__ import annotations

from conformance.runner.run import ROOT, digest, read_json


BOUNDS = "k210-progress-bounds"
HANDOFF = "k210-progress-handoff"
SCOPE = "Sky Glide Display and Time, bounded Lights and link requests, admission, stop and recovery"
BRIDGE = "firmware/src/adapters/micropython/micropython_capability_bridge.c"
TIME = "platforms/k210/capabilities/time_adapter.c"
COLLECTOR = ROOT / "conformance/adapters/k210/progress_bounds.py"
SUPPORT = ("tests/micropython_bindings_harness.c", "tests/time_normative_k210_backend.c",
           "tests/time_normative_backend.h", "tests/hal_shared_buffer_fake.c",
           "tests/micropython_binding_test_platform.h", "firmware/src/capabilities/time.c",
           "firmware/src/services/micropython_binding_transport.c", "firmware/src/core/shared_buffer.c",
           "firmware/src/services/vision_result_service.c")
EXTRA = (COLLECTOR, COLLECTOR.with_suffix(".c"), *(ROOT / name for name in SUPPORT))
RETIREMENT = {
    "huskylens-sen0305": ("k210-dvp-retirement", "k210-kpu-dma5-quarantine",
                         "k210-camera-shared-authority", "k210-native-camera-startup-cleanup"),
    "sipeed-maix-cube": ("k210-cube-audio-dma-retirement",),
}


class IncompleteProgressTrace(ValueError):
    """The result cannot be attributed to the declared configuration."""


def observe(case: dict, events: list[dict], manifest: dict, fixture_sha: str, bundle) -> dict:
    if len(events) != 1 or events[0]["event"] != "progress_bounds":
        raise IncompleteProgressTrace("need one complete clock and request trial")
    event, target = events[0], manifest["target"]
    traces = bundle / "traces"
    if (target["board"] not in RETIREMENT or event["board"] != target["board"]
            or target["progress_bounds"] != {"workload": case["workload"], "operations": case["operations"]}
            or event["fixture_sha256"] != fixture_sha or event["revision"] != manifest["implementation_revision"]
            or event["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or event["collector_sha256"] != digest(COLLECTOR) or event["probe_sha256"] != digest(COLLECTOR.with_suffix(".c"))
            or set(event["paired"]) != set(case["paired"])):
        raise IncompleteProgressTrace("wrong progress profile, fixture or collector")
    for name, sha in event["paired"].items():
        path = traces / f"{name}.jsonl"
        if not path.is_file() or digest(path) != sha or manifest["traces_sha256"].get(name) != sha:
            raise IncompleteProgressTrace(f"{name}: progress evidence was replaced or omitted")
    boundary = read_json(traces / "k210-public-service-boundary.jsonl")["full"]
    declaration = read_json(traces / "k210-sky-glide-configuration.jsonl")
    build = declaration["build"]
    sources = {name: digest(ROOT / name) for name in SUPPORT}
    for name in (BRIDGE, TIME):
        sources[name] = boundary["routes"][name]["source_sha256"]
    if (event["sources"] != sources or any(t["image_sha256"] != target["image_sha256"]
                                           for t in (event, boundary, declaration))
            or not (event["release_elf_sha256"] == boundary["elf_sha256"] == target["dual_execution"]["elf_sha256"]
                    == build["registry"]["elf_sha256"])):
        raise IncompleteProgressTrace("the clock and mailbox sources must match the identified release")
    if (event["constants"] != case["constants"]
            or any(build["limits"][k] != value for k, value in case["limits"].items())):
        raise ValueError("declared operation, admission, teardown or recovery bounds differ")

    samples = {}
    for line in event["lines"]:
        if not isinstance(line, str) or len(line.split()) < 3:
            raise IncompleteProgressTrace("incorrect progress record")
        kind, name, *numbers = line.split()
        if (kind, name) in samples:
            raise IncompleteProgressTrace(f"duplicate {kind} {name}")
        samples[kind, name] = list(map(int, numbers))
    wanted = {("clock", name) for name in case["clocks"]} | {("request", row[0]) for row in case["requests"]}
    wanted.update({("partial", "expired"), ("partial", "invalid"), ("retire", "failures")})
    if set(samples) != wanted:
        raise IncompleteProgressTrace("missing or unexpected progress records")
    return samples


def check_clock(case: dict, samples: dict) -> None:
    # The fake HAL starts at 1 s. A 12 ms wait needs three bounded slices.
    base, wake, end = 1000000, 12000, 15000
    step = case["limits"]["time_check_slice_us"]
    outcomes = {
        # deadline, result, elapsed, wait calls, requested time, cancellation polls
        "normal": (end, 0, wake, 3, wake, 3),
        "earlier": (7001, -11, 7001, 2, 7001, 3),
        "cancel": (end, -12, step, 1, step, 2),
        "over-limit": (case["limits"]["time_interval_us"] + 1, -14, 0, 0, 0, 1),
        "frozen": (end, -16, 0, 1, step, 1),
        "backward": (end, -16, -1, 0, 0, 0),
    }
    for name, (limit, result, elapsed, calls, requested, polls) in outcomes.items():
        follow = [-10, -10, 0] if result == -16 else [0, 0, base + 20001]
        expected = [0, base, base + wake, base + limit, result, base + elapsed, calls, requested, polls, *follow]
        if samples["clock", name] != expected:
            raise ValueError(f"{name}: incorrect Time progress, terminal reason or fault lifetime")


def check_handoff(case: dict, samples: dict) -> None:
    start = 1200
    constants = case["constants"]
    rpc = case["limits"]["script_ordinary_request_limit_us"]
    baud = constants["MICROPYTHON_BINDING_UART_MIN_BAUD"]
    bits = constants["MICROPYTHON_BINDING_UART_BITS_PER_BYTE"]
    for name, run, delay, result in case["requests"]:
        uart, i2c, display = (name.startswith(key) for key in ("uart", "i2c", "display"))
        wire_allowance = (bits * 1000000 + baud - 1) // baud if uart else 0
        limit = min(run, start + rpc + wire_allowance)
        provider = limit if uart or display else 0
        if i2c:
            provider = min(limit, start + delay + constants["MICROPYTHON_BINDING_I2C_TIMEOUT_US"])
        writes = int(not (uart or i2c or display) and result == 0)
        # The scheduler advances by one more millisecond after dispatch.
        expected = [start, run, start + delay + 1000, limit, provider, result, writes, writes,
                    int(display), int(result != 0), int(result == 2), 0, 1]
        if samples["request", name] != expected:
            raise ValueError(f"{name}: changed deadline, effect, completion or acknowledgement order")
    for name, result, attempts in (("expired", 4, 1), ("invalid", 5, 2)):
        # One byte before failure, none after acknowledgement, then a new ticket writes XY.
        if samples["partial", name] != [result, 1, attempts, 1, 1, 0, 3, *b"AXY"]:
            raise ValueError(f"{name}: partial UART output, origin error or ticket reuse differs")
    row = samples["retire", "failures"]
    if len(row) != 11:
        raise IncompleteProgressTrace("expected all retirement channels")
    # This is the separate teardown budget. No application work is dispatched with it.
    cleanup = row[3] + rpc
    if row != [0, 0, 0, 3000, -11, cleanup, cleanup, cleanup, 0, 6, 1]:
        raise ValueError("earliest cleanup failure lost, budget renewed or a retirement was skipped")
