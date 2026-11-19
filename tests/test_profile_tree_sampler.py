"""Tests for the profiling tree sampler and the coverage of worker children.

Task TASK-PROFILING-BDRABCZUK-C1D7CD0A6E7A (champollion_utils ledger, area PROFILING),
moved from the champollion_pipeline Task TASK-TASK-BDRABCZUK-8DF4AED957EE (epic
TASK-TASK-BDRABCZUK-89A28BCB3B7D). Each test names the requirement title it verifies.

The sampler lives in champollion_utils.profiling and stays private (no exported name
is used here). Every behavioural test runs a ScriptBuilder script in a fresh
interpreter, so the pytest process never gets a profiler, a sampler thread or a
changed environment. The child environment puts this checkout's src first on
PYTHONPATH. No GPU, cluster or network is needed.
"""

import itertools
import json
import os
import shutil
import socket
import statistics
import textwrap
from pathlib import Path

import pytest
from profiling_test_helpers import run_script, write_driver

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
STAGE = "tree-sampler-demo"
PROFILE_PREFIX = "CHAMPOLLION_PROFILE"
SAMPLER_THREAD = "champollion-profile-sampler"
PROFILING_LOGGER = "champollion_utils.profiling"

# Tree line keys of the cross-process-profiling Component (file layout section).
TREE_KEYS = {
    "t",
    "host",
    "pid",
    "ppid",
    "create_time",
    "name",
    "cmdline",
    "cpu_user_s",
    "cpu_sys_s",
    "rss_kb",
    "num_threads",
    "status",
}

# A short sampling period keeps the tests fast; the period tests set their own.
FAST_INTERVAL = "0.1"

needs_sleep = pytest.mark.skipif(
    shutil.which("sleep") is None, reason="needs the sleep command"
)
needs_sh = pytest.mark.skipif(shutil.which("sh") is None, reason="needs the sh command")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _scrubbed_env(**extra: str) -> dict[str, str]:
    """os.environ without any CHAMPOLLION_PROFILE* key, src on PYTHONPATH, plus ``extra``."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(PROFILE_PREFIX)
    }
    env["PYTHONPATH"] = str(SRC_DIR)
    env["NO_COLOR"] = "1"
    env.update(extra)
    return env


def _script_builder_driver(
    tmp_path: Path,
    run_body: str,
    return_code: int = 0,
    stage: str = STAGE,
    preamble: str = "",
) -> Path:
    """Write a ScriptBuilder script named ``stage`` whose run() executes ``run_body``; return its path.

    ``preamble`` runs before champollion_utils is imported (used to block psutil or set the umask).
    """
    body = textwrap.indent(textwrap.dedent(run_body).strip() or "pass", " " * 8)
    head = textwrap.dedent(preamble).strip()
    source = (
        textwrap.dedent(
            """
            import os
            import sys

            PREAMBLE

            import json
            import subprocess
            import threading
            import time

            from champollion_utils import script_builder
            from champollion_utils.script_builder import ScriptBuilder

            script_builder.check_for_updates = lambda *args, **kwargs: None


            def worker_pid_after(seconds):
                time.sleep(seconds)
                return os.getpid()


            class Demo(ScriptBuilder):
                def __init__(self):
                    super().__init__("STAGE", "tree sampler demo")

                def run(self):
            RUN_BODY
                    return RETURN_CODE


            if __name__ == "__main__":
                sys.exit(Demo().main())
            """
        )
        .replace("PREAMBLE", head)
        .replace("STAGE", stage)
        .replace("RETURN_CODE", str(return_code))
        .replace("RUN_BODY", body)
    )
    return write_driver(tmp_path, source)


def _run(
    script: Path,
    env: dict[str, str],
    cwd: Path,
    args: tuple[str, ...] = (),
    timeout: float = 180,
):
    return run_script(script, env, cwd, args=args, timeout=timeout)


def _flag_run(
    tmp_path: Path,
    run_body: str,
    return_code: int = 0,
    preamble: str = "",
    **extra: str,
):
    """Run the demo ScriptBuilder with --profile <tmp_path>/prof; return (result, profile_dir)."""
    profile_dir = tmp_path / "prof"
    profile_dir.mkdir(exist_ok=True)
    driver = _script_builder_driver(tmp_path, run_body, return_code, preamble=preamble)
    result = _run(
        driver,
        _scrubbed_env(**extra),
        tmp_path / "work",
        args=("--profile", str(profile_dir)),
    )
    return result, profile_dir


def _ok(result) -> None:
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def _value(stdout: str, key: str) -> str:
    prefix = key + "="
    found = [
        line[len(prefix) :] for line in stdout.splitlines() if line.startswith(prefix)
    ]
    assert found, f"no {key}= line in stdout:\n{stdout}"
    return found[-1]


def _tree_files(profile_dir: Path) -> list[Path]:
    """CPU tree files of every run under ``profile_dir`` (GPU .gpu.jsonl files left out)."""
    return sorted(
        p
        for p in profile_dir.glob("*/tree/*.jsonl")
        if not p.name.endswith(".gpu.jsonl")
    )


def _tree_lines(profile_dir: Path) -> list[dict]:
    files = _tree_files(profile_dir)
    assert files, (
        f"no tree file under {profile_dir}/<run_id>/tree/: {sorted(map(str, profile_dir.rglob('*')))}"
    )
    return [
        json.loads(line)
        for path in files
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def _lines_of(lines: list[dict], pid: int) -> list[dict]:
    return [line for line in lines if line.get("pid") == pid]


def _sidecars(profile_dir: Path) -> list[dict]:
    return [
        json.loads(p.read_text()) for p in sorted(profile_dir.glob("*/proc/*.json"))
    ]


def _sample_times(lines: list[dict], pid: int) -> list[float]:
    return sorted({line["t"] for line in _lines_of(lines, pid)})


def _gaps(times: list[float]) -> list[float]:
    return [later - earlier for earlier, later in itertools.pairwise(times)]


# --------------------------------------------------------------------------
# The tree file
# --------------------------------------------------------------------------


def _assert_tree_file_named_after(profile_dir: Path, pid: int) -> None:
    files = _tree_files(profile_dir)
    assert len(files) == 1, f"expected one tree file, got {files}"
    path = files[0]
    assert path.name == f"{socket.gethostname()}-{pid}.jsonl"
    run_ids = {s["run_id"] for s in _sidecars(profile_dir) if s.get("pid") == pid}
    assert run_ids == {path.parent.parent.name}, (
        f"tree file {path} is not in the script's run dir {run_ids}"
    )


def test_profile_flag_writes_tree_file_named_after_script_pid(tmp_path):
    """--profile writes the tree file."""
    result, profile_dir = _flag_run(
        tmp_path,
        "time.sleep(0.5)\nprint('PID=' + str(os.getpid()), flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    _assert_tree_file_named_after(profile_dir, int(_value(result.stdout, "PID")))


def test_exported_profile_env_writes_tree_file_named_after_script_pid(tmp_path):
    """Exported CHAMPOLLION_PROFILE writes the tree file."""
    profile_dir = tmp_path / "prof"
    profile_dir.mkdir()
    driver = _script_builder_driver(
        tmp_path, "time.sleep(0.5)\nprint('PID=' + str(os.getpid()), flush=True)"
    )
    env = _scrubbed_env(
        CHAMPOLLION_PROFILE=str(profile_dir),
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    result = _run(driver, env, tmp_path / "work")
    _ok(result)
    _assert_tree_file_named_after(profile_dir, int(_value(result.stdout, "PID")))


@needs_sleep
def test_tree_file_records_non_python_child(tmp_path):
    """Tree file records a non-Python child (sleep stands in for an AIMS binary)."""
    result, profile_dir = _flag_run(
        tmp_path,
        "child = subprocess.Popen(['sleep', '1.0'])\nchild.wait()\nprint(f'CHILD_PID={child.pid}', flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    child_pid = int(_value(result.stdout, "CHILD_PID"))
    lines = _lines_of(_tree_lines(profile_dir), child_pid)
    assert lines, f"no tree line for the sleep child {child_pid}"
    assert {line["name"] for line in lines} == {"sleep"}


@needs_sh
@needs_sleep
def test_tree_file_records_grandchild_of_script(tmp_path):
    """Tree file records a grandchild."""
    result, profile_dir = _flag_run(
        tmp_path,
        "child = subprocess.Popen(['sh', '-c', 'sleep 1.0 & echo GRANDCHILD_PID=$!; wait'])\n"
        "child.wait()\n"
        "print(f'CHILD_PID={child.pid}', flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    child_pid = int(_value(result.stdout, "CHILD_PID"))
    grandchild_pid = int(_value(result.stdout, "GRANDCHILD_PID"))
    lines = _lines_of(_tree_lines(profile_dir), grandchild_pid)
    assert lines, f"no tree line for the grandchild {grandchild_pid}"
    assert {line["ppid"] for line in lines} == {child_pid}


@needs_sleep
def test_tree_lines_hold_exactly_the_tree_keys(tmp_path):
    """Tree line keys."""
    result, profile_dir = _flag_run(
        tmp_path,
        "subprocess.run(['sleep', '0.5'], check=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    lines = _tree_lines(profile_dir)
    assert lines, "the tree file holds no line"
    wrong = [line for line in lines if set(line) != TREE_KEYS]
    assert not wrong, f"lines with other keys than {sorted(TREE_KEYS)}: {wrong[:3]}"


# --------------------------------------------------------------------------
# Sampling period
# --------------------------------------------------------------------------


@needs_sleep
def test_sampler_period_follows_interval_env(tmp_path):
    """Sampler period from CHAMPOLLION_PROFILE_INTERVAL_S (0.25 s here)."""
    result, profile_dir = _flag_run(
        tmp_path,
        "child = subprocess.Popen(['sleep', '2.0'])\nchild.wait()\nprint(f'CHILD_PID={child.pid}', flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S="0.25",
    )
    _ok(result)
    times = _sample_times(
        _tree_lines(profile_dir), int(_value(result.stdout, "CHILD_PID"))
    )
    assert len(times) >= 4, (
        f"a 2 s child sampled every 0.25 s gave {len(times)} samples: {times}"
    )
    gaps = _gaps(times)
    assert min(gaps) >= 0.2, f"samples closer than the 0.25 s period: {gaps}"
    assert statistics.median(gaps) <= 0.5, (
        f"median gap far above the 0.25 s period: {gaps}"
    )


@needs_sleep
def test_sampler_default_period_is_one_second(tmp_path):
    """Sampler default period (CHAMPOLLION_PROFILE_INTERVAL_S absent)."""
    result, profile_dir = _flag_run(
        tmp_path,
        "child = subprocess.Popen(['sleep', '3.5'])\nchild.wait()\nprint(f'CHILD_PID={child.pid}', flush=True)",
    )
    _ok(result)
    times = _sample_times(
        _tree_lines(profile_dir), int(_value(result.stdout, "CHILD_PID"))
    )
    assert 2 <= len(times) <= 5, (
        f"a 3.5 s child sampled once per second gave {len(times)} samples: {times}"
    )
    gaps = _gaps(times)
    assert min(gaps) >= 0.8, f"samples closer than one second: {gaps}"
    assert statistics.median(gaps) <= 1.5, f"median gap far above one second: {gaps}"


# --------------------------------------------------------------------------
# One sampler per run; sampler identity
# --------------------------------------------------------------------------


@needs_sleep
def test_profiled_python_child_starts_no_second_sampler(tmp_path):
    """One tree sampler per run (a profiled ScriptBuilder child starts none)."""
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    child = _script_builder_driver(
        child_dir, "subprocess.run(['sleep', '0.5'], check=True)", stage="child-stage"
    )
    result, profile_dir = _flag_run(
        tmp_path,
        f"subprocess.run([sys.executable, {str(child)!r}], check=True)\nprint('PID=' + str(os.getpid()), flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    files = sorted(profile_dir.glob("*/tree/*.jsonl"))
    assert len(files) == 1, f"expected exactly one tree file, got {files}"
    assert (
        files[0].name == f"{socket.gethostname()}-{_value(result.stdout, 'PID')}.jsonl"
    )


def test_sampler_exports_sampler_pid_to_children(tmp_path):
    """Sampler exports its pid (CHAMPOLLION_PROFILE_SAMPLER_PID)."""
    result, _profile_dir = _flag_run(
        tmp_path,
        "print('SAMPLER=' + os.environ.get('CHAMPOLLION_PROFILE_SAMPLER_PID', ''), flush=True)\n"
        "print('PID=' + str(os.getpid()), flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    assert _value(result.stdout, "SAMPLER") == _value(result.stdout, "PID")


def test_sampler_runs_in_named_thread(tmp_path):
    """Sampler thread name."""
    result, _profile_dir = _flag_run(
        tmp_path,
        "print('THREADS=' + json.dumps(sorted(t.name for t in threading.enumerate())), flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    assert SAMPLER_THREAD in json.loads(_value(result.stdout, "THREADS"))


# --------------------------------------------------------------------------
# Lazy psutil
# --------------------------------------------------------------------------


def test_importing_profiling_does_not_import_psutil(tmp_path):
    """Lazy psutil import (guard: holds before the sampler exists)."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import sys\n"
        "import champollion_utils.profiling  # noqa: F401\n"
        "print('PSUTIL=' + str('psutil' in sys.modules), flush=True)\n"
    )
    result = _run(probe, _scrubbed_env(), tmp_path / "work")
    _ok(result)
    assert _value(result.stdout, "PSUTIL") == "False"


BLOCK_PSUTIL = """
import logging

sys.modules["psutil"] = None  # import psutil now raises ImportError


class _CaptureProfilingLog(logging.Handler):
    def emit(self, record):
        with open(os.environ["PROFILING_LOG_CAPTURE"], "a", encoding="utf-8") as handle:
            handle.write(record.levelname + "\\t" + record.getMessage().replace("\\n", " ") + "\\n")


logging.getLogger("PROFILING_LOGGER").addHandler(_CaptureProfilingLog())
""".replace("PROFILING_LOGGER", PROFILING_LOGGER)


def _warnings_naming(capture: Path, needle: str):
    """Return the captured (level, message) records and the WARNING messages holding ``needle``."""
    records = [line.split("\t", 1) for line in capture.read_text().splitlines() if line]
    named = [m for level, m in records if level == "WARNING" and needle in m]
    return records, named


def test_missing_psutil_logs_one_warning(tmp_path):
    """Missing psutil logs one warning on logger champollion_utils.profiling."""
    capture = tmp_path / "profiling.log"
    capture.touch()
    result, _profile_dir = _flag_run(
        tmp_path,
        "time.sleep(0.3)",
        preamble=BLOCK_PSUTIL,
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
        PROFILING_LOG_CAPTURE=str(capture),
    )
    _ok(result)
    records, psutil_warnings = _warnings_naming(capture, "psutil")
    assert len(psutil_warnings) == 1, (
        f"records on {PROFILING_LOGGER}: {records}\nstderr:\n{result.stderr}"
    )


def test_missing_psutil_keeps_exit_status(tmp_path):
    """Missing psutil keeps the exit status of run() (guard: holds before the sampler exists)."""
    capture = tmp_path / "profiling.log"
    result, _profile_dir = _flag_run(
        tmp_path,
        "time.sleep(0.3)",
        return_code=3,
        preamble=BLOCK_PSUTIL,
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
        PROFILING_LOG_CAPTURE=str(capture),
    )
    assert result.returncode == 3, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


# --------------------------------------------------------------------------
# Worker children: joblib loky and p_tqdm p_map
# --------------------------------------------------------------------------

LOKY_BODY = """
from joblib import Parallel, delayed

pids = Parallel(n_jobs=2, backend="loky")(delayed(worker_pid_after)(0.6) for _ in range(4))
print("WORKERS=" + json.dumps(sorted(set(pids))), flush=True)
print("PID=" + str(os.getpid()), flush=True)
"""

P_MAP_BODY = """
from p_tqdm import p_map

pids = p_map(worker_pid_after, [0.3] * 4, num_cpus=2, disable=True)
print("WORKERS=" + json.dumps(sorted(set(pids))), flush=True)
print("PID=" + str(os.getpid()), flush=True)
"""


def _worker_run(tmp_path: Path, body: str):
    result, profile_dir = _flag_run(
        tmp_path, body, CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL
    )
    _ok(result)
    return result, profile_dir, json.loads(_value(result.stdout, "WORKERS"))


def test_tree_file_records_loky_workers(tmp_path):
    """Tree file records loky workers."""
    import joblib  # noqa: F401  (must fail, not skip, when missing)

    _result, profile_dir, workers = _worker_run(tmp_path, LOKY_BODY)
    sampled = {line["pid"] for line in _tree_lines(profile_dir)}
    missing = sorted(set(workers) - sampled)
    assert not missing, f"loky workers absent from the tree file: {missing}"


def test_loky_worker_writes_sidecar_of_run(tmp_path):
    """Loky worker writes a sidecar with the script's run_id (coverage proof; may hold before green)."""
    import joblib  # noqa: F401  (must fail, not skip, when missing)

    result, profile_dir, workers = _worker_run(tmp_path, LOKY_BODY)
    sidecars = _sidecars(profile_dir)
    script_pid = int(_value(result.stdout, "PID"))
    run_ids = {s["run_id"] for s in sidecars if s.get("pid") == script_pid}
    assert len(run_ids) == 1, f"script sidecars: {run_ids}"
    for pid in workers:
        found = [s for s in sidecars if s.get("pid") == pid]
        assert found, f"no sidecar for loky worker {pid}"
        assert {s["run_id"] for s in found} == run_ids


def test_p_map_worker_writes_fork_sidecar_of_run(tmp_path):
    """p_map worker writes a fork sidecar (coverage proof; may hold before green)."""
    import p_tqdm  # noqa: F401  (must fail, not skip, when missing)

    _result, profile_dir, workers = _worker_run(tmp_path, P_MAP_BODY)
    sidecars = _sidecars(profile_dir)
    for pid in workers:
        found = [s for s in sidecars if s.get("pid") == pid]
        assert found, f"no sidecar for p_map worker {pid}"
        assert {s["origin"] for s in found} == {"fork"}


# --------------------------------------------------------------------------
# Privacy
# --------------------------------------------------------------------------


def test_tree_file_is_owner_only(tmp_path):
    """Tree file is owner-only (0600) under a permissive umask."""
    result, profile_dir = _flag_run(
        tmp_path,
        "time.sleep(0.5)",
        preamble="os.umask(0o022)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    files = _tree_files(profile_dir)
    assert files, f"no tree file under {profile_dir}/<run_id>/tree/"
    modes = {path.name: oct(path.stat().st_mode & 0o777) for path in files}
    assert set(modes.values()) == {oct(0o600)}, modes


@needs_sh
@needs_sleep
def test_tree_cmdline_redacts_secret_values(tmp_path):
    """Tree file redacts secret arguments (--flag value, --flag=value, NAME=value, any case)."""
    secrets = [f"S3CRET{index}" for index in range(8)]
    argv = [
        "sh", "-c", "sleep 1.0", "_",
        "--token", secrets[0],
        "--PASSWORD=" + secrets[1],
        "--Api-Key", secrets[2],
        "--hf_token=" + secrets[3],
        "HF_TOKEN=" + secrets[4],
        "password=" + secrets[5],
        "API-KEY=" + secrets[6],
        "--Token", secrets[7],
        "--other", "visible",
    ]  # fmt: skip
    result, profile_dir = _flag_run(
        tmp_path,
        f"child = subprocess.Popen({argv!r})\nchild.wait()\nprint(f'CHILD_PID={{child.pid}}', flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
    )
    _ok(result)
    child_pid = int(_value(result.stdout, "CHILD_PID"))
    raw = "".join(path.read_text() for path in _tree_files(profile_dir))
    leaked = [secret for secret in secrets if secret in raw]
    assert not leaked, f"secret values written to the tree file: {leaked}"
    lines = _lines_of(_tree_lines(profile_dir), child_pid)
    assert lines, f"no tree line for the child {child_pid}"
    cmdline = lines[0]["cmdline"]
    assert cmdline[cmdline.index("--token") + 1] == "***"
    assert cmdline[cmdline.index("--Api-Key") + 1] == "***"
    assert cmdline[cmdline.index("--Token") + 1] == "***"
    assert "--PASSWORD=***" in cmdline
    assert "--hf_token=***" in cmdline
    assert "HF_TOKEN=***" in cmdline
    assert "password=***" in cmdline
    assert "API-KEY=***" in cmdline
    assert cmdline[cmdline.index("--other") + 1] == "visible"


# --------------------------------------------------------------------------
# Invalid sampling period (user decision 2026-11-19, Q3)
# --------------------------------------------------------------------------

# Values that are not a positive finite decimal number.
INVALID_INTERVALS = pytest.mark.parametrize(
    "interval",
    ["abc", "0", "-1", "", "nan", "inf"],
    ids=["non-numeric", "zero", "negative", "empty", "nan", "inf"],
)

CAPTURE_PROFILING_LOG = """
import logging


class _CaptureProfilingLog(logging.Handler):
    def emit(self, record):
        with open(os.environ["PROFILING_LOG_CAPTURE"], "a", encoding="utf-8") as handle:
            handle.write(record.levelname + "\\t" + record.getMessage().replace("\\n", " ") + "\\n")


logging.getLogger("PROFILING_LOGGER").addHandler(_CaptureProfilingLog())
""".replace("PROFILING_LOGGER", PROFILING_LOGGER)


@needs_sleep
@INVALID_INTERVALS
def test_invalid_interval_falls_back_to_one_second(tmp_path, interval):
    """Invalid sampler period falls back to one second."""
    result, profile_dir = _flag_run(
        tmp_path,
        "child = subprocess.Popen(['sleep', '3.5'])\nchild.wait()\nprint(f'CHILD_PID={child.pid}', flush=True)",
        CHAMPOLLION_PROFILE_INTERVAL_S=interval,
    )
    _ok(result)
    times = _sample_times(
        _tree_lines(profile_dir), int(_value(result.stdout, "CHILD_PID"))
    )
    assert 2 <= len(times) <= 5, (
        f"a 3.5 s child sampled once per second gave {len(times)} samples: {times}"
    )
    gaps = _gaps(times)
    assert min(gaps) >= 0.8, f"samples closer than one second: {gaps}"
    assert statistics.median(gaps) <= 1.5, f"median gap far above one second: {gaps}"


@INVALID_INTERVALS
def test_invalid_interval_logs_one_warning(tmp_path, interval):
    """Invalid sampler period logs one warning naming the value (its repr) on champollion_utils.profiling."""
    capture = tmp_path / "profiling.log"
    capture.touch()
    result, _profile_dir = _flag_run(
        tmp_path,
        "time.sleep(0.3)",
        preamble=CAPTURE_PROFILING_LOG,
        CHAMPOLLION_PROFILE_INTERVAL_S=interval,
        PROFILING_LOG_CAPTURE=str(capture),
    )
    _ok(result)
    records, naming = _warnings_naming(capture, repr(interval))
    assert len(naming) == 1, (
        f"records on {PROFILING_LOGGER}: {records}\nstderr:\n{result.stderr}"
    )


# --------------------------------------------------------------------------
# Missing psutil turns profiling off for the process and its descendants
# (user decision 2026-11-19, Q4)
# --------------------------------------------------------------------------


def _psutil_off_run(tmp_path: Path, run_body: str = ""):
    """Run the demo with psutil blocked in the script only; run() starts a ScriptBuilder and a plain Python child.

    The children can import psutil (when installed): only the env they inherit decides whether they are profiled.
    """
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    child = _script_builder_driver(child_dir, "time.sleep(0.3)", stage="child-stage")
    capture = tmp_path / "profiling.log"
    capture.touch()
    body = (
        f"subprocess.run([sys.executable, {str(child)!r}], check=True)\n"
        "subprocess.run([sys.executable, '-c', 'import time; time.sleep(0.3)'], check=True)\n"
        "time.sleep(0.3)\n" + run_body
    )
    result, profile_dir = _flag_run(
        tmp_path,
        body,
        preamble=BLOCK_PSUTIL,
        CHAMPOLLION_PROFILE_INTERVAL_S=FAST_INTERVAL,
        PROFILING_LOG_CAPTURE=str(capture),
    )
    _ok(result)
    return result, profile_dir


def test_missing_psutil_writes_no_tree_file(tmp_path):
    """Missing psutil writes no tree file (guard: holds before the sampler exists)."""
    _result, profile_dir = _psutil_off_run(tmp_path)
    found = sorted(map(str, profile_dir.rglob("tree/*.jsonl")))
    assert not found, f"tree files written while psutil is missing: {found}"


def test_missing_psutil_writes_no_sidecar(tmp_path):
    """Missing psutil writes no sidecar (script or descendant)."""
    _result, profile_dir = _psutil_off_run(tmp_path)
    found = sorted(map(str, profile_dir.rglob("proc/*.json")))
    assert not found, f"sidecars written while psutil is missing: {found}"


def test_missing_psutil_writes_no_prof_file(tmp_path):
    """Missing psutil writes no cProfile dump (script or descendant)."""
    _result, profile_dir = _psutil_off_run(tmp_path)
    found = sorted(map(str, profile_dir.rglob("*.prof")))
    assert not found, f".prof files written while psutil is missing: {found}"


def test_missing_psutil_unsets_profile_env_for_run(tmp_path):
    """Missing psutil leaves children unprofiled: run() sees no CHAMPOLLION_PROFILE."""
    result, _profile_dir = _psutil_off_run(
        tmp_path,
        "print('PROFILE=' + os.environ.get('CHAMPOLLION_PROFILE', '<absent>'), flush=True)",
    )
    assert _value(result.stdout, "PROFILE") == "<absent>"
