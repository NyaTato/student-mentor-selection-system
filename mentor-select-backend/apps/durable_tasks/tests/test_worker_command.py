import signal
from unittest.mock import patch

from django.db import OperationalError

from apps.durable_tasks.management.commands.run_durable_worker import Command


def test_worker_sigterm_finishes_current_iteration_without_claiming_again():
    handlers = {}
    calls = []

    def register(signum, handler):
        previous = handlers.get(signum, signal.SIG_DFL)
        handlers[signum] = handler
        return previous

    def run_once(worker_id, lease_seconds):
        calls.append((worker_id, lease_seconds))
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        return True

    command = Command()
    with (
        patch("apps.durable_tasks.management.commands.run_durable_worker.signal.signal", side_effect=register),
        patch("apps.durable_tasks.management.commands.run_durable_worker.run_once", side_effect=run_once),
    ):
        command.handle(poll_interval=0.1, lease_seconds=60, worker_id="test-worker")

    assert calls == [("test-worker", 60)]


def test_worker_retries_mysql_deadlock_without_exiting_process():
    handlers = {}
    calls = []

    def register(signum, handler):
        previous = handlers.get(signum, signal.SIG_DFL)
        handlers[signum] = handler
        return previous

    def run_once(worker_id, lease_seconds):
        calls.append((worker_id, lease_seconds))
        if len(calls) == 1:
            raise OperationalError(1213, "deadlock victim")
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        return False

    command = Command()
    with (
        patch("apps.durable_tasks.management.commands.run_durable_worker.signal.signal", side_effect=register),
        patch("apps.durable_tasks.management.commands.run_durable_worker.run_once", side_effect=run_once),
        patch("apps.durable_tasks.management.commands.run_durable_worker.close_old_connections") as close,
        patch("apps.durable_tasks.management.commands.run_durable_worker.time.sleep") as sleep,
    ):
        command.handle(poll_interval=0.1, lease_seconds=15, worker_id="test-worker")

    assert calls == [("test-worker", 15), ("test-worker", 15)]
    close.assert_called_once_with()
    sleep.assert_called_once_with(0.1)
