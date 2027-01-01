"""Template service: run several .bat files, store their output in the DB, control them over HTTP (starter scaffold).

This module is a **template** for supervising external console programs
(Windows `.bat` files) from inside the framework. One service manages all the
bats listed in `BATS`. It is NOT active by default: the `@register_worker` /
`@register_worker_prerequisite` decorators are commented out and the DB tables
in `db/structure.py` are commented out.

What it does:
- Launches each bat as `cmd.exe /c <bat_path>`, a child of this service process,
  in its own hidden console, with stdout/stderr redirected to pipes.
- Stores every output line in `bat_runner_output` and one record per launch in
  `bat_runner_runs`, both keyed by `bat_name` (via the DB-ops service, using a
  single writer thread).
- Exposes a small control API on `127.0.0.1:CONTROL_PORT`:
      GET  /bats                        -> status of every bat (+ DB writer stats)
      POST /bats/<bat_name>/start       -> start (no-op if already running)
      POST /bats/<bat_name>/stop        -> graceful stop via a real Ctrl-C (force-kill after stop_grace_s)
      POST /bats/<bat_name>/restart     -> stop + start
  `server/routes/_template_route_bat_runner.py` proxies this API and serves a
  web page with Start / Stop / Restart buttons per bat and a live output tail.
- A bat waiting for a delayed start (`start_delay_s` at autostart, or
  `auto_restart_delay_s` after it exits on its own) is in state `scheduled` and
  its status carries `next_start_at` / `starts_in_s` / `scheduled_reason`, so
  the web page can show a live countdown instead of a misleading `stopped`.
  Start during the wait starts immediately; Stop cancels the pending start.
- Stops all bats in parallel (Ctrl-C) when the framework exits (`exit` command).

Companion files:
- `workers/_template_prerequsite_write_bat.py` -- writes the bats that define `contents`, at startup.
- `server/routes/_template_route_bat_runner.py` -- dashboard + JSON proxy.
- `server/templates/bat_runner/bat_runner.html` -- the dashboard page.
- `db/structure.py` -- `bat_runner_runs` / `bat_runner_output` example tables.

How to use:
1. Describe your bats in `BATS` (one entry per bat; see `DEFAULT_BAT_SETTINGS`):
   - pre-written bat: set `bat_path` only (no `contents`); it is never overwritten.
   - generated bat: also set `contents`; it is written at startup by the
     prerequisite (and on every launch if `rewrite_on_each_launch` is True).
2. Move the example tables from `database_structure_example` into
   `database_structure` in `db/structure.py`.
3. Uncomment `@register_worker(...)` and `@register_worker_prerequisite(...)`
   (the prerequisite is only needed if some bats define `contents`).
4. Uncomment `@register_route` in the route module.
5. Run standalone for development: `python -m workers._template_service_bat_runner`
   (the DB-ops service must be running for the output to be stored).
Adding a bat later = adding an entry to `BATS`; nothing else changes.

Notes / gotchas (Windows only):
- Each bat gets its own (hidden) console, so a Ctrl-C reaches only that bat's
  process tree. It is delivered by a tiny helper process that attaches to the
  console and calls `GenerateConsoleCtrlEvent`; cmd.exe then asks
  "Terminate batch job (Y/N)?", which is answered by writing `Y` to stdin.
- stdin of a bat is a pipe, so commands that refuse redirected input (e.g.
  `timeout /t 5`, `pause`) fail. Use `ping -n 6 127.0.0.1 >nul` for delays.
- Programs that detect a pipe may buffer their output. `PYTHONUNBUFFERED=1` is
  set for Python children; for others use their "unbuffered" option.
- Output is read with `iter_pipe_lines()`: `stream.read1(4096)` (one raw read,
  returns as soon as bytes are available) plus a CR/LF splitter, NOT
  `stream.read(4096)`. On Windows `BufferedReader.read(n)` blocks until n bytes
  or EOF, so output would only appear when the bat exits (e.g. on Stop/Restart).
  Splitting on bare CR too makes console progress bars (which rewrite the
  current line with `\r`, as PoCX miner does on each scan) show live instead of
  being held until the next `\n`/EOF (which plain `readline()` does).
- With `KILL_BATS_IF_SERVICE_DIES = True` the bats are placed in a Windows Job
  Object, so they cannot outlive this service process (no hidden orphans).
- Bat names are used in URLs and DB filters: letters, digits, `_` and `-` only.

AI agents / users: this is THE canonical starting point for running/supervising
external console programs. Keep it as a reference and do not delete it.
"""

import os
import re
import sys
import time
import uuid
import queue
import ctypes
import threading
import subprocess
from ctypes import wintypes
from datetime import datetime
import psutil
from ._loader import register_worker, register_worker_prerequisite
from ._bootstrap import WorkerBootstrap
from logging import getLogger
from ag95 import (configure_logger,
                  SqLiteDbWrapperServiceClient)
from traceback import format_exc
from waitress import create_server
from flask import (Flask,
                   jsonify)

# --- settings --------------------------------------------------------------
CONTROL_PORT = 8912                    # localhost port of the control API
ECHO_TO_CONSOLE = True                 # also print the bats' output in the main console
KILL_BATS_IF_SERVICE_DIES = True       # Job Object safety net against orphaned processes
MAX_DB_QUEUE = 100_000                 # pending DB writes before new output lines are dropped

DB_TABLE_RUNS = 'bat_runner_runs'
DB_TABLE_OUTPUT = 'bat_runner_output'

DEFAULT_BAT_SETTINGS = {
    'bat_path': None,                  # required; relative to the repo root or absolute
    'cwd': None,                       # None -> the folder of bat_path
    'contents': None,                  # None -> pre-written bat; str -> written by the prerequisite
    'rewrite_on_each_launch': False,   # with contents: also rewrite on every (re)start from the web page
    'autostart': True,                 # start the bat when the service starts
    'start_delay_s': 0,                # delay (after the service start) before the autostart; 'scheduled' meanwhile
    'auto_restart_on_exit': False,     # relaunch the bat when it ends on its own (not on a user stop)
    'auto_restart_delay_s': 5,         # delay before an automatic relaunch (avoids tight crash loops)
    'stop_grace_s': 10,                # time allowed after Ctrl-C before the process tree is killed
    'output_encoding': 'oem',          # console code page; use 'utf-8' if the bat runs `chcp 65001`
}

# Reminder: stdin is a pipe, so avoid `timeout` and `pause` inside the bats.
_DEMO_TICKER_BAT = r'''@echo off
echo Demo ticker started in %CD%
set /a i=0
:loop
set /a i+=1
echo [%TIME%] tick %i%
if %i% EQU 1 echo [%TIME%] this line goes to stderr 1>&2
ping -n 3 127.0.0.1 >nul
goto loop
'''

_DEMO_SHORT_LIVED_BAT = r'''@echo off
echo [%TIME%] short-lived demo: working for ~6s, then exiting with code 3
ping -n 7 127.0.0.1 >nul
echo [%TIME%] done, exiting (auto_restart_on_exit relaunches it)
exit /b 3
'''

BATS = {
    'demo_ticker': {'bat_path': os.path.join('bat_runner', 'demo_ticker.bat'),
                    'contents': _DEMO_TICKER_BAT,
                    'start_delay_s': 3},     # brief 'scheduled' countdown at cold start (demo)
    'demo_short_lived': {'bat_path': os.path.join('bat_runner', 'demo_short_lived.bat'),
                         'contents': _DEMO_SHORT_LIVED_BAT,
                         'auto_restart_on_exit': True,
                         'auto_restart_delay_s': 15},
    # a pre-written bat (never overwritten), started from the web page only:
    # 'my_tool': {'bat_path': r'C:\tools\my_tool\START.bat',
    #             'autostart': False,
    #             'stop_grace_s': 30},
}

_BAT_NAME_RE = re.compile(r'^[A-Za-z0-9_-]+$')


def get_bat_settings() -> dict:
    """BATS merged with DEFAULT_BAT_SETTINGS and validated: {bat_name: settings}."""
    all_settings = {}
    for bat_name, overrides in BATS.items():
        if not _BAT_NAME_RE.match(bat_name):
            raise ValueError(f'invalid bat name {bat_name!r}: use letters, digits, _ and - only')
        unknown = set(overrides) - set(DEFAULT_BAT_SETTINGS)
        if unknown:
            raise ValueError(f'unknown settings for bat {bat_name!r}: {sorted(unknown)}')
        settings = {**DEFAULT_BAT_SETTINGS, **overrides}
        if not settings['bat_path']:
            raise ValueError(f'bat {bat_name!r} has no bat_path')
        all_settings[bat_name] = settings
    return all_settings


def iter_pipe_lines(stream, encoding: str):
    """Yield decoded lines from a binary stdout/stderr pipe, live.

    Uses ``stream.read1(4096)`` instead of ``stream.read(4096)``: on Windows a
    ``BufferedReader.read(n)`` blocks until n bytes are accumulated or EOF, so
    all output would be delayed until the child exits (visible at once only on
    Stop/Restart). ``read1`` performs at most one raw read and returns whatever
    bytes are available now.

    Like ``for raw in iter(stream.readline, b'')`` but bare CR is treated as a
    line separator too: console progress displays rewrite the current line with
    CR and ``readline()`` would only return the whole CR-joined blob once the
    next LF arrives (or at EOF). A run of consecutive CRs (plus an optional
    following LF) is treated as ONE terminator: Windows programs emitting an
    explicit CRLF through a text-mode stream produce ``\\r\\r\\n``, and splitting
    on each CR would add a spurious empty line after every real line. A CR run
    split across two reads is handled by holding back a trailing CR run until
    the next chunk arrives.

    A leading CR run at the start of a line that is not followed by LF is
    dropped instead of being emitted as an empty line: some programs prefix
    each record with a cursor reset (e.g. ``\\rLINE\\r\\n`` to clear a progress
    bar before logging). Genuine empty lines still arrive as CRLF/LF and are
    preserved, so plain bats without any CR progress output are unaffected.
    """
    pending = b''
    while True:
        chunk = stream.read1(4096)
        eof = not chunk
        data = pending + chunk if chunk else pending
        if not data:
            if eof:
                return
            continue

        lines = []
        start = 0
        i = 0
        n = len(data)
        while i < n:
            byte = data[i]
            if byte == 10:  # LF
                lines.append(data[start:i])
                i += 1
                start = i
            elif byte == 13:  # CR
                j = i
                while j < n and data[j] == 13:
                    j += 1
                if j == n and not eof:
                    # trailing CR run: hold it in pending and wait for the next
                    # chunk so a split terminator is not turned into an extra line
                    break
                if i == start and (j == n or data[j] != 10):
                    # leading bare CR run with no content before it and no LF
                    # after it: a cursor reset / progress-bar clear (e.g.
                    # "\rLINE\r\n"), not an empty line
                    i = j
                    start = i
                    continue
                lines.append(data[start:i])
                if j < n and data[j] == 10:
                    j += 1  # CR run followed by LF -> one terminator
                i = j
                start = i
            else:
                i += 1

        # after a trailing-CR break `start` still precedes the held CR, so it stays in pending
        pending = data[start:]
        for raw_line in lines:
            yield raw_line.decode(encoding, errors='replace')

        if eof:
            # flush a final unterminated line; a lone trailing CR is just a separator
            tail = pending.rstrip(b'\r')
            if tail:
                yield tail.decode(encoding, errors='replace')
            return


# Runs in a separate process: attaches to the bat's console and sends Ctrl-C to it.
_CTRL_C_HELPER = r'''
import ctypes, sys
k = ctypes.windll.kernel32
k.FreeConsole()
if not k.AttachConsole(int(sys.argv[1])):
    sys.exit(2)
k.SetConsoleCtrlHandler(None, True)  # do not kill the helper itself
sys.exit(0 if k.GenerateConsoleCtrlEvent(0, 0) else 3)
'''


def exit_file_watcher(log, exit_flag_func, action):
    while True:
        if exit_flag_func():
            log.info(f"Exit command detected.")
            action()
            break
        time.sleep(1)


# --- Windows Job Object (kill the bat trees if this service process dies) ----
class _JobBasicLimits(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64),
                ('PerJobUserTimeLimit', ctypes.c_int64),
                ('LimitFlags', wintypes.DWORD),
                ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t),
                ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t),
                ('PriorityClass', wintypes.DWORD),
                ('SchedulingClass', wintypes.DWORD)]


class _JobExtendedLimits(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', _JobBasicLimits),
                ('IoInfo', ctypes.c_ulonglong * 6),
                ('ProcessMemoryLimit', ctypes.c_size_t),
                ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsage', ctypes.c_size_t),
                ('PeakJobMemoryUsage', ctypes.c_size_t)]


class KillOnCloseJob:
    def __init__(self):
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        self._k32 = k32

        # the handle is intentionally never closed: the OS closes it when this process ends
        self._handle = k32.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

        info = _JobExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(self._handle, 9,  # JobObjectExtendedLimitInformation
                                           ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, popen: subprocess.Popen):
        if not self._k32.AssignProcessToJobObject(self._handle, int(popen._handle)):
            raise ctypes.WinError(ctypes.get_last_error())


# --- DB writer: a single thread + a single client for all DB writes -----------
class DbWriter:
    def __init__(self, log, db_port: int):
        self._log = log
        self._db_port = db_port
        self._queue = queue.Queue(maxsize=MAX_DB_QUEUE)
        self.dropped_lines = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def add_line(self, bat_name: str, run_id: str, stream: str, line: str):
        try:
            self._queue.put_nowait(('line', (bat_name, run_id, stream, line)))
        except queue.Full:
            self.dropped_lines += 1

    def run_started(self, bat_name: str, run_id: str, bat_path: str, start_timestamp: float):
        self._queue.put(('run_started', (bat_name, run_id, bat_path, start_timestamp)))

    def run_ended(self, run_id: str, end_timestamp: float, return_code: int, stop_reason: str):
        self._queue.put(('run_ended', (run_id, end_timestamp, return_code, stop_reason)))

    def close_unfinished_runs(self):
        # runs left open by a previous service instance that died
        self._queue.put(('close_unfinished_runs', ()))

    def flush(self, timeout_s: float = 10):
        deadline = time.time() + timeout_s
        while self._queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.1)

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    def _write(self, client, kind, args):
        if kind == 'line':
            bat_name, run_id, stream, line = args
            client.insert_record(table_name=DB_TABLE_OUTPUT,
                                 column_names=['bat_name', 'run_id', 'stream', 'line'],
                                 column_values=[bat_name, run_id, stream, line])
        elif kind == 'run_started':
            bat_name, run_id, bat_path, start_timestamp = args
            client.insert_record(table_name=DB_TABLE_RUNS,
                                 column_names=['bat_name', 'run_id', 'bat_path', 'start_timestamp'],
                                 column_values=[bat_name, run_id, bat_path, start_timestamp])
        elif kind == 'run_ended':
            run_id, end_timestamp, return_code, stop_reason = args
            for (record_id,) in client.get_records(table_name=DB_TABLE_RUNS,
                                                   select_values=['ID'],
                                                   where_statement=f"run_id == '{run_id}'"):
                client.update_record(table_name=DB_TABLE_RUNS,
                                     record_ID=record_id,
                                     data={'end_timestamp': end_timestamp,
                                           'return_code': return_code,
                                           'stop_reason': stop_reason})
        elif kind == 'close_unfinished_runs':
            for (record_id,) in client.get_records(table_name=DB_TABLE_RUNS,
                                                   select_values=['ID'],
                                                   where_statement='end_timestamp IS NULL'):
                client.update_record(table_name=DB_TABLE_RUNS,
                                     record_ID=record_id,
                                     data={'stop_reason': 'service_died'})

    def _loop(self):
        client = None
        while True:
            kind, args = self._queue.get()
            try:
                # one retry with a fresh client (e.g. the DB-ops service was restarted)
                for attempt in range(2):
                    try:
                        if client is None:
                            client = SqLiteDbWrapperServiceClient(port=self._db_port)
                        self._write(client, kind, args)
                        break
                    except Exception:
                        client = None
                        if attempt:
                            self._log.error(f'DB write failed, dropping {kind}:\n{format_exc(chain=False)}')
                        else:
                            time.sleep(1)
            finally:
                self._queue.task_done()


# --- one supervised bat ---------------------------------------------------------
class BatProcess:
    def __init__(self, name: str, settings: dict, log, db: DbWriter, job):
        self.name = name
        self.settings = settings
        self._log = log
        self._db = db
        self._job = job

        self._op_lock = threading.Lock()     # serializes start / stop / restart
        self._state_lock = threading.Lock()  # protects the fields below (held only briefly)
        self._popen = None
        self._state = 'stopped'
        self._run_id = None
        self._started_at = None
        self._exited_event = threading.Event()
        self._pending_stop_reason = None
        self._last_return_code = None
        self._last_stop_reason = None
        self._last_error = None
        self._user_actions = 0               # bumped by every user action; cancels pending auto-restarts
        self._shutting_down = False
        self._next_start_at = None           # epoch deadline of a pending delayed start (state 'scheduled')
        self._scheduled_reason = None        # 'autostart' | 'auto_restart'
        self._scheduled_seq = 0              # bumped on every schedule/clear; stale delayed threads must not clear a newer schedule

    @property
    def bat_path(self) -> str:
        return os.path.abspath(self.settings['bat_path'])

    # ---------------- public API ------------------------------------------------
    def status(self) -> dict:
        with self._state_lock:
            now = time.time()
            return {'name': self.name,
                    'state': self._state,
                    'pid': self._popen.pid if self._popen else None,
                    'run_id': self._run_id,
                    'started_at': self._started_at,
                    'uptime_s': round(now - self._started_at, 1) if self._started_at else None,
                    'next_start_at': self._next_start_at,
                    'starts_in_s': round(max(0.0, self._next_start_at - now), 1) if self._next_start_at else None,
                    'scheduled_reason': self._scheduled_reason,
                    'last_return_code': self._last_return_code,
                    'last_stop_reason': self._last_stop_reason,
                    'last_error': self._last_error,
                    'bat_path': self.bat_path,
                    'autostart': self.settings['autostart'],
                    'auto_restart_on_exit': self.settings['auto_restart_on_exit']}

    def start(self, user_action: bool = True) -> dict:
        with self._op_lock:
            if user_action:
                self._user_actions += 1
            return self._start()

    def stop(self, reason: str = 'user_stop', user_action: bool = True) -> dict:
        with self._op_lock:
            if user_action:
                self._user_actions += 1
            return self._stop(reason)

    def restart(self) -> dict:
        with self._op_lock:
            self._user_actions += 1
            result = self._stop('user_restart')
            if not result['ok']:
                return result
            return self._start()

    def shutdown(self):
        """Called on framework exit: stop the bat and never start it again."""
        with self._op_lock:
            self._shutting_down = True
            self._stop('framework_exit')

    def start_after(self, delay_s: float, reason: str) -> bool:
        """Start the bat after a delay (state 'scheduled' meanwhile); a user action cancels it."""
        with self._op_lock:
            snapshot = self._user_actions
            seq = self._schedule_start(delay_s, reason)
        if seq is None:
            return False
        threading.Thread(target=self._delayed_start, args=(delay_s, seq, snapshot), daemon=True).start()
        return True

    def _delayed_start(self, delay_s: float, seq: int, user_actions_snapshot: int):
        time.sleep(delay_s)
        with self._op_lock:
            # skip if the user pressed any button meanwhile, or the framework is exiting
            if self._user_actions == user_actions_snapshot and not self._shutting_down:
                self._start()
            else:
                self._clear_schedule(seq)

    def _schedule_start(self, delay_s: float, reason: str) -> int | None:
        """Set the pending-start deadline and state 'scheduled'. Caller must hold _op_lock."""
        with self._state_lock:
            if self._state != 'stopped':
                return None
            self._next_start_at = time.time() + delay_s
            self._scheduled_reason = reason
            self._scheduled_seq += 1
            self._state = 'scheduled'
            return self._scheduled_seq

    def _clear_schedule_locked(self):
        """Clear the pending-start deadline. Caller must hold _state_lock."""
        self._next_start_at = None
        self._scheduled_reason = None
        self._scheduled_seq += 1

    def _clear_schedule(self, seq: int = None):
        """Cancel a pending start; with `seq`, only if that schedule is still the current one."""
        with self._state_lock:
            if seq is not None and seq != self._scheduled_seq:
                return
            self._clear_schedule_locked()
            if self._state == 'scheduled':
                self._state = 'stopped'

    # ---------------- internals -----------------------------------------------
    def _result(self, ok: bool, message: str) -> dict:
        return {'ok': ok, 'message': f'{self.name}: {message}', 'status': self.status()}

    def _start(self) -> dict:
        if self._shutting_down:
            return self._result(False, 'service is shutting down')
        if self._state not in ('stopped', 'scheduled'):
            return self._result(True, f'already {self._state}')

        settings = self.settings
        bat_path = self.bat_path
        try:
            if settings['contents'] is not None and settings['rewrite_on_each_launch']:
                from ._template_prerequsite_write_bat import write_bat
                write_bat(bat_path, settings['contents'])

            if not os.path.isfile(bat_path):
                raise FileNotFoundError(f'bat file not found: {bat_path}')

            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE

            env = os.environ.copy()
            env.setdefault('PYTHONUNBUFFERED', '1')

            popen = subprocess.Popen(['cmd.exe', '/c', bat_path],
                                     stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE,
                                     cwd=os.path.abspath(settings['cwd']) if settings['cwd'] else os.path.dirname(bat_path),
                                     env=env,
                                     creationflags=subprocess.CREATE_NEW_CONSOLE,
                                     startupinfo=startupinfo)
            if self._job:
                self._job.assign(popen)
        except Exception as e:
            self._log.error(f'[{self.name}] could not start the bat:\n{format_exc(chain=False)}')
            self._clear_schedule()  # drops a pending 'scheduled' state back to 'stopped'
            with self._state_lock:
                self._last_error = str(e)
            return self._result(False, f'start failed: {e}')

        run_id = uuid.uuid4().hex
        started_at = time.time()
        exited_event = threading.Event()
        with self._state_lock:
            self._clear_schedule_locked()
            self._popen = popen
            self._state = 'running'
            self._run_id = run_id
            self._started_at = started_at
            self._exited_event = exited_event
            self._pending_stop_reason = None
            self._last_error = None

        self._db.run_started(self.name, run_id, bat_path, started_at)
        self._log.info(f'[{self.name}] started {bat_path} with PID {popen.pid}, run_id {run_id}')

        readers = [threading.Thread(target=self._read_stream, args=(popen, stream_name, run_id), daemon=True)
                   for stream_name in ('stdout', 'stderr')]
        for reader in readers:
            reader.start()
        threading.Thread(target=self._wait_for_exit, args=(popen, run_id, readers, exited_event),
                         daemon=True).start()

        return self._result(True, f'started (PID {popen.pid})')

    def _stop(self, reason: str) -> dict:
        with self._state_lock:
            popen, exited_event = self._popen, self._exited_event
            if self._state == 'scheduled':
                # cancel the pending delayed start; the delayed thread sees the bumped _user_actions / seq mismatch
                self._clear_schedule_locked()
                self._state = 'stopped'
            already_stopped = self._state == 'stopped' or popen is None
            if not already_stopped:
                self._state = 'stopping'
                self._pending_stop_reason = reason
        if already_stopped:
            return self._result(True, 'already stopped')

        self._log.info(f'[{self.name}] stopping PID {popen.pid} ({reason}) with Ctrl-C ...')
        try:
            subprocess.run([sys.executable, '-c', _CTRL_C_HELPER, str(popen.pid)],
                           creationflags=subprocess.CREATE_NO_WINDOW,
                           timeout=10)
            # answer cmd.exe's "Terminate batch job (Y/N)?" prompt
            popen.stdin.write(b'Y\r\n')
            popen.stdin.flush()
        except Exception as e:
            self._log.warning(f'[{self.name}] Ctrl-C delivery problem: {e}')

        grace_s = self.settings['stop_grace_s']
        # re-check is_set(): the bat may have exited on its own between the timeout and the kill
        if not exited_event.wait(timeout=grace_s) and not exited_event.is_set():
            self._log.warning(f'[{self.name}] PID {popen.pid} still alive after {grace_s}s, killing the process tree')
            with self._state_lock:
                self._pending_stop_reason = f'{reason}+killed'
            self._kill_tree(popen.pid)
            exited_event.wait(timeout=10)

        return self._result(exited_event.is_set(), f'stopped ({self._last_stop_reason})')

    @staticmethod
    def _kill_tree(pid: int):
        # psutil.Process() is lazy and does not check existence; force the lookup so
        # a pid that has just exited is told apart from a live one. Every step below
        # tolerates processes exiting concurrently (the stop grace may expire just
        # as the bat exits on its own): _kill_tree must never raise.
        try:
            parent = psutil.Process(pid)
            parent.create_time()
        except psutil.Error:
            return
        try:
            processes = parent.children(recursive=True) + [parent]
        except psutil.Error:
            processes = [parent]  # enumeration failed (e.g. parent just died); kill at least the parent
        for process in processes:
            try:
                process.kill()
            except psutil.Error:
                pass
        try:
            psutil.wait_procs(processes, timeout=5)
        except psutil.Error:
            pass

    def _read_stream(self, popen, stream_name: str, run_id: str):
        color = '32' if stream_name == 'stdout' else '31'
        prefix = f"\x1b[{color};1m{self.name}\x1b[0m:"
        encoding = self.settings['output_encoding']
        stream = getattr(popen, stream_name)
        for line in iter_pipe_lines(stream, encoding):
            self._db.add_line(self.name, run_id, stream_name, line)
            if ECHO_TO_CONSOLE:
                try:
                    print(prefix + line, flush=True)
                except Exception:
                    pass
        stream.close()

    def _wait_for_exit(self, popen, run_id: str, readers, exited_event):
        return_code = popen.wait()
        for reader in readers:
            reader.join(timeout=5)  # let the readers drain the last lines

        with self._state_lock:
            stop_reason = self._pending_stop_reason or 'exited'
            self._popen = None
            self._state = 'stopped'
            self._started_at = None
            self._last_return_code = return_code
            self._last_stop_reason = stop_reason
            user_actions_snapshot = self._user_actions
        exited_event.set()

        self._db.run_ended(run_id, datetime.now().timestamp(), return_code, stop_reason)
        self._log.info(f'[{self.name}] run {run_id} ended with return code {return_code} ({stop_reason})')

        if self.settings['auto_restart_on_exit'] and stop_reason == 'exited' and not self._shutting_down:
            delay_s = self.settings['auto_restart_delay_s']
            with self._op_lock:
                # schedule atomically with the snapshot check, so a user action racing the exit cannot be overwritten
                seq = self._schedule_start(delay_s, 'auto_restart') \
                    if self._user_actions == user_actions_snapshot and not self._shutting_down else None
            if seq is None:
                return
            self._log.info(f'[{self.name}] auto-restart in {delay_s}s ...')
            time.sleep(delay_s)
            with self._op_lock:
                # skip if the user pressed any button meanwhile, or the framework is exiting
                if self._user_actions == user_actions_snapshot and not self._shutting_down:
                    self._start()
                else:
                    self._clear_schedule(seq)


# --- all supervised bats ----------------------------------------------------------
class BatRunner:
    def __init__(self, log, db_port: int):
        self._log = log
        self._db = DbWriter(log=log, db_port=db_port)
        self._db.close_unfinished_runs()
        job = KillOnCloseJob() if KILL_BATS_IF_SERVICE_DIES else None
        self.bats = {name: BatProcess(name=name, settings=settings, log=log, db=self._db, job=job)
                     for name, settings in get_bat_settings().items()}
        self.shut_down = False

        # Windows passes the "ignore Ctrl-C" flag on to child processes; clear it
        # so that the bats (and their children) can be stopped with Ctrl-C.
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)

    def status(self) -> dict:
        return {'bats': [bat.status() for bat in self.bats.values()],
                'db_pending_writes': self._db.pending,
                'db_dropped_lines': self._db.dropped_lines}

    def autostart(self):
        for bat in self.bats.values():
            if bat.settings['autostart']:
                delay_s = bat.settings['start_delay_s']
                if delay_s > 0:
                    self._log.info(f'[{bat.name}] autostart in {delay_s}s ...')
                    bat.start_after(delay_s, reason='autostart')
                else:
                    bat.start(user_action=False)

    def shutdown(self):
        """Stop all bats in parallel (one grace period in total), then flush the DB writes."""
        self.shut_down = True
        threads = [threading.Thread(target=bat.shutdown) for bat in self.bats.values()]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self._db.flush()


# @register_worker(worker_cycle_time_s=0,
#                  worker_name=os.path.basename(__file__).replace('.py', ''))
# @register_worker_prerequisite(['_template_prerequsite_write_bat'])
class Worker(WorkerBootstrap):
    def __init__(self):
        super().__init__()

        # get a log instance
        configure_logger(log_name=os.path.join('logs', f'{os.path.basename(__file__)}.log'),
                         backupCount=5,
                         log_level='INFO')
        self._log = getLogger(f'{os.path.basename(__file__)}.log')

    def work(self) -> int:
        '''
        Runs until the framework exits; the bats are started/stopped by the BatRunner.
        Returns: an integer which signifies the success of the worker [0,1]
        '''
        runner = None
        try:
            self._log.info('Starting service ...')

            stop_event = threading.Event()
            runner = BatRunner(log=self._log,
                               db_port=self.config.get(reload=True)['db_ops_port'])

            service = Flask(__name__)

            @service.get('/bats')
            def bats_status():
                return jsonify(runner.status())

            @service.post('/bats/<bat_name>/<action>')
            def bat_action(bat_name, action):
                bat = runner.bats.get(bat_name)
                if bat is None:
                    return jsonify({'ok': False, 'message': f'unknown bat {bat_name}'}), 404
                if action not in ('start', 'stop', 'restart'):
                    return jsonify({'ok': False, 'message': f'unknown action {action}'}), 400
                return jsonify(getattr(bat, action)())

            def handle_shutdown():
                runner.shutdown()
                stop_event.set()

            # start exit file watcher
            threading.Thread(target=exit_file_watcher,
                             args=(self._log, self.should_exit, handle_shutdown),
                             daemon=True).start()

            # create_server binds the port here, so a busy port fails loudly
            # (instead of the web page silently talking to another process)
            server = create_server(service,
                                   host='127.0.0.1',
                                   port=CONTROL_PORT,
                                   threads=max(6, 2 * len(runner.bats) + 2))
            threading.Thread(target=server.run, daemon=True).start()

            runner.autostart()

            # Keep this thread alive until handle_shutdown is called
            while not stop_event.is_set():
                stop_event.wait(timeout=1.0)

            server.close()
            self._log.info('Service closed successfully')
            return 0
        except:
            self._log.error(f'Service failed:\n{format_exc(chain=False)}')
            return 1
        finally:
            # never leave the bats running behind a dead service
            if runner is not None and not runner.shut_down:
                runner.shutdown()

if __name__ == '__main__':
    exit(Worker().work())
