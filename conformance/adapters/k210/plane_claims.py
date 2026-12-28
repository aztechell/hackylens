"""Collect release ELF call sites and host K210 plane arbitration observations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from conformance.adapters.k210.diagnostic import binary_digest
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware, check_firmware_symbols

FIXTURE = ROOT / "conformance/fixtures/plane_claims.json"
HARNESS = Path(__file__).with_suffix(".c")


def linked_sites(elf: Path, case: dict) -> tuple[dict, dict]:
    nm = check_firmware_symbols.find_nm()
    objdump = nm.with_name(nm.name.replace("-nm", "-objdump"))
    names = set(case["routes"])
    for group in (*case["routes"].values(), *case["bindings"].values()):
        names.update(s for s in group if isinstance(s, str))
    symbols = {}
    raw = subprocess.check_output([str(nm), "-S", "--defined-only", str(elf)], text=True)
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) == 4 and fields[-1] in names:
            address, size, kind, name = fields
            symbols.setdefault(name, []).append([int(address, 16), int(size, 16), kind])
    sites = {name: {} for name in case["routes"]}
    # Take only locations from objdump. The oracle resolves each target using
    # the hashed installed image, regardless of the printed operand.
    proc = subprocess.Popen([str(objdump), "-d", str(elf)], stdout=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    with proc:
        caller = ""
        for line in proc.stdout:
            if line.endswith(">:\n") and "<" in line:
                caller = line.split("<", 1)[1][:-3]
            elif caller in sites and "<" in line:
                callee = line.rsplit("<", 1)[1].split(">", 1)[0]
                if callee in case["routes"][caller]:
                    sites[caller].setdefault(callee, []).append(int(line.split(":", 1)[0], 16))
    if proc.returncode:
        raise RuntimeError("could not inspect the full ELF")
    return symbols, sites


def host_trial(stage: Path, board: str, case: dict) -> dict:
    compiler = shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        raise RuntimeError("a host C compiler is required")
    width, height = case["dimensions"][board]
    config = (stage / "board_config.h").read_text(encoding="utf-8")
    if digest(stage / "board_config.h") != case["board_config_sha256"][board]:
        raise ValueError("this staged configuration is outside the pinned host fixture")
    for key, value in (("LCD_W", width), ("LCD_H", height)):
        if not re.search(rf"^#define {key} {value}$", config, re.MULTILINE):
            raise ValueError("staged board geometry mismatch")
    includes = ["firmware/include", "firmware/src/capabilities", "firmware/src/drivers",
                "firmware/src/config", "firmware/src/ui", "firmware/src/services",
                "firmware/src/core", "platforms/k210/hal", "."]
    sources = {path: digest(stage / path) for path in case["host_sources"]}
    with tempfile.TemporaryDirectory() as directory:
        exe = Path(directory) / "claims.exe"
        args = [compiler, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                "-DK210_DISPLAY_ADAPTER_TESTING", f"-DTEST_WIDTH={width}U",
                "-Itests", "-Itests/k210_time_adapter_stubs",
                *[f"-I{stage / path}" for path in includes], str(HARNESS),
                "tests/display_normative_suite.c", *[str(stage / path) for path in sources],
                "-o", str(exe)]
        subprocess.run(args, cwd=ROOT, check=True, timeout=90)
        lines = subprocess.check_output([str(exe)], cwd=ROOT, text=True, timeout=15).splitlines()
        return {"backend": "host-k210-simulated-lcd-and-clock", "sources": sources,
                "support": {path: digest(ROOT / path) for path in case["host_support"]},
                "compiler": subprocess.check_output([compiler, "--version"], text=True).splitlines()[0],
                "board_config_sha256": digest(stage / "board_config.h"),
                "executable_sha256": binary_digest(exe), "lines": lines}


def collect(records: Path, bundle: Path) -> None:
    case = read_json(FIXTURE)
    info = read_json(records / "image.json")
    path = bundle / "progressive-manifest.json"
    manifest = read_json(path)
    target = manifest["target"]
    elf, image = Path(info["elf"]), Path(info["image"])
    if (any(info[k] != target[k] for k in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or info["revision"] != manifest["implementation_revision"]
            or binary_digest(elf) != target["dual_execution"]["elf_sha256"]
            or not binary_digest(elf.with_suffix(".bin")) == binary_digest(image) == target["image_sha256"]):
        raise ValueError("the release ELF, raw image and target must match")
    stage = build_firmware.find_sdk() / "src" / elf.name
    boundary = bundle / "traces/k210-public-service-boundary.jsonl"
    if digest(boundary) != manifest["traces_sha256"]["k210-public-service-boundary"]:
        raise ValueError("public boundary fingerprint mismatch")
    for source, proof in read_json(boundary)["full"]["routes"].items():
        if digest(stage / source) != proof["source_sha256"]:
            raise ValueError(f"{source}: staged source differs from the release route")
    symbols, sites = linked_sites(elf, case)
    event = {"event": "k210_plane_claims", "board": info["board"], "image_sha256": binary_digest(image),
             "release_elf_sha256": binary_digest(elf), "fixture_sha256": digest(FIXTURE),
             "firmware_source_diff_sha256": info["firmware_source_diff_sha256"],
             "boundary_sha256": digest(boundary), "adapter_sha256": digest(Path(__file__)),
             "harness_sha256": digest(HARNESS), "symbols": symbols, "sites": sites,
             "host": host_trial(stage, info["board"], case)}
    trace = bundle / "traces" / (case["id"] + ".jsonl")
    raw = bundle / "traces/k210-plane-image.bin"
    if raw.exists() and binary_digest(raw) != target["image_sha256"]:
        raise ValueError("this bundle already has a different image")
    if not raw.exists():
        shutil.copyfile(image, raw)
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][case["id"]] = digest(trace)
    write_json(path, manifest)
    print(info["board"], len(event["host"]["lines"]), "host observations and release call sites captured")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    collect(args.records, args.bundle)
