"""Template service: run a .bat file, store its output in the DB, control it over HTTP (starter scaffold).

This module is a **template** for supervising an external console program
(a Windows `.bat` file) from inside the framework. It is NOT active by default:
the `@register_worker` / `@register_worker_prerequisite` decorators are
commented out and the DB tables in `db/structure.py` are commented out.

What it does:
- Launches `cmd.exe /c <BAT_PATH>` as a child of this service process, in its
  own hidden console, with stdout/stderr redirected to pipes.
- Stores every output line in `bat_runner_output` and one record per launch in
  `bat_runner_runs` (via the DB-ops service, using a single writer thread).
- Exposes a small control API on `127.0.0.1:CONTROL_PORT`:
      GET  /status     -> current state (running / stopping / stopped, pid, uptime, ...)
      POST /start      -> start the bat (no-op if already running)
      POST /stop       -> graceful stop via a real Ctrl-C (force-kill after STOP_GRACE_S)
      POST /restart    -> stop + start
  `server/routes/_template_route_bat_runner.py` proxies this API and serves a
  web page with Start / Stop / Restart buttons and a live output tail.
- Stops the bat (Ctrl-C) when the framework exits (`exit` command).

Companion files:
- `workers/_template_prerequsite_write_bat.py` -- (re)writes the .bat at startup.
- `server/routes/_template_route_bat_runner.py` -- dashboard + JSON proxy.
- `server/templates/bat_runner/bat_runner.html` -- the dashboard page.
- `db/structure.py` -- `bat_runner_runs` / `bat_runner_output` example tables.

How to use:
1. Copy this file and its companions and rename them (e.g. `service_my_tool.py`).
   For several bats, use one copy per bat with its own `CONTROL_PORT` and
   `DB_TABLE_*` names (and update the imports in the route/prerequisite copies).
2. Point `BAT_PATH` to your own .bat, or keep the prerequisite to write one.
3. Move the example tables from `database_structure_example` into
   `database_structure` in `db/structure.py`.
4. Uncomment `@register_worker(...)` (and `@register_worker_prerequisite(...)`
   if the .bat must be written at startup).
5. Uncomment `@register_route` in the route module.
6. Run standalone for development: `python -m workers._template_service_bat_runner`
   (the DB-ops service must be running for the output to be stored).

Notes / gotchas (Windows only):
- Ctrl-C is delivered by a tiny helper process that attaches to the bat's
  hidden console and calls `GenerateConsoleCtrlEvent`. cmd.exe then asks
  "Terminate batch job (Y/N)?", which is answered by writing `Y` to stdin.
- stdin of the bat is a pipe, so commands that refuse redirected input (e.g.
  `timeout /t 5`) fail. Use `ping -n 6 127.0.0.1 >nul` for delays instead.
- Programs that detect a pipe may buffer their output. `PYTHONUNBUFFERED=1` is
  set for Python children; for others use their "unbuffered" option.
- With `KILL_BAT_IF_SERVICE_DIES = True` the bat is placed in a Windows Job
  Object, so it cannot outlive this service process (no hidden orphans).
- Output is decoded with `OUTPUT_ENCODING` ('oem' = the console code page).

AI agents / users: this is THE canonical starting point for running/supervising
an external console program. Keep it as a reference and do not delete it.
"""

import os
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
from waitress import serve
from flask import (Flask,
                   jsonify)

# --- settings --------------------------------------------------------------
CONTROL_PORT = 8912                    # localhost port of the control API
BAT_PATH = os.path.join('bat_runner', 'bat_runner_demo.bat')  # relative to the repo root
BAT_CWD = None                         # None -> the folder of BAT_PATH
REWRITE_BAT_ON_EACH_LAUNCH = False     # also rewrite the .bat on every (re)start from the web page
AUTOSTART = True                       # start the bat as soon as the service starts
AUTO_RESTART_ON_EXIT = False           # relaunch the bat when it ends on its own (not on a user stop)
AUTO_RESTART_DELAY_S = 5               # delay before an automatic relaunch (avoids tight crash loops)
STOP_GRACE_S = 10                      # time allowed after Ctrl-C before the process tree is killed
OUTPUT_ENCODING = 'oem'                # console code page; use 'utf-8' if the bat runs `chcp 65001`
ECHO_TO_CONSOLE = True                 # also print the bat output in the main console
KILL_BAT_IF_SERVICE_DIES = True        # Job Object safety net against orphaned processes
MAX_DB_QUEUE = 100_000                 # pending DB writes before new output lines are dropped

DB_TABLE_RUNS = 'bat_runner_runs'
DB_TABLE_OUTPUT = 'bat_runner_output'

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


# --- Windows Job Object (kill the bat tree if this service process dies) -----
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

    def add_line(self, run_id: str, stream: str, line: str):
        try:
            self._queue.put_nowait(('line', (run_id, stream, line)))
        except queue.Full:
            self.dropped_lines += 1

    def run_started(self, run_id: str, bat_path: str, start_timestamp: float):
        self._queue.put(('run_started', (run_id, bat_path, start_timestamp)))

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
            run_id, stream, line = args
            client.insert_record(table_name=DB_TABLE_OUTPUT,
                                 column_names=['run_id', 'stream', 'line'],
                                 column_values=[run_id, stream, line])
        elif kind == 'run_started':
            run_id, bat_path, start_timestamp = args
            client.insert_record(table_name=DB_TABLE_RUNS,
                                 column_names=['run_id', 'bat_path', 'start_timestamp'],
                                 column_values=[run_id, bat_path, start_timestamp])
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


# --- the process manager ------------------------------------------------------
class BatProcessManager:
    def __init__(self, log, db_port: int):
        self._log = log
        self._db = DbWriter(log=log, db_port=db_port)
        self._db.close_unfinished_runs()
        self._job = KillOnCloseJob() if KILL_BAT_IF_SERVICE_DIES else None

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

        # Windows passes the "ignore Ctrl-C" flag on to child processes; clear it
        # so that the bat (and its children) can be stopped with Ctrl-C.
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)

    # ---------------- public API (used by the control endpoints) --------------
    def status(self) -> dict:
        with self._state_lock:
            return {'state': self._state,
                    'pid': self._popen.pid if self._popen else None,
                    'run_id': self._run_id,
                    'started_at': self._started_at,
                    'uptime_s': round(time.time() - self._started_at, 1) if self._started_at else None,
                    'last_return_code': self._last_return_code,
                    'last_stop_reason': self._last_stop_reason,
                    'last_error': self._last_error,
                    'bat_path': os.path.abspath(BAT_PATH),
                    'auto_restart_on_exit': AUTO_RESTART_ON_EXIT,
                    'db_pending_writes': self._db.pending,
                    'db_dropped_lines': self._db.dropped_lines}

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
        """Called on framework exit: stop the bat and flush pending DB writes."""
        with self._op_lock:
            self._shutting_down = True
            self._stop('framework_exit')
        self._db.flush()

    # ---------------- internals -----------------------------------------------
    def _result(self, ok: bool, message: str) -> dict:
        return {'ok': ok, 'message': message, 'status': self.status()}

    def _start(self) -> dict:
        if self._shutting_down:
            return self._result(False, 'service is shutting down')
        if self._state != 'stopped':
            return self._result(True, f'already {self._state}')

        try:
            if REWRITE_BAT_ON_EACH_LAUNCH:
                from ._template_prerequsite_write_bat import write_bat
                write_bat()

            bat_path = os.path.abspath(BAT_PATH)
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
                                     cwd=os.path.abspath(BAT_CWD) if BAT_CWD else os.path.dirname(bat_path),
                                     env=env,
                                     creationflags=subprocess.CREATE_NEW_CONSOLE,
                                     startupinfo=startupinfo)
            if self._job:
                self._job.assign(popen)
        except Exception as e:
            self._log.error(f'Could not start the bat:\n{format_exc(chain=False)}')
            with self._state_lock:
                self._last_error = str(e)
            return self._result(False, f'start failed: {e}')

        run_id = uuid.uuid4().hex
        started_at = time.time()
        exited_event = threading.Event()
        with self._state_lock:
            self._popen = popen
            self._state = 'running'
            self._run_id = run_id
            self._started_at = started_at
            self._exited_event = exited_event
            self._pending_stop_reason = None
            self._last_error = None

        self._db.run_started(run_id, bat_path, started_at)
        self._log.info(f'Started {bat_path} with PID {popen.pid}, run_id {run_id}')

        readers = [threading.Thread(target=self._read_stream, args=(popen, name, run_id), daemon=True)
                   for name in ('stdout', 'stderr')]
        for reader in readers:
            reader.start()
        threading.Thread(target=self._wait_for_exit, args=(popen, run_id, readers, exited_event),
                         daemon=True).start()

        return self._result(True, f'started (PID {popen.pid})')

    def _stop(self, reason: str) -> dict:
        with self._state_lock:
            popen, exited_event = self._popen, self._exited_event
            already_stopped = self._state == 'stopped' or popen is None
            if not already_stopped:
                self._state = 'stopping'
                self._pending_stop_reason = reason
        if already_stopped:
            return self._result(True, 'already stopped')

        self._log.info(f'Stopping PID {popen.pid} ({reason}) with Ctrl-C ...')
        try:
            subprocess.run([sys.executable, '-c', _CTRL_C_HELPER, str(popen.pid)],
                           creationflags=subprocess.CREATE_NO_WINDOW,
                           timeout=10)
            # answer cmd.exe's "Terminate batch job (Y/N)?" prompt
            popen.stdin.write(b'Y\r\n')
            popen.stdin.flush()
        except Exception as e:
            self._log.warning(f'Ctrl-C delivery problem: {e}')

        if not exited_event.wait(timeout=STOP_GRACE_S):
            self._log.warning(f'PID {popen.pid} still alive after {STOP_GRACE_S}s, killing the process tree')
            with self._state_lock:
                self._pending_stop_reason = f'{reason}+killed'
            self._kill_tree(popen.pid)
            exited_event.wait(timeout=10)

        return self._result(exited_event.is_set(), f'stopped ({self._last_stop_reason})')

    @staticmethod
    def _kill_tree(pid: int):
        try:
            parent = psutil.Process(pid)
        except psutil.NoSuchProcess:
            return
        processes = parent.children(recursive=True) + [parent]
        for process in processes:
            try:
                process.kill()
            except psutil.Error:
                pass
        psutil.wait_procs(processes, timeout=5)

    def _read_stream(self, popen, stream_name: str, run_id: str):
        prefix = "\x1b[32;1mBAT\x1b[0m:" if stream_name == 'stdout' else "\x1b[31;1mBAT\x1b[0m:"
        stream = getattr(popen, stream_name)
        for raw in iter(stream.readline, b''):
            line = raw.decode(OUTPUT_ENCODING, errors='replace').rstrip('\r\n')
            self._db.add_line(run_id, stream_name, line)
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
        self._log.info(f'Run {run_id} ended with return code {return_code} ({stop_reason})')

        if AUTO_RESTART_ON_EXIT and stop_reason == 'exited' and not self._shutting_down:
            self._log.info(f'Auto-restart in {AUTO_RESTART_DELAY_S}s ...')
            time.sleep(AUTO_RESTART_DELAY_S)
            with self._op_lock:
                # skip if the user pressed any button meanwhile, or the framework is exiting
                if self._user_actions == user_actions_snapshot and not self._shutting_down:
                    self._start()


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
        Runs until the framework exits; the bat itself is started/stopped by the manager.
        Returns: an integer which signifies the success of the worker [0,1]
        '''
        manager = None
        try:
            self._log.info('Starting service ...')

            stop_event = threading.Event()
            manager = BatProcessManager(log=self._log,
                                        db_port=self.config.get(reload=True)['db_ops_port'])

            service = Flask(__name__)

            @service.get('/status')
            def status():
                return jsonify(manager.status())

            @service.post('/start')
            def start():
                return jsonify(manager.start())

            @service.post('/stop')
            def stop():
                return jsonify(manager.stop())

            @service.post('/restart')
            def restart():
                return jsonify(manager.restart())

            def handle_shutdown():
                manager.shutdown()
                stop_event.set()

            # start exit file watcher
            threading.Thread(target=exit_file_watcher,
                             args=(self._log, self.should_exit, handle_shutdown),
                             daemon=True).start()

            # Start Waitress in a DAEMON thread so it doesn't block the exit
            threading.Thread(target=serve,
                             kwargs={'app': service,
                                     'host': '127.0.0.1',
                                     'port': CONTROL_PORT,
                                     'threads': 6},
                             daemon=True).start()

            if AUTOSTART:
                manager.start(user_action=False)

            # Keep this thread alive until handle_shutdown is called
            while not stop_event.is_set():
                stop_event.wait(timeout=1.0)

            self._log.info('Service closed successfully')
            return 0
        except:
            self._log.error(f'Service failed:\n{format_exc(chain=False)}')
            return 1
        finally:
            # never leave the bat running behind a dead service
            if manager is not None and not manager._shutting_down:
                manager.shutdown()

if __name__ == '__main__':
    exit(Worker().work())
