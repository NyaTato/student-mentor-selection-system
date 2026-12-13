import os
import signal
import time

from django.core.management.base import BaseCommand
from django.db import OperationalError, close_old_connections

from apps.durable_tasks.runner import run_once


class Command(BaseCommand):
    help = "Run the MySQL-polling durable task worker"

    def add_arguments(self, parser):
        parser.add_argument("--poll-interval", type=float, default=1.0)
        parser.add_argument("--lease-seconds", type=int, default=60)
        parser.add_argument("--worker-id", default=f"worker-{os.getpid()}")

    def handle(self, *args, **options):
        self._stop_requested = False
        previous_handlers = {}

        def request_stop(signum, _frame):
            if not self._stop_requested:
                self._stop_requested = True
                self.stdout.write(
                    self.style.WARNING(
                        f"Received signal {signum}; draining current task and stopping."
                    )
                )

        for signum in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[signum] = signal.signal(signum, request_stop)

        try:
            while not self._stop_requested:
                try:
                    did_work = run_once(options["worker_id"], options["lease_seconds"])
                except OperationalError as exc:
                    # MySQL can choose a worker's expired-lease scan as a
                    # deadlock victim while another worker renews/finishes the
                    # same task. That transaction is rolled back; keep this
                    # worker alive and let the next poll retry the idempotent
                    # database operation. Supervisor remains responsible for
                    # process-level crashes outside this narrow retry case.
                    code = exc.args[0] if exc.args else None
                    if code not in (1205, 1213):
                        raise
                    self.stderr.write(
                        self.style.WARNING(
                            f"Transient MySQL lock conflict (code={code}); retrying worker poll."
                        )
                    )
                    close_old_connections()
                    if not self._stop_requested:
                        time.sleep(min(options["poll_interval"], 0.5))
                    continue
                if not did_work and not self._stop_requested:
                    time.sleep(max(0.1, options["poll_interval"]))
        finally:
            for signum, previous in previous_handlers.items():
                signal.signal(signum, previous)
