"""Bind the two physical Sky Glide traces to the same K210 source claim."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210.launcher_probe import write_json
from conformance.adapters.k210.sky_glide_migration import FIXTURE, fingerprints
from conformance.oracle import sky_glide
from conformance.runner.run import digest, read_json


def collect(bundles: list[Path]) -> None:
    case = read_json(FIXTURE)
    sources = fingerprints(case)
    entries, events = {}, []
    for bundle in bundles:
        manifest = read_json(bundle / "progressive-manifest.json")
        target = manifest["target"]
        trace = bundle / "traces" / f"{case['id']}.jsonl"
        if (manifest["traces_sha256"][case["id"]] != digest(trace)
                or any(target["sky_glide"][k] != v for k, v in sources.items())):
            raise ValueError("the suite, task sources or on-board trace changed")
        entries[target["board"]] = (bundle, manifest)
        events.append({"event": "sky_glide_board", "revision": manifest["implementation_revision"],
                       "target": {k: target[k] for k in ("board", "environment", "image_sha256",
                                  "firmware_source_diff_sha256", "dual_execution", "sky_glide")},
                       "trace_sha256": digest(trace), "trace_jsonl": trace.read_text(encoding="utf-8")})
    events.sort(key=lambda e: e["target"]["board"])
    for _, manifest in entries.values():
        sky_glide.check_portability(case, events, manifest, digest(FIXTURE))
    name = "sky-glide-k210-portability"
    for bundle, manifest in entries.values():
        trace = bundle / "traces" / f"{name}.jsonl"
        trace.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8", newline="\n")
        manifest["traces_sha256"][name] = digest(trace)
        write_json(bundle / "progressive-manifest.json", manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", type=Path, nargs=2)
    collect(parser.parse_args().bundles)
