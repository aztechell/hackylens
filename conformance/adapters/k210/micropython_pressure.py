"""Collect interpreter heap and executor pressure observations on full K210 images."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets
import time

from conformance.adapters.k210.diagnostic import binary_digest, load_ram
from conformance.adapters.k210.launcher_probe import ACTIVE, BOARDS, files, restore, session, write_json
from conformance.oracle import micropython_pressure
from conformance.runner.run import ROOT, digest, read_json

from hmpy_client import HmpyRemoteError
from hmpy_protocol import MessageType


FIXTURE = ROOT / "conformance/fixtures/micropython_pressure.json"
TEMPLATE = FIXTURE.with_suffix(".py")


def output(client, run_id: int) -> str:
    return b"".join(event.data for event in client.events if event.run_id == run_id
                    and event.type in (MessageType.STDOUT, MessageType.STDERR)).decode("utf-8", errors="replace")


def observe(client, predicate, timeout: float = 6):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        client.poll(0.05)
        status = client.status()
        if predicate(status):
            return status
    raise TimeoutError("expected HMPY run state was not observed")


def run_phase(client, name: str, fixture: dict, template: str, phase: str, event: dict) -> None:
    source = micropython_pressure.render(fixture, template, phase)
    client.upload(name, source)
    event["source_sha256"] = hashlib.sha256(client.read_file(name)).hexdigest()
    time_limit = fixture["expiry_limit_ms"] if phase == "deadline" else fixture["normal_limit_ms"]
    run_id = client.run(name, time_limit_ms=time_limit)
    event.update(run_id=run_id, time_limit_ms=time_limit)
    try:
        if phase in ("stop", "deadline"):
            active = observe(client, lambda status: "PPA HEAP holding" in output(client, run_id)
                             or status.runtime_state not in ACTIVE)
            event["before_interrupt"] = asdict(active)
            if phase == "stop" and active.runtime_state in ACTIVE:
                try:
                    second = client.run(name, time_limit_ms=time_limit)
                except HmpyRemoteError as error:
                    event["concurrent_run"] = {"error": int(error.code), "detail": error.detail}
                else:
                    event["concurrent_run"] = {"run_id": second}
                event["after_concurrent_run"] = asdict(client.status())
                try:
                    client.stop()
                except HmpyRemoteError as error:
                    event["stop"] = {"error": int(error.code), "detail": error.detail}
                else:
                    event["stop"] = {"acknowledged": True}
        terminal = observe(client, lambda status: status.runtime_state not in ACTIVE)
        event["terminal"] = asdict(terminal)
        client.poll(0.12)
    finally:
        event["output"] = output(client, run_id)


def collect(records: Path, bundle: Path, port: str) -> None:
    full = read_json(records / "image.json")
    board, image = full["board"], Path(full["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    version = attestation["firmware_version"]
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    if (board not in BOARDS or board != target["board"] or attestation["board_id"] != board
            or full["revision"] != manifest["implementation_revision"]
            or full["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(image) != full["image_sha256"] or full["image_sha256"] != target["image_sha256"]
            or attestation["image"]["sha256"] != full["image_sha256"]):
        raise ValueError("the full K210 image differs from the target manifest")

    fixture = read_json(FIXTURE)
    template = TEMPLATE.read_text(encoding="ascii")
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    if trace.exists():
        raise FileExistsError(trace)
    name = f"q03heap_{secrets.token_hex(4)}.py"
    with session(port, board, version) as (client, hello):
        original = files(client)
        baseline = client.status()
    if name in original:
        raise ValueError("temporary program name already exists")
    if baseline.runtime_state in ACTIVE and (baseline.run_id != 1 or baseline.deadline_us):
        raise RuntimeError("a manually started program is active")

    context = {"event": "pressure_context", "board": board, "image_sha256": full["image_sha256"],
               "source_diff_sha256": full["firmware_source_diff_sha256"], "ram_boot": True,
               "fixture_sha256": digest(FIXTURE), "template_sha256": digest(TEMPLATE),
               "installed_hello": hello, "baseline": asdict(baseline)}
    events = [context]
    try:
        load_ram(port, board, image, records / "micropython-pressure-ram.log")
        with session(port, board, version) as (client, context["hello"]):
            if client.status().runtime_state in ACTIVE:
                client.stop()
                observe(client, lambda status: status.runtime_state not in ACTIVE)
            for phase in fixture["phases"]:
                event = {"event": "pressure_run", "phase": phase}
                events.append(event)
                run_phase(client, name, fixture, template, phase, event)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, hello):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                events.append({"event": "pressure_restored", "hello": hello, "status": asdict(client.status()),
                               "userfs_restored": files(client) == original})
        finally:
            write_json(records / "micropython-pressure-observations.json", {"events": events})

    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        stream.writelines(json.dumps(event) + "\n" for event in events)
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: interpreter pressure trace collected", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--port", required=True)
    args = parser.parse_args()
    collect(args.records, args.bundle, args.port)


if __name__ == "__main__":
    main()
