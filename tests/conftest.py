"""Check Windows prerequisites only for the selected hardware-independent host tests."""
import os
from pathlib import Path
import sys

import pytest


def pytest_collection_finish(session):
    if os.name != "nt" or session.config.option.collectonly:
        return
    tools = str(Path(__file__).resolve().parents[1] / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import windows_preflight

    selected = {item.path.name for item in session.items}
    try:
        windows_preflight.check(
            sdk="test_app_sdk.py" in selected,
            git=not selected.isdisjoint(windows_preflight.GIT_TEST_FILES),
        )
    except RuntimeError as exc:
        raise pytest.UsageError(str(exc)) from exc
