"""Verify an edited Display program and real native Sky Glide LCD shadow frames."""

from __future__ import annotations

import base64
import hashlib
import re
import struct
import zlib

from conformance.oracle.dual_execution import IncompleteDualExecutionTrace as Incomplete


OBSERVATION = "k210-display-dual-execution"


def check_frame(event: dict, fixture: dict, board: str, image: str) -> None:
    if event["image_sha256"] != image or event["app"] != fixture["native_app"]:
        raise Incomplete("the native application or firmware identity differs")
    if event["launch"] != "HKAPP OK" or not re.fullmatch(r"\[SHELL\] screen MENU .*", event["stopped"]):
        raise ValueError("native Sky Glide did not launch and return to the menu")
    width, height = fixture["dimensions"][board]
    size = 54 + 3 * width * height
    if event["header"] != f"HKSHOT BEGIN BMP24 {width} {height} {size}":
        raise ValueError("the LCD shadow frame geometry differs from the board")
    try:
        decoder = zlib.decompressobj()
        data = decoder.decompress(base64.b64decode(event["bmp_zlib"], validate=True), size + 1)
    except (ValueError, zlib.error) as exc:
        raise Incomplete("invalid frame encoding") from exc
    if (len(data) != size or not decoder.eof or decoder.unused_data or data[:2] != b"BM"
            or event["footer"] != f"HKSHOT END {zlib.crc32(data):08X}"):
        raise Incomplete("truncated or corrupt HKSHOT payload")
    offset, dib, w, h, planes, bpp, compression = struct.unpack_from("<IIiiHHI", data, 10)
    if (offset, dib, w, abs(h), planes, bpp, compression) != (54, 40, width, height, 1, 24, 0):
        raise ValueError("invalid native screenshot format")
    for x, y, value in fixture["scene_rgb565"]:
        row = height - 1 - y if h > 0 else y
        pos = offset + 3 * (width * row + x + (width - 240) // 2)
        b, g, r = data[pos:pos + 3]
        if ((r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)) != int(value, 16):
            raise ValueError(f"Sky Glide ready scene differs at ({x}, {y})")


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if [event["event"] for event in events] != [
        "dual_execution_context", "display_script_run", "display_script_run",
        "installed_display", "native_only_display", "dual_execution_restored",
    ]:
        raise Incomplete("need two program revisions, installed and native-only frames and restoration")
    context, first, second, installed, native, restored = events
    board, build, hello = target["board"], target["dual_execution"], context["hello"]
    if (context["fixture_sha256"] != fixture_sha or context["board"] != board or hello["board"] != board
            or build["workload"] != fixture["native_app"] or build["image_sha256"] != target["image_sha256"]
            or build["native_only_sha256"] == build["image_sha256"]
            or build["elf_sha256"] == build["native_only_elf_sha256"]
            or any(not re.fullmatch("[0-9a-f]{64}", build[k]) for k in (
                "image_sha256", "elf_sha256", "native_only_sha256", "native_only_elf_sha256"))
            or any(context.get(k) != v for k, v in build.items())):
        raise Incomplete("Display trials do not identify the same build and distinct native-only control")
    bits = fixture["hmpy_required_bits"]
    if (hello["filesystem_state"] != 5 or hello["protocol_version"] != fixture["hmpy_version"]
            or hello["capabilities"] & bits != bits or build["app_sdk_version"] != fixture["app_sdk_version"]
            or set(build["symbols"]) != set(fixture["native_symbols"] + fixture["script_symbols"])
            or not {fixture["native_app"], "micropython"} <= set(build["native_registry_ids"])
            or set(build["native_only_entries"]) != set(fixture["native_symbols"])
            or fixture["native_app"] not in build["native_only_registry_ids"]
            or "micropython" in build["native_only_registry_ids"]
            or build["native_only_symbols"] != {"micropython-core": [], "runtime": [], "protocol": [], "storage": []}):
        raise ValueError("invalid versions, entry points or native-only control")
    if first["script"] != second["script"] or not 0 < first["run_id"] < second["run_id"]:
        raise Incomplete("the same edited program did not run twice")
    for event, side in zip((first, second), fixture["sides"], strict=True):
        source = fixture["source_template"].replace("@SIDE@", str(side)).encode("ascii")
        if event["source_sha256"] != hashlib.sha256(source).hexdigest() or event["roi_side"] != side:
            raise Incomplete("the read-back program differs from the specified edit")
        status = event["status"]
        if (status["run_id"], status["runtime_state"], status["exit_reason"], status["source_bytes"]) != (
                event["run_id"], 4, 1, len(source)):
            raise ValueError("the Display program did not terminate normally")
        lines = [s for s in event["stdout"].splitlines() if re.fullmatch(r"PPA DISPLAY(?: \d+){8}", s)]
        if len(lines) != 1:
            raise Incomplete("missing Display and interpreter observations")
        actual, w, h, start, finish, *mp = map(int, lines[0].split()[2:])
        if (actual != side or [w, h] != fixture["dimensions"][board] or mp != fixture["micropython_version"]
                or not 0 < start < finish):
            raise ValueError("Display extent, clock progress, edit or interpreter version differs")
    check_frame(installed, fixture, board, build["image_sha256"])
    check_frame(native, fixture, board, build["native_only_sha256"])
    if (restored["userfs_restored"] is not True
            or any(hello[k] != restored["hello"][k] for k in ("board", "firmware_version", "filesystem_state"))
            or context["status"]["runtime_state"] in {1, 2, 3} or restored["status"]["runtime_state"] in {1, 2, 3}):
        raise ValueError("the original files or normal boot state were not restored")
