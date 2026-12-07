#!/usr/bin/env python3
"""Build HackyLens firmware through Kendryte standalone SDK."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from board_contract import Board, ContractError, load_board, partition_by_name
from check_board_ports import compile_conformance_board
from firmware_attestation import (
    FULL_APP_IDS as ATTESTED_FULL_APP_IDS,
    write as write_build_attestation,
)
from gen_board import write_board_config
from firmware_sidecar import write as write_flash_sidecar
import app_composition
import service_bindings

WORKSPACE = ROOT.parent
LOCAL_DEPS = ROOT / "_deps"
LEGACY_DEPS = WORKSPACE / "hackylens-legacy" / "_deps"
K210_IMAGE_OVERHEAD = 37
MICROPYTHON_NATIVE_POLL_PATCH = (
    ROOT / "firmware" / "third_party" / "micropython" /
    "patches" / "0001-poll-native-iterators.patch"
)
# Commit timestamp of the pinned MicroPython v1.28.0 revision.  Its generator
# otherwise embeds the host calendar date and changes an identical firmware
# image when a qualification build crosses midnight.
MICROPYTHON_SOURCE_DATE_EPOCH = "1775481169"
SEMVER_RE = re.compile(
    r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
)

APP_MANIFEST_MODEL = app_composition.load_model()
APP_MANIFESTS = app_composition.app_map(APP_MANIFEST_MODEL)
APP_MODULES = {
    app_id: app_composition.enable_definition(app_id)
    for app_id in APP_MANIFESTS
}
APP_SOURCE_DIRS = {
    app_id: Path("firmware/src/apps") / str(app["directory"])
    for app_id, app in APP_MANIFESTS.items()
}
APP_SOURCE_FILES = {
    app_id: frozenset(directory / source for source in APP_MANIFESTS[app_id]["sources"])
    for app_id, directory in APP_SOURCE_DIRS.items()
}
APP_INCLUDE_DIRS = {
    app_id: tuple([
        directory,
        *(directory / include for include in APP_MANIFESTS[app_id]["private_includes"]),
    ])
    for app_id, directory in APP_SOURCE_DIRS.items()
}
if set(APP_MODULES) != ATTESTED_FULL_APP_IDS:
    raise RuntimeError(
        "build app registry does not match firmware-attestation full composition"
    )

def load_app_requirements() -> dict[str, set[str]]:
    return {name: set(app["requires"]) for name, app in APP_MANIFESTS.items()}


def apps_requiring_legacy(requirement: str) -> frozenset[str]:
    return frozenset(
        app_id for app_id, requirements in load_app_requirements().items()
        if requirement in requirements
    )


CAMERA_APP_IDS = apps_requiring_legacy("camera")
DETECTOR_FLAGS = {
    "qr-decoder": "HK_ENABLE_QR_DECODER",
    "apriltag-decoder": "HK_ENABLE_APRILTAG_DECODER",
    "face-detector": "HK_ENABLE_FACE_DETECTOR",
    "object-detector": "HK_ENABLE_OBJECT_DETECTOR",
}
DETECTOR_CONSUMERS = {name: apps_requiring_legacy(name) for name in DETECTOR_FLAGS}


def detector_enabled(service: str, disabled_apps: set[str]) -> bool:
    return bool(DETECTOR_CONSUMERS[service] - disabled_apps)


def select_services(
    board: Board,
    disabled_apps: set[str],
    required_apps: set[str],
    disabled_capabilities: set[str],
) -> service_bindings.Selection:
    try:
        return service_bindings.select(board, disabled_apps, required_apps,
                                       disabled_capabilities, model=APP_MANIFEST_MODEL)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def compose_apps(board: Board, disabled_apps: set[str],
                 required_apps: set[str]) -> tuple[set[str], list[dict[str, object]]]:
    """Compatibility tuple for callers that only need app exclusions."""

    composition = select_services(
        board, disabled_apps, required_apps, set()
    )
    return set(composition.disabled_apps), list(composition.exclusions)


CAMERA_FEATURE_SOURCE_MODULES = {
    Path("firmware/src/core/color_tracker.c"),
    Path("firmware/src/core/color_tracker.h"),
    Path("firmware/src/drivers/camera_sensor.c"),
    Path("firmware/src/drivers/camera_sensor.h"),
    Path("firmware/src/drivers/ov7740_sensor.c"),
    Path("firmware/src/drivers/ov7740_sensor.h"),
    Path("firmware/src/controllers/camera_runtime_controller.c"),
    Path("firmware/src/controllers/camera_runtime_controller.h"),
    Path("firmware/src/controllers/camera_client_preview.c"),
    Path("firmware/src/controllers/camera_client_preview.h"),
    Path("firmware/src/controllers/debug_camera_controller.c"),
    Path("firmware/src/controllers/debug_camera_controller.h"),
    Path("firmware/src/drivers/camera_stream.c"),
    Path("firmware/src/drivers/camera_stream.h"),
    Path("firmware/src/drivers/ov2640_sensor.c"),
    Path("firmware/src/drivers/ov2640_sensor.h"),
    Path("platforms/k210/hal/hal_camera_bus.h"),
    Path("platforms/k210/hal/hal_camera_bus_dvp.c"),
    Path("platforms/k210/hal/hal_camera_bus_i2c.c"),
    Path("platforms/k210/hal/hal_dvp.c"),
    Path("platforms/k210/hal/hal_dvp.h"),
}
for camera_path in (ROOT / "firmware" / "src" / "services").glob("camera_*"):
    CAMERA_FEATURE_SOURCE_MODULES.add(camera_path.relative_to(ROOT))
for camera_path in (ROOT / "firmware" / "src" / "services" / "internal").glob("camera_*"):
    CAMERA_FEATURE_SOURCE_MODULES.add(camera_path.relative_to(ROOT))
for camera_path in (ROOT / "firmware" / "src" / "ui").glob("camera_*"):
    CAMERA_FEATURE_SOURCE_MODULES.add(camera_path.relative_to(ROOT))

CAMERA_AI_INPUT_SOURCE_MODULES = {
    Path("firmware/src/core/camera_ai_transform.c"),
    Path("firmware/src/core/camera_ai_transform.h"),
    Path("firmware/src/services/camera_ai_input.c"),
    Path("firmware/src/services/camera_ai_input.h"),
}

FACE_DETECT_SOURCE_MODULES = {
    Path("firmware/src/services/face_detect_detector.c"),
    Path("firmware/src/services/face_detect_detector.h"),
}
OBJECT_DETECT_SOURCE_MODULES = {
    path.relative_to(ROOT)
    for path in (ROOT / "firmware" / "src" / "services").glob("object_detect_*")
}
QR_DECODER_SOURCE_MODULES = {
    Path("firmware/src/services/qr_decoder_engine.c"),
    Path("firmware/src/services/qr_decoder_engine.h"),
    Path("firmware/src/services/qr_luma.c"),
    Path("firmware/src/services/qr_luma.h"),
}
APRILTAG_DECODER_SOURCE_MODULES = {
    Path("firmware/src/services/apriltag_decoder.c"),
    Path("firmware/src/services/apriltag_decoder.h"),
}

CORE1_EXECUTOR_SOURCE_MODULES = {
    Path("firmware/src/services/core1_executor.c"),
    Path("firmware/src/services/core1_executor.h"),
}

MICROPYTHON_FEATURE_SOURCE_MODULES = {
    Path("firmware/src/internal/boot_internal.c"),
    Path("firmware/src/internal/boot_internal.h"),
    Path("platforms/k210/hal/hal_watchdog.c"),
    Path("platforms/k210/hal/hal_watchdog.h"),
    Path("firmware/src/services/hmpy_codec.c"),
    Path("firmware/src/services/hmpy_codec.h"),
    Path("firmware/src/services/hmpy_session.c"),
    Path("firmware/src/services/hmpy_session.h"),
    Path("firmware/src/services/micropython_program.c"),
    Path("firmware/src/services/micropython_program.h"),
    Path("firmware/src/services/micropython_binding_transport.c"),
    Path("firmware/src/services/micropython_binding_transport.h"),
    Path("firmware/src/adapters/micropython/micropython_capability_bridge.c"),
    Path("firmware/src/adapters/micropython/micropython_capability_bridge.h"),
    Path("firmware/src/adapters/micropython/micropython_camera_codes.c"),
    Path("firmware/src/adapters/micropython/micropython_camera_codes.h"),
    Path("firmware/src/services/micropython_port.c"),
    Path("firmware/src/services/micropython_runtime.c"),
    Path("firmware/src/services/micropython_runtime.h"),
    Path("firmware/src/storage/userfs.c"),
    Path("firmware/src/storage/userfs.h"),
}

TARGETS = {
    "full": {
        "project": "hackylens_full",
        "output": "hackylens-full.bin",
        "build_dir": "sdk-full",
        "target_source": ROOT / "firmware" / "targets" / "full.c",
    },
}


def dep_roots() -> list[Path]:
    return [LOCAL_DEPS, LEGACY_DEPS]


def find_sdk() -> Path | None:
    candidates: list[Path] = []
    if os.environ.get("KENDRYTE_SDK_DIR"):
        candidates.append(Path(os.environ["KENDRYTE_SDK_DIR"]))
    for root in dep_roots():
        candidates.append(root / "kendryte-standalone-sdk")
    for path in candidates:
        if (path / "CMakeLists.txt").is_file() and (path / "lib").is_dir():
            return path.resolve()
    return None


def find_toolchain_bin() -> Path | None:
    candidates: list[Path] = []
    if os.environ.get("KENDRYTE_TOOLCHAIN_BIN"):
        candidates.append(Path(os.environ["KENDRYTE_TOOLCHAIN_BIN"]))
    for name in ("riscv64-unknown-elf-gcc.exe", "riscv64-unknown-elf-gcc"):
        exe = shutil.which(name)
        if exe:
            candidates.append(Path(exe).parent)
    for root in dep_roots():
        if root.is_dir():
            for name in ("riscv64-unknown-elf-gcc.exe", "riscv64-unknown-elf-gcc"):
                candidates.extend(path.parent for path in root.rglob(name) if path.is_file())
    for path in candidates:
        for exe_name in ("riscv64-unknown-elf-gcc.exe", "riscv64-unknown-elf-gcc"):
            if (path / exe_name).is_file():
                return path.resolve()
    return None


def find_micropython() -> Path | None:
    candidates: list[Path] = []
    if os.environ.get("HACKYLENS_MICROPYTHON_DIR"):
        candidates.append(Path(os.environ["HACKYLENS_MICROPYTHON_DIR"]))
    for root in dep_roots():
        candidates.append(root / "micropython")
    for path in candidates:
        if (path / "ports" / "embed" / "embed.mk").is_file():
            return path.resolve()
    return None


def find_littlefs() -> Path | None:
    candidates: list[Path] = []
    if os.environ.get("HACKYLENS_LITTLEFS_DIR"):
        candidates.append(Path(os.environ["HACKYLENS_LITTLEFS_DIR"]))
    for root in dep_roots():
        candidates.append(root / "littlefs")
    for path in candidates:
        if all((path / name).is_file() for name in
               ("lfs.c", "lfs.h", "lfs_util.c", "lfs_util.h")):
            return path.resolve()
    return None


def run(cmd: list[str], cwd: Path | None = None) -> None:
    print("+ " + " ".join(str(part) for part in cmd))
    subprocess.run(cmd, cwd=cwd, check=True)


def read_firmware_version(path: Path | None = None) -> str:
    version_path = path if path is not None else ROOT / "VERSION"
    version = version_path.read_text(encoding="utf-8").strip()
    if not SEMVER_RE.fullmatch(version):
        raise RuntimeError(f"invalid semantic version in {version_path}: {version!r}")
    return version


def cmake_path(path: Path) -> str:
    return str(path).replace("\\", "/")


def find_git_bash() -> tuple[Path, Path] | None:
    git = shutil.which("git")
    if not git:
        return None
    git_path = Path(git).resolve()
    for root in (git_path.parent.parent, git_path.parent):
        bash = root / "bin" / "bash.exe"
        usr_bin = root / "usr" / "bin"
        if bash.is_file() and usr_bin.is_dir():
            return bash, usr_bin
    return None


def apply_micropython_native_poll_patch(package: Path) -> None:
    git = shutil.which("git")
    if not git:
        raise RuntimeError("git is required to apply the pinned MicroPython port patch")
    if not MICROPYTHON_NATIVE_POLL_PATCH.is_file():
        raise RuntimeError(
            f"MicroPython native-poll patch not found: {MICROPYTHON_NATIVE_POLL_PATCH}"
        )
    runtime_source = package / "py" / "runtime.c"
    if not runtime_source.is_file():
        raise RuntimeError(f"MicroPython runtime source not found: {runtime_source}")

    try:
        package_relative = package.resolve().relative_to(ROOT.resolve())
    except ValueError:
        apply_cwd = package
        directory_arg: list[str] = []
    else:
        apply_cwd = ROOT
        directory_arg = [f"--directory={cmake_path(package_relative)}"]
    base_cmd = [git, "apply", *directory_arg]
    run([*base_cmd, "--check", str(MICROPYTHON_NATIVE_POLL_PATCH)], cwd=apply_cwd)
    run([*base_cmd, str(MICROPYTHON_NATIVE_POLL_PATCH)], cwd=apply_cwd)
    patched = runtime_source.read_text(encoding="utf-8")
    if patched.count("MICROPY_PORT_ITERNEXT_HOOK") != 2:
        raise RuntimeError("MicroPython native iterator poll patch is incomplete")


def micropython_build_environment() -> dict[str, str]:
    env = os.environ.copy()
    # Exact-image builds must not inherit a caller-selected wall-clock value.
    env["SOURCE_DATE_EPOCH"] = MICROPYTHON_SOURCE_DATE_EPOCH
    return env


def generate_micropython_embed(micropython: Path) -> Path:
    config_dir = ROOT / "firmware" / "third_party" / "micropython"
    makefile = config_dir / "micropython_embed.mk"
    work = ROOT / "build" / "micropython-embed-work"
    package = ROOT / "build" / "micropython_embed"
    make = shutil.which("mingw32-make") if os.name == "nt" else shutil.which("make")
    if not make:
        raise RuntimeError("GNU make is required to generate the MicroPython embed package")

    env = micropython_build_environment()
    makefile_arg = cmake_path(Path(os.path.relpath(makefile, config_dir)))
    micropython_arg = cmake_path(Path(os.path.relpath(micropython, config_dir)))
    work_arg = cmake_path(Path(os.path.relpath(work, config_dir)))
    package_arg = cmake_path(Path(os.path.relpath(package, config_dir)))
    cmd = [
        make,
        "-f", makefile_arg,
        f"MICROPYTHON_TOP={micropython_arg}",
        f"BUILD={work_arg}",
        f"PACKAGE_DIR={package_arg}",
        f"PYTHON={cmake_path(Path(sys.executable))}",
    ]
    if os.name == "nt":
        git_bash = find_git_bash()
        if not git_bash:
            raise RuntimeError("Git for Windows bash/coreutils are required to generate MicroPython")
        bash, usr_bin = git_bash
        env["PATH"] = str(usr_bin) + os.pathsep + env.get("PATH", "")
        cmd.append(f"SHELL={cmake_path(bash)}")

    print(f"[GENERATE] MicroPython embed from {micropython}")
    print("+ " + " ".join(str(part) for part in cmd))
    subprocess.run(cmd, cwd=config_dir, env=env, check=True)
    required = (
        package / "genhdr" / "qstrdefs.generated.h",
        package / "genhdr" / "moduledefs.h",
        package / "port" / "micropython_embed.h",
    )
    if any(not path.is_file() for path in required):
        raise RuntimeError(f"MicroPython embed generator produced an incomplete package: {package}")
    apply_micropython_native_poll_patch(package)
    return package


def app_include_sets(
    stage: Path,
    disabled_apps: set[str],
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    allowed = tuple(sorted({
        stage / include
        for app_id, includes in APP_INCLUDE_DIRS.items()
        if app_id not in disabled_apps
        for include in includes
    }))
    app_root = stage / "firmware" / "src" / "apps"
    implicit = {
        header.parent
        for header in app_root.rglob("*.h")
        if header.is_file()
    } if app_root.is_dir() else set()
    return allowed, tuple(sorted(implicit - set(allowed)))


def write_project_cmake(
    stage: Path,
    package: Path | None,
    board: Board,
    disabled_apps: set[str] | None = None,
    *,
    sky_glide_bench: bool = False,
    uart_logger_bench: bool = False,
) -> None:
    allowed_app_includes, forbidden_app_includes = app_include_sets(
        stage, disabled_apps or set()
    )
    lines = [
        "# Generated by tools/build_firmware.py",
        "# The legacy SDK recursively promotes every header directory to -I.",
        "# Remove accidental roots, then add only manifest-authorized app roots.",
        "set(_HACKYLENS_CAPABILITY_LEAF \"${CMAKE_CURRENT_LIST_DIR}/firmware/include/hackylens/capability\")",
        "set(_HACKYLENS_FORBIDDEN_APP_INCLUDE_DIRS",
        *(f'    "{cmake_path(path)}"' for path in forbidden_app_includes),
        ")",
        "function(_hackylens_prune_implicit_includes directory)",
        "    get_property(_targets DIRECTORY \"${directory}\" PROPERTY BUILDSYSTEM_TARGETS)",
        "    foreach(_target IN LISTS _targets)",
        "        get_target_property(_includes ${_target} INCLUDE_DIRECTORIES)",
        "        if(_includes)",
        "            list(REMOVE_ITEM _includes \"${_HACKYLENS_CAPABILITY_LEAF}\")",
        "            list(REMOVE_ITEM _includes ${_HACKYLENS_FORBIDDEN_APP_INCLUDE_DIRS})",
        "            set_property(TARGET ${_target} PROPERTY INCLUDE_DIRECTORIES \"${_includes}\")",
        "        endif()",
        "    endforeach()",
        "    get_property(_subdirectories DIRECTORY \"${directory}\" PROPERTY SUBDIRECTORIES)",
        "    foreach(_subdirectory IN LISTS _subdirectories)",
        "        _hackylens_prune_implicit_includes(\"${_subdirectory}\")",
        "    endforeach()",
        "endfunction()",
        "_hackylens_prune_implicit_includes(\"${SDK_ROOT}\")",
        "target_include_directories(${PROJECT_NAME} PRIVATE",
        f'    "{cmake_path(stage)}"',
        f'    "{cmake_path(stage / "firmware" / "include")}"',
        f'    "{cmake_path(stage / "sdk" / "include")}"',
        f'    "{cmake_path(stage / "platforms" / "k210" / "hal")}"',
        *(f'    "{cmake_path(path)}"' for path in allowed_app_includes),
        ")",
    ]
    if sky_glide_bench:
        lines.append("target_compile_definitions(${PROJECT_NAME} PRIVATE HK_SKY_GLIDE_BENCH)")
    if uart_logger_bench:
        lines.append("target_compile_definitions(${PROJECT_NAME} PRIVATE HK_UART_LOGGER_BENCH)")
    if detector_enabled("qr-decoder", disabled_apps or set()):
        # K210 has a single-precision FPU. Use it for quirc's grid fitting
        # and select math functions that keep the calculations in float.
        lines.extend([
            "target_compile_definitions(${PROJECT_NAME} PRIVATE",
            "    QUIRC_FLOAT_TYPE=float",
            "    QUIRC_USE_FLOAT_MATH",
            ")",
        ])
    if package is not None:
        sources = [
            path for path in sorted(package.rglob("*.c"))
            if path.relative_to(package).as_posix() != "port/mphalport.c"
        ]
        if not sources:
            raise RuntimeError(f"MicroPython embed package contains no C sources: {package}")
        lines.append("set(HACKYLENS_MICROPYTHON_SOURCES")
        lines.extend(f'    "{cmake_path(path)}"' for path in sources)
        lines.extend([
            ")",
            "target_sources(${PROJECT_NAME} PRIVATE ${HACKYLENS_MICROPYTHON_SOURCES})",
            "target_include_directories(${PROJECT_NAME} PRIVATE",
            f'    "{cmake_path(ROOT / "firmware" / "third_party" / "micropython")}"',
            f'    "{cmake_path(package)}"',
            ")",
            "target_compile_definitions(${PROJECT_NAME} PRIVATE",
            "    LFS_NO_MALLOC",
            "    LFS_NAME_MAX=63",
            ")",
        ])
    lines.append("")
    (stage / "project.cmake").write_text("\n".join(lines), encoding="utf-8")


def write_reproducible_path_map(path: Path, sdk: Path) -> None:
    """Map host-specific source roots before any SDK target is created."""
    # GCC resolves overlapping prefix maps by the last matching option.  The
    # SDK normally lives below ROOT locally but may be supplied from an
    # external cache in CI, so emit the broad workspace mapping first and the
    # SDK-specific mapping last.  Both layouts then produce /hackylens/sdk.
    roots = [
        (ROOT.resolve(), "/hackylens/workspace"),
        (sdk.resolve(), "/hackylens/sdk"),
    ]
    seen: set[str] = set()
    flags: list[str] = []
    for source, destination in roots:
        for encoded in (cmake_path(source), str(source)):
            if encoded in seen:
                continue
            seen.add(encoded)
            flags.append(f"-ffile-prefix-map={encoded}={destination}")
            # GCC applies -ffile-prefix-map to C/C++ paths. GAS also records
            # its own working/source paths for preprocessed .S inputs, so map
            # those explicitly to keep the complete ELF path-independent.
            flags.append(f"-Wa,--debug-prefix-map,{encoded}={destination}")
    lines = [
        "# Generated by tools/build_firmware.py",
        "# CMAKE_PROJECT_INCLUDE runs at the end of project(), before SDK targets.",
        "add_compile_options(",
        *(f'    "{flag.replace(chr(92), chr(92) * 2)}"' for flag in flags),
        ")",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def validate_k210_elf_layout(elf: Path) -> None:
    """Check the raw reset entry and RAM left after the linker reserves both stacks."""
    data = elf.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01":
        raise RuntimeError("raw boot requires a little-endian ELF64 image")
    header = struct.unpack_from("<16sHHIQQQIHHHHHH", data)
    entry, phoff, shoff = header[4:7]
    loads = []
    for index in range(header[10]):
        segment = struct.unpack_from("<IIQQQQQQ", data, phoff + index * header[9])
        if segment[0] == 1 and segment[5]:
            loads.append(segment[4])
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * header[11])
                for i in range(header[12])]
    symbols: dict[bytes, list[int]] = {name: [] for name in (b"_start", b"_heap_start", b"_heap_end")}
    for section in sections:
        if section[1] != 2:
            continue
        strings = sections[section[6]]
        names = data[strings[4]:strings[4] + strings[5]]
        for offset in range(section[4], section[4] + section[5], section[9]):
            name_offset, _, _, section_index, value, _ = struct.unpack_from("<IBBHQQ", data, offset)
            name = names[name_offset:names.index(b"\0", name_offset)]
            if section_index and name in symbols:
                symbols[name].append(value)
    base = min(loads) if loads else None
    starts = symbols[b"_start"]
    if base != 0x80000000 or entry != base or starts != [base]:
        raise RuntimeError(
            f"unsafe K210 raw boot layout: base={base!r} entry=0x{entry:x} "
            f"_start={starts}; reset entry must be first at 0x80000000"
        )
    heap_start, heap_end = symbols[b"_heap_start"], symbols[b"_heap_end"]
    if len(heap_start) != 1 or len(heap_end) != 1 or not base < heap_start[0] < heap_end[0]:
        raise RuntimeError(
            f"invalid K210 heap after static allocations and stacks: "
            f"_heap_start={heap_start!r} _heap_end={heap_end!r}"
        )


def reject_embedded_host_paths(artifact: Path, roots: list[Path]) -> None:
    """Reject a release input that still embeds a local source/build prefix."""
    content = artifact.read_bytes().lower()
    leaked: list[str] = []
    for root in roots:
        resolved = root.resolve()
        candidates = {
            str(resolved),
            cmake_path(resolved),
            str(resolved).replace("\\", "/"),
            str(resolved).replace("/", "\\"),
        }
        if any(candidate.encode("utf-8").lower() in content for candidate in candidates):
            leaked.append(str(resolved))
    if leaked:
        raise RuntimeError(
            f"build artifact embeds host path(s): {', '.join(sorted(set(leaked)))}"
        )


def copy_tree_files(src: Path, dst: Path) -> None:
    if not src.is_dir():
        return
    for path in src.rglob("*"):
        if path.is_file():
            rel = path.relative_to(src)
            out = dst / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, out)


def stage_firmware_sources(stage: Path, disabled_apps: set[str],
                           board: Board | None = None) -> None:
    disabled_dirs = {APP_SOURCE_DIRS[app] for app in disabled_apps}
    enabled_app_sources = set().union(*(
        APP_SOURCE_FILES[app]
        for app in APP_MODULES if app not in disabled_apps
    )) if set(APP_MODULES) - disabled_apps else set()
    camera_feature_enabled = bool(CAMERA_APP_IDS - disabled_apps)
    micropython_feature_enabled = "micropython" not in disabled_apps
    face_detector_enabled = detector_enabled("face-detector", disabled_apps)
    object_detector_enabled = detector_enabled("object-detector", disabled_apps)
    qr_enabled = detector_enabled("qr-decoder", disabled_apps)
    apriltag_enabled = detector_enabled("apriltag-decoder", disabled_apps)
    camera_ai_input_enabled = face_detector_enabled or object_detector_enabled
    core1_executor_enabled = qr_enabled or apriltag_enabled or micropython_feature_enabled

    for path in (ROOT / "firmware" / "src").rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        drivers = board.drivers if board is not None else {}
        if rel.parent == Path("firmware/src/drivers"):
            if path.stem in {"ov2640_sensor", "ov7740_sensor"} and drivers:
                if path.stem != drivers["camera"] + "_sensor":
                    continue
            if path.stem == "axp173" and drivers.get("power", "none") != "axp173":
                continue
        if rel.suffix in {".inc", ".toml"}:
            continue
        if any(rel.is_relative_to(disabled_dir) for disabled_dir in disabled_dirs):
            print(f"[SKIP] disabled app source {rel}")
            continue
        containing_apps = [
            app for app, directory in APP_SOURCE_DIRS.items()
            if rel.is_relative_to(directory)
        ]
        if containing_apps and rel.suffix.casefold() in {".c", ".cc", ".cpp", ".cxx"}:
            if rel not in enabled_app_sources:
                raise RuntimeError(f"undeclared app translation unit: {rel}")
        if not camera_ai_input_enabled and rel in CAMERA_AI_INPUT_SOURCE_MODULES:
            print(f"[SKIP] unused camera AI input source {rel}")
            continue
        if not face_detector_enabled and rel in FACE_DETECT_SOURCE_MODULES:
            continue
        if not object_detector_enabled and rel in OBJECT_DETECT_SOURCE_MODULES:
            continue
        if not qr_enabled and rel in QR_DECODER_SOURCE_MODULES:
            continue
        if not apriltag_enabled and rel in APRILTAG_DECODER_SOURCE_MODULES:
            continue
        if not core1_executor_enabled and rel in CORE1_EXECUTOR_SOURCE_MODULES:
            print(f"[SKIP] unused core-1 executor source {rel}")
            continue
        if (not micropython_feature_enabled and
                rel in MICROPYTHON_FEATURE_SOURCE_MODULES):
            print(f"[SKIP] unused MicroPython source {rel}")
            continue
        if not camera_feature_enabled and rel in CAMERA_FEATURE_SOURCE_MODULES:
            print(f"[SKIP] unused camera source {rel}")
            continue
        out = stage / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out)


def stage_platform_sources(
    stage: Path,
    disabled_apps: set[str],
    service_selection: service_bindings.Selection,
) -> None:
    camera_feature_enabled = bool(CAMERA_APP_IDS - disabled_apps)
    micropython_feature_enabled = "micropython" not in disabled_apps
    provider_sources = {
        Path(item.provider_source) for item in service_bindings.BINDINGS
    }
    selected_provider_sources = {
        Path(item.provider_source) for item in service_selection.bindings
    }
    platform = ROOT / "platforms" / "k210"
    for path in platform.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if path.stem.startswith("hal_camera_bus_"):
            backend = service_selection.board.data.get("camera_control", {}).get("backend")
            if path.stem != "hal_camera_bus_" + ("dvp" if backend == "dvp-sccb" else "i2c"):
                continue
        if path.stem == "hal_power" and service_selection.board.drivers["power"] != "axp173":
            continue
        if rel in provider_sources and rel not in selected_provider_sources:
            print(f"[SKIP] excluded capability provider source {rel}")
            continue
        if not camera_feature_enabled and rel in CAMERA_FEATURE_SOURCE_MODULES:
            print(f"[SKIP] unused camera platform source {rel}")
            continue
        if not micropython_feature_enabled and rel in MICROPYTHON_FEATURE_SOURCE_MODULES:
            print(f"[SKIP] unused MicroPython platform source {rel}")
            continue
        out = stage / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out)


def stage_board_port(stage: Path, board: Board) -> None:
    destination = stage / "boards" / board.id
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(board.directory / "board.c", destination / "board.c")
    generated = write_board_config(board)
    shutil.copy2(generated, stage / "board_config.h")
    shutil.copy2(
        ROOT / "firmware" / "src" / "internal" / "hk_board_port.h",
        stage / "hk_board_port.h",
    )


def write_config(stage: Path, disabled_apps: set[str],
                 wdt_fault_injection: bool = False, *,
                 audio_enabled: bool = False,
                 sky_glide_bench: bool = False,
                 uart_logger_menu: bool = False,
                 uart_logger_bench: bool = False,
                 lights_ablation: bool = False) -> None:
    version = read_firmware_version()
    if wdt_fault_injection:
        version += "-wdtfi"
    if sky_glide_bench:
        version += "-skybench"
    if uart_logger_bench:
        version += "-uartbench"
    elif uart_logger_menu:
        version += "-uartmenu"
    if lights_ablation:
        version += "-lightsablation"
    lines = [
        "#ifndef HK_CONFIG_H",
        "#define HK_CONFIG_H",
        f'#define HACKYLENS_VERSION "{version}"',
    ]
    for app, flag in APP_MODULES.items():
        lines.append(f"#define {flag} {0 if app in disabled_apps else 1}")
    for name, flag in DETECTOR_FLAGS.items():
        lines.append(f"#define {flag} {int(detector_enabled(name, disabled_apps))}")
    camera_consumers = " || ".join(APP_MODULES[app] for app in sorted(CAMERA_APP_IDS)) or "0"
    lines.extend([
        f"#define HK_ENABLE_AUDIO_FEATURE {int(audio_enabled)}",
        f"#define HK_MICROPYTHON_WDT_FAULT_INJECTION {1 if wdt_fault_injection else 0}",
        f"#define HK_LIGHTS_ABLATION {int(lights_ablation)}",
        f"#define HK_ENABLE_CAMERA_FEATURE ({camera_consumers})",
        "#define HK_ENABLE_QR_FEATURE HK_ENABLE_APP_QR_CAMERA",
        '#include "hk_config_default.h"',
        "#endif",
        "",
    ])
    (stage / "hk_config.h").write_text("\n".join(lines), encoding="utf-8")


def stage_target(sdk: Path, target_name: str, board: Board,
                  disabled_apps: set[str],
                  micropython_package: Path | None = None,
                  littlefs: Path | None = None,
                  wdt_fault_injection: bool = False,
                  service_selection: service_bindings.Selection | None = None,
                  *, sky_glide_bench: bool = False, uart_logger_menu: bool = False,
                  uart_logger_bench: bool = False,
                  lights_ablation: bool = False) -> Path:
    target = TARGETS[target_name]
    stage = sdk / "src" / str(target["project"])
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)

    if service_selection is None:
        service_selection = select_services(
            board, disabled_apps, set(), set()
        )

    shutil.copy2(Path(target["target_source"]), stage / "main.c")
    stage_firmware_sources(stage, disabled_apps, board)
    copy_tree_files(ROOT / "firmware" / "include", stage / "firmware" / "include")
    copy_tree_files(ROOT / "sdk" / "include", stage / "sdk" / "include")
    registry = stage / "firmware" / "generated" / "app_registry"
    if uart_logger_menu or uart_logger_bench:
        menu = {"visible": True, "order": 136, "icon": "label"}
        apps = [dict(app, menu=menu) if app["id"] == "uart-logger" else app
                for app in APP_MANIFEST_MODEL["apps"]]
        app_composition.write_registry(registry, dict(APP_MANIFEST_MODEL, apps=apps))
    else:
        app_composition.write_registry(app_composition.BUILD_REGISTRY_ROOT, APP_MANIFEST_MODEL)
        copy_tree_files(app_composition.BUILD_REGISTRY_ROOT, registry)
    stage_platform_sources(stage, disabled_apps, service_selection)
    stage_board_port(stage, board)

    for header in (ROOT / "firmware" / "assets").glob("*.h"):
        shutil.copy2(header, stage / header.name)
    shutil.copy2(ROOT / "firmware" / "config" / "hk_config_default.h", stage / "hk_config_default.h")

    if detector_enabled("qr-decoder", disabled_apps):
        quirc = ROOT / "firmware" / "third_party" / "quirc"
        for source in quirc.glob("*.c"):
            shutil.copy2(source, stage / source.name)
        for header in quirc.glob("*.h"):
            shutil.copy2(header, stage / header.name)

    if detector_enabled("apriltag-decoder", disabled_apps):
        copy_tree_files(ROOT / "firmware" / "third_party" / "apriltag", stage)

    if littlefs is not None:
        for name in ("lfs.c", "lfs.h", "lfs_util.c", "lfs_util.h"):
            shutil.copy2(littlefs / name, stage / name)

    service_bindings.write_generated_c(service_selection, stage)
    write_config(stage, disabled_apps, wdt_fault_injection,
                 audio_enabled=board.drivers["audio"] != "none",
                 sky_glide_bench=sky_glide_bench, uart_logger_menu=uart_logger_menu,
                 uart_logger_bench=uart_logger_bench, lights_ablation=lights_ablation)
    write_project_cmake(stage, micropython_package, board, disabled_apps,
                        sky_glide_bench=sky_glide_bench, uart_logger_bench=uart_logger_bench)
    return stage


def build_target(name: str, board: Board, sdk: Path, toolchain_bin: Path,
                 disabled_apps: set[str], exclusions: list[dict[str, object]],
                 service_selection: service_bindings.Selection,
                 wdt_fault_injection: bool = False, *,
                 sky_glide_bench: bool = False, uart_logger_menu: bool = False,
                 uart_logger_bench: bool = False,
                 lights_ablation: bool = False) -> Path:
    target = TARGETS[name]
    project = str(target["project"])
    output_name = Path(str(target["output"]))
    if wdt_fault_injection:
        output_name = output_name.with_name(
            f"{output_name.stem}-wdtfi{output_name.suffix}"
        )
        print("[DANGER] building non-release WDT fault-injection firmware")
    if sky_glide_bench:
        output_name = output_name.with_name(
            f"{output_name.stem}-skybench{output_name.suffix}"
        )
    local_suffix = "-uartbench" if uart_logger_bench else "-uartmenu" if uart_logger_menu else ""
    if lights_ablation:
        local_suffix = "-lightsablation"
    if local_suffix:
        output_name = output_name.with_name(output_name.stem + local_suffix + output_name.suffix)
    out_image = ROOT / "build" / board.id / output_name
    micropython_package = None
    littlefs = None
    if "micropython" not in disabled_apps:
        micropython = find_micropython()
        if not micropython:
            raise RuntimeError(
                "pinned MicroPython checkout not found; run python tools\\bootstrap_deps.py"
            )
        micropython_package = generate_micropython_embed(micropython)
        littlefs = find_littlefs()
        if not littlefs:
            raise RuntimeError(
                "pinned littlefs checkout not found; run python tools\\bootstrap_deps.py"
            )
    stage = stage_target(
        sdk, name, board, disabled_apps, micropython_package, littlefs,
        wdt_fault_injection, service_selection, sky_glide_bench=sky_glide_bench,
        uart_logger_menu=uart_logger_menu, uart_logger_bench=uart_logger_bench,
        lights_ablation=lights_ablation,
    )
    print(f"[STAGE] {stage}")

    build_dir = ROOT / "build" / board.id / (str(target["build_dir"]) + local_suffix)
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    path_map = build_dir / "hackylens-path-map.cmake"
    write_reproducible_path_map(path_map, sdk)

    generator = "MinGW Makefiles" if os.name == "nt" else "Ninja"
    cmake = shutil.which("cmake")
    if not cmake:
        raise RuntimeError("cmake not found")

    run([
        cmake,
        "-S",
        cmake_path(sdk),
        "-B",
        cmake_path(build_dir),
        "-G",
        generator,
        f"-DPROJ={project}",
        f"-DTOOLCHAIN={cmake_path(toolchain_bin)}",
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.5",
        f"-DCMAKE_PROJECT_INCLUDE={cmake_path(path_map)}",
    ])
    run([cmake, "--build", cmake_path(build_dir), "--parallel"])

    built = build_dir / f"{project}.bin"
    if not built.is_file() or built.stat().st_size == 0:
        raise RuntimeError(f"build did not produce a non-empty image: {built}")
    built_elf = build_dir / project
    if not built_elf.is_file() or built_elf.stat().st_size == 0:
        raise RuntimeError(f"build did not produce a non-empty ELF: {built_elf}")
    validate_k210_elf_layout(built_elf)
    reject_embedded_host_paths(built, [ROOT, sdk])
    reject_embedded_host_paths(built_elf, [ROOT, sdk])
    flash = board.flash
    firmware_partition = partition_by_name(board.partitions, "firmware")
    flash_limit = firmware_partition["offset"] + firmware_partition["size"]
    flashed_size = ((built.stat().st_size + K210_IMAGE_OVERHEAD + flash["erase_size"] - 1)
                    // flash["erase_size"] * flash["erase_size"])
    if firmware_partition["offset"] + flashed_size > flash_limit:
        raise RuntimeError(
            f"firmware image exceeds canonical firmware partition "
            f"0x{flash_limit:06X}: "
            f"raw={built.stat().st_size} flashed={flashed_size} bytes"
        )

    out_image.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, out_image)
    if sky_glide_bench or local_suffix:
        write_flash_sidecar(out_image.with_suffix(".json"), out_image, board)
        print(f"[OK] local image {out_image} ({out_image.stat().st_size} bytes)")
        return out_image
    attestation = out_image.with_suffix(".attestation.json")
    capabilities_path = ROOT / "build" / board.id / "capabilities.json"
    capabilities_sha256 = hashlib.sha256(capabilities_path.read_bytes()).hexdigest()
    attestation_doc = write_build_attestation(
        attestation,
        out_image,
        board,
        target=name,
        disabled_apps=disabled_apps,
        exclusions=exclusions,
        disabled_capabilities=set(service_selection.disabled_capabilities),
        capabilities_sha256=capabilities_sha256,
        wdt_fault_injection=wdt_fault_injection,
    )
    if wdt_fault_injection:
        print("[DANGER] isolated test image kept under build/; dist/ was not touched")
    elif attestation_doc["build_profile"] != "hackylens-full":
        print(
            "[BUILD] feature-modified image kept under build/; qualified dist/ "
            "artifacts were not replaced"
        )
    elif not board.releaseable:
        write_flash_sidecar(out_image.with_suffix(".json"), out_image, board)
        print("[BUILD] experimental runtime image and flash sidecar kept under build/; physical acceptance is pending")
    else:
        run([sys.executable, str(ROOT / "tools" / "make_image.py"),
             str(out_image), "--board", board.id,
             "--attestation", str(attestation),
             "--out-dir", str(ROOT / "dist")])
    print(f"[OK] {out_image} ({out_image.stat().st_size} bytes)")
    return out_image


def conformance_check(board: Board) -> None:
    if board.support != "conformance":
        raise RuntimeError("conformance target requires support=conformance")
    compile_conformance_board(board)
    print(f"[OK] {board.id}: conformance descriptor/BSP compile-check passed")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build HackyLens full firmware")
    parser.add_argument("target", choices=sorted(set(TARGETS) | {"conformance"}))
    parser.add_argument("--board", required=True, help="Canonical board.toml ID")
    parser.add_argument(
        "--require-app",
        action="append",
        default=[],
        choices=sorted(APP_MODULES),
        help="Fail instead of board-excluding this app. Can be repeated.",
    )
    parser.add_argument(
        "--disable-app",
        action="append",
        default=[],
        choices=sorted(APP_MODULES),
        help="Disable an app in the menu registry. Can be repeated.",
    )
    parser.add_argument(
        "--disable-capability",
        action="append",
        default=[],
        choices=sorted("hackylens.cap." + item.name for item in service_bindings.BINDINGS),
        help=(
            "Diagnostic-only capability exclusion. Can be repeated and always "
            "makes a runtime build non-release-qualified."
        ),
    )
    parser.add_argument(
        "--wdt-fault-injection",
        action="store_true",
        help=(
            "DANGEROUS TEST BUILD: wedge core 1 on MicroPython STOP/deadline "
            "to exercise the WDT1 recovery path"
        ),
    )
    parser.add_argument(
        "--sky-glide-bench",
        action="store_true",
        help="Enable Sky Glide measurements in a diagnostic image under build/.",
    )
    parser.add_argument("--uart-logger-menu", action="store_true",
                        help="Show UART LOGGER C in the menu of a local full image.")
    parser.add_argument("--uart-logger-bench", action="store_true",
                        help="Enable UART LOGGER measurements in a local image.")
    parser.add_argument("--lights-ablation", action="store_true",
                        help="Build an isolated Lights overhead experiment under build/.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.uart_logger_menu and args.target != "full":
        raise RuntimeError("--uart-logger-menu requires a full build")
    if args.uart_logger_bench and (args.target != "full" or args.sky_glide_bench
                                  or args.wdt_fault_injection):
        raise RuntimeError("--uart-logger-bench requires an independent full diagnostic build")
    if args.lights_ablation and (
        args.target != "full" or args.sky_glide_bench or args.wdt_fault_injection
        or args.uart_logger_menu or args.uart_logger_bench
    ):
        raise RuntimeError("--lights-ablation requires an independent full diagnostic build")
    try:
        board = load_board(args.board)
    except ContractError as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 2
    composition = select_services(
        board,
        set(args.disable_app),
        set(args.require_app),
        set(args.disable_capability),
    )
    service_bindings.write_artifacts(
        composition, ROOT / "build" / board.id
    )
    for exclusion in composition.exclusions:
        print(json.dumps({"event": "app-excluded", **exclusion}, sort_keys=True))
    for fallback in composition.optional_fallbacks:
        print(json.dumps({"event": "optional-fallback", **fallback}, sort_keys=True))
    if args.target == "conformance":
        conformance_check(board)
        return 0
    if board.support != "runtime":
        print(
            f"[ERR] board {board.id!r} is conformance-only; full firmware is unavailable",
            file=sys.stderr,
        )
        return 2
    sdk = find_sdk()
    if not sdk:
        print("[ERR] Kendryte SDK not found. Run: python hackylens\\tools\\bootstrap_deps.py", file=sys.stderr)
        return 1
    toolchain = find_toolchain_bin()
    if not toolchain:
        print("[ERR] Kendryte toolchain not found. Run python tools\\bootstrap_deps.py and . .\\env.ps1", file=sys.stderr)
        return 1

    disabled_apps = set(composition.disabled_apps)
    exclusions = list(composition.exclusions)
    if args.wdt_fault_injection and "micropython" in disabled_apps:
        raise RuntimeError(
            "--wdt-fault-injection requires the micropython app"
        )
    if args.sky_glide_bench and (
        args.wdt_fault_injection or {"sky-glide", "micropython"} & disabled_apps
    ):
        raise RuntimeError("--sky-glide-bench requires Sky Glide and MicroPython")
    if args.uart_logger_bench and {"uart-logger", "micropython"} & disabled_apps:
        raise RuntimeError("--uart-logger-bench requires UART LOGGER and MicroPython")
    if args.uart_logger_menu and "uart-logger" in disabled_apps:
        raise RuntimeError("--uart-logger-menu requires UART LOGGER")
    if args.lights_ablation and (
        "micropython" in disabled_apps or "hackylens.cap.lights" in set(args.disable_capability)
    ):
        raise RuntimeError("--lights-ablation requires MicroPython and Lights")
    build_target(
        args.target, board, sdk, toolchain, disabled_apps, exclusions,
        composition, args.wdt_fault_injection, sky_glide_bench=args.sky_glide_bench,
        uart_logger_menu=args.uart_logger_menu, uart_logger_bench=args.uart_logger_bench,
        lights_ablation=args.lights_ablation,
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except subprocess.CalledProcessError as exc:
        print(f"[ERR] command failed with exit code {exc.returncode}", file=sys.stderr)
        raise SystemExit(exc.returncode)
    except Exception as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        raise SystemExit(1)
