from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load_tool(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CiContractsTest(unittest.TestCase):
    def test_host_gcc_dependency_is_version_and_content_pinned(self) -> None:
        bootstrap = load_tool("bootstrap_deps")
        self.assertEqual(bootstrap.HOST_GCC_VERSION, "13.2.0")
        self.assertEqual(bootstrap.HOST_GCC_MACHINE, "x86_64-w64-mingw32")
        self.assertIn("/13.2.0-rt_v11-rev0/", bootstrap.HOST_GCC_URL)
        self.assertRegex(bootstrap.HOST_GCC_SHA256, re.compile(r"^[0-9a-f]{64}$"))

    def test_zero_before_and_dispatch_ranges_cover_multi_commit_new_branch(self) -> None:
        selector = load_tool("ci_diff_range")
        with tempfile.TemporaryDirectory(prefix="hackylens-diff-range-") as directory:
            repository = Path(directory)
            subprocess.run(
                ["git", "init", "--quiet", "--initial-branch=main"],
                cwd=repository,
                check=True,
            )
            environment = {
                **os.environ,
                "GIT_AUTHOR_NAME": "CI Range Test",
                "GIT_AUTHOR_EMAIL": "range@example.invalid",
                "GIT_COMMITTER_NAME": "CI Range Test",
                "GIT_COMMITTER_EMAIL": "range@example.invalid",
            }

            def commit(name: str, content: str) -> str:
                (repository / name).write_text(content, encoding="utf-8")
                subprocess.run(["git", "add", name], cwd=repository, check=True)
                subprocess.run(
                    ["git", "commit", "--quiet", "-m", name],
                    cwd=repository, env=environment, check=True,
                )
                return subprocess.run(
                    ["git", "rev-parse", "HEAD"], cwd=repository,
                    text=True, capture_output=True, check=True,
                ).stdout.strip()

            commit("root.txt", "root\n")
            default_tip = commit("main.txt", "main\n")
            subprocess.run(
                ["git", "update-ref", "refs/remotes/origin/main", default_tip],
                cwd=repository, check=True,
            )
            subprocess.run(
                ["git", "switch", "--quiet", "-c", "feature"],
                cwd=repository, check=True,
            )
            commit("first.txt", "first\n")
            commit("second.txt", "second\n")
            expected = f"{default_tip}..HEAD"
            for event in ("push", "workflow_dispatch"):
                with self.subTest(event=event):
                    selected = selector.select_range(
                        event,
                        push_before_sha=selector.ZERO_SHA,
                        default_branch="main",
                        root=repository,
                    )
                    self.assertEqual(selected, expected)
                    changed = subprocess.run(
                        ["git", "diff", "--name-only", selected],
                        cwd=repository, text=True, capture_output=True, check=True,
                    ).stdout.splitlines()
                    self.assertEqual(changed, ["first.txt", "second.txt"])

    def test_updated_tag_covers_release_changes_when_previous_object_is_missing(self) -> None:
        selector = load_tool("ci_diff_range")
        with tempfile.TemporaryDirectory(prefix="hackylens-tag-range-") as directory:
            source = Path(directory) / "source"
            checkout = Path(directory) / "checkout"
            source.mkdir()

            def git(repository: Path, *args: str) -> str:
                return subprocess.check_output(
                    [
                        "git", "-c", "user.name=CI Range Test",
                        "-c", "user.email=range@example.invalid",
                        "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args,
                    ],
                    cwd=repository, text=True,
                ).strip()

            def commit(name: str, content: str) -> None:
                (source / name).write_text(content, encoding="utf-8")
                git(source, "add", name)
                git(source, "commit", "--quiet", "-m", name)

            git(source, "init", "--quiet", "--initial-branch=main")
            commit("base.txt", "base\n")
            git(source, "tag", "-a", "-m", "previous release", "v0.9.0")
            commit("first.txt", "trailing whitespace \n")
            git(source, "tag", "-a", "-m", "first attempt", "v1.0.0")
            git(source, "tag", "v1.0.0-rc.1")
            previous_tag_object = git(source, "rev-parse", "refs/tags/v1.0.0")
            commit("second.txt", "second\n")
            git(source, "tag", "-f", "-a", "-m", "second attempt", "v1.0.0")
            bundle = source.parent / "reachable.bundle"
            git(source, "bundle", "create", str(bundle), "--all")
            git(source.parent, "clone", "--quiet", str(bundle), str(checkout))
            git(checkout, "switch", "--quiet", "--detach", "v1.0.0")
            self.assertNotEqual(
                subprocess.run(
                    ["git", "cat-file", "-e", previous_tag_object],
                    cwd=checkout, capture_output=True,
                ).returncode,
                0,
            )

            (checkout / "tools").mkdir()
            tool = checkout / "tools" / "ci_diff_range.py"
            shutil.copy2(ROOT / "tools" / tool.name, tool)
            environment = {
                **os.environ,
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF_TYPE": "tag",
                "PUSH_BEFORE_SHA": previous_tag_object,
                "DEFAULT_BRANCH": "main",
            }
            selected = subprocess.check_output(
                [sys.executable, str(tool)], cwd=checkout, env=environment, text=True,
            ).strip()
            self.assertEqual(selected, "refs/tags/v0.9.0..HEAD")
            self.assertEqual(
                git(checkout, "diff", "--name-only", selected).splitlines(),
                ["first.txt", "second.txt"],
            )
            whitespace_check = subprocess.run(
                ["git", "-c", "core.whitespace=blank-at-eol", "diff", "--check", selected],
                cwd=checkout, text=True, capture_output=True,
            )
            self.assertNotEqual(whitespace_check.returncode, 0)
            self.assertIn("first.txt:1: trailing whitespace", whitespace_check.stdout)
            self.assertEqual(
                selector.select_range(
                    "push", ref_type="tag", push_before_sha=previous_tag_object, root=source,
                ),
                f"{previous_tag_object}..HEAD",
            )
            with self.assertRaisesRegex(selector.DiffRangeError, "push-before"):
                selector.select_range(
                    "push", ref_type="branch", push_before_sha=previous_tag_object, root=checkout,
                )

            git(checkout, "tag", "-d", "v0.9.0")
            self.assertEqual(
                selector.select_range(
                    "push", ref_type="tag", push_before_sha=previous_tag_object, root=checkout,
                ),
                f"{selector.EMPTY_TREE}..HEAD",
            )


if __name__ == "__main__":
    unittest.main()
