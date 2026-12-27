"""Collect independent Lights trials without losing the first failed assertion.

Use the same records, RAM probe and bundle format as micropython_dispatch_probe.
    python -m conformance.adapters.k210.dispatch_collect RECORDS --port COM10
    python -m conformance.adapters.k210.dispatch_collect RECORDS --bundle BUNDLE
With no option, build the diagnostic. Use a fresh records directory for each run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import secrets

from conformance.adapters.k210 import micropython_dispatch_probe as probe
from conformance.adapters.k210.launcher_probe import TERMINAL
from conformance.oracle.micropython_dispatch import IncompleteDispatchTrace, check_trial
from conformance.runner.run import digest, read_json


VERBS = ("STOP", "DEADLINE", "REQUEST")
REPORT = "dispatch-observations.json"


def checkpoint(path: Path, report: dict) -> None:
    """A failed write must leave the last complete observation readable."""
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def inventory(files: dict) -> dict:
    return {"count": len(files), "sha256": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()}


def record_result(report, phase, error=None):
    if error is None:
        report["results"][phase] = "PASS"
        return
    failure = {"phase": phase, "reason": str(error)}
    report["results"][phase] = "FAIL"
    report.setdefault("first_failure", failure)
    report["failures"].append(failure)


def exercise(link, board, version, name, fixture, report, path):
    # Only completed, attributable observations can fail independently.
    # Communication failures and incomplete retirements invalidate the session.
    for expected, verb in zip(fixture["runs"], VERBS, strict=True):
        mode = expected["mode"]
        probe.command(link, f"Q03DISPATCH {verb}", f"Q03DISPATCH ARM {mode}")
        event = {"mode": mode}
        report["runs"].append(event)
        probe.trial(link, board, version, name, mode, event)
        event["observation"] = probe.command(link, "Q03DISPATCH OBS", r"Q03DISPATCH OBS(?: \d+){12}\s*$")[-1]
        try:
            check_trial(fixture, expected, event)
        except IncompleteDispatchTrace:
            raise
        except ValueError as error:
            record_result(report, verb, error)
            fields = tuple(map(int, event["observation"].split()[2:]))
            ticket = fields[1]
            if (fields[0] != mode or not ticket or fields[5] != ticket or fields[7] or fields[8] != ticket
                    or event["status"]["runtime_state"] not in TERMINAL):
                raise RuntimeError(f"{verb}: cannot confirm retirement, stopping the series") from error
        else:
            record_result(report, verb)
        checkpoint(path, report)

    probe.command(link, "Q03DISPATCH CLEAR", "Q03DISPATCH ARM 0")
    retry = report["retry"] = {"mode": 0}
    probe.trial(link, board, version, name, 0, retry)
    status = retry["status"]
    if (status["runtime_state"], status["exit_reason"]) != (4, 1) or "Q03LIGHT written" not in retry["stdout"].splitlines():
        record_result(report, "RETRY", "the new run did not acquire and use the light")
    else:
        record_result(report, "RETRY")
    checkpoint(path, report)


def collect(records: Path, port: str) -> None:
    path = records / REPORT
    if path.exists():
        raise FileExistsError(f"{path} already exists, use fresh records")
    fixture = read_json(probe.FIXTURE)
    identity = read_json(records / "image.json")
    board, image = identity["board"], Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    version = attestation["firmware_version"]
    build = read_json(records / "dispatch-build.json")
    script_hash = hashlib.sha256(probe.SOURCE).hexdigest()
    if (attestation["board_id"] != board or fixture["script_sha256"] != script_hash
            or not probe.binary_digest(image) == identity["image_sha256"] == build["image_sha256"] == attestation["image"]["sha256"]
            or probe.binary_digest(Path(identity["elf"])) != build["release_elf_sha256"]
            or probe.binary_digest(records / probe.IMAGE) != build["diagnostic_sha256"]):
        raise ValueError("wrong board, script, release or diagnostic")
    report = {"board": board, **build, "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"],
              "script_sha256": script_hash, "collector_sha256": digest(Path(__file__)),
              "runs": [], "results": {}, "failures": [], "passed": False, "userfs_restored": False}
    name = f"q03dispatch_{secrets.token_hex(3)}.py"
    with probe.session(port, board, version) as (client, _):
        if client.status().runtime_state in probe.ACTIVE:
            raise RuntimeError("a program is active")
        original = probe.files(client)
        if name in original:
            raise FileExistsError("temporary script name already exists")
        report["files_before"] = inventory(original)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream)
    try:
        try:
            probe.load_ram(port, board, records / probe.IMAGE, records / "dispatch-ram.log")
            with probe.hkflash.open_runtime_serial(probe.hkflash.require_serial(), port, 115200, timeout=0.07) as link:
                client, report["hello"] = probe.open_device(link, board, version + probe.SUFFIX)
                try:
                    client.upload(name, probe.SOURCE)
                    if client.read_file(name) != probe.SOURCE:
                        raise ValueError("installed script differs from the fixture source")
                finally:
                    client.close()
                exercise(link, board, version + probe.SUFFIX, name, fixture, report, path)
        except Exception as error:
            report["collector_error"] = str(error)
            raise
        finally:
            probe.restore(port, board)
            with probe.session(port, board, version) as (client, _):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                restored = probe.files(client)
                report["files_after"] = inventory(restored)
                report["userfs_restored"] = restored == original
            if not report["userfs_restored"]:
                raise RuntimeError("USERFS did not match its initial contents")
        report["passed"] = not report["failures"]
    finally:
        checkpoint(path, report)
        print(board, *(f"{phase}={status}" for phase, status in report["results"].items()), flush=True)
        if report["failures"]:
            first = report["first_failure"]
            print(f"First FAIL {first['phase']}: {first['reason']}", flush=True)
    if not report["passed"]:
        raise ValueError(f"{len(report['failures'])} Lights trial(s) failed, see {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("records", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port")
    mode.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    if args.port:
        collect(args.records, args.port)
    elif args.bundle:
        probe.attach(args.records, args.bundle)
    else:
        probe.build(args.records)


if __name__ == "__main__":
    main()
