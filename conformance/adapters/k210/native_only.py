"""Build the native-only structural control for an identified full K210 image."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
from pathlib import Path
import re
import subprocess
import time

from conformance.adapters.k210.diagnostic import binary_digest, load_ram
from conformance.adapters.k210.launcher_probe import BOARDS, files, restore, session, write_json
from conformance.adapters.k210.registry_elf import inspect
from conformance.runner.run import ROOT, read_json
from tools import build_firmware, check_firmware_symbols

import hkflash
from sky_glide_bench import command


SOURCE_PATHS = ("firmware", "sdk", "boards", "platforms", "tools", "VERSION")
COLOR_INFO = r"HKCOLORINFO active=1 displayed=(\d+) seq=(\d+) width=(\d+) height=(\d+) .*"


def build(records: Path) -> None:
    full = read_json(records / "image.json")
    board_id = full["board"]
    if board_id not in BOARDS or binary_digest(Path(full["image"])) != full["image_sha256"]:
        raise ValueError("invalid full K210 target identity")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    patch = subprocess.check_output(["git", "diff", "--binary", "HEAD", "--", *SOURCE_PATHS], cwd=ROOT)
    if revision != full["revision"] or hashlib.sha256(patch).hexdigest() != full["firmware_source_diff_sha256"]:
        raise ValueError("native-only sources differ from the identified full K210 target")
    board = build_firmware.load_board(board_id)
    board = replace(board, data={**board.data, "releaseable": False})
    toolchain = build_firmware.find_toolchain_bin()
    sdk = build_firmware.find_sdk()
    if not toolchain or not sdk:
        raise RuntimeError("the installed K210 SDK and toolchain are required")
    board_build = ROOT / "build" / board_id
    full_elf = Path(full["elf"])
    project = full_elf.name + "_native"
    build_dir = full_elf.parent.name + "-native-only"
    output = Path(full["image"]).stem + "-native-only.bin"
    build_firmware.TARGETS["full"].update(project=project, build_dir=build_dir, output=output)
    composition = build_firmware.select_services(board, {"micropython"}, {"color-tracker", "object-gate"}, set())
    canonical = {board_build / name: (board_build / name).read_bytes()
                 for name in ("composition.json", "capabilities.json")}
    try:
        build_firmware.service_bindings.write_artifacts(composition, board_build)
        image = build_firmware.build_target("full", board, sdk, toolchain, set(composition.disabled_apps),
                                            list(composition.exclusions), composition)
    finally:
        for path, data in canonical.items():
            path.write_bytes(data)

    elf = board_build / build_dir / project
    selected = check_firmware_symbols.read_symbols(elf)
    groups = check_firmware_symbols.verify(selected, "absent")
    required = {"hk_generated_app_color_tracker", "hk_app_camera_acquire", "hk_app_camera_present"}
    if not required <= selected:
        raise ValueError("the native-only control lacks the linked Camera application or SDK calls")
    objdump = next(toolchain.glob("riscv64-unknown-elf-objdump*"))
    registry = inspect(elf, image.with_suffix(".attestation.json"), str(objdump))
    image_sha = binary_digest(image)
    if registry["firmware_image_sha256"] != image_sha:
        raise ValueError("the native-only registry does not refer to the built raw image")
    write_json(records / "native-only.json", {
        "board": board_id, "revision": revision, "firmware_source_diff_sha256": full["firmware_source_diff_sha256"],
        "full_image_sha256": full["image_sha256"], "image": str(image), "elf": str(elf), "image_sha256": image_sha,
        "interpreter_symbols": groups, "camera_symbols": sorted(required), "registry": registry,
    })


def observe_camera(link) -> dict:
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    launch = command(link, "HKAPP color-tracker", r"HKAPP (OK|ERROR)")[-1]
    if launch != "HKAPP OK":
        raise RuntimeError("the native Color Tracker did not launch")
    samples = []
    try:
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and len(samples) < 2:
            response = command(link, "HKCOLORINFO", r"HKCOLORINFO active=.*")[-1]
            match = re.fullmatch(COLOR_INFO, response)
            if match:
                displayed, seq, width, height = map(int, match.groups())
                if displayed and (not samples or displayed > samples[-1]["displayed"]):
                    samples.append({"displayed": displayed, "sequence": seq, "dimensions": [width, height]})
            time.sleep(0.15)
    finally:
        command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    stopped = command(link, "HKCOLORINFO", r"HKCOLORINFO active=.*")[-1]
    return {"launch": launch, "samples": samples, "stopped": stopped}


def smoke(records: Path, port: str) -> None:
    full = read_json(records / "image.json")
    native = read_json(records / "native-only.json")
    board = full["board"]
    image = Path(native["image"])
    full_image = Path(full["image"])
    if (native["board"] != board or native["full_image_sha256"] != full["image_sha256"]
            or native["image_sha256"] != binary_digest(image) or binary_digest(full_image) != full["image_sha256"]):
        raise ValueError("native-only and installed full image identities differ from their records")
    version = read_json(full_image.with_suffix(".json"))["firmware_version"]
    with session(port, board, version) as (client, _):
        original = files(client)
    observation = {"board": board, "native_image_sha256": native["image_sha256"],
                   "full_image_sha256": full["image_sha256"]}
    try:
        load_ram(port, board, image, records / "native-only-ram.log")
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200) as link:
            observation.update(observe_camera(link))
    finally:
        restore(port, board)
        with session(port, board, version) as (client, _):
            observation["userfs_restored"] = files(client) == original
        write_json(records / "native-only-camera.json", observation)
    if (len(observation["samples"]) != 2 or observation["stopped"] != "HKCOLORINFO active=0"
            or not observation["userfs_restored"]):
        raise RuntimeError("native-only camera, stop or restoration was not observed")
    print(f"{board}: native Camera presented advancing frames without MicroPython", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--port")
    args = parser.parse_args()
    if args.port:
        smoke(args.records, args.port)
    else:
        build(args.records)


if __name__ == "__main__":
    main()
