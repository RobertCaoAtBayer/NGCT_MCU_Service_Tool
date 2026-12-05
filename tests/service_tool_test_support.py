import gc
import queue
import time
import tkinter as tk
from contextlib import contextmanager
from unittest.mock import patch

from service_tool.usb_handshake import UsbHandshakeJournal


def provision_recovered_test_journal(path):
    """Model an operator-attested baseline and a previously verified handshake."""
    journal = UsbHandshakeJournal(path)
    with journal.locked():
        token, _ = journal.pending()
        if token is not None:
            marker = journal.begin("TEST", token)
            journal.complete(marker)


def modal_guard():
    return patch("tkinter.messagebox._show", side_effect=AssertionError("Unexpected modal dialog"))


def collect_tk_objects():
    gc.collect()


def clear_tk_traces(root):
    for variable in gc.get_objects():
        if isinstance(variable, tk.Variable) and getattr(variable, "_tk", None) is root.tk:
            commands = variable._tclCommands or ()
            for mode, callback in variable.trace_info():
                command = root.tk.splitlist(callback)[0]
                if command in commands:
                    variable.trace_remove(mode, command)


def join_worker(worker, timeout=30):
    thread = worker._thread
    if thread is not None:
        thread.join(timeout=timeout)
        if thread.is_alive():
            raise AssertionError(f"Worker did not stop within {timeout}s; test files were retained")


def stop_workers(workers):
    for worker in workers:
        if worker.connected:
            worker.request_disconnect()
    for worker in workers:
        join_worker(worker)


@contextmanager
def worker_scope(worker):
    try:
        yield
    finally:
        stop_workers((worker,))


def require_workers_stopped(workers):
    if any(worker.connected for worker in workers):
        raise AssertionError("Worker is still running; refusing to remove its test files")


def wait_worker_event(worker, event_type, *, session=None, timeout=30):
    deadline = time.monotonic() + timeout
    seen = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"Timed out waiting for {event_type}; observed: {seen!r}")
        try:
            event = worker.ui_queue.get(timeout=min(remaining, 0.1))
        except queue.Empty:
            if not worker.connected:
                raise AssertionError(f"Worker stopped before {event_type}; observed: {seen!r}")
            continue
        seen.append(event)
        if event[0] == event_type and (session is None or event[1] == session):
            return event
