"""Record two physical resource cycles. No program uploads or flash operations."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from conformance.adapters.k210 import resource_probe as p
from conformance.adapters.k210.admission_collect import inventory
from conformance.adapters.k210.diagnostic import binary_digest, load_ram
from conformance.adapters.k210.launcher_probe import ACTIVE, restore, session, write_json
from conformance.runner.run import digest, read_json
import hkflash
from sky_glide_bench import command


def exercise(link, fixture, steps):
    def run(verb):
        if verb == "MENU":
            lines = command(link,"HKMENU",r"\[SHELL\] screen MENU .*")
            rows = lines[-1:]
        elif verb == "OPEN":
            rows = command(link, "HKAPP buttons", r"HKAPP (OK|ERROR)")[-1:]
        else:
            lines = command(link, "Q9 " + verb, "Q9 END " + verb)
            rows = [line for line in lines if line.startswith("Q9 ")]
        steps.append({"command":verb, "rows":rows})
        if verb != "READ" or any(line.startswith("Q9 OUT ") for line in rows):
            print(verb, " ".join(rows[:-1] or rows), flush=True)
        return rows

    def trial(name):
        start = run(name)
        if not start[0].startswith("Q9 RUN 1 "):
            raise RuntimeError("script not admitted for " + name)
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if any(line.startswith("Q9 OUT ") for line in run("READ")):
                return
            time.sleep(.035)
        raise TimeoutError(name)

    run("MENU")
    for _ in range(fixture["repeat"]):
        run("INVALID")
        run("OPEN")
        run("NATIVE")
        run("IO")
        trial("PANEL")
        for arena in ("SCR","MODEL","FULL"):
            run(arena)
            if arena == "SCR":
                for name in fixture["trials"][:-1]:
                    trial(name)
            trial("PANEL")
            run("FREE")
            trial("PANEL")
        run("MENU")
        run("NATIVE")


def collect(records, bundle, port, attempt):
    manifest_path = bundle/"progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    ident = read_json(records/"image.json")
    board = ident["board"]
    fixture = read_json(p.FIXTURE)
    image = Path(ident["image"])
    version = read_json(image.with_suffix(".attestation.json"))["firmware_version"]
    build = read_json(records/"resource-build.json")
    declared = read_json(bundle/"traces/k210-sky-glide-configuration.jsonl")["build"]
    if (board != target["board"] or binary_digest(image) != target["image_sha256"]
            or build["image_sha256"] != target["image_sha256"]
            or build["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(Path(ident["elf"])) != build["release_elf_sha256"]
            or build["release_elf_sha256"] != declared["registry"]["elf_sha256"]
            or build["fixture_sha256"] != digest(p.FIXTURE) or declared["limits"] != fixture["limits"]
            or any(digest(p.HERE / f) != build["inputs"][f] for f in p.INPUTS)
            or binary_digest(records/p.IMAGE) != build["diagnostic_sha256"]):
        raise ValueError("release, fixture or diagnostic mismatch")
    report = {"event":"resource_budgets","board":board,"build":build,"steps":[],
              "collector_sha256":digest(Path(__file__)),"inventory_helper_sha256":digest(p.HERE/"admission_collect.py")}
    trace = bundle/"traces"/(fixture["id"]+".jsonl")
    trial = records/("resource-"+attempt+".json")
    if trace.exists() or trial.exists() or trace.with_suffix(".bin").exists():
        raise FileExistsError("use a fresh trial directory")
    with session(port,board,version) as (client,report["before"]):
        if client.status().runtime_state in ACTIVE:
            raise RuntimeError("active script")
        report["files_before"] = inventory(client)
    print("before",board,report["files_before"],flush=True)
    try:
        load_ram(port,board,records/p.IMAGE,records/("ram-"+attempt+".log"))
        with session(port,board,version+p.SUFFIX) as (_,report["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port,115200,timeout=.07) as link:
            exercise(link,fixture,report["steps"])
    finally:
        try:
            restore(port,board)
            with session(port,board,version) as (client,report["after"]):
                report["files_after"] = inventory(client)
                report["restored_state"] = client.status().runtime_state
            print("after",board,report["files_after"],flush=True)
        finally:
            write_json(trial,report)
    with trace.open("x",encoding="utf-8",newline="\n") as stream:
        stream.write(json.dumps(report)+"\n")
    with trace.with_suffix(".bin").open("xb") as file:
        file.write((records/p.IMAGE).read_bytes())
    target["resource_budgets"] = {**build,"collector_sha256":report["collector_sha256"],
                                 "inventory_helper_sha256":report["inventory_helper_sha256"]}
    manifest["fixtures_sha256"][p.FIXTURE.stem] = digest(p.FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path,manifest)
    if report["files_before"] != report["files_after"]:
        raise RuntimeError("USERFS was not preserved")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records",type=Path)
    parser.add_argument("bundle",type=Path)
    parser.add_argument("port")
    parser.add_argument("attempt")
    args = parser.parse_args()
    collect(args.records,args.bundle,args.port,args.attempt)
