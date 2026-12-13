from datetime import timedelta

import pytest
from django.utils import timezone

from apps.durable_tasks.models import DurableTask, DurableTaskAttempt, TaskAttemptState, TaskState
from apps.durable_tasks.services import DurableTaskService


@pytest.mark.django_db
def test_enqueue_is_idempotent_and_rejects_payload_reuse():
    first = DurableTaskService.enqueue("test", {"n": 1}, "test-idem-1")
    second = DurableTaskService.enqueue("test", {"n": 1}, "test-idem-1")
    assert first.pk == second.pk
    with pytest.raises(ValueError):
        DurableTaskService.enqueue("test", {"n": 2}, "test-idem-1")


@pytest.mark.django_db
def test_worker_claim_heartbeat_and_stale_token_cannot_finish():
    task = DurableTaskService.enqueue("test", {}, "test-lease-1")
    claimed = DurableTaskService.claim("worker-a", lease_seconds=1)
    assert claimed.pk == task.pk
    assert claimed.status == TaskState.RUNNING
    assert DurableTaskService.heartbeat(task.pk, claimed.execution_token, 30)
    assert not DurableTaskService.finish(task.pk, "wrong-token", result={"bad": True})
    assert DurableTaskService.finish(task.pk, claimed.execution_token, result={"ok": True})
    task.refresh_from_db()
    assert task.status == TaskState.SUCCESS
    assert task.result == {"ok": True}
    attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert attempt.status == TaskAttemptState.SUCCESS
    assert attempt.result == {"ok": True}
    assert attempt.heartbeat_at is not None
    assert attempt.finished_at is not None


@pytest.mark.django_db
def test_expired_execution_token_cannot_write_before_recovery():
    task = DurableTaskService.enqueue("test", {}, "test-expired-token-before-recovery")
    claimed = DurableTaskService.claim("worker-expiring", lease_seconds=30)
    assert claimed.pk == task.pk
    DurableTask.objects.filter(pk=task.pk).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1),
    )

    assert not DurableTaskService.heartbeat(task.pk, claimed.execution_token, 30)
    assert not DurableTaskService.cancellation_requested(task.pk, claimed.execution_token)
    assert not DurableTaskService.finish(
        task.pk, claimed.execution_token, result={"stale": True},
    )
    task.refresh_from_db()
    assert task.status == TaskState.RUNNING
    assert task.result == {}
    assert DurableTaskService.recover_expired() == 1
    task.refresh_from_db()
    assert task.status == TaskState.RETRY
    assert task.result == {}


@pytest.mark.django_db
def test_cancel_pending_and_request_running_boundary():
    pending = DurableTaskService.enqueue("test", {}, "test-cancel-pending")
    assert DurableTaskService.cancel(pending.pk).status == TaskState.CANCELLED
    running = DurableTaskService.enqueue("test", {}, "test-cancel-running")
    claimed = DurableTaskService.claim("worker-b")
    assert claimed.pk == running.pk
    requested = DurableTaskService.cancel(running.pk)
    assert requested.status == TaskState.RUNNING
    assert requested.cancel_requested
    assert DurableTaskService.cancellation_requested(running.pk, claimed.execution_token)
    assert DurableTaskService.cancel(running.pk).cancel_requested


@pytest.mark.django_db
def test_cancel_after_business_commit_does_not_claim_committed_result_was_rolled_back():
    task = DurableTaskService.enqueue("test", {}, "test-cancel-after-commit")
    claim = DurableTaskService.claim("worker-commit-race")
    assert claim.pk == task.pk

    # The business handler has committed its result; cancellation races the
    # separate durable-task status update.
    DurableTaskService.cancel(task.pk)
    assert DurableTaskService.finish(
        task.pk, claim.execution_token, result={"committed_rows": 3},
    )

    task.refresh_from_db()
    attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert task.status == TaskState.SUCCESS
    assert task.cancel_requested is True
    assert task.result == {"committed_rows": 3}
    assert attempt.status == TaskAttemptState.SUCCESS


@pytest.mark.django_db
def test_cancel_at_safe_boundary_keeps_partial_commit_summary():
    task = DurableTaskService.enqueue("test", {}, "test-cancel-safe-partial")
    claim = DurableTaskService.claim("worker-safe-cancel")
    DurableTaskService.cancel(task.pk)
    assert DurableTaskService.finish(
        task.pk, claim.execution_token,
        result={"committed_rows": 2}, error="Cancelled at safe execution checkpoint",
    )
    task.refresh_from_db()
    attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert task.status == TaskState.CANCELLED
    assert task.result == {"committed_rows": 2}
    assert attempt.status == TaskAttemptState.CANCELLED


@pytest.mark.django_db
def test_worker_safe_cancel_exception_finishes_cancelled_without_api_flag():
    task = DurableTaskService.enqueue("test", {}, "test-worker-cancel-signal")
    claim = DurableTaskService.claim("worker-cancel-signal")
    assert DurableTaskService.finish(
        task.pk, claim.execution_token, result={"committed_rows": 1},
        error="cancelled at import checkpoint", cancelled=True,
    )
    task.refresh_from_db()
    assert task.status == TaskState.CANCELLED
    assert task.cancel_requested is True
    assert task.result == {"committed_rows": 1}


@pytest.mark.django_db
def test_expired_lease_recovers_for_retry_then_fails_at_limit():
    task = DurableTaskService.enqueue("test", {}, "test-recover", max_attempts=2)
    claimed = DurableTaskService.claim("worker-crashed", lease_seconds=1)
    DurableTask.objects.filter(pk=task.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
    assert DurableTaskService.recover_expired() == 1
    task.refresh_from_db()
    assert task.status == TaskState.RETRY
    first_attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert first_attempt.status == TaskAttemptState.EXPIRED
    assert first_attempt.finished_at is not None
    task.next_attempt_at = None
    task.save(update_fields=["next_attempt_at"])
    claimed_again = DurableTaskService.claim("worker-retry")
    assert claimed_again.attempt_count == 2
    DurableTask.objects.filter(pk=task.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
    assert DurableTaskService.recover_expired() == 1
    task.refresh_from_db()
    assert task.status == TaskState.FAILED
    assert DurableTaskAttempt.objects.filter(
        task=task, status=TaskAttemptState.EXPIRED,
    ).count() == 2


@pytest.mark.django_db
def test_admin_cancel_pending_excel_task_updates_import_record(academic_year, admin_user, api_client):
    from apps.common.enums import ImportTaskStatus, UserRole
    from apps.imports.models import ImportTask

    import_task = ImportTask.objects.create(
        academic_year=academic_year, role=UserRole.STUDENT.value,
        status=ImportTaskStatus.PENDING.value, file_name="synthetic.xlsx",
        file_size=1, triggered_by=admin_user,
    )
    durable = DurableTaskService.enqueue(
        "excel_import", {"import_task_id": import_task.pk},
        f"excel-import:{import_task.pk}", requested_by=admin_user,
    )
    api_client.force_authenticate(user=admin_user)

    response = api_client.post(f"/api/v2/tasks/{durable.pk}/cancel/")

    assert response.status_code == 200
    import_task.refresh_from_db()
    assert import_task.status == ImportTaskStatus.CANCELLED.value
    durable.refresh_from_db()
    assert durable.status == TaskState.CANCELLED


@pytest.mark.django_db
def test_manual_retry_is_idempotent_and_links_original():
    task = DurableTaskService.enqueue("test", {}, "test-manual-retry", max_attempts=1)
    claim = DurableTaskService.claim("worker-fail")
    assert claim.pk == task.pk
    assert DurableTaskService.finish(task.pk, claim.execution_token, error="synthetic failure")
    task.refresh_from_db()
    assert task.status == TaskState.FAILED
    failed_attempt = DurableTaskAttempt.objects.get(task=task, attempt_number=1)
    assert failed_attempt.status == TaskAttemptState.FAILED
    assert failed_attempt.error_message == "synthetic failure"

    # Manual retry is an explicit new job envelope linked to its original.
    first_retry = DurableTaskService.retry(task.pk)
    second_retry = DurableTaskService.retry(task.pk)
    assert first_retry.pk == second_retry.pk
    assert first_retry.retry_of_id == task.pk
    assert first_retry.idempotency_key == f"manual-retry:{task.pk}:{task.attempt_count}"


@pytest.mark.django_db
def test_failed_excel_import_exposes_retry_and_admin_can_requeue(academic_year, admin_user, api_client):
    from apps.common.enums import ImportTaskStatus, UserRole
    from apps.imports.models import ImportTask

    import_task = ImportTask.objects.create(
        academic_year=academic_year, role=UserRole.STUDENT.value,
        status=ImportTaskStatus.FAILED.value, file_name="synthetic.xlsx",
        file_size=1, file_path="queued/failed.xlsx", triggered_by=admin_user,
    )
    durable = DurableTask.objects.create(task_type="excel_import",
        idempotency_key=f"excel-import:{import_task.pk}",
        payload={"import_task_id": import_task.pk}, status=TaskState.FAILED,
        attempt_count=3, max_attempts=3)
    api_client.force_authenticate(user=admin_user)

    listed = api_client.get("/api/v2/imports/tasks/")
    assert next(row for row in listed.data["data"]["list"] if row["id"] == import_task.pk)["retry_available"]
    response = api_client.post(f"/api/v2/imports/tasks/{import_task.pk}/retry/")

    assert response.status_code == 202
    retry = DurableTask.objects.get(retry_of=durable)
    assert retry.status == TaskState.PENDING

    task_history = api_client.get(
        f"/api/v2/tasks/?task_type=excel_import&import_task_id={import_task.pk}"
    )
    assert task_history.status_code == 200
    assert {row["id"] for row in task_history.data["data"]} == {durable.pk, retry.pk}


@pytest.mark.django_db
def test_admin_task_history_includes_attempts_without_execution_token(admin_user, api_client):
    task = DurableTaskService.enqueue("test", {}, "task-history-api")
    claimed = DurableTaskService.claim("history-worker", lease_seconds=20)
    assert claimed.pk == task.pk
    DurableTaskService.finish(task.pk, claimed.execution_token, error="synthetic error")
    api_client.force_authenticate(user=admin_user)

    response = api_client.get("/api/v2/tasks/?task_type=test")

    assert response.status_code == 200
    data = next(row for row in response.data["data"] if row["id"] == task.pk)
    assert data["attempt_history"][0]["attempt_number"] == 1
    assert data["attempt_history"][0]["status"] == TaskAttemptState.RETRY
    assert data["attempt_history"][0]["error_message"] == "synthetic error"
    assert "execution_token" not in data
    assert "execution_token" not in data["attempt_history"][0]
