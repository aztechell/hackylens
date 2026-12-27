"""Build a reversible diagnostic variant of an identified K210 image."""

from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time
from unittest.mock import patch

from conformance.runner.run import ROOT, read_json
from tools import build_firmware


STARTUP = "firmware/src/runtime/firmware_startup.c"
CONFIG = "hk_config.h"


def load_ram(port: str, board: str, image: Path, log: Path) -> None:
    from tools import object_gate_ram, uart_logger_fixture
    from sky_glide_bench import lines_until, send

    with log.open("w", encoding="utf-8") as output, redirect_stdout(output):
        if board == "huskylens-sen0305":
            with patch.object(object_gate_ram, "send", lambda link, _: send(link, "HKPING")), \
                    patch.object(object_gate_ram, "lines_until", lambda link, _, timeout: lines_until(link, "HKPONG", timeout)):
                object_gate_ram.load_sen(port, image, 460800)
        elif board == "sipeed-maix-cube":
            uart_logger_fixture.load_cube(port, image)
        else:
            raise ValueError(f"unknown K210 RAM loader for {board}")


def binary_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def patch_text(path: Path, old: str, new: str) -> None:
    source = path.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise ValueError(f"{path}: expected exactly one diagnostic insertion point")
    path.write_text(source.replace(old, new), encoding="utf-8")


def build_diagnostic(records: Path, output: str, sources: tuple[str, ...], instrument, suffix: str) -> dict:
    identity = read_json(records / "image.json")
    image = Path(identity["image"])
    elf = Path(identity["elf"])
    stage = build_firmware.find_sdk() / "src" / elf.name
    raw = elf.with_suffix(".bin")
    build_command = ["cmake", "--build", str(elf.parent), "--parallel", "3"]
    image_sha = binary_digest(image)
    if image_sha != identity["image_sha256"]:
        raise ValueError("the recorded installed image hash changed")
    release = subprocess.run(build_command, cwd=ROOT, check=False)
    if release.returncode or not raw.is_file() or binary_digest(raw) != image_sha:
        # Regenerate all objects if the incremental build reused diagnostic sources.
        subprocess.run([*build_command, "--clean-first"], cwd=ROOT, check=True)
    if binary_digest(raw) != image_sha:
        raise ValueError("staged release build does not match the recorded installed image")
    originals = {path: path.read_bytes() for path in (elf, raw, *(stage / name for name in (*sources, STARTUP, CONFIG)))}
    version = read_json(image.with_suffix(".attestation.json"))["firmware_version"]
    diagnostic = records / output
    # GNU Make on Windows can compare timestamps with whole-second precision.
    # Keep the staged edits newer than the release objects, then do the same
    # for the restored sources so the next probe cannot reuse these objects.
    def next_build_second() -> None:
        if os.name == "nt":
            time.sleep(1.05)

    try:
        next_build_second()
        instrument(stage)
        patch_text(stage / STARTUP, "    autostart_controller_start();",
                   "    /* The diagnostic starts from the menu. */")
        patch_text(stage / CONFIG, f'#define HACKYLENS_VERSION "{version}"',
                   f'#define HACKYLENS_VERSION "{version + suffix}"')
        subprocess.run(build_command, cwd=ROOT, check=True)
        shutil.copyfile(raw, diagnostic)
        return {"image_sha256": image_sha, "release_elf_sha256": hashlib.sha256(originals[elf]).hexdigest(),
                "diagnostic_sha256": binary_digest(diagnostic)}
    finally:
        next_build_second()
        for path, data in originals.items():
            path.write_bytes(data)
