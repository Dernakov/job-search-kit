"""Shared test setup.

* The repository root is importable, so tests can `import jobkit`.
* Every test gets its own empty home folder ($JSK_HOME), so no test reads or writes
  the real personal folder me/ of the person running the tests.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("JSK_HOME", str(home))
    return home
