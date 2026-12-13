"""
学生管理业务服务
"""
from __future__ import annotations

from django.db.models import Q

from apps.academic_year.models import AcademicYear
from apps.applications.models import Application
from apps.assignments.models import Admission
from apps.common.enums import AdmissionSource, ApplicationRound, ApplicationStatus
from apps.common.error_codes import ErrorCode
from apps.common.exceptions import BusinessException, NotFoundError
from apps.common.logger import get_logger
from apps.common.services import BaseService
from apps.students.models import StudentProfile
from apps.students.repositories import StudentProfileRepository

logger = get_logger("students.services")


class StudentProfileService(BaseService):
    """学生档案业务服务"""

    repository = StudentProfileRepository()

    FIRST_ROUND_STATUS_LABELS = {
        "ADMITTED": "已录取",
        "NOT_SELECTED": "未选到导师",
        "NOT_SUBMITTED": "未提交",
        "PENDING": "待审核",
        "CANCELLED": "已取消",
        "DATA_REVIEW": "录取数据待核对",
    }

    def first_round_report(self, academic_year_id: int) -> list[dict]:
        """Return the complete student roster with authoritative first-round outcomes.

        StudentProfile is the driving table so students without applications remain
        in the report. Admission rows, not submitted preferences, establish an
        admitted result.
        """
        profiles = list(self.repository.get_queryset().order_by("student_number", "user_id"))
        student_ids = [profile.user_id for profile in profiles]
        if not student_ids:
            return []

        admissions_by_student: dict[int, list[str]] = {}
        admission_rows = Admission.objects.filter(
            academic_year_id=academic_year_id,
            student_id__in=student_ids,
        ).filter(
            Q(
                application__isnull=True,
                source=AdmissionSource.ADMIT_ROUND1.value,
            )
            | Q(
                application__round=ApplicationRound.FIRST_ROUND.value,
                application__status=ApplicationStatus.APPROVED.value,
            )
        ).select_related("teacher").order_by("student_id", "teacher__name")
        for admission in admission_rows:
            admissions_by_student.setdefault(admission.student_id, []).append(admission.teacher.name)

        statuses_by_student: dict[int, list[tuple[int, object, int]]] = {}
        application_rows = Application.objects.filter(
            academic_year_id=academic_year_id,
            student_id__in=student_ids,
            round=ApplicationRound.FIRST_ROUND.value,
        ).order_by("student_id", "created_at", "pk").values_list(
            "student_id", "status", "created_at", "pk",
        )
        for student_id, status, created_at, pk in application_rows:
            statuses_by_student.setdefault(student_id, []).append((status, created_at, pk))

        report = []
        for profile in profiles:
            teacher_names = admissions_by_student.get(profile.user_id, [])
            history = statuses_by_student.get(profile.user_id, [])
            if teacher_names:
                status = "ADMITTED"
            elif any(row[0] == ApplicationStatus.APPROVED.value for row in history):
                # An approved application without its authoritative Admission row
                # must not be mislabeled as a non-selection.
                status = "DATA_REVIEW"
            elif any(row[0] == ApplicationStatus.PENDING.value for row in history):
                status = "PENDING"
            elif not history:
                status = "NOT_SUBMITTED"
            else:
                latest_status = history[-1][0]
                status = (
                    "NOT_SELECTED"
                    if latest_status == ApplicationStatus.REJECTED.value
                    else "CANCELLED"
                )
            report.append({
                "student_id": profile.user_id,
                "student_number": profile.student_number,
                "name": profile.name,
                "class_name": profile.class_name,
                "major": profile.major,
                "department": profile.department or "",
                "status": status,
                "status_label": self.FIRST_ROUND_STATUS_LABELS[status],
                "teacher_names": teacher_names,
            })
        return report

    def export_first_round_report(self, academic_year: AcademicYear):
        """Build a non-sensitive .xlsx export of the complete student roster."""
        from io import BytesIO

        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        rows = self.first_round_report(academic_year.pk)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "第一轮录取情况"
        headers = ["序号", "学号", "姓名", "班级", "专业", "院系", "第一轮录取状态", "已录取导师姓名"]
        sheet.append(headers)
        for index, row in enumerate(rows, start=1):
            sheet.append([
                index,
                row["student_number"],
                row["name"],
                row["class_name"],
                row["major"],
                row["department"],
                row["status_label"],
                "、".join(row["teacher_names"]),
            ])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="2F6DB5")
            cell.alignment = Alignment(horizontal="center")
        for column in sheet.columns:
            letter = column[0].column_letter
            width = max(len(str(cell.value or "")) for cell in column) + 2
            sheet.column_dimensions[letter].width = min(max(width, 10), 40)
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        return output

    def list(self, filters: dict | None = None, order_by: list | None = None):
        """查询学生列表"""
        return self.repository.list(
            filters=filters, order_by=order_by or ["-user_id"]
        )

    def get_by_id(self, pk: int) -> StudentProfile:
        return self.repository.get_by_id(pk)

    def get_by_user_id(self, user_id: int) -> StudentProfile:
        """按 user_id 查询学生档案"""
        profile = self.repository.get_by_user_id(user_id)
        if profile is None:
            raise NotFoundError(
                f"StudentProfile (user_id={user_id}) 不存在",
            )
        return profile

    def get_by_student_number(self, student_number: str) -> StudentProfile | None:
        """按学号查询"""
        return self.repository.get_by_student_number(student_number)

    def create(self, validated_data: dict) -> StudentProfile:
        """创建学生档案

        - 校验 student_number 唯一
        """
        student_number = validated_data.get("student_number")
        if student_number and self.repository.exists(student_number=student_number):
            raise BusinessException(
                f"学号 {student_number} 已存在",
                code=ErrorCode.STUDENT_NUMBER_EXISTS,
            )
        return self.repository.create(**validated_data)

    def update(self, pk: int, validated_data: dict) -> StudentProfile:
        """更新学生档案"""
        instance = self.repository.get_by_id(pk)

        # 若修改学号，校验唯一性（排除自身）
        new_student_number = validated_data.get("student_number")
        if new_student_number and new_student_number != instance.student_number:
            if self.repository.exists(student_number=new_student_number):
                raise BusinessException(
                    f"学号 {new_student_number} 已存在",
                    code=ErrorCode.STUDENT_NUMBER_EXISTS,
                )

        return self.repository.update(instance, validated_data)

    def delete(self, pk: int) -> StudentProfile:
        """物理删除学生账号及档案；申请或录取历史存在时拒绝删除。"""
        instance = self.repository.get_by_id(pk)
        from apps.users.deletion import hard_delete_user_and_profile

        hard_delete_user_and_profile(instance.user)
        return instance
