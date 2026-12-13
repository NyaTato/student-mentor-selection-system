"""MySQL integration checks requiring genuinely independent worker processes."""

import os
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from apps.durable_tasks.models import DurableTask, DurableTaskAttempt, TaskAttemptState, TaskState
from apps.durable_tasks.services import DurableTaskService


@pytest.mark.django_db(transaction=True)
def test_two_independent_worker_processes_claim_one_task_once():
    task = DurableTaskService.enqueue(
        "process_claim_probe", {"synthetic": True}, "mysql-two-process-claim-once",
    )
    child = r'''import os, sys, time
from pathlib import Path
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test_mysql")
import django
django.setup()
from apps.durable_tasks.services import DurableTaskService
worker_id, task_id, gate = sys.argv[1], int(sys.argv[2]), Path(sys.argv[3])
deadline = time.monotonic() + 20
while not gate.exists() and time.monotonic() < deadline:
    time.sleep(0.005)
if not gate.exists():
    raise SystemExit("barrier timeout")
claimed = DurableTaskService.claim(worker_id, lease_seconds=30)
if claimed is None:
    print("EMPTY", flush=True)
elif claimed.pk != task_id:
    raise SystemExit("claimed unexpected task")
else:
    if not DurableTaskService.finish(claimed.pk, claimed.execution_token, result={"worker": worker_id}):
        raise SystemExit("claim token could not finish")
    print("CLAIMED", flush=True)
'''
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    with tempfile.TemporaryDirectory(prefix="durable-worker-race-") as temp_dir:
        gate = Path(temp_dir) / "start"
        children = [
            subprocess.Popen(
                [sys.executable, "-c", child, worker_id, str(task.pk), str(gate)],
                cwd=Path(__file__).resolve().parents[3], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            for worker_id in ("mysql-worker-a", "mysql-worker-b")
        ]
        gate.touch()
        outputs = [proc.communicate(timeout=45)[0] for proc in children]
        return_codes = [proc.returncode for proc in children]

    assert return_codes == [0, 0], outputs
    assert sum("CLAIMED" in output for output in outputs) == 1, outputs
    assert sum("EMPTY" in output for output in outputs) == 1, outputs
    task.refresh_from_db()
    assert task.status == TaskState.SUCCESS
    assert task.attempt_count == 1
    assert task.result.get("worker") in {"mysql-worker-a", "mysql-worker-b"}
    assert DurableTaskAttempt.objects.filter(task=task).count() == 1
    print(json.dumps({
        "independent_workers": ["mysql-worker-a", "mysql-worker-b"],
        "claims": sorted(output.strip() for output in outputs),
        "attempt_count": task.attempt_count,
        "terminal_status": task.status,
    }, sort_keys=True))


@pytest.mark.django_db(transaction=True)
def test_running_worker_process_stops_at_cancel_checkpoint_without_business_write():
    from apps.assignments.models import Admission
    from apps.durable_tasks.models import TaskAttemptState

    task = DurableTaskService.enqueue(
        "cancel_checkpoint_probe", {"synthetic": True}, "mysql-cancel-checkpoint-safe",
    )
    admissions_before = Admission.objects.count()
    child = r'''import os, sys, time
from pathlib import Path
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test_mysql")
import django
django.setup()
from apps.durable_tasks.services import DurableTaskService
worker_id, task_id, claimed_file = sys.argv[1], int(sys.argv[2]), Path(sys.argv[3])
task = DurableTaskService.claim(worker_id, lease_seconds=30)
if task is None or task.pk != task_id:
    raise SystemExit("claim failed")
claimed_file.touch()
deadline = time.monotonic() + 20
while time.monotonic() < deadline:
    if not DurableTaskService.heartbeat(task.pk, task.execution_token, lease_seconds=30):
        raise SystemExit("lease lost")
    if DurableTaskService.cancellation_requested(task.pk, task.execution_token):
        if not DurableTaskService.finish(task.pk, task.execution_token, error="cancelled at safe checkpoint"):
            raise SystemExit("finish rejected")
        print("CANCELLED_AT_SAFE_CHECKPOINT", flush=True)
        break
    time.sleep(0.05)
else:
    raise SystemExit("cancellation not observed")
'''
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    with tempfile.TemporaryDirectory(prefix="durable-worker-cancel-") as temp_dir:
        claimed_file = Path(temp_dir) / "claimed"
        process = subprocess.Popen(
            [sys.executable, "-c", child, "mysql-cancel-worker", str(task.pk), str(claimed_file)],
            cwd=Path(__file__).resolve().parents[3], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        deadline = time.monotonic() + 30
        while not claimed_file.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                break
            time.sleep(0.05)
        assert claimed_file.exists(), process.communicate(timeout=5)[0]
        DurableTaskService.cancel(task.pk)
        output = process.communicate(timeout=30)[0]
        return_code = process.returncode

    assert return_code == 0, output
    assert "CANCELLED_AT_SAFE_CHECKPOINT" in output
    task.refresh_from_db()
    assert task.status == TaskState.CANCELLED
    assert task.result == {}
    attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert attempt.status == TaskAttemptState.CANCELLED
    assert attempt.finished_at is not None
    assert Admission.objects.count() == admissions_before
    print(json.dumps({
        "worker_process": "mysql-cancel-worker",
        "cancel_observed": True,
        "task_status": task.status,
        "attempt_status": attempt.status,
        "admission_delta": 0,
    }, sort_keys=True))

@pytest.mark.django_db(transaction=True)
def test_two_independent_worker_processes_run_distinct_tasks_concurrently():
    tasks = [
        DurableTaskService.enqueue(
            "process_parallel_probe", {"slot": index}, f"mysql-two-process-distinct-{index}",
        )
        for index in (1, 2)
    ]
    child = r'''import json, os, sys, time
from pathlib import Path
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test_mysql")
import django
django.setup()
from apps.durable_tasks.services import DurableTaskService
from apps.durable_tasks.models import DurableTask, TaskState
worker_id, allowed_ids, rendezvous = sys.argv[1], set(map(int, sys.argv[2].split(","))), Path(sys.argv[3])
visible = list(DurableTask.objects.filter(status__in=[TaskState.PENDING, TaskState.RETRY]).values_list("pk", "status", "next_attempt_at"))
print(json.dumps({"worker": worker_id, "visible": visible}), flush=True)
claim_deadline = time.monotonic() + 15
task = None
while task is None and time.monotonic() < claim_deadline:
    task = DurableTaskService.claim(worker_id, lease_seconds=30)
    if task is None:
        time.sleep(0.05)
if task is None or task.pk not in allowed_ids:
    raise SystemExit(f"no expected task claimed; got={task.pk if task else None}; allowed={sorted(allowed_ids)}")
claim_file = rendezvous / worker_id
claim_file.write_text(json.dumps({"task_id": task.pk, "token": task.execution_token}), encoding="utf-8")
deadline = time.monotonic() + 20
while not (rendezvous / "release").exists() and time.monotonic() < deadline:
    if not DurableTaskService.heartbeat(task.pk, task.execution_token, lease_seconds=30):
        raise SystemExit("lease lost while both workers were active")
    time.sleep(0.05)
if not (rendezvous / "release").exists():
    raise SystemExit("rendezvous timeout")
if not DurableTaskService.finish(task.pk, task.execution_token, result={"worker": worker_id}):
    raise SystemExit("finish rejected")
print(json.dumps({"worker": worker_id, "task_id": task.pk}), flush=True)
'''
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    allowed_ids = ",".join(str(task.pk) for task in tasks)
    with tempfile.TemporaryDirectory(prefix="durable-worker-distinct-") as temp_dir:
        rendezvous = Path(temp_dir)
        workers = ("mysql-distinct-worker-a", "mysql-distinct-worker-b")
        children = [
            subprocess.Popen(
                [sys.executable, "-c", child, worker_id, allowed_ids, str(rendezvous)],
                cwd=Path(__file__).resolve().parents[3], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            for worker_id in workers
        ]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not all((rendezvous / worker).exists() for worker in workers):
            if any(process.poll() is not None for process in children):
                break
            time.sleep(0.05)
        if all((rendezvous / worker).exists() for worker in workers):
            claims = [json.loads((rendezvous / worker).read_text(encoding="utf-8")) for worker in workers]
            (rendezvous / "release").touch()
        else:
            claims = []
            (rendezvous / "release").touch()
        outputs = [process.communicate(timeout=35)[0] for process in children]
        return_codes = [process.returncode for process in children]

    assert return_codes == [0, 0], outputs
    assert len(claims) == 2, outputs
    assert len({claim["task_id"] for claim in claims}) == 2, claims
    for task in tasks:
        task.refresh_from_db()
        assert task.status == TaskState.SUCCESS
        assert task.attempt_count == 1
        assert DurableTaskAttempt.objects.filter(task=task).count() == 1
    print(json.dumps({
        "distinct_tasks": sorted(claim["task_id"] for claim in claims),
        "workers": list(workers),
        "each_task_attempts": [task.attempt_count for task in tasks],
        "terminal_statuses": [task.status for task in tasks],
    }, sort_keys=True))



@pytest.mark.django_db(transaction=True)
def test_running_cancel_after_committed_admission_finishes_success_without_duplicate_rows(
    student_profile, teacher_profile, academic_year, admin_user,
):
    """A late cancel cannot describe committed admission rows as rolled back."""
    from apps.assignments.models import Admission, AutoAssignmentLog
    from apps.common.enums import AdmissionSource, AutoAssignmentStatus

    task = DurableTaskService.enqueue(
        "post_commit_cancel_probe", {"synthetic": True},
        f"mysql-post-commit-cancel:{academic_year.pk}", requested_by=admin_user,
    )
    admission_count = Admission.objects.filter(academic_year=academic_year).count()
    batch_count = AutoAssignmentLog.objects.filter(academic_year=academic_year).count()
    child = r'''import os, sys, time
from pathlib import Path
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test_mysql")
import django
django.setup()
from django.db import transaction
from django.utils import timezone
from apps.assignments.models import Admission, AutoAssignmentLog
from apps.common.enums import AdmissionSource, AutoAssignmentStatus
from apps.durable_tasks.services import DurableTaskService
worker_id, task_id, year_id, student_id, teacher_id, admin_id, rendezvous = sys.argv[1:]
task_id, year_id, student_id, teacher_id, admin_id = map(int, (task_id, year_id, student_id, teacher_id, admin_id))
gate = Path(rendezvous)
task = DurableTaskService.claim(worker_id, lease_seconds=40)
if task is None or task.pk != task_id:
    raise SystemExit("worker did not claim expected task")
with transaction.atomic():
    log = AutoAssignmentLog.objects.create(
        academic_year_id=year_id, durable_task_id=task_id,
        status=AutoAssignmentStatus.SUCCESS.value, total_unassigned=1,
        assigned_count=1, failed_count=0, triggered_by_id=admin_id,
        started_at=timezone.now(), finished_at=timezone.now(),
    )
    Admission.objects.create(
        academic_year_id=year_id, student_id=student_id,
        teacher_id=teacher_id, source=AdmissionSource.AUTO_ASSIGNED.value,
        auto_assignment_log_id=log.pk,
    )
gate.with_suffix(".committed").touch()
deadline = time.monotonic() + 25
while not gate.with_suffix(".release").exists() and time.monotonic() < deadline:
    if not DurableTaskService.heartbeat(task_id, task.execution_token, lease_seconds=40):
        raise SystemExit("lease lost after business commit")
    time.sleep(0.03)
if not gate.with_suffix(".release").exists():
    raise SystemExit("parent did not release worker")
if not DurableTaskService.finish(task_id, task.execution_token, result={"log_id": log.pk, "admission_count": 1}):
    raise SystemExit("finish rejected after business commit")
print("BUSINESS_COMMITTED_THEN_FINISHED", flush=True)
'''
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    with tempfile.TemporaryDirectory(prefix="durable-worker-post-commit-cancel-") as temp_dir:
        rendezvous = Path(temp_dir) / "rendezvous"
        args = [
            sys.executable, "-c", child, "mysql-post-commit-worker", str(task.pk),
            str(academic_year.pk), str(student_profile.pk), str(teacher_profile.pk),
            str(admin_user.pk), str(rendezvous),
        ]
        process = subprocess.Popen(
            args, cwd=Path(__file__).resolve().parents[3], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        committed = rendezvous.with_suffix(".committed")
        deadline = time.monotonic() + 30
        while not committed.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                break
            time.sleep(0.05)
        assert committed.exists(), process.communicate(timeout=5)[0]
        assert Admission.objects.filter(academic_year=academic_year).count() == admission_count + 1
        assert AutoAssignmentLog.objects.filter(academic_year=academic_year).count() == batch_count + 1
        DurableTaskService.cancel(task.pk)
        DurableTaskService.cancel(task.pk)
        rendezvous.with_suffix(".release").touch()
        output = process.communicate(timeout=30)[0]
        return_code = process.returncode

    assert return_code == 0, output
    assert "BUSINESS_COMMITTED_THEN_FINISHED" in output
    task.refresh_from_db()
    attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert task.status == TaskState.SUCCESS
    assert task.cancel_requested is True
    assert task.result["admission_count"] == 1
    assert attempt.status == TaskAttemptState.SUCCESS
    assert Admission.objects.filter(academic_year=academic_year).count() == admission_count + 1
    assert AutoAssignmentLog.objects.filter(academic_year=academic_year).count() == batch_count + 1
    assert DurableTaskService.cancel(task.pk).status == TaskState.SUCCESS
    print(json.dumps({
        "worker_process": "mysql-post-commit-worker",
        "cancel_requested_after_business_commit": True,
        "repeated_cancel_idempotent": True,
        "task_status": task.status,
        "attempt_status": attempt.status,
        "admission_delta": 1,
        "batch_delta": 1,
    }, sort_keys=True))


@pytest.mark.django_db(transaction=True)
def test_mysql_worker_failure_and_manual_retry_create_one_attempt_per_execution(tmp_path):
    """An isolated Worker failure can be retried once without duplicating task history."""
    task = DurableTaskService.enqueue(
        "synthetic.unsupported.retry_probe", {"synthetic": True},
        "mysql-worker-failure-manual-retry", max_attempts=1,
    )
    child = r'''import json, os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test_mysql")
import django
django.setup()
from apps.durable_tasks.runner import run_once
worked = run_once(sys.argv[1], lease_seconds=30)
print(json.dumps({"worker": sys.argv[1], "worked": worked}), flush=True)
'''
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"

    def execute_worker(worker_id, log_name):
        result = subprocess.run(
            [sys.executable, "-c", child, worker_id],
            cwd=Path(__file__).resolve().parents[3], env=env,
            capture_output=True, text=True, timeout=60,
        )
        (tmp_path / log_name).write_text(result.stdout + result.stderr, encoding="utf-8")
        assert result.returncode == 0, result.stdout + result.stderr
        assert '"worked": true' in result.stdout.lower()
        return result.stdout.strip()

    first_output = execute_worker("mysql-failure-worker-first", "failure-first-worker.log")
    task.refresh_from_db()
    assert task.status == TaskState.FAILED
    first_attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert first_attempt.status == TaskAttemptState.FAILED
    assert "Unknown task type" in first_attempt.error_message

    retry = DurableTaskService.retry(task.pk)
    retry_again = DurableTaskService.retry(task.pk)
    assert retry.pk == retry_again.pk
    assert retry.retry_of_id == task.pk
    assert DurableTask.objects.filter(retry_of=task).count() == 1

    retry_output = execute_worker("mysql-failure-worker-retry", "failure-retry-worker.log")
    retry.refresh_from_db()
    assert retry.status == TaskState.FAILED
    retry_attempt = DurableTaskAttempt.objects.get(task=retry, attempt_number=1)
    assert retry_attempt.status == TaskAttemptState.FAILED
    assert "Unknown task type" in retry_attempt.error_message
    assert task.attempt_count == 1
    assert retry.attempt_count == 1
    assert DurableTaskAttempt.objects.filter(task__in=(task, retry)).count() == 2
    print(json.dumps({
        "worker_runs": [first_output, retry_output],
        "original_status": task.status,
        "retry_status": retry.status,
        "attempts": [task.attempt_count, retry.attempt_count],
        "retry_children": DurableTask.objects.filter(retry_of=task).count(),
    }, sort_keys=True))
