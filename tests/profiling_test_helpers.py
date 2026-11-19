"""Helpers shared by the profiling test files (driver scripts run in a fresh interpreter)."""

import subprocess
import sys
from pathlib import Path


def write_driver(tmp_path: Path, source: str) -> Path:
    """Write ``source`` as ``demo_script.py`` under ``tmp_path/driver``; return its path."""
    driver_dir = tmp_path / "driver"
    driver_dir.mkdir(exist_ok=True)
    driver = driver_dir / "demo_script.py"
    driver.write_text(source)
    return driver


def run_script(
    script: Path,
    env: dict[str, str],
    cwd: Path,
    args: tuple[str, ...] = (),
    timeout: float = 120,
):
    """Run ``script`` with the current interpreter in ``cwd`` and capture its output."""
    cwd.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
