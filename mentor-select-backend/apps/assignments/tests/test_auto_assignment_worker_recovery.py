import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.db import connection
from django.utils import timezone

from apps.assignments.models import Admission, AutoAssignmentLog
from apps.assignments.tasks import run_auto_assignment_task
from apps.assignments.services import AutoAssignmentService
from apps.common.enums import AdmissionSource, AutoAssignmentStatus, SystemStateValue
from apps.durable_tasks.models import DurableTask, DurableTaskAttempt, TaskAttemptState, TaskState
from apps.durable_tasks.services import DurableTaskService
from apps.common.exceptions import BusinessException
from apps.system.models import SystemState
from apps.teachers.models import TeacherQuota


@pytest.mark.django_db
def test_task_wrapper_allows_own_running_batch_and_rejects_other_batch(
    academic_year, admin_user,
):
    task = DurableTask.objects.create(
        task_type="auto_assignment", idempotency_key="resume-own-running-batch",
        payload={"academic_year_id": academic_year.pk}, requested_by=admin_user,
    )
    own_log = AutoAssignmentLog.objects.create(
        academic_year=academic_year, durable_task=task,
        status=AutoAssignmentStatus.RUNNING.value, triggered_by=admin_user,
        started_at=timezone.now(),
    )
    from apps.assignments.services import AutoAssignmentResult
    with patch.object(
        AutoAssignmentService, "run",
        return_value=AutoAssignmentResult(log_id=own_log.pk, assigned_count=1),
    ) as run:
        result = run_auto_assignment_task(
            {"academic_year_id": academic_year.pk, "durable_task_id": task.pk},
            heartbeat=lambda: True, cancelled=lambda: False,
        )
    assert result["log_id"] == own_log.pk
    run.assert_called_once()

    other_task = DurableTask.objects.create(
        task_type="auto_assignment", idempotency_key="other-running-batch",
        payload={"academic_year_id": academic_year.pk}, requested_by=admin_user,
    )
    AutoAssignmentLog.objects.create(
        academic_year=academic_year, durable_task=other_task,
        status=AutoAssignmentStatus.RUNNING.value, triggered_by=admin_user,
        started_at=timezone.now(),
    )
    with pytest.raises(BusinessException, match="已有自动分配批次正在执行"):
        run_auto_assignment_task(
            {"academic_year_id": academic_year.pk, "durable_task_id": task.pk},
            heartbeat=lambda: True, cancelled=lambda: False,
        )


@pytest.mark.django_db(transaction=True)
def test_worker_process_crash_after_assignment_commit_resumes_same_batch(
    student_profile, teacher_profile, academic_year, admin_user, tmp_path,
):
    """Crash after the handler commits an admission but before task.finish()."""
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.AUTO_ASSIGN.value,
        state_changed_at=timezone.now(),
    )
    TeacherQuota.objects.create(
        academic_year=academic_year, teacher=teacher_profile, max_quota=2,
    )
    from apps.teachers.services import TeacherProfileService
    assert TeacherProfileService.is_eligible_for_major(
        teacher_profile.user_id, student_profile.major,
    )
    task = DurableTask.objects.create(
        task_type="auto_assignment",
        idempotency_key=f"worker-crash-auto-assignment:{academic_year.pk}",
        payload={"academic_year_id": academic_year.pk, "triggered_by": admin_user.pk},
        requested_by=admin_user,
        max_attempts=3,
    )

    token_path = tmp_path / "expired-worker-token.txt"
    finish_path = tmp_path / "pre-crash-finish-args.json"
    env = os.environ.copy()
    if env.get("SMSP_ALLOW_ISOLATED_MYSQL_TESTS") == "1":
        env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    else:
        env.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
        if connection.vendor == "sqlite":
            sqlite_test_name = str(connection.settings_dict["NAME"])
            if sqlite_test_name.startswith("file:memorydb_"):
                pytest.skip("Cross-process worker recovery needs a process-shared test database")
            env["DB_NAME"] = sqlite_test_name
    env["VNEXT_TEST_CRASH_TOKEN_FILE"] = str(token_path)
    env["VNEXT_TEST_CRASH_FINISH_FILE"] = str(finish_path)
    crash_script = """
import os
import json
import logging
import django
django.setup()
logging.basicConfig(level=logging.DEBUG, force=True)
logging.getLogger('apps.assignments').setLevel(logging.DEBUG)
from apps.durable_tasks.services import DurableTaskService
from apps.durable_tasks.runner import run_once
from apps.students.models import StudentProfile
from apps.teachers.models import TeacherProfile, TeacherQuota
from apps.teachers.services import TeacherProfileService
from apps.assignments.services import AutoAssignmentService
student = StudentProfile.objects.get(student_number='20240001')
teacher = TeacherProfile.objects.get(teacher_number='T0001')
print('PREFLIGHT', json.dumps({
    'student_major': student.major,
    'teacher_user_id': teacher.user_id,
    'teacher_majors': list(teacher.majors.values_list('normalized_name', flat=True)),
    'eligible': TeacherProfileService.is_eligible_for_major(teacher.user_id, student.major),
    'quotas': list(TeacherQuota.objects.values('academic_year_id', 'teacher_id', 'max_quota')),
}, ensure_ascii=False), flush=True)
original_select_teacher = AutoAssignmentService._select_teacher_with_lock
def trace_select_teacher(year_id, major_name=None):
    selected = original_select_teacher(year_id, major_name)
    print('TEACHER_SELECTION', json.dumps({
        'year_id': year_id, 'major_name': major_name, 'selected': selected,
    }, ensure_ascii=False), flush=True)
    return selected
AutoAssignmentService._select_teacher_with_lock = staticmethod(trace_select_teacher)
def crash_before_finish(task_id, token, result=None, error=None):
    with open(os.environ['VNEXT_TEST_CRASH_TOKEN_FILE'], 'w', encoding='utf-8') as stream:
        stream.write(token)
    with open(os.environ['VNEXT_TEST_CRASH_FINISH_FILE'], 'w', encoding='utf-8') as stream:
        json.dump({'task_id': task_id, 'result': result, 'error': str(error) if error else None}, stream)
    os._exit(87)
DurableTaskService.finish = staticmethod(crash_before_finish)
run_once('crash-after-business-commit', lease_seconds=10)
os._exit(88)
"""
    backend_root = Path(__file__).resolve().parents[3]
    crashed = subprocess.run(
        [sys.executable, "-c", crash_script], cwd=backend_root, env=env,
        text=True, capture_output=True, timeout=90,
    )
    (tmp_path / "worker-child.stdout.log").write_text(crashed.stdout, encoding="utf-8")
    (tmp_path / "worker-child.stderr.log").write_text(crashed.stderr, encoding="utf-8")
    assert crashed.returncode == 87, crashed.stdout + crashed.stderr
    assert token_path.exists()
    finish_args = __import__("json").loads(finish_path.read_text(encoding="utf-8"))
    assert finish_args["error"] is None, (
        f"{finish_args}\nchild stdout:\n{crashed.stdout}\nchild stderr:\n{crashed.stderr}"
    )
    stale_token = token_path.read_text(encoding="utf-8")

    task.refresh_from_db()
    assert task.status == TaskState.RUNNING
    assert Admission.objects.filter(
        academic_year=academic_year, student=student_profile,
        source=AdmissionSource.AUTO_ASSIGNED.value,
    ).count() == 1, (
        f"{finish_args}\nchild stdout:\n{crashed.stdout}\nchild stderr:\n{crashed.stderr}"
    )
    first_log = AutoAssignmentLog.objects.get(academic_year=academic_year)
    assert first_log.status == AutoAssignmentStatus.SUCCESS.value
    assert first_log.durable_task_id == task.pk
    assert SystemState.objects.get(academic_year=academic_year).current_state == SystemStateValue.FINISHED.value

    deadline = time.monotonic() + 20
    while task.lease_expires_at and task.lease_expires_at > timezone.now():
        if time.monotonic() >= deadline:
            pytest.fail("Worker lease did not expire within the test window")
        time.sleep(0.05)

    from apps.durable_tasks.runner import run_once
    assert run_once("lease-recovery-worker", lease_seconds=30) is True

    task.refresh_from_db()
    first_log.refresh_from_db()
    assert task.status == TaskState.SUCCESS
    assert task.attempt_count == 2
    assert task.result["log_id"] == first_log.pk
    assert task.result["assigned_count"] == 1
    assert first_log.status == AutoAssignmentStatus.SUCCESS.value
    assert first_log.assigned_count == 1
    assert AutoAssignmentLog.objects.filter(academic_year=academic_year).count() == 1
    assert Admission.objects.filter(
        academic_year=academic_year, student=student_profile,
        source=AdmissionSource.AUTO_ASSIGNED.value,
    ).count() == 1
    assert DurableTaskAttempt.objects.get(task=task, attempt_number=1).status == TaskAttemptState.EXPIRED
    assert DurableTaskAttempt.objects.get(task=task, attempt_number=2).status == TaskAttemptState.SUCCESS

    assert not DurableTaskService.heartbeat(task.pk, stale_token, lease_seconds=30)
    assert not DurableTaskService.finish(task.pk, stale_token, result={"stale": True})
    task.refresh_from_db()
    assert task.status == TaskState.SUCCESS
    assert task.result.get("stale") is not True


@pytest.mark.django_db
def test_completed_batch_replay_returns_existing_result_after_phase_advance(
    student_profile, teacher_profile, academic_year, admin_user,
):
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.FINISHED.value,
        state_changed_at=timezone.now(),
    )
    task = DurableTask.objects.create(
        task_type="auto_assignment",
        idempotency_key=f"completed-auto-assignment:{academic_year.pk}",
        payload={"academic_year_id": academic_year.pk}, requested_by=admin_user,
    )
    log = AutoAssignmentLog.objects.create(
        academic_year=academic_year, durable_task=task,
        status=AutoAssignmentStatus.SUCCESS.value,
        total_unassigned=1, assigned_count=1, failed_count=0,
        triggered_by=admin_user, started_at=timezone.now(), finished_at=timezone.now(),
    )
    Admission.objects.create(
        academic_year=academic_year, student=student_profile, teacher=teacher_profile,
        source=AdmissionSource.AUTO_ASSIGNED.value, auto_assignment_log=log,
    )
    lock = MagicMock()
    lock.acquire.return_value = True
    with patch("apps.assignments.services.DistributedLock", return_value=lock):
        result = AutoAssignmentService.run(
            academic_year.pk, triggered_by=admin_user.pk,
            durable_task_id=task.pk,
        )
    assert result.log_id == log.pk
    assert result.assigned_count == 1
    assert result.total_unassigned == 1
    assert AutoAssignmentLog.objects.filter(academic_year=academic_year).count() == 1
    assert Admission.objects.filter(academic_year=academic_year, student=student_profile).count() == 1
