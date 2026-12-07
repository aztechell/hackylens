"""Collect scoped host observations for the 0.3.0 conformance plan."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from conformance.adapters.k210.collect import ROOT, SCRIPT_FIXTURE, collect, compile_trace, sha256


FIXTURE = ROOT / "conformance/fixtures/uart_logger_migration.json"
PROTOTYPE = ROOT / "examples/uart_logger.py"
NATIVE_CORE = ROOT / "firmware/src/apps/uart_logger/uart_logger_core.c"
HARNESS = ROOT / "tests/uart_logger_harness.c"
COUNTERS = ("accepted", "gaps", "crc_errors", "stale")
LIGHT_TRACES = (
    "native-and-script-lights-normalize-units-and-results",
    "native-and-script-share-exclusive-light-authority",
)


def prototype_observation(data: bytes) -> dict:
    spec = importlib.util.spec_from_file_location("uart_logger_prototype", PROTOTYPE)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load UART Logger prototype")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stream = module.Stream()
    rows = []
    for byte in data:
        if stream.feed(byte):
            rows.append(module.csv_row(stream.seq, stream.value).removesuffix("\n"))
    return {"rows": rows, "counters": {name: getattr(stream, name) for name in COUNTERS}}


def native_observation(compiler: str, data: bytes) -> dict:
    with tempfile.TemporaryDirectory(prefix="hk-logger-progressive-") as directory:
        work = Path(directory)
        executable = work / ("logger.exe" if os.name == "nt" else "logger")
        wire = work / "wire.bin"
        wire.write_bytes(data)
        compile_trace(compiler, ["-std=c11", "-O1", "-Wall", "-Wextra", "-Werror"],
                      executable, (NATIVE_CORE.parent,), (NATIVE_CORE, HARNESS))
        output = subprocess.check_output([str(executable), str(wire)], cwd=ROOT,
                                         text=True, encoding="utf-8", timeout=5)
    lines = output.splitlines()
    summary = next((index for index, line in enumerate(lines) if line.startswith("S ")), len(lines))
    if summary == len(lines):
        raise ValueError("native harness omitted its counter observation")
    values = lines[summary].split()[1:]
    if len(values) != len(COUNTERS) + 1:
        raise ValueError("native harness emitted an invalid counter observation")
    return {"rows": lines[:summary],
            "counters": {name: int(value) for name, value in zip(COUNTERS, values[:-1], strict=True)}}


def collect_progressive(destination: Path) -> None:
    compiler = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        raise RuntimeError("a host C compiler is required")
    collect(destination)
    traces = destination / "traces"
    case = json.loads(FIXTURE.read_text(encoding="utf-8"))
    wire = bytes.fromhex(case["wire_hex"])
    wire_digest = hashlib.sha256(wire).hexdigest()
    pair = {
        "prototype": prototype_observation(wire),
        "native": native_observation(compiler, wire),
    }
    migration_trace = traces / f"{case['id']}.jsonl"
    migration_trace.write_text(
        "".join(json.dumps({"event": "migration", "route": route, "input_sha256": wire_digest,
                            **observations}) + "\n" for route, observations in pair.items()),
        encoding="utf-8", newline="\n",
    )
    legacy_manifest = destination / "manifest.json"
    legacy = json.loads(legacy_manifest.read_text(encoding="utf-8"))
    inputs = (PROTOTYPE, NATIVE_CORE, NATIVE_CORE.with_suffix(".h"), HARNESS, Path(__file__))
    manifest = {
        "schema_version": 1,
        "specification": "0.3.0",
        "implementation": legacy["implementation"],
        "implementation_revision": legacy["implementation_revision"],
        "implementation_version": legacy["implementation_version"],
        "configuration": "K210 host binding model and UART Logger workload cores",
        "environment": {**legacy["environment"], "python": platform.python_implementation()
                        + " " + platform.python_version()},
        "legacy_manifest_sha256": sha256(legacy_manifest),
        "fixtures_sha256": {SCRIPT_FIXTURE.stem: sha256(SCRIPT_FIXTURE),
                            FIXTURE.stem: sha256(FIXTURE)},
        "migration_sources_sha256": {path.relative_to(ROOT).as_posix(): sha256(path)
                                     for path in inputs},
        "traces_sha256": {name: sha256(traces / f"{name}.jsonl")
                          for name in (*LIGHT_TRACES, case["id"])},
    }
    (destination / "progressive-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    collect_progressive(parser.parse_args().destination)


if __name__ == "__main__":
    main()
