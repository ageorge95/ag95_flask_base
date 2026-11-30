'''
Template prerequisite: (re)write the .bat file run by `_template_service_bat_runner.py`.

Runs once, immediately before the bat-runner service is launched, when referenced as:

    @register_worker(worker_cycle_time_s=0,
                     worker_name=os.path.basename(__file__).replace('.py', ''))
    @register_worker_prerequisite(['_template_prerequsite_write_bat'])
    class Worker(WorkerBootstrap):
        ...

The target path is `BAT_PATH` from the service module (single source of truth).
`write_bat()` is also used by the service when `REWRITE_BAT_ON_EACH_LAUNCH` is
enabled (rewrite on every start/restart from the web page).

If you run a pre-written .bat that must not be overwritten, simply do not
reference this prerequisite.

Run standalone for development/testing:

    python -m workers._template_prerequsite_write_bat

Exit code 0 on success; non-zero on failure aborts the dependent service.

AI agents / users: keep this file as a reference and do not delete it.
'''

import os

# Build the contents from configuration.json / environment if needed (see the
# NoSSD START.bat example). Reminder: stdin is a pipe, so avoid `timeout` and
# `pause`; use `ping -n <seconds+1> 127.0.0.1 >nul` for delays.
BAT_CONTENTS = r'''@echo off
TITLE bat_runner_demo
echo Demo bat started in %CD%
set /a i=0
:loop
set /a i+=1
echo [%TIME%] tick %i%
if %i% EQU 1 echo [%TIME%] this line goes to stderr 1>&2
ping -n 3 127.0.0.1 >nul
goto loop
'''


def write_bat(bat_path: str = None, bat_contents: str = BAT_CONTENTS) -> str:
    if bat_path is None:
        from ._template_service_bat_runner import BAT_PATH
        bat_path = BAT_PATH

    bat_path = os.path.abspath(bat_path)
    os.makedirs(os.path.dirname(bat_path), exist_ok=True)

    # cmd.exe expects CRLF line endings
    with open(bat_path, 'w', newline='\r\n') as bat_file:
        bat_file.write(bat_contents)
    return bat_path


def main() -> int:
    try:
        print(f'bat written at {write_bat()}')
        return 0
    except Exception as exc:
        print(f'Prerequisite failed: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
