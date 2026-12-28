"""PPA-09. Recompute pressure and reuse from device observations and staged host runs."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import re
import zlib

from conformance.runner.run import ROOT, digest, read_json

DEVICE = "k210-resource-budgets"
HOST = "k210-budget-host"
HERE = ROOT / "conformance/adapters/k210"
INPUTS = ("resource_probe.py", "resource_probe.c", "resource_arena.c", "resource_rpc.c", "diagnostic.py")
SUPPORT = ("tests/userfs_harness.c", "conformance/adapters/k210/resource_userfs.c",
           "conformance/adapters/k210/resource_display.c", "conformance/adapters/k210/resource_host.py",
           "conformance/adapters/k210/plane_claims.py")
FILES = ("firmware/src/storage/userfs.c", "firmware/src/storage/userfs.h", "firmware/src/storage/internal_flash.h",
         "firmware/src/core/hk_binary.c", "firmware/src/core/hk_binary.h", "lfs.c", "lfs.h", "lfs_util.c", "lfs_util.h")
SOURCES = {f: ROOT / ("_deps/littlefs" if "/" not in f else ".") / f for f in FILES}
EXTRA = [*(HERE / f for f in (*INPUTS, "resource_collect.py")), *(ROOT / f for f in SUPPORT), *SOURCES.values()]


class IncompleteBudgetTrace(ValueError):
    """Incomplete trial, unidentifiable executable or wrong fixture."""


def evidence(condition, reason):
    if not condition:
        raise IncompleteBudgetTrace(reason)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def values(line, name, count):
    evidence(isinstance(line, str) and re.fullmatch(r"Q9 " + name + r"( -?\d+){" + str(count) + "}", line),
             "missing or malformed " + name + " observation")
    return tuple(map(int, line.split()[2:]))


def declaration(case, target, bundle, traces):
    path = bundle / "traces/k210-sky-glide-configuration.jsonl"
    evidence(path.is_file() and digest(path) == traces.get(path.stem), "missing target declaration")
    record = read_json(path)
    build = record["build"]
    evidence(target["environment"] == "physical-device" and target["board"] == record["board"]
             and record["board"] in case["boards"] and record["image_sha256"] == target["image_sha256"]
             and record["firmware_source_diff_sha256"] == target["firmware_source_diff_sha256"]
             and build["registry"]["firmware_image_sha256"] == target["image_sha256"]
             and build["limits"] == case["limits"] and record["execution"] == {
                 "foreground_native_slots": 1, "script_request_slots": 1, "core1_executor_slots": 1,
                 "services_core": 0, "script_core": 1}, "wrong firmware, configuration or concurrency limits")
    entries = {app["id"]: app for app in build["registry"]["entries"]}
    require(set(entries) == set(build["attestation"]["composition"]["enabled_apps"])
            and entries["buttons"]["limits"]["state_bytes"] == case["additional"]["state_bytes"],
            "the application registry and the tested state slot do not match")
    for app in entries.values():
        limits = app["limits"]
        require(0 < limits["state_bytes"] <= app["state_capacity_bytes"] <= limits["static_ram_bytes"]
                and all(0 < limits[key] <= 0xffffffff for key in
                        ("stack_bytes", "state_alignment", "tick_budget_us", "tick_interval_us", "render_budget_us")),
                "unbounded descriptor or insufficient state for " + app["id"])
    menu = target["launcher"]
    require(menu["pin_capacity"] == case["limits"]["launcher_pin_slots"]
            and menu["presentation_capacity"] == case["limits"]["launcher_presentation_slots"]
            and set(menu["builtin_ids"]) <= set(entries)
            and len(menu["builtin_ids"]) + menu["pin_capacity"] <= menu["presentation_capacity"],
            "all eligible menu entries must fit at maximum pin occupancy")
    return build


def check_identity(case, events, target, fixture_hash, bundle, traces):
    evidence(len(events) == 1 and events[0]["event"] == "resource_budgets", "need one physical trial")
    event = events[0]
    build = declaration(case, target, bundle, traces)
    proof = event["build"]
    board = event["board"]
    image = bundle / "traces" / (DEVICE + ".bin")
    evidence(board == target["board"] and proof["image_sha256"] == target["image_sha256"]
             and proof["firmware_source_diff_sha256"] == target["firmware_source_diff_sha256"]
             and proof["release_elf_sha256"] == build["registry"]["elf_sha256"]
             and proof["fixture_sha256"] == fixture_hash
             and proof["inputs"] == {f: digest(HERE / f) for f in INPUTS}
             and event["collector_sha256"] == digest(HERE / "resource_collect.py")
             and event["inventory_helper_sha256"] == digest(HERE / "admission_collect.py")
             and target["resource_budgets"] == {**proof, "collector_sha256": event["collector_sha256"],
                                                 "inventory_helper_sha256": event["inventory_helper_sha256"]}
             and image.is_file() and hashlib.sha256(image.read_bytes()).hexdigest() == proof["diagnostic_sha256"],
             "diagnostic, source or target not identified")
    for phase, suffix in (("before", ""), ("hello", "-q9"), ("after", "")):
        info = event[phase]
        evidence(info["board"] == board and info["protocol_version"] == 1 and info["filesystem_state"] == 5
                 and info["firmware_version"] == build["attestation"]["firmware_version"] + suffix,
                 "unexpected board, version or USERFS state at " + phase)
        require((info["max_payload"], info["upload_chunk"], info["name_max"], info["source_max"], info["file_max"])
                == (1024, 1016, 63, 65535, 262144), "HMPY limits disagree at " + phase)
    inventory = event["files_before"]
    evidence(type(inventory["count"]) is int and inventory["count"] >= 0
             and re.fullmatch("[a-f0-9]{64}", inventory["sha256"]), "missing USERFS inventory")
    require(event["files_after"] == inventory and event["restored_state"] == 0, "device not restored")
    return event


@lru_cache(maxsize=8)
def fill_crc(byte, size):
    return zlib.crc32(bytes([byte]) * size)


def contents(layout, extra):
    # Hash each allocation separately, including the full model tail, without
    # hashing any unclaimed padding or using the application's own result.
    if layout == 1:
        return (1, fill_crc(0x51, extra["frame_bytes"]), fill_crc(0x62, extra["png_bytes"]), 0, 0, 0)
    size = extra["small_frame_bytes"] if layout == 2 else extra["frame_bytes"]
    model = fill_crc(0x85, extra["model_bytes"]) if layout == 2 else 0
    return (layout, 0, 0, fill_crc(0x73, size), fill_crc(0x74, size), model)


def check_io(rows):
    evidence(len(rows) == 15, "missing HMPY or input queue samples")
    payload = bytes((3 + i*17) & 255 for i in range(1024))
    for i in range(3):
        expected = ((i, 1025, 26, 0, 0, 0, 0, 0, 0) if i == 1 else
                    (i, 1024, 0, 1049, 2, 100+i, 1024, zlib.crc32(payload), 0))
        require(values(rows[i], "WIRE", 9) == expected, "HMPY payload rejection or decoder reuse")
    require(values(rows[3], "LIMIT", 6) == (1, 0, 262144, 63, 1024, 1), "oversized file changed USERFS")
    require(values(rows[4], "INPUT", 4) == (0, 0, 0, 8), "input cursor admission")
    for i in range(1, 9):
        require(values(rows[i+4], "KEY", 4) == (0, i, i % 2, 0), "events lost before the ring filled")
    require(values(rows[13], "LAG", 4) == (-13, 9, 1, 9) and values(rows[14], "LAG", 4) == (0, 10, 0, 0),
            "lagging cursor did not report the gap or failed to resume")


def expected_output(trial, held, text):
    if trial == "STACK":
        match = re.fullmatch(rb"depth (\d+) maximum recursion depth exceeded\nrecovered 3\n", text)
        require(match and 1 < int(match[1]) < 192, "stack guard or continued execution not observed")
        return text
    if trial == "EXACT":
        return b"E"*4095 + b"\n"
    if trial == "WRAP":
        return b"0123456789abcdef"*273 + b"\n"
    if trial == "RPC":
        return b"reused 2\n"
    if held:
        return b'Traceback (most recent call last):\n  File "<stdin>", in <module>\nRuntimeError: binding busy\n'
    return b"full\npresented\n"


def check_output(rows, trial, held, run, size, mailbox):
    short = trial not in ("EXACT", "WRAP")
    evidence(len(rows) == 4 + int(short), "missing final output or mailbox observation")
    s = values(rows[0], "STATUS", 11)
    blocked = held and trial == "PANEL"
    require(s[1:3] == ((5, 4) if blocked else (4, 1)) and s[6] == 1 and s[10] == 0,
            "wrong terminal state or unreleased worker at " + trial)
    text = b""
    if short:
        raw = re.fullmatch(r"Q9 TEXT ((?:[0-9a-f]{2})*)\.", rows[2])
        evidence(raw, "missing stdout bytes")
        text = bytes.fromhex(raw[1])
    output = expected_output(trial, held, text)
    ring = output[-4096:]
    gap = len(output)-len(ring)
    crc = zlib.crc32(ring)
    require((not short or text == output) and s[3:6] == (len(ring), gap, size)
            and values(rows[1], "OUT", 7) == (len(ring), len(output), gap, crc, len(ring), crc, 0),
            f"lost data or incorrect drop count in {trial}")
    rpc = values(rows[-2], "RPC", 21)
    require(rpc[:4] == (run, 24576, 131072, 0) and rpc[18:] == (0, 0, mailbox),
            "different VM allocation, live ticket or overlay after retirement")
    tickets = {"STACK": 0, "EXACT": 0, "WRAP": 0, "RPC": 2, "PANEL": 1 if blocked else 4}[trial]
    require(rpc[16:18] == (tickets, tickets), "request was skipped, left pending or dispatched twice")
    if trial == "RPC":
        payload_crc = zlib.crc32(bytes((11+31*i) & 255 for i in range(mailbox)))
        require(rpc[4:16] == (1, 0, mailbox, 1, payload_crc, 3, payload_crc, 1, 4, 0, 1, 1),
                "mailbox overflow, rival effects or incomplete cancellation")
    else:
        require(not any(rpc[4:16]), "unexpected competing producer")
    return text


def check_device(case, events, target, fixture_hash, bundle, traces):
    event = check_identity(case, events, target, fixture_hash, bundle, traces)
    steps = iter(event["steps"])
    extra = case["additional"]
    address = generation = run = previous_time = 0
    stack_output = None

    def take(verb):
        step = next(steps, None)
        evidence(isinstance(step, dict) and step.get("command") == verb, "missing or reordered " + verb)
        rows = step["rows"]
        evidence(isinstance(rows, list) and rows and all(isinstance(row, str) for row in rows),
                 "missing UART rows at " + verb)
        if verb == "OPEN":
            require(rows == ["HKAPP OK"], "native app rejected")
        elif verb == "MENU":
            evidence(len(rows) == 1 and rows[0].startswith("[SHELL] screen MENU "), "missing menu return")
        else:
            evidence(rows[-1] == "Q9 END " + verb, "unterminated response to " + verb)
        return rows[:-1]

    def native(line, cycle, active, invalid=False):
        nonlocal address
        n = values(line, "NAT", 12)
        if not address:
            address = n[-1]
        expected = (-1 if invalid else 0, 1024, 1024, 1025, int(active), cycle, cycle-int(active),
                    cycle, 1024 if cycle else 0)
        require(n[:9] == expected and n[10:] == (0, address) and address > 0 and
                (0 < n[9] <= 1024 if active else n[9] == 0), "native state grew, leaked or was not cleared")

    def script(name, held):
        nonlocal run, previous_time, stack_output
        run += 1
        size = len(case["scripts"][name].encode())
        start = take(name)
        evidence(len(start) == 1, "missing script admission")
        require(values(start[0], "RUN", 2) == (1, size), "script was not admitted")
        last = None
        while True:
            rows = take("READ")
            evidence(rows, "missing interpreter observation")
            s = values(rows[0], "STATUS", 11)
            require(s[0] == run and s[5] == size and s[1] in (1, 2, 4, 5) and
                    previous_time < s[7] <= s[8] <= s[9] and 0 < s[9]-s[7] <= 7000000 and
                    0 <= s[3] <= 4096 and s[4] >= 0, "run identity, quota or time bounds changed")
            if last:
                require(s[9] == last[9] and s[8] >= last[8] and
                        (last[1] in (1, 2) or s[1:3] == last[1:3]), "lost terminal state while polling")
            last = s
            if len(rows) != 1:
                break
            require(s[6] == 0 or s[10] == 1 or s[1] in (1, 2), "missing terminal output")
        text = check_output(rows, name, held, run, size, case["boards"][event["board"]])
        native(rows[-1], cycle, True)
        if name == "STACK":
            require(stack_output is None or stack_output == text, "stack capacity changed after reuse")
            stack_output = text
        previous_time = s[8]

    take("MENU")
    for cycle in range(1, case["repeat"]+1):
        rows = take("INVALID")
        evidence(len(rows) == 1, "oversize descriptor not observed")
        native(rows[0], cycle-1, False, invalid=True)
        take("OPEN")
        rows = take("NATIVE")
        evidence(len(rows) == 1, "no live state observation")
        native(rows[0], cycle, True)
        check_io(take("IO"))
        script("PANEL", False)
        for layout, verb in enumerate(("SCR", "MODEL", "FULL"), 1):
            acquired = take(verb)
            evidence(len(acquired) == 2, "workspace admission unobserved at " + verb)
            if layout == 1:
                scr = values(acquired[0], "SCR", 12)
                require(scr[3] > generation and scr == (0, 1, extra["frame_bytes"], scr[3], 0, 0, 0,
                        0, 0, extra["png_bytes"], extra["frame_bytes"], 0), "scratch or PNG admission conflict")
                generation = scr[3]
            else:
                size = extra["small_frame_bytes"] if layout == 2 else extra["frame_bytes"]
                tail = (extra["model_bytes"], 2*size) if layout == 2 else (0, 0)
                require(values(acquired[0], "CAM", 15) == (layout, 0, 0, 1, size, 0, size, 0, *tail, 0, 0, 0, 0,
                                                          extra["frame_alignment"]),
                        "incorrect frame slot, model reservation, stride or overlap at " + verb)
            expected = contents(layout, extra)
            require(values(acquired[1], "CRC", 6) == expected, "buffer mismatch at admission")
            if layout == 1:
                for name in case["trials"][:-1]:
                    script(name, True)
            script("PANEL", True)
            released = take("FREE")
            evidence(len(released) == 2, "missing resource release")
            require(values(released[0], "CRC", 6) == expected, "competing request changed held bytes")
            require(values(released[1], "FREE", 7) == (layout, int(layout == 1), 0, 0, 0, 0, 0),
                    "failed workspace release at " + verb)
            script("PANEL", False)
        take("MENU")
        rows = take("NATIVE")
        evidence(len(rows) == 1, "missing state cleanup")
        native(rows[0], cycle, False)
    evidence(next(steps, None) is None, "unexpected extra commands")


def check_host(case, events, target, fixture_hash, bundle, traces):
    evidence(len(events) == 1 and events[0]["event"] == "resource_host", "need staged host observations")
    event = events[0]
    board = target["board"]
    build = declaration(case, target, bundle, traces)
    display = event["display"]
    planes = read_json(ROOT / "conformance/fixtures/plane_claims.json")
    evidence(event["board"] == board and event["image_sha256"] == target["image_sha256"]
             and event["release_elf_sha256"] == build["registry"]["elf_sha256"]
             and event["fixture_sha256"] == fixture_hash and event["backend"] == "littlefs-ram-flash"
             and event["sources"] == {key: digest(src) for key, src in SOURCES.items()}
             and event["support"] == {key: digest(ROOT / key) for key in SUPPORT}
             and display["backend"] == "host-k210-simulated-lcd-and-clock" and display["compiler"]
             and display["sources"] == {key: digest(ROOT / key) for key in planes["host_sources"]}
             and display["support"] == {key: digest(ROOT / key) for key in planes["host_support"]}
             and display["board_config_sha256"] == planes["board_config_sha256"][board]
             and all(re.fullmatch("[a-f0-9]{64}", data["executable_sha256"]) for data in (event, display)),
             "staged source, backend or board mismatch")
    width, height = planes["dimensions"][board]
    fs = ["STORE 4 0 262144 63 1024"]
    lcd = [f"DISPLAY 0 0 {width} {height} 256 1024 8 1 128"]
    for cycle in range(case["repeat"]):
        crc = zlib.crc32(bytes((13*i + cycle + 7) & 255 for i in range(256))*1024)
        fs += [f"DENY {cycle} 1 1 0 0", f"FILE {cycle} 0 {2*cycle+1} 10 0 12 11 10 0 0 256 262144 12 0 1",
               f"VERIFY {cycle} 0 {2*cycle+2} 0 0 0 262144 0 262144 {crc} 1"]
        lcd += [f"VIEW {cycle} 0 {width} {height} -6 0 {113+cycle}"]
        lcd += [f"DIRTY {cycle} {i} {0 if i<8 else -14} {113+cycle}" for i in range(9)]
        lcd += ["ABORT 0 0 0 0"]
    lcd += ["CLOSE 0"]
    for raw, expected, label in ((event["lines"], fs, "file upload"), (display["lines"], lcd, "display capacity")):
        evidence(isinstance(raw, list) and len(raw) == len(expected), "incomplete " + label + " trial")
        for index, (actual, wanted) in enumerate(zip(raw, expected, strict=True)):
            require(actual == wanted, f"{label} observation {index} violates the declared limit or reuse rule")
