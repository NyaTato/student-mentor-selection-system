"""
申请管理 Models
依据 DATABASE.md 第三部分字段设计
"""
from django.db import models

from apps.common.enums import ApplicationRound, ApplicationStatus
from apps.common.models import TimeStampedModel


class Application(TimeStampedModel):
    """学生申请历史；取消和拒绝均保留为终态记录。"""

    academic_year = models.ForeignKey(
        "academic_year.AcademicYear",
        on_delete=models.PROTECT,
        db_column="academic_year_id",
        related_name="applications",
        verbose_name="所属学年",
    )
    student = models.ForeignKey(
        "students.StudentProfile",
        on_delete=models.PROTECT,
        db_column="student_id",
        related_name="applications",
        verbose_name="申请学生",
    )
    teacher = models.ForeignKey(
        "teachers.TeacherProfile",
        on_delete=models.PROTECT,
        db_column="teacher_id",
        related_name="applications",
        verbose_name="申请导师",
    )
    round = models.PositiveSmallIntegerField("轮次", choices=ApplicationRound.choices)
    status = models.PositiveSmallIntegerField(
        "状态",
        choices=ApplicationStatus.choices,
        default=ApplicationStatus.PENDING,
    )
    auto_approved = models.BooleanField("系统自动录取", default=False)
    version = models.PositiveIntegerField("乐观锁版本", default=1)
    active_slot = models.GeneratedField(
        expression=models.Case(
            models.When(
                status__in=(ApplicationStatus.PENDING.value, ApplicationStatus.APPROVED.value),
                then=models.Value(1),
            ),
            default=models.Value(None),
            output_field=models.IntegerField(null=True),
        ),
        output_field=models.IntegerField(null=True),
        db_persist=True,
    )

    class Meta:
        db_table = "application"
        verbose_name = "申请"
        verbose_name_plural = verbose_name
        ordering = ["-id"]
        indexes = [
            models.Index(
                fields=["academic_year", "teacher", "round", "status"],
                name="idx_year_teacher_round_status",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["academic_year", "student", "round", "active_slot"],
                name="uk_year_student_round_active",
            ),
        ]

    def __str__(self):
        return f"student {self.student_id} -> teacher {self.teacher_id} round {self.round}"


class ApplicationReviewHistory(models.Model):
    """Append-only audit trail for first-round teacher review decisions."""

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="review_history",
        db_column="application_id",
    )
    from_status = models.PositiveSmallIntegerField(choices=ApplicationStatus.choices)
    to_status = models.PositiveSmallIntegerField(choices=ApplicationStatus.choices)
    # Keep the operator's immutable database ID even if their account is later
    # removed; audit history must not become a cascading user-deletion blocker.
    operator_user_id = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "application_review_history"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["application", "created_at"], name="idx_app_review_hist"),
        ]

    def __str__(self):
        return f"application {self.application_id}: {self.from_status} -> {self.to_status}"
