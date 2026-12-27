"""Early checks for the Windows host tests. Never change Git or process settings."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
GIT_TEST_FILES = {"test_board_ports.py", "test_build_contracts.py", "test_ci_contracts.py", "test_resources.py"}
# CMake's Windows Ninja generator reports a 250-character object path budget.
# Even after shortening the source directory it keeps a 32-character hash
# and the basename of the longest object in tests/app_runtime_host.cmake.
OBJECT_LIMIT = 250
OBJECT_TAIL = "/cmake-build/CMakeFiles/app_sdk_fixture.dir/./" + "0" * 32 + "/capability_fake_external_link.c.obj"


def object_length(workspace: Path) -> int:
    return len((workspace.as_posix() + OBJECT_TAIL).encode("utf-8"))


def sdk_workspace() -> tempfile.TemporaryDirectory:
    """Use a private directory for this fixture only, checking its actual name."""
    if not WINDOWS:
        return tempfile.TemporaryDirectory(prefix="hackylens-app-sdk-")
    problems = []
    for parent, prefix in ((None, "hackylens-app-sdk-"), (ROOT / "build", "sdk-")):
        try:
            if parent is not None:
                parent.mkdir(exist_ok=True)
            temp = tempfile.TemporaryDirectory(dir=parent, prefix=prefix)
        except OSError as exc:
            problems.append(str(exc))
            continue
        size = object_length(Path(temp.name))
        if size <= OBJECT_LIMIT:
            return temp
        problems.append(f"{temp.name} ({size}/{OBJECT_LIMIT})")
        temp.cleanup()
    raise RuntimeError("No usable CMake SDK temporary path. Set TMPDIR to a short writable directory. "
                       + " | ".join(problems))


def check_git() -> None:
    """Ask the same Git executable to parse the inherited configuration."""
    try:
        result = subprocess.run(
            ["git", "config", "--list", "--name-only"], cwd=ROOT, timeout=5,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Cannot run Git in {ROOT}: {exc}") from exc
    if result.returncode:
        # Report the offending variable, never credentials or raw config values.
        key = re.search(rb"\bGIT_CONFIG_(?:COUNT|(?:KEY|VALUE)_\d+)\b", result.stderr)
        hint = key[0].decode("ascii") if key else "GIT_CONFIG_COUNT and its KEY/VALUE pairs"
        raise RuntimeError(f"Git cannot read its configuration (exit {result.returncode}). Check {hint}.")


def check(*, sdk: bool = True, git: bool = True, verbose: bool = False) -> None:
    if not WINDOWS:
        return
    if git:
        check_git()
        if verbose:
            print("[OK] Git configuration")
    if sdk:
        with sdk_workspace() as directory:
            if verbose:
                path = Path(directory)
                print(f"[OK] CMake SDK object path: {object_length(path)}/{OBJECT_LIMIT} under {path.parent}")
