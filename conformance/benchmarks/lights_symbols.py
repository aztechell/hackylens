"""Read selected Lights path and MicroPython storage symbol sizes from a K210 ELF."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess


GROUPS = {
    "raw_driver": ("lights_illum_set",),
    "typed_binding": ("k210_lights_set_level",),
    "ownership": ("hk_lights_set_level", "validate_session"),
    "script_binding_and_dispatch": ("binding_led", "micropython_binding_call", "micropython_capability_bridge_tick"),
    "diagnostic_wrappers": ("write_raw", "write_provider", "write_owned"),
    "script_reserved_storage": ("g_heap", "g_shared_storage", "g_control_storage", "g_illumination_lights"),
}


def describe(elf: Path, nm: str) -> dict:
    listing = subprocess.check_output([nm, "-S", "-l", "--radix=d", elf], text=True)
    wanted = {symbol for group in GROUPS.values() for symbol in group}
    found = {}
    for line in listing.splitlines():
        declaration, _, location = line.partition("\t")
        fields = declaration.split()
        if len(fields) != 4 or fields[3] not in wanted:
            continue
        _, size, kind, name = fields
        if name == "g_control_storage" and not any(filename in location for filename in (
            "micropython_binding_transport.c:", "micropython_capability_bridge.c:",
        )):
            continue
        if name in found:
            raise ValueError(f"ambiguous symbol {name}")
        found[name] = {"bytes": int(size), "kind": kind}
    if missing := wanted - found.keys():
        raise ValueError(f"missing symbols in {elf}: {', '.join(sorted(missing))}")
    return {
        "schema_version": 1,
        "elf_sha256": sha256(elf.read_bytes()).hexdigest(),
        "scope": "selected symbol sizes; shared call dependencies and alignment are outside these totals",
        "groups": {name: {"symbols": {symbol: found[symbol] for symbol in group},
                         "sum_bytes": sum(found[symbol]["bytes"] for symbol in group)}
                   for name, group in GROUPS.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("--nm", default="riscv64-unknown-elf-nm")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = describe(args.elf, args.nm)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
