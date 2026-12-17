"""Tests for the ScriptBuilder ``--log [PATH]`` option (run log through RunLogCapture).

Task: TASK-RUNLOG-BDRABCZUK-69F1A5D6C5CF. Requirements:
REQ-RUNLOG-BDRABCZUK-EE680ACE5753 (no run log without --log),
REQ-RUNLOG-BDRABCZUK-DA480BA6D303 (--log PATH),
REQ-RUNLOG-BDRABCZUK-6D5CCBFB0BB8 (bare --log uses default_log_path()),
REQ-RUNLOG-BDRABCZUK-DD27802F0906 (default path ./.log/<prog>_<YYYYmmdd-HHMMSS>.log),
REQ-RUNLOG-BDRABCZUK-6C2C17856A41 (footer exit code is run()'s return value),
REQ-RUNLOG-BDRABCZUK-89188BE1BF06 (footer exit code 1 when run() raises).

Task: TASK-LOGDEFAULT-BDRABCZUK-EB281E2FA7BF (Defect DEF-LOGDEFAULT-BDRABCZUK-4EBA40E59B80). Requirements:
REQ-LOGDEFAULT-BDRABCZUK-6BEC306854B7 (bare --log keeps the run log out of the cwd),
REQ-LOGDEFAULT-BDRABCZUK-5F6B81A178C4 (default path <output>/.log/<prog>_<YYYYmmdd-HHMMSS>.log;
supersedes REQ-RUNLOG-BDRABCZUK-DD27802F0906),
REQ-LOGDEFAULT-BDRABCZUK-348F673E3A80 (bare --log without --output value: exit 2, run() not called),
REQ-LOGDEFAULT-BDRABCZUK-E0EF9B71B577 (bare --log without --output value: stderr names --log <PATH>).

main() redirects file descriptors 1 and 2 when --log is given, so each main()
scenario runs in a fresh interpreter: the capture and the logging that main()
sets up never touch the pytest process. The update check is stubbed out in the
driver so no test touches the network.
"""

import json
import os
import re
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path

from champollion_utils.script_builder import ScriptBuilder

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
RUN_MARKER = "RUN-OUTPUT-runlog-7f3a"
END_OF_RUN = "==== end of run ===="

DRIVER = textwrap.dedent(
    """
    import json
    import sys

    from champollion_utils import script_builder
    from champollion_utils.script_builder import ScriptBuilder

    script_builder.check_for_updates = lambda *args, **kwargs: None

    CONFIG = json.loads(sys.argv[1])
    SCRIPT_ARGS = sys.argv[2:]


    class DemoScript(ScriptBuilder):
        def __init__(self):
            super().__init__("demo", "demo script for the --log option")
            if CONFIG.get("with_output"):
                self.add_argument("--output", default=None)

        def run(self):
            print({marker!r}, flush=True)
            if CONFIG.get("probe_capture"):
                capture = self.run_log_capture
                print("CAPTURE-IN-RUN=" + str(capture.log_path), flush=True)
                if CONFIG.get("probe_move_to"):
                    capture.move_to(CONFIG["probe_move_to"])
            if CONFIG["run"] == "raise":
                raise RuntimeError("boom-runlog")
            return int(CONFIG["run"])


    if CONFIG.get("override_after_run"):

        def _after_run(self, success):
            print("after-run-override success=" + str(success), flush=True)

        DemoScript.after_run = _after_run

    if CONFIG.get("log_path_override"):
        DemoScript.default_log_path = lambda self: CONFIG["log_path_override"]

    sys.argv = ["demo", *SCRIPT_ARGS]
    script = DemoScript()
    print("CAPTURE-BEFORE=" + repr(script.run_log_capture), flush=True)
    try:
        code = script.main()
    except RuntimeError as error:
        print("MAIN-RAISED=" + str(error), flush=True)
        sys.exit(0)
    print("CAPTURE-AFTER=" + repr(script.run_log_capture), flush=True)
    print("ARGS-LOG=" + repr(getattr(script.args, "log", "<missing>")), flush=True)
    print("MAIN-RETURNED=" + str(code), flush=True)
    """
).format(marker=RUN_MARKER)


class DemoScript(ScriptBuilder):
    def __init__(self):
        super().__init__("demo", "demo script for default_log_path")

    def run(self):
        return 0


class OutputDemoScript(DemoScript):
    def __init__(self):
        super().__init__()
        self.add_argument("--output", default=None)


def _run_driver(tmp_path, workdir, script_args, **config):
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    config.setdefault("run", 0)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR)
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [sys.executable, str(driver), json.dumps(config), *script_args],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _workdir(tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    return workdir


def _describe(result):
    return (
        f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def _exit_status(result):
    """Status of the script: main()'s return value when it returned, else the process exit code."""
    match = re.search(r"^MAIN-RETURNED=(-?\d+)$", result.stdout, re.MULTILINE)
    return int(match.group(1)) if match else result.returncode


def _footer(log_text):
    assert END_OF_RUN in log_text, log_text
    return log_text.split(END_OF_RUN, 1)[1]


# REQ-RUNLOG-BDRABCZUK-EE680ACE5753
def test_main_without_log_option_writes_no_run_log(tmp_path):
    workdir = _workdir(tmp_path)
    result = _run_driver(tmp_path, workdir, [])

    assert "MAIN-RETURNED=0" in result.stdout, _describe(result)
    assert "ARGS-LOG=None" in result.stdout, _describe(result)
    assert sorted(p.name for p in workdir.rglob("*")) == [], _describe(result)


# REQ-RUNLOG-BDRABCZUK-DA480BA6D303
def test_main_with_log_path_copies_run_output_to_that_file(tmp_path):
    workdir = _workdir(tmp_path)
    log_path = tmp_path / "logs" / "nested" / "run.log"
    result = _run_driver(tmp_path, workdir, ["--log", str(log_path)])

    assert "MAIN-RETURNED=0" in result.stdout, _describe(result)
    assert log_path.is_file(), _describe(result)
    assert RUN_MARKER in log_path.read_text().splitlines(), _describe(result)


# REQ-RUNLOG-BDRABCZUK-6D5CCBFB0BB8
def test_main_with_bare_log_uses_overridden_default_log_path(tmp_path):
    workdir = _workdir(tmp_path)
    log_path = tmp_path / "stage_derivatives" / "stage.log"
    result = _run_driver(tmp_path, workdir, ["--log"], log_path_override=str(log_path))

    assert "MAIN-RETURNED=0" in result.stdout, _describe(result)
    assert log_path.is_file(), _describe(result)
    assert RUN_MARKER in log_path.read_text().splitlines(), _describe(result)


# REQ-RUNLOG-BDRABCZUK-6D5CCBFB0BB8 (with the base default_log_path)
# REQ-LOGDEFAULT-BDRABCZUK-5F6B81A178C4
def test_main_with_bare_log_uses_base_default_log_path(tmp_path):
    workdir = _workdir(tmp_path)
    output = tmp_path / "derivatives"
    result = _run_driver(
        tmp_path, workdir, ["--log", "--output", str(output)], with_output=True
    )

    assert "MAIN-RETURNED=0" in result.stdout, _describe(result)
    logs = sorted((output / ".log").glob("demo_*.log"))
    assert len(logs) == 1, _describe(result)
    assert RUN_MARKER in logs[0].read_text().splitlines(), _describe(result)


# REQ-LOGDEFAULT-BDRABCZUK-5F6B81A178C4
def test_default_log_path_is_output_dot_log_prog_timestamp(tmp_path, monkeypatch):
    workdir = _workdir(tmp_path)
    monkeypatch.chdir(workdir)
    output = tmp_path / "derivatives"
    script = OutputDemoScript()
    script.args = script.parser.parse_args(["--output", str(output)])
    before = datetime.now().astimezone().replace(microsecond=0)
    path = script.default_log_path()
    after = datetime.now().astimezone()

    directory, name = os.path.split(path)
    assert directory == os.path.join(str(output), ".log"), path
    match = re.fullmatch(r"demo_(\d{8}-\d{6})\.log", name)
    assert match, path
    stamp = datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").astimezone()
    assert before <= stamp <= after, (path, before, after)


# REQ-LOGDEFAULT-BDRABCZUK-6BEC306854B7
def test_main_with_bare_log_and_output_writes_nothing_in_cwd(tmp_path):
    workdir = _workdir(tmp_path)
    output = tmp_path / "derivatives"
    result = _run_driver(
        tmp_path, workdir, ["--log", "--output", str(output)], with_output=True
    )

    assert sorted(p.name for p in workdir.rglob("*")) == [], _describe(result)
    assert sorted((output / ".log").glob("demo_*.log")), _describe(result)


# REQ-LOGDEFAULT-BDRABCZUK-6BEC306854B7
def test_main_with_bare_log_without_output_writes_nothing_in_cwd(tmp_path):
    workdir = _workdir(tmp_path)
    result = _run_driver(tmp_path, workdir, ["--log"])

    assert sorted(p.name for p in workdir.rglob("*")) == [], _describe(result)


# REQ-LOGDEFAULT-BDRABCZUK-348F673E3A80 (script without an --output argument)
def test_main_with_bare_log_without_output_exits_2_without_run(tmp_path):
    workdir = _workdir(tmp_path)
    result = _run_driver(tmp_path, workdir, ["--log"])

    assert _exit_status(result) == 2, _describe(result)
    assert RUN_MARKER not in result.stdout.splitlines(), _describe(result)


# REQ-LOGDEFAULT-BDRABCZUK-348F673E3A80 (script with an --output argument left unset)
def test_main_with_bare_log_and_unset_output_exits_2_without_run(tmp_path):
    workdir = _workdir(tmp_path)
    result = _run_driver(tmp_path, workdir, ["--log"], with_output=True)

    assert _exit_status(result) == 2, _describe(result)
    assert RUN_MARKER not in result.stdout.splitlines(), _describe(result)


# REQ-LOGDEFAULT-BDRABCZUK-E0EF9B71B577
def test_main_with_bare_log_without_output_names_log_path_form_on_stderr(tmp_path):
    workdir = _workdir(tmp_path)
    result = _run_driver(tmp_path, workdir, ["--log"])

    assert "--log <PATH>" in result.stderr, _describe(result)


# REQ-RUNLOG-BDRABCZUK-6C2C17856A41
def test_main_with_log_footer_exit_code_is_run_return_value(tmp_path):
    workdir = _workdir(tmp_path)
    log_path = tmp_path / "run.log"
    result = _run_driver(
        tmp_path, workdir, ["--log", str(log_path)], run=3, override_after_run=True
    )

    assert "MAIN-RETURNED=3" in result.stdout, _describe(result)
    assert "after-run-override success=False" in result.stdout, _describe(result)
    assert log_path.is_file(), _describe(result)
    assert re.search(r"^exit code: 3$", _footer(log_path.read_text()), re.MULTILINE), (
        log_path.read_text()
    )


# REQ-RUNLOG-BDRABCZUK-89188BE1BF06
def test_main_with_log_footer_exit_code_is_one_when_run_raises(tmp_path):
    workdir = _workdir(tmp_path)
    log_path = tmp_path / "run.log"
    result = _run_driver(tmp_path, workdir, ["--log", str(log_path)], run="raise")

    assert "MAIN-RAISED=boom-runlog" in result.stdout, _describe(result)
    assert log_path.is_file(), _describe(result)
    assert re.search(r"^exit code: 1$", _footer(log_path.read_text()), re.MULTILINE), (
        log_path.read_text()
    )


# REQ-LOGDEFAULT-BDRABCZUK-89DE036B24CF
def test_run_log_capture_is_active_capture_during_run_and_none_after(tmp_path):
    workdir = _workdir(tmp_path)
    log_path = tmp_path / "run.log"
    moved = tmp_path / "moved" / "final.log"
    result = _run_driver(
        tmp_path,
        workdir,
        ["--log", str(log_path)],
        probe_capture=True,
        probe_move_to=str(moved),
    )

    assert "MAIN-RETURNED=0" in result.stdout, _describe(result)
    assert "CAPTURE-BEFORE=None" in result.stdout, _describe(result)
    assert f"CAPTURE-IN-RUN={log_path}" in result.stdout, _describe(result)
    assert "CAPTURE-AFTER=None" in result.stdout, _describe(result)
    assert not log_path.exists(), _describe(result)
    text = moved.read_text()
    assert RUN_MARKER in text, text
    assert END_OF_RUN in text, text


# REQ-LOGDEFAULT-BDRABCZUK-89DE036B24CF
def test_run_log_capture_is_none_without_log(tmp_path):
    workdir = _workdir(tmp_path)
    result = _run_driver(tmp_path, workdir, [], probe_capture=False)

    assert "CAPTURE-BEFORE=None" in result.stdout, _describe(result)
    assert "CAPTURE-AFTER=None" in result.stdout, _describe(result)
