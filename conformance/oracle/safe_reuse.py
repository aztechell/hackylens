"""PN-07 completion and safe reuse for the declared physical K210 release."""
from hashlib import sha256
from pathlib import Path

from conformance.runner.run import ROOT, digest, read_json

OBSERVATION = "k210-safe-reuse"
HERE = ROOT / "conformance/adapters/k210"
CONTRACT = ROOT / "docs/implementation/K210_BORROWS.md"
INPUTS = ("safe_reuse_build.py", "safe_reuse_probe.c", "diagnostic.py")
EXTRA = (CONTRACT, *(HERE / name for name in (*INPUTS, "safe_reuse_collect.py",
         "safe_reuse_evidence.py", "safe_reuse_host.c")))
PAIRED = ("k210-ownership-exclusion", "k210-progress-bounds", "k210-micropython-dispatch-boundaries",
          "k210-external-link-authority", "k210-display-time-authority")
HOST = ("firmware/src/adapters/micropython/micropython_capability_bridge.c",
        "firmware/src/services/micropython_binding_transport.c", "firmware/src/core/shared_buffer.c",
        "firmware/src/services/vision_result_service.c", "tests/hal_shared_buffer_fake.c",
        "tests/micropython_bindings_harness.c", "tests/micropython_binding_test_platform.h")


class IncompleteReuseTrace(ValueError):
    """No attributable observation for the declared board and borrow contract."""


def identified(value, message):
    if not value:
        raise IncompleteReuseTrace(message)


def require(value, message):
    if not value:
        raise ValueError(message)


def domain(case, board):
    return {"contract_sha256": digest(CONTRACT), "workload": "sky-glide", "rx": case["modes"],
            "display_dma": case["boards"][board]["display_dma"], "mailbox": "same run ID and wrapped ticket"}


def check_mailbox(lines):
    identified(isinstance(lines, list) and len(lines) == 4, "incomplete mailbox trial")
    # The cancelled provider transfers one byte. A new run intentionally reuses
    # both public identifiers. Only the two fresh bytes can follow the prefix.
    require(lines == ["held 1 1 1 0 1 1 3 0", "retire 0 0 1 1 1 2 1 0",
                      "reenter 1 1 0 0 0 1 0", "fresh 0 1 1 1 0 3 65 88 89 0 2"],
            "mailbox reused before acknowledgement, stale work or failed retry")


def check_phase(case, board, mode, phase, lines):
    force = phase == "forced"
    verb = ("Q11U" if mode == "uart" else "Q11I") + ("F" if force else "R")
    identified(isinstance(lines, list) and len(lines) == 4, f"{verb}: missing samples")
    values = []
    for line, name, count in zip(lines, ("Q11RX", "Q11PEER", "Q11END", verb), (12, 7, 9, 3)):
        tokens = line.split() if isinstance(line, str) else []
        identified(len(tokens) == count + 1 and tokens[0] == name, f"{verb}: incomplete {name}")
        values.append([int(v) for v in tokens[1:]])
    rx, peer, end, display = values
    e, config = case["results"], case["modes"][mode]
    # Bit 0 = SDK busy, bit 1 = hardware enable, bit 2 = DAR within the active bank.
    require(rx[:6] == [config["channel"], config["bank_words"], 0, 0, 7, e["expired"]]
            and case["deadline_us"] <= rx[6] <= case["watchdog_us"],
            f"{verb}: missing physical RX or wrong retirement result/time")
    require(rx[7:] == ([2, e["quarantined"], e["stale"], 7, 0] if force
                       else [1, e["busy"], e["busy"], 7, 0]), f"{verb}: reuse while DMA can write")
    require(peer == [1, 0, case["peer_bytes"], 1, 1, 1, 7], f"{verb}: unrelated borrow disrupted")
    if force:
        # The inactive DAR may still point to its last bank. Both live bits must be clear.
        require(end[:4] == [1, 1, e["quarantined"], 0] and end[4] in (0, 4)
                and end[5:] == [e["stale"], end[4], 0, 1], f"{verb}: quarantine or late abort failed")
    else:
        require(end == [0, 1, 0, 0, 7, e["stale"], 7, 0, 1],
                f"{verb}: abort not acknowledged before rearm or stale owner acted")
    sent, active, complete = display
    if case["boards"][board]["display_dma"]:
        require(0 < active <= sent == complete, "display DMA not observed idle at every completed transfer")
    else:
        require(display == [0, 0, 0], "unexpected display DMA path")
    return display


def check(case, events, manifest, fixture_sha, bundle: Path):
    identified(len(events) == 1 and events[0]["event"] == "safe_reuse", "need one reuse trial")
    event, target = events[0], manifest["target"]
    board, traces = target["board"], bundle / "traces"
    identified(board in case["boards"] and target["safe_reuse"] == domain(case, board)
               and target["resource_ownership"]["workload"] == "sky-glide"
               and event["adapter_sha256"] == digest(HERE / "safe_reuse_evidence.py")
               and set(event["boots"]) == set(case["modes"]) and set(event["paired"]) == set(PAIRED),
               "wrong coverage, contract or evidence adapter")
    for name in PAIRED:
        path = traces / (name + ".jsonl")
        identified(path.is_file() and digest(path) == event["paired"][name] == manifest["traces_sha256"][name],
                   f"{name}: missing or substituted raw trace")
    owner = read_json(traces / "k210-ownership-exclusion.jsonl")
    bounds = read_json(traces / "k210-progress-bounds.jsonl")
    host = event["mailbox"]
    identified(host["sources"] == {name: bounds["sources"][name] for name in HOST}
               and host["probe_sha256"] == digest(HERE / "safe_reuse_host.c"), "unidentified host probe")
    check_mailbox(host["lines"])
    raw, image = traces / "k210-safe-reuse.bin", traces / "k210-plane-image.bin"
    identified(raw.is_file() and image.is_file(), "missing RAM or release binary")
    probe_sha = sha256(raw.read_bytes()).hexdigest()
    identified(sha256(image.read_bytes()).hexdigest() == owner["build"]["image_sha256"] == target["image_sha256"]
               != probe_sha and probe_sha != owner["build"]["diagnostic_sha256"], "wrong release or probe")
    version = manifest["implementation_version"]
    for mode, boot in event["boots"].items():
        proof = boot["build"]
        identified(boot["mode"] == mode and proof["board"] == board and proof["fixture_sha256"] == fixture_sha
                   and proof["image_sha256"] == target["image_sha256"] and proof["diagnostic_sha256"] == probe_sha
                   and proof["source_diff_sha256"] == target["firmware_source_diff_sha256"]
                   and proof["release_elf_sha256"] == target["dual_execution"]["elf_sha256"]
                   == owner["build"]["release_elf_sha256"] and proof["inputs"] == {n: digest(HERE / n) for n in INPUTS}
                   and proof["instrumented"] == ["firmware/src/controllers/debug_controller.c",
                       "platforms/k210/hal/hal_external_link.c", "platforms/k210/hal/hal_spi.c"]
                   and boot["collector_sha256"] == digest(HERE / "safe_reuse_collect.py"),
                   f"{mode}: diagnostic differs from identified sources")
        for name in ("before", "diagnostic", "after"):
            hello = boot[name]
            identified(hello["board"] == board and hello["firmware_version"] ==
                       (version + "-q11-reuse" if name == "diagnostic" else version), f"{mode}: wrong boot")
            require(hello["runtime_state"] == hello["boot_flags"] == 0, f"{mode}: startup failed")
        require(boot["original"] == owner["final"] == boot["final"] and boot["idle"] == 0
                and boot["link_before"] == boot["link_after"] == event["boots"]["uart"]["link_before"]
                and len(boot["link_before"]) == 3 and boot["link_before"][0] in ("I2C", "UART"),
                f"{mode}: connector mode or USERFS not restored")
        retry = check_phase(case, board, mode, "retry", boot["retry"])
        forced = check_phase(case, board, mode, "forced", boot["forced"])
        require(all(b >= a for a, b in zip(retry, forced)), "display counters went backwards")
