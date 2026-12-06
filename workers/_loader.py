import importlib
import pkgutil
from pathlib import Path

WORKERS = []
_WORKERS_LOADED = False

def register_worker(_cls=None,
                    *,
                    worker_cycle_time_s,
                    worker_name,
                    worker_timeout_s=None,
                    worker_prerequisites=None,
                    cold_start_delay_s=0):
    """
    Decorator to register a worker class.

    :param worker_cycle_time_s: cycle time of the worker (0 for services)
    :param worker_name: name of the worker
    :param worker_timeout_s: optional timeout (seconds) of a worker process
    :param worker_prerequisites: optional list of prerequisite modules
        run (one-shot, synchronously) before this worker is launched
    :param cold_start_delay_s: optional delay (seconds, 0 by default) that
        postpones the first start of the worker until this many seconds
        have passed since the relay started
    """
    def decorator(cls):

        # opt-out support
        # may not be needed in some cases
        if getattr(cls, "_disable_worker_registration", False):
            return cls

        # attach metadata
        cls.worker_cycle_time_s = worker_cycle_time_s
        cls.worker_name = worker_name
        cls.worker_module = cls.__module__
        cls.worker_timeout_s = worker_timeout_s

        # attach the cold start delay (0 by default: the first start of
        # the worker is not delayed). The relay reads this attribute to
        # postpone the first start of the worker until
        # cold_start_delay_s seconds have passed since the relay started.
        cls.worker_cold_start_delay_s = cold_start_delay_s

        # attach worker prerequisites (one-shot preparation helpers that
        # run immediately before this worker is launched)
        if worker_prerequisites:
            cls._worker_prerequisites = list(worker_prerequisites)

        # register
        WORKERS.append(cls)
        return cls

    # if no args were passed, _cls is the class itself
    if _cls is None:
        return decorator
    else:
        return decorator(_cls)


def register_worker_prerequisite(workers):
    """
    Decorator to tag a worker with one or more prerequisite modules that
    are run (one-shot, synchronously) immediately before the worker is
    launched.  Prerequisites are NOT registered in WORKERS and never run
    on their own.

    Usage ::

        @register_worker(worker_cycle_time_s=0,
                         worker_name=os.path.basename(__file__).replace('.py', ''))
        @register_worker_prerequisite(['_template_prerequsite_whitef'])
        class Worker(WorkerBootstrap):
            ...
    """
    def decorator(cls):
        # Attach the list to the class object itself
        cls._worker_prerequisites = list(workers) if workers else []
        return cls
    return decorator


def load_all_workers():
    """
    Dynamically import every .py in this package and all subpackages recursively.
    @register_worker decorators run and populate WORKERS.

    The scan is idempotent per process: several route modules may call this
    function at import time, and only the first call should scan the package.
    """
    global _WORKERS_LOADED
    if _WORKERS_LOADED:
        return
    _WORKERS_LOADED = True

    package_name = __name__.rsplit(".", 1)[0]  # root package
    package_path = Path(__file__).parent

    def import_recursive(current_path, current_package):
        for _, name, is_pkg in pkgutil.iter_modules([str(current_path)]):
            full_name = f"{current_package}.{name}"

            if is_pkg:
                # Recursively import subpackage
                subpackage_path = current_path / name
                import_recursive(subpackage_path, full_name)
            else:
                # Import module
                try:
                    importlib.import_module(full_name)
                    if not name.startswith("_"):
                        print(f"✓ Scanned file for workers: {full_name}")
                except Exception as e:
                    if not name.startswith("_"):
                        print(f"✗ Failed to scan file for workers {full_name}: {e}")

    import_recursive(package_path, package_name)