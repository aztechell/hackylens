"""Check linked native registry membership and read-only storage on K210."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
import tomllib


DESCRIPTOR_PREFIX = "hk_generated_app_"
TABLE = "g_hk_generated_apps"
COUNT = "g_hk_generated_app_count"
LIMIT_FIELDS = ("static_ram_bytes", "stack_bytes", "state_bytes", "state_alignment",
                "tick_interval_us", "tick_budget_us", "render_budget_us")
SECTION = re.compile(r"^\s*\d+\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+[0-9a-f]+\s+"
                     r"([0-9a-f]+)\s+2\*\*\d+\s*\n[^\S\r\n]*(.*)$", re.MULTILINE)
OBJECT = re.compile(r"^([0-9a-f]+)\s+[lgw]\s+O\s+(\S+)\s+([0-9a-f]+)\s+(\S+)\s*$", re.MULTILINE)


def inspect(elf: Path, attestation: Path, objdump: str, *,
            build_record: Path | None = None, app_manifests: Path | None = None) -> dict:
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
    all_objects = {name: (int(address, 16), section, int(size, 16))
                   for address, section, size, name in OBJECT.findall(listing)}
    objects = {name: value for name, value in all_objects.items()
               if name in {TABLE, COUNT} or name.startswith(DESCRIPTOR_PREFIX)}
    if objects.keys() != expected.keys() | {TABLE, COUNT}:
        raise ValueError("Linked registry symbols differ from the attested native app set")

    def section_holding(address: int, length: int, required: set[str], forbidden=()) -> str | None:
        return next((name for name, (size, start, _, flags) in sections.items()
                     if required <= flags and not flags.intersection(forbidden)
                     and start <= address and address + length <= start + size), None)

    def readonly_bytes(name: str, address: int, section: str, size: int) -> bytes:
        section_size, base, offset, flags = sections[section]
        relative = address - base
        if not {"CONTENTS", "ALLOC", "READONLY"} <= flags or relative < 0 or not size or relative + size > section_size:
            raise ValueError(f"{name} is not stored entirely in a read-only allocated section")
        content = image[offset + relative:offset + relative + size]
        if len(content) != size:
            raise ValueError(f"Truncated ELF storage for {name}")
        return content

    values = {name: readonly_bytes(name, *location) for name, location in objects.items()}

    if values[COUNT] != bytes([len(expected)]) or len(values[TABLE]) != 8 * (len(expected) + 1):
        raise ValueError("Linked registry count or table size differs from the attested app set")
    addresses = [pointer for pointer, in struct.iter_unpack("<Q", values[TABLE])]
    descriptors = {objects[name][0]: name for name in expected}
    if (addresses[-1] != 0 or len(descriptors) != len(expected)
            or len(set(addresses[:-1])) != len(expected) or set(addresses[:-1]) != set(descriptors)):
        raise ValueError("Linked registry pointers do not identify each enabled descriptor exactly once")
    ordered = [descriptors[address] for address in addresses[:-1]]

    result = {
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
    if (build_record is None) != (app_manifests is None):
        raise ValueError("Descriptor verification requires both the build record and the app manifest directory")
    if build_record is None:
        return result

    build_bytes = build_record.read_bytes()
    declared = json.loads(build_bytes)
    candidates = [board for board in declared["boards"] if board["board_id"] == build["board_id"]]
    if len(candidates) != 1 or candidates[0]["attestation"] != build:
        raise ValueError("Cross-build record and supplied image attestation disagree")
    limits_by_id = candidates[0]["native_descriptor_limits"]
    if set(limits_by_id) != set(enabled):
        raise ValueError("Build declaration does not identify the limits of every enabled app")
    manifests = {}
    for path in sorted(app_manifests.rglob("app.toml")):
        raw = path.read_bytes()
        manifest = tomllib.loads(raw.decode("utf-8"))
        app_id = manifest["id"]
        if app_id in manifests:
            raise ValueError(f"Duplicate declared app identity {app_id}")
        manifests[app_id] = (manifest, sha256(raw.replace(b"\r\n", b"\n")).hexdigest())

    for app in result["entries"]:
        app_id = app["id"]
        manifest, manifest_sha = manifests[app_id]
        data = values[app["symbol"]]
        # RV64 offsets in the private hk_app_t and public hk_app_v2_entry_t layouts.
        if len(data) != 112 or struct.unpack_from("<HH", data) != (len(data), 1):
            raise ValueError(f"{app_id}: unsupported or malformed native descriptor")
        id_address = struct.unpack_from("<Q", data, 8)[0]
        id_bytes = app_id.encode("ascii") + b"\0"
        id_section = section_holding(id_address, len(id_bytes), {"ALLOC", "READONLY"})
        if id_section is None or readonly_bytes(app_id, id_address, id_section, len(id_bytes)) != id_bytes:
            raise ValueError(f"{app_id}: embedded stable identity differs from the manifest")
        entry = manifest["entry"]
        entry_pointer = struct.unpack_from("<Q", data, 40)[0]
        entry_address, entry_section, entry_size = all_objects[entry]
        if entry_pointer != entry_address or entry_size != 48:
            raise ValueError(f"{app_id}: linked lifecycle entry differs from the manifest")
        state, capacity, start, event, _, stop = struct.unpack(
            "<QI4xQQQQ", readonly_bytes(entry, entry_address, entry_section, entry_size))
        state_section = section_holding(state, capacity, {"ALLOC"}, ("READONLY", "CODE"))
        limits = dict(zip(LIMIT_FIELDS, struct.unpack_from("<7I", data, 64), strict=True))
        if (any(limits[field] != value for field, value in limits_by_id[app_id].items())
                or not all(limits.values()) or limits["state_alignment"] != 16
                or state_section is None or state % limits["state_alignment"]
                or not limits["state_bytes"] <= min(capacity, limits["static_ram_bytes"])
                or not all(section_holding(callback, 1, {"ALLOC", "CODE"}) for callback in (start, event, stop))):
            raise ValueError(f"{app_id}: linked state or scheduling limits fail the build declaration")
        if (limits["tick_interval_us"] != manifest["tick_ms"] * 1_000
                or limits["tick_budget_us"] != manifest.get("tick_budget_ms", manifest["tick_ms"]) * 1_000):
            raise ValueError(f"{app_id}: linked timer limits differ from the raw manifest")
        app.update(entry=entry, state_capacity_bytes=capacity, state_section=state_section, limits=limits,
                   required=manifest["requires"], optional=manifest.get("optional", []),
                   app_manifest_sha256=manifest_sha)
    result.update(implementation_revision=declared["implementation_revision"],
                  build_record_sha256=sha256(build_bytes).hexdigest())
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("attestation", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--objdump", default="objdump")
    parser.add_argument("--build-record", type=Path)
    parser.add_argument("--app-manifests", type=Path)
    args = parser.parse_args()
    result = inspect(args.elf, args.attestation, args.objdump,
                     build_record=args.build_record, app_manifests=args.app_manifests)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{result['board']}: {len(result['entries'])} unique read-only descriptors and matching registry")


if __name__ == "__main__":
    main()
