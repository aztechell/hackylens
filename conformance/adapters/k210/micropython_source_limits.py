"""Exercise source and runtime-limit admission through HMPY on installed K210 builds."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets
import struct

from conformance.adapters.k210.diagnostic import binary_digest
from conformance.adapters.k210.launcher_probe import ACTIVE, BOARDS, files, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe
from conformance.oracle.micropython_source_limits import fixture_programs
from conformance.runner.run import ROOT, digest, read_json

from hmpy_client import HmpyRemoteError, pack_name
from hmpy_protocol import MessageType


FIXTURE = ROOT / "conformance/fixtures/micropython_source_limits.json"


def attach(bundle: Path, fixture: dict, events: list[dict]) -> None:
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        stream.writelines(json.dumps(event) + "\n" for event in events)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)


def upload_and_inspect(client, name: str, source: bytes) -> dict:
    client.upload(name, source)
    status = client.stat(name)
    recorded = hashlib.sha256()
    chunk_size = 8192
    for offset in range(0, status.size, chunk_size):
        recorded.update(client.read_file(name, offset=offset, length=min(chunk_size, status.size - offset)))
    return {**asdict(status), "sha256": recorded.hexdigest()}


def separate_streams(events, run_id: int | None) -> dict[str, str]:
    seen = [event for event in events if run_id is None or event.run_id == run_id]
    return {
        name: b"".join(event.data for event in seen if event.type == kind).decode("utf-8", "replace")
        for name, kind in (("stdout", MessageType.STDOUT), ("diagnostics", MessageType.STDERR))
    }


def run_source(client, name: str, duration: int, event: dict, *, rejected: bool = False) -> None:
    before = client.status()
    first_event = len(client.events)
    event.update(name=name, requested_ms=duration, before=asdict(before))
    try:
        if rejected:
            # Test the target endpoint even when the host client would reject the duration first.
            reply = client.request(MessageType.RUN, pack_name(name) + struct.pack("<I", duration))[0].payload
            run_id, = struct.unpack("<I", reply)
        else:
            run_id = client.run(name, time_limit_ms=duration)
    except HmpyRemoteError as error:
        event["reply"] = {"error": int(error.code), "detail": error.detail}
    else:
        event["run_id"] = run_id
    if rejected:
        event["after"] = asdict(client.status())
        client.poll(0.12)
        event.update(separate_streams(client.events[first_event:], None))
    elif "run_id" in event:
        event["terminal"] = asdict(observe(client, lambda s: s.run_id == run_id and s.runtime_state not in ACTIVE, timeout=15))
        client.poll(0.12)
        event.update(separate_streams(client.events[first_event:], run_id))


def collect(records: Path, bundle: Path, port: str) -> None:
    fixture = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    installed = read_json(records / "install-after.json")
    board, image = identity["board"], Path(identity["image"])
    version = read_json(image.with_suffix(".attestation.json"))["firmware_version"]
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    flash = (records / "flash.log").read_text(encoding="utf-8-sig")
    if (board not in BOARDS or board != target["board"] or installed["hello"]["board"] != board
            or identity["revision"] != manifest["implementation_revision"]
            or identity["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(image) != installed["image_sha256"] or installed["image_sha256"] != target["image_sha256"]
            or image.name not in flash or "[OK] flash complete" not in flash):
        raise ValueError("installed image, target manifest and flash evidence differ")
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    if trace.exists():
        raise FileExistsError(trace)
    with session(port, board, version) as (client, hello):
        original = files(client)
        baseline = client.status()
    if baseline.runtime_state in ACTIVE and (baseline.run_id != 1 or baseline.deadline_us):
        raise RuntimeError("a manually started program is active")
    prefix = f"q03source_{secrets.token_hex(4)}"
    names = {key: f"{prefix}_{key}.py" for key in fixture_programs(fixture)}
    if original.keys() & names.values():
        raise ValueError("temporary program name already exists")
    context = {"event": "source_limit_context", "board": board, "hello": hello,
               "image_sha256": identity["image_sha256"], "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"],
               "fixture_sha256": digest(FIXTURE), "baseline": asdict(baseline)}
    events = [context]
    try:
        with session(port, board, version) as (client, _):
            if client.status().runtime_state in ACTIVE:
                client.stop()
                observe(client, lambda status: status.runtime_state not in ACTIVE)
            uploaded = {key: upload_and_inspect(client, names[key], source) for key, source in fixture_programs(fixture).items()}
            events.append({"event": "source_limit_programs", "files": uploaded})
            maximum = fixture["maximum_run_ms"]
            attempts = [("maximum", maximum, False), ("oversize", maximum, True), ("empty", maximum, True),
                        ("maximum", maximum + 1, True), ("maximum", maximum, False)]
            for key, duration, rejected in attempts:
                event = {"event": "source_limit_rejection" if rejected else "source_limit_run"}
                events.append(event)
                run_source(client, names[key], duration, event, rejected=rejected)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, hello):
                for entry in client.list_files():
                    if entry.name in names.values():
                        client.delete(entry.name)
                events.append({"event": "source_limit_restored", "hello": hello, "userfs_restored": files(client) == original})
        finally:
            write_json(records / "source-limit-observations.json", {"events": events})

    attach(bundle, fixture, events)
    print(f"{board}: recorded maximum source and duration boundaries", flush=True)


def finish_restoration(records: Path, bundle: Path, port: str) -> None:
    fixture = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    installed = read_json(records / "install-after.json")
    observations = records / "source-limit-observations.json"
    events = read_json(observations)["events"]
    context = events[0]
    board, image = identity["board"], Path(identity["image"])
    if (board not in BOARDS or context["board"] != board or installed["hello"]["board"] != board
            or context["image_sha256"] != installed["image_sha256"] or binary_digest(image) != installed["image_sha256"]
            or context["fixture_sha256"] != digest(FIXTURE)
            or [event["event"] for event in events[1:]] != ["source_limit_programs", "source_limit_run",
                "source_limit_rejection", "source_limit_rejection", "source_limit_rejection", "source_limit_run"]):
        raise ValueError("only restoration may be resumed for the original installed target and complete trials")
    names = {item["name"] for item in events[1]["files"].values()}
    if installed["files"].keys() & names or any(not name.startswith("q03source_") for name in names):
        raise ValueError("restoration may only remove the test's temporary programs")
    restore(port, board)
    with session(port, board, installed["hello"]["firmware_version"]) as (client, hello):
        for entry in client.list_files():
            if entry.name in names:
                client.delete(entry.name)
        events.append({"event": "source_limit_restored", "hello": hello, "resumed": True,
                       "userfs_restored": files(client) == installed["files"]})
    write_json(observations, {"events": events})
    attach(bundle, fixture, events)
    print(f"{board}: recorded post-reset USERFS inventory for the completed source-limit trials", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--port", required=True)
    parser.add_argument("--finish-restoration", action="store_true")
    args = parser.parse_args()
    if args.finish_restoration:
        finish_restoration(args.records, args.bundle, args.port)
    else:
        collect(args.records, args.bundle, args.port)


if __name__ == "__main__":
    main()
