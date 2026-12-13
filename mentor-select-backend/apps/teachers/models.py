"""
导师管理 Models
依据 DATABASE.md 第三部分字段设计
"""
from django.db import models

from apps.common.models import BaseModel
from apps.common.models.mixins import AllObjectsManager, SoftDeleteManager


class TeacherProfile(BaseModel):
    """导师档案 - 与 User 一对一，共享主键"""

    user = models.OneToOneField(
        "users.User",
        on_delete=models.PROTECT,
        primary_key=True,
        db_column="user_id",
        related_name="teacher_profile",
        verbose_name="用户",
    )
    teacher_number = models.CharField("工号", max_length=32, unique=True)
    name = models.CharField("姓名", max_length=64)
    college = models.CharField("学院", max_length=128)
    title = models.CharField("职称", max_length=64, default="")
    research_area = models.CharField("研究方向", max_length=512, default="")
    profile = models.TextField("联系方式", null=True, blank=True)
    phone = models.CharField("电话号码", max_length=20, null=True, blank=True)
    email = models.EmailField("邮箱", max_length=254, null=True, blank=True)
    graduation_direction = models.CharField(
        "毕业设计方向", max_length=512, null=True, blank=True
    )
    thesis_topic = models.CharField("论文题目", max_length=512, null=True, blank=True)
    student_requirement = models.CharField(
        "对学生要求", max_length=512, null=True, blank=True
    )
    majors = models.ManyToManyField(
        "teachers.Major", through="teachers.TeacherMajor",
        related_name="teachers", blank=True, verbose_name="负责专业",
    )

    objects = SoftDeleteManager()
    all_objects = AllObjectsManager()

    class Meta:
        db_table = "teacher_profile"
        verbose_name = "导师档案"
        verbose_name_plural = verbose_name
        ordering = ["-user_id"]

    def __str__(self):
        return f"{self.teacher_number} {self.name}"


class Major(models.Model):
    """Canonical major label used for teacher eligibility matching."""

    name = models.CharField("专业名称", max_length=128, unique=True)
    normalized_name = models.CharField("规范化名称", max_length=128, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "major"
        ordering = ["name"]

    def __str__(self):
        return self.name


class TeacherMajor(models.Model):
    """Explicit teacher-to-major responsibility mapping."""

    teacher = models.ForeignKey(TeacherProfile, on_delete=models.CASCADE, db_column="teacher_id")
    major = models.ForeignKey(Major, on_delete=models.PROTECT, db_column="major_id")
    source = models.CharField(max_length=32, default="admin")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "teacher_major"
        constraints = [models.UniqueConstraint(fields=["teacher", "major"], name="uk_teacher_major")]
        indexes = [models.Index(fields=["major", "teacher"], name="idx_major_teacher")]


class TeacherQuota(BaseModel):
    """导师招生名额 - 按学年独立设置"""

    academic_year = models.ForeignKey(
        "academic_year.AcademicYear",
        on_delete=models.PROTECT,
        db_column="academic_year_id",
        related_name="teacher_quotas",
        verbose_name="所属学年",
    )
    teacher = models.ForeignKey(
        "teachers.TeacherProfile",
        on_delete=models.PROTECT,
        db_column="teacher_id",
        related_name="quotas",
        verbose_name="导师",
    )
    max_quota = models.PositiveSmallIntegerField("招生名额上限", default=0)

    objects = SoftDeleteManager()
    all_objects = AllObjectsManager()

    class Meta:
        db_table = "teacher_quota"
        verbose_name = "导师名额"
        verbose_name_plural = verbose_name
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["academic_year", "teacher"],
                name="uk_year_teacher",
            ),
        ]
        indexes = [
            models.Index(fields=["academic_year"], name="idx_year"),
        ]

    def __str__(self):
        return f"{self.teacher_id} quota {self.max_quota}"


class TeacherProfileBatchAudit(models.Model):
    """Restricted audit record for administrator initiated profile batches."""

    actor = models.ForeignKey(
        "users.User", on_delete=models.PROTECT, related_name="teacher_profile_batches"
    )
    academic_year = models.ForeignKey(
        "academic_year.AcademicYear", on_delete=models.PROTECT,
        null=True, blank=True, related_name="teacher_profile_batches",
    )
    teacher_ids = models.JSONField(default=list)
    filters = models.JSONField(default=dict)
    requested_changes = models.JSONField(default=dict)
    results = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "teacher_profile_batch_audit"
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["created_at"], name="idx_teachbatch_created")]
