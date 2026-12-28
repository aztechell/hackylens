"""PPA-10. Exclusion, compatible borrows and retirement on an identified K210."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import struct
from zlib import crc32

from conformance.oracle import lights_correspondence, plane_claims
from conformance.runner.run import ROOT, digest, read_json


EXCLUSION = "k210-ownership-exclusion"
LIFETIME = "k210-ownership-lifetime"
HERE = ROOT / "conformance/adapters/k210"
ROUTES = ROOT / "conformance/fixtures/ownership_routes.json"
CONTRACT = ROOT / "docs/implementation/K210_OWNERSHIP.md"
INPUTS = ("ownership_build.py", "ownership_native.c", "ownership_probe.c", "ownership_audio.c",
          "lights_correspondence_pwm.c", "diagnostic.py")
EXTRA = (HERE / "ownership_collect.py", HERE / "ownership_evidence.py", CONTRACT,
         *(HERE / name for name in INPUTS))
SENSOR = "huskylens-sen0305"
CUBE = "sipeed-maix-cube"
DEVICE_TRACES = {SENSOR: ("k210-camera-shared-authority", "k210-dvp-retirement", "k210-kpu-dma5-quarantine"),
                 CUBE: ("k210-cube-audio-dma-retirement",)}
BASE_TRACES = ("k210-progress-bounds", "k210-budget-host", "k210-native-wakeup-slots",
               "k210-display-dual-execution", "k210-time-correspondence", "wdt1-pinned-script-recovery",
               "wdt1-deadline-recovery", "native-and-script-share-exclusive-light-authority")


class IncompleteOwnershipTrace(ValueError):
    """The two routes or the scope under test could not be established."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def identified(condition: bool, message: str) -> None:
    if not condition:
        raise IncompleteOwnershipTrace(message)


def domain(case: dict, board: str) -> dict:
    return {"workload": case["workload"], "resources": [*case["resources"], case["boards"][board]["additional"]],
            "contract_sha256": digest(CONTRACT)}


def paired_traces(case: dict, board: str) -> tuple[str, ...]:
    return (*case["mandatory_traces"], *BASE_TRACES, *DEVICE_TRACES[board])


def routes(board: str, *, include_addresses: bool = False) -> dict:
    profile = read_json(ROUTES)
    selected = {k: profile[k] for k in ("routes", "bindings", "image_base")}
    for caller, callees in profile[board]["routes"].items():
        selected["routes"].setdefault(caller, []).extend(callees)
    selected["addresses"] = {**profile["addresses"], **profile[board]["addresses"]}
    if include_addresses:
        for symbol, callers in selected["addresses"].items():
            for caller in callers:
                selected["routes"].setdefault(caller, []).append(symbol)
    return selected


def check_routes(event: dict, board: str, image: bytes) -> None:
    case = routes(board)
    plane_claims.check_release(case, event, image)
    for caller in ("claim_lights", "camera_lights_acquire"):
        sites = event["sites"][caller]
        require(max(sites["settings_lights_conflict"]) < min(sites["settings_lights_suspend"])
                < min(sites["hk_lights_open"]), f"{caller}: handoff precedes conflict check")
    # Several C files have a static s_owner. Resolve the actual address in each
    # route instead of inferring sharing from the symbol spelling.
    base = case["image_base"]
    for name, callers in case["addresses"].items():
        kind = "t" if name == "claim_lights" else "b"
        size = 8 if name == "s_owner" and board == SENSOR else 4
        candidates = {addr for addr, length, section in event["symbols"][name]
                      if section == kind and (length == size if kind == "b" else length > 0)}
        observed = set()
        for caller in callers:
            matches = event["symbols"][caller]
            identified(len(matches) == 1, f"ambiguous {caller}")
            start, length, _ = matches[0]
            found = set()
            for site in event["sites"][caller][name]:
                offset = site - 4 - base
                identified(start <= site - 4 and site + 4 <= start + length and site % 2 == 0
                           and 0 <= offset <= len(image) - 8, f"invalid address site in {caller}")
                high, low = struct.unpack_from("<II", image, offset)
                reg = (high >> 7) & 31
                # Only AUIPC + ADDI yields an address here. Ignore stores to it.
                if (high & 127) == 0x17 and (low & 0x707f) == 0x13 and reg and reg == (low >> 15) & 31:
                    upper = (high & 0xfffff000) - ((high >> 31) << 32)
                    lower = (low >> 20) - ((low >> 31) << 12)
                    found.add(site - 4 + upper + lower)
            identified(len(found) == 1, f"{caller}: missing or ambiguous reference to {name}")
            observed.update(found)
        require(len(observed) == 1 and observed <= candidates, f"routes disagree on the address of {name}")


def observe(case: dict, events: list[dict], manifest: dict, fixture_sha: str, bundle: Path) -> dict:
    identified(len(events) == 1 and events[0]["event"] == "resource_ownership", "need one ownership trial")
    event, target = events[0], manifest["target"]
    proof, board = event["build"], target["board"]
    traces = bundle / "traces"
    identified(board in DEVICE_TRACES and target["resource_ownership"] == domain(case, board)
               and proof["board"] == board and event["revision"] == manifest["implementation_revision"]
               and proof["firmware_source_diff_sha256"] == target["firmware_source_diff_sha256"]
               and proof["image_sha256"] == event["image_sha256"] == target["image_sha256"]
               and proof["fixture_sha256"] == fixture_sha and event["routes_sha256"] == digest(ROUTES)
               and proof["inputs"] == {name: digest(HERE / name) for name in INPUTS}
               and event["collector_sha256"] == digest(HERE / "ownership_collect.py")
               and event["adapter_sha256"] == digest(HERE / "ownership_evidence.py"),
               "unidentified build, contract, collector or instrumentation")
    instrumented = ["firmware/src/controllers/debug_controller.c", "firmware/src/apps/buttons/buttons_app.c",
                    "platforms/k210/hal/hal_pwm.c"]
    if board == CUBE:
        instrumented += ["firmware/generated/app_registry/registry.c", "platforms/k210/hal/hal_audio.c",
                         "firmware/src/services/audio_service.c"]
    identified(proof["instrumented"] == instrumented, "unexpected diagnostic edits")
    identified(set(event["paired"]) == set(paired_traces(case, board)), "incomplete ownership coverage")
    for name, expected in event["paired"].items():
        path = traces / (name + ".jsonl")
        identified(path.is_file() and digest(path) == manifest["traces_sha256"].get(name) == expected,
                   f"{name}: missing or substituted corroborating evidence")
    image = traces / "k210-plane-image.bin"
    diagnostic = traces / "k210-ownership.bin"
    identified(image.is_file() and diagnostic.is_file() and sha256(image.read_bytes()).hexdigest()
               == proof["image_sha256"] != proof["diagnostic_sha256"] == sha256(diagnostic.read_bytes()).hexdigest(),
               "ownership observation needs distinct verified release and diagnostic images")
    boundary = read_json(traces / "k210-public-service-boundary.jsonl")["full"]
    declaration = read_json(traces / "k210-sky-glide-configuration.jsonl")
    authority = read_json(traces / "k210-display-time-authority.jsonl")
    identified(proof["release_elf_sha256"] == boundary["elf_sha256"] == target["dual_execution"]["elf_sha256"]
               == declaration["build"]["registry"]["elf_sha256"] == authority["release_elf_sha256"]
               and boundary["image_sha256"] == declaration["image_sha256"] == authority["image_sha256"]
               == target["image_sha256"], "release and resource evidence come from different builds")
    boot = event["boot"]
    mode = 0 if board == SENSOR else 2
    payload = struct.pack("<BI", mode, image.stat().st_size) + image.read_bytes()
    identified(boot["board"] == board and boot["io_mode"] == mode and boot["image_sha256"] == target["image_sha256"]
               and boot["payload_sha256"] == sha256(payload + sha256(payload).digest()).hexdigest(),
               "board-specific K210 boot payload differs from flash readback")
    require(boot["outside_unchanged"] is True and boot["restored_state"] == 0
            and boot["files_after"] == event["original"], "installation changed a peer scope")
    for name in ("k210-admission-stop", "k210-resource-budgets"):
        neighbor = read_json(traces / (name + ".jsonl"))
        identified(neighbor["board"] == board and neighbor["build"]["image_sha256"] == target["image_sha256"]
                   and neighbor["files_before"] == event["original"], "inconsistent inventory or board")
        require(neighbor["files_after"] == event["final"] and neighbor["restored_state"] == 0,
                f"{name}: trial did not restore the original files and state")
    return event


def check_workspace(case: dict, event: dict, audio: bool) -> None:
    size, extent = case["frame_bytes"], case["checked_bytes"]
    first, second = case["seeds"]
    require(event["take"] == [f"Q10TAKE {first} 1 1 {size}", "Q10AUX 1"],
            "frame scratch and PNG prefix were not independently claimable")
    require(event["next"] == [f"Q10TAKE {second} 1 2 {size}", "Q10NEXT 1 0 0 0"],
            "stale or repeated return affected the next workspace generation")
    require(event["free"] == "Q10FREE 1 1 2 0 1 1 1", "camera/PNG/scratch reclamation failed")
    png = bytes((13 * i + 71) & 255 for i in range(extent))
    snapshots = {}
    for generation, seed in enumerate(case["seeds"], 1):
        frame = bytes((37 * i + seed) & 255 for i in range(extent))
        snapshots[generation] = (f"Q10CHECK {generation} {size} 0 0 0 0 0 0 "
                                 f"{seed} {frame[-1]} {crc32(frame)} {crc32(png)}")
    early = ("before", "native_live", "native_stop", "hold", "fault", "expire")
    late = ("new_owner", "native_first", "script_first") if audio else ("new_owner",)
    identified(set(event["checks"]) == set(early + late), "missing or unexpected workspace phases")
    for name in early + late:
        require(event["checks"][name] == snapshots[1 if name in early else 2],
                f"{name}: overlapping camera/frame/PNG claim, lost lease or changed data")
    require(event["script"]["hold"]["live"] == snapshots[1], "live script displaced the frame lease")


def check_scripts(case: dict, runs: dict, audio: bool) -> None:
    exits = {"hold": (0, 2), "fault": (5, 4), "expire": (0, 3)}
    if audio:
        exits.update(warm=(4, 1), native_first=(5, 4), script_first=(4, 1))
    identified(set(runs) == set(exits), "incomplete script matrix")
    previous = 0
    for name, expected in exits.items():
        trial = runs[name]
        source = case["scripts"][name].encode("ascii")
        limit = case["limits_ms"].get(name, case["audio_trial_ms"])
        identified(trial["uploaded"] == sha256(source).hexdigest() and trial["limit_ms"] == limit,
                   f"{name}: script or deadline differs from the fixture")
        number = trial["run_id"]
        identified(number > previous, f"{name}: run reused or out of order")
        previous = number
        end = trial["terminal"]
        for status in ([trial["active"], trial["before_stop"], end] if name == "hold" else [end]):
            identified(status["run_id"] == number and status["source_bytes"] == len(source)
                       and status["output_dropped"] == 0, f"{name}: ambiguous script identity or output loss")
            require(status["filesystem_state"] == 5 and status["filesystem_error"] == 0,
                    f"{name}: filesystem error")
        require((end["runtime_state"], end["exit_reason"]) == expected, f"{name}: lost terminal cause")
        lines = trial["output"]
        if name == "hold":
            active, live = trial["active"], trial["before_stop"]
            require(all(s["runtime_state"] == 2 and s["exit_reason"] == 0 for s in (active, live))
                    and active["started_us"] == live["started_us"]
                    and active["deadline_us"] == live["deadline_us"]
                    and active["heartbeat_us"] <= live["heartbeat_us"] < live["deadline_us"]
                    and trial["started"] == lines == ["Q10 HELD"], "script not live across competing claim")
        elif name == "fault":
            require(lines[-1:] == ["RuntimeError: Q10 deliberately stopped"], "wrong exception origin")
        elif name == "expire":
            require(lines[:1] == ["Q10 WAIT"], "expiry before the intended claim")
        elif name == "warm":
            require(lines == ["Q10 WARM"], "playback unavailable before competition")
        elif name == "native_first":
            require(lines[:1] == ["Q10 TRY"] and lines[-1:] == ["RuntimeError: binding busy"]
                    and "Q10 UNEXPECTED" not in lines, "script bypassed native playback")
        elif name == "script_first":
            require(lines[:1] == ["Q10 BEGIN"] and lines[-1:] == ["Q10 FINISHED"],
                    "native peer interrupted script playback")
        if name in ("hold", "fault", "expire"):
            require(trial["retry"] == "Q10RETRY 0 0", f"{name}: Lights not reusable")
            require(trial["camera_retry"] == "Q10CAM 16 0 1 0 1 32",
                    f"{name}: camera Lights failed to acquire and restore both channels")


def check_audio(case: dict, runs: dict) -> None:
    # Each mono sample produces two zero DMA words. Recompute the diagnostic FNV-1a value.
    signature = (2166136261 * pow(16777619, case["playback_bytes"], 2**32)) & 0xffffffff
    for count, name, owner, rival, result in ((1, "native_first", 4, 3, 1), (2, "script_first", 3, 4, -6)):
        trial = runs[name]
        identified(trial["arm"] == "Q10ARM OK" and trial["launch"] == "HKAPP OK",
                   f"{name}: native timer was not launched")
        require(trial["native"] == f"Q10NATIVE {count + 1} 2 {result} 0", f"{name}: native audio result")
        expected = (f"Q10AUDIO {count} {owner} {rival} {owner} 1 1 -6 -10 0 -6 "
                    f"{signature} {signature} 0 0 0")
        require(trial["audio"] == expected, f"{name}: DMA owner, buffer, activity or retirement changed")


def check_lifetime(case: dict, event: dict, board: str) -> None:
    audio = case["boards"][board]["audio"]
    for phase, version in (("before", "1.0.0"), ("diagnostic", "1.0.0-q10-owners"), ("after", "1.0.0")):
        hello = event[phase]
        identified(hello["board"] == board and hello["firmware_version"] == version,
                   f"{phase}: unexpected board or boot image")
        require(hello["boot_flags"] == 0 and hello["filesystem_state"] == 5 and hello["runtime_state"] == 0,
                f"{phase}: unexpected boot or runtime state")
    require(event["idle"] == 0 and event["original"] == event["final"], "USERFS or final runtime changed")
    check_workspace(case, event, audio)
    runs = event["script"]
    check_scripts(case, runs, audio)
    if audio:
        check_audio(case, runs)


def check_exclusion(case: dict, event: dict, board: str) -> None:
    runs = event["script"]
    native, hold = event["native_light"], runs["hold"]
    expected = f"Q10NATIVE 4 2 {case['conflict_result']} {case['permitted_conflict_pwm_writes']}"
    require(hold["joint"] == expected, "mixed native claim changed PWM or did not report busy")
    require(native["result"] == "Q10NATIVE 1 2 0 0" and native["retry"] == "Q10RETRY 0 0",
            "native Lights session did not acquire, set and release")
    require(native["camera_retry"] == "Q10CAM 16 0 1 0 1 32", "camera Lights retry after native stop")
    for owner, trial in (("native", native), ("script", hold)):
        identified(trial["arm"] == "Q10ARM OK" and trial["launch"] == "HKAPP OK"
                   and trial["close"].startswith("[SHELL] screen MENU "), f"{owner}: Buttons incomplete")
        before, after, result = trial["diagnostic"]
        require(before == after and result == "Q10LIGHT -6 -6 0 0 0 -7 -7 0 -8",
                f"{owner}: partial grant, wrong-owner mutation or stale access")
        require(trial["camera_conflict"] == "Q10CAM 0 1 0 0 1 0",
                f"{owner}: camera Lights disturbed an existing owner or wrote PWM on rejection")
        lights_correspondence.check_pwm(before, (case["illumination_percent"], 0, 0, 0),
                                        board == "sipeed-maix-cube", owner)
    if case["boards"][board]["audio"]:
        check_audio(case, runs)


def check_live(case: dict, event: dict, board: str) -> None:
    check_exclusion(case, event, board)
    check_lifetime(case, event, board)
