from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CameraStreamLeaseTests(unittest.TestCase):
    def test_camera_lease_blocks_modes_and_survives_an_unrelated_launch(self) -> None:
        compiler = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc")
        self.assertIsNotNone(compiler, "host C compiler is required")
        methods = (
            ("firmware/src/services/camera_session.c", "camera_service_control_available"),
            ("firmware/src/services/camera_session_state.c", "camera_service_toggle_colorbar"),
            ("firmware/src/runtime/firmware_startup.c", "firmware_app_enter"),
        )
        with tempfile.TemporaryDirectory(prefix="hackylens-camera-owner-") as temp:
            directory = Path(temp)
            functions = []
            for path, name in methods:
                source = (ROOT / path).read_text(encoding="utf-8")
                match = re.search(
                    rf"^(?:static )?(?:uint8_t|hk_result_t) {name}\(.*?^\}}",
                    source, re.MULTILINE | re.DOTALL,
                )
                self.assertIsNotNone(match, name)
                functions.append(match[0])
            (directory / "camera_owner_under_test.h").write_text(
                "\n\n".join(functions) + "\n", encoding="utf-8",
            )
            executable = directory / ("camera_owner.exe" if os.name == "nt" else "camera_owner")
            subprocess.run([
                compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{directory}",
                "-Ifirmware/include", "tests/camera_native_owner_harness.c", "-o", str(executable),
            ], check=True, cwd=ROOT)
            subprocess.run([str(executable)], check=True, cwd=ROOT, timeout=5)

    def test_stale_lease_exhausted_ids_and_stalled_capture(self) -> None:
        compiler = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc")
        self.assertIsNotNone(compiler, "host C compiler is required")
        with tempfile.TemporaryDirectory(prefix="hackylens-camera-lease-") as temp:
            (Path(temp) / "board_config.h").write_text("", encoding="utf-8")
            executable = Path(temp) / (
                "camera_stream_lease.exe" if os.name == "nt" else "camera_stream_lease"
            )
            subprocess.run(
                [
                    str(compiler), "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                    f"-I{ROOT / 'platforms' / 'k210' / 'hal'}",
                    f"-I{temp}",
                    str(ROOT / "tests" / "camera_stream_lease_harness.c"),
                    str(ROOT / "firmware" / "src" / "services" / "camera_capture.c"),
                    str(ROOT / "firmware" / "src" / "services" / "resource_cleanup.c"),
                    str(ROOT / "firmware" / "src" / "core" / "shared_buffer.c"),
                    str(ROOT / "tests" / "hal_shared_buffer_fake.c"),
                    "-o", str(executable),
                ],
                check=True, cwd=ROOT,
            )
            result = subprocess.run(
                [str(executable)], cwd=ROOT, capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("CAMERA_STREAM_LEASE_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
