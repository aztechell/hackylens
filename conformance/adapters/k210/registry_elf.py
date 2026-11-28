"""Check linked native registry membership and read-only storage on K210."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess


DESCRIPTOR_PREFIX = "hk_generated_app_"
TABLE = "g_hk_generated_apps"
COUNT = "g_hk_generated_app_count"
SECTION = re.compile(r"^\s*\d+\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+[0-9a-f]+\s+"
                     r"([0-9a-f]+)\s+2\*\*\d+\s*\n[^\S\r\n]*(.*)$", re.MULTILINE)
OBJECT = re.compile(r"^([0-9a-f]+)\s+[lgw]\s+O\s+(\S+)\s+([0-9a-f]+)\s+(\S+)\s*$", re.MULTILINE)


def inspect(elf: Path, attestation: Path, objdump: str) -> dict:
    image = elf.read_bytes()
    if image[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", image, 18)[0] != 243:
        raise ValueError("Expected a little-endian RISC-V ELF64 executable")
    metadata = attestation.read_bytes()
    build = json.loads(metadata)
    enabled = build["composition"]["enabled_apps"]
    expected = {DESCRIPTOR_PREFIX + identity.replace("-", "_"): identity for identity in enabled}
    if len(expected) != len(enabled):
        raise ValueError("App identities do not map to distinct descriptor symbols")

    listing = subprocess.check_output([objdump, "-h", "-t", str(elf)], text=True, encoding="utf-8")
    sections = {name: (int(size, 16), int(address, 16), int(offset, 16), set(flags.split(", ")))
                for name, size, address, offset, flags in SECTION.findall(listing)}
    objects = {name: (int(address, 16), section, int(size, 16))
               for address, section, size, name in OBJECT.findall(listing)
               if name in {TABLE, COUNT} or name.startswith(DESCRIPTOR_PREFIX)}
    if objects.keys() != expected.keys() | {TABLE, COUNT}:
        raise ValueError("Linked registry symbols differ from the attested native app set")

    values = {}
    for name, (address, section, size) in objects.items():
        section_size, base, offset, flags = sections[section]
        relative = address - base
        if not {"CONTENTS", "ALLOC", "READONLY"} <= flags or relative < 0 or not size or relative + size > section_size:
            raise ValueError(f"{name} is not stored entirely in a read-only allocated section")
        values[name] = image[offset + relative:offset + relative + size]
        if len(values[name]) != size:
            raise ValueError(f"Truncated ELF storage for {name}")

    if values[COUNT] != bytes([len(expected)]) or len(values[TABLE]) != 8 * (len(expected) + 1):
        raise ValueError("Linked registry count or table size differs from the attested app set")
    addresses = [pointer for pointer, in struct.iter_unpack("<Q", values[TABLE])]
    descriptors = {objects[name][0]: name for name in expected}
    if (addresses[-1] != 0 or len(descriptors) != len(expected)
            or len(set(addresses[:-1])) != len(expected) or set(addresses[:-1]) != set(descriptors)):
        raise ValueError("Linked registry pointers do not identify each enabled descriptor exactly once")
    ordered = [descriptors[address] for address in addresses[:-1]]

    return {
        "schema_version": 1,
        "board": build["board_id"],
        "elf_sha256": sha256(image).hexdigest(),
        "attestation_sha256": sha256(metadata).hexdigest(),
        "firmware_image_sha256": build["image"]["sha256"],
        "registry_section": objects[TABLE][1],
        "count_section": objects[COUNT][1],
        "entries": [{"id": expected[name], "symbol": name, "section": objects[name][1],
                     "descriptor_bytes": objects[name][2]}
                    for name in ordered],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("attestation", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--objdump", default="objdump")
    args = parser.parse_args()
    result = inspect(args.elf, args.attestation, args.objdump)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{result['board']}: {len(result['entries'])} unique read-only descriptors and matching registry")


if __name__ == "__main__":
    main()
