from django.db import models


class TaskState(models.TextChoices):
    PENDING = "PENDING", "待执行"
    RUNNING = "RUNNING", "执行中"
    RETRY = "RETRY", "等待重试"
    SUCCESS = "SUCCESS", "成功"
    FAILED = "FAILED", "失败"
    CANCELLED = "CANCELLED", "已取消"


class TaskAttemptState(models.TextChoices):
    RUNNING = "RUNNING", "执行中"
    SUCCESS = "SUCCESS", "成功"
    RETRY = "RETRY", "等待重试"
    FAILED = "FAILED", "失败"
    CANCELLED = "CANCELLED", "已取消"
    EXPIRED = "EXPIRED", "租约过期"


class DurableTask(models.Model):
    """Durable job envelope; domain records remain the source of business truth."""

    task_type = models.CharField(max_length=80)
    status = models.CharField(max_length=16, choices=TaskState.choices, default=TaskState.PENDING)
    idempotency_key = models.CharField(max_length=160, unique=True)
    payload = models.JSONField(default=dict)
    result = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=3)
    worker_id = models.CharField(max_length=128, blank=True)
    execution_token = models.CharField(max_length=64, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    cancel_requested = models.BooleanField(default=False)
    requested_by = models.ForeignKey("users.User", null=True, blank=True, on_delete=models.PROTECT, related_name="durable_tasks")
    retry_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="retries")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "durable_task"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["status", "next_attempt_at", "created_at"], name="idx_task_queue"),
            models.Index(fields=["status", "lease_expires_at"], name="idx_task_lease"),
        ]


class DurableTaskAttempt(models.Model):
    """Append-only execution attempt history for one durable task."""

    task = models.ForeignKey(
        DurableTask,
        on_delete=models.PROTECT,
        related_name="attempts",
    )
    attempt_number = models.PositiveSmallIntegerField()
    worker_id = models.CharField(max_length=128)
    status = models.CharField(
        max_length=16,
        choices=TaskAttemptState.choices,
        default=TaskAttemptState.RUNNING,
    )
    started_at = models.DateTimeField()
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "durable_task_attempt"
        ordering = ["attempt_number", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["task", "attempt_number"],
                name="uk_task_attempt_number",
            ),
        ]
        indexes = [
            models.Index(fields=["task", "status"], name="idx_attempt_task_status"),
        ]
