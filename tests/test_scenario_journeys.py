"""Run scenario behavior checks outside pytest's FastAPI/gevent process."""
import importlib.util
import subprocess
import sys

import pytest


def test_journeys_and_cleanup_in_child_process():
    if importlib.util.find_spec("locust") is None:
        pytest.skip("optional Locust dependency is not installed")
    result = subprocess.run([sys.executable, "-B", "-m", "load_tests.journey_smoke"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
