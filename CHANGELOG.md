# Changelog

## [Unreleased]

## [0.5.0] - 2026-12-17

### Added

- `RunLogCapture.move_to` moves an early run log, with the lines written so far, to the final output folder. It works across filesystems, keeps appending to the new file without loss or duplication, keeps the old log if the move fails, and refuses an inactive capture.
- `ScriptBuilder.run_log_capture` exposes the active run-log capture, so a running script can call `move_to`.
- Profiling: run-scoped profile directories, per-stage segments and sidecar files, cProfile and light modes, child processes joining the run, and `make_profiling_env` to prepare a profiled environment. Profile files are readable by their owner only.

### Fixed

- A bare `--log` no longer writes the run log to `./.log` in the current directory. The default is `<output>/.log`. Without an `--output` value, the command exits with status 2 and names the `--log <PATH>` form.

## [0.4.3] - 2026-11-16

### Changed

- ScriptBuilder's print_args, execute_command and validate_paths messages go
  through the champollion_utils logger (the command line at LOG level, errors
  at ERROR) instead of being printed on stdout. Tracked in the pipeline ledger
  as TASK-LOGGING-BDRABCZUK-0D3FE48FC54E (commit 73b4ee4).
