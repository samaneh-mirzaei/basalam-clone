"""Graceful collector shutdown without PostgreSQL or load traffic."""
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from load_tests import capture_benchmark as capture


def test_stop_signal_interrupts_long_sampling_wait(tmp_path):
    stop = tmp_path / "stop"
    timer = threading.Timer(0.03, lambda: stop.write_text("stop"))
    started = time.monotonic()
    timer.start()
    try:
        assert capture.wait_for_stop(stop, 30)
        assert time.monotonic() - started < 2
    finally:
        timer.join()


@pytest.mark.parametrize("query_failure", [False, True])
def test_monitor_saves_final_snapshots_on_stop_or_query_failure(monkeypatch, tmp_path, query_failure):
    stop = tmp_path / "stop"
    if not query_failure:
        stop.write_text("stop")
    output = tmp_path / "metrics"

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execution_options(self, **kwargs):
            return self

        def execute(self, statement):
            sql = str(statement)
            if query_failure and "pg_stat_activity" in sql:
                raise RuntimeError("simulated query failure")
            data = [{"database": "basalam_loadtest"}] if "AS database" in sql else []
            return SimpleNamespace(mappings=lambda: data)

    monkeypatch.setattr(capture, "engine", lambda: SimpleNamespace(connect=Connection))
    monkeypatch.setattr(capture.psutil, "cpu_percent", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["capture", "monitor", "--output", str(output), "--stop-file", str(stop)])
    if query_failure:
        with pytest.raises(RuntimeError, match="simulated"):
            capture.main()
    else:
        capture.main()
    for name in ("database-before.json", "io-before.json", "database-after.json", "io-after.json"):
        assert (output / name).exists()


@pytest.mark.parametrize("expected_exit", [0, 7])
def test_windows_runner_retains_redirected_process_exit_status(tmp_path, expected_exit):
    """Exercise the runner's real launch block under Windows PowerShell."""
    import os
    import re
    import shutil
    import subprocess
    from pathlib import Path

    shell = shutil.which("powershell.exe")
    if os.name != "nt" or not shell:
        pytest.skip("requires Windows PowerShell")
    source = (Path(__file__).resolve().parents[1] / "load_tests/benchmark.ps1").read_text(encoding="utf-8")
    launch = re.search(r"(?ms)^        \$monitor = Start-Process.*?(?=^        \$deadline)", source).group()
    # Quote PowerShell literals without interpolating shell code.
    quote = lambda value: "'" + str(value).replace("'", "''") + "'"
    script = "\n".join([
        "$ErrorActionPreference = 'Stop'",
        "$ProgressPreference = 'SilentlyContinue'",
        "$appPython = " + quote(shell),
        "$runFolder = " + quote(tmp_path),
        "$monitorArgs = @('-NoProfile','-Command','Start-Sleep -Milliseconds 200; exit " + str(expected_exit) + "')",
        launch,
        "$monitor.Refresh()",
        "$null = $monitor.HasExited",
        "if (-not $monitor.WaitForExit(5000)) { throw 'Timed out' }",
        "$monitor.Refresh()",
        "if ($null -eq $monitor.ExitCode) { throw 'Missing exit code' }",
        "if ($monitor.ExitCode -ne " + str(expected_exit) + ") { throw 'Wrong exit code' }",
    ])
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
