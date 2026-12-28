"""Collect linked service routes and dependencies of full and native-only K210 profiles."""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import subprocess
import tempfile

from conformance.adapters.k210.diagnostic import binary_digest
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware, check_arch, check_firmware_symbols


FIXTURE = ROOT / "conformance/fixtures/public_boundary.json"
MIGRATION = FIXTURE.with_name("sky_glide_migration.json")


def prototype(path: Path) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports, calls = [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node.module or ".")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "hl":
            calls.add(node.attr)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
              and len(node.args) >= 2 and isinstance(node.args[0], ast.Name) and node.args[0].id == "hl"
              and isinstance(node.args[1], ast.Constant)):
            calls.add(node.args[1].value)
    return {"source_sha256": digest(path), "imports": sorted(imports), "calls": sorted(calls)}


def inspect_profile(info: dict, case: dict, native: bool) -> dict:
    elf, raw = Path(info["elf"]), Path(info["image"])
    stage = build_firmware.find_sdk() / "src" / elf.name
    if not binary_digest(elf.with_suffix(".bin")) == binary_digest(raw) == info["image_sha256"]:
        raise ValueError("ELF build output differs from the target image")
    declarations = read_json(raw.with_suffix(".attestation.json"))
    if declarations["image"]["sha256"] != info["image_sha256"] or declarations["board_id"] != info["board"]:
        raise ValueError("profile attestation mismatch")
    build = elf.parent
    objcopy = next(build_firmware.find_toolchain_bin().glob("riscv64-unknown-elf-objcopy*"))
    nm = check_arch.find_nm()
    objects = list(build.rglob("*.obj"))
    board = build_firmware.load_board(info["board"])
    providers = check_arch.provider_object_hashes(build, board)
    wanted = [case["native_app"], case["native_core"], *providers]
    if not native:
        wanted += [case["binding"], case["bridge"]]
    routes = {}
    with tempfile.TemporaryDirectory() as tmp:
        for source in wanted:
            obj, = [f for f in objects if f.as_posix().endswith("/" + source + ".obj")]
            dep = Path(str(obj) + ".d").read_text(encoding="utf-8")
            headers = check_arch.dependency_repository_paths(dep)
            sdk = [token.replace("\\", "/").split("/sdk/include/", 1)[1]
                   for token in dep.split() if "/sdk/include/" in token.replace("\\", "/")]
            routes[source] = {"source_sha256": digest(stage / source), "object_sha256": binary_digest(obj),
                              "imports": sorted(check_arch.object_symbols(nm, obj, undefined=True)),
                              "headers": sorted({p for p in headers if p.endswith(".h")}),
                              "sdk_headers": sorted(set(sdk))}
            if source in providers:
                # Build-directory names differ in DWARF. Retain code, data,
                # relocations and the symbol table in the compared objects.
                converted = Path(tmp) / obj.name
                subprocess.run([str(objcopy), "--strip-debug", str(obj), str(converted)], check=True)
                routes[source]["stripped_sha256"] = binary_digest(converted)
    symbols = check_firmware_symbols.read_symbols(elf)
    return {"board": info["board"], "elf_sha256": binary_digest(elf), "image_sha256": binary_digest(raw),
            "linked": sorted(symbols.intersection(case["elf_symbols"] + case["script_symbols"])),
            "apps": declarations["composition"]["enabled_apps"], "routes": routes,
            "providers": sorted(providers), "dependency_errors": check_arch.generated_dependency_failures(build),
            "symbol_errors": check_arch.object_undefined_symbol_failures(build)}


def collect(records: Path, bundle: Path) -> None:
    case = read_json(FIXTURE)
    manifest = read_json(bundle / "progressive-manifest.json")
    target = manifest["target"]
    full = read_json(records / "image.json")
    native = read_json(records / "native-only.json")
    if (any(info["revision"] != manifest["implementation_revision"] or info["board"] != target["board"]
            or info["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"] for info in (full, native))
            or native["full_image_sha256"] != full["image_sha256"] or full["image_sha256"] != target["image_sha256"]):
        raise ValueError("expected full and native-only records for the declared source revision")
    event = {"event": "service_boundary", "revision": full["revision"], "fixture_sha256": digest(FIXTURE),
             "firmware_source_diff_sha256": full["firmware_source_diff_sha256"],
             "prototype": prototype(ROOT / read_json(MIGRATION)["prototype"]),
             "full": inspect_profile(full, case, False), "native": inspect_profile(native, case, True),
             "policy_sha256": digest(check_arch.LAYER_POLICY_PATH),
             "checker_sha256": digest(Path(check_arch.__file__))}
    path = bundle / "traces" / f"{case['id']}.jsonl"
    path.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][case["id"]] = digest(path)
    write_json(bundle / "progressive-manifest.json", manifest)
    print(target["board"], len(event["full"]["providers"]), "provider comparisons recorded")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    collect(args.records, args.bundle)
