"""Capture controlled time and raw RPC outcomes from the identified release sources."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from conformance.runner.run import ROOT, digest, read_json


FIXTURE = ROOT / "conformance/fixtures/progress_bounds.json"
PROBE = Path(__file__).with_suffix(".c")
BRIDGE = "firmware/src/adapters/micropython/micropython_capability_bridge.c"
TIME = "platforms/k210/capabilities/time_adapter.c"
CLOCK_FILES = ("firmware/src/capabilities/time.c", TIME, "tests/time_normative_k210_backend.c")
BINDING_FILES = (BRIDGE, "firmware/src/services/micropython_binding_transport.c",
                 "firmware/src/core/shared_buffer.c", "firmware/src/services/vision_result_service.c",
                 "tests/hal_shared_buffer_fake.c")


def capture(source: Path, case: dict) -> dict:
    compiler = shutil.which("gcc")
    if not compiler:
        raise RuntimeError("host C compiler required")
    common = [compiler, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
              "-Itests", "-Ifirmware/include", "-Ifirmware/src/capabilities"]
    flags = ["-DMICROPYTHON_BINDING_TESTING", "-DHK_ENABLE_AUDIO_FEATURE=1", "-Ifirmware/src/services",
             "-Ifirmware/src/adapters/micropython", "-Ifirmware/src/drivers", "-Ifirmware/src/config",
             "-Ifirmware/assets", "-Iplatforms/k210/hal"]
    clock_flags = ["-DQ12_CLOCK", "-Itests/k210_time_adapter_stubs", "-Ifirmware/src/runtime"]
    lines = []
    with TemporaryDirectory(dir=ROOT / "build") as temp:
        for name, options, files, trials in (("binding", flags, BINDING_FILES, [[]]),
                                             ("clock", clock_flags, CLOCK_FILES, [[c] for c in case["clocks"]])):
            exe = Path(temp) / f"{name}.exe"
            subprocess.run([*common, *options, str(PROBE), *files, "-o", str(exe)],
                           cwd=source, check=True, timeout=90)
            for trial in trials:
                lines.extend(subprocess.check_output([str(exe), *trial], cwd=source, text=True,
                                                     timeout=15).splitlines())
    definitions = dict(re.findall(r"^#define (MICROPYTHON_BINDING_\w+) (\d+)U(?:LL)?\s*$",
                                   (source / BRIDGE).read_text(encoding="utf-8"), re.M))
    return {"lines": lines, "constants": {k: int(definitions[k]) for k in case["constants"]},
            "sources": {p: digest(source / p) for p in (*CLOCK_FILES, *BINDING_FILES,
                        "tests/micropython_bindings_harness.c", "tests/time_normative_backend.h",
                        "tests/micropython_binding_test_platform.h")}}


def collect(source: Path, bundle: Path) -> None:
    case = read_json(FIXTURE)
    path = bundle / "progressive-manifest.json"
    manifest = read_json(path)
    target = manifest["target"]
    traces = bundle / "traces"
    paired = {name: digest(traces / f"{name}.jsonl") for name in case["paired"]}
    if any(manifest["traces_sha256"][key] != value for key, value in paired.items()):
        raise ValueError("the evidence no longer matches the manifest")
    boundary = read_json(traces / "k210-public-service-boundary.jsonl")["full"]
    if (boundary["image_sha256"] != target["image_sha256"]
            or any(digest(source / item) != boundary["routes"][item]["source_sha256"] for item in (BRIDGE, TIME))):
        raise ValueError("host inputs differ from the linked release")
    result = capture(source, case)
    event = {"event": "progress_bounds", "board": target["board"], "image_sha256": target["image_sha256"],
             "release_elf_sha256": boundary["elf_sha256"], "revision": manifest["implementation_revision"],
             "firmware_source_diff_sha256": target["firmware_source_diff_sha256"],
             "collector_sha256": digest(Path(__file__)), "probe_sha256": digest(PROBE),
             "fixture_sha256": digest(FIXTURE), "paired": paired, **result}
    trace = traces / f"{case['id']}.jsonl"
    with trace.open("x", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(event) + "\n")
    target["progress_bounds"] = {"workload": case["workload"], "operations": case["operations"]}
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][case["id"]] = digest(trace)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="release source tree with the matching test harness")
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    collect(args.source.resolve(), args.bundle)
