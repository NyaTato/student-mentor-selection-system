from __future__ import annotations

import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.durable_tasks.models import (
    DurableTask,
    DurableTaskAttempt,
    TaskAttemptState,
    TaskState,
)


class TaskCancelled(Exception):
    def __init__(self, message="Cancelled at a safe execution checkpoint", result=None):
        super().__init__(message)
        self.result = result or {}


class DurableTaskService:
    @staticmethod
    @transaction.atomic
    def enqueue(task_type, payload, idempotency_key, max_attempts=3, requested_by=None, retry_of=None):
        task, created = DurableTask.objects.get_or_create(
            idempotency_key=idempotency_key,
            defaults={"task_type": task_type, "payload": payload, "max_attempts": max_attempts,
                      "requested_by": requested_by, "retry_of": retry_of},
        )
        if not created and (task.task_type != task_type or task.payload != payload):
            raise ValueError("Idempotency key already belongs to a different task payload")
        return task

    @staticmethod
    @transaction.atomic
    def claim(worker_id, lease_seconds=60):
        now = timezone.now()
        task = DurableTask.objects.select_for_update(skip_locked=True).filter(
            Q(status__in=[TaskState.PENDING, TaskState.RETRY], next_attempt_at__isnull=True)
            | Q(status__in=[TaskState.PENDING, TaskState.RETRY], next_attempt_at__lte=now)
        ).order_by("created_at", "id").first()
        if task is None:
            return None
        token = uuid.uuid4().hex
        task.status = TaskState.RUNNING
        task.attempt_count += 1
        task.worker_id = worker_id
        task.execution_token = token
        task.heartbeat_at = now
        task.lease_expires_at = now + timedelta(seconds=lease_seconds)
        task.started_at = task.started_at or now
        task.next_attempt_at = None
        task.save(update_fields=("status", "attempt_count", "worker_id", "execution_token", "heartbeat_at", "lease_expires_at", "started_at", "next_attempt_at", "updated_at"))
        DurableTaskAttempt.objects.create(
            task=task,
            attempt_number=task.attempt_count,
            worker_id=worker_id,
            status=TaskAttemptState.RUNNING,
            started_at=now,
            heartbeat_at=now,
            lease_expires_at=task.lease_expires_at,
        )
        return task

    @staticmethod
    @transaction.atomic
    def recover_expired():
        now = timezone.now()
        expired = list(DurableTask.objects.select_for_update().filter(
            status=TaskState.RUNNING, lease_expires_at__lte=now,
        ).order_by("id"))
        for task in expired:
            DurableTaskAttempt.objects.filter(
                task_id=task.pk,
                attempt_number=task.attempt_count,
                status=TaskAttemptState.RUNNING,
            ).update(
                status=TaskAttemptState.EXPIRED,
                finished_at=now,
                error_message="Worker lease expired before the attempt finished",
            )
            task.execution_token = ""
            task.worker_id = ""
            task.lease_expires_at = None
            if task.attempt_count >= task.max_attempts:
                task.status = TaskState.FAILED
                task.finished_at = now
                task.error_message = "Worker lease expired; retry limit reached"
            else:
                task.status = TaskState.RETRY
                task.next_attempt_at = now
                task.error_message = "Worker lease expired; task will be retried"
            task.save(update_fields=("status", "execution_token", "worker_id", "lease_expires_at", "finished_at", "next_attempt_at", "error_message", "updated_at"))
        return len(expired)

    @staticmethod
    @transaction.atomic
    def heartbeat(task_id, token, lease_seconds=60):
        now = timezone.now()
        updated = DurableTask.objects.filter(
            pk=task_id, status=TaskState.RUNNING, execution_token=token,
            lease_expires_at__gt=now,
        ).update(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=lease_seconds))
        if updated != 1:
            return False
        task = DurableTask.objects.only("attempt_count").get(pk=task_id)
        DurableTaskAttempt.objects.filter(
            task_id=task_id,
            attempt_number=task.attempt_count,
            status=TaskAttemptState.RUNNING,
        ).update(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=lease_seconds))
        return True

    @staticmethod
    def cancellation_requested(task_id, token):
        return DurableTask.objects.filter(
            pk=task_id, status=TaskState.RUNNING, execution_token=token,
            lease_expires_at__gt=timezone.now(),
            cancel_requested=True,
        ).exists()

    @staticmethod
    @transaction.atomic
    def cancel(task_id):
        task = DurableTask.objects.select_for_update().get(pk=task_id)
        if task.status in (TaskState.SUCCESS, TaskState.FAILED, TaskState.CANCELLED):
            return task
        if task.status in (TaskState.PENDING, TaskState.RETRY):
            task.status = TaskState.CANCELLED
            task.finished_at = timezone.now()
        else:
            task.cancel_requested = True
        task.save(update_fields=("status", "cancel_requested", "finished_at", "updated_at"))
        return task

    @staticmethod
    @transaction.atomic
    def retry(task_id, requested_by=None):
        original = DurableTask.objects.select_for_update().get(pk=task_id)
        if original.status != TaskState.FAILED:
            raise ValueError("Only failed tasks can be manually retried")
        return DurableTaskService.enqueue(
            original.task_type, original.payload,
            f"manual-retry:{original.pk}:{original.attempt_count}",
            max_attempts=original.max_attempts,
            requested_by=requested_by, retry_of=original,
        )

    @staticmethod
    @transaction.atomic
    def finish(task_id, token, result=None, error=None, cancelled=False):
        now = timezone.now()
        task = DurableTask.objects.select_for_update().filter(
            pk=task_id, status=TaskState.RUNNING, execution_token=token,
            lease_expires_at__gt=now,
        ).first()
        if not task:
            return False
        if cancelled:
            task.cancel_requested = True
        task.result = result or {}
        task.error_message = str(error or "")[:4000]
        task.worker_id = ""
        task.execution_token = ""
        task.lease_expires_at = None
        if error:
            if task.attempt_count < task.max_attempts and not task.cancel_requested:
                task.status = TaskState.RETRY
                task.next_attempt_at = now + timedelta(seconds=min(30 * task.attempt_count, 300))
            else:
                task.status = TaskState.CANCELLED if task.cancel_requested else TaskState.FAILED
                task.finished_at = now
        else:
            # A completed handler means its business transaction(s) have already
            # committed. A late cancel request cannot roll those writes back.
            # Keep the terminal state SUCCESS so the task never suggests that
            # committed work was cancelled/undone.
            task.status = TaskState.SUCCESS
            task.finished_at = now
        task.save()
        attempt_status = (
            TaskAttemptState.CANCELLED
            if error and task.cancel_requested
            else TaskAttemptState.RETRY
            if error and task.status == TaskState.RETRY
            else TaskAttemptState.FAILED
            if error
            else TaskAttemptState.SUCCESS
        )
        DurableTaskAttempt.objects.filter(
            task_id=task.pk,
            attempt_number=task.attempt_count,
            status=TaskAttemptState.RUNNING,
        ).update(
            status=attempt_status,
            finished_at=now,
            result=result or {},
            error_message=str(error or "")[:4000],
        )
        return True
