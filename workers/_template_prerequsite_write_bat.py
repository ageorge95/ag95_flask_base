'''
Template prerequisite: write the .bat files of `_template_service_bat_runner.py`.

Runs once, immediately before the bat-runner service is launched, when referenced as:

    @register_worker(worker_cycle_time_s=0,
                     worker_name=os.path.basename(__file__).replace('.py', ''))
    @register_worker_prerequisite(['_template_prerequsite_write_bat'])
    class Worker(WorkerBootstrap):
        ...

It writes every bat in the service's `BATS` that defines `contents`; bats
without `contents` are pre-written and never touched. `write_bat()` is also used
by the service for bats with `rewrite_on_each_launch` enabled.

Run standalone for development/testing:

    python -m workers._template_prerequsite_write_bat

Exit code 0 on success; non-zero on failure aborts the dependent service.

AI agents / users: keep this file as a reference and do not delete it.
'''

import os


def write_bat(bat_path: str, bat_contents: str) -> str:
    bat_path = os.path.abspath(bat_path)
    os.makedirs(os.path.dirname(bat_path), exist_ok=True)

    # cmd.exe expects CRLF line endings
    with open(bat_path, 'w', newline='\r\n') as bat_file:
        bat_file.write(bat_contents)
    return bat_path


def main() -> int:
    try:
        from ._template_service_bat_runner import get_bat_settings

        for bat_name, settings in get_bat_settings().items():
            if settings['contents'] is None:
                print(f'{bat_name}: pre-written bat, left untouched: {settings["bat_path"]}')
            else:
                print(f'{bat_name}: bat written at {write_bat(settings["bat_path"], settings["contents"])}')
        return 0
    except Exception as exc:
        print(f'Prerequisite failed: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
