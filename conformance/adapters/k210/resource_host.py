"""Supplement device pressure with the staged USERFS and dirty-list implementations on a PC."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from conformance.adapters.k210 import plane_claims, resource_probe
from conformance.adapters.k210.diagnostic import binary_digest
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware

HERE = Path(__file__).parent
FILES = ("firmware/src/storage/userfs.c","firmware/src/storage/userfs.h","firmware/src/storage/internal_flash.h",
         "firmware/src/core/hk_binary.c","firmware/src/core/hk_binary.h","lfs.c","lfs.h","lfs_util.c","lfs_util.h")
SUPPORT = ("tests/userfs_harness.c","conformance/adapters/k210/resource_userfs.c",
           "conformance/adapters/k210/resource_display.c","conformance/adapters/k210/resource_host.py",
           "conformance/adapters/k210/plane_claims.py")


def capture(records, bundle):
    target = read_json(bundle/"progressive-manifest.json")["target"]
    image = read_json(records/"image.json")
    compiled = read_json(records/"resource-build.json")
    stage = build_firmware.find_sdk()/"src"/Path(image["elf"]).name
    if (binary_digest(Path(image["elf"])) != compiled["release_elf_sha256"]
            or image["image_sha256"] != target["image_sha256"]
            or binary_digest(Path(image["image"])) != target["image_sha256"]
            or target["board"] != image["board"]):
        raise ValueError("wrong target")
    compiler = shutil.which("gcc")
    if not compiler:
        raise RuntimeError("host gcc required")
    with TemporaryDirectory(dir=ROOT/"build") as temp:
        exe=Path(temp)/"files.exe"
        cmd=[compiler,"-std=c11","-O1","-Wall","-Wextra","-Werror","-DUSERFS_TESTING","-DLFS_NO_MALLOC",
             "-DLFS_NAME_MAX=63","-DLFS_NO_DEBUG","-DLFS_NO_WARN","-DLFS_NO_ERROR","-DLFS_NO_TRACE",
             *(f"-I{stage/p}" for p in ("firmware/src/storage","firmware/src/core",".")),
             str(HERE/"resource_userfs.c"),*(str(stage/f) for f in FILES if f.endswith(".c")),"-o",str(exe)]
        subprocess.run(cmd,cwd=ROOT,check=True,timeout=60)
        lines=subprocess.check_output([str(exe)],cwd=ROOT,text=True,timeout=30).splitlines()
        binary=binary_digest(exe)
    case=read_json(ROOT/"conformance/fixtures/plane_claims.json")
    with patch.object(plane_claims, "HARNESS", HERE/"resource_display.c"):
        lcd=plane_claims.host_trial(stage,target["board"],case)
    return {"event":"resource_host","board":target["board"], "image_sha256":target["image_sha256"],
            "release_elf_sha256":compiled["release_elf_sha256"],"fixture_sha256":digest(resource_probe.FIXTURE),
            "support":{name:digest(ROOT/name) for name in SUPPORT},"sources":{name:digest(stage/name) for name in FILES},
            "backend":"littlefs-ram-flash","executable_sha256":binary,"lines":lines,"display":lcd}


def attach(records,bundle):
    event=capture(records,bundle)
    path=bundle/"traces/k210-budget-host.jsonl"
    data=json.dumps(event)+"\n"
    if path.exists() and read_json(path)!=event:
        raise FileExistsError(path)
    path.write_text(data,encoding="utf-8",newline="\n")
    manifest=bundle/"progressive-manifest.json"
    body=read_json(manifest)
    body["traces_sha256"][path.stem]=digest(path)
    manifest.write_text(json.dumps(body,indent=2)+"\n",encoding="utf-8",newline="\n")
    print(event["board"],event["lines"],event["display"]["lines"][:12])


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records",type=Path)
    parser.add_argument("bundle",type=Path)
    args=parser.parse_args()
    attach(args.records,args.bundle)
