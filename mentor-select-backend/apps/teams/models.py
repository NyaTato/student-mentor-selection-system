from django.db import models
from django.db.models import Q

from apps.common.enums import ApplicationStatus
from apps.common.models import TimeStampedModel


class StudentTeam(TimeStampedModel):
    class Status(models.IntegerChoices):
        ACTIVE = 1, "组队中"
        DISSOLVED = 2, "已解散"

    academic_year = models.ForeignKey(
        "academic_year.AcademicYear", on_delete=models.PROTECT,
        db_column="academic_year_id", related_name="student_teams",
    )
    team_no = models.CharField(max_length=32)
    leader = models.ForeignKey(
        "students.StudentProfile", on_delete=models.PROTECT,
        db_column="leader_id", related_name="led_teams",
    )
    status = models.PositiveSmallIntegerField(choices=Status.choices, default=Status.ACTIVE)
    active_member_count = models.PositiveSmallIntegerField(default=1)
    version = models.PositiveIntegerField(default=1)
    dissolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "student_team"
        constraints = [
            models.UniqueConstraint(fields=("academic_year", "team_no"), name="uk_team_year_no"),
            models.CheckConstraint(condition=Q(active_member_count__lte=5), name="ck_team_max_five"),
        ]
        indexes = [models.Index(fields=("academic_year", "status"), name="idx_team_year_status")]


class TeamMembership(TimeStampedModel):
    class Role(models.IntegerChoices):
        LEADER = 1, "队长"
        MEMBER = 2, "成员"

    academic_year = models.ForeignKey("academic_year.AcademicYear", on_delete=models.PROTECT, db_column="academic_year_id")
    team = models.ForeignKey(StudentTeam, on_delete=models.PROTECT, related_name="memberships")
    student = models.ForeignKey("students.StudentProfile", on_delete=models.PROTECT, related_name="team_memberships")
    role = models.PositiveSmallIntegerField(choices=Role.choices)

    class Meta:
        db_table = "team_membership"
        constraints = [
            models.UniqueConstraint(fields=("academic_year", "student"), name="uk_team_year_student"),
            models.UniqueConstraint(fields=("team", "student"), name="uk_team_member"),
        ]
        indexes = [models.Index(fields=("team", "role"), name="idx_team_member_role")]


class TeamInvitation(TimeStampedModel):
    class Status(models.IntegerChoices):
        PENDING = 1, "待处理"
        ACCEPTED = 2, "已接受"
        REJECTED = 3, "已拒绝"
        REVOKED = 4, "已撤销"
        EXPIRED = 5, "已过期"

    team = models.ForeignKey(StudentTeam, on_delete=models.PROTECT, related_name="invitations")
    inviter = models.ForeignKey("students.StudentProfile", on_delete=models.PROTECT, related_name="sent_team_invitations")
    invitee = models.ForeignKey("students.StudentProfile", on_delete=models.PROTECT, related_name="received_team_invitations")
    status = models.PositiveSmallIntegerField(choices=Status.choices, default=Status.PENDING)
    version = models.PositiveIntegerField(default=1)
    open_slot = models.PositiveSmallIntegerField(null=True, default=1)
    responded_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "team_invitation"
        constraints = [models.UniqueConstraint(fields=("team", "invitee", "open_slot"), name="uk_team_inv_open")]
        indexes = [models.Index(fields=("invitee", "status", "expires_at"), name="idx_team_inv_inbox")]


class TeamApplication(TimeStampedModel):
    class Status(models.IntegerChoices):
        PENDING = 1, "待审核"
        APPROVED = 2, "已录取"
        REJECTED = 3, "已拒绝"
        CANCELLED = 4, "已取消"

    class Round(models.IntegerChoices):
        FIRST = 1, "第一轮"
        SECOND = 2, "第二轮"

    team = models.ForeignKey(StudentTeam, on_delete=models.PROTECT, related_name="applications")
    academic_year = models.ForeignKey("academic_year.AcademicYear", on_delete=models.PROTECT, db_column="academic_year_id")
    teacher = models.ForeignKey("teachers.TeacherProfile", on_delete=models.PROTECT, db_column="teacher_id", related_name="team_applications")
    round = models.PositiveSmallIntegerField(choices=Round.choices)
    status = models.PositiveSmallIntegerField(choices=Status.choices, default=Status.PENDING)
    auto_approved = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)
    snapshot_version = models.PositiveIntegerField(default=1)
    submitted_by = models.ForeignKey("users.User", on_delete=models.PROTECT, db_column="submitted_by", related_name="submitted_team_applications")
    submitted_at = models.DateTimeField()
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "team_application"
        constraints = [models.UniqueConstraint(fields=("team", "academic_year", "round"), name="uk_team_app_year_round")]
        indexes = [models.Index(fields=("academic_year", "teacher", "round", "status"), name="idx_team_app_review")]

    @property
    def expected_individual_status(self):
        return {
            self.Status.PENDING: ApplicationStatus.PENDING.value,
            self.Status.APPROVED: ApplicationStatus.APPROVED.value,
            self.Status.REJECTED: ApplicationStatus.REJECTED.value,
            self.Status.CANCELLED: ApplicationStatus.CANCELLED.value,
        }.get(self.status)

    def has_integrity_warning(self):
        expected_status = self.expected_individual_status
        # Newly-created applications returned from submit endpoints are not
        # necessarily fetched through a queryset with prefetch_related().
        # Treat the prefetch cache as an optimization, never as a requirement.
        cached_rows = getattr(self, "_prefetched_objects_cache", {}).get("member_snapshots")
        if cached_rows is None:
            rows = list(self.member_snapshots.filter(
                submission_version=self.snapshot_version,
            ).select_related("individual_application"))
        else:
            rows = [row for row in cached_rows if row.submission_version == self.snapshot_version]
        if expected_status is None or not rows:
            return True
        return any(
            row.student_id != row.individual_application.student_id
            or row.individual_application.teacher_id != self.teacher_id
            or row.individual_application.academic_year_id != self.academic_year_id
            or row.individual_application.status != expected_status
            for row in rows
        )


class TeamApplicationMember(models.Model):
    team_application = models.ForeignKey(TeamApplication, on_delete=models.PROTECT, related_name="member_snapshots")
    submission_version = models.PositiveIntegerField()
    student = models.ForeignKey("students.StudentProfile", on_delete=models.PROTECT)
    individual_application = models.ForeignKey("applications.Application", on_delete=models.PROTECT)
    position = models.PositiveSmallIntegerField()
    student_name_snapshot = models.CharField(max_length=64)
    student_number_snapshot = models.CharField(max_length=32)
    class_name_snapshot = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "team_application_member"
        constraints = [
            models.UniqueConstraint(fields=("team_application", "submission_version", "student"), name="uk_team_app_member"),
            models.UniqueConstraint(fields=("team_application", "submission_version", "position"), name="uk_team_app_position"),
        ]


class TeamOperationLog(models.Model):
    team = models.ForeignKey(StudentTeam, on_delete=models.PROTECT, related_name="operation_logs")
    team_application = models.ForeignKey(TeamApplication, on_delete=models.PROTECT, null=True, blank=True, related_name="operation_logs")
    actor_user_id = models.PositiveBigIntegerField()
    action = models.CharField(max_length=32)
    target_student_id = models.PositiveBigIntegerField(null=True, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "team_operation_log"
        ordering = ("created_at", "id")
        indexes = [models.Index(fields=("team", "created_at"), name="idx_team_log_created")]
