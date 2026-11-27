"""Capture and summarize the isolated K210 Lights overhead experiment."""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import random
import re
from statistics import median
import subprocess
import time

from hmpy_client import HmpyClient, open_serial_transport
from hmpy_protocol import MessageType


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "conformance/benchmarks/lights_ablation_fixture.py"
PATHS = ("raw", "provider", "owned", "script")
OPS = 128
NATIVE = re.compile(r"HKLB N (raw|provider|owned) (\d+) (\d+) (\d+) (\d+) (-?\d+) (-?\d+)")
SCRIPT_LINE = re.compile(r"HKLB P (\d+) (\d+) (\d+) (\d+) (\d+)")
CLEANUP = re.compile(r"HKLB C (\d+) (\d+) (-?\d+)")


def digest(path: Path, *, text: bool = False) -> str:
    data = path.read_bytes()
    return hashlib.sha256(data.replace(b"\r\n", b"\n") if text else data).hexdigest()


def text_command(link, command: str, expected: re.Pattern[str]) -> tuple[str, re.Match[str]]:
    link.write((command + "\n").encode("ascii"))
    link.flush()
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        line = link.readline().decode("ascii", "replace").strip()
        if line.startswith("HKLB ERROR "):
            raise RuntimeError(line)
        if match := expected.fullmatch(line):
            return line, match
    raise TimeoutError(f"{command} did not return a Lights experiment observation")


def collect_script(link, name: str) -> tuple[list[str], int]:
    client = HmpyClient(link)
    client.open(timeout=8)
    try:
        seen = len(client.events)
        run_id = client.run(name, 20_000)
        stdout = bytearray()
        deadline = time.monotonic() + 22
        while time.monotonic() < deadline:
            client.poll(0.15)
            events = client.events[seen:]
            seen = len(client.events)
            for event in events:
                if event.run_id != run_id:
                    continue
                if event.type == MessageType.STDOUT:
                    stdout.extend(event.data)
                elif event.type == MessageType.STDERR or event.type == MessageType.DROPPED:
                    raise RuntimeError(f"script I/O error in run {run_id}: {event}")
                elif event.type == MessageType.STATE and event.exit_reason not in {0, 1}:
                    raise RuntimeError(f"unexpected script exit reason {event.exit_reason}: {bytes(stdout)!r}")
            if b"\n" in stdout:
                status = client.status()
                if status.run_id == run_id and status.exit_reason:
                    if status.exit_reason != 1:
                        raise RuntimeError(f"unexpected script exit reason {status.exit_reason}: {bytes(stdout)!r}")
                    return stdout.decode("ascii").splitlines(), run_id
        raise TimeoutError(f"script run {run_id} did not finish: {bytes(stdout)!r}")
    finally:
        client.close()


def read_cleanup(link, run_id: int) -> str:
    deadline = time.monotonic() + 3
    while True:
        line, result = text_command(link, "HKLB CLEANUP", CLEANUP)
        if int(result[1]) == run_id:
            return line
        if time.monotonic() >= deadline:
            raise TimeoutError(f"did not observe core-0 cleanup for script run {run_id}")
        time.sleep(0.05)


def extract(row: dict) -> dict:
    path = row["path"]
    lines = row["lines"]
    if path == "script":
        work = [match for line in lines if (match := SCRIPT_LINE.fullmatch(line))]
        cleanup = [match for line in lines if (match := CLEANUP.fullmatch(line))]
        if len(work) != 1 or len(cleanup) != 1:
            raise ValueError("expected one script work observation and one cleanup observation")
        count, elapsed, before, after, retained = map(int, work[0].groups())
        run_id, cleanup_us, cleanup_result = map(int, cleanup[0].groups())
        if run_id != row["script_run_id"] or run_id == 0:
            raise ValueError("script and cleanup refer to different runs")
        metrics = {"heap_before_bytes": before, "heap_after_bytes": after, "heap_after_gc_bytes": retained}
        result = 0
    else:
        native = NATIVE.fullmatch(lines[0]) if len(lines) == 1 else None
        if not native or native[1] != path:
            raise ValueError("expected one native observation for the requested path")
        count, elapsed, acquire, cleanup_us, result, cleanup_result = map(int, native.groups()[1:])
        metrics = {"acquire_us": acquire}
    if count != OPS or elapsed <= 0 or result or cleanup_result:
        raise ValueError(f"incomplete Lights batch or cleanup: {lines!r}")
    return {**metrics, "batch_us": elapsed, "us_per_operation": elapsed / count,
            "operations_per_second": count * 1e6 / elapsed, "cleanup_us": cleanup_us}


def store_row(stream, row: dict) -> None:
    stream.write(json.dumps(row, sort_keys=True) + "\n")
    stream.flush()


def summarize(path: Path) -> dict:
    grouped = defaultdict(list)
    errors = 0
    seen = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        identity = row["run"], row["path"]
        if identity in seen or identity[1] not in PATHS or identity[0] < 1:
            raise ValueError(f"invalid or duplicate trial {identity}")
        seen.add(identity)
        if row.get("error"):
            errors += 1
        else:
            grouped[identity[1]].append(extract(row))
    summary = {"attempts": len(seen), "errors": errors, "paths": {}}
    for name in PATHS:
        rows = grouped[name]
        if not rows:
            continue
        metrics = {}
        for key in rows[0]:
            values = [row[key] for row in rows]
            middle = median(values)
            metrics[key] = {"median": middle, "mad": median(abs(value - middle) for value in values),
                            "min": min(values), "max": max(values)}
        summary["paths"][name] = {"runs": len(rows), "metrics": metrics}
    return summary


@contextmanager
def installed_fixture(link, board: str, version: str, name: str, source: bytes):
    may_have_uploaded = False
    try:
        client = HmpyClient(link)
        client.open(timeout=8)
        try:
            info = client.hello()
            if info.board != board or info.firmware_version != version:
                raise RuntimeError(f"unexpected board or firmware: {info.board} {info.firmware_version}")
            if info.runtime_state in {1, 2, 3}:
                raise RuntimeError("wait for the user script to stop before starting the experiment")
            if any(file.name == name for file in client.list_files()):
                raise RuntimeError(f"refusing to replace existing file {name}")
            may_have_uploaded = True
            client.upload(name, source, chunk_size=192)
        finally:
            client.close()
        yield
    finally:
        if may_have_uploaded:
            client = HmpyClient(link)
            client.open(timeout=8)
            try:
                for file in client.list_files():
                    if file.name != name:
                        continue
                    saved = b"".join(client.read_file(name, offset, min(192, file.size - offset))
                                     for offset in range(0, file.size, 192))
                    if saved != source:
                        raise RuntimeError(f"refusing to delete modified file {name}")
                    client.delete(name)
            finally:
                client.close()


def footprint(args) -> dict:
    def artifact(image: Path, elf: Path) -> dict:
        output = subprocess.check_output([args.size_tool, "-A", elf], text=True)
        sections = {name: int(size) for line in output.splitlines()
                    if (parts := line.split()) and len(parts) >= 3
                    and (name := parts[0]) in {".text", ".rodata", ".data", ".bss"}
                    and (size := parts[1]).isdigit()}
        if ".text" not in sections or ".bss" not in sections:
            raise ValueError(f"unexpected size output for {elf}")
        return {"image_bytes": image.stat().st_size, "image_sha256": digest(image),
                "elf_sha256": digest(elf), "sections_bytes": sections}

    baseline = artifact(args.baseline_image, args.baseline_elf)
    diagnostic = artifact(args.image, args.elf)
    old, new = baseline["sections_bytes"], diagnostic["sections_bytes"]
    return {"baseline": baseline, "diagnostic": diagnostic,
            "diagnostic_image_delta_bytes": diagnostic["image_bytes"] - baseline["image_bytes"],
            "diagnostic_section_delta_bytes": {key: new.get(key, 0) - old.get(key, 0)
                                               for key in sorted(old.keys() | new.keys())}}


def record(args) -> None:
    import serial

    if args.runs < 5:
        raise ValueError("use at least five independent runs per path")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    source = SCRIPT.read_bytes().replace(b"\r\n", b"\n")
    name = f"lab_{hashlib.sha256(source).hexdigest()[:12]}.py"
    expected_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip() + "-lightsablation"
    specification = ROOT / "docs/spec/v0.1"
    manifest = {
        "board": args.board, "firmware_version": expected_version, "selected_image_sha256": digest(args.image),
        "collector_base_revision": revision, "collector_sha256": digest(Path(__file__), text=True),
        "script_sha256": hashlib.sha256(source).hexdigest(),
        "spec_sha256": {file: digest(specification / file, text=True) for file in ("README.md", "SERVICES.md")},
        "operations_per_batch": OPS, "warmup_operations": 32, "requested_rounds": args.runs, "order_seed": args.seed,
    }
    args.output.mkdir(parents=True)
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                               encoding="utf-8", newline="\n")
    generator = random.Random(args.seed)
    raw = args.output / "trials.jsonl"
    with open_serial_transport(serial, args.port, 115200, timeout=0.08, write_timeout=3) as link:
        with installed_fixture(link, args.board, expected_version, name, source):
            with raw.open("x", encoding="utf-8", newline="\n") as stream:
                for run in range(1, args.runs + 1):
                    order = list(PATHS)
                    generator.shuffle(order)
                    for path in order:
                        row = {"run": run, "path": path, "lines": []}
                        try:
                            if path == "script":
                                rows, run_id = collect_script(link, name)
                                row.update(lines=rows, script_run_id=run_id)
                                row["lines"].append(read_cleanup(link, run_id))
                            else:
                                row["lines"] = [text_command(link, f"HKLB {path.upper()}", NATIVE)[0]]
                            extract(row)
                        except (RuntimeError, TimeoutError, ValueError) as error:
                            row["error"] = str(error)
                            store_row(stream, row)
                            raise
                        store_row(stream, row)
    print(json.dumps(summarize(raw), indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True)
    capture = modes.add_parser("record")
    capture.add_argument("--port", required=True)
    capture.add_argument("--board", choices=("sipeed-maix-cube", "huskylens-sen0305"), required=True)
    capture.add_argument("--image", required=True, type=Path)
    capture.add_argument("--output", required=True, type=Path)
    capture.add_argument("--runs", type=int, default=12)
    capture.add_argument("--seed", type=int, default=301)
    capture.set_defaults(action=record)
    replay = modes.add_parser("summarize")
    replay.add_argument("trials", type=Path)
    replay.set_defaults(action=lambda args: print(json.dumps(summarize(args.trials), indent=2)))
    sizes = modes.add_parser("footprint")
    sizes.add_argument("--baseline-image", required=True, type=Path)
    sizes.add_argument("--baseline-elf", required=True, type=Path)
    sizes.add_argument("--image", required=True, type=Path)
    sizes.add_argument("--elf", required=True, type=Path)
    sizes.add_argument("--size-tool", default="riscv64-unknown-elf-size")
    sizes.set_defaults(action=lambda args: print(json.dumps(footprint(args), indent=2)))
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
