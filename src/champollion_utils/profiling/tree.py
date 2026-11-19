"""Process-tree sampler of a profiled ScriptBuilder run (psutil, one daemon thread).

Private module: it is not imported by ``champollion_utils.profiling`` and not part of its
``__all__``. psutil is imported only inside :func:`ensure_tree_sampler`, so importing the
profiling package leaves psutil out of ``sys.modules``. The boot file never loads this
module: only the root ScriptBuilder script samples.

The sampler writes ``<CHAMPOLLION_PROFILE>/<run_id>/tree/<host>-<pid>.jsonl`` (0600): one
JSON line per process of the script's tree and per sample.
"""

import atexit
import json
import logging
import math
import os
import socket
import threading
import time
from pathlib import Path

from champollion_utils.profiling.core import (
    ENV_PROFILE_DIR,
    ENV_PROFILE_INTERVAL,
    ENV_PROFILE_RUN,
    ENV_PROFILE_SAMPLER,
    LOGGER_NAME,
    PRIVATE_FILE_MODE,
    RUN_DIR_MODE,
)

DEFAULT_INTERVAL_S = 1.0
THREAD_NAME = "champollion-profile-sampler"
TREE_DIR_NAME = "tree"
REDACTED = "***"
# Names whose value is replaced in a command line, compared ignoring letter case.
SECRET_NAMES = frozenset({"token", "password", "api-key", "hf_token"})
JOIN_TIMEOUT_S = 2.0

logger = logging.getLogger(LOGGER_NAME)


def parse_interval(value: str | None) -> tuple[float, bool]:
    """Return ``(period, valid)`` for the CHAMPOLLION_PROFILE_INTERVAL_S value.

    None (variable absent) gives ``(1.0, True)``; a positive finite number gives itself;
    anything else (``abc``, ``0``, ``-1``, empty, ``nan``, ``inf``) gives ``(1.0, False)``.
    """
    if value is None:
        return DEFAULT_INTERVAL_S, True
    try:
        period = float(value)
    except ValueError:
        return DEFAULT_INTERVAL_S, False
    if math.isfinite(period) and period > 0:
        return period, True
    return DEFAULT_INTERVAL_S, False


def redact_cmdline(args: list[str]) -> list[str]:
    """Copy of ``args`` with the value of --token, --password, --api-key, --hf_token hidden.

    Handles ``--NAME value``, ``--NAME=value`` and the env-style ``NAME=value`` (name without
    dashes), ignoring letter case. Every other argument is kept as is.
    """
    redacted: list[str] = []
    hide_next = False
    for arg in args:
        if hide_next:
            redacted.append(REDACTED)
            hide_next = False
            continue
        name, equals, _ = arg.partition("=")
        if arg.startswith("--"):
            if name[2:].lower() in SECRET_NAMES:
                if equals:
                    redacted.append(f"{name}={REDACTED}")
                else:
                    redacted.append(arg)
                    hide_next = True
                continue
        elif equals and name.lower() in SECRET_NAMES:
            redacted.append(f"{name}={REDACTED}")
            continue
        redacted.append(arg)
    return redacted


def _describe(proc, host: str, now: float) -> dict | None:
    """One tree line of ``proc``, or None when it vanished, is a zombie or denies access."""
    import psutil

    try:
        with proc.oneshot():
            times = proc.cpu_times()
            return {
                "t": now,
                "host": host,
                "pid": proc.pid,
                "ppid": proc.ppid(),
                "create_time": proc.create_time(),
                "name": proc.name(),
                "cmdline": redact_cmdline(proc.cmdline()),
                "cpu_user_s": times.user,
                "cpu_sys_s": times.system,
                "rss_kb": proc.memory_info().rss // 1024,
                "num_threads": proc.num_threads(),
                "status": proc.status(),
            }
    except psutil.Error:
        return None


def _sample(root, host: str) -> list[dict]:
    """Lines of the script process and of each of its descendants, taken now."""
    import psutil

    now = time.time()
    try:
        procs = [root, *root.children(recursive=True)]
    except psutil.Error:
        procs = [root]
    lines = (_describe(proc, host, now) for proc in procs)
    return [line for line in lines if line is not None]


class _Sampler:
    """Daemon thread writing one sample of the process tree per period."""

    def __init__(self, handle, period: float, root, host: str, path: Path):
        self._handle = handle
        self._period = period
        self._root = root
        self._host = host
        self._path = path
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name=THREAD_NAME, daemon=True)

    def start(self) -> None:
        self.thread.start()
        atexit.register(self.stop)

    def stop(self) -> None:
        self._stop.set()
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(JOIN_TIMEOUT_S)

    def _loop(self) -> None:
        try:
            while True:
                text = "".join(
                    json.dumps(line) + "\n" for line in _sample(self._root, self._host)
                )
                self._handle.write(text)
                self._handle.flush()
                if self._stop.wait(self._period):
                    return
        except OSError as error:
            logger.warning(
                f"profiling tree sampler stopped: cannot write {self._path}: {error}"
            )
        finally:
            self._handle.close()


def _open_tree_file(path: Path):
    """Create ``tree/`` (0700) and the tree file (0600, whatever the umask); return the text handle."""
    tree_dir = path.parent
    tree_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(tree_dir, RUN_DIR_MODE)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE_MODE)
    try:
        os.fchmod(fd, PRIVATE_FILE_MODE)
        return os.fdopen(fd, "w", encoding="utf-8")
    except OSError:
        os.close(fd)
        raise


def ensure_tree_sampler() -> bool:
    """Start the sampler of this run; False when none was started.

    Precondition: profiling is on for this process (CHAMPOLLION_PROFILE and
    CHAMPOLLION_PROFILE_RUN_ID are in ``os.environ``). Returns False, starting nothing,
    when CHAMPOLLION_PROFILE_SAMPLER_PID is already set (one sampler per run), when psutil
    cannot be imported (the caller logged it) or when the tree file cannot be created
    (one WARNING). Never raises.
    """
    if os.environ.get(ENV_PROFILE_SAMPLER):
        return False
    try:
        import psutil
    except ImportError:
        return False
    value = os.environ.get(ENV_PROFILE_INTERVAL)
    period, valid = parse_interval(value)
    if not valid:
        logger.warning(
            f"{ENV_PROFILE_INTERVAL}={value!r} is not a positive finite number: "
            f"sampling once per {DEFAULT_INTERVAL_S:g} s"
        )
    host = socket.gethostname()
    pid = os.getpid()
    path = (
        Path(os.environ[ENV_PROFILE_DIR]).absolute()
        / os.environ[ENV_PROFILE_RUN]
        / TREE_DIR_NAME
        / f"{host}-{pid}.jsonl"
    )
    try:
        handle = _open_tree_file(path)
    except OSError as error:
        logger.warning(
            f"profiling tree sampler disabled: cannot create {path}: {error}"
        )
        return False
    os.environ[ENV_PROFILE_SAMPLER] = str(pid)
    _Sampler(handle, period, psutil.Process(pid), host, path).start()
    return True
