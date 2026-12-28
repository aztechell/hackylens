"""Exercise excluded detections and debounce edges in the two Object Gate cores."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from conformance.adapters.k210.collect import compile_trace
from conformance.runner.run import ROOT, digest, read_json


FIXTURE = ROOT / "conformance/fixtures/object_gate_boundaries.json"
SCRIPT = ROOT / "examples/object_gate.py"
CORE = ROOT / "firmware/src/apps/object_gate/object_gate_core.c"
HARNESS = ROOT / "tests/object_gate_harness.c"


def prototype(fixture: dict) -> list[list[int]]:
    module_spec = importlib.util.spec_from_file_location("object_gate_prototype", SCRIPT)
    if module_spec is None or module_spec.loader is None:
        raise RuntimeError("could not load the Object Gate prototype")
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    gate = module.Gate()
    rows = []
    width, height = fixture["dimensions"]
    for frame in fixture["frames"]:
        box, color = gate.step(width, height, frame["items"])
        rows.append([*box, color, int(gate.occupied), gate.entries])
    return rows


def native(fixture: dict, compiler: str) -> list[list[int]]:
    width, height = fixture["dimensions"]
    wire = []
    for frame in fixture["frames"]:
        wire.append(f"{width} {height} {len(frame['items'])}")
        wire.extend(" ".join(map(str, item)) for item in frame["items"])
    with tempfile.TemporaryDirectory(prefix="hk-object-gate-") as directory:
        executable = Path(directory) / ("gate.exe" if os.name == "nt" else "gate")
        compile_trace(compiler, ["-std=c11", "-O1", "-Wall", "-Wextra", "-Werror"], executable,
                      (ROOT / "firmware/include", CORE.parent), (CORE, HARNESS))
        result = subprocess.run([str(executable)], input="\n".join(wire) + "\n", text=True,
                                capture_output=True, check=True, cwd=ROOT, timeout=5)
    return [list(map(int, line.split()))[:-1] for line in result.stdout.splitlines()]


def collect(bundle: Path) -> None:
    compiler = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        raise RuntimeError("a host C compiler is required")
    fixture = read_json(FIXTURE)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    sources = subprocess.check_output(["git", "diff", "--binary", "HEAD", "--",
                                       "firmware", "sdk", "boards", "platforms", "tools", "VERSION"], cwd=ROOT)
    if manifest["implementation_revision"] != revision:
        raise ValueError("host bundle and Object Gate core source revisions differ")
    context = {"event": "object_gate_boundaries_context", "revision": revision,
               "firmware_source_diff_sha256": hashlib.sha256(sources).hexdigest(),
               "fixture_sha256": digest(FIXTURE), "script_source_sha256": digest(SCRIPT),
               "core_source_sha256": digest(CORE), "harness_sha256": digest(HARNESS)}
    events = [context, {"event": "object_gate_boundaries", "route": "prototype", "rows": prototype(fixture)},
              {"event": "object_gate_boundaries", "route": "native", "rows": native(fixture, compiler)}]
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    with trace.open("x", encoding="utf-8", newline="\n") as output:
        output.writelines(json.dumps(event) + "\n" for event in events)
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    collect(parser.parse_args().bundle)


if __name__ == "__main__":
    main()
