"""Supply the test model from USERFS for the physical Cube DMA5 trial."""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path

from conformance.adapters.k210 import camera_correspondence as camera, kpu_retirement as kpu
from conformance.adapters.k210.diagnostic import build_diagnostic, patch_text
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json


SUFFIX = "-q03-kpu-userfs"
PROBE = Path(__file__).with_suffix(".c")
PACKAGE = ROOT / "sdcard/hackylens.kmodels/object20"
CHUNK = 240 * 1024
MANIFEST = "q03dma5-manifest.hkai"
LABELS = "q03dma5-labels.txt"


def inputs() -> tuple[dict[str, bytes], dict]:
    model = (PACKAGE / "model.kmodel").read_bytes()
    files = {f"q03dma5-{i // CHUNK:02}.part": model[i:i + CHUNK] for i in range(0, len(model), CHUNK)}
    files[LABELS] = (PACKAGE / "labels.txt").read_bytes()
    files[MANIFEST] = (PACKAGE / "manifest.hkai").read_bytes()
    return files, {"model_bytes": len(model), "model_sha256": sha256(model).hexdigest(),
                   "fixture_files_sha256": {name: sha256(data).hexdigest() for name, data in files.items()}}


def instrument(stage: Path, files: dict[str, bytes], model_bytes: int) -> None:
    kpu.instrument(stage)
    instrument_storage(stage, files, model_bytes)


def instrument_storage(stage: Path, files: dict[str, bytes], model_bytes: int) -> None:
    storage = stage / camera.STORAGE
    parts = ", ".join(f'"{name}"' for name in files if name.endswith(".part"))
    constants = (f"enum {{ Q03_MODEL_BYTES = {model_bytes}, Q03_MODEL_CHUNK = {CHUNK} }};\n"
                 f'static const char q03_model_manifest[] = "{MANIFEST}";\n'
                 f'static const char q03_model_labels[] = "{LABELS}";\n'
                 f"static const char *const q03_model_parts[] = {{{parts}}};\n\n")
    marker = "static uint8_t mounted(void)"
    patch_text(storage, marker, "#include <stdio.h>\n\n" + constants + PROBE.read_text(encoding="utf-8")
               + "\n" + marker)
    marker = "    return hk_sd_present() && file_mount_if_needed() && hk_fat_mounted();"
    patch_text(storage, marker, "    if(q03_model_source_present())\n        return 1U;\n" + marker)
    marker = "    if(!mounted() || !fat_stream_read(&reader->stream, destination, chunk))"
    patch_text(storage, marker, "    if(reader->entry.cluster == Q03_MODEL_CLUSTER ?\n"
               "       !q03_model_read(&reader->entry, reader->position, destination, chunk) :\n"
               "       (!mounted() || !fat_stream_read(&reader->stream, destination, chunk)))")


def fingerprints() -> dict:
    return {"probe_sha256": digest(Path(__file__)), "camera_probe_sha256": digest(camera.PROBE),
            "camera_instrumentation_sha256": digest(Path(camera.__file__)),
            "kpu_instrumentation_sha256": digest(Path(kpu.__file__)), "storage_probe_sha256": digest(PROBE)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--port")
    args = parser.parse_args()
    files, package = inputs()
    records = args.records / "kpu-userfs-source"
    if args.port:
        built = read_json(records / kpu.BUILD)
        if any(built[key] != value for key, value in {**fingerprints(), **package}.items()):
            raise ValueError("the KPU diagnostic does not match the test package and probe")
        kpu.collect(records, args.port, producer=Path(__file__), suffix=SUFFIX, model_files=files)
        return
    identity = read_json(args.records / "image.json")
    if identity["board"] != "sipeed-maix-cube":
        raise ValueError("this substitute SD input fixture is for the Maix Cube")
    records.mkdir(exist_ok=True)
    write_json(records / "image.json", identity)
    sources = (camera.NATIVE, camera.REGISTRY, camera.STORAGE, camera.KPU, kpu.RUNTIME)
    provenance = build_diagnostic(records, kpu.IMAGE, sources,
                                  lambda stage: instrument(stage, files, package["model_bytes"]), SUFFIX)
    write_json(records / kpu.BUILD, {**provenance, **kpu.reset_policy(records), **fingerprints(), **package})


if __name__ == "__main__":
    main()
