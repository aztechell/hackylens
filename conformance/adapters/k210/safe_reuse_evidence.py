"""Collect mailbox reuse on the host and bind the two RAM boots to stored raw traces."""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from conformance.adapters.k210 import progress_bounds as progress
from conformance.runner.run import ROOT, digest, read_json

HERE = Path(__file__).parent
FIXTURE = ROOT / "conformance/fixtures/safe_reuse.json"
PROBE = HERE / "safe_reuse_host.c"


def capture(source: Path) -> dict:
    compiler = shutil.which("gcc")
    if not compiler:
        raise RuntimeError("host C compiler required")
    flags = ["-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
             "-Itests", "-Ifirmware/include", "-Ifirmware/src/capabilities",
             "-DMICROPYTHON_BINDING_TESTING", "-DHK_ENABLE_AUDIO_FEATURE=1", "-Ifirmware/src/services",
             "-Ifirmware/src/adapters/micropython", "-Ifirmware/src/drivers", "-Ifirmware/src/config",
             "-Ifirmware/assets", "-Iplatforms/k210/hal"]
    with TemporaryDirectory(dir=ROOT / "build") as temp:
        exe = Path(temp) / "reuse.exe"
        subprocess.run([compiler, *flags, str(PROBE), *progress.BINDING_FILES, "-o", str(exe)],
                       cwd=source, check=True, timeout=90)
        rows = subprocess.check_output([str(exe)], cwd=source, text=True, timeout=15).splitlines()
    inputs = (*progress.BINDING_FILES, "tests/micropython_bindings_harness.c",
              "tests/micropython_binding_test_platform.h")
    return {"lines": rows, "sources": {p: digest(source / p) for p in inputs},
            "probe_sha256": digest(PROBE)}


def attach(records: Path, bundle: Path, attempt: str, host: dict) -> None:
    from conformance.oracle import safe_reuse as oracle

    path = bundle / "progressive-manifest.json"
    manifest = read_json(path)
    target, traces = manifest["target"], bundle / "traces"
    case = read_json(FIXTURE)
    trace = traces / (case["id"] + ".jsonl")
    raw = traces / "k210-safe-reuse.bin"
    if "safe_reuse" in target or trace.exists() or raw.exists():
        raise FileExistsError("safe reuse evidence already present")
    paired = {name: digest(traces / (name + ".jsonl")) for name in oracle.PAIRED}
    if any(manifest["traces_sha256"].get(name) != value for name, value in paired.items()):
        raise ValueError("earlier evidence differs from manifest")
    event = {"event": "safe_reuse", "adapter_sha256": digest(Path(__file__)), "paired": paired,
             "boots": {mode: read_json(records / f"safe-reuse-{mode}-{attempt}.json") for mode in case["modes"]},
             "mailbox": host}
    target["safe_reuse"] = oracle.domain(case, target["board"])
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    shutil.copyfile(records / "safe-reuse.bin", raw)
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    manifest["traces_sha256"][case["id"]] = digest(trace)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
