"""Safety and response-contract checks for the isolated load suite."""

import json
import subprocess
import sys

import pytest

from load_tests import config


def test_target_requires_explicit_remote_staging(monkeypatch):
    monkeypatch.delenv("LOAD_TEST_ALLOWED_HOST", raising=False)
    monkeypatch.delenv("LOAD_TEST_CONFIRM_NON_PRODUCTION", raising=False)
    assert config.validate_target("http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    with pytest.raises(ValueError):
        config.validate_target("https://staging.example.internal")
    with pytest.raises(ValueError):
        config.validate_target("http://user:secret@127.0.0.1:8000")
    monkeypatch.setenv("LOAD_TEST_ALLOWED_HOST", "staging.example.internal")
    monkeypatch.setenv("LOAD_TEST_CONFIRM_NON_PRODUCTION", "yes")
    assert config.validate_target("https://staging.example.internal") == "https://staging.example.internal"
    with pytest.raises(ValueError):
        config.validate_target("http://staging.example.internal")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_writes_need_disposable_db_and_account_file(monkeypatch, tmp_path, encoding):
    monkeypatch.setenv("LOAD_TEST_ENABLE_CART_WRITES", "yes")
    monkeypatch.delenv("LOAD_TEST_DISPOSABLE_DB", raising=False)
    with pytest.raises(ValueError, match="DISPOSABLE_DB"):
        config.validate_writes()
    monkeypatch.setenv("LOAD_TEST_DISPOSABLE_DB", "yes")
    with pytest.raises(ValueError, match="ACCOUNTS_FILE"):
        config.validate_writes()
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps([{"mobile": "09000000001", "password": "secret"}]), encoding=encoding)
    monkeypatch.setenv("LOAD_TEST_ACCOUNTS_FILE", str(path))
    config.validate_writes()
    assert config.accounts()[0].mobile == "09000000001"


def test_locust_http_and_report_smoke_in_child_process():
    if not __import__("importlib.util", fromlist=["find_spec"]).find_spec("locust"):
        pytest.skip("optional Locust dependency is not installed")
    result = subprocess.run([sys.executable, "-m", "load_tests.smoke"], capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
