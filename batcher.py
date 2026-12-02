"""Background worker for Everything3 requests that must never block the caller.

The Everything IPC server serializes all searches (~8 ms per real pattern, so
roughly 125/s regardless of how many pipe connections are used). Running the
requests in this worker keeps the foreground thread free while the batches are
processed sequentially on a dedicated connection.

Usage:

    batcher = CountBatcher()                      # starts worker + own pipe
    batch = batcher.count(["*.txt", "*.log"])     # returns immediately
    # ... foreground keeps working ...
    batch.status()          # {"pending": ..., "done": ..., "failed": ...}
    batch.result("*.txt")   # -> 9078 (None while still pending)
    batch.wait()            # block until all keys are done
    batcher.close()

A batch can also run any task(client, key) -> result via submit(); intended for
quick requests such as counts, not for transferring full result lists.
"""

import queue
import threading
import time

from .api import Everything3Pipe


class Batch:
    """Tracks the status and results of a group of submitted keys."""

    __slots__ = (
        "_done",
        "_durations",
        "_errors",
        "_keys",
        "_lock",
        "_results",
        "_submitted_at",
    )

    def __init__(self, keys):
        now = time.perf_counter()
        self._keys = list(keys)
        self._submitted_at = {key: now for key in keys}
        self._results = {}
        self._durations = {}
        self._errors = {}
        self._lock = threading.Lock()
        self._done = threading.Event()

    # -- worker callbacks ---------------------------------------------------

    def _set_result(self, key, result, duration):
        with self._lock:
            self._results[key] = (result, time.perf_counter() - self._submitted_at[key])
            self._durations[key] = duration
            if len(self._results) + len(self._errors) >= len(self._keys):
                self._done.set()

    def _set_error(self, key, error):
        with self._lock:
            self._errors[key] = error
            if len(self._results) + len(self._errors) >= len(self._keys):
                self._done.set()

    # -- polling ------------------------------------------------------------

    @property
    def done(self):
        """True once every key either produced a result or failed."""
        return self._done.is_set()

    def status(self):
        """Return {"pending": n, "done": n, "failed": n}."""
        with self._lock:
            done = len(self._results)
            failed = len(self._errors)
            return {
                "pending": len(self._keys) - done - failed,
                "done": done,
                "failed": failed,
            }

    def result(self, key, default=None):
        """Return the result for *key*, or *default* while it is still pending.

        Note: a finished task that returned None is indistinguishable from a
        pending one via this method; use elapsed()/status() to disambiguate.
        """
        entry = self._results.get(key)
        return entry[0] if entry is not None else default

    def elapsed(self, key):
        """Seconds from submission until *key* completed, or None if pending.

        Includes the wait behind other requests the server is still processing.
        For the pure processing time of the request itself use duration().
        """
        entry = self._results.get(key)
        return entry[1] if entry is not None else None

    def duration(self, key):
        """Seconds the worker actually spent running *key*'s request, or None.

        This excludes the time the request waited behind earlier ones, so it is
        the time the server took to answer the single request.
        """
        return self._durations.get(key)

    def error(self, key):
        """The exception raised for *key*, or None."""
        return self._errors.get(key)

    def results(self):
        """Snapshot of all completed results as {key: value}."""
        with self._lock:
            return {key: entry[0] for key, entry in self._results.items()}

    def wait(self, timeout=None):
        """Block until the batch completes (or *timeout* seconds elapse)."""
        self._done.wait(timeout)
        return self


class _Task:
    __slots__ = ("batch", "func", "key")

    def __init__(self, key, func, batch):
        self.key = key
        self.func = func
        self.batch = batch


class CountBatcher:
    """Processes Everything3 requests on a background thread with its own pipe.

    The worker connects lazily on the first processed task. The calling thread
    never touches the pipe and therefore never blocks on the server.
    """

    def __init__(self, instance_name=None):
        self._instance_name = instance_name
        self._queue = queue.Queue()
        self._closed = False
        self._fatal_error = None
        self._thread = threading.Thread(
            target=self._worker, name="everything3-batcher", daemon=True
        )
        self._thread.start()

    # -- submission ---------------------------------------------------------

    def count(self, patterns):
        """Submit *patterns* for count_results; returns a Batch immediately."""
        return self.submit(
            patterns, task=lambda client, pattern: client.count_results(pattern)
        )

    def submit(self, keys, task=None):
        """Submit *keys*; each is processed by ``task(client, key) -> result``.

        The default task counts the results. Returns a Batch whose result()/
        status()/wait() can be polled from the foreground without blocking it.
        """
        if task is None:
            task = lambda client, key: client.count_results(key)
        if self._closed:
            raise errors_from(self._fatal_error, "CountBatcher is closed")
        if self._fatal_error is not None:
            raise errors_from(self._fatal_error, "CountBatcher worker failed")
        batch = Batch(keys)
        for key in keys:
            self._queue.put(_Task(key, task, batch))
        return batch

    # -- worker -------------------------------------------------------------

    def _worker(self):
        client = None
        try:
            client = Everything3Pipe(self._instance_name).connect()
        except Exception as e:
            self._fatal_error = e
            # Fail every task already queued so their batches complete.
            while True:
                try:
                    task = self._queue.get_nowait()
                except queue.Empty:
                    return
                task.batch._set_error(task.key, e)
            return
        try:
            while True:
                task = self._queue.get()
                if task is None:
                    return
                try:
                    t0 = time.perf_counter()
                    result = task.func(client, task.key)
                except Exception as e:
                    task.batch._set_error(task.key, e)
                else:
                    task.batch._set_result(task.key, result, time.perf_counter() - t0)
        finally:
            client.close()

    # -- lifecycle ----------------------------------------------------------

    def close(self):
        """Stop the worker thread and close its pipe connection."""
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        self._thread.join(timeout=10)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def errors_from(exc, message):
    from .errors import Everything3Error

    if isinstance(exc, Everything3Error):
        return exc
    return Everything3Error(-1, f"{message}: {exc}")
