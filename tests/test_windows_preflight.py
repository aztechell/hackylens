"""Regression checks for the Windows SDK path and Git environment failures."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import windows_preflight as preflight


@patch.object(preflight, "WINDOWS", True)
class WindowsPreflightTests(unittest.TestCase):
    def test_limit_is_inclusive_and_overflow_uses_private_short_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            default = root / "temporary"
            default.mkdir()
            # Use the same eight-character suffix as TemporaryDirectory.
            size = preflight.object_length(default / "hackylens-app-sdk-12345678")
            with patch.object(tempfile, "tempdir", str(default)), patch.object(preflight, "ROOT", root):
                for limit, parent in ((size, default), (size - 1, root / "build")):
                    with self.subTest(limit=limit), patch.object(preflight, "OBJECT_LIMIT", limit):
                        with preflight.sdk_workspace() as actual:
                            self.assertEqual(Path(actual).parent, parent)
                            self.assertLessEqual(preflight.object_length(Path(actual)), limit)
                            self.assertEqual(tempfile.gettempdir(), str(default))
                        self.assertFalse(Path(actual).exists())
                self.assertEqual(list(default.iterdir()), [])
                self.assertEqual(list((root / "build").iterdir()), [])

    def test_no_usable_directory_explains_how_to_recover(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(preflight, "ROOT", Path(directory)), \
                patch.object(preflight, "OBJECT_LIMIT", 1):
            with self.assertRaisesRegex(RuntimeError, "TMPDIR"):
                preflight.check(git=False)

    def test_malformed_git_environment_reports_key_without_values(self):
        result = subprocess.CompletedProcess([], 128, stderr=b"error: missing config value GIT_CONFIG_VALUE_0\nsecret")
        with patch.object(subprocess, "run", return_value=result) as git, \
                patch.object(preflight, "sdk_workspace") as sdk:
            with self.assertRaisesRegex(RuntimeError, "GIT_CONFIG_VALUE_0") as error:
                preflight.check()
            self.assertNotIn("secret", str(error.exception))
            self.assertIs(git.call_args.kwargs["stdout"], subprocess.DEVNULL)
            self.assertNotIn("env", git.call_args.kwargs)
            sdk.assert_not_called()

    def test_git_missing_or_unresponsive(self):
        for error in (FileNotFoundError("git"), subprocess.TimeoutExpired(["git"], 5)):
            with self.subTest(error=error), patch.object(subprocess, "run", side_effect=error):
                with self.assertRaisesRegex(RuntimeError, "Cannot run Git"):
                    preflight.check(sdk=False)

    def test_unaffected_runs_leave_git_and_temp_alone(self):
        with patch.object(subprocess, "run") as git, patch.object(preflight, "sdk_workspace") as sdk:
            preflight.check(git=False, sdk=False)
            with patch.object(preflight, "WINDOWS", False):
                preflight.check()
            git.assert_not_called()
            sdk.assert_not_called()
