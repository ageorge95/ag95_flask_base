import os
import time
import subprocess
import threading
import sys
import json
from . import (load_all_workers,
               WORKERS,
               DO_NOT_RUN_ANY_WORKER_BOOL)
from datetime import datetime
from ag95 import (configure_logger,
                  SqLiteDbWrapperServiceClient)
from logging import getLogger

# A thread-safe class to manage the running processes' dictionary.
# This encapsulates the dictionary and protects all access with a lock.
class WorkerManager:
    def __init__(self):
        # A dictionary to hold the subprocess objects, protected by a lock.
        self._running_workers = []
        self._lock = threading.Lock()

    def is_busy(self, worker_name):
        """
        Checks if a worker is currently running.
        This operation is protected by a lock to prevent race conditions.
        """
        with self._lock:
            # if the worker is still active return True
            if worker_name in self._running_workers:
                return True

            # otherwise return False
            return False

    def add_worker(self, worker_name):
        """
        Adds a new worker to the manager's list of running workers.
        This operation is also protected by a lock.
        """
        with self._lock:
            self._running_workers.append(worker_name)

    def remove_worker(self, worker_name):
        """
        Removes a worker from the manager's list of running workers.
        This operation is also protected by a lock.
        """
        with self._lock:
            self._running_workers.remove(worker_name)

# Create a single, thread-safe instance of the manager.
worker_manager = WorkerManager()

# and configure and get an instance of the main logger here as well
# NOTE: the 'main' logger is available when executed through START->start_workers_relay
# but when _detached_execution is executed directly (see the route workers prerequisites), the logger is missing
configure_logger(log_name=os.path.join('logs', 'main.log'))
_log = getLogger('main')

# Persistent HTTP session reused across all worker executions to avoid
# ephemeral port exhaustion (WinError 10048) from rapid session churn.
_db_client = None
_db_client_lock = threading.Lock()

def _get_db_client(port: int) -> SqLiteDbWrapperServiceClient:
    global _db_client
    if _db_client is None:
        with _db_client_lock:
            if _db_client is None:
                _db_client = SqLiteDbWrapperServiceClient(port=port)
    return _db_client


# Cold start delay support (see the cold_start_delay_s argument of
# register_worker in workers/_loader.py):
# a worker declared with cold_start_delay_s=N postpones its first start
# (the first launch of its worker process) until N seconds have passed
# since the relay started. By default (0) there is no delay.
_RELAY_START_TIME = time.time()
_worker_cold_start_done = set()


def _get_cold_start_delay_s(cls):
    """
    Return the cold_start_delay_s declared for the worker (0 by default).
    """
    return getattr(cls, 'worker_cold_start_delay_s', 0) or 0


def _wait_for_cold_start(cls, worker_name):
    """
    If this is the first start of the worker and the worker declared a
    cold_start_delay_s > 0, block until cold_start_delay_s seconds have
    passed since the relay started.

    The sleep is done in small increments so that an early exit (framework-wide
    via the 'exit' file or per-worker via the 'exit_{worker_name}' file) can
    break the timer and allow the worker to exit gracefully instead of being
    stuck for the whole cold_start_delay_s.

    Returns True if the cold start delay elapsed normally, False if it was
    aborted early because an exit file is present.
    """
    delay_s = _get_cold_start_delay_s(cls)
    if not delay_s or delay_s <= 0:
        return True
    if worker_name in _worker_cold_start_done:
        return True
    deadline = _RELAY_START_TIME + delay_s
    remaining_s = deadline - time.time()
    if remaining_s > 0:
        _log.info(f'Cold start delay for worker {worker_name}: '
                  f'first start postponed, waiting {remaining_s:.1f}s')
        exit_file = f'exit_{worker_name}'
        while time.time() < deadline:
            # framework-wide exit (user typed 'exit' in the console)
            # or per-worker exit (cls().exit() was called for this worker)
            if os.path.isfile('exit') or os.path.isfile(exit_file):
                _log.info(f'Cold start delay for worker {worker_name}: '
                          f'aborting early, exit file present')
                return False
            time.sleep(min(0.5, deadline - time.time()))
    # the cold start delay window has elapsed, so the first start is due
    _worker_cold_start_done.add(worker_name)
    return True


def _run_worker_prerequisites(cls) -> int:
    """
    Run (synchronously, blocking) any prerequisite declared on a worker via
    @register_worker_prerequisite([...]). Prerequisites are NOT workers and
    NOT services: they are never executed in a loop on their own. They only
    run immediately before a worker that references them is launched.

    Returns a non-zero code if a prerequisite failed, 0 otherwise.
    """
    prereqs = getattr(cls, '_worker_prerequisites', None)
    if not prereqs:
        return 0

    for prereq_name in prereqs:
        # Treat the name as a (possibly package-qualified) worker-side
        # module path (e.g. "_template_prerequsite" or
        # "workers._template_prerequsite"). Resolve to a dotted module name.
        module_name = prereq_name
        if '.' not in module_name:
            module_name = 'workers.' + module_name
        module_name = module_name.replace('/', '.')

        _log.info(f"Running prerequisite {prereq_name} for worker {cls.worker_name}")
        try:
            completed = subprocess.run(
                [sys.executable, '-m', module_name],
                stdin=subprocess.DEVNULL,
                close_fds=True)
            if completed.returncode != 0:
                _log.error(f"Prerequisite {prereq_name} exited with code "
                           f"{completed.returncode}")
                return completed.returncode
        except Exception as exc:
            _log.error(f"Unknown error running prerequisite {prereq_name}: {exc}")
            return 1
    return 0


def _detached_execution(cls, force: bool = False):
    """
    Function executed by a new thread to start a worker subprocess.
    :param force: If True, always run the worker regardless of cycle time.
    Before launching the worker, any declared prerequisites are run
    synchronously (blocking), one-shot, in the order declared.
    """
    worker_name = cls.worker_name
    worker_module = cls.worker_module
    worker_cycle_time_s = cls.worker_cycle_time_s

    # Run any prerequisite BEFORE launching the worker subprocess
    rc = _run_worker_prerequisites(cls)
    if rc != 0:
        return rc

    worker_manager.add_worker(worker_name)

    with open('configuration.json', 'r') as f:
        config = json.load(f)

    client = _get_db_client(config['db_ops_port'])

    try:

        # get the last execution timestamp
        if force or worker_cycle_time_s == 0:
            worker__last_exec_timestamp = 0
        else:
            query_result = client.get_records(table_name='workers_status',
                                              where_statement=f"worker_name == '{worker_name}'",
                                              limit=1,
                                              order='DESC')
            if query_result:
                worker__last_exec_timestamp = query_result[0][1]
            else:
                worker__last_exec_timestamp = 0

        # is it time to run the worker ?
        timestamp_start = datetime.now().timestamp()
        if force or (timestamp_start - worker__last_exec_timestamp) > worker_cycle_time_s:

            # a worker with cold_start_delay_s=N postpones its first start
            # (the first launch of its worker process) until N seconds
            # have passed since the relay started
            if not _wait_for_cold_start(cls, worker_name):
                # aborted early because the framework is exiting: do not
                # launch the worker subprocess, just let this thread finish
                return 0

            _log.info(f'Starting worker process for: {worker_name}')

            p = subprocess.Popen([sys.executable,
                                  '-m',
                                  worker_module],
                                 stdin=subprocess.DEVNULL,
                                 close_fds=True
                                 )

            # --- use the worker's timeout or a global default (e.g., 30 * 60 seconds = 30 min) ---
            # or use no timeout if a service is detected
            worker_timeout = None if worker_cycle_time_s == 0 else (getattr(cls, 'worker_timeout_s', None) or 30 * 60)

            try:
                exec_return_code = p.wait(timeout=worker_timeout)
                # Success -- process finished within timeout
            except subprocess.TimeoutExpired:
                _log.error(f'Worker {worker_name} timed out after {worker_timeout}s. Killing it.')
                p.kill()
                # Wait for the process to actually terminate
                exec_return_code = p.wait()  # this should return immediately after kill

            timestamp_end = datetime.now().timestamp()
            exec_duration_s = round(timestamp_end - timestamp_start, 2)
            _log.info(f'Worker process {worker_name} completed in {exec_duration_s}s with'
                      f' {"OK" if exec_return_code == 0 else "FAIL"} exec_return_code: {exec_return_code}')

            # do not attempt to insert a db record for a service that was scheduled to exit
            if not (worker_cycle_time_s == 0 and cls().should_exit()):

                client.insert_record(table_name='workers_status',
                                     column_names=['worker_name',
                                                   'exec_timestamp',
                                                   'exec_return_code',
                                                   'exec_duration_s'],
                                     column_values=[worker_name,
                                                    timestamp_end,
                                                    exec_return_code,
                                                    exec_duration_s])

            return exec_return_code

    except Exception as e:
        _log.error(f'Unknown error while running {worker_name}: {e}')

    finally:
        worker_manager.remove_worker(worker_name=worker_name)

def _sweep_worker_requests():
    """
    Sweep for worker_requests rows that are still unfulfilled (fulfilled_at IS NULL)
    and run each requested worker exactly once via _detached_execution(cls, force=True).

    This is the only place (besides the cycle-based sweep) where _detached_execution
    is invoked: the main-process relay is the sole owner of worker execution.
    Waitress routes only insert a request row and poll workers_status until the
    worker has run after the request was made.
    """
    try:
        with open('configuration.json', 'r') as f:
            config = json.load(f)
    except Exception as e:
        _log.error(f'Unable to read configuration.json for worker request sweep: {e}')
        return

    client = _get_db_client(config['db_ops_port'])

    pending = client.get_records(table_name='worker_requests',
                                 select_values=['ID', 'worker_name', 'requested_at'],
                                 where_statement='fulfilled_at IS NULL',
                                 order='ASC',
                                 order_by='ID')
    if not pending:
        return

    workers_by_name = {cls.worker_name: cls for cls in WORKERS}
    dispatched_this_sweep = set()
    now = datetime.now().timestamp()

    for record in pending:
        record_id = record[0]
        worker_name = record[1]
        requested_at = record[2]

        cls = workers_by_name.get(worker_name)
        if cls is None:
            # the worker does not exist: nothing can ever satisfy this request
            _log.warning(f'Worker request sweep: unknown worker {worker_name!r}, '
                         f'marking request {record_id} fulfilled.')
            client.update_record(table_name='worker_requests',
                                 record_ID=record_id,
                                 data={'fulfilled_at': now})
            continue

        # already satisfied by a run that finished after this request was made?
        already_ran = client.get_records(
            table_name='workers_status',
            select_values=['exec_timestamp'],
            where_statement=(f"worker_name == '{worker_name}' "
                             f"AND exec_timestamp > {requested_at}"),
            order='DESC',
            limit=1)
        if already_ran:
            client.update_record(table_name='worker_requests',
                                 record_ID=record_id,
                                 data={'fulfilled_at': now})
            continue

        if worker_name in dispatched_this_sweep:
            # a run for this worker is already in flight (or just finished) this sweep
            client.update_record(table_name='worker_requests',
                                 record_ID=record_id,
                                 data={'fulfilled_at': now})
            continue

        if worker_manager.is_busy(worker_name):
            # leave it for the next sweep
            continue

        dispatched_this_sweep.add(worker_name)
        _log.info(f'Worker request sweep: running worker {worker_name!r} '
                  f'(requested at {requested_at})')
        try:
            _detached_execution(cls, force=True)
        except Exception as e:
            # _detached_execution logs its own errors; mark the request fulfilled
            # anyway so waiting routes do not stall forever on a broken worker.
            _log.error(f'Worker request sweep: worker {worker_name!r} raised: {e}')
        client.update_record(table_name='worker_requests',
                             record_ID=record_id,
                             data={'fulfilled_at': now})


def start_workers_relay():
    # the cold start window of workers with a cold_start_delay_s starts now
    global _RELAY_START_TIME
    _RELAY_START_TIME = time.time()

    if DO_NOT_RUN_ANY_WORKER_BOOL:
        return

    # first wait for some time to allow stdin_watcher() to remove a potential leftover exit file
    time.sleep(2)
    load_all_workers()

    # take care of the critical services first (including the db ops service)
    for cls in [_ for _ in WORKERS if _.worker_cycle_time_s == 0]:
        if not worker_manager.is_busy(cls.worker_name):
            t = threading.Thread(target=_detached_execution, args=(cls,))
            t.start()
    time.sleep(2)

    # and now execute the continuous loop of workers
    while True:
        for cls in WORKERS:
            if not worker_manager.is_busy(cls.worker_name):
                t = threading.Thread(target=_detached_execution,args=(cls,))
                t.start()

        # run workers that routes requested as prerequisites (sole owner of
        # worker execution: the detached waitress subprocess only requests + polls)
        _sweep_worker_requests()

        # time to close all open workers and exit the loop
        if os.path.isfile('exit'):
            # first close all non-critical workers
            for cls in [_ for _ in WORKERS if _.worker_cycle_time_s != 0]:
                cls().exit()

            # wait for them to close properly
            while True:
                running_non_critical_workers = [_ for _ in WORKERS if (_.worker_cycle_time_s != 0
                                                                       and worker_manager.is_busy(_.worker_name))]

                if not running_non_critical_workers:
                    break
                else:
                    time.sleep(0.1)

            # and finally close all services (including the db ops service)
            # NOTE: the db ops service is always closed last, so that workers which
            #       are still finishing up their final db writes are not cut off
            services = [_ for _ in WORKERS if _.worker_cycle_time_s == 0]
            other_services = [_ for _ in services if not _.worker_module.endswith('_service_db_ops')]
            for cls in other_services:
                cls().exit()

            # wait (bounded) for the other services to actually finish before closing the db ops service
            deadline = time.time() + 60
            while (time.time() < deadline
                   and any(worker_manager.is_busy(_.worker_name) for _ in other_services)):
                time.sleep(0.1)

            for cls in [_ for _ in services if _.worker_module.endswith('_service_db_ops')]:
                cls().exit()

            break

        time.sleep(0.5)
